"""Versions of the engine (llama.cpp): the one in use, a newer one to propose, and the way back to the one before.

A newer one comes from two places: the list of this Zenzlai (catalog.json), and once a day the public release page of
llama.cpp. Only its real releases count, never the daily builds. Nothing is sent with the question.

settings["engine"] is the version in use, ["engine_before"] the one before it, and ["engine_check"] holds
on (the switch), at (when the page last answered), found (its newest release) and not_now (a version that was turned down).

Author: Zenzlawi
"""
import json
import os
import re
import threading
import time
import urllib.request

import download
import paths
from runner import engine_number as number

API = "https://api.github.com/repos/ggml-org/llama.cpp/releases/"
FILES = "https://github.com/ggml-org/llama.cpp/releases/download/"
DAY_S = 24 * 3600
RETRY_S = 3600
TIMEOUT_S = 10
MAX_BYTES = 4_000_000
NAMES = {"cuda": ("llama-{tag}-bin-win-cuda-{v}-x64.zip", "cudart-llama-bin-win-cuda-{v}-x64.zip"),
         "vulkan": ("llama-{tag}-bin-win-vulkan-x64.zip",), "cpu": ("llama-{tag}-bin-win-cpu-x64.zip",),
         "metal": ("llama-{tag}-bin-macos-arm64.tar.gz",)}

_WAIT = {"until": 0, "failed": False}
_ASKING = threading.Lock()


def _saved(s: dict) -> dict:
    c = s.get("engine_check")
    return c if isinstance(c, dict) else {}


def _now(s: dict) -> dict:
    e = s.get("engine")
    return e if isinstance(e, dict) else {}


def _change(**kw) -> None:
    with paths.SETTINGS_LOCK:
        s = paths.load_settings()
        s["engine_check"] = {**_saved(s), **kw}
        paths.save_settings(s)


def _size(assets) -> int:
    return sum(int(a["size_bytes"]) for a in assets)


def newest(s: dict, cat: dict) -> dict | None:
    """The newest version that is newer than the one in use, or None."""
    backend, engine, found = s.get("backend"), cat.get("engine") or {}, _saved(s).get("found")
    choices = [(engine.get("tag"), (engine.get("assets") or {}).get(backend), None)]
    if isinstance(found, dict) and found.get("backend") == backend:
        choices.append((found.get("tag"), found.get("assets"), found.get("date")))
    best = None
    for tag, assets, date in choices:
        try:
            if number(tag) > number(best["tag"] if best else _now(s).get("tag")) and assets:
                best = {"tag": tag, "date": date, "size_bytes": _size(assets)}
        except (TypeError, KeyError, ValueError):
            continue
    return best


def _before(s: dict) -> dict | None:
    """The version before this one, when its files are still here."""
    b = s.get("engine_before")
    if not isinstance(b, dict) or not download.engine_folder(b.get("dir")):
        return None
    return b if paths.engine_binary({"engine": b}) else None


def payload(s: dict, cat: dict) -> dict:
    c, back, job = _saved(s), _before(s), download.engine_job() or {}
    offer = newest(s, cat) if paths.engine_binary(s) else None
    if offer and back and offer["tag"] == back["tag"]:
        offer = None
    return {"tag": _now(s).get("tag"), "back": back["tag"] if back else None, "check": c.get("on") is not False,
            "at": c.get("at") if isinstance(c.get("at"), (int, float)) else None, "checking": _ASKING.locked(), "failed": _WAIT["failed"],
            "job": job["state"] if job.get("state") in ("running", "paused") else None, "error": job.get("error") if job.get("state") == "error" else None,
            "offer": {**offer, "quiet": c.get("not_now") == offer["tag"]} if offer else None}


def not_now(tag) -> None:
    if not number(tag):
        raise ValueError("That is not a version of the engine.")
    _change(not_now=tag)


def set_check(on: bool) -> None:
    _change(on=bool(on))


