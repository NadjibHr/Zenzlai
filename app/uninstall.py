"""Zenzlai - uninstaller.

Removes what installing Zenzlai put on this computer:
  - in the data folder: settings.json, custom_models.json, environments.json
    (never the folders chosen for environments), and inside engine,
    models, voice, logs and conversations only the entries Zenzlai itself creates there (the
    models recorded in its settings, also unfinished downloads and removed models that still wait in
    models/.removed, its engine and voice folders, its log
    files, kept conversations). Each of those five folders, and then the data folder itself, is
    removed only when nothing else is left in it. Anything else stays and is
    listed. Without readable settings, a folder is emptied only when everything
    in it is something Zenzlai creates; otherwise it is left for the person.
  - the Desktop icon "Zenzlai.lnk" (Windows), only if it points to this
    package's Start.cmd
  - the Python that this program's environment used, when the installer
    recorded that it installed uv (state/uv-installed-here). uv itself (its
    programs, its cache and its Python folder) is removed only when it holds
    nothing but that Python; any sign that uv is used for something else
    keeps it.

The package's own .venv and state folders are listed in the plan but are
deleted by Uninstall.cmd / Uninstall.command afterwards, because Python cannot
delete the interpreter it is running from.

Every function takes the paths it works on as parameters, so it can be tested
on temporary folders. Standard library only.

Exit codes: 0 done, 1 something could not be removed, 2 cancelled,
3 Zenzlai is still running, 4 refused for safety.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

EXIT_OK, EXIT_FAILED, EXIT_CANCELLED, EXIT_RUNNING, EXIT_REFUSED = 0, 1, 2, 3, 4

DEFAULT_UI_PORT = 8791
SHORTCUT_NAME = "Zenzlai.lnk"
UV_MARKER = "uv-installed-here"

# Files at the top of the data folder that Zenzlai writes (removed as they are).
DATA_FILES = (
    ("settings.json", "Your Zenzlai settings"),
    ("custom_models.json", "Your list of custom models"),
    # only this file goes: the folders chosen for environments are never read, scanned or deleted
    ("environments.json", "Your environments (names, instructions and memory notes)"),
)
# Folders at the top of the data folder that Zenzlai fills. Only the entries Zenzlai creates
# inside them are removed (see known_entries), then the folder itself if it is empty.
DATA_FOLDERS = ("engine", "models", "voice", "logs", "conversations")
KNOWN_NAMES = {name.lower() for name, _ in DATA_FILES} | set(DATA_FOLDERS)

# What download.py and runner.py create (read from their code; keep in step with them):
#   engine/<backend>/, engine/<backend>-<version>/, the same with .unpack (unpacking), engine/_downloads/ (archives)
#   logs/engine.log, logs/engine.pid, logs/engine.tmp (the pid file being written)
#   conversations/<id>.json, its pictures, damaged copies and unfinished writes (conversations.py)
ENGINE_BACKENDS = ("cuda", "vulkan", "cpu", "metal")
ENGINE_EXTRA = ("_downloads",)
ENGINE_VERSION = re.compile(r"(cuda|vulkan|cpu|metal)-b\d+(\.unpack)?")
LOG_FILES = ("engine.log", "engine.pid", "engine.tmp")
CONVERSATION_FILE = re.compile(r"[0-9a-f]{16}(?:\.json(?:\.damaged|\.[a-z0-9_]+\.tmp)?|-[0-9]+\.pic)")
FOLDER_LABELS = {
    "engine": "The engine (the program that runs the AI models)",
    "models": "The downloaded AI models",
    "voice": "The voice (speech recognition) files",
    "logs": "The log files",
    "conversations": "Your kept conversations",
}

_REPARSE_LINK_TAGS = (0xA000000C, 0xA0000003)   # Windows symlink, junction


def is_windows() -> bool:
    return sys.platform.startswith("win")


# ------------------------------------------------------------------ small helpers

def fmt_size(n) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return "%d B" % n if unit == "B" else "%.1f %s" % (n, unit)
        n /= 1024.0
    return "0 B"


def short(path, home) -> str:
    """Path as shown to the user: the home folder is written as ~."""
    p = Path(path)
    try:
        rel = p.relative_to(Path(home))
    except ValueError:
        return str(p)
    return "~" + (os.sep + str(rel) if str(rel) != "." else "")


def norm(path) -> str:
    """Absolute, link-resolved, case-normalised form used only for comparisons."""
    try:
        real = os.path.realpath(str(path))
    except OSError:
        real = os.path.abspath(str(path))
    return os.path.normcase(os.path.abspath(real))


def is_inside(child, parent) -> bool:
    """True when child is parent or lies below it (both compared after normalising)."""
    c, p = Path(norm(child)).parts, Path(norm(parent)).parts
    return len(c) >= len(p) and c[:len(p)] == p


def same_path(a, b) -> bool:
    return norm(a) == norm(b)


def _link_stat(st) -> bool:
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    if attrs & 0x400:   # FILE_ATTRIBUTE_REPARSE_POINT
        return getattr(st, "st_reparse_tag", 0) in _REPARSE_LINK_TAGS
    return False


def is_link(path) -> bool:
    """Symlink or Windows junction. Never follows it."""
    try:
        return _link_stat(os.lstat(str(path)))
    except OSError:
        return False


def dir_size(path) -> int:
    """Total size of the files below path. Links are not followed and count as 0."""
    total = 0
    stack = [str(path)]
    while stack:
        cur = stack.pop()
        try:
            entries = list(os.scandir(cur))
        except OSError:
            continue
        for e in entries:
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if _link_stat(st):
                continue
            if stat.S_ISDIR(st.st_mode):
                stack.append(e.path)
            else:
                total += st.st_size
    return total


def item_size(path) -> int:
    try:
        st = os.lstat(str(path))
    except OSError:
        return 0
    if _link_stat(st):
        return 0
    if stat.S_ISDIR(st.st_mode):
        return dir_size(path)
    return st.st_size


# ------------------------------------------------------------------ deleting

def _remove_link(path, failures):
    try:
        os.unlink(path)
        return
    except OSError:
        pass
    try:
        os.rmdir(path)
    except OSError as e:
        failures.append((path, e))


def _remove_file(path, failures):
    try:
        os.unlink(path)
        return
    except PermissionError:
        try:
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            os.unlink(path)
            return
        except OSError as e:
            failures.append((path, e))
            return
    except FileNotFoundError:
        return
    except OSError as e:
        failures.append((path, e))


def remove_tree(path, failures=None) -> list:
    """Delete a file, a link or a folder tree. A link is removed itself and never entered.

    Returns the list of (path, error) that could not be removed."""
    if failures is None:
        failures = []
    path = str(path)
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return failures
    except OSError as e:
        failures.append((path, e))
        return failures
    if _link_stat(st):
        _remove_link(path, failures)
    elif stat.S_ISDIR(st.st_mode):
        try:
            names = os.listdir(path)
        except OSError as e:
            failures.append((path, e))
            return failures
        for n in names:
            remove_tree(os.path.join(path, n), failures)
        try:
            os.rmdir(path)
        except OSError as e:
            failures.append((path, e))
    else:
        _remove_file(path, failures)
    return failures


def running_from(folder) -> bool:
    """True when this Python itself lives inside folder (its files are in use)."""
    for p in {sys.prefix, sys.base_prefix, sys.executable}:
        if p and is_inside(p, folder):
            return True
    return False


# ------------------------------------------------------------------ safety checks

def check_data_root(root, package_dir, home, protected=None) -> list:
    """Reasons why root must not be cleaned. An empty list means it is acceptable.

    protected: {"Desktop": Path, ...} folders that must never be treated as the data folder."""
    problems = []
    raw = Path(str(root))
    if not raw.is_absolute():
        return ["The data folder is not a full path (%s)." % raw]
    if len(raw.parts) < 2:
        problems.append("The data folder is a drive or a top-level folder (%s)." % raw)
    real = norm(raw)
    if len(Path(real).parts) < 2 or real == norm(raw.anchor):
        problems.append("The data folder is the root of a drive.")
    if real == norm(home):
        problems.append("The data folder is your personal (home) folder.")
    for name, folder in (protected or {}).items():
        if real == norm(folder):
            problems.append("The data folder is your %s folder itself." % name)
    if same_path(package_dir, raw) or is_inside(package_dir, raw):
        problems.append("The data folder is the program folder or a folder that contains it.")
    elif is_inside(raw, package_dir):
        problems.append("The data folder is inside the program folder.")
    if is_inside(home, raw) and real != norm(home):
        problems.append("The data folder contains your personal (home) folder.")
    if is_link(raw):
        problems.append("The data folder is a link (shortcut) to another place.")
    return problems


def check_uv_dir(path, package_dir, home, data_root=None, protected=None) -> list:
    """Reasons why a folder reported by uv must not be deleted."""
    problems = []
    p = Path(str(path))
    if not p.is_absolute():
        return ["not a full path"]
    parts = Path(norm(p)).parts
    if len(p.parts) < 3 or len(parts) < 3:
        problems.append("too close to the top of the drive")
    if norm(p) == norm(home) or is_inside(home, p):
        problems.append("it is or contains your home folder")
    for name, folder in (protected or {}).items():
        if norm(p) == norm(folder):
            problems.append("it is your %s folder" % name)
    if is_inside(package_dir, p) or is_inside(p, package_dir):
        problems.append("it overlaps the program folder")
    if data_root is not None and (is_inside(data_root, p) or is_inside(p, data_root)):
        problems.append("it overlaps the data folder")
    names = [x.lower() for x in p.parts[-2:]]
    if "uv" not in names:
        problems.append("it is not in a folder named uv")
    if is_link(p):
        problems.append("it is a link")
    return problems


# ------------------------------------------------------------------ the plan

@dataclass
class Item:
    kind: str            # data | data_folder | shortcut | uv_dir | uv_python | uv_bin | package
    label: str
    path: Path
    size: int = 0
    link: bool = False
    action: str = "remove"   # remove (Python does it) | script (the launcher does it)


@dataclass
class Plan:
    package_dir: Path
    home: Path
    data_root: object = None             # Path or None
    items: list = field(default_factory=list)
    strangers: list = field(default_factory=list)   # names in the data folder that stay
    left: list = field(default_factory=list)         # (what, why) things deliberately kept
    problems: list = field(default_factory=list)     # safety refusals; non-empty = do nothing
    uv_exe: object = None
    uv_bin_dirs: list = field(default_factory=list)
    uv_python_dir: object = None                     # uv's Python folder, when it was checked
    uv_full: bool = False                            # True: uv itself goes (cache clean, programs)
    data_root_exists: bool = False
    allowed: set = field(default_factory=set)        # exact paths the plan may delete (see key())
    kept_inside: list = field(default_factory=list)  # (folder, [names]) kept inside engine/models/...
    unchecked: list = field(default_factory=list)    # folders left whole: settings missing or unreadable
    data_keeps: bool = False                         # something in the data folder stays

    def total(self) -> int:
        return sum(i.size for i in self.items if i.action in ("remove", "script"))


def read_data_root(package_dir):
    """The data folder recorded by the installer (state/config.json), or None."""
    try:
        with open(Path(package_dir) / "state" / "config.json", "r", encoding="utf-8") as f:
            value = json.load(f).get("data_root")
    except (OSError, ValueError, AttributeError):
        return None
    if not value or not isinstance(value, str):
        return None
    return Path(value).expanduser()


def key(path) -> str:
    """Absolute, case-normalised form of a path WITHOUT resolving links (a link is its own item)."""
    return os.path.normcase(os.path.abspath(str(path)))


def _read_json(path):
    """(data, True) when path holds valid JSON, else (None, False)."""
    try:
        with open(str(path), "r", encoding="utf-8") as f:
            return json.load(f), True
    except (OSError, ValueError):
        return None, False


def _plain_name(name) -> bool:
    """A single folder or file name: no separators, no drive, not . or .."""
    return (isinstance(name, str) and name not in ("", ".", "..") and "/" not in name
            and "\\" not in name and ":" not in name and "\0" not in name)


def _models_folder(rel):
    """'models/<id>/<file>' (relative, forward slashes) -> '<id>', anything else -> None."""
    if not isinstance(rel, str) or rel.startswith(("/", "\\")) or ":" in rel:
        return None
    parts = rel.replace("\\", "/").split("/")
    if len(parts) >= 3 and parts[0] == "models" and _plain_name(parts[1]) \
            and all(_plain_name(p) for p in parts[2:]):
        return parts[1]
    return None


def known_entries(data_root, package_dir):
    """What Zenzlai creates inside its folders, and whether settings.json was readable.

    Returns ({folder: set of entry names}, settings_ok). Models come only from settings.json (the
    folders of the recorded model files and of unfinished downloads) and custom_models.json, plus .removed; voices from the catalogue and the
    settings; engine, log and conversation names are fixed by the program."""
    root = Path(data_root)
    settings, ok = _read_json(root / "settings.json")
    if not isinstance(settings, dict):
        settings, ok = {}, False
    known = {"engine": set(ENGINE_BACKENDS) | set(ENGINE_EXTRA) | {b + ".unpack" for b in ENGINE_BACKENDS},
             "models": {".removed"}, "voice": set(), "logs": set(LOG_FILES), "conversations": set()}
    try:
        known["conversations"] = {n for n in os.listdir(str(root / "conversations")) if CONVERSATION_FILE.fullmatch(n)}
    except OSError:                                         # none were kept
        pass
    try:
        known["engine"] |= {n for n in os.listdir(str(root / "engine")) if ENGINE_VERSION.fullmatch(n)}
    except OSError:
        pass
    models = settings.get("models")
    if isinstance(models, dict):
        for entry in models.values():
            if isinstance(entry, dict):
                for k in ("file", "mmproj"):
                    name = _models_folder(entry.get(k))
                    if name:
                        known["models"].add(name)
    downloads = settings.get("downloads")
    for d in downloads if isinstance(downloads, list) else []:
        if isinstance(d, dict) and d.get("kind") == "model" and isinstance(d.get("target"), str):
            name, _, version = d["target"].partition("/")
            if _plain_name(name) and _plain_name(version):
                known["models"].add(name)
    custom, _ = _read_json(root / "custom_models.json")
    if isinstance(custom, dict) and isinstance(custom.get("models"), list):
        for m in custom["models"]:
            if isinstance(m, dict) and _plain_name(m.get("id")):
                known["models"].add(m["id"])
    engine = settings.get("engine")
    if isinstance(engine, dict) and isinstance(engine.get("dir"), str):
        parts = engine["dir"].replace("\\", "/").split("/")
        if len(parts) == 2 and parts[0] == "engine" and _plain_name(parts[1]):
            known["engine"].add(parts[1])
    catalog, _ = _read_json(Path(package_dir) / "app" / "catalog.json")
    if isinstance(catalog, dict) and isinstance(catalog.get("voice"), list):
        for v in catalog["voice"]:
            if isinstance(v, dict) and _plain_name(v.get("id")):
                known["voice"].add(v["id"])
    voice = settings.get("voice")
    if isinstance(voice, dict) and _plain_name(voice.get("id")):
        known["voice"].add(voice["id"])
    return known, ok


def _same_name(a, b) -> bool:
    return os.path.normcase(a) == os.path.normcase(b)


def _plan_data_folder(plan, name, known, settings_ok):
    """Add the items for one of DATA_FOLDERS, or note why it stays."""
    root = plan.data_root
    folder = root / name
    if not os.path.lexists(str(folder)):
        return
    label = FOLDER_LABELS[name]
    if is_link(folder):
        # A link: only the link itself is removed, never what it points to.
        plan.items.append(Item("data", label, folder, 0, True))
        plan.allowed.add(key(folder))
        return
    if not folder.is_dir():
        plan.data_keeps = True
        plan.left.append((short(folder, plan.home), "This is a file, not a folder Zenzlai made, so it stays."))
        return
    try:
        entries = sorted(os.listdir(str(folder)))
    except OSError:
        plan.data_keeps = True
        plan.left.append((short(folder, plan.home), "This folder could not be read, so it stays."))
        return
    mine, others = [], []
    for e in entries:
        p = folder / e
        if name in ("logs", "conversations"):
            fits = not (p.is_dir() and not is_link(p))      # these names are files
        else:
            fits = p.is_dir() or is_link(p)                 # the others are folders
        if fits and any(_same_name(e, k) for k in known):
            mine.append(e)
        else:
            others.append(e)
    if others and not settings_ok:
        plan.unchecked.append(folder)
        plan.data_keeps = True
        return
    for e in mine:
        p = folder / e
        lnk = is_link(p)
        plan.items.append(Item("data", label if name == "conversations" else "%s: %s" % (label, e), p, item_size(p), lnk))
        plan.allowed.add(key(p))
    if others:
        plan.kept_inside.append((folder, others))
        plan.data_keeps = True
    else:
        plan.items.append(Item("data_folder", 'The folder "%s" itself, once it is empty' % name, folder, 0))
        plan.allowed.add(key(folder))


def read_venv_home(package_dir, venv=".venv"):
    """The 'home' recorded in <package_dir>/<venv>/pyvenv.cfg (where its base Python is), or None."""
    try:
        with open(Path(package_dir) / venv / "pyvenv.cfg", "r", encoding="utf-8") as f:
            for line in f:
                k, sep, v = line.partition("=")
                if sep and k.strip().lower() == "home" and v.strip():
                    p = Path(v.strip())
                    return p if p.is_absolute() else None
    except OSError:
        pass
    return None


def _visible_entries(folder):
    """Names in folder, without uv's own bookkeeping files (.lock, .temp, .cache, ...). None if unreadable."""
    try:
        return sorted(n for n in os.listdir(str(folder)) if not n.startswith("."))
    except FileNotFoundError:
        return []
    except OSError:
        return None


