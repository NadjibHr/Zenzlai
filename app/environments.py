"""Environments: a name, instructions, memory notes and a folder whose text files can be attached.

Stored as <data root>/environments.json -> {"version": 1, "environments": [{id, name, instructions, memory, folder, tools}]}.
Without `tools` the folder is only ever read, and only the files the page asks for. With `tools` on, the model may list,
read and search its text files by itself, and write or edit one only after the person pressed Apply. Nothing is ever
deleted, except a file the model just created when the person presses Undo.
"""
import codecs
import hashlib
import json
import os
import stat
import tempfile
import threading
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
MSG_LOAD = "Your environments could not be read. Close any program that may be using their file and try again."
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
            text = paths.read_text(f)
        if text is None:
            return []
        data = json.loads(text)
    except OSError:                                  # not []: the next change would write over all of them
        raise EnvError(MSG_LOAD, 500)
    except ValueError:
        data = None
    envs = data.get("environments") if isinstance(data, dict) else None
    if not isinstance(envs, list):
        paths.keep_damaged(f)
        return []
    return [dict({k: e[k] for k in ("id", "name", "instructions", "memory", "folder")}, tools=e.get("tools") is True and bool(e["folder"]))
            for e in envs if _valid(e)]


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


def check_tools(body, folder):
    v = body.get("tools", False)
    if not isinstance(v, bool):
        raise EnvError(MSG_UNCLEAR)
    if v and not folder:
        raise EnvError("Choose a folder first. The model can only work with files in a folder.")
    return v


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
        e["tools"] = check_tools(body, e["folder"])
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
            if new["folder"] != e["folder"]:
                new["tools"] = False                        # permission was given for the old folder, not this one
        if "tools" in body:
            new["tools"] = check_tools(body, new["folder"])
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
    return _list(_root(env_id))


def _list(root):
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
    path, data, text = _read(_root(env_id), rel)
    return {"path": path, "text": text, "size": len(data)}


def _bad_path(parts):
    return any(_bad_part(p) for p in parts) or any(p.lower() in SKIP_DIRS for p in parts[:-1]) or not _text_name(parts[-1])


def _read(root, rel):
    if not isinstance(rel, str):
        raise EnvError(MSG_REFUSED)
    parts = rel.split("/")
    if _bad_path(parts):
        raise EnvError(MSG_REFUSED)
    try:
        target = root.joinpath(*parts).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise EnvError(MSG_FILE_GONE)
    if not target.is_relative_to(root):                 # a link that leads out of the folder
        raise EnvError(MSG_REFUSED)
    if _bad_path(target.relative_to(root).parts):       # where it really is: a link or short name must not reach a hidden file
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
    return "/".join(parts), data, text


# ------------------------------------------------------------------ the model's own file actions (only with `tools` on)

def _tool(name, description, **params):
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": {k: {"type": "string", "description": d} for k, d in params.items()}, "required": list(params)}}}


_PATH = "Path relative to the folder, with / between folder names, as list_files gives it"
TOOLS = [                                            # the only place the model's file actions are defined
    _tool("list_files", "List the text files in the user's folder, with their sizes in bytes."),
    _tool("read_file", "Read one text file of the folder.", path=_PATH),
    _tool("search_files", "Find the lines that contain a text (not case-sensitive) in the folder's text files. "
          "Gives at most 50 matches as path:line: text.", text="The text to look for"),
    _tool("write_file", "Create a new text file or replace the whole content of a file. The user must approve it first. "
          "Folders are not created.", path=_PATH, content="The complete new content of the file"),
    _tool("edit_file", "Replace one exact piece of text in a file. old_text must occur exactly once in the file. "
          "The user must approve it first.", path=_PATH, old_text="The exact text to replace, copied from the file",
          new_text="The text to put in its place"),
]
READ_TOOLS = {"list_files", "read_file", "search_files"}
WRITE_TOOLS = {"write_file", "edit_file"}
MATCHES_MAX, LINE_MAX, UNDO_MAX = 50, 200, 30
RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"{d}{i}" for d in ("COM", "LPT") for i in range(1, 10)}   # device names on Windows
MSG_TOOLS_OFF = "Letting the model read and change files is switched off for this environment."
MSG_PATH = "This path is not allowed. Use a relative path inside the folder, as list_files gives it, without hidden or skipped folders."
MSG_SAVE_FILE = "The file could not be saved. Close any program that may be using it and try again."
MSG_NO_UNDO = "This change can no longer be undone."
_UNDO, _UNDO_LOCK = {}, threading.Lock()             # token -> (env id, folder, path, previous bytes or None if new, hash of what was written)


class BadCall(EnvError):
    """The model's request itself is unusable (unknown action, missing argument): counted as an invalid call."""


