"""Background downloads: engine, models and voice files.

Every download has its own thread, so all of them run at once; each can be paused,
continued and cancelled. Files are written to "<name>.part" and resumed with
an HTTP Range request when a transfer was interrupted. Sizes are checked
against the catalogue. Engine archives (.zip or .tar.gz) are unpacked into
engine/<backend>/ so that llama-server sits at the top of that folder. Another
version gets a folder of its own, engine/<backend>-<version>/: the engine in
use stays as it is until the new one has started and sees the graphics card.

settings["downloads"] lists what is not finished. At the next start restore_jobs()
shows those as paused; none of them starts by itself.

A removed model waits in models/.removed for UNDO_S seconds. settings["removed"] names what waits there, so that only
this is deleted, also at the next start when Zenzlai was closed in the middle (see _purge_one).

Locks: _LOCK guards the jobs, paths.SETTINGS_LOCK the settings file. They are never held together.
_REMOVE_LOCK lets one removal, Undo or clean-up run at a time; it is taken before the other two, never inside them.
"""

import hashlib
import json
import os
import re
import shutil
import socket
import ssl
import stat
import subprocess
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path

import paths

HF_URL = "https://huggingface.co/{repo}/resolve/main/{file}"
USER_AGENT = "Zenzlai/1.0"
CHUNK = 1024 * 1024
TIMEOUT = 60
RETRY_DELAYS = [2, 5, 10, 30, 60, 60, 120, 120]   # pauses between automatic resume attempts (about ten minutes of patience)
DISK_MARGIN = 512 * 1024 * 1024    # keep this much free after a download
UNDO_S = 30                        # a removed model can come back for this long

_LOCK = threading.RLock()
_JOBS: dict[str, dict] = {}
_ORDER: list[str] = []
_CATALOG_OVERRIDE: dict | None = None
_REMOVE_LOCK = threading.RLock()
_UNDO: dict[str, dict] = {}         # model id -> what the page may still undo


class DownloadError(Exception):
    """An error whose message is shown to the user as is."""


class Cancelled(Exception):
    pass


class Paused(Exception):
    pass


# ------------------------------------------------------------- catalogue

def set_catalog(catalog: dict | None) -> None:
    """Use this catalogue instead of app/catalog.json (tests)."""
    global _CATALOG_OVERRIDE
    _CATALOG_OVERRIDE = catalog


def load_catalog() -> dict:
    """Built-in catalogue (or the test override) plus the models added from Hugging Face."""
    import catalogue
    if _CATALOG_OVERRIDE is not None:
        return catalogue.merge(_CATALOG_OVERRIDE, catalogue.custom_models())
    try:
        builtin = catalogue.read_builtin(paths.CATALOG_FILE)
    except (OSError, ValueError):
        raise DownloadError("The model list (catalog.json) is missing or damaged.")
    return catalogue.merge(builtin, catalogue.custom_models())


def _find_model(catalog, model_id):
    for m in catalog.get("models", []):
        if m.get("id") == model_id:
            return m
    raise DownloadError(f"Unknown model: {model_id}.")


def _find_variant(model, variant_id):
    for v in model.get("variants", []):
        if v.get("id") == variant_id:
            return v
    raise DownloadError(f"Unknown version '{variant_id}' for {model.get('name', model.get('id'))}.")


def _find_voice(catalog, voice_id):
    for v in catalog.get("voice", []):
        if v.get("id") == voice_id:
            return v
    raise DownloadError(f"Unknown voice model: {voice_id}.")


def hf_url(repo: str, file: str) -> str:
    return HF_URL.format(repo=repo, file=urllib.parse.quote(file))


def _local_name(file: str) -> str:
    return file.replace("\\", "/").split("/")[-1]


# ------------------------------------------------------------------ jobs

def _public(job: dict) -> dict:
    out = {k: job[k] for k in ("id", "kind", "target", "state", "file", "done_bytes",
                               "total_bytes", "speed_bps", "error")}
    running = job["state"] == "running"
    if not running:
        out["speed_bps"] = 0
    out["can_pause"] = running and job.get("can_pause", True)
    # Seconds since the last byte arrived, so the interface can say "waiting for the server"
    # instead of showing a frozen bar.
    tick = job.get("_tick")
    out["idle_s"] = int(time.monotonic() - tick) if running and tick else 0
    return out


def status(job_id: str) -> dict | None:
    with _LOCK:
        job = _JOBS.get(job_id)
        return _public(job) if job else None


def all_jobs() -> list:
    with _LOCK:
        return [_public(_JOBS[j]) for j in _ORDER]


def busy() -> bool:
    with _LOCK:
        return any(_JOBS[j]["state"] == "running" for j in _ORDER)


def pause(job_id: str) -> bool:
    """The job counts as paused at once. Its thread may still wait for the server for up to TIMEOUT seconds ("_alive")."""
    with _LOCK:
        job = _JOBS.get(job_id)
        if not job or job["state"] != "running" or not job["can_pause"] or job["_cancel"].is_set():
            return False
        job["_pause"].set()
        job["state"] = "paused"
        return True


