"""Environments: a name, instructions, memory notes and a folder whose text files can be attached.

Stored as <data root>/environments.json -> {"version": 1, "environments": [{id, name, instructions, memory, folder}]}.
The folder is only ever read, and only the files the page asks for: Zenzlai never creates, changes or deletes anything in it.
"""
import codecs
import json
import os
import uuid
from pathlib import Path

import paths

STORE_NAME = "environments.json"
NAME_MAX, INSTRUCTIONS_MAX, NOTES_MAX, NOTE_MAX, ENVS_MAX = 60, 8000, 50, 500, 30
FILES_MAX = 500
SCAN_MAX = 20000                     # entries looked at per listing: a whole drive chosen as folder must not hang the page
FILE_MAX_BYTES = 200 * 1024
SNIFF_BYTES = 4096
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build"}
TEXT_EXTENSIONS = frozenset(
    ".txt .md .markdown .rst .csv .tsv .log .json .jsonc .yaml .yml .toml .ini .cfg .conf .properties "
    ".xml .html .htm .css .scss .sass .less .js .mjs .cjs .ts .tsx .jsx .vue .svelte .py .pyw .pyi .ipynb "
    ".c .h .cpp .hpp .cc .hh .cxx .ino .cs .java .kt .kts .go .rs .rb .php .swift .m .mm .lua .pl .r .sql "
    ".sh .bash .zsh .fish .ps1 .bat .cmd .gd .glsl .hlsl .shader .asm .s .v .sv .vhd .vhdl .tex .dart .scala "
    ".ex .exs .erl .hs .ml .clj .gradle .cmake .mk .proto .graphql .svg .dockerfile .tf".split())

MSG_FIRST = "Choose a storage folder first."
MSG_UNCLEAR = "The request was not understood."
MSG_GONE = "That environment no longer exists. Choose another one."
MSG_SAVE = "Your environments could not be saved. Check that the storage folder is still there."
MSG_NO_FOLDER = "This environment has no folder yet. Choose one first."
MSG_FOLDER_GONE = "The folder of this environment was not found. Check that the drive is connected, or choose the folder again."
MSG_REFUSED = "This file cannot be attached. Choose one from the list."
MSG_FILE_GONE = "This file was not found. It may have been moved or deleted."
MSG_READ = "This file could not be read. Close any program that may be using it and try again."


class EnvError(Exception):
    def __init__(self, message, code=400):
        super().__init__(message)
        self.message, self.code = message, code


# ------------------------------------------------------------------ storage

def store_file():
    root = paths.data_root()
    return None if root is None else Path(root) / STORE_NAME


def _valid(e):
    return (isinstance(e, dict) and isinstance(e.get("id"), str) and isinstance(e.get("name"), str)
            and isinstance(e.get("instructions"), str) and isinstance(e.get("folder"), str)
            and isinstance(e.get("memory"), list) and all(isinstance(n, str) for n in e["memory"]))


def load():
    """Stored environments in the order they were made. Missing or damaged file: [] (a damaged one is kept aside first)."""
    f = store_file()
    if f is None:
        return []
    try:
        with paths.SETTINGS_LOCK:                    # never read while a save replaces the file
            data = json.loads(f.read_text(encoding="utf-8"))
    except OSError:
        return []
    except ValueError:
        data = None
    envs = data.get("environments") if isinstance(data, dict) else None
    if not isinstance(envs, list):
        paths.keep_damaged(f)
        return []
    return [{k: e[k] for k in ("id", "name", "instructions", "memory", "folder")} for e in envs if _valid(e)]


def _save(envs):
    f = store_file()
    if f is None:
        raise EnvError(MSG_FIRST)
    try:
        paths.atomic_write_json(f, {"version": 1, "environments": envs})
    except OSError:
        raise EnvError(MSG_SAVE, 500)


def count():
    try:
        return len(load())
    except Exception:
        return 0


