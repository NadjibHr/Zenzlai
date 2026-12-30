"""Start and stop the local model engine (llama.cpp's llama-server).

Only one model runs at a time. We own the child process and stop it by its PID,
never by program name, so any other copy of llama-server on this computer is left alone.

Author: Zenzlawi
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import paths

IS_WINDOWS = os.name == "nt"
DEFAULT_PORT = 8792
POLL_S = 0.25
RETRY_PAUSE_S = 2.0          # pause before the single retry after a crash while loading
GRACEFUL_S = 5.0             # time given to the engine to exit on its own before it is forced
CACHE_RAM_MIB = "2048"       # normal memory for earlier conversations; the engine's own default is 8 GB
HELP_TIMEOUT_S = 10          # stop() waits for a start(), so this one must be short

_lock = threading.RLock()
_abort = threading.Event()   # set by stop() so a start() that is still loading gives up at once
_proc = None                 # subprocess.Popen of our engine
_model_id = None             # model served by _proc once it answered /health
_loading_id = None           # model being loaded right now
_loaded = (None, False)      # what _proc was started with: the engine, and whether the picture part was with it
_port = DEFAULT_PORT
_log_path = None
_flags_cache = {}            # engine command -> the options it knows
_spawns = 0                  # number of engine processes started since import (the tuner counts its budget with it)


# ---------------------------------------------------------------- small helpers

def _settings():
    try:
        return paths.load_settings() or {}
    except Exception:
        return {}


def _engine_port(settings=None):
    s = settings if settings is not None else _settings()
    try:
        return int((s.get("ports") or {}).get("engine") or DEFAULT_PORT)
    except (TypeError, ValueError):
        return DEFAULT_PORT


def _logs_dir():
    root = paths.data_root()
    if root is None:
        return None
    d = Path(root) / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _pid_file():
    d = _logs_dir()
    return d / "engine.pid" if d else None


def engine_number(tag):
    """b13548 -> 13548, and 0 for anything else."""
    m = re.fullmatch(r"b(\d{1,9})", tag) if isinstance(tag, str) else None
    return int(m[1]) if m else 0


def _engine_id(settings):
    e = settings.get("engine") or {}
    return e.get("tag"), e.get("dir")


def reads_pictures(entry, settings):
    """An engine that is older than the picture part of a model ends when it gets it."""
    return engine_number((settings.get("engine") or {}).get("tag")) >= engine_number(entry.get("mmproj_engine"))


def engine_command(settings=None):
    """The command that starts the engine, as a list, or None when it is not installed.

    LOCALAI_ENGINE_CMD (a JSON list) replaces the real binary, for tests."""
    raw = os.environ.get("LOCALAI_ENGINE_CMD")
    if raw:
        try:
            cmd = json.loads(raw)
            if isinstance(cmd, list) and cmd and all(isinstance(x, str) for x in cmd):
                return cmd
        except ValueError:
            pass
        return None
    s = settings if settings is not None else _settings()
    try:
        exe = paths.engine_binary(s)
    except Exception:
        exe = None
    if exe is None or not Path(exe).is_file():
        return None
    return [str(exe)]


def parse_help(text):
    """Every option name that starts a line at column 0 in llama-server's --help."""
    flags = set()
    for line in text.splitlines():
        if not re.match(r"-{1,2}[A-Za-z]", line):
            continue
        head = re.split(r"(?<=[^,\s])\s{2,}", line.rstrip(), maxsplit=1)[0]   # "-c,    --ctx-size N   text"
        for part in head.split(","):
            tok = part.strip().split(" ")[0]
            if re.fullmatch(r"-{1,2}[A-Za-z][\w-]*", tok):
                flags.add(tok)
    return flags


def supported_flags(timeout=60):
    """Options the installed engine accepts (read once from --help; nothing is loaded)."""
    cmd = engine_command()
    if not cmd:
        return set()
    key = tuple(cmd)
    if key in _flags_cache:
        return set(_flags_cache[key])
    kw = {"creationflags": 0x08000000} if IS_WINDOWS else {}     # CREATE_NO_WINDOW
    try:
        out = subprocess.run(cmd + ["--help"], capture_output=True, text=True, errors="replace",
                             timeout=timeout, stdin=subprocess.DEVNULL, **kw)
        flags = parse_help((out.stdout or "") + "\n" + (out.stderr or ""))
    except Exception:
        flags = set()
    if flags:
        _flags_cache[key] = flags
    return set(flags)


