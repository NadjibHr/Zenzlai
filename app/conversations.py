"""Kept conversations: one file each, <data root>/conversations/<id>.json, and only when the person chose to keep them.

The choice is `keep_conversations` in settings.json: true, false, or missing while the question is open. Only true lets
save() write. A file holds `history` (what the model gets) and `shown` (what the person sees). Each picture is a file of
its own, <id>-<number>.pic, with the data URL as the page sent it; the conversation holds the number only.
Titles and texts never go into a message, a warning or the report.
"""
import errno
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

import paths

FOLDER, SETTING = "conversations", "keep_conversations"
MAX_BYTES = 64 * 1024 * 1024                          # one conversation with its pictures
TITLE_MAX = 60
ROLES = {"user", "assistant", "tool"}
KINDS = {"me", "ai", "line", "edit", "note", "mark"}
ID = re.compile(r"[0-9a-f]{16}")
# every name this module writes, also what a save leaves behind when the program is closed in the middle of it
OWN = re.compile(r"([0-9a-f]{16})(?:\.json(?:\.damaged|\.[a-z0-9_]+\.tmp)?|-[0-9]+\.pic)")
PICTURE = re.compile(r"data:image/(?:png|jpeg);base64,[A-Za-z0-9+/]+={0,2}")

MSG_FIRST = "Choose a storage folder first."
MSG_UNCLEAR = "The request was not understood."
MSG_PICTURE = "it has a picture that is not a PNG or JPEG file."
MSG_GONE = "This conversation was not found. It may have been deleted."
MSG_READ = "This conversation could not be read. Close any program that may be using its file and try again."
MSG_OFF = "Conversations are not kept. You can switch it on in Settings."
MSG_LARGE = "it is larger than 64 MB with its pictures. Start a new conversation to keep what comes next."
MSG_FULL = "the drive is full."
MSG_SAVE = "the file could not be written. Check that the storage folder is still there."
MSG_CHOICE = "Your choice could not be saved. Check that the storage folder is still there and that the drive is not full."
MSG_DELETE = "The conversation could not be deleted. Close any program that may be using its files and try again."
MSG_DELETE_ALL = "Some conversations could not be deleted. Close any program that may be using their files and try again."

_LOCK = threading.RLock()                             # held for every read and write: Windows does not replace a file that is being read
_SEEN = {}                                            # path -> (time and size of the file, what the list needs from it)
STAMP = {"n": 0}                                      # goes up with every change, so that another window reads the list again


class ConversationError(Exception):
    def __init__(self, message, code=400, **extra):
        super().__init__(message)
        self.message, self.code, self.extra = message, code, extra


# ------------------------------------------------------------------ the choice

def choice(settings=None):
    """True, False, or None while the person has not answered."""
    v = (paths.load_settings() if settings is None else settings).get(SETTING)
    return v if isinstance(v, bool) else None


def choose(keep):
    if not isinstance(keep, bool):
        raise ConversationError(MSG_UNCLEAR)
    with _LOCK, paths.SETTINGS_LOCK:                  # after "no" has been answered, no save is still under way
        if _folder() is None:
            raise ConversationError(MSG_FIRST)
        s = paths.load_settings()
        s[SETTING] = keep
        try:
            paths.save_settings(s)
        except OSError:
            raise ConversationError(MSG_CHOICE, 500)
        STAMP["n"] += 1


# ------------------------------------------------------------------ files

def _folder():
    root = paths.data_root()
    return None if root is None else Path(root) / FOLDER


def _file(cid):
    base = _folder()
    if base is None or not isinstance(cid, str) or not ID.fullmatch(cid):
        raise ConversationError(MSG_GONE, 404)
    return base / f"{cid}.json"


def _own_files():
    """{id: its files, the conversation itself last}. Other files in the folder are never touched."""
    base, out = _folder(), {}
    try:
        names = sorted(os.listdir(base)) if base else []
    except OSError:
        return {}
    for name in names:
        m = OWN.fullmatch(name)
        if m:
            out.setdefault(m.group(1), []).append(base / name)
    for cid, files in out.items():
        files.sort(key=lambda p: p.name == f"{cid}.json")
    return out


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _dicts(v):
    return isinstance(v, list) and all(isinstance(x, dict) for x in v)