def our_python_entries(pydir, home):
    """Names in uv's Python folder that belong to the Python recorded in pyvenv.cfg.

    That is the folder 'home' lies in, plus, when that is a link (uv makes cpython-3.12-... point to
    cpython-3.12.x-...), the folder it points to, and any other link pointing to that same folder."""
    if home is None:
        return []
    pyd_k, home_k = key(pydir), key(home)
    first = None
    if home_k.startswith(pyd_k.rstrip(os.sep) + os.sep):
        first = home_k[len(pyd_k.rstrip(os.sep)) + 1:].split(os.sep)[0]
    else:
        real_pyd, real_home = norm(pydir), norm(home)
        if real_home.startswith(real_pyd.rstrip(os.sep) + os.sep):
            first = real_home[len(real_pyd.rstrip(os.sep)) + 1:].split(os.sep)[0]
    if not first:
        return []
    names = _visible_entries(pydir) or []
    first = next((n for n in names if os.path.normcase(n) == first), None)
    if first is None:
        return []
    target = norm(Path(pydir) / first)
    ours = [n for n in names if norm(Path(pydir) / n) == target]
    return ours


def default_uv_config_files(home, env=None) -> list:
    """Where a uv settings file (uv.toml) would be, if someone set one up."""
    env = env or {}
    out = []
    if is_windows():
        if env.get("APPDATA"):
            out.append(Path(env["APPDATA"]) / "uv" / "uv.toml")
    else:
        base = env.get("XDG_CONFIG_HOME")
        out.append((Path(base) if base else Path(home) / ".config") / "uv" / "uv.toml")
    return out


