"""Local web server for the interface: setup wizard, chat and Models page.

Listens on 127.0.0.1 only. Serves the files in web/ and the JSON API described in the build contracts.
Run with the package's Python:  python app/server.py [--no-browser] [--port N] [--desktop]
With --desktop it is started by the desktop window: it prints ZENZLAI_READY <port> or ZENZLAI_FAILED <text>,
and stops when its standard input closes, which also happens when the window's program dies.
Closing the window or pressing Ctrl+C stops the loaded model.
"""
import datetime
import http.client
import json
import mimetypes
import os
import re
import shutil
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))
WEB_DIR = APP_DIR / "web"

import paths          # noqa: E402  (sibling modules, found through APP_DIR on sys.path)
import hardware       # noqa: E402
import recommend      # noqa: E402
import download       # noqa: E402
import runner         # noqa: E402
import tuner          # noqa: E402
import quiz           # noqa: E402
import chat           # noqa: E402
import catalogue      # noqa: E402
import custom         # noqa: E402
import environments   # noqa: E402
import conversations  # noqa: E402
import engines        # noqa: E402

CATALOG_PATH = APP_DIR / "catalog.json"          # tests and the demo may point this at a fixture
DEFAULT_PORT = 8791
MAX_BODY = 200 * 1024 * 1024
LOAD_LOCK = threading.Lock()
LOADING = {"model_id": None}
DESKTOP = False
ERRORS = deque(maxlen=30)
_HW = {"key": None, "at": 0.0, "value": None}
_CATALOG = {"mtime": None, "value": None}
MIN_AUDIO_BYTES = 2000


# ------------------------------------------------------------------ small helpers

def note_error(message):
    ERRORS.append(f"{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  {message}")


class ApiError(Exception):
    def __init__(self, message, code=400, **extra):
        super().__init__(message)
        self.message, self.code, self.extra = message, code, extra


def settings():
    try:
        return paths.load_settings() or {}
    except Exception as e:                           # a damaged file must not take the page down
        note_error(f"settings could not be read: {type(e).__name__}: {e}")
        return {}


def data_root():
    try:
        return paths.data_root()
    except Exception:
        return None


def builtin_catalog():
    f = Path(CATALOG_PATH)
    try:
        m = f.stat().st_mtime
    except OSError:
        raise ApiError("The model catalogue is missing from this installation. Download the package again.", 500)
    if _CATALOG["mtime"] != m or _CATALOG.get("path") != str(f):
        try:
            _CATALOG["value"] = catalogue.read_builtin(f)
        except (OSError, ValueError):
            raise ApiError("The model catalogue is damaged. Download the package again.", 500)
        _CATALOG["mtime"], _CATALOG["path"] = m, str(f)
    return _CATALOG["value"]


def catalog():
    """Built-in models followed by the ones added from Hugging Face (see catalogue.py)."""
    return catalogue.merge(builtin_catalog(), catalogue.custom_models())