def tools_on(env_id):
    if env_id is None or env_id == "":
        return False
    return _find(load(), env_id)["tools"]


def _allowed_root(env_id):
    if not tools_on(env_id):
        raise EnvError(MSG_TOOLS_OFF)
    return _root(env_id)


def _arg(args, key):
    v = args.get(key) if isinstance(args, dict) else None
    if not isinstance(v, str):
        raise BadCall(f"The argument {key} is missing or is not text.")
    return v


def _short(s, n=80):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[:n - 1] + "…"


def _plural(n, word):
    return f"{n} {word}" + ("" if n == 1 else "es" if word.endswith("ch") else "s")


def tool_call(env_id, name, args):
    """One action asked by the model: {"text", "line"} for the model and the thread, or {"pending": preview} for a change."""
    if name not in READ_TOOLS | WRITE_TOOLS:
        raise BadCall(f"There is no action called {_short(name, 40)}. Use list_files, read_file, search_files, write_file or edit_file.")
    try:
        root = _allowed_root(env_id)
    except EnvError as e:
        return {"text": "Error: " + e.message, "line": "Not done: working with files is switched off"}
    if name in WRITE_TOOLS:
        path = _arg(args, "path")
        try:
            return {"pending": _change(root, name, args)[3]}
        except BadCall:
            raise
        except EnvError as e:
            return {"text": "Error: " + e.message, "line": f"Could not change {_short(path)}"}
    if name == "list_files":
        r = _list(root)
        lines = [f"{f['path']} ({f['size']} bytes)" for f in r["files"]]
        if r["truncated"]:
            lines.append(f"[only the first {len(r['files'])} files are listed]")
        return {"text": "\n".join(lines) or "There are no text files in this folder.", "line": f"Listed {_plural(len(r['files']), 'file')}"}
    if name == "read_file":
        path = _arg(args, "path")
        try:
            text = _read(root, path)[2]
        except EnvError as e:
            return {"text": "Error: " + (MSG_PATH if e.message == MSG_REFUSED else e.message), "line": f"Could not read {_short(path)}"}
        return {"text": text or "(This file is empty.)", "line": f"Read {_short(path)}"}
    text = _arg(args, "text")
    if not text.strip():
        raise BadCall("Give a text to search for.")
    hits = _search(root, text.casefold())
    return {"text": "\n".join(hits) + (f"\n[stopped at {MATCHES_MAX} matches]" if len(hits) >= MATCHES_MAX else "") if hits else "No matches.",
            "line": f'Searched for "{_short(text, 40)}": {_plural(len(hits), "match")}'}


def _search(root, needle):
    """Bounded: only the files the listing gives (no links, nothing hidden or skipped), each read under the same rules."""
    hits = []
    for f in _list(root)["files"]:
        try:
            text = _read(root, f["path"])[2]
        except EnvError:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if needle in line.casefold():
                hits.append(f"{f['path']}:{n}: {line.strip()[:LINE_MAX]}")
                if len(hits) >= MATCHES_MAX:
                    return hits
    return hits


def _target(root, rel):
    """(path, current bytes or None for a new file) where a change may be written, under the reading rules."""
    parts = rel.split("/")
    name = parts[-1]
    if _bad_path(parts) or name[-1] in ". " or name.split(".")[0].upper() in RESERVED:
        raise EnvError(MSG_PATH)
    try:
        parent = root.joinpath(*parts[:-1]).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise EnvError("The folder for this file does not exist. Folders are not created: use an existing folder.")
    if not parent.is_dir() or not parent.is_relative_to(root) or _bad_path(parent.relative_to(root).parts + ("x.txt",)):
        raise EnvError(MSG_PATH)
    target = parent / name
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        if os.path.splitext(name)[1].lower() not in TEXT_EXTENSIONS:
            raise EnvError("A new file needs a name that ends in a text file type, such as .txt, .md or .py.")
        return target, None
    except OSError:
        raise EnvError(MSG_READ)
    if not stat.S_ISREG(st.st_mode):                     # a link (lstat does not follow it) or a special entry is never written
        raise EnvError("This path is a link or not a plain file, so it cannot be changed.")
    rel_real = "/".join(parent.relative_to(root).parts + (name,))
    try:
        data = _read(root, rel_real)[1]                  # a file that cannot be read cannot be replaced either
    except EnvError as e:
        raise EnvError(MSG_PATH if e.message == MSG_REFUSED else e.message.replace("be attached", "be changed").replace("to attach", "to change"))
    return target, data