def read_ui_port(data_root) -> int:
    if data_root is not None:
        try:
            with open(Path(data_root) / "settings.json", "r", encoding="utf-8") as f:
                port = int(json.load(f)["ports"]["ui"])
            if 0 < port < 65536:
                return port
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
    return DEFAULT_UI_PORT


def default_uv_names() -> tuple:
    return ("uv.exe", "uvx.exe", "uvw.exe") if is_windows() else ("uv", "uvx")


def default_uv_bin_dirs(home, env=None) -> list:
    """Where uv's installer puts its programs: $XDG_BIN_HOME, else ~/.local/bin."""
    dirs = []
    xdg = (env or {}).get("XDG_BIN_HOME")
    if xdg:
        dirs.append(Path(xdg).expanduser())
    dirs.append(Path(home) / ".local" / "bin")
    return dirs


def _run(cmd, timeout=60):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout or ""
    except (OSError, subprocess.SubprocessError):
        return None, ""


def _first_line(text) -> str:
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()
    return ""


def read_lnk_target(lnk, timeout=30):
    """Where a Windows .lnk points, read through PowerShell (WScript.Shell). None if unreadable."""
    if not is_windows():
        return None
    ps = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32",
                      "WindowsPowerShell", "v1.0", "powershell.exe")
    if not os.path.isfile(ps):
        ps = "powershell"
    script = "(New-Object -ComObject WScript.Shell).CreateShortcut($env:LOCALAI_LNK).TargetPath"
    env = dict(os.environ, LOCALAI_LNK=str(lnk))
    try:
        r = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-Command", script], capture_output=True, text=True,
                           timeout=timeout, env=env, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return _first_line(r.stdout) or None