def _find(envs, env_id):
    if not isinstance(env_id, str):
        raise EnvError(MSG_UNCLEAR)
    e = next((x for x in envs if x["id"] == env_id), None)
    if e is None:
        raise EnvError(MSG_GONE)
    return e


# ------------------------------------------------------------------ checks

def _text(body, key):
    v = body.get(key)
    if v is None:
        return ""
    if not isinstance(v, str):
        raise EnvError(MSG_UNCLEAR)
    return v.strip()


def check_name(body, others):
    name = " ".join(_text(body, "name").split())
    if not name:
        raise EnvError("Give the environment a name.")
    if len(name) > NAME_MAX:
        raise EnvError(f"The name can be at most {NAME_MAX} characters.")
    if any(o["name"].casefold() == name.casefold() for o in others):
        raise EnvError("Another environment already has this name. Choose another name.")
    return name


def check_instructions(body):
    text = _text(body, "instructions")
    if len(text) > INSTRUCTIONS_MAX:
        raise EnvError(f"The instructions can be at most {INSTRUCTIONS_MAX:,} characters. They have {len(text):,}.")
    return text


def check_memory(body):
    notes = body.get("memory")
    if notes is None:
        return []
    if not isinstance(notes, list) or not all(isinstance(n, str) for n in notes):
        raise EnvError(MSG_UNCLEAR)
    notes = [" ".join(n.split()) for n in notes if n.strip()]      # one line each, so the dash list stays a list
    if len(notes) > NOTES_MAX:
        raise EnvError(f"An environment can keep at most {NOTES_MAX} memory notes.")
    if any(len(n) > NOTE_MAX for n in notes):
        raise EnvError(f"Each memory note can be at most {NOTE_MAX} characters.")
    return notes


def check_folder(body):
    """Typed or pasted like the storage folder in setup, but it must already exist: it is never created."""
    raw = _text(body, "folder").strip('"')
    if not raw:
        return ""
    p = Path(os.path.expandvars(os.path.expanduser(raw)))
    if not p.is_absolute():
        raise EnvError("Type the full path of a folder, for example one that starts with a drive letter or a slash.")
    try:
        if p.exists() and not p.is_dir():
            raise EnvError("That path is a file, not a folder. Choose a folder.")
        if not p.is_dir():
            raise EnvError("This folder was not found. Check the path, and that the drive is connected.")
    except (OSError, ValueError):
        raise EnvError("This folder was not found. Check the path, and that the drive is connected.")
    return str(p)


# ------------------------------------------------------------------ create, update, delete

def create(body):
    with paths.SETTINGS_LOCK:
        envs = load()
        if store_file() is None:
            raise EnvError(MSG_FIRST)
        if len(envs) >= ENVS_MAX:
            raise EnvError(f"You can have at most {ENVS_MAX} environments. Delete one first.")
        e = {"id": uuid.uuid4().hex[:12], "name": check_name(body, envs), "instructions": check_instructions(body),
             "memory": check_memory(body), "folder": check_folder(body)}
        _save(envs + [e])
    return e


def update(body):
    """Change only the fields that are sent."""
    with paths.SETTINGS_LOCK:
        envs = load()
        e = _find(envs, body.get("id"))
        new = dict(e)
        if "name" in body:
            new["name"] = check_name(body, [o for o in envs if o is not e])
        if "instructions" in body:
            new["instructions"] = check_instructions(body)
        if "memory" in body:
            new["memory"] = check_memory(body)
        if "folder" in body:
            new["folder"] = check_folder(body)
        _save([new if o is e else o for o in envs])
    return new


def delete(body):
    """Forget the environment. Its folder is not touched."""
    with paths.SETTINGS_LOCK:
        envs = load()
        e = _find(envs, body.get("id"))
        _save([o for o in envs if o is not e])


def system_message(env_id):
    """The system message for this environment, or None when nothing is set or no environment is chosen."""
    if env_id is None or env_id == "":
        return None
    e = _find(load(), env_id)
    parts = [e["instructions"]] if e["instructions"] else []
    if e["memory"]:
        parts.append("Things to remember:\n" + "\n".join("- " + n for n in e["memory"]))
    return "\n\n".join(parts) or None


