"""Locations and configuration files for Zenzlai.

PACKAGE_DIR/state/config.json  -> {"data_root": "<absolute path>"}; the desktop window names another folder in ZENZLAI_STATE
<data root>/settings.json      -> installed engine, models, ports, voice

Environment overrides (used by tests):
  LOCALAI_DATA_ROOT  - data folder, wins over config.json
  LOCALAI_ENGINE_CMD - JSON list used instead of the real llama-server binary
"""

import copy
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
PACKAGE_DIR = APP_DIR.parent
STATE_DIR = Path(os.environ.get("ZENZLAI_STATE") or PACKAGE_DIR / "state")
CONFIG_FILE = STATE_DIR / "config.json"
CATALOG_FILE = APP_DIR / "catalog.json"

SETTINGS_NAME = "settings.json"

# Every writer must hold this lock around read-modify-write of settings.json.
SETTINGS_LOCK = threading.RLock()
_CONFIG_LOCK = threading.RLock()

DEFAULT_SETTINGS = {
    "version": 1,
    "ports": {"ui": 8791, "engine": 8792},
    "backend": None,
    "engine": {"tag": None, "dir": None},
    "voice": {"installed": False, "enabled": True, "id": None},
    "models": {},
}


def is_windows() -> bool:
    return sys.platform.startswith("win")


def is_macos() -> bool:
    return sys.platform == "darwin"


def default_data_root() -> Path:
    return Path.home() / "Zenzlai-data"


_DAMAGED = {}                # file path -> plain note shown on the page and in the report


def keep_damaged(path: Path) -> None:
    """A file that exists but cannot be read is about to be replaced by an empty one:
    keep one copy as <name>.damaged (an older copy is never overwritten) and note it once."""
    path = Path(path)
    if str(path) in _DAMAGED:
        return
    copy = path.with_name(path.name + ".damaged")
    try:
        if not copy.exists():
            shutil.copyfile(path, copy)
        kept = f" A copy of the damaged file was kept next to it as {copy.name}."
    except OSError:
        kept = ""
    _DAMAGED[str(path)] = (f"The file {path.name} was damaged and could not be read, so it was started "
                           f"again empty.{kept}")


def note_damaged(path: Path, text: str) -> None:
    """The same kind of note for a file that is not started again empty."""
    _DAMAGED[str(path)] = text


def warnings() -> list[str]:
    """Plain notes about damaged files found since the program started."""
    return list(_DAMAGED.values())


PATIENCE_S = 1.0


def patiently(do):
    """Windows refuses a file that another program has open (a virus scanner, a backup), mostly for a moment only."""
    end = time.monotonic() + PATIENCE_S
    while True:
        try:
            return do()
        except PermissionError:
            if time.monotonic() > end:
                raise
            time.sleep(0.05)


def read_text(path: Path) -> str | None:
    """None when the file is missing. OSError when it is there but cannot be read: taken for an empty one, it would be
    written over by the next change."""
    try:
        return patiently(lambda: Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, NotADirectoryError):
        return None


def _read_json(path: Path):
    """Parsed JSON, or None when the file is missing. A damaged file is kept aside (see keep_damaged)."""
    try:
        text = read_text(path)
        return None if text is None else json.loads(text)
    except ValueError:
        keep_damaged(path)
        return None


def atomic_write_json(path: Path, data) -> None:
    """Write JSON to a temp file in the same folder, then replace the target."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        patiently(lambda: os.replace(tmp, path))
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- config

def load_config() -> dict:
    with _CONFIG_LOCK:
        data = _read_json(CONFIG_FILE)
    return data if isinstance(data, dict) else {}


def save_config(cfg: dict) -> None:
    with _CONFIG_LOCK:
        atomic_write_json(CONFIG_FILE, cfg)


def data_root() -> Path | None:
    env = os.environ.get("LOCALAI_DATA_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    value = load_config().get("data_root")
    if not value:
        return None
    return Path(value).expanduser()


# -------------------------------------------------------------- settings

def default_settings() -> dict:
    return copy.deepcopy(DEFAULT_SETTINGS)


def settings_file() -> Path | None:
    root = data_root()
    return root / SETTINGS_NAME if root else None


def _merge_defaults(data: dict) -> dict:
    out = default_settings()
    for key, value in data.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            merged = dict(out[key])
            merged.update(value)
            out[key] = merged
        else:
            out[key] = value
    return out


def load_settings() -> dict:
    """Settings from the data root, or the default skeleton if missing. OSError when they cannot be read now (see read_text)."""
    path = settings_file()
    if path is None:
        return default_settings()
    with SETTINGS_LOCK:
        data = _read_json(path)
        if data is not None and not isinstance(data, dict):
            keep_damaged(path)
    if not isinstance(data, dict):
        return default_settings()
    return _merge_defaults(data)


def save_settings(settings: dict) -> None:
    path = settings_file()
    if path is None:
        raise RuntimeError("No data folder has been chosen yet.")
    with SETTINGS_LOCK:
        atomic_write_json(path, settings)


# ------------------------------------------------------------- helpers

def resolve(rel: str | None) -> Path | None:
    """Turn a data-root-relative path (forward slashes) into an absolute Path."""
    root = data_root()
    if not rel or root is None:
        return None
    p = Path(rel)
    return p if p.is_absolute() else root.joinpath(*rel.split("/"))


def engine_name() -> str:
    return "llama-server.exe" if is_windows() else "llama-server"


def engine_binary(settings: dict) -> Path | None:
    """Path of the installed llama-server, or None if it is not there."""
    engine = (settings or {}).get("engine") or {}
    folder = resolve(engine.get("dir"))
    if folder is None or not folder.is_dir():
        return None
    direct = folder / engine_name()
    if direct.is_file():
        return direct
    for candidate in folder.rglob(engine_name()):
        if candidate.is_file():
            return candidate
    return None


def engine_command(settings: dict) -> list[str] | None:
    """Command used to start the engine: LOCALAI_ENGINE_CMD if set, else the binary."""
    env = os.environ.get("LOCALAI_ENGINE_CMD")
    if env:
        try:
            cmd = json.loads(env)
        except ValueError:
            cmd = None
        if isinstance(cmd, list) and cmd and all(isinstance(c, str) for c in cmd):
            return cmd
    binary = engine_binary(settings)
    return [str(binary)] if binary else None