def resume(job_id: str) -> bool:
    """Raises DownloadError when another version of the same model is in the way."""
    with _LOCK:
        job = _JOBS.get(job_id)
        if not job or job["state"] != "paused" or job["_cancel"].is_set():
            return False
        check_free(job["kind"], job["target"])
        job["_pause"].clear()
        job.update(state="running", speed_bps=0, _tick=time.monotonic())
        if not job["_alive"]:                       # else its thread has not stopped yet, and simply goes on
            job["_alive"] = True
            _start(job)
        return True


def cancel(job_id: str) -> bool:
    """Also for a failed download: it would come back at the next start, and its .part files would stay."""
    with _LOCK:
        job = _JOBS.get(job_id)
        if not job or job["state"] in ("done", "cancelled"):
            return False
        job["_cancel"].set()
        if job["_alive"]:                           # its own thread stops, then deletes the .part files
            return True
        job.update(state="paused", _alive=True)     # not "error": a new try must not start while the files are being deleted
    _settle(job, "cancelled", None)
    return True


def _slot(kind: str, target: str) -> tuple:
    """What only one download at a time may write to: the folder of a model, the engine."""
    return kind, target.split("/")[0] if kind == "model" else "" if kind == "engine" else target


def check_free(kind: str, target: str) -> None:
    """Two versions of one model share its folder and its picture file, and the first to finish deletes the other's files."""
    with _LOCK:
        for jid in _ORDER:
            j = _JOBS[jid]
            if j["state"] in ("running", "paused") and j["target"] != target and _slot(j["kind"], j["target"]) == _slot(kind, target):
                what = "the engine" if kind == "engine" else "this model"
                raise DownloadError(f"Another version of {what} is {'paused' if j['state'] == 'paused' else 'downloading'}. Cancel it first.")


def _new_job(kind: str, target: str, run, total: int = 0, parts=(), done: int = 0, start: bool = True) -> str:
    """parts: the .part files, so that a paused download can be cancelled without its thread.
    start=False: only list it, as paused (after a restart)."""
    with _LOCK:
        for jid in list(_ORDER):
            j = _JOBS[jid]
            if j["kind"] != kind or j["target"] != target:
                continue
            if j["state"] not in ("running", "paused"):   # an earlier try: the new one takes its place in the list
                _ORDER.remove(jid)
                del _JOBS[jid]
                continue
            if start and j["_cancel"].is_set():
                raise DownloadError("This download is still being cancelled. Try again in a moment.")
            if start:
                resume(jid)
            return jid
        if start:
            check_free(kind, target)
        jid = uuid.uuid4().hex[:12]
        job = {"id": jid, "kind": kind, "target": target, "state": "running" if start else "paused",
               "file": None, "done_bytes": done, "total_bytes": total, "speed_bps": 0, "error": None, "can_pause": True,
               "_cancel": threading.Event(), "_pause": threading.Event(), "_run": run, "_parts": parts,
               "_alive": start, "_room": False, "_tick": time.monotonic()}
        _JOBS[jid] = job
        _ORDER.append(jid)
        if start:
            _start(job)
    return jid


def _start(job: dict) -> None:
    threading.Thread(target=_work, args=(job,), name="download", daemon=True).start()


def _work(job: dict) -> None:
    _remember(job["kind"], job["target"])
    while True:
        try:
            _set(job, can_pause=True, _room=False)
            job["_run"](job)
            final, error = "done", None
        except Cancelled:
            final, error = "cancelled", None
        except Paused:
            final, error = "paused", None
        except DownloadError as e:
            final, error = "error", str(e)
        except Exception as e:  # a job must always end in a state the page can show
            final, error = "error", f"Unexpected problem: {e}"
        if _settle(job, final, error):
            return


def _settle(job: dict, final: str, error: str | None) -> bool:
    """The last step of a job. False: "play" was pressed before the pause took hold, so the job goes on."""
    with _LOCK:
        if final in ("paused", "error"):
            if job["_cancel"].is_set():
                final, error = "cancelled", None
            elif job["_pause"].is_set():            # also when the connection failed while it was stopping
                final, error = "paused", None
            elif final == "paused":
                return False
        if final in ("paused", "error"):
            job.update(state=final, error=error, _alive=False)
            return True
    if final == "cancelled":
        _delete_parts(job)
    _forget(job["kind"], job["target"])
    with _LOCK:                                     # last: from here on the same thing may be started again
        job.update(state=final, error=error, _alive=False)
    return True


def _delete_parts(job: dict) -> None:
    with _LOCK:
        kept = {p for j in _JOBS.values() if j is not job and j["state"] in ("running", "paused") for p in j["_parts"]}
    for part in job["_parts"]:
        if part not in kept:                        # two versions of a model can share the picture file
            try:
                part.unlink()
            except OSError:
                pass


# -------------------------------------------- unfinished downloads in the settings

def _drop_entry(s: dict, kind: str, target: str) -> bool:
    """Takes a finished or cancelled download out of the settings s. Other entries stay, also damaged ones."""
    entry, old = {"kind": kind, "target": target}, s.get("downloads")
    if not isinstance(old, list) or entry not in old:
        return False
    s["downloads"] = [e for e in old if e != entry]
    return True