def _encode(text, old):
    """The new bytes, in the style of the file they replace: same line endings, same byte order mark."""
    if "\x00" in text:
        raise EnvError("The new content is not plain text.")
    if old is not None:
        if b"\r\n" in old:
            text = text.replace("\r\n", "\n").replace("\n", "\r\n")
        if old.startswith(codecs.BOM_UTF8):
            text = "\ufeff" + text
    try:
        data = text.encode("utf-8")
    except UnicodeEncodeError:
        raise EnvError("The new content is not plain text.")
    if len(data) > FILE_MAX_BYTES:
        raise EnvError(f"The new content is larger than {FILE_MAX_BYTES // 1024} KB, which is too large.")
    return data


def _digest(data):
    return "" if data is None else hashlib.sha256(data).hexdigest()


def _change(root, name, args):
    """(target, current bytes or None, new bytes, preview for the person) for a write_file or edit_file request. Nothing is written here."""
    path = _arg(args, "path")
    target, old = _target(root, path)
    preview = {"path": path, "expect": _digest(old)}
    if name == "write_file":
        content = _arg(args, "content")
        data = _encode(content, old)
        if old is None:
            preview.update(action="create", content=content)
        else:
            old_text = old.decode("utf-8-sig")
            preview.update(action="replace", content=content, old_size=len(old), old_lines=len(old_text.splitlines()))
        return target, old, data, preview
    find, put = _arg(args, "old_text"), _arg(args, "new_text")
    if old is None:
        raise EnvError("This file does not exist. Use write_file to create a new file.")
    text, find, put = (s.replace("\r\n", "\n") for s in (old.decode("utf-8-sig"), find, put))   # the model usually writes \n
    if not find:
        raise EnvError("old_text is empty. Copy the exact text to replace from the file.")
    i = text.find(find)
    if i < 0:
        raise EnvError("old_text was not found in the file. Read the file again and copy the text exactly.")
    if text.find(find, i + 1) >= 0:
        raise EnvError("old_text occurs more than once in the file. Include more of the text around it so it occurs only once.")
    data = _encode(text[:i] + put + text[i + len(find):], old)
    preview.update(action="edit", old_text=find, new_text=put)
    return target, old, data, preview


def _write(target, data):
    """Atomic: a hidden temporary file in the same folder, then replaced in one step, so a crash never leaves half a file."""
    try:
        mode = stat.S_IMODE(os.stat(target).st_mode)
    except OSError:
        mode = 0o644
    try:
        fd, tmp = tempfile.mkstemp(prefix="." + target.name + ".", suffix=".tmp", dir=str(target.parent))
    except OSError:
        raise EnvError(MSG_SAVE_FILE)
    try:
        if os.name != "nt":
            os.chmod(tmp, mode)                          # the temporary file is private: give it the permissions the file has
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    except BaseException as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        if isinstance(e, OSError):
            raise EnvError(MSG_SAVE_FILE)
        raise


def apply_change(env_id, name, args, expect):
    """The person pressed Apply: check everything again, then write. `expect` is the file as the person saw it."""
    if name not in WRITE_TOOLS:
        raise EnvError(MSG_UNCLEAR)
    root = _allowed_root(env_id)
    target, old, data, preview = _change(root, name, args)
    if expect != preview["expect"]:
        raise EnvError("The file changed after the model asked, so nothing was saved.")
    _write(target, data)
    token = uuid.uuid4().hex
    with _UNDO_LOCK:
        _UNDO[token] = (env_id, root, preview["path"], old, _digest(data))
        while len(_UNDO) > UNDO_MAX:
            _UNDO.pop(next(iter(_UNDO)))
    return {"result": f"{'Created' if old is None else 'Saved'} {preview['path']}.", "undo": token}


def undo_change(env_id, token):
    """Put back what was there before, only while the file is still exactly as Apply left it.
    The one case where a file is removed: the model created it and nothing changed it since."""
    root = _allowed_root(env_id)
    with _UNDO_LOCK:
        u = _UNDO.get(token) if isinstance(token, str) else None
    if u is None or u[:2] != (env_id, root):             # the same environment and still the same folder
        raise EnvError(MSG_NO_UNDO)
    path, before, written = u[2:]
    try:
        target, now = _target(root, path)
    except EnvError:
        now = None
    if now is None or _digest(now) != written:
        with _UNDO_LOCK:
            _UNDO.pop(token, None)
        raise EnvError("The file was changed again or moved since, so this change cannot be undone.")
    if before is None:
        try:
            os.remove(target)
        except OSError:
            raise EnvError("The new file could not be removed. Close any program that may be using it and try again.")
    else:
        _write(target, before)
    with _UNDO_LOCK:
        _UNDO.pop(token, None)
    return {"message": "Undone. The new file was removed." if before is None else "Undone. The file is back as it was."}