def go_back() -> None:
    """Changes places with the version before. The newer one stays here, and is not proposed again."""
    with paths.SETTINGS_LOCK:
        s = paths.load_settings()
        b = _before(s)
        if not b:
            raise ValueError("The engine from before is not here any more.")
        s["engine_before"] = {**_now(s), "backend": s.get("backend")}
        s["engine"] = {"tag": b.get("tag"), "dir": b["dir"]}
        s["backend"] = b.get("backend") or s.get("backend")
        paths.save_settings(s)


# ------------------------------------------------------------- the release page

def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": download.USER_AGENT})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
        return r.read(MAX_BYTES)


def _pick(release: dict, backend: str, tag: str, listed) -> list:
    """The files of this version for this computer. LookupError when one is missing, has no checksum or lies elsewhere."""
    here = {a["name"]: a for a in release["assets"]}
    versions = [""]
    if backend == "cuda":      # a graphics driver runs every CUDA of the same first number
        want = re.search(r"cuda-(\d+)\.(\d+)-", " ".join(a["url"] for a in listed or []))
        found = [m for n in here if (m := re.fullmatch(rf"llama-{tag}-bin-win-cuda-(\d+)\.(\d+)-x64\.zip", n)) and want and m[1] == want[1]]
        if not found:
            raise LookupError("no files for this CUDA")
        best = max(found, key=lambda m: (m[2] == want[2], int(m[2])))
        versions = [f"{best[1]}.{best[2]}"]
    out = []
    for name in NAMES[backend]:
        a = here[name.format(tag=tag, v=versions[0])]
        m = re.fullmatch(r"sha256:([0-9a-f]{64})", a.get("digest") or "")
        if not m or not a["browser_download_url"].startswith(f"{FILES}{tag}/") or not int(a["size"]) > 0:
            raise LookupError("a file cannot be checked")
        out.append({"url": a["browser_download_url"], "size_bytes": int(a["size"]), "sha256": m[1]})
    return out


def _look(s: dict) -> dict | None:
    """The newest real release, when it is newer than what this computer has or could have from the list."""
    engine, backend = download.load_catalog().get("engine") or {}, s.get("backend")
    latest = json.loads(_get(API + "latest"))
    if latest.get("prerelease") is not False:
        return None
    note = next(a for a in latest["assets"] if a["name"] == "nightly-tag.txt")["browser_download_url"]
    if not note.startswith(FILES):
        return None
    tag = _get(note).decode("utf-8", "replace").strip()
    if number(tag) <= max(number(engine.get("tag")), number(_now(s).get("tag"))):
        return None
    assets = _pick(json.loads(_get(f"{API}tags/{tag}")), backend, tag, (engine.get("assets") or {}).get(backend))
    return {"tag": tag, "date": str(latest.get("published_at"))[:10], "backend": backend, "assets": assets}


def check() -> bool:
    """Asks the release page now. False when it could not be reached; what was known before stays then."""
    if not _ASKING.acquire(blocking=False):
        return True
    try:
        s = paths.load_settings()
        try:
            found = _look(s)
        except (LookupError, StopIteration, TypeError, AttributeError, ValueError):      # it answered, but not with files for this computer
            found = None
        _change(at=int(time.time()), found=found)
        _WAIT.update(until=0, failed=False)
        return True
    except OSError:
        _WAIT.update(until=time.time() + RETRY_S, failed=True)
        return False
    finally:
        _ASKING.release()


def due(s: dict) -> bool:
    c, now = _saved(s), time.time()
    at = c.get("at") if isinstance(c.get("at"), (int, float)) else 0
    return (c.get("on") is not False and not os.environ.get("LOCALAI_ENGINE_CMD") and paths.engine_binary(s) is not None
            and now >= _WAIT["until"] and abs(now - at) >= DAY_S and not download.engine_open())


def soon(s: dict) -> None:
    """Asks in the background when a day has passed."""
    try:
        if due(s) and not _ASKING.locked():
            threading.Thread(target=check, name="engine-check", daemon=True).start()
    except Exception:                                # the page works without an answer
        pass