# ------------------------------------------------------------------ the folder: listing and reading

def _root(env_id):
    folder = _find(load(), env_id)["folder"]
    if not folder:
        raise EnvError(MSG_NO_FOLDER)
    try:
        root = Path(folder).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise EnvError(MSG_FOLDER_GONE)
    if not root.is_dir():
        raise EnvError(MSG_FOLDER_GONE)
    return root


def _bad_part(name):
    # hidden names (".git", ".env") and anything a path could be smuggled through
    return not name or name.startswith(".") or any(c in name for c in "\\:\x00")


def _text_name(name):
    ext = os.path.splitext(name)[1].lower()
    return not ext or ext in TEXT_EXTENSIONS


def _looks_like_text(path):
    try:
        with open(path, "rb") as f:
            head = f.read(SNIFF_BYTES)
        codecs.getincrementaldecoder("utf-8")().decode(head, final=False)    # a character cut at 4 KB is fine
    except (OSError, ValueError):
        return False
    return b"\x00" not in head


def list_files(env_id):
    """Text files of the environment's folder, folder by folder, at most FILES_MAX. Links are never followed."""
    root = _root(env_id)
    files, seen, full = [], 0, False
    stack = [(str(root), "")]
    while stack and not full:
        folder, prefix = stack.pop()
        try:
            with os.scandir(folder) as it:
                entries = sorted(it, key=lambda x: x.name.lower())
        except OSError:
            continue
        subdirs = []
        for x in entries:
            seen += 1
            if seen > SCAN_MAX or len(files) >= FILES_MAX:
                full = True
                break
            if _bad_part(x.name):
                continue
            try:
                if x.is_symlink() or x.is_junction():
                    continue
                if x.is_dir():
                    if x.name.lower() not in SKIP_DIRS:
                        subdirs.append(x)
                    continue
                if not x.is_file() or not _text_name(x.name):
                    continue
                if not os.path.splitext(x.name)[1] and not _looks_like_text(x.path):
                    continue
                size = x.stat().st_size
            except OSError:
                continue
            files.append({"path": prefix + x.name, "size": size})
        stack.extend((d.path, prefix + d.name + "/") for d in reversed(subdirs))
    return {"files": files, "truncated": full}


def read_file(env_id, rel):
    """One file's text. `rel` must be a relative path inside the folder, as the listing gives it."""
    root = _root(env_id)
    if not isinstance(rel, str):
        raise EnvError(MSG_REFUSED)
    parts = rel.split("/")
    if any(_bad_part(p) for p in parts) or any(p.lower() in SKIP_DIRS for p in parts[:-1]) or not _text_name(parts[-1]):
        raise EnvError(MSG_REFUSED)
    try:
        target = root.joinpath(*parts).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise EnvError(MSG_FILE_GONE)
    if not target.is_relative_to(root):                 # a link that leads out of the folder
        raise EnvError(MSG_REFUSED)
    real = target.relative_to(root).parts               # where it really is: a link or short name must not reach a hidden file
    if any(_bad_part(p) for p in real) or any(p.lower() in SKIP_DIRS for p in real[:-1]) or not _text_name(real[-1]):
        raise EnvError(MSG_REFUSED)
    name = parts[-1]
    try:
        if not target.is_file():
            raise EnvError(MSG_FILE_GONE)
        with open(target, "rb") as f:
            data = f.read(FILE_MAX_BYTES + 1)           # never trust the size on disk alone
    except OSError:
        raise EnvError(MSG_READ)
    if len(data) > FILE_MAX_BYTES:
        raise EnvError(f"{name} is larger than {FILE_MAX_BYTES // 1024} KB, which is too large to attach.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise EnvError(f"{name} is not plain text (UTF-8), so it cannot be attached.")
    return {"path": "/".join(parts), "text": text, "size": len(data)}