def _remember(kind: str, target: str) -> None:
    try:
        with paths.SETTINGS_LOCK:
            s = paths.load_settings()
            entry = {"kind": kind, "target": target}
            if not isinstance(s.get("downloads"), list):
                s["downloads"] = []
            if entry not in s["downloads"]:
                s["downloads"].append(entry)
                paths.save_settings(s)
    except Exception:                               # no folder yet, or a full drive: the download itself says so
        pass


def _forget(kind: str, target: str) -> None:
    try:
        with paths.SETTINGS_LOCK:
            s = paths.load_settings()
            if _drop_entry(s, kind, target):
                paths.save_settings(s)
    except Exception:                               # it comes back paused at the next start; no reason to call the download failed
        pass


def restore_jobs() -> None:
    """Lists what was not finished when Zenzlai was closed, as paused. Starts nothing, writes nothing and deletes nothing:
    an entry that is damaged, or whose model is no longer in the catalogue, is left alone."""
    s = paths.load_settings()
    entries = s.get("downloads")
    for e in entries if isinstance(entries, list) else []:
        try:
            kind, target = e["kind"], e["target"]
            if kind == "model":
                model_id, variant_id = target.split("/")
                _model_files(model_id, variant_id)
                have = (s.get("models") or {}).get(model_id) or {}
                if have.get("variant_id") != variant_id or not have.get("mmproj") and len(_model_files(model_id, variant_id)[2]) > 1:
                    start_model(model_id, variant_id, start=False)
            elif kind == "engine":
                _engine_files(target)
                if target.partition("/")[2] != (s.get("engine") or {}).get("tag"):
                    start_engine(target, start=False)
            elif kind == "voice":
                _voice_files(target)
                start_voice(target, start=False)
        except Exception:
            continue


def _set(job, **kw):
    with _LOCK:
        job.update(kw)


def _check_stop(job) -> None:
    if job["_cancel"].is_set():
        raise Cancelled()
    if job["_pause"].is_set():
        raise Paused()


# ------------------------------------------------------------ transfers

def _free_bytes(path: Path) -> int:
    p = Path(path)
    while not p.exists() and p.parent != p:
        p = p.parent
    return shutil.disk_usage(p).free


def _gb(n: int) -> str:
    return f"{n / 1e9:.1f} GB"


def _check_space(job: dict, folder: Path, needed: int) -> None:
    """Counts what the other running downloads still have to write (they all go to the same data folder).
    In one step with _room, so that of two that start together the first one gets the space.
    Removed models give up their space, and their Undo, before a download is refused."""
    if not _take_room(job, folder, needed) and not (purge_removed() and _take_room(job, folder, needed)):
        _take_room(job, folder, needed, refuse=True)


def _take_room(job: dict, folder: Path, needed: int, refuse: bool = False) -> bool:
    with _LOCK:
        if needed > 0:
            others = sum(max(0, j["total_bytes"] - j["done_bytes"]) for j in _JOBS.values()
                         if j is not job and j["state"] == "running" and j["_room"])
            free = _free_bytes(folder)
            if free < needed + others + DISK_MARGIN:
                if not refuse:
                    return False
                raise DownloadError(
                    f"Not enough free disk space: {_gb(needed + others + DISK_MARGIN)} needed"
                    f"{' together with the other downloads' if others else ''}, "
                    f"only {_gb(free)} free on the drive of {folder}. Free some space and try again.")
        job["_room"] = True
        return True


def _open(url: str, start: int):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    if start > 0:
        req.add_header("Range", f"bytes={start}-")
    return urllib.request.urlopen(req, timeout=TIMEOUT)


def _http_message(e: urllib.error.HTTPError, name: str) -> str:
    if e.code == 404:
        return f"File not found on the server: {name}. The download list may be out of date."
    if e.code in (401, 403):
        return (f"The server refused access to {name} (error {e.code}). "
                "Some models need a Hugging Face account or a signed agreement and cannot be downloaded here.")
    if e.code == 429:
        return "The server is busy (too many requests). Wait a few minutes and try again."
    if e.code >= 500:
        return f"The server had a problem sending {name} (error {e.code}). Try again later."
    return f"The server answered with error {e.code} for {name}."


def _network_message(e: Exception) -> str:
    reason = getattr(e, "reason", e)
    if isinstance(reason, ssl.SSLError):
        return "A secure connection could not be made. Check the computer's date and time, then try again."
    if isinstance(reason, (socket.timeout, TimeoutError)):
        return "The connection timed out. Check your internet connection and try again."
    return "No internet connection, or the server could not be reached. Check your connection and try again."


def _disk_full(e: OSError) -> bool:
    return getattr(e, "errno", None) == 28 or getattr(e, "winerror", None) in (39, 112)


def _total_from(resp, start: int) -> int | None:
    cr = resp.headers.get("Content-Range")
    if cr and "/" in cr:
        tail = cr.rsplit("/", 1)[1].strip()
        if tail.isdigit():
            return int(tail)
    cl = resp.headers.get("Content-Length")
    if cl and cl.isdigit():
        return int(cl) + (start if resp.status == 206 else 0)
    return None