def build_plan(package_dir, data_root, home, protected=None, desktop_dirs=None,
               uv_bin_dirs=None, uv_names=None, run_cmd=None, read_lnk=None,
               uv_on_path=False, uv_config_files=None) -> Plan:
    """Work out, without touching anything, what would be removed and what is left."""
    package_dir, home = Path(package_dir), Path(home)
    run_cmd = run_cmd or _run
    read_lnk = read_lnk or read_lnk_target
    plan = Plan(package_dir=package_dir, home=home,
                data_root=Path(data_root) if data_root else None)

    # --- the package's own folders (deleted by the launcher afterwards)
    for name, label in ((".venv", "The program's Python environment"),
                        ("state", "The program's own notes (state folder)")):
        p = package_dir / name
        if os.path.lexists(str(p)):
            plan.items.append(Item("package", label, p, item_size(p), is_link(p), "script"))

    # --- the data folder
    if plan.data_root is not None:
        plan.problems += check_data_root(plan.data_root, package_dir, home, protected)
        root = plan.data_root
        plan.data_root_exists = root.is_dir()
        if plan.data_root_exists and not plan.problems:
            known, settings_ok = known_entries(root, package_dir)
            for name in DATA_FOLDERS:
                _plan_data_folder(plan, name, known[name], settings_ok)
            for name, label in DATA_FILES:
                p = root / name
                if not os.path.lexists(str(p)):
                    continue
                plan.items.append(Item("data", label, p, item_size(p), is_link(p)))
                plan.allowed.add(key(p))
            try:
                plan.strangers = sorted(n for n in os.listdir(str(root))
                                        if n.lower() not in KNOWN_NAMES)
            except OSError:
                plan.strangers = ["?"]
            if plan.strangers:
                plan.data_keeps = True

    # --- Desktop icon (Windows)
    seen = set()
    for d in desktop_dirs or []:
        lnk = Path(d) / SHORTCUT_NAME
        lnk_key = norm(lnk)
        if lnk_key in seen or not lnk.is_file():
            continue
        seen.add(lnk_key)
        target = read_lnk(lnk)
        mine = package_dir / "Start.cmd"
        shown = short(lnk, home)
        if target is None:
            plan.left.append((shown, "Windows would not tell where this icon points, so it was left alone. "
                                     "You can delete it by hand."))
        elif same_path(target, mine):
            plan.items.append(Item("shortcut", 'The "Zenzlai" icon on your Desktop', lnk, item_size(lnk)))
        else:
            plan.left.append((shown, "This icon does not point to this copy of Zenzlai, so it was left alone."))

    # --- uv
    marker = package_dir / "state" / UV_MARKER
    bin_dirs = [Path(d) for d in (uv_bin_dirs or [])]
    names = tuple(uv_names or default_uv_names())
    plan.uv_bin_dirs = bin_dirs
    found = [(d / n) for d in bin_dirs for n in names if (d / n).is_file() or is_link(d / n)]
    if marker.is_file():
        uv_main = next((p for p in found if p.stem.lower() == "uv"), None)
        plan.uv_exe = uv_main
        if uv_main is not None:
            _plan_uv(plan, uv_main, found, run_cmd, protected, uv_on_path, uv_config_files)
        else:
            plan.left.append(('The "uv" helper', "Zenzlai installed it, but its program is no longer in the "
                                                   "usual place, so nothing was removed for it."))
    elif found or uv_on_path:
        plan.left.append(('The "uv" helper', 'It was already on this computer before Zenzlai, so it was not '
                          'touched. Its cache may keep a few hundred MB that other programs can also use.'))
    return plan