def _known_options(args):
    """Saved settings without the options that this engine does not have: one of them would stop the model from starting."""
    known, keep, out = supported_flags(HELP_TIMEOUT_S), True, []
    if not known:
        return args
    for a in args:
        if re.match(r"-{1,2}[A-Za-z]", str(a)):
            keep = str(a).split("=")[0] in known
        if keep:
            out.append(a)
    return out


def devices(cmd, timeout=60):
    """The graphics cards this engine finds, by name. None when it does not start."""
    kw = {"creationflags": 0x08000000} if IS_WINDOWS else {}     # CREATE_NO_WINDOW
    try:
        out = subprocess.run(cmd + ["--list-devices"], capture_output=True, text=True, errors="replace",
                             timeout=timeout, stdin=subprocess.DEVNULL, **kw)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode:
        return None
    return re.findall(r"^\s+([A-Za-z]+\d+): ", (out.stdout or "") + "\n" + (out.stderr or ""), re.M)


def _cache_limit(args):
    """The limit for models whose settings were saved before the catalogue had it. Only when the engine lists the
    option: one that it does not know would stop every model from starting."""
    if any(str(a).split("=")[0] in ("--cache-ram", "-cram") for a in args) or "--cache-ram" not in supported_flags(HELP_TIMEOUT_S):
        return []
    return ["--cache-ram", CACHE_RAM_MIB]


def _resolve_exe(name):
    """Absolute, normalised path of the program that will actually run."""
    p = Path(name)
    if not p.is_absolute():
        found = shutil.which(name)
        if found:
            p = Path(found)
    try:
        p = p.resolve()
    except OSError:
        pass
    return os.path.normcase(str(p))