def free_mb(path):
    try:
        p = Path(path)
        while not p.exists() and p != p.parent:
            p = p.parent
        return int(shutil.disk_usage(p).free // (1024 * 1024))
    except Exception:
        return 0


def hw(refresh=False):
    """Hardware, detected at most once a minute per data root; free disk space is always live."""
    root = data_root()
    key = str(root)
    if refresh or _HW["key"] != key or time.time() - _HW["at"] > 60 or _HW["value"] is None:
        try:
            _HW["value"] = hardware.detect(root)
        except Exception as e:
            note_error(f"hardware detection failed: {type(e).__name__}: {e}")
            _HW["value"] = {"os": "unknown", "cpu": {}, "ram_mb": 0, "gpu": {"vendor": "none", "name": "", "vram_mb": 0},
                            "backend": "cpu", "disk": {"path": str(root or ""), "free_mb": 0}, "forced": False}
        _HW["key"], _HW["at"] = key, time.time()
    value = dict(_HW["value"])
    disk = dict(value.get("disk") or {})
    disk["free_mb"] = free_mb(root or disk.get("path") or Path.home()) + download.removed_bytes() // 1048576      # given up when a download needs it
    value["disk"] = disk
    return value


def model_by_id(cat, model_id):
    return next((m for m in cat.get("models", []) if m.get("id") == model_id), None)


def memory_note(model, variant_id, h, measured):
    """What an installed model leaves free, in words, or None when that is enough or not known. A measured value counts, not the estimate."""
    left, ram = measured.get("ram_free_mb"), h.get("ram_mb")
    if left is not None and ram and h.get("backend") != "metal":
        return recommend.ram_measured(left, ram, measured.get("date"))
    try:
        variant = next(v for v in model["variants"] if v["id"] == variant_id)
        return recommend.evaluate_variant(model, variant, h)["ram_note"]
    except Exception:                                 # not in the catalogue any more, or an entry changed by hand
        return None


def picture_part(e, model, s):
    """(what is missing before this model reads pictures, size of the download): "engine", "add" or None."""
    listed = next((v for v in model.get("variants") or [] if v.get("id") == e.get("variant_id")), {}).get("mmproj") or {}
    if not e.get("mmproj") and not listed:
        return None, 0
    if not runner.reads_pictures(e if e.get("mmproj") else {"mmproj_engine": listed.get("min_engine")}, s):
        return "engine", 0
    return (None, 0) if e.get("mmproj") else ("add", int(listed.get("size_bytes") or 0))


def installed_models(s=None):
    s = settings() if s is None else s
    known = {}
    try:
        known = {m["id"]: m for m in catalog().get("models", [])}
    except ApiError:
        pass
    out, h = [], hw()
    for mid, e in (s.get("models") or {}).items():
        meas = e.get("measured") or {}
        q = e.get("quality")
        cm = known.get(mid) or {}
        thinks = bool(cm.get("thinking", True))
        missing, part_bytes = picture_part(e, cm, s)
        out.append({"model_id": mid, "name": cm.get("name") or mid,
                    "roles": [r for r in e.get("roles") or [] if r != "vision" or missing is None],
                    "custom": catalogue.is_custom(cm), "repo": ((cm.get("source") or {}).get("repo") if catalogue.is_custom(cm) else None),
                    "uncensored": bool(e.get("uncensored")), "vision": bool(e.get("vision")) and missing is None,
                    "pictures": missing, "pictures_bytes": part_bytes, "on_demand": bool(e.get("mmproj_on_demand")),
                    "thinking": thinks,
                    "thinking_caps": {c: thinking_fields(e, True, c)["thinking_budget_tokens"] for c in THINKING_CAPS} if thinks else None,
                    "tuned": bool(e.get("tuned")), "ctx": e.get("ctx"), "gen_tps": meas.get("gen_tps"), "intelligence": cm.get("intelligence"),
                    "quality": q if isinstance(q, dict) and q else None,
                    # extras used by the Models page
                    "variant_id": e.get("variant_id"), "ram_note": memory_note(cm, e.get("variant_id"), h, meas), "tried": len(e.get("trials") or []), "prompt_tps": meas.get("prompt_tps"), "load_s": meas.get("load_s"),
                    "quiz_tests": {"offered": quiz.offered_tests(e), "default": quiz.default_tests(e)}})
    return out


def tried_payload(model_id):
    """What the optimiser tried for an installed model. An earlier version saved no reasons ("kept" and "why" are missing then)."""
    model_id = unquote(model_id)
    e = (settings().get("models") or {}).get(model_id)
    if e is None:
        raise ApiError("This model is not installed.", 404)
    return {"model_id": model_id, "date": (e.get("measured") or {}).get("date"),
            "trials": [{k: v for k, v in t.items() if k != "args"} for t in e.get("trials") or []]}


THINKING_CAPS = {"short": 4096, "long": 16384}     # thinking tokens per answer for the chat's Thinking choice


def thinking_fields(entry, can_think, choice):
    """Engine fields for the chat's Thinking choice (off, short, long; anything else is short)."""
    if not can_think:
        return {}
    if choice == "off":
        return {"reasoning_effort": "none", "chat_template_kwargs": {"enable_thinking": False}}   # two switches: templates differ in which one they read
    cap = THINKING_CAPS["long" if choice == "long" else "short"]
    args = [str(a) for a in entry.get("args") or []]
    if choice != "long" and "--reasoning-budget" in args:
        try:
            own = int(args[args.index("--reasoning-budget") + 1])
        except (IndexError, ValueError):
            own = 0
        if own > 0:                                   # small models are started with a lower cap because they think forever
            cap = min(cap, own)
    cap = min(cap, ctx_of(entry) // 2)                # the other half of the memory window stays for the conversation and the answer
    return {"thinking_budget_tokens": max(1, cap)}


def ctx_of(entry):
    try:
        return int(entry.get("ctx") or 8192)
    except (TypeError, ValueError):
        return 8192


# ------------------------------------------------------------------ the model's file actions in the chat (see environments.py)

TOOL_CALLS_MAX, BAD_CALLS_MAX = 25, 3
MSG_NO_FILES = "This model cannot work with files by itself. Attach files instead, or choose another model."
MSG_TOO_MANY = (f"The model used {TOOL_CALLS_MAX} file actions for this message, so it was stopped. "
                "Send another message to let it go on.")
MSG_REFUSED_PICTURE = "The model did not accept the request. If a picture was attached, this model may not read pictures."
MSG_REFUSED_FULL = ("The model did not accept the request. Its memory may be full: compact the conversation or start a new one. "
                    "If it keeps happening, this model may not work with files by itself: attach files instead.")
CUT_MARK = "\n[cut: file too long for the model's memory]"


def has_picture(messages):
    return any(isinstance(m, dict) and isinstance(m.get("content"), list) and "image_url" in json.dumps(m["content"]) for m in messages)


def _error_text(e):
    try:
        return e.read(4000).decode("utf-8", "replace")
    except Exception:
        return ""


def cut(text, limit):
    return text if len(text) <= limit else text[:max(0, limit - len(CUT_MARK))] + CUT_MARK


def tool_calls_used(messages):
    """File actions since the person's last message: counted from the conversation itself, so nothing is kept between requests."""
    last = max((i for i, m in enumerate(messages) if isinstance(m, dict) and m.get("role") == "user"), default=-1)
    return sum(1 for m in messages[last + 1:] if isinstance(m, dict) and m.get("role") == "tool")


def flatten_tools(messages):
    """Tool calls and their results as plain text, for a request without tools (switched off, or the summary of Compact)."""
    if not any(isinstance(m, dict) and (m.get("role") == "tool" or m.get("tool_calls")) for m in messages):
        return messages
    out = []
    for m in messages:
        if isinstance(m, dict) and m.get("role") == "tool":
            m = {"role": "user", "content": "Result of a file action:\n" + str(m.get("content") or "")}
        elif isinstance(m, dict) and m.get("tool_calls"):
            calls = [c.get("function") or {} for c in m["tool_calls"] if isinstance(c, dict)]
            said = [m.get("content") or ""] + [f"[file action: {f.get('name')} {f.get('arguments')}]" for f in calls if isinstance(f, dict)]
            m = {"role": "assistant", "content": "\n".join(s for s in said if s)}
        prev = out[-1] if out else None
        if (isinstance(prev, dict) and isinstance(m, dict) and prev.get("role") == m.get("role")
                and isinstance(prev.get("content"), str) and isinstance(m.get("content"), str)):
            out[-1] = dict(prev, content=prev["content"] + "\n\n" + m["content"])     # two in a row from the same side read as one
        else:
            out.append(m)
    return out


def can_think(mid):
    try:
        return bool((model_by_id(catalog(), mid) or {}).get("thinking", True))
    except ApiError:
        return True


def engine_present(s):
    try:
        return bool(paths.engine_command(s))
    except Exception:
        return False


def download_jobs():
    try:
        return list(download.all_jobs())
    except Exception:
        return []


def tune_jobs():
    try:
        return list(tuner.all_jobs())
    except Exception:
        return []


def quiz_jobs():
    try:
        return list(quiz.all_jobs())
    except Exception:
        return []


def busy_state():
    try:
        if tuner.busy():
            return "tuning"
    except Exception:
        pass
    try:
        if quiz.busy():
            return "testing"
    except Exception:
        pass
    if any(j.get("state") == "running" for j in download_jobs()):
        return "downloading"
    return None


def refuse_while_busy(then):
    """409 while optimising or a quality test uses the model engine. `then` ends the sentence."""
    b = busy_state()
    if b == "tuning":
        raise ApiError("Optimising is running. Wait for it to finish, or cancel it, " + then, 409)
    if b == "testing":
        raise ApiError("A quality test is running. Wait for it to finish, or stop it, " + then, 409)


def refuse_while_engine_changes():
    """409: what is measured or tested must run on one engine from beginning to end."""
    if any(j.get("kind") == "engine" and j.get("state") == "running" for j in download_jobs()):
        raise ApiError("The engine is being updated. Wait for it to finish, or pause it, then try again.", 409)


def refuse_while_replaced(ids):
    """409 while another version of one of these models is downloaded: the results of the old one would be saved for the new one."""
    if any(download.job_of(i) == "running" for i in ids):
        raise ApiError("Another version of this model is being downloaded. Wait for it to finish, or pause it, then try again.", 409)


def downloads_payload():
    open_jobs = [j for j in download_jobs() if j.get("state") in ("running", "paused")]
    total = sum(j.get("total_bytes") or 0 for j in open_jobs)
    done = sum(j.get("done_bytes") or 0 for j in open_jobs)
    paused = sum(j["state"] == "paused" for j in open_jobs)
    return {"running": len(open_jobs) - paused, "paused": paused, "percent": min(100, done * 100 // total) if total else 0}


def state_payload():
    s = settings()
    root = data_root()
    models = installed_models(s)
    phase = "ready" if (root is not None and models and engine_present(s)) else "setup"
    v = s.get("voice") or {}
    try:
        running = runner.running()
    except Exception:
        running = None
    engines.soon(s)
    try:
        default_root = str(paths.default_data_root())
    except Exception:
        default_root = ""
    return {
        "phase": phase,
        "desktop": DESKTOP,
        "data_root": None if root is None else str(root),
        "default_root": default_root,
        "hardware": hw(),
        "running": running,
        "with_pictures": runner.with_pictures(),
        "running_old_engine": running is not None and not runner.serves(running, runner.with_pictures()),
        "loading": LOADING["model_id"],
        "voice": {"installed": bool(v.get("installed")), "enabled": bool(v.get("enabled", True)), "loaded": chat.is_loaded(),
                  "id": v.get("id")},
        "installed": models,
        "engine": engine_present(s),
        "engine_update": engine_payload(s),
        "downloads": downloads_payload(),
        "removed": [m for m in download.removed() if m["model_id"] not in (s.get("models") or {})],
        "thinking_caps": THINKING_CAPS,
        "busy": busy_state(),
        "warnings": paths.warnings(),
        "conversations": {"keep": conversations.choice(s), "stamp": conversations.STAMP["n"]},
    }


def engine_payload(s=None):
    try:
        cat = catalog()
    except ApiError:
        cat = {}
    return engines.payload(settings() if s is None else s, cat)


def catalog_payload():
    cat = catalog()
    h = hw()
    s = settings()
    try:
        evaluation = recommend.evaluate(cat, h)
    except Exception as e:
        note_error(f"recommend.evaluate failed: {type(e).__name__}: {e}")
        raise ApiError("This computer could not be checked against the catalogue. Export the report and send it to the person who gave you this package.", 500)
    by_id = {ev.get("model_id"): ev for ev in evaluation}
    have = s.get("models") or {}
    models = []
    for m in cat.get("models", []):
        item = dict(m)
        item["evaluation"] = by_id.get(m["id"]) or {"model_id": m["id"], "variants": [], "best_quality": None, "fastest": None}
        item["installed_variant"] = (have.get(m["id"]) or {}).get("variant_id")
        models.append(item)
    voice_list = cat.get("voice") or []
    voice = {"choice": None, "size_bytes": 0, "installed": bool((s.get("voice") or {}).get("installed"))}
    if voice_list:
        try:
            choice = recommend.voice_choice(cat, h)
        except Exception:
            choice = voice_list[0]["id"]
        entry = next((x for x in voice_list if x.get("id") == choice), voice_list[0])
        voice.update(choice=entry["id"], size_bytes=_voice_bytes(entry), label=entry.get("label"))
    backend = (s.get("backend") if engine_present(s) else None) or h.get("backend") or "cpu"
    assets = ((cat.get("engine") or {}).get("assets") or {}).get(backend) or []
    engine = {"backend": backend, "installed": engine_present(s), "size_bytes": sum(int(a.get("size_bytes") or 0) for a in assets)}
    return {"hardware": h, "models": models, "smartest": recommend.smartest(cat, evaluation), "starters": recommend.starters(cat, evaluation), "voice": voice, "engine": engine}


def _voice_bytes(entry):
    return int(entry.get("size_bytes") or sum(int(f.get("size_bytes") or 0) for f in entry.get("files", [])))


# ------------------------------------------------------------------ actions

def setup_root(body):
    raw = str(body.get("path") or "").strip().strip('"')
    if raw:
        p = Path(os.path.expandvars(os.path.expanduser(raw)))
    else:
        p = Path(paths.default_data_root())
    if not p.is_absolute():
        raise ApiError("Type the full path of a folder, for example one that starts with a drive letter or a slash.")
    if p.exists() and not p.is_dir():
        raise ApiError("That path is a file, not a folder. Choose a folder.")
    now = data_root()
    moving = now is None or os.path.normcase(os.path.abspath(p)) != os.path.normcase(os.path.abspath(now))
    if moving:
        refuse_while_busy("then choose another folder.")
        if busy_state() == "downloading":             # their files would go to the old folder, their settings to the new one
            raise ApiError("Downloads are running. Pause them, or wait for them to finish, then choose another folder.", 409)
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe = p / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError:
        raise ApiError("This folder cannot be created or written to. Choose another one, or check that the drive is connected.")
    if moving:
        download.purge_removed()                      # they wait in the folder that is left now
    with paths.SETTINGS_LOCK:
        cfg = dict(paths.load_config() or {})
        cfg["data_root"] = str(p)
        paths.save_config(cfg)
    try:
        with paths.SETTINGS_LOCK:
            paths.save_settings(paths.load_settings())
    except Exception as e:
        note_error(f"settings skeleton not written: {type(e).__name__}: {e}")
    _HW["value"] = None
    if moving:
        download.purge_removed()
    restore_downloads()                               # the folder may be one that Zenzlai used before
    root = data_root() or p
    return {"ok": True, "data_root": str(root), "free_mb": free_mb(root)}


def restore_downloads():
    try:
        download.restore_jobs()
    except Exception as e:
        note_error(f"unfinished downloads not listed: {type(e).__name__}: {e}")


def stop_our_model():
    try:
        runner.stop()
    except Exception as e:
        note_error(f"runner.stop failed: {type(e).__name__}: {e}")


def remove_model_files(model_id):
    if LOADING["model_id"] == model_id:
        raise ApiError("This model is being loaded. Wait until it is ready, then remove it.", 409)
    if runner.running() == model_id:
        stop_our_model()
    try:
        download.remove_model(model_id)
    except RuntimeError as e:                         # still downloading, loading, or still in use
        raise ApiError(str(e), 409)
    except OSError as e:
        name = f" ({Path(e.filename).name})" if e.filename else ""
        note_error(f"model {model_id} not fully deleted: {type(e).__name__}{name}")
        raise ApiError(f"Some files of this model could not be deleted{name}. "
                       "Close any program that may be using them and try again.", 500)


def restore_model(model_id):
    try:
        download.restore_model(model_id)
    except RuntimeError as e:
        raise ApiError(str(e), 409)
    except OSError as e:
        note_error(f"model {model_id} not put back: {type(e).__name__}")
        raise ApiError("The files of this model could not be put back. Close any program that may be using them and try again.", 500)
    return {"ok": True}


def install(body):
    cat = catalog()
    s = settings()
    wanted = []
    for item in body.get("models") or []:
        m = model_by_id(cat, item.get("model_id"))
        if not m or not any(v.get("id") == item.get("variant_id") for v in m.get("variants", [])):
            raise ApiError("One of the chosen models is not in the catalogue.")
        wanted.append((m["id"], item["variant_id"]))
    if data_root() is None:
        raise ApiError("Choose a storage folder first.")
    refuse_while_busy("before adding models.")
    waiting = {(m["model_id"], m["variant_id"]) for m in download.removed()}
    for mid, vid in wanted:
        if (mid, vid) in waiting:                                # removed a moment ago: its files are still here
            try:
                restore_model(mid)
            except ApiError:                                     # then it is downloaded
                pass
    s = settings()
    job_ids = []
    h = hw()
    todo = [(m, v) for m, v in wanted if ((s.get("models") or {}).get(m) or {}).get("variant_id") != v]
    want_voice = bool(body.get("voice")) and not (s.get("voice") or {}).get("installed") and bool(cat.get("voice"))
    try:
        for mid, vid in todo:                                    # all of them first: nothing starts when one is refused
            download.check_free("model", f"{mid}/{vid}")
        if (wanted or want_voice or s.get("models")) and not engine_present(s):     # also when only the engine failed
            job_ids.append(download.start_engine(h.get("backend") or "cpu"))
        for mid, vid in todo:
            if runner.running() == mid:                          # a new version replaces the files in use
                stop_our_model()
            job_ids.append(download.start_model(mid, vid))
        if want_voice:
            job_ids.append(download.start_voice(recommend.voice_choice(cat, h)))
    except download.DownloadError as e:                          # another version of the same model is not finished
        raise ApiError(str(e), 409)
    return {"job_ids": job_ids}


def custom_lookup(body):
    """Read a Hugging Face repository's files and say which ones fit this computer."""
    try:
        return custom.lookup(body.get("repo"), hw())
    except custom.CustomError as e:
        raise ApiError(e.message, e.code, **e.extra)


def custom_install(body):
    """Add a model from Hugging Face to the catalogue, then download it like any other."""
    if data_root() is None:
        raise ApiError("Choose a storage folder first.")
    refuse_while_busy("before adding models.")
    h = hw()
    try:
        model = custom.prepare(body, h, free_mb=(h.get("disk") or {}).get("free_mb"))
        model = custom.add_entry(model, builtin_catalog())
    except custom.CustomError as e:
        raise ApiError(e.message, e.code, **e.extra)
    out = install({"models": [{"model_id": model["id"], "variant_id": model["variants"][0]["id"]}]})
    return {"model_id": model["id"], "name": model["name"], "job_ids": out["job_ids"]}


def remove_model(model_id):
    """Remove an installed model, or forget a custom one whose download never finished."""
    installed = model_id in (settings().get("models") or {})
    if not installed and not catalogue.is_custom(model_by_id(catalog(), model_id)):
        raise ApiError("That model is not installed.")
    refuse_while_busy("before removing a model.")
    remove_model_files(model_id)
    return {"ok": True}


def cancel_job(job_id):
    if any(j.get("id") == job_id for j in tune_jobs()):
        tuner.cancel(job_id)
    elif any(j.get("id") == job_id for j in quiz_jobs()):
        quiz.cancel(job_id)
    else:
        download.cancel(job_id)
    return {"ok": True}


def pause_job(job_id):
    return {"ok": download.pause(job_id)}


def resume_job(job_id):
    refuse_while_busy("before going on with the download.")
    try:
        return {"ok": download.resume(job_id)}
    except download.DownloadError as e:
        raise ApiError(str(e), 409)


def add_pictures(model_id):
    s = settings()
    e = (s.get("models") or {}).get(model_id)
    if not e:
        raise ApiError("That model is not installed.")
    if picture_part(e, model_by_id(catalog(), model_id) or {}, s)[0] != "add":
        raise ApiError("There is no picture part to add to this model.", 409)
    refuse_while_busy("before adding to a model.")
    try:
        return {"job_ids": [download.start_model(model_id, e["variant_id"])]}
    except download.DownloadError as x:
        raise ApiError(str(x), 409)


def update_engine(tag):
    s = settings()
    offer = engines.newest(s, catalog())
    if not offer or offer["tag"] != tag:
        raise ApiError("This version of the engine is not offered any more. Look for a new one in Settings.", 409)
    refuse_while_busy("before updating the engine.")
    try:
        return {"job_ids": [download.start_engine(f"{s.get('backend')}/{tag}")]}
    except download.DownloadError as e:
        raise ApiError(str(e), 409)


def engine_choice(path, body):
    try:
        if path == "not_now":
            engines.not_now(body.get("tag"))
        elif path == "check":
            if not isinstance(body.get("on"), bool):
                raise ApiError("The choice was not understood.")
            engines.set_check(body["on"])
        elif path == "look":
            engines.check()
        else:
            refuse_while_busy("before changing the engine.")
            refuse_while_engine_changes()
            engines.go_back()
    except ValueError as e:
        raise ApiError(str(e), 409 if path == "back" else 400)
    return engine_payload()


def start_quiz(body):
    mid = body.get("model_id")
    if mid not in (settings().get("models") or {}):
        raise ApiError("That model is not installed.")
    tests = body.get("tests")
    if tests is not None and not isinstance(tests, list):
        raise ApiError("The list of tests was not understood.")
    if tests is not None and not tests:
        raise ApiError("Choose at least one test.")
    strict = body.get("strict", False)          # strict protection for the code test: off unless asked
    if strict is None:
        strict = False
    if not isinstance(strict, bool):
        raise ApiError("The choice for strict protection was not understood.")
    if LOADING["model_id"]:
        raise ApiError("A model is loading for the chat. Try again in a moment.", 409)
    refuse_while_busy("then try again.")
    refuse_while_engine_changes()
    refuse_while_replaced([mid])
    try:
        return {"job_id": quiz.start(mid, tests, strict=strict)}
    except ValueError as e:
        raise ApiError(str(e))
    except Exception as e:
        raise ApiError(str(e) or "The quality test could not start.", 409)


def start_tune(body):
    s = settings()
    have = s.get("models") or {}
    ids = [i for i in (body.get("model_ids") or []) if i in have]
    if not ids:
        ids = [i for i, e in have.items() if not e.get("tuned")]
    if not ids:
        raise ApiError("Every installed model is already optimised.")
    if LOADING["model_id"]:
        raise ApiError("A model is loading for the chat. Try again in a moment.", 409)
    refuse_while_busy("then try again.")
    refuse_while_engine_changes()
    refuse_while_replaced(ids)
    try:
        return {"job_id": tuner.start(ids)}
    except Exception as e:
        raise ApiError(str(e) or "Optimising could not start.", 409)


def set_voice(body):
    enabled = bool(body.get("enabled"))
    with paths.SETTINGS_LOCK:
        s = paths.load_settings()
        v = s.setdefault("voice", {})
        if enabled and not v.get("installed"):
            raise ApiError("Voice input is not installed. Add it from the Models page.", 409)
        v["enabled"] = enabled
        paths.save_settings(s)
    if not enabled:
        chat.unload()
    return {"ok": True, "enabled": enabled}


def pick(body):
    mid, role, note = chat.pick_model(str(body.get("text") or ""), bool(body.get("has_image")), bool(body.get("uncensored")),
                                      installed_models())
    return {"model_id": mid, "role": role, "note": note}


def load_model(body):
    mid, pictures = body.get("model_id"), body.get("pictures") is True
    s = settings()
    if mid not in (s.get("models") or {}):
        raise ApiError("That model is not installed.")
    refuse_while_busy("then try again.")
    with LOAD_LOCK:
        if runner.serves(mid, pictures):
            return {"ok": True, "seconds": 0}
        LOADING["model_id"] = mid
        try:
            r = runner.start(mid, pictures=pictures)
        finally:
            LOADING["model_id"] = None
    if not r.get("ok"):
        detail = r.get("error") or "unknown reason"
        note_error(f"model {mid} did not start: {detail}")
        try:
            tail = list(runner.last_log_tail(15))
        except Exception:
            tail = []
        raise ApiError("The model did not start. Close other programs that use a lot of memory or the graphics card, then try again.",
                       500, detail=detail, log_tail=[scrub(x) for x in tail])
    return {"ok": True, "seconds": r.get("seconds")}


def env_call(fn, *args):
    try:
        return fn(*args)
    except environments.EnvError as e:
        raise ApiError(e.message, e.code)


def talk_call(fn, *args):
    try:
        return fn(*args)
    except conversations.ConversationError as e:
        raise ApiError(e.message, e.code, **e.extra)
    except Exception as e:                            # the name only: the text of an error could hold what was typed, and the report shows it
        note_error(f"conversations failed: {type(e).__name__}")
        raise ApiError("Something went wrong inside the local server.", 500)


def keep_conversations(body):
    talk_call(conversations.choose, body.get("keep"))
    return {"ok": True, "keep": conversations.choice()}


def transcribe(blob):
    s = settings()
    v = s.get("voice") or {}
    if not v.get("installed") or not v.get("id"):
        raise ApiError("Voice input is not installed. Add it from the Models page.", 409)
    if not v.get("enabled", True):
        raise ApiError("Voice input is switched off. Switch it on in Settings first.", 409)
    if len(blob) < MIN_AUDIO_BYTES:
        raise ApiError("The recording was too short.")
    try:
        return chat.transcribe(blob, v["id"], hw())
    except RuntimeError as e:
        raise ApiError(str(e), 500)
    except Exception as e:
        note_error(f"transcription failed: {type(e).__name__}: {e}")
        raise ApiError("The recording could not be turned into text. Try again, or type your prompt.", 500)


# ------------------------------------------------------------------ report

_US = "Us" + "ers"
_GENERIC = [
    re.compile(r"[A-Za-z]:[\\/]+(?:" + _US + r"|Documents and Settings)[\\/]+[^\\/\"'\r\n]+", re.I),
    re.compile(r"(?<![\w.~])/(?:" + _US + r"|home)/[^/\"'\s]+"),
]
_LOGLINE_PRIVATE = re.compile(r'"(?:messages|content|role|prompt)"|<\|im_|prompt\s*[:=]|\bcontent\s*[:=]', re.I)


def _home_variants():
    homes = {str(Path.home()), os.path.expanduser("~")}
    for k in ("USERPROFILE", "HOME"):
        if os.environ.get(k):
            homes.add(os.environ[k])
    extra = set()
    for h in homes:
        try:
            extra.add(str(Path(h).resolve()))
        except OSError:
            pass
        if os.name == "nt":
            try:
                import ctypes
                buf = ctypes.create_unicode_buffer(1024)
                if ctypes.windll.kernel32.GetShortPathNameW(h, buf, 1024):
                    extra.add(buf.value)
            except Exception:
                pass
    return {h for h in homes | extra if h and len(h) > 3}


def scrub(text):
    """Replace the user's home folder (long and short form, either slash style, escaped or not) with ~."""
    text = str(text)
    for h in sorted(_home_variants(), key=len, reverse=True):
        parts = [p for p in re.split(r"[\\/]+", h) if p]
        if not parts:
            continue
        pattern = ("[\\\\/]+" if h[0] in "\\/" else "") + r"[\\/]+".join(re.escape(p) for p in parts)
        text = re.sub(pattern, "~", text, flags=re.I)
    for g in _GENERIC:
        text = g.sub("~", text)
    try:
        import getpass
        user = getpass.getuser()
        if len(user) >= 4:
            text = re.sub(r"\b" + re.escape(user) + r"\b", "user", text, flags=re.I)
    except Exception:
        pass
    return text


def _clean_log(lines, limit):
    out = []
    for ln in lines:
        ln = str(ln).rstrip()
        if not ln or _LOGLINE_PRIVATE.search(ln):
            continue
        out.append(ln[:300])
    return out[-limit:]


def build_report():
    s = settings()
    h = hw(refresh=True)
    root = data_root()
    L = []
    add = L.append
    add("ZENZLAI REPORT")
    add("Generated (UTC): " + datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
    add("No conversation text is included in this file.")
    add("")
    add("== Computer ==")
    cpu, gpu, disk = h.get("cpu") or {}, h.get("gpu") or {}, h.get("disk") or {}
    add(f"System: {h.get('os')} {h.get('os_version', '')} ({h.get('arch', '')})")
    add(f"Processor: {cpu.get('name')}  cores {cpu.get('physical_cores')}/{cpu.get('logical_cores')}  performance cores {cpu.get('performance_cores')}")
    add(f"Memory: {h.get('ram_mb')} MB")
    add(f"Graphics: {gpu.get('vendor')} {gpu.get('name')}  memory {gpu.get('vram_mb')} MB  unified {gpu.get('unified')}")
    add(f"Engine backend: {h.get('backend')}   GPU budget {h.get('gpu_budget_mb')} MB   RAM budget {h.get('ram_budget_mb')} MB")
    add(f"Free disk space: {disk.get('free_mb')} MB   forced profile: {h.get('forced')}")
    for n in h.get("notes") or []:
        add(f"Note: {n}")
    for w in paths.warnings():
        add(f"Warning: {w}")
    add("")
    add("== Storage and engine ==")
    add(f"Data folder: {root}")
    eng = s.get("engine") or {}
    add(f"Engine tag: {eng.get('tag')}   folder: {eng.get('dir')}   backend setting: {s.get('backend')}   present: {engine_present(s)}")
    e = engine_payload(s)
    add(f"Engine before: {e['back']}   looks for new versions: {e['check']}   proposed: {(e['offer'] or {}).get('tag')}")
    add(f"Ports: {s.get('ports')}")
    try:
        add(f"Loaded model: {runner.running()}")
    except Exception:
        add("Loaded model: unknown")
    v = s.get("voice") or {}
    add(f"Voice: installed {v.get('installed')}  enabled {v.get('enabled')}  id {v.get('id')}  loaded in memory {chat.is_loaded()}")
    add(f"Environments: {environments.count()}")        # the number only: never names, instructions, notes or folders
    kept = {True: "kept", False: "not kept", None: "not answered yet"}[conversations.choice(s)]
    add(f"Conversations: {kept}, {conversations.count()}")
    add("")
    add("== Models ==")
    try:
        known = {m.get("id"): m for m in catalog().get("models", [])}
    except ApiError:
        known = {}
    if not s.get("models"):
        add("(none installed)")
    for mid, e in (s.get("models") or {}).items():
        add(f"{mid}: variant {e.get('variant_id')}  file {e.get('file')}  roles {e.get('roles')}  uncensored {e.get('uncensored')}  vision {e.get('vision')}")
        cm = known.get(mid) or {}
        if catalogue.is_custom(cm):
            v = (cm.get("variants") or [{}])[0]
            add(f"    custom model from Hugging Face: repository {v.get('repo')}  file {v.get('file')}"
                f"  image file {(v.get('mmproj') or {}).get('file')}  arch {cm.get('arch')}")
        add(f"    tuned {e.get('tuned')}  context {e.get('ctx')}  measured {e.get('measured')}")
        add(f"    arguments: {' '.join(str(a) for a in e.get('args') or [])}")
        q = e.get("quality") if isinstance(e.get("quality"), dict) else {}
        add("    quality test: " + ("  ".join(
            f"{t} {v.get('score')}/{v.get('total')} ({v.get('date')})"
            + ("" if not isinstance(v.get("strict"), bool) else " protection " + ("on" if v["strict"] else "off"))
            for t, v in q.items() if isinstance(v, dict))
            or "not tested"))
        for t in e.get("trials") or []:
            add(f"    trial: {json.dumps(t, sort_keys=True)}")
    add("")
    add("== Models added from Hugging Face ==")
    customs = [m for m in known.values() if catalogue.is_custom(m)]
    if not customs:
        add("(none)")
    for m in customs:
        v = (m.get("variants") or [{}])[0]
        add(f"{m.get('id')}: repository {v.get('repo')}  file {v.get('file')}  size {v.get('size_bytes')}"
            f"  image file {(v.get('mmproj') or {}).get('file')}  installed {m.get('id') in (s.get('models') or {})}"
            f"  added {(m.get('source') or {}).get('added')}")
    add("")
    add("== Recent jobs ==")
    jobs = download_jobs() + tune_jobs() + quiz_jobs()
    if not jobs:
        add("(none)")
    for j in jobs[-20:]:
        add(f"{j.get('kind')} {j.get('target') or j.get('model_id') or ''}: {j.get('state')}  {j.get('error') or ''}".rstrip())
    add("")
    add("== Recent errors ==")
    if not ERRORS:
        add("(none)")
    for e in ERRORS:
        add(e)
    add("")
    add("== Engine log (last lines) ==")
    try:
        tail = _clean_log(runner.last_log_tail(40), 40)
    except Exception:
        tail = []
    L.extend(tail or ["(empty)"])
    logs = None if root is None else Path(root) / "logs"
    if logs and logs.is_dir():
        for f in sorted(logs.glob("*.log"))[:6]:
            add("")
            add(f"== {f.name} (last lines) ==")
            try:
                L.extend(_clean_log(f.read_text(encoding="utf-8", errors="replace").splitlines()[-60:], 30) or ["(empty)"])
            except OSError:
                add("(unreadable)")
    return scrub("\n".join(L) + "\n")


# ------------------------------------------------------------------ HTTP

MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
        ".svg": "image/svg+xml", ".json": "application/json; charset=utf-8", ".png": "image/png", ".ico": "image/x-icon",
        ".txt": "text/plain; charset=utf-8"}
CSP = ("default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; style-src 'self' 'unsafe-inline'; "
       "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


def static_file(url_path):
    """The file under web/ for this URL path, or None. Nothing outside web/ is ever returned."""
    raw = unquote(urlsplit(url_path).path)
    if "\x00" in raw or "\\" in raw or ":" in raw:
        return None
    parts = [p for p in raw.split("/") if p]
    if any(p in (".", "..") for p in parts):
        return None
    rel = "/".join(parts) or "index.html"
    base = WEB_DIR.resolve()
    try:
        target = (base / rel).resolve()
    except (OSError, ValueError):
        return None
    if not target.is_relative_to(base) or not target.is_file():
        return None
    return target


class Handler(BaseHTTPRequestHandler):
    # HTTP/1.0 (the default): every connection closes after one answer, so the unread body of a refused
    # request can never be read as a second request.
    server_version = "Zenzlai"
    sys_version = ""

    def log_message(self, *a):
        pass

    # --- plumbing
    def _origins(self):
        port = self.server.server_port
        return {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}

    def _refuse(self, text):
        """What was sent is read first: closing before that can cut the connection before the answer arrives."""
        raw = (self.headers.get("Content-Length") or "").strip()
        left = min(int(raw), MAX_BODY) if raw.isascii() and raw.isdigit() else 0
        while left > 0 and (got := self.rfile.read(min(left, 65536))):
            left -= len(got)
        self.send_json({"error": text}, 403)
        return False

    def _guard(self):
        """Refuse requests that did not come from our own page (DNS rebinding, other websites)."""
        host = (self.headers.get("Host") or "").lower()
        if host not in {o[7:] for o in self._origins()}:
            return self._refuse("This address is not allowed.")
        origin = self.headers.get("Origin")
        if self.command != "GET" and origin and origin.lower() not in self._origins():
            return self._refuse("This request did not come from the local page.")
        return True

    def send_bytes(self, data, ctype, code=200, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, obj, code=200):
        self.send_bytes(json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8", code)

    def read_body(self):
        raw = (self.headers.get("Content-Length") or "0").strip()
        if not (raw.isascii() and raw.isdigit()):
            raise ApiError("The request was not understood.")
        n = int(raw)
        if n > MAX_BODY:
            raise ApiError("That upload is too large.", 413)
        return self.rfile.read(n) if n else b""

    def json_body(self):
        raw = self.read_body()
        if not raw:
            return {}
        try:
            v = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise ApiError("The request was not understood.")
        return v if isinstance(v, dict) else {}

    # --- GET
    def do_GET(self):
        if not self._guard():
            return
        path = urlsplit(self.path).path
        try:
            if path == "/api/state":
                self.send_json(state_payload())
            elif path == "/api/catalog":
                self.send_json(catalog_payload())
            elif path == "/api/jobs":
                self.send_json({"jobs": download_jobs() + tune_jobs() + quiz_jobs()})
            elif path == "/api/envs":
                self.send_json({"environments": env_call(environments.load)})
            elif path == "/api/conversations":
                self.send_json({"conversations": talk_call(conversations.listing)})
            elif path.startswith("/api/conversations/"):
                self.send_json(talk_call(conversations.load, path[len("/api/conversations/"):]))
            elif path.startswith("/api/tried/"):
                self.send_json(tried_payload(path[len("/api/tried/"):]))
            elif path == "/api/report":
                self.send_bytes(build_report().encode("utf-8"), "text/plain; charset=utf-8",
                                extra={"Content-Disposition": 'attachment; filename="zenzlai-report.txt"'})
            elif path.startswith("/api/"):
                self.send_json({"error": "not found"}, 404)
            else:
                f = static_file(self.path)
                if f is None:
                    return self.send_json({"error": "not found"}, 404)
                extra = {"Content-Security-Policy": CSP} if f.suffix == ".html" else None
                ctype = MIME.get(f.suffix.lower()) or mimetypes.guess_type(f.name)[0] or "application/octet-stream"
                self.send_bytes(f.read_bytes(), ctype, extra=extra)
        except ApiError as e:
            self.send_json({"error": e.message, **e.extra}, e.code)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            note_error(f"GET {path}: {type(e).__name__}: {e}")
            self.send_json({"error": "Something went wrong inside the local server. Export the report if it keeps happening."}, 500)

    # --- POST
    def do_POST(self):
        if not self._guard():
            return
        path = urlsplit(self.path).path
        try:
            if path == "/api/chat":
                return self.chat_stream(self.json_body())
            if path == "/api/transcribe":
                return self.send_json(transcribe(self.read_body()))
            if path == "/api/stop":                   # the page's Unload button; shutdown and removal call stop_our_model
                self.read_body()
                refuse_while_busy("then unload the model.")
                stop_our_model()
                return self.send_json({"ok": True})
            body = self.json_body()
            if path == "/api/setup/root":
                out = setup_root(body)
            elif path == "/api/install":
                out = install(body)
            elif path == "/api/jobs/cancel":
                out = cancel_job(body.get("job_id"))
            elif path == "/api/jobs/pause":
                out = pause_job(body.get("job_id"))
            elif path == "/api/jobs/resume":
                out = resume_job(body.get("job_id"))
            elif path == "/api/tune":
                out = start_tune(body)
            elif path == "/api/quiz":
                out = start_quiz(body)
            elif path == "/api/models/remove":
                out = remove_model(body.get("model_id"))
            elif path == "/api/models/restore":
                out = restore_model(body.get("model_id"))
            elif path == "/api/models/pictures":
                out = add_pictures(body.get("model_id"))
            elif path == "/api/engine/update":
                out = update_engine(body.get("tag"))
            elif path in ("/api/engine/not_now", "/api/engine/check", "/api/engine/look", "/api/engine/back"):
                out = engine_choice(path.rsplit("/", 1)[1], body)
            elif path == "/api/custom/lookup":
                out = custom_lookup(body)
            elif path == "/api/custom/install":
                out = custom_install(body)
            elif path == "/api/voice":
                out = set_voice(body)
            elif path == "/api/pick":
                out = pick(body)
            elif path == "/api/load":
                out = load_model(body)
            elif path == "/api/envs/create":
                out = {"environment": env_call(environments.create, body)}
            elif path == "/api/envs/update":
                out = {"environment": env_call(environments.update, body)}
            elif path == "/api/envs/delete":
                env_call(environments.delete, body)
                out = {"ok": True}
            elif path == "/api/envs/files":
                out = env_call(environments.list_files, body.get("id"))
            elif path == "/api/envs/file":
                out = env_call(environments.read_file, body.get("id"), body.get("path"))
            elif path == "/api/envs/apply":            # the person pressed Apply on a change the model asked for
                out = env_call(environments.apply_change, body.get("id"), body.get("name"), body.get("arguments"), body.get("expect"))
            elif path == "/api/envs/undo":
                out = env_call(environments.undo_change, body.get("id"), body.get("token"))
            elif path == "/api/conversations/keep":
                out = keep_conversations(body)
            elif path == "/api/conversations/save":
                out = talk_call(conversations.save, body)
            elif path == "/api/conversations/delete":
                talk_call(conversations.delete, body.get("id"))
                out = {"ok": True}
            elif path == "/api/conversations/delete_all":
                out = {"deleted": talk_call(conversations.delete_all)}
            else:
                return self.send_json({"error": "not found"}, 404)
            self.send_json(out)
        except ApiError as e:
            self.send_json({"error": e.message, **e.extra}, e.code)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            note_error(f"POST {path}: {type(e).__name__}: {e}")
            try:
                self.send_json({"error": "Something went wrong inside the local server. Export the report if it keeps happening."}, 500)
            except Exception:
                pass

    def chat_stream(self, q):
        """Relays the engine's answer. With file actions on, it also runs the model's reading actions and asks the engine
        again, until the model answers in text, asks for a change (the page then shows Apply / Refuse and sends the
        conversation again) or reaches a limit. Its own lines in the stream are `data: {"zenzlai": {...}}`."""
        mid = q.get("model_id")
        entry = (settings().get("models") or {}).get(mid)
        if not entry:
            return self.send_json({"error": "That model is not installed."}, 400)
        refuse_while_busy("then send your message again.")
        if runner.running() != mid:
            return self.send_json({"error": "That model is not loaded. Load it first."}, 409)
        # the environment's text is read here, never taken from the page; the server is the only source of system messages
        env_id = q.get("environment")
        system = env_call(environments.system_message, env_id)
        tools = q.get("tools") is not False and env_call(environments.tools_on, env_id)   # Compact asks without them
        messages = [m for m in (q.get("messages") if isinstance(q.get("messages"), list) else [])
                    if not (isinstance(m, dict) and m.get("role") == "system")]
        if not tools:
            messages = flatten_tools(messages)
        if has_picture(messages) and entry.get("mmproj_on_demand") and not runner.with_pictures():
            return self.send_json({"error": "This model is loaded without its picture part. Load it again, then ask again."}, 409)
        if system:
            messages.insert(0, {"role": "system", "content": system})
        base = {"model": entry.get("alias") or mid, "stream": True,
                "timings_per_token": True, "stream_options": {"include_usage": True},   # token counts for the Details panel
                **thinking_fields(entry, can_think(mid), q.get("thinking"))}
        if tools:
            base["tools"] = environments.TOOLS
        used = tool_calls_used(messages)
        cap = ctx_of(entry) * 4 // 2              # half the memory window, at the page's rough 4 characters per token
        started, bad = False, 0
        try:
            while True:
                req = urllib.request.Request(runner.base_url() + "/v1/chat/completions",
                                             json.dumps(dict(base, messages=messages)).encode("utf-8"), {"Content-Type": "application/json"})
                try:
                    upstream = urllib.request.urlopen(req, timeout=1800)
                except Exception as e:
                    refused = isinstance(e, urllib.error.HTTPError)
                    note_error(f"engine refused the request: HTTP {e.code}" if refused else f"engine unreachable: {type(e).__name__}: {e}")
                    msg = "The model stopped responding. Load it again and retry."
                    if refused:      # only a refusal about tools or the template means the model cannot work with files
                        about_tools = re.search(r"tool|jinja|template", _error_text(e), re.I)
                        msg = (MSG_REFUSED_PICTURE if not tools or has_picture(messages)
                               else MSG_NO_FILES if about_tools else MSG_REFUSED_FULL)
                    return self.event(error=msg) if started else self.send_json({"error": msg}, 502)
                if not started:
                    started = True
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                with upstream:
                    text, calls = self.relay(upstream)
                if not tools or not calls:
                    return
                said = {"role": "assistant", "content": text or None, "tool_calls": calls}
                messages.append(said)
                self.event(add=[said])
                pending, over = [], False
                for c in calls:
                    if used >= TOOL_CALLS_MAX:
                        over = True
                        out = {"text": "Not done: the limit of file actions for one message was reached."}
                    else:
                        used += 1
                        try:
                            args = json.loads(c["function"]["arguments"] or "{}")
                            out = environments.tool_call(env_id, c["function"]["name"], args)
                            bad = 0
                        except (ValueError, environments.BadCall) as e:
                            bad += 1
                            out = {"text": "Error: " + (e.message if isinstance(e, environments.BadCall) else "the arguments are not valid JSON."),
                                   "line": "The model's file request was not understood"}
                        except environments.EnvError as e:      # the environment itself went away
                            out = {"text": "Error: " + e.message}
                    if "pending" in out:
                        pending.append(dict(out["pending"], call_id=c["id"], name=c["function"]["name"], arguments=args))
                        continue
                    result = {"role": "tool", "tool_call_id": c["id"], "content": cut(out["text"], cap)}
                    messages.append(result)
                    self.event(add=[result], line=out.get("line"))
                if pending:
                    return self.event(approve=pending)
                if over:
                    return self.event(end=MSG_TOO_MANY)
                if bad >= BAD_CALLS_MAX:
                    return self.event(end=MSG_NO_FILES)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass                                    # the page pressed Stop: closing upstream stops the engine's answer, and the loop

    def event(self, **kw):
        self.wfile.write(b"data: " + json.dumps({"zenzlai": kw}).encode("utf-8") + b"\n\n")
        self.wfile.flush()

    def relay(self, upstream):
        """Pass the engine's lines on as they come; collect the answer text and the tool calls (streamed in pieces, by index)."""
        text, calls = [], {}
        for raw in upstream:
            self.wfile.write(raw)
            self.wfile.flush()
            if not raw.startswith(b"data:"):
                continue
            try:
                j = json.loads(raw[5:])
                d = j["choices"][0]["delta"]
            except (ValueError, LookupError, TypeError):
                continue
            if not isinstance(d, dict):
                continue
            if isinstance(d.get("content"), str):
                text.append(d["content"])
            for tc in d.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                i = tc.get("index") if isinstance(tc.get("index"), int) else 0
                c = calls.setdefault(i, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                if isinstance(tc.get("id"), str) and tc["id"]:
                    c["id"] = tc["id"]
                fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                for k in ("name", "arguments"):
                    if isinstance(fn.get(k), str):
                        c["function"][k] += fn[k]
        out = [calls[i] for i in sorted(calls)]
        for c in out:
            c["id"] = c["id"] or "call_" + os.urandom(6).hex()     # each result must name its call
        return "".join(text), out


# ------------------------------------------------------------------ start / stop

class QuietServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"      # on Windows it would let a second copy share the port

    def handle_error(self, request, client_address):
        if not issubclass(sys.exc_info()[0] or Exception, (ConnectionError, TimeoutError)):
            note_error(f"request failed: {sys.exc_info()[0].__name__}: {sys.exc_info()[1]}")


def ui_port():
    try:
        return int(((settings().get("ports") or {}).get("ui")) or DEFAULT_PORT)
    except (TypeError, ValueError):
        return DEFAULT_PORT


def make_server(port=None):
    return QuietServer(("127.0.0.1", ui_port() if port is None else port), Handler)


def is_zenzlai(port):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        c.request("GET", "/")
        return (c.getresponse().getheader("Server") or "").startswith(Handler.server_version)
    except (OSError, http.client.HTTPException):
        return False
    finally:
        c.close()


def _stop_when_input_closes(srv):
    try:
        while os.read(0, 4096):       # not sys.stdin: a thread waiting in it can crash Python's exit
            pass
    except OSError:
        pass
    srv.shutdown()


def desktop_main(port=None):
    global DESKTOP
    DESKTOP = True
    port = ui_port() if port is None else port
    # Two copies would use the same engine.pid and stop each other's model.
    if is_zenzlai(port):
        print("ZENZLAI_FAILED Zenzlai is already running in another window. "
              "Close its black window first, then open Zenzlai again.", flush=True)
        return 3
    try:
        srv = make_server(port)
    except OSError:
        srv = make_server(0)
    _install_signals()
    threading.Thread(target=_stop_when_input_closes, args=(srv,), daemon=True).start()
    print(f"ZENZLAI_READY {srv.server_port}", flush=True)
    return serve(srv)


def serve(srv):
    download.purge_removed()
    restore_downloads()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        _stop_once()
        srv.server_close()
        print("Model stopped. Bye.")
    return 0


def shutdown_everything():
    for jobs, cancel in ((tune_jobs, tuner.cancel), (quiz_jobs, quiz.cancel)):     # else they start the engine again
        for j in jobs():
            try:
                cancel(j["id"])
            except Exception as e:
                note_error(f"{j['id']} not cancelled: {type(e).__name__}: {e}")
    stop_our_model()
    download.purge_removed()
    try:
        chat.unload()
    except Exception:
        pass


_CTRL_HANDLER = None          # kept alive for the whole run: ctypes must not free the callback
_STOPPED = {"done": False}


def _stop_once():
    if _STOPPED["done"]:
        return
    _STOPPED["done"] = True
    shutdown_everything()


def _install_signals():
    """Closing the window must stop the loaded model: signals, console close event, and atexit."""
    import atexit
    atexit.register(_stop_once)

    def bye(signum, frame):
        raise KeyboardInterrupt
    for name in ("SIGTERM", "SIGBREAK", "SIGHUP"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, bye)
            except (ValueError, OSError):
                pass
    if os.name == "nt":
        try:
            import ctypes
            global _CTRL_HANDLER
            HandlerRoutine = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)

            def on_console_event(event):       # 2 close, 5 logoff, 6 shutdown: Windows ends the process right after
                _stop_once()
                return 0
            _CTRL_HANDLER = HandlerRoutine(on_console_event)
            ctypes.windll.kernel32.SetConsoleCtrlHandler(_CTRL_HANDLER, True)
        except Exception:
            pass


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    no_browser = "--no-browser" in argv or bool(os.environ.get("LOCALAI_NO_BROWSER"))
    port = None
    if "--port" in argv:
        try:
            port = int(argv[argv.index("--port") + 1])
        except (IndexError, ValueError):
            print("--port needs a number.")
            return 2
    if "--desktop" in argv:
        return desktop_main(port)
    try:
        srv = make_server(port)
    except OSError:
        print("The interface could not start: its port is already in use. Close the other Zenzlai window (or the program using the port) and try again.")
        return 1
    url = f"http://127.0.0.1:{srv.server_port}/"
    _install_signals()
    print(f"Zenzlai is running at {url}\nKeep this window open. Close it (or press Ctrl+C) to quit; the loaded model is stopped.", flush=True)
    if not no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    return serve(srv)


if __name__ == "__main__":
    sys.exit(main())
