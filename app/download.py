"""Background downloads: engine, models and voice files.

One download runs at a time (a single worker thread takes jobs from a queue),
so progress stays readable. Files are written to "<name>.part" and resumed with
an HTTP Range request when a transfer was interrupted. Sizes are checked
against the catalogue. Engine archives (.zip or .tar.gz) are unpacked into
engine/<backend>/ so that llama-server sits at the top of that folder.
"""

import json
import os
import queue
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

_LOCK = threading.RLock()
_JOBS: dict[str, dict] = {}
_ORDER: list[str] = []
_QUEUE: "queue.Queue[str]" = queue.Queue()
_WORKER: threading.Thread | None = None
_CATALOG_OVERRIDE: dict | None = None


class DownloadError(Exception):
    """An error whose message is shown to the user as is."""


class Cancelled(Exception):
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
    # Seconds since the last byte arrived, so the interface can say "waiting for the server"
    # instead of showing a frozen bar.
    tick = job.get("_tick")
    out["idle_s"] = int(time.monotonic() - tick) if job["state"] == "running" and tick else 0
    return out


def status(job_id: str) -> dict | None:
    with _LOCK:
        job = _JOBS.get(job_id)
        return _public(job) if job else None


def all_jobs() -> list:
    with _LOCK:
        return [_public(_JOBS[j]) for j in _ORDER]


def cancel(job_id: str) -> bool:
    with _LOCK:
        job = _JOBS.get(job_id)
        if not job or job["state"] in ("done", "error", "cancelled"):
            return False
        job["_cancel"].set()
        if job["state"] == "queued":
            job["state"] = "cancelled"
        return True


def busy() -> bool:
    with _LOCK:
        return any(_JOBS[j]["state"] in ("queued", "running") for j in _ORDER)


def _new_job(kind: str, target: str, run) -> str:
    global _WORKER
    with _LOCK:
        for jid in _ORDER:  # same thing already waiting or running: reuse it
            j = _JOBS[jid]
            if j["kind"] == kind and j["target"] == target and j["state"] in ("queued", "running"):
                return jid
        jid = uuid.uuid4().hex[:12]
        _JOBS[jid] = {"id": jid, "kind": kind, "target": target, "state": "queued",
                      "file": None, "done_bytes": 0, "total_bytes": 0, "speed_bps": 0,
                      "error": None, "_cancel": threading.Event(), "_run": run}
        _ORDER.append(jid)
        _QUEUE.put(jid)
        if _WORKER is None or not _WORKER.is_alive():
            _WORKER = threading.Thread(target=_worker, name="downloads", daemon=True)
            _WORKER.start()
        return jid


def _worker():
    while True:
        jid = _QUEUE.get()
        with _LOCK:
            job = _JOBS.get(jid)
            if not job or job["state"] != "queued":
                continue
            job["state"] = "running"
            job["_tick"] = time.monotonic()
        try:
            job["_run"](job)
            final, error = "done", None
        except Cancelled:
            final, error = "cancelled", None
        except DownloadError as e:
            final, error = "error", str(e)
        except Exception as e:  # never let the worker die
            final, error = "error", f"Unexpected problem: {e}"
        with _LOCK:
            job["state"], job["error"], job["speed_bps"] = final, error, 0


def _set(job, **kw):
    with _LOCK:
        job.update(kw)


# ------------------------------------------------------------ transfers

def _free_bytes(path: Path) -> int:
    p = Path(path)
    while not p.exists() and p.parent != p:
        p = p.parent
    return shutil.disk_usage(p).free


def _gb(n: int) -> str:
    return f"{n / 1e9:.1f} GB"


def _check_space(folder: Path, needed: int) -> None:
    if needed <= 0:
        return
    free = _free_bytes(folder)
    if free < needed + DISK_MARGIN:
        raise DownloadError(
            f"Not enough free disk space: {_gb(needed + DISK_MARGIN)} needed, "
            f"only {_gb(free)} free on the drive of {folder}. Free some space and try again.")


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
    part = dest.with_name(dest.name + ".part")
    attempts = 0
    last_size = -1
    while True:
        if job["_cancel"].is_set():
            raise Cancelled()
        have = part.stat().st_size if part.exists() else 0
        if have > last_size >= 0:
            attempts = 0  # progress since the last try: give the retries back
        last_size = have
        if expected and have > expected:
            part.unlink()
            have = 0
        if expected and have == expected:
            break
        _check_space(dest.parent, (expected - have) if expected else 0)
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
                _check_space(dest.parent, (expected - have) if expected else 0)
                mode = "ab" if have else "wb"
                t0, b0 = time.monotonic(), have
                with open(part, mode) as f:
                    while True:
                        if job["_cancel"].is_set():
                            raise Cancelled()
                        chunk = resp.read1(CHUNK) if hasattr(resp, "read1") else resp.read(CHUNK)
                        if not chunk:
                            break
                        f.write(chunk)
                        have += len(chunk)
                        dt = time.monotonic() - t0
                        speed = int((have - b0) / dt) if dt > 0.2 else job["speed_bps"]
                        _set(job, done_bytes=base_done + have, speed_bps=speed, _tick=time.monotonic())
        except Cancelled:
            try:
                part.unlink()
            except OSError:
                pass
            raise
        except DownloadError:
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
    os.replace(part, dest)
    _set(job, done_bytes=base_done + size, speed_bps=0)


def _sleep(job, seconds):
    if job["_cancel"].wait(seconds):
        raise Cancelled()