def _ask_uv_dir(run_cmd, uv, sub):
    code, out = run_cmd([str(uv)] + sub)
    line = _first_line(out) if code == 0 else ""
    return Path(line) if line else None


def _names(names) -> str:
    return ", ".join(names[:6]) + (", ..." if len(names) > 6 else "")


def _plan_uv(plan, uv_main, found, run_cmd, protected, uv_on_path, uv_config_files):
    """uv was installed by Zenzlai. Decide whether uv goes entirely, or only Zenzlai's Python.

    uv goes entirely only when nothing shows that it is used for anything else: its Python folder
    holds nothing but the Python of this program's .venv, no programs were installed with it
    ("uv tool"), it is not on the PATH and it has no settings file of its own."""
    package_dir, home = plan.package_dir, plan.home
    reasons = []
    ours = []
    pydir = _ask_uv_dir(run_cmd, uv_main, ["python", "dir"])
    if pydir is None:
        reasons.append("uv did not say where it keeps its Python versions")
    else:
        bad = check_uv_dir(pydir, package_dir, home, plan.data_root, protected)
        if bad:
            plan.left.append((short(pydir, home), "Left alone because " + "; ".join(bad) + "."))
            reasons.append("its Python folder is in an unexpected place")
            pydir = None
    if pydir is not None:
        names = _visible_entries(pydir)
        if names is None:
            reasons.append("its Python folder could not be read")
        else:
            venv_home = read_venv_home(package_dir)
            ours = our_python_entries(pydir, venv_home)
            others = [n for n in names if n not in ours]
            if others and venv_home is None:
                reasons.append("the Python that Zenzlai used cannot be identified any more (its .venv "
                               "folder is gone), and uv's Python folder is not empty (%s)" % _names(others))
            elif others:
                reasons.append("it also keeps other Python versions (%s)" % _names(others))
    tooldir = _ask_uv_dir(run_cmd, uv_main, ["tool", "dir"])
    ours_used_by_tools = False
    if tooldir is None:
        reasons.append("uv did not say where it keeps the programs installed with it")
    else:
        tools = _visible_entries(tooldir)
        if tools is None:
            reasons.append("its folder of installed programs could not be read")
        elif tools:
            reasons.append("programs were installed with it (%s)" % _names(tools))
            # Each tool has its own environment; one that runs on our Python would break without it.
            for t in tools:
                home_t = read_venv_home(Path(tooldir) / t, venv="")
                if home_t is None or pydir is None:
                    continue
                if any(is_inside(home_t, Path(pydir) / n) for n in ours):
                    ours_used_by_tools = True
    # Python versions installed with "uv python install" also put programs such as python3.12 next to uv.
    extra = sorted({p.name for d in plan.uv_bin_dirs if d.is_dir()
                    for p in d.iterdir() if p.name.lower().startswith("python")})
    if extra:
        reasons.append("Python programs were installed next to it (%s)" % _names(extra))
    if uv_on_path:
        reasons.append("it can be started by name from anywhere (it is on the PATH), which Zenzlai "
                       "did not set up")
    for f in uv_config_files or []:
        if Path(f).is_file():
            reasons.append("it has its own settings file (%s)" % short(f, home))

    if not reasons:
        # uv holds nothing but Zenzlai's Python: remove it entirely, as it was installed for Zenzlai.
        plan.uv_full = True
        dirs = []
        cache = _ask_uv_dir(run_cmd, uv_main, ["cache", "dir"])
        for d, label in ((cache, 'The "uv" download cache'), (pydir, "The Python 3.12 that uv downloaded")):
            if d is None:
                continue
            problems = check_uv_dir(d, package_dir, home, plan.data_root, protected)
            if problems:
                plan.left.append((short(d, home), "Left alone because " + "; ".join(problems) + "."))
            elif d.is_dir() and not any(same_path(d, x[0]) for x in dirs):
                dirs.append((d, label))
        for d, label in dirs:
            # The Python this program runs on may live in that folder: its files are in use,
            # so the launcher removes the folder after Python has finished.
            later = "script" if running_from(d) else "remove"
            plan.items.append(Item("uv_dir", label, d, dir_size(d), False, later))
            plan.allowed.add(key(d))
        for p in found:
            plan.items.append(Item("uv_bin", 'The "uv" program (%s)' % p.name, p, item_size(p), is_link(p)))
        return

    # uv is used for something else too: keep uv, remove only the Python this program used.
    plan.uv_python_dir = pydir
    entries = [pydir / n for n in ours] if (pydir is not None and not ours_used_by_tools) else []
    entries.sort(key=lambda p: not is_link(p))          # links first, then the folder they point to
    for p in entries:
        lnk = is_link(p)
        # In use (this window's Python runs from it, possibly through the link): the launcher removes
        # it at the very end. The launcher removes the folder before the link, see execute().
        later = "script" if running_from(p) else "remove"
        plan.items.append(Item("uv_python", "The Python 3.12 that Zenzlai used (in uv's Python folder)",
                               p, 0 if lnk else dir_size(p), lnk, later))
        plan.allowed.add(key(p))
    if entries:
        what = "Only the Python that Zenzlai used is removed."
    elif ours_used_by_tools:
        what = ("Nothing of it is removed, not even the Python that Zenzlai used, because a program "
                "installed with uv runs on that same Python.")
    else:
        what = "Nothing of it is removed."
    plan.left.append(('The "uv" helper', "Zenzlai installed it, but it stays, with its download cache, because "
                      + "; ".join(reasons) + ". " + what))


# ------------------------------------------------------------------ is the app running?