def _fetch(job: dict, url: str, dest: Path, expected: int, base_done: int) -> None:
    """Download url to dest (resumable). base_done = bytes of earlier files in this job."""
    dest = Path(dest)
    name = dest.name
    if expected and dest.is_file() and dest.stat().st_size == expected:
        _set(job, done_bytes=base_done + expected)
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = _part(dest)
    attempts = 0
    last_size = -1
    while True:
        _check_stop(job)
        have = part.stat().st_size if part.exists() else 0
        if have > last_size >= 0:
            attempts = 0  # progress since the last try: give the retries back
        last_size = have
        if expected and have > expected:
            part.unlink()
            have = 0
        if expected and have == expected:
            break
        _check_space(job, dest.parent, (expected - have) if expected else 0)
        try:
            try:
                resp = _open(url, have)
            except urllib.error.HTTPError as e:
                if e.code == 416 and have:  # range not satisfiable: restart cleanly
                    part.unlink()
                    continue
                raise
            with resp:
                if have and resp.status != 206:
                    have = 0  # server ignored the range: start again
                total = _total_from(resp, have)
                if expected and total is not None and total != expected:
                    raise DownloadError(
                        f"{name} on the server is {total:,} bytes but {expected:,} were expected. "
                        "The download list may be out of date.")
                if not expected and total:
                    expected = total
                    _set(job, total_bytes=job["total_bytes"] + total)
                _check_space(job, dest.parent, (expected - have) if expected else 0)
                mode = "ab" if have else "wb"
                t0, b0 = time.monotonic(), have
                with open(part, mode) as f:
                    while True:
                        _check_stop(job)
                        chunk = resp.read1(CHUNK) if hasattr(resp, "read1") else resp.read(CHUNK)
                        if not chunk:
                            break
                        f.write(chunk)
                        have += len(chunk)
                        dt = time.monotonic() - t0
                        speed = int((have - b0) / dt) if dt > 0.2 else job["speed_bps"]
                        _set(job, done_bytes=base_done + have, speed_bps=speed, _tick=time.monotonic())
        except (Cancelled, Paused, DownloadError):
            raise
        except urllib.error.HTTPError as e:
            if e.code >= 500 and attempts < len(RETRY_DELAYS):
                _sleep(job, RETRY_DELAYS[attempts]); attempts += 1
                continue
            raise DownloadError(_http_message(e, name))
        except OSError as e:
            if _disk_full(e):
                raise DownloadError(f"The disk became full while downloading {name}. Free some space and try again.")
            if isinstance(e, PermissionError):
                raise DownloadError(f"Cannot write to {dest.parent}. Choose another folder.")
            if attempts < len(RETRY_DELAYS):
                _sleep(job, RETRY_DELAYS[attempts]); attempts += 1
                continue
            raise DownloadError(_network_message(e) + " The download will resume where it stopped.")
        except Exception as e:  # http.client errors (IncompleteRead, RemoteDisconnected...)
            if attempts < len(RETRY_DELAYS):
                _sleep(job, RETRY_DELAYS[attempts]); attempts += 1
                continue
            raise DownloadError(f"The connection was interrupted ({type(e).__name__}). "
                                "Try again: the download will resume where it stopped.")
        size = part.stat().st_size if part.exists() else 0
        if expected and size < expected:
            if attempts < len(RETRY_DELAYS):  # connection dropped: resume
                _sleep(job, RETRY_DELAYS[attempts]); attempts += 1
                continue
            raise DownloadError(f"The download of {name} kept stopping before the end. "
                                "Try again: it will resume where it stopped.")
        break
    size = part.stat().st_size
    if expected and size != expected:
        part.unlink()
        raise DownloadError(f"{name} has the wrong size after download ({size:,} instead of {expected:,} bytes).")
    paths.patiently(lambda: os.replace(part, dest))
    _set(job, done_bytes=base_done + size, speed_bps=0)


def _sleep(job, seconds):
    end = time.monotonic() + seconds
    while True:
        _check_stop(job)
        left = end - time.monotonic()
        if left <= 0:
            return
        time.sleep(min(left, 0.2))


def _on_disk(items: list[tuple[str, Path, int]]) -> int:
    """Bytes of these files that are here already, complete or as .part."""
    return sum(size if _size(dest) == size else min(size, _size(_part(dest))) for _, dest, size in items)


def _size(f: Path) -> int:
    try:
        return f.stat().st_size
    except OSError:                                 # not there, or renamed by its own thread at this moment
        return 0


def _part(dest: Path) -> Path:
    return dest.with_name(dest.name + ".part")


def _known(files) -> tuple:
    """(total, parts, done) for _new_job, from a function that names the files. When that fails, the job itself says why."""
    try:
        items = files()
    except DownloadError:
        return 0, (), 0
    return sum(s for _, _, s in items), [_part(d) for _, d, _ in items], _on_disk(items)