def _valid(c, cid):
    return (isinstance(c, dict) and c.get("id") == cid and type(c.get("rev")) is int and isinstance(c.get("title"), str)
            and _is_number(c.get("updated")) and _dicts(c.get("history")) and _dicts(c.get("shown"))
            and isinstance(c.get("pictures"), dict) and all(n.isascii() and n.isdigit() and isinstance(mark, str) for n, mark in c["pictures"].items()))


def _read(f):
    """The conversation in this file, or None when it is gone. OSError when it is there but cannot be read now.
    A damaged file gets another name, so that it is out of the way but not lost."""
    try:
        c = json.loads(f.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (ValueError, RecursionError):
        c = None
    if _valid(c, f.stem):
        return c
    aside = f.with_name(f.name + ".damaged")
    try:
        os.replace(f, aside)
    except OSError:
        return None
    paths.note_damaged(f, f"A kept conversation could not be read because its file was damaged. It is no longer in the list; the file is now {FOLDER}/{aside.name}.")
    return None


def _picture(cid, n):
    if not (isinstance(n, str) and n.isascii() and n.isdigit()):
        return None
    try:
        url = _file(cid).with_name(f"{cid}-{n}.pic").read_text(encoding="ascii")
    except (OSError, ValueError):
        return None
    return url if PICTURE.fullmatch(url) else None


def _swap(history, shown, change):
    """Both lists with every picture replaced by change(picture). One that is lost becomes the word the model gets for old pictures."""
    def part(p):
        if not (isinstance(p, dict) and p.get("type") == "image_url"):
            return p
        url = change(p["image_url"].get("url") if isinstance(p.get("image_url"), dict) else None)
        return {"type": "image_url", "image_url": {"url": url}} if url else {"type": "text", "text": "[picture]"}
    return ([dict(m, content=[part(p) for p in m["content"]]) if isinstance(m.get("content"), list) else m for m in history],
            [dict(x, pic=change(x["pic"]) or "") if x.get("pic") else x for x in shown])


# ------------------------------------------------------------------ list, open, save, delete

def listing():
    """id, title, updated and model_id of every kept conversation, newest first. Reads a file again only when it has changed."""
    out = []
    with _LOCK:
        for cid, files in _own_files().items():
            f = files[-1]
            if f.name != f"{cid}.json":
                continue
            try:
                st = f.stat()
                mark, (seen, head) = (st.st_mtime_ns, st.st_size), _SEEN.get(str(f), (None, None))
                c = _read(f) if seen != mark else None
            except OSError:
                continue
            if seen != mark:
                if c is None:
                    continue
                head = {"id": cid, "title": c["title"], "updated": c["updated"], "model_id": c.get("model_id") or ""}
                _SEEN[str(f)] = (mark, head)
            out.append(dict(head))
    return sorted(out, key=lambda c: c["updated"], reverse=True)


def count():
    return sum(files[-1].name == f"{cid}.json" for cid, files in _own_files().items())


def load(cid):
    f = _file(cid)
    with _LOCK:
        try:
            c = _read(f)
        except OSError:
            raise ConversationError(MSG_READ, 500)
        if c is None:
            raise ConversationError(MSG_GONE, 404)
        got = {}

        def back(n):
            if n not in got:
                got[n] = _picture(cid, n)
            return got[n]
        history, shown = _swap(c["history"], c["shown"], lambda n: back(n) if isinstance(n, str) else None)
    return {**{k: c.get(k) for k in ("id", "rev", "title", "created", "updated", "model_id", "env", "written")}, "history": history, "shown": shown}


def _title(shown):
    text = next((x["text"].strip() for x in shown if x["k"] == "me" and isinstance(x.get("text"), str) and x["text"].strip()), "Conversation")
    line = " ".join(text.splitlines()[0].split())
    return line if len(line) <= TITLE_MAX else line[:TITLE_MAX - 1].rstrip() + "…"


def save(body):
    """Write one conversation and answer with its id, rev, title and updated. Without an id, or when the file has changed
    since the page read it (another window) or is gone, it becomes a new conversation: nothing is overwritten."""
    history, shown = body.get("history"), body.get("shown")
    if (not _dicts(history) or not _dicts(shown) or any(not isinstance(m.get("role"), str) or m["role"] not in ROLES for m in history)
            or any(not isinstance(x.get("k"), str) or x["k"] not in KINDS for x in shown) or not any(x["k"] == "me" for x in shown)):
        raise ConversationError(MSG_UNCLEAR)
    with _LOCK:
        if choice() is not True:
            raise ConversationError(MSG_OFF, 409, not_kept=True)
        now, cid, old = time.time(), body.get("id"), None
        if cid:
            try:
                old = _read(_file(cid))
            except OSError:
                raise ConversationError(MSG_SAVE, 500)
            if old is not None and old["rev"] != body.get("rev"):
                old = None
        if old is None:
            new_id = os.urandom(8).hex()
            while _file(new_id).exists():
                new_id = os.urandom(8).hex()

            def past(v):                              # only for one that comes back after Undo
                return v if not cid and _is_number(v) and 0 < v <= now else now
            head = {"id": new_id, "rev": 1, "created": past(body.get("created")), "updated": past(body.get("updated"))}
            cid = new_id
        else:
            head = {"id": cid, "rev": old["rev"] + 1, "created": old.get("created"), "updated": now}
        base = _folder()
        known = dict(old["pictures"]) if old else {}
        number, fresh, used = {h: n for n, h in known.items()}, {}, {}

        def away(url):
            if not isinstance(url, str) or not PICTURE.fullmatch(url):
                raise ConversationError(MSG_PICTURE)
            mark = hashlib.sha256(url.encode("ascii")).hexdigest()
            n = number.get(mark)
            if n is None:
                n = number[mark] = str(max([int(k) for k in number.values()], default=0) + 1)
            if n not in used and not (n in known and (base / f"{cid}-{n}.pic").is_file()):
                fresh[n] = url
            used[n] = (mark, len(url))
            return n
        history, shown = _swap(history, shown, away)
        data = {**head, "title": _title(shown), "model_id": body.get("model_id") if isinstance(body.get("model_id"), str) else "",
                "env": body.get("env") if isinstance(body.get("env"), str) else "", "written": body.get("written") if _is_number(body.get("written")) else 0,
                "pictures": {n: mark for n, (mark, _) in used.items()}, "history": history, "shown": shown}
        if len(json.dumps(data, ensure_ascii=False).encode("utf-8", "replace")) + sum(size for _, size in used.values()) > MAX_BYTES:
            raise ConversationError(MSG_LARGE, 413)
        written = []
        try:
            base.mkdir(parents=True, exist_ok=True)
            for n, url in fresh.items():
                written.append(base / f"{cid}-{n}.pic")
                written[-1].write_text(url, encoding="ascii")
            paths.atomic_write_json(base / f"{cid}.json", data)
        except (OSError, ValueError) as e:            # ValueError: half a character, which cannot be written
            for f in written:
                _try_unlink(f)
            raise ConversationError(MSG_FULL if getattr(e, "errno", None) == errno.ENOSPC else MSG_SAVE, 500)
        for n in set(known) - set(used):
            _try_unlink(base / f"{cid}-{n}.pic")
        STAMP["n"] += 1
    return {"id": cid, "rev": head["rev"], "title": data["title"], "updated": head["updated"]}


def _try_unlink(f):
    try:
        f.unlink(missing_ok=True)
    except OSError:
        pass


def _remove(cid, files):
    """The pictures go first: when one is in use, the conversation stays in the list and can be deleted again."""
    for f in files:
        f.unlink(missing_ok=True)
    _SEEN.pop(str(_folder() / f"{cid}.json"), None)
    STAMP["n"] += 1


def delete(cid):
    f = _file(cid)
    with _LOCK:
        files = _own_files().get(cid) or []
        if f not in files:
            raise ConversationError(MSG_GONE, 404)
        try:
            _remove(cid, files)
        except OSError:
            raise ConversationError(MSG_DELETE, 500)


def delete_all():
    """Every kept conversation, also damaged files and what an interrupted save left. Answers how many conversations went."""
    n, failed = 0, False
    with _LOCK:
        for cid, files in _own_files().items():
            try:
                _remove(cid, files)
                n += files[-1].name == f"{cid}.json"
            except OSError:
                failed = True
        try:
            if _folder():
                _folder().rmdir()                     # only when nothing else is in it
        except OSError:
            pass
    if failed:
        raise ConversationError(MSG_DELETE_ALL, 500)
    return n