def _fetch_all(job: dict, items: list[tuple[str, Path, int]]) -> None:
    total = sum(s for _, _, s in items)
    _set(job, total_bytes=total, done_bytes=0)
    missing = sum(s for _, d, s in items if not (Path(d).is_file() and Path(d).stat().st_size == s))
    parts = sum(Path(str(d) + ".part").stat().st_size for _, d, _ in items if Path(str(d) + ".part").exists())
    if items:
        _check_space(Path(items[0][1]).parent, max(0, missing - parts))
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
    os.replace(merged, dest)
    shutil.rmtree(staging, ignore_errors=True)


def start_engine(backend: str) -> str:
    def run(job):
        catalog = load_catalog()
        engine = catalog.get("engine") or {}
        assets = (engine.get("assets") or {}).get(backend)
        if not assets:
            raise DownloadError(f"No engine is available for '{backend}' in the download list.")
        root = _root()
        cache = root / "engine" / "_downloads"
        items = [(a["url"], cache / _archive_name(a["url"]), int(a.get("size_bytes") or 0)) for a in assets]
        _fetch_all(job, items)
        if job["_cancel"].is_set():
            raise Cancelled()
        _set(job, file="Unpacking the engine")
        install_archives([d for _, d, _ in items], root / "engine" / backend)
        with paths.SETTINGS_LOCK:
            s = paths.load_settings()
            s["backend"] = backend
            s["engine"] = {"tag": engine.get("tag"), "dir": f"engine/{backend}"}
            paths.save_settings(s)
        shutil.rmtree(cache, ignore_errors=True)
        _set(job, file=None)
    return _new_job("engine", backend, run)


# --------------------------------------------------------------- models

def untuned_entry(model: dict, variant: dict) -> dict:
    """Settings entry for a freshly downloaded, not yet tuned model."""
    mid = model["id"]
    recipe = model.get("recipe") or {}
    ctx = int(recipe.get("min_ctx") or 4096)
    args = list(recipe.get("base_args") or []) + list(recipe.get("sampling") or []) + ["-c", str(ctx)]
    mm = variant.get("mmproj")
    return {
        "variant_id": variant["id"],
        "file": f"models/{mid}/{_local_name(variant['file'])}",
        "mmproj": f"models/{mid}/{_local_name(mm['file'])}" if mm else None,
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


def start_model(model_id: str, variant_id: str) -> str:
    def run(job):
        catalog = load_catalog()
        model = _find_model(catalog, model_id)
        variant = _find_variant(model, variant_id)
        folder = _root() / "models" / model_id
        items = [(hf_url(variant["repo"], variant["file"]), folder / _local_name(variant["file"]),
                  int(variant.get("size_bytes") or 0))]
        mm = variant.get("mmproj")
        if mm:
            items.append((hf_url(mm["repo"], mm["file"]), folder / _local_name(mm["file"]),
                          int(mm.get("size_bytes") or 0)))
        _fetch_all(job, items)
        entry = untuned_entry(model, variant)
        keep = {Path(d).name for _, d, _ in items}
        with paths.SETTINGS_LOCK:
            s = paths.load_settings()
            s.setdefault("models", {})[model_id] = entry
            paths.save_settings(s)
        for f in folder.iterdir():  # files of a previously installed version
            if f.is_file() and f.name not in keep and not f.name.endswith(".part"):
                try:
                    f.unlink()
                except OSError:
                    pass
        _set(job, file=None)
    return _new_job("model", f"{model_id}/{variant_id}", run)


def remove_model(model_id: str) -> None:
    """Delete a model's files and its settings entry. Refuses while it is running or loading.

    Raises OSError (with the file name) when a file cannot be deleted; the settings entry is then kept."""
    try:
        import runner
        if runner.running() == model_id:
            raise RuntimeError("This model is in use. Stop it before removing it.")
        if runner.loading() == model_id:
            raise RuntimeError("This model is being loaded. Wait until it is ready, then stop it before removing it.")
    except ImportError:
        pass
    with _LOCK:
        for jid in _ORDER:
            j = _JOBS[jid]
            if j["kind"] == "model" and j["target"].split("/")[0] == model_id and j["state"] in ("queued", "running"):
                raise RuntimeError("This model is still downloading. Cancel the download first.")
    root = _root()
    folder = root / "models" / model_id
    if folder.exists():
        shutil.rmtree(folder)                       # an error keeps the settings entry: the files are still there
    with paths.SETTINGS_LOCK:
        s = paths.load_settings()
        if model_id in s.get("models", {}):
            del s["models"][model_id]
            paths.save_settings(s)
        if model_id.startswith("custom-"):           # a model added from Hugging Face: forget it too
            import custom
            custom.remove_entry(model_id)


# ---------------------------------------------------------------- voice

def start_voice(voice_id: str) -> str:
    def run(job):
        catalog = load_catalog()
        voice = _find_voice(catalog, voice_id)
        folder = _root() / "voice" / voice_id
        items = [(hf_url(voice["repo"], f["name"]), folder / f["name"], int(f.get("size_bytes") or 0))
                 for f in voice.get("files", [])]
        if not items:
            raise DownloadError("The voice model has no files in the download list.")
        _fetch_all(job, items)
        with paths.SETTINGS_LOCK:
            s = paths.load_settings()
            s["voice"]["installed"] = True
            s["voice"]["id"] = voice_id
            paths.save_settings(s)
        _set(job, file=None)
    return _new_job("voice", voice_id, run)