def _fetch_all(job: dict, items: list[tuple[str, Path, int]]) -> None:
    total, here = sum(s for _, _, s in items), _on_disk(items)
    _set(job, total_bytes=total, done_bytes=here, _parts=[_part(d) for _, d, _ in items])
    if items:
        _check_space(job, items[0][1].parent, total - here)
    done = 0
    for url, dest, size in items:
        _set(job, file=Path(dest).name)
        _fetch(job, url, Path(dest), size, done)
        done += Path(dest).stat().st_size


def _root() -> Path:
    root = paths.data_root()
    if root is None:
        raise DownloadError("Choose a folder for the models first.")
    return root


# --------------------------------------------------------------- engine

def _archive_name(url: str) -> str:
    return urllib.parse.unquote(urllib.parse.urlparse(url).path.rsplit("/", 1)[-1]) or "engine.zip"


def _extract(archive: Path, into: Path) -> None:
    name = archive.name.lower()
    try:
        if name.endswith(".zip"):
            with zipfile.ZipFile(archive) as zf:
                for info in zf.infolist():
                    mode = (info.external_attr >> 16) & 0o177777
                    target = Path(zf.extract(info, into))
                    if stat.S_ISLNK(mode):  # zip symlink: the content is the link target
                        link_to = target.read_text(encoding="utf-8", errors="replace")
                        target.unlink()
                        if not paths.is_windows():
                            os.symlink(link_to, target)
                        else:
                            src = target.parent / link_to
                            if src.is_file():
                                shutil.copy2(src, target)
                    elif mode and not info.is_dir() and mode & 0o111 and not paths.is_windows():
                        os.chmod(target, 0o755)
        elif name.endswith((".tar.gz", ".tgz", ".tar.xz", ".tar")):
            with tarfile.open(archive) as tf:
                tf.extractall(into, filter="data")
        else:
            raise DownloadError(f"Unknown archive type: {archive.name}.")
    except (zipfile.BadZipFile, tarfile.TarError, EOFError):
        raise DownloadError(f"{archive.name} is damaged. Delete it and try again.")


def _content_root(folder: Path) -> Path:
    """Folder that holds the useful files: where llama-server is, else below single top folders."""
    for cand in sorted(folder.rglob(paths.engine_name()), key=lambda p: len(p.parts)):
        if cand.is_file():
            return cand.parent
    cur = folder
    while True:
        entries = [e for e in cur.iterdir() if e.name not in ("__MACOSX", ".DS_Store")]
        if len(entries) == 1 and entries[0].is_dir() and not entries[0].is_symlink():
            cur = entries[0]
        else:
            return cur