def _http(path, port, timeout=2.0):
    """(status, parsed JSON or None). status 0 when nothing answers."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        e.close()
        return e.code, None
    except Exception:
        return 0, None


def _served_alias(port):
    code, data = _http("/v1/models", port)
    if code != 200 or not isinstance(data, dict):
        return None
    try:
        return data["data"][0]["id"]
    except (KeyError, IndexError, TypeError):
        return None


def context_limit():
    """The largest memory window the running model was made for, or None when the engine does not say."""
    try:
        return int(_http("/v1/models", _port)[1]["data"][0]["meta"]["n_ctx_train"]) or None
    except (KeyError, IndexError, TypeError, ValueError):
        return None


# ---------------------------------------------------------------- process identity (orphan check)

def _pid_exe(pid):
    """Full path of the program running as `pid`, or None if unknown / not running."""
    if IS_WINDOWS:
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                       wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
            k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            h = k32.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return None
            try:
                code = wintypes.DWORD()
                if k32.GetExitCodeProcess(h, ctypes.byref(code)) and code.value != 259:  # STILL_ACTIVE
                    return None
                buf = ctypes.create_unicode_buffer(32768)
                size = wintypes.DWORD(len(buf))
                if not k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                    return None
                return buf.value
            finally:
                k32.CloseHandle(h)
        except Exception:
            return None
    try:
        out = subprocess.run(["ps", "-p", str(int(pid)), "-o", "comm="], capture_output=True,
                             text=True, timeout=5)
    except Exception:
        return None
    name = out.stdout.strip()
    return name or None


def _same_program(pid, recorded_exe):
    """True only when `pid` runs exactly the program we recorded (full path, not just the name)."""
    actual = _pid_exe(pid)
    if not actual or not recorded_exe:
        return False
    return _resolve_exe(actual) == _resolve_exe(recorded_exe)


def _pid_alive(pid):
    if IS_WINDOWS:
        return _pid_exe(pid) is not None       # never os.kill(pid, 0) on Windows: it terminates
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _kill_pid(pid, proc=None):
    """Stop one process tree by PID: politely first, then forced."""
    pid = int(pid)
    if IS_WINDOWS:
        if proc is not None:
            # our own child has no window, so a polite close request is ignored: terminate() it
            try:
                proc.terminate()
            except OSError:
                pass
            if _wait_gone(pid, proc, 2.0):
                return
        else:
            # an orphan: ask politely first (taskkill without /F), then force
            try:
                polite = subprocess.run(["taskkill", "/PID", str(pid), "/T"], capture_output=True,
                                        timeout=15, creationflags=0x08000000).returncode == 0
            except (OSError, subprocess.SubprocessError):
                polite = False
            if polite and _wait_gone(pid, proc, GRACEFUL_S):
                return
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=15,
                           creationflags=0x08000000)
        except (OSError, subprocess.SubprocessError):
            pass
        if not _wait_gone(pid, proc, GRACEFUL_S) and proc is not None:
            try:
                proc.kill()
            except OSError:
                pass
            _wait_gone(pid, proc, 2)
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except OSError:
        pass
    if _wait_gone(pid, proc, GRACEFUL_S):
        return
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass
    _wait_gone(pid, proc, 3)


def _wait_gone(pid, proc, seconds):
    end = time.time() + seconds
    while time.time() < end:
        if proc is not None:
            if proc.poll() is not None:
                return True
        elif not _pid_alive(pid):
            return True
        time.sleep(0.1)
    return proc.poll() is not None if proc is not None else not _pid_alive(pid)


def _write_pid(proc, exe):
    pf = _pid_file()
    if pf is None:
        return
    try:
        tmp = pf.with_suffix(".tmp")
        tmp.write_text(json.dumps({"pid": proc.pid, "exe": exe, "model_id": _loading_id,
                                   "port": _port, "started": time.time()}), encoding="utf-8")
        os.replace(tmp, pf)
    except OSError:
        pass


def _clear_pid():
    pf = _pid_file()
    if pf is not None:
        try:
            pf.unlink()
        except OSError:
            pass


def _cleanup_orphan():
    """Stop an engine left running by an earlier session that crashed, using logs/engine.pid.

    Only done when that PID still runs the very program we started then."""
    pf = _pid_file()
    if pf is None or not pf.is_file():
        return
    try:
        info = json.loads(pf.read_text(encoding="utf-8"))
        pid = int(info["pid"])
        exe = info.get("exe")
    except (OSError, ValueError, KeyError, TypeError):
        _clear_pid()
        return
    if _proc is not None and _proc.pid == pid:
        return
    if _same_program(pid, exe):
        _kill_pid(pid)
    _clear_pid()


# ---------------------------------------------------------------- public API

def base_url():
    return f"http://127.0.0.1:{_engine_port()}"


def running():
    """Id of the model our engine is serving, or None. Never waits for a load in progress."""
    proc, mid = _proc, _model_id
    if proc is not None and mid is not None and proc.poll() is None:
        return mid
    return None


def serves(model_id, pictures=False):
    """The model is loaded the way it is needed now: by the engine in use, and with a big picture part only for pictures."""
    if running() != model_id:
        return False
    s = _settings()
    entry = (s.get("models") or {}).get(model_id) or {}
    return _loaded[0] == _engine_id(s) and (not entry.get("mmproj_on_demand") or _loaded[1] == bool(pictures))


def with_pictures():
    return running() is not None and _loaded[1]


def loading():
    """Id of the model being loaded right now, or None."""
    return _loading_id


def spawn_count():
    return _spawns


def last_log_tail(n=20):
    p = _log_path
    if p is None:
        d = _logs_dir()
        p = d / "engine.log" if d else None
    if p is None or not Path(p).is_file():
        return []
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            return [line.rstrip("\r\n") for line in f.readlines()[-n:]]
    except OSError:
        return []


def stop():
    """Stop the engine we started (and any orphan of ours from a crashed session)."""
    _abort.set()                 # a start() still waiting for the model gives up now
    with _lock:
        _stop_locked()
        _cleanup_orphan()


def _stop_locked():
    global _proc, _model_id
    proc, _proc, _model_id = _proc, None, None
    if proc is not None:
        if proc.poll() is None:
            _kill_pid(proc.pid, proc)
        try:
            proc.wait(timeout=1)
        except Exception:
            pass
        _close_log(proc)
        _clear_pid()


def _close_log(proc):
    f = getattr(proc, "_localai_log", None)
    if f is not None:
        try:
            f.close()
        except OSError:
            pass


def _result(ok, t0, error=None):
    return {"ok": ok, "seconds": round(time.time() - t0, 1),
            "log": str(_log_path) if _log_path else "", "error": error}


def start(model_id, extra_args=None, args_override=None, timeout=300, should_abort=None, retry=True, pictures=False):
    """Load `model_id` and wait until it answers. Never raises for a failed start.

    `should_abort` (optional, callable) is polled while loading; when it returns True the
    load is stopped (the tuner uses it so a cancel never waits for a full load). `retry`: start
    once more after a crash while loading. `pictures`: with the picture part, also when it is so big that it
    is left out otherwise ("mmproj_on_demand")."""
    global _proc, _model_id, _loading_id, _port, _log_path, _spawns, _loaded
    t0 = time.time()
    with _lock:
        _abort.clear()
        try:
            _stop_locked()
            _cleanup_orphan()
            settings = _settings()
            _port = _engine_port(settings)
            root = paths.data_root()
            if root is None:
                return _result(False, t0, "No storage folder has been chosen yet.")
            model = (settings.get("models") or {}).get(model_id)
            if not model:
                return _result(False, t0, "This model is not installed.")
            cmd = engine_command(settings)
            if not cmd:
                return _result(False, t0, "The AI engine is not installed yet.")
            weights = Path(root) / model.get("file", "")
            if not model.get("file") or not weights.is_file():
                return _result(False, t0, "The model file is missing. Download the model again.")
            args = ["-m", str(weights)]
            able = reads_pictures(model, settings)
            if pictures and model.get("mmproj") and not able:
                return _result(False, t0, "Pictures need a newer engine with this model. Update the engine in Settings.")
            if model.get("mmproj") and able and (pictures or not model.get("mmproj_on_demand")):
                mm = Path(root) / model["mmproj"]
                if not mm.is_file():
                    return _result(False, t0, "The image-reading part of this model is missing. "
                                              "Download the model again.")
                args += ["--mmproj", str(mm)]
            args += ["--alias", model.get("alias") or model_id, "--host", "127.0.0.1", "--port", str(_port)]
            args += list(args_override if args_override is not None else _known_options(model.get("args") or []))
            args += list(extra_args or [])
            alias = model.get("alias") or model_id

            if _http("/health", _port, timeout=1)[0] != 0:
                return _result(False, t0, f"Another program is already using port {_port}. "
                                          "Close it, or change the engine port in the settings.")

            logs = _logs_dir()
            _log_path = logs / "engine.log"
            _loading_id = model_id
            args += _cache_limit(args)
            tries = 0
            while True:
                tries += 1
                proc = _spawn(cmd + args, tries)
                if proc is None:
                    return _result(False, t0, "The AI engine could not be started on this computer.")
                _proc, _loaded = proc, (_engine_id(settings), bool(pictures))
                _spawns += 1
                _write_pid(proc, _resolve_exe(cmd[0]))
                outcome = _wait_ready(proc, alias, t0, timeout, should_abort)
                if outcome == "ready":
                    _model_id = model_id
                    return _result(True, t0)
                if outcome == "died" and retry and tries < 2 and not _aborted(should_abort) and time.time() - t0 < timeout:
                    _stop_locked()
                    time.sleep(RETRY_PAUSE_S)     # often a driver hiccup right after another model unloaded
                    if not _aborted(should_abort):
                        continue
                _stop_locked()
                if outcome == "aborted" or _aborted(should_abort):
                    return _result(False, t0, "Loading was stopped.")
                if outcome == "died":
                    return _result(False, t0, "The model stopped while loading. It may not fit in this "
                                              "computer's memory with these settings.")
                return _result(False, t0, f"The model did not finish loading within {int(timeout)} seconds.")
        except Exception as e:  # never raise for a failed start
            try:
                _stop_locked()
            except Exception:
                pass
            return _result(False, t0, f"The model could not be started ({type(e).__name__}).")
        finally:
            _loading_id = None


def _spawn(argv, attempt):
    try:
        log = open(_log_path, "w" if attempt == 1 else "a", encoding="utf-8", errors="replace")
    except OSError:
        log = subprocess.DEVNULL
    if log is not subprocess.DEVNULL:
        log.write(f"--- start, attempt {attempt}: {' '.join(argv)}\n")
        log.flush()
    kw = dict(stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, cwd=str(Path(argv[0]).parent)
              if Path(argv[0]).is_absolute() else None)
    if IS_WINDOWS:
        kw["creationflags"] = 0x08000000 | 0x00000200      # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    try:
        proc = subprocess.Popen(argv, **kw)
    except OSError as e:
        if log is not subprocess.DEVNULL:
            log.write(f"--- could not start: {e}\n")
            log.close()
        return None
    proc._localai_log = log if log is not subprocess.DEVNULL else None
    return proc


def _aborted(should_abort):
    if _abort.is_set():
        return True
    try:
        return bool(should_abort and should_abort())
    except Exception:
        return False


def _wait_ready(proc, alias, t0, timeout, should_abort=None):
    """'ready', 'died', 'aborted' or 'timeout'."""
    while time.time() - t0 < timeout:
        if _aborted(should_abort):
            return "aborted"
        if proc.poll() is not None:
            return "died"
        code, data = _http("/health", _port, timeout=2)
        if code == 200 and isinstance(data, dict) and data.get("status") == "ok":
            # ready only if our own child is alive and the server reports our model
            if proc.poll() is None and _served_alias(_port) == alias:
                return "ready"
        time.sleep(POLL_S)
    return "timeout"