def ui_answers(port, timeout=2.0) -> bool:
    """True when something answers on http://127.0.0.1:<port>/api/state."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        opener.open("http://127.0.0.1:%d/api/state" % int(port), timeout=timeout).close()
        return True
    except urllib.error.HTTPError as e:
        e.close()
        return True
    except Exception:
        return False


def _pid_exe(pid):
    """Full path of the program running as pid, or None when not running / unknown."""
    if is_windows():
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                       ctypes.POINTER(wintypes.DWORD)]
            k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            h = k32.OpenProcess(0x1000, False, int(pid))
            if not h:
                return None
            try:
                code = wintypes.DWORD()
                if k32.GetExitCodeProcess(h, ctypes.byref(code)) and code.value != 259:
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
    code, out = _run(["ps", "-p", str(int(pid)), "-o", "comm="], timeout=5)
    return _first_line(out) or None if code == 0 else None


def engine_pid_alive(data_root, pid_exe=None):
    """The pid in logs/engine.pid when that process is still alive and still our engine, else None."""
    if data_root is None:
        return None
    pid_exe = pid_exe or _pid_exe
    try:
        with open(Path(data_root) / "logs" / "engine.pid", "r", encoding="utf-8") as f:
            info = json.load(f)
        pid = int(info["pid"])
        recorded = info.get("exe")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if pid <= 0:
        return None
    actual = pid_exe(pid)
    if not actual:
        return None
    if recorded and norm(actual) != norm(recorded):
        return None     # the number now belongs to some other program
    return pid


def running_reasons(data_root, http=None, pid_exe=None) -> list:
    """Plain sentences saying why Zenzlai looks like it is running. Empty list = not running."""
    http = http or ui_answers
    reasons = []
    port = read_ui_port(data_root)
    if http(port):
        reasons.append("Something is answering on port %d, which Zenzlai uses." % port)
    pid = engine_pid_alive(data_root, pid_exe)
    if pid:
        reasons.append("The AI engine (process number %d) is still running." % pid)
    return reasons


# ------------------------------------------------------------------ doing it

@dataclass
class Result:
    removed: list = field(default_factory=list)    # Items
    failed: list = field(default_factory=list)     # (Item, text)
    leftovers: list = field(default_factory=list)  # folders the launcher must finish
    notes: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failed


def _guard(item, plan):
    """Last check before deleting: the item must be exactly one of the things we may touch."""
    p = Path(item.path)
    if item.kind in ("data", "data_folder"):
        if plan.data_root is None or key(p) not in plan.allowed:
            return "not one of the things Zenzlai put in the data folder"
        at_top = same_path(p.parent, plan.data_root)
        if at_top:
            if p.name.lower() not in KNOWN_NAMES:
                return "not one of the known items of the data folder"
        elif not same_path(p.parent.parent, plan.data_root) or p.parent.name.lower() not in DATA_FOLDERS:
            return "not inside one of the data folder's own folders"
        if item.kind == "data_folder" and (not at_top or p.name.lower() not in DATA_FOLDERS):
            return "not one of the data folder's own folders"
    elif item.kind == "uv_python":
        pyd = plan.uv_python_dir
        if pyd is None or key(p) not in plan.allowed or not same_path(p.parent, pyd) \
                or check_uv_dir(pyd, plan.package_dir, plan.home, plan.data_root):
            return "not the Python that Zenzlai used"
    elif item.kind == "shortcut":
        if p.name != SHORTCUT_NAME:
            return "not the Zenzlai icon"
    elif item.kind == "uv_bin":
        if not any(same_path(p.parent, d) for d in plan.uv_bin_dirs):
            return "not in uv's program folder"
    elif item.kind == "uv_dir":
        bad = check_uv_dir(p, plan.package_dir, plan.home, plan.data_root)
        if bad:
            return "; ".join(bad)
        if key(p) not in plan.allowed:
            return "not one of uv's own folders"
    else:
        return "not removed by this program"
    return None


def execute(plan, run_cmd=None, out=None) -> Result:
    """Carry out the plan. Only items in the plan are touched, each re-checked first."""
    run_cmd = run_cmd or _run
    say = out or (lambda s="": None)
    res = Result()
    if plan.problems:
        res.failed.append((None, "; ".join(plan.problems)))
        return res

    def delete(item):
        why = _guard(item, plan)
        if why:
            res.failed.append((item, "Not removed: " + why + "."))
            return
        fails = remove_tree(item.path)
        if not fails:
            res.removed.append(item)
        else:
            path, err = fails[0]
            res.failed.append((item, "%s (%s)" % (short(path, plan.home), err.strerror or err)))

    for kind in ("shortcut", "data"):
        said = None
        for item in [i for i in plan.items if i.kind == kind and i.action == "remove"]:
            place = item.path.parent if _is_talk(item) else item.path
            if place != said:
                say("  Removing %s ..." % short(place, plan.home))
            said = place
            delete(item)

    # the DATA_FOLDERS themselves: only when empty now (never removed with contents)
    for item in [i for i in plan.items if i.kind == "data_folder"]:
        why = _guard(item, plan)
        if why:
            res.failed.append((item, "Not removed: " + why + "."))
            continue
        try:
            left = os.listdir(str(item.path))
        except FileNotFoundError:
            continue
        except OSError:
            left = ["?"]
        if left:
            res.notes.append("The folder %s was kept because other files are in it: %s."
                             % (short(item.path, plan.home), _names(sorted(left))))
            continue
        try:
            os.rmdir(str(item.path))
            res.removed.append(item)
        except OSError as e:
            res.failed.append((item, "%s (%s)" % (short(item.path, plan.home), e.strerror or e)))

    # the data folder itself: only when nothing else is left in it
    if plan.data_root is not None and plan.data_root_exists and not any(
            f[0] is not None and f[0].kind in ("data", "data_folder") for f in res.failed):
        root = plan.data_root
        try:
            left = os.listdir(str(root))
        except OSError:
            left = ["?"]
        if left:
            res.notes.append("The folder %s was kept because other files are in it: %s."
                             % (short(root, plan.home), ", ".join(sorted(left)[:8])
                                + (", ..." if len(left) > 8 else "")))
        elif not check_data_root(root, plan.package_dir, plan.home):
            try:
                os.rmdir(str(root))
                res.notes.append("The folder %s was empty, so it was removed too." % short(root, plan.home))
            except OSError as e:
                res.failed.append((None, "%s could not be removed (%s)" % (short(root, plan.home),
                                                                           e.strerror or e)))

    uv_items = [i for i in plan.items if i.kind in ("uv_dir", "uv_python", "uv_bin")]
    if uv_items and res.failed:
        res.notes.append('The "uv" helper was not touched yet, because something above could not be removed. '
                         'It is removed the next time you run Uninstall.')
        return res
    # "uv cache clean" only when uv goes entirely: otherwise its cache may serve other work.
    if plan.uv_full and plan.uv_exe is not None and any(i.kind == "uv_dir" for i in uv_items):
        say('  Cleaning the "uv" cache ...')
        code, _ = run_cmd([str(plan.uv_exe), "cache", "clean"], 900)
        if code != 0:
            res.notes.append('"uv cache clean" did not finish normally; its folders were removed directly.')
    for kind in ("uv_python", "uv_dir"):
        for item in [i for i in uv_items if i.kind == kind and i.action == "remove"]:
            say("  Removing %s ..." % short(item.path, plan.home))
            delete(item)
    for item in [i for i in uv_items if i.kind == "uv_bin"]:
        say("  Removing %s ..." % short(item.path, plan.home))
        delete(item)
    if res.ok:
        # Real folders first, links last: by the time a link is removed it points nowhere, so even a
        # tool that would follow it cannot reach anything.
        later = [i for i in uv_items if i.kind in ("uv_dir", "uv_python") and i.action == "script"]
        res.leftovers = [Path(i.path) for i in later if not i.link] + [Path(i.path) for i in later if i.link]
        for d in res.leftovers:
            res.notes.append("%s holds the Python that is running this window, so it is removed in the last step."
                             % short(d, plan.home))
    return res


# ------------------------------------------------------------------ screen text

def _is_talk(item) -> bool:
    return item.kind == "data" and CONVERSATION_FILE.fullmatch(item.path.name) is not None


def _one_line_each(items):
    """The items as they are shown: all files of the kept conversations as one, because there can be hundreds."""
    talks = [i for i in items if _is_talk(i)]
    for i in items:
        if not _is_talk(i):
            yield i
        elif i is talks[0]:
            yield Item("data", i.label, i.path.parent, sum(t.size for t in talks))


def render_plan(plan) -> str:
    home = plan.home
    lines = ["  These things will be deleted:", ""]
    n = 0
    for item in _one_line_each(plan.items):
        n += 1
        extra = ""
        if item.link:
            extra = "   (a link: only the link is removed, never what it points to)"
        elif item.action == "script":
            extra = "   (removed in the last step of this window)"
        lines.append("   %d. %s" % (n, item.label))
        lines.append("      %s" % short(item.path, home))
        lines.append("      %s%s" % (fmt_size(item.size), extra))
        lines.append("")
    if not plan.items:
        lines += ["   (nothing found)", ""]
    if plan.data_root is not None and plan.data_root_exists and not plan.data_keeps and \
            any(i.kind in ("data", "data_folder") for i in plan.items):
        lines.append("  The folder %s itself is removed too, because nothing else is in it." % short(plan.data_root, home))
        lines.append("")
    lines.append("  Total to be freed: %s" % fmt_size(plan.total()))
    lines.append("")
    keep = _keep_list(plan, with_root=True)
    if keep:
        lines.append("  These stay as they are:")
        lines.append("")
        for what, why in keep:
            lines.append("   - %s" % what)
            lines.append("     %s" % why)
        lines.append("")
    if plan.data_root is None:
        lines += ["  No data folder was recorded, so there are no models or settings to remove.", ""]
    lines.append("  Nothing else on this computer is touched. Your own files are never deleted.")
    return "\n".join(lines)


def _keep_list(plan, with_root):
    """(what, why) for everything deliberately left in place."""
    home = plan.home
    keep = []
    for folder, names in plan.kept_inside:
        keep.append((short(folder, home),
                     "Zenzlai has no record of putting these here, so they stay, and so does the folder: %s."
                     % _names(names)))
    for folder in plan.unchecked:
        keep.append((short(folder, home),
                     "Zenzlai's settings file is missing or cannot be read, so it cannot tell which files in "
                     "this folder are its own. Nothing in it is deleted. Please look inside and delete it by "
                     "hand if you do not need it any more."))
    keep += list(plan.left)
    if with_root and plan.data_root is not None and plan.data_root_exists and plan.data_keeps:
        if plan.strangers:
            keep.append((short(plan.data_root, home),
                         "This folder also holds files that are not Zenzlai's (%s). They are left alone, "
                         "and so is the folder." % _names(plan.strangers)))
        else:
            keep.append((short(plan.data_root, home),
                         "This folder stays, because of what is kept inside it (see above)."))
    return keep


def render_result(plan, res) -> str:
    home = plan.home
    lines = []
    if res.removed:
        lines += ["  Removed:"]
        for item in _one_line_each(res.removed):
            lines.append("   - %s (%s)" % (short(item.path, home), fmt_size(item.size)))
        lines.append("")
        if not res.failed:
            lines.append("  Next, this window removes the program's own Python files (.venv and state).")
    for note in res.notes:
        lines.append("  " + note)
    keep = _keep_list(plan, with_root=False)
    if keep:
        lines.append("")
        lines.append("  Left on purpose:")
        for what, why in keep:
            lines.append("   - %s: %s" % (what, why))
    if res.failed:
        lines += ["", "  These could NOT be removed:"]
        for item, why in res.failed:
            lines.append("   - %s: %s" % (short(item.path, home) if item else "", why))
        lines += ["", "  Make sure Zenzlai is closed and nothing is using those files, then run Uninstall again."]
    else:
        freed = sum(i.size for i in res.removed) + sum(i.size for i in plan.items if i.action == "script")
        lines += ["", "  Freed: about %s." % fmt_size(freed)]
    return "\n".join(lines)


def running_text(reasons) -> str:
    where = "the black window" if is_windows() else "the Terminal window"
    return "\n".join(["", "  Zenzlai is still running.",
                      "  Please close the Zenzlai window (%s that says Zenzlai)," % where,
                      "  wait a few seconds, then run Uninstall again.", ""]
                     + ["  (" + r + ")" for r in reasons])


# ------------------------------------------------------------------ the whole run

def run(package_dir, home, dry_run=False, assume_yes=False, leftovers_file=None,
        protected=None, desktop_dirs=None, uv_bin_dirs=None, uv_names=None,
        ask=input, out=print, http=None, pid_exe=None, run_cmd=None, read_lnk=None,
        uv_on_path=False, uv_config_files=None) -> int:
    package_dir, home = Path(package_dir), Path(home)
    out("")
    if leftovers_file:
        try:
            Path(leftovers_file).unlink()      # only lines written by this run may be acted on
        except OSError:
            pass
    data_root = read_data_root(package_dir)

    if data_root is not None:
        bad = check_data_root(data_root, package_dir, home, protected)
        if bad:
            out("  For safety, nothing was removed.")
            out("  The data folder recorded for Zenzlai is %s." % short(data_root, home))
            for b in bad:
                out("  - " + b)
            out("  Please delete the Zenzlai folders by hand (see the Uninstall part of README.md).")
            return EXIT_REFUSED

    reasons = running_reasons(data_root, http, pid_exe)
    if reasons:
        out(running_text(reasons))
        return EXIT_RUNNING

    out("  Looking at what is installed (this can take a moment) ...")
    plan = build_plan(package_dir, data_root, home, protected, desktop_dirs, uv_bin_dirs,
                      uv_names, run_cmd, read_lnk, uv_on_path, uv_config_files)
    out("")
    out(render_plan(plan))
    out("")
    if dry_run:
        out("  Dry run: nothing was deleted.")
        return EXIT_OK
    if not assume_yes:
        try:
            answer = ask("  To go on, type YES (in capital letters) and press Return.\n"
                         "  Anything else cancels and nothing is deleted: ")
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer.strip() != "YES":
            out("")
            out("  Cancelled. Nothing was deleted.")
            return EXIT_CANCELLED
    out("")
    res = execute(plan, run_cmd, out)
    out("")
    out(render_result(plan, res))
    if res.leftovers and leftovers_file and res.ok:
        try:
            p = Path(leftovers_file)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("\n".join(str(x) for x in res.leftovers) + "\n", encoding="utf-8")
        except OSError:
            out("  A few files could not be removed yet; delete this folder by hand later: "
                + ", ".join(short(x, home) for x in res.leftovers))
    return EXIT_OK if res.ok else EXIT_FAILED


def _known_folders():
    """Desktop, Documents, Downloads as Windows reports them (they can be moved, e.g. to OneDrive)."""
    found = {}
    if not is_windows():
        return found
    try:
        import ctypes
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD),
                        ("d", ctypes.c_ubyte * 8)]

        def guid(text):
            import uuid
            u = uuid.UUID(text)
            g = GUID()
            g.a, g.b, g.c = u.time_low, u.time_mid, u.time_hi_version
            for i, byte in enumerate(u.bytes[8:]):
                g.d[i] = byte
            return g

        ids = {"Desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
               "Documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
               "Downloads": "374DE290-123F-4565-9164-39C4925E467B"}
        shell = ctypes.OleDLL("shell32")
        shell.SHGetKnownFolderPath.argtypes = [ctypes.POINTER(GUID), wintypes.DWORD, wintypes.HANDLE,
                                               ctypes.POINTER(ctypes.c_wchar_p)]
        for name, text in ids.items():
            ptr = ctypes.c_wchar_p()
            g = guid(text)
            if shell.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(ptr)) == 0 and ptr.value:
                found[name] = Path(ptr.value)
                ctypes.windll.ole32.CoTaskMemFree(ptr)
    except Exception:
        pass
    return found


def default_protected(home, use_system=True) -> dict:
    """Folders that must never be taken for the data folder."""
    prot = {}
    names = ("Desktop", "Documents", "Downloads")
    for n in names:
        prot[n] = Path(home) / n
    try:
        for entry in os.listdir(str(home)):
            if entry.lower().startswith("onedrive"):
                for n in names:
                    prot["%s (%s)" % (n, entry)] = Path(home) / entry / n
    except OSError:
        pass
    if use_system:
        for n, p in _known_folders().items():
            prot["%s (as Windows reports it)" % n] = p
    return prot


def default_desktops(home, use_system=True) -> list:
    if not is_windows():
        return []
    dirs = [Path(home) / "Desktop"]
    try:
        for entry in os.listdir(str(home)):
            if entry.lower().startswith("onedrive"):
                dirs.append(Path(home) / entry / "Desktop")
    except OSError:
        pass
    if use_system:
        d = _known_folders().get("Desktop")
        if d:
            dirs.append(d)
    return dirs


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="Remove Zenzlai from this computer.")
    ap.add_argument("--dry-run", action="store_true", help="show what would be removed, delete nothing")
    ap.add_argument("--yes", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--leftovers", help=argparse.SUPPRESS)
    ap.add_argument("--package-dir", help=argparse.SUPPRESS)
    ap.add_argument("--home", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    package_dir = Path(args.package_dir) if args.package_dir else Path(__file__).resolve().parent.parent
    system = args.home is None
    home = Path(args.home) if args.home else Path.home()
    env = os.environ if system else {}
    try:
        return run(package_dir, home, dry_run=args.dry_run, assume_yes=args.yes,
                   leftovers_file=args.leftovers,
                   protected=default_protected(home, system),
                   desktop_dirs=default_desktops(home, system),
                   uv_bin_dirs=default_uv_bin_dirs(home, env),
                   uv_on_path=system and shutil.which("uv") is not None,
                   uv_config_files=default_uv_config_files(home, env))
    except KeyboardInterrupt:
        print("\n  Stopped. Run Uninstall again to finish.")
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