def _merge(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for entry in src.iterdir():
        target = dst / entry.name
        if target.is_dir() and not target.is_symlink() and entry.is_dir() and not entry.is_symlink():
            _merge(entry, target)
            continue
        if target.exists() or target.is_symlink():
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            else:
                target.unlink()
        os.replace(entry, target)


def _prepare_mac_binaries(folder: Path) -> None:
    """Clear the download quarantine flag and make engine files executable."""
    if not paths.is_macos():
        return
    try:
        subprocess.run(["xattr", "-dr", "com.apple.quarantine", str(folder)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    except (OSError, subprocess.SubprocessError):
        pass
    for p in folder.rglob("*"):
        if p.is_symlink() or not p.is_file():
            continue
        if p.suffix == ".dylib" or p.name.startswith("llama-") or p.suffix == "" and os.access(p, os.X_OK):
            try:
                p.chmod(p.stat().st_mode | 0o755)
            except OSError:
                pass


def install_archives(archives: list[Path], dest: Path) -> None:
    """Unpack archives into dest (replacing it), flattening any top-level folder."""
    dest = Path(dest)
    staging = dest.with_name(dest.name + ".unpack")
    if staging.exists():
        shutil.rmtree(staging)
    merged = staging / "merged"
    merged.mkdir(parents=True)
    for i, arc in enumerate(archives):
        out = staging / f"a{i}"
        out.mkdir()
        _extract(arc, out)
        _merge(_content_root(out), merged)
    if not (merged / paths.engine_name()).is_file():
        shutil.rmtree(staging, ignore_errors=True)
        raise DownloadError("The engine package does not contain llama-server. The download list may be out of date.")
    _prepare_mac_binaries(merged)
    if dest.exists():
        shutil.rmtree(dest)
    paths.patiently(lambda: os.replace(merged, dest))
    shutil.rmtree(staging, ignore_errors=True)


def _engine_files(target: str) -> tuple:
    """target: the kind of card, for the version in the catalogue, or <kind>/<version>, also for one from the release page."""
    backend, _, tag = target.partition("/")
    engine = load_catalog().get("engine") or {}
    if tag and tag != engine.get("tag"):
        found = (paths.load_settings().get("engine_check") or {}).get("found") or {}
        if (found.get("tag"), found.get("backend")) != (tag, backend):
            raise DownloadError("This version of the engine is not offered any more. Look for a new one in Settings.")
        engine = {"tag": tag, "assets": {backend: found.get("assets")}}
    assets = (engine.get("assets") or {}).get(backend)
    if not assets:
        raise DownloadError(f"No engine is available for '{backend}' in the download list.")
    root = _root()
    cache = root / "engine" / "_downloads"
    return engine, root, [(a["url"], cache / _archive_name(a["url"]), int(a.get("size_bytes") or 0)) for a in assets]


def engine_open() -> bool:
    with _LOCK:
        return any(j["kind"] == "engine" and j["state"] in ("running", "paused") for j in _JOBS.values())


def engine_job() -> dict | None:
    """The last download of an engine."""
    with _LOCK:
        return next((_public(_JOBS[j]) for j in reversed(_ORDER) if _JOBS[j]["kind"] == "engine"), None)


def engine_folder(rel) -> Path | None:
    """engine/<name> as a full path. None for anything else: settings.json can be edited, and old engines are deleted."""
    if not isinstance(rel, str) or not re.fullmatch(r"engine/[A-Za-z0-9]+(-[A-Za-z0-9]+)?", rel):
        return None
    return _root() / rel


def _check_sum(file: Path, expected: str | None) -> None:
    if not expected:
        return
    with open(file, "rb") as f:
        right = hashlib.file_digest(f, "sha256").hexdigest() == expected
    if not right:
        file.unlink()
        raise DownloadError(f"{file.name} is not the file that was expected (wrong checksum), so it was deleted. Try again.")


def _try_engine(folder: Path, backend: str) -> None:
    import runner
    seen = runner.devices([str(folder / paths.engine_name())])
    if seen is None or (not seen and backend in ("cuda", "vulkan")):
        shutil.rmtree(folder, ignore_errors=True)
        why = "does not start on this computer" if seen is None else "does not find your graphics card"
        raise DownloadError(f"The new engine {why}. The one you have stays in use.")


def start_engine(target: str, start: bool = True) -> str:
    backend = target.partition("/")[0]

    def run(job):
        engine, root, items = _engine_files(target)
        tag, s = engine.get("tag"), paths.load_settings()
        old = {**(s.get("engine") or {}), "backend": s.get("backend")}
        beside = bool(old.get("tag")) and old["tag"] != tag and paths.engine_binary(s) is not None
        rel = f"engine/{backend}-{tag}" if beside else f"engine/{backend}"
        if old.get("tag") == tag and old["backend"] == backend and engine_folder(old.get("dir")):
            rel = old["dir"]
        _fetch_all(job, items)
        with _LOCK:                                 # a pause is either seen here or refused from now on
            _check_stop(job)
            job.update(can_pause=False, file="Unpacking the engine")
        for (_, file, _), a in zip(items, engine["assets"][backend]):
            _check_sum(file, a.get("sha256"))
        install_archives([d for _, d, _ in items], root / rel)
        if beside:
            _set(job, file="Trying the new engine")
            _try_engine(root / rel, backend)
        with paths.SETTINGS_LOCK:
            s = paths.load_settings()
            older = (s.get("engine_before") or {}).get("dir") if beside else None
            s["backend"] = backend
            s["engine"] = {"tag": tag, "dir": rel}
            if beside:
                s["engine_before"] = old
            _drop_entry(s, "engine", target)
            paths.save_settings(s)
        gone = engine_folder(older)
        if gone and older not in (rel, old.get("dir")):
            shutil.rmtree(gone, ignore_errors=True)
        shutil.rmtree(root / "engine" / "_downloads", ignore_errors=True)
        _set(job, file=None)
    return _new_job("engine", target, run, *_known(lambda: _engine_files(target)[2]), start=start)


# --------------------------------------------------------------- models

def untuned_entry(model: dict, variant: dict) -> dict:
    """Settings entry for a freshly downloaded, not yet tuned model."""
    mid = model["id"]
    recipe = model.get("recipe") or {}
    ctx = int(recipe.get("min_ctx") or 4096)
    args = list(recipe.get("base_args") or []) + list(recipe.get("sampling") or []) + ["-c", str(ctx)]
    mm = variant.get("mmproj")
    part = {k: mm[old] for k, old in (("mmproj_engine", "min_engine"), ("mmproj_on_demand", "on_demand")) if mm and mm.get(old)}
    return {
        "variant_id": variant["id"],
        "file": f"models/{mid}/{_local_name(variant['file'])}",
        "mmproj": f"models/{mid}/{_local_name(mm['file'])}" if mm else None,
        **part,
        "alias": model.get("alias") or mid,
        "roles": list(model.get("roles") or []),
        "uncensored": bool(model.get("uncensored")),
        "vision": bool(model.get("vision")),
        "tuned": False,
        "ctx": ctx,
        "args": args,
        "measured": {"prompt_tps": None, "gen_tps": None, "load_s": None, "date": None},
        "trials": [],
    }


def _model_files(model_id: str, variant_id: str) -> tuple:
    model = _find_model(load_catalog(), model_id)
    variant = _find_variant(model, variant_id)
    folder = _root() / "models" / model_id
    items = [(hf_url(f["repo"], f["file"]), folder / _local_name(f["file"]), int(f.get("size_bytes") or 0))
             for f in (variant, variant.get("mmproj")) if f]
    return model, variant, items


def start_model(model_id: str, variant_id: str, start: bool = True) -> str:
    def run(job):
        model, variant, items = _model_files(model_id, variant_id)
        _fetch_all(job, items)
        entry = untuned_entry(model, variant)
        folder, keep = items[0][1].parent, {d.name for _, d, _ in items}
        with paths.SETTINGS_LOCK:
            s = paths.load_settings()
            have = s.setdefault("models", {}).get(model_id) or {}
            if (have.get("variant_id"), have.get("file")) == (entry["variant_id"], entry["file"]):      # only its picture part was missing
                entry = {**have, **{k: v for k, v in entry.items() if k.startswith("mmproj") or k == "vision"}}
            s["models"][model_id] = entry
            _drop_entry(s, "model", f"{model_id}/{variant_id}")
            paths.save_settings(s)
        for f in folder.iterdir():  # files of a previously installed version
            if f.is_file() and f.name not in keep and not f.name.endswith(".part"):
                try:
                    f.unlink()
                except OSError:
                    pass
        _set(job, file=None)
    return _new_job("model", f"{model_id}/{variant_id}", run, *_known(lambda: _model_files(model_id, variant_id)[2]), start=start)


# ------------------------------------------------- removing a model, with Undo

def _model_folder(root: Path, model_id) -> Path | None:
    """models/<id>. None for an id that is not the plain name of one folder: an empty one would be the models folder itself.
    Ids also come from settings.json, which a person can edit."""
    if not isinstance(model_id, str) or not re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9_-])?", model_id):
        return None
    return root / "models" / model_id


def _waiting(folder: Path) -> Path:
    return folder.parent / ".removed" / folder.name


def _move(src: Path, dst: Path) -> None:
    """At once, on the same drive. Windows refuses while one of the files is in use, and never replaces a folder."""
    dst.parent.mkdir(exist_ok=True)
    os.rename(src, dst)


def job_of(model_id: str) -> str | None:
    """"running" or "paused" when a download of this model is not finished."""
    with _LOCK:
        return next((_JOBS[j]["state"] for j in _ORDER if _JOBS[j]["state"] in ("running", "paused")
                     and _slot(_JOBS[j]["kind"], _JOBS[j]["target"]) == ("model", model_id)), None)


def remove_model(model_id: str) -> None:
    """Take a model away: its files wait in models/.removed, its settings entry in settings["removed"], for UNDO_S seconds.
    Refuses while it is running, loading or downloading.

    Raises OSError when its files cannot be moved (one of them is in use) or the settings cannot be saved; the model is
    still there then. Only on a full drive some of its files may be gone already."""
    import custom
    try:
        import runner
        if runner.running() == model_id:
            raise RuntimeError("This model is in use. Stop it before removing it.")
        if runner.loading() == model_id:
            raise RuntimeError("This model is being loaded. Wait until it is ready, then stop it before removing it.")
    except ImportError:
        pass
    job = job_of(model_id)
    if job:
        raise RuntimeError("The download of this model is paused. Cancel it first." if job == "paused"
                           else "This model is still downloading. Cancel the download first.")
    folder = _model_folder(_root(), model_id)
    with _REMOVE_LOCK:
        purge_removed(model_id)                     # it was removed before, and downloaded again
        moved = folder is not None and folder.exists()
        if moved and os.path.lexists(_waiting(folder)):
            raise PermissionError(13, "The files of an earlier removal are in use", str(folder))
        size = sum(_size(f) for f in folder.rglob("*")) if moved else 0
        with paths.SETTINGS_LOCK:
            before, s = paths.load_settings(), paths.load_settings()
            entry = s["models"].get(model_id)
            own = next((m for m in custom.load_entries() if m["id"] == model_id), None)
            if not isinstance(s.get("removed"), dict):
                s["removed"] = {}
            s["removed"][model_id] = {"entry": entry, "custom": own}
            undo = True
            if moved:
                try:
                    paths.save_settings(s)          # before the files move: whatever happens now, the entry is not lost
                except OSError as e:
                    if not _disk_full(e):
                        raise
                    shutil.rmtree(folder)           # no room to write anything down: the space matters more than an Undo
                    undo = False
                    del s["removed"][model_id]
                else:
                    try:
                        _move(folder, _waiting(folder))
                    except OSError:
                        paths.save_settings(before)
                        raise
            s["models"].pop(model_id, None)
            failed = s.get("downloads")
            for e in failed if isinstance(failed, list) else []:
                if isinstance(e, dict) and e.get("kind") == "model" and str(e.get("target")).split("/")[0] == model_id:
                    _drop_entry(s, "model", e["target"])
            try:
                paths.save_settings(s)
                custom.remove_entry(model_id)
            except OSError:                         # else the files would be deleted later, without an Undo
                if moved and undo:
                    _move(_waiting(folder), folder)
                    paths.save_settings(before)
                raise
        if not undo:
            return
        try:
            name = own["name"] if own else _find_model(load_catalog(), model_id)["name"]
        except (DownloadError, KeyError):
            name = model_id
        mark = {"name": name, "variant_id": (entry or {}).get("variant_id"), "bytes": size}
        mark["timer"] = threading.Timer(UNDO_S, _expire, (model_id, mark))
        mark["timer"].daemon = True
        _UNDO[model_id] = mark
        mark["timer"].start()


def _end_undo(model_id: str) -> None:
    mark = _UNDO.pop(model_id, None)
    if mark:
        mark["timer"].cancel()


def _expire(model_id: str, mark: dict) -> None:
    with _REMOVE_LOCK:
        if _UNDO.get(model_id) is mark:             # else this removal was undone, and it may have been removed again since
            purge_removed(model_id)


def removed() -> list[dict]:
    """What can still be undone, the first removal first."""
    return [{"model_id": mid, "name": m["name"], "variant_id": m["variant_id"]} for mid, m in list(_UNDO.items())]


def removed_bytes() -> int:
    return sum(m["bytes"] for m in list(_UNDO.values()))


def restore_model(model_id: str) -> None:
    """Undo. The model comes back as it was, with its optimising and its scores."""
    with _REMOVE_LOCK:
        gone = RuntimeError("This can no longer be undone. Download the model again.")
        if not isinstance(model_id, str) or model_id not in _UNDO:
            raise gone
        if job_of(model_id):
            raise RuntimeError("This model is being downloaded again, so there is nothing to undo.")
        folder = _model_folder(_root(), model_id)
        with paths.SETTINGS_LOCK:
            s = paths.load_settings()
            if model_id not in (s.get("removed") or {}):
                raise gone
            if model_id in s["models"]:
                raise RuntimeError("This model is installed again, so there is nothing to undo.")
            if folder is not None and os.path.lexists(_waiting(folder)):
                try:
                    folder.rmdir()                  # left by a download that was cancelled; one with files in it stays
                except OSError:
                    pass
                _move(_waiting(folder), folder)
            _put_back(s, model_id)
        _end_undo(model_id)


def _put_back(s: dict, model_id: str) -> None:
    import custom
    note = s["removed"].pop(model_id)
    if isinstance(note.get("custom"), dict):
        custom.restore_entry(note["custom"])
    if isinstance(note.get("entry"), dict):
        s["models"][model_id] = note["entry"]
    paths.save_settings(s)


def purge_removed(model_id: str | None = None) -> bool:
    """Delete the removed models for good (or only this one). True when files were deleted. Never raises: what cannot be
    deleted now is tried again at the next start."""
    freed = False
    with _REMOVE_LOCK:
        for mid in list(_UNDO) if model_id is None else [model_id]:
            _end_undo(mid)
        try:
            root, notes = paths.data_root(), paths.load_settings().get("removed")
        except Exception:
            return False
        for mid in list(notes) if root is not None and isinstance(notes, dict) else []:
            if model_id in (None, mid):
                try:
                    freed = _purge_one(root, mid) or freed
                except Exception:
                    continue
        if freed:
            try:
                (root / "models" / ".removed").rmdir()      # only when nothing is left in it
            except OSError:
                pass
    return freed


def _purge_one(root: Path, model_id: str) -> bool:
    """Zenzlai may have been closed at any point of remove_model or restore_model: the folders say how far it came."""
    import custom
    folder = _model_folder(root, model_id)
    waiting = _waiting(folder) if folder is not None else None
    with paths.SETTINGS_LOCK:
        s = paths.load_settings()
        note = s["removed"].get(model_id)
        note = note if isinstance(note, dict) else {}
        there = waiting is not None and os.path.lexists(waiting)
        if there:
            s["removed"][model_id] = dict(note, gone=True)          # from here on some of its files may be missing
            if not folder.exists():                                 # else it was downloaded again
                s["models"].pop(model_id, None)
                custom.remove_entry(model_id)
        elif folder is not None and not note.get("gone") and model_id not in s["models"] and _entry_file(folder, note.get("entry")):
            _put_back(s, model_id)
            return False
        else:
            del s["removed"][model_id]
        paths.save_settings(s)
    if not there:
        return False
    shutil.rmtree(waiting)                          # without the settings lock: the page asks for the settings all the time
    with paths.SETTINGS_LOCK:
        s = paths.load_settings()
        if isinstance(s.get("removed"), dict) and s["removed"].pop(model_id, None) is not None:
            paths.save_settings(s)
    return True


def _entry_file(folder: Path, entry) -> bool:
    return isinstance(entry, dict) and isinstance(entry.get("file"), str) and (folder / _local_name(entry["file"])).is_file()


# ---------------------------------------------------------------- voice

def _voice_files(voice_id: str) -> list:
    voice = _find_voice(load_catalog(), voice_id)
    folder = _root() / "voice" / voice_id
    items = [(hf_url(voice["repo"], f["name"]), folder / f["name"], int(f.get("size_bytes") or 0))
             for f in voice.get("files", [])]
    if not items:
        raise DownloadError("The voice model has no files in the download list.")
    return items


def start_voice(voice_id: str, start: bool = True) -> str:
    def run(job):
        _fetch_all(job, _voice_files(voice_id))
        with paths.SETTINGS_LOCK:
            s = paths.load_settings()
            s["voice"]["installed"] = True
            s["voice"]["id"] = voice_id
            _drop_entry(s, "voice", voice_id)
            paths.save_settings(s)
        _set(job, file=None)
    return _new_job("voice", voice_id, run, *_known(lambda: _voice_files(voice_id)), start=start)
