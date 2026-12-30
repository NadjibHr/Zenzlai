"""Models the user adds from Hugging Face, outside the built-in catalogue.

The user pastes a repository address. The file list is read live from the Hugging Face API, the
usable files are offered (single-file .gguf weights, and image projectors "mmproj"), and the chosen
file becomes a catalogue entry stored in the data folder as custom_models.json, so it survives
restarts and app updates. From then on the normal download, tuning, quality test and chat code
treat it like any other model (see catalogue.py).

Safety: the repository name is checked against a strict pattern before anything is sent, only
huggingface.co is contacted (redirects to other hosts are refused), answers are size-capped and
timed out, and a file is accepted only if it appears in a listing fetched by this module, never
because the browser says so. Only plain file names reach the disk.

Tests only: LOCALAI_HF_BASE replaces https://huggingface.co for the API listing, and only when it
points at this computer (http://127.0.0.1, localhost or [::1]); any other value is ignored.

Author: Zenzlawi
"""
import datetime
import json
import math
import os
import re
import socket
import ssl
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HF_BASE = "https://huggingface.co"
ENV_BASE = "LOCALAI_HF_BASE"
USER_AGENT = "Zenzlai/1.0"
TIMEOUT = 20
MAX_BYTES = 4 * 1024 * 1024          # a file listing is small JSON; anything larger is refused
MAX_PAGES = 5
STORE_NAME = "custom_models.json"
ID_PREFIX = "custom-"
ROLES = ("coder", "reason", "chat", "vision")
NAME_MAX = 60
DISK_MARGIN_MB = 512

REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}", re.ASCII)
_SEGMENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,199}", re.ASCII)
_SPLIT_RE = re.compile(r"-\d{5}-of-\d{5}\.gguf$", re.I)
_QUANT_RE = re.compile(r"(?<![A-Za-z0-9])((?:UD-)?(?:I?Q\d(?:_[A-Za-z0-9]+)*|BF16|F16|F32|MXFP4(?:_MOE)?))(?![A-Za-z0-9])", re.I)
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(10)), *(f"lpt{i}" for i in range(10))}
_HOSTS = {"huggingface.co", "www.huggingface.co"}
_NOT_MODELS = {"datasets", "spaces", "collections", "api", "models", "docs", "papers", "organizations",
               "settings", "blog", "join", "login", "new", "search", "tasks", "learn", "pricing"}

# ------------------------------------------------------------------ messages shown to the user

MSG_EMPTY = "Paste the address of a model on Hugging Face, for example owner/name."
MSG_BAD_REPO = ("That does not look like a Hugging Face model address. "
                "Paste something like owner/name or https://huggingface.co/owner/name.")
MSG_OTHER_HOST = "Only models on huggingface.co can be added here."
MSG_NOT_MODEL = "That address is not a model. Open the model's own page on Hugging Face and copy its address."
MSG_NOT_FOUND = "No model was found at that address. Check the spelling: it should look like owner/name."
MSG_NOT_FOUND_OR_PRIVATE = ("No public model was found at that address. Check the spelling (it should look like "
                            "owner/name). Private models cannot be downloaded here.")
MSG_GATED = ("This model needs a Hugging Face account or a signed agreement, so it cannot be downloaded here. "
             "Look for another copy of it that is open to everyone.")
MSG_NO_GGUF = ("This repository has no ready-to-run GGUF files. "
               "Look for a version of the model whose name ends in -GGUF.")
MSG_SPLIT_ONLY = ("This repository only has models cut into several parts (names ending in -00001-of-00003 and so on). "
                  "Those cannot be added here. Look for a version that is a single file.")
MSG_NO_INTERNET = "Hugging Face could not be reached. Check your internet connection and try again."
MSG_TIMEOUT = "Hugging Face took too long to answer. Check your internet connection and try again."
MSG_SSL = "A secure connection could not be made. Check the computer's date and time, then try again."
MSG_RATE = "Hugging Face is receiving too many requests from this connection. Wait a few minutes and try again."
MSG_SERVER = "Hugging Face is having a problem right now (error {code}). Try again later."
MSG_HTTP = "Hugging Face answered with error {code}. Try again later."
MSG_UNREADABLE = "Hugging Face sent an answer that could not be read. Try again later."
MSG_TOO_BIG = "This repository lists too many files to read here."
MSG_REDIRECT = "Hugging Face sent this request to another website, so it was stopped."
MSG_FILE_NOT_LISTED = "That file is not in this repository's list any more. Look the model up again."
MSG_MMPROJ_NOT_LISTED = "That image file is not in this repository's list any more. Look the model up again."
MSG_NO_FILE = "Choose one of the model files first."
MSG_NO_NAME = "Give the model a name."
MSG_NO_ROLES = "Tick at least one thing the model is for."
MSG_BAD_ROLES = "The list of uses was not understood."
MSG_PICTURES_NEED_FILE = "Pictures can be ticked only when an image file is chosen."
MSG_DUPLICATE = "This file is already in your list as {name}."
MSG_WONT_FIT = ("This file is too big for this computer. {reason} "
                "Press \"Install anyway\" only if you are sure.")
MSG_DISK = ("Not enough free disk space: about {need} GB is needed and only {free} GB is free on the storage drive. "
            "Free some space or choose a smaller file.")


class CustomError(Exception):
    """An error whose message is shown to the user as is."""

    def __init__(self, message, code=400, **extra):
        super().__init__(message)
        self.message, self.code, self.extra = message, code, extra


def _paths():
    import paths                      # looked up at call time: tests may swap the module
    return paths


# ------------------------------------------------------------------ validation

def parse_repo(text):
    """'owner/name' from what the user pasted: owner/name, huggingface.co/owner/name[/...],
    or https://huggingface.co/owner/name[/...]. Raises CustomError for anything else."""
    if not isinstance(text, str):
        raise CustomError(MSG_EMPTY)
    t = text.strip()
    if not t:
        raise CustomError(MSG_EMPTY)
    if len(t) > 400 or any(ord(c) < 32 or ord(c) == 127 for c in t):
        raise CustomError(MSG_BAD_REPO)
    low = t.lower()
    if "://" in low:
        try:                                  # e.g. https://[::1/a/b or a port that is not a number
            parts = urllib.parse.urlsplit(t)
            port = parts.port
        except ValueError:
            raise CustomError(MSG_BAD_REPO)
        if parts.scheme.lower() not in ("http", "https"):
            raise CustomError(MSG_OTHER_HOST)
        if parts.username or parts.password or port is not None or (parts.hostname or "") not in _HOSTS:
            raise CustomError(MSG_OTHER_HOST)
        path = parts.path
    elif low.startswith(("huggingface.co/", "www.huggingface.co/")):
        path = re.split(r"[?#]", t.split("/", 1)[1], maxsplit=1)[0]
    else:
        plain = t[:-1] if t.endswith("/") else t
        if REPO_RE.fullmatch(plain):
            return plain
        if "/" in plain and re.search(r"[A-Za-z0-9]\.[A-Za-z]", plain.split("/", 1)[0]):
            raise CustomError(MSG_OTHER_HOST)     # looks like some-other-site.com/...
        raise CustomError(MSG_BAD_REPO)
    segs = [s for s in path.split("/") if s]
    if len(segs) < 2:
        raise CustomError(MSG_BAD_REPO)
    if segs[0].lower() in _NOT_MODELS:
        raise CustomError(MSG_NOT_MODEL)
    repo = segs[0] + "/" + segs[1]
    if not REPO_RE.fullmatch(repo):
        raise CustomError(MSG_BAD_REPO)
    return repo


def safe_file(path):
    """True for a repository file path that may be downloaded: forward-slash folders and a plain
    .gguf file name, nothing that could escape the model folder or upset Windows."""
    if not isinstance(path, str) or not path or len(path) > 400 or "\\" in path or path.startswith("/"):
        return False
    segs = path.split("/")
    if any(not _SEGMENT_RE.fullmatch(s) or s in (".", "..") for s in segs):
        return False
    base = segs[-1]
    if not base.lower().endswith(".gguf") or len(base) <= 5:
        return False
    if base.split(".")[0].lower() in _RESERVED:
        return False
    return True


def local_name(path):
    import download
    return download._local_name(path)


# ------------------------------------------------------------------ listing

def api_base():
    """https://huggingface.co, or a local test server named in LOCALAI_HF_BASE (tests only)."""
    env = os.environ.get(ENV_BASE)
    if env:
        u = urllib.parse.urlsplit(env)
        if u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost", "::1"):
            return env.rstrip("/")
    return HF_BASE


class _SameHostOnly(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only when it stays on the same host (a renamed repository, for example)."""

    def __init__(self, base):
        super().__init__()
        b = urllib.parse.urlsplit(base)
        self.origin = (b.scheme, b.netloc.lower())

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        n = urllib.parse.urlsplit(urllib.parse.urljoin(req.full_url, newurl))
        if (n.scheme, n.netloc.lower()) != self.origin:
            raise CustomError(MSG_REDIRECT, 502)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _http_error(e):
    code = e.code
    reason = (e.headers.get("X-Error-Code") if e.headers else None) or ""
    if code == 404 or (code in (401, 403) and reason == "RepoNotFound"):
        return CustomError(MSG_NOT_FOUND if code == 404 else MSG_NOT_FOUND_OR_PRIVATE, 404)
    if code in (401, 403):
        return CustomError(MSG_GATED, 403)
    if code == 429:
        return CustomError(MSG_RATE, 429)
    if code >= 500:
        return CustomError(MSG_SERVER.format(code=code), 502)
    return CustomError(MSG_HTTP.format(code=code), 502)


def _network_error(e):
    reason = getattr(e, "reason", e)
    if isinstance(reason, ssl.SSLError) or isinstance(e, ssl.SSLError):
        return CustomError(MSG_SSL, 502)
    if isinstance(reason, (socket.timeout, TimeoutError)) or isinstance(e, (socket.timeout, TimeoutError)):
        return CustomError(MSG_TIMEOUT, 504)
    return CustomError(MSG_NO_INTERNET, 502)


def _get(url, base, budget):
    """(parsed JSON, Link header, bytes read) for one API request. budget = bytes still allowed."""
    opener = urllib.request.build_opener(_SameHostOnly(base))
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with opener.open(req, timeout=TIMEOUT) as r:
            raw = r.read(budget + 1)
            link = r.headers.get("Link") or ""
    except CustomError:
        raise
    except urllib.error.HTTPError as e:
        raise _http_error(e)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise _network_error(e)
    if len(raw) > budget:
        raise CustomError(MSG_TOO_BIG, 502)
    try:
        return json.loads(raw.decode("utf-8")), link, len(raw)
    except (UnicodeDecodeError, ValueError):
        raise CustomError(MSG_UNREADABLE, 502)


def _next_link(link, base, repo):
    """The rel="next" page of a listing, only when it stays on the same host and repository."""
    for part in link.split(","):
        m = re.match(r'\s*<([^>]+)>\s*;(.*)', part)
        if not m or not re.search(r'rel\s*=\s*"?next"?', m.group(2)):
            continue
        url = urllib.parse.urljoin(base + "/", m.group(1))
        u, b = urllib.parse.urlsplit(url), urllib.parse.urlsplit(base)
        if (u.scheme, u.netloc.lower()) == (b.scheme, b.netloc.lower()) and \
                u.path.startswith(f"/api/models/{repo}/tree/"):
            return url
    return None


def fetch_listing(repo):
    """Every file of the repository (raw API items). Raises CustomError with a plain message."""
    if not REPO_RE.fullmatch(repo or ""):
        raise CustomError(MSG_BAD_REPO)
    base = api_base()
    budget = MAX_BYTES
    info, _, used = _get(f"{base}/api/models/{repo}", base, budget)
    budget -= used
    if not isinstance(info, dict):
        raise CustomError(MSG_UNREADABLE, 502)
    if info.get("private") or info.get("gated") not in (None, False, "false", ""):
        raise CustomError(MSG_GATED, 403)
    items = []
    url = f"{base}/api/models/{repo}/tree/main?recursive=true"
    for _ in range(MAX_PAGES):
        page, link, used = _get(url, base, budget)
        budget -= used
        if not isinstance(page, list):
            raise CustomError(MSG_UNREADABLE, 502)
        items.extend(page)
        url = _next_link(link, base, repo)
        if not url:
            break
    return items


def _size(item):
    lfs = item.get("lfs")
    for v in ((lfs or {}).get("size") if isinstance(lfs, dict) else None, item.get("size")):
        if isinstance(v, int) and not isinstance(v, bool) and v > 0:
            return v
    return None


def quant_label(path):
    base = str(path).split("/")[-1]
    found = _QUANT_RE.findall(base[:-5] if base.lower().endswith(".gguf") else base)
    return found[-1].upper() if found else "GGUF"


def parse_listing(items):
    """{"weights": [...], "projectors": [...], "split_parts": n} from the raw API items.
    weights: single-file .gguf models; projectors: .gguf files whose name contains "mmproj".
    Both sorted by size, each {"file", "size_bytes", "quant"}."""
    weights, projectors, split = [], [], 0
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict) or it.get("type") != "file":
            continue
        path = it.get("path")
        if not isinstance(path, str) or not path.lower().endswith(".gguf"):
            continue
        if not safe_file(path):
            continue
        size = _size(it)
        if not size:
            continue
        base = path.split("/")[-1]
        entry = {"file": path, "size_bytes": size, "quant": quant_label(path)}
        if "mmproj" in base.lower():
            projectors.append(entry)
        elif _SPLIT_RE.search(base):
            split += 1
        else:
            weights.append(entry)
    key = lambda e: (e["size_bytes"], e["file"])
    return {"weights": sorted(weights, key=key), "projectors": sorted(projectors, key=key), "split_parts": split}


def default_projector(projectors):
    """The image file to preselect: the F16 one when there is one, else the largest."""
    if not projectors:
        return None
    by_size = sorted(projectors, key=lambda p: p["size_bytes"])
    f16 = [p for p in by_size if re.search(r"(?<![a-z0-9])f16(?![a-z0-9])", p["file"].split("/")[-1].lower())]
    return (f16 or by_size)[-1]["file"]


def suggest_name(repo):
    name = repo.split("/", 1)[1]
    name = re.sub(r"[-_.]gguf$", "", name, flags=re.I) or name
    return name[:NAME_MAX]


# ------------------------------------------------------------------ catalogue entry

def generic_recipe(weights_bytes):
    """The recipe of a model added by hand: the small set of options every catalogue model uses,
    plus a cap on thinking so a model that thinks cannot think forever. Sampling is left to the
    model's own defaults. Memory per 1k tokens of context is a deliberately high guess that grows
    with the file size (about 6 MB per GB of weights, between 32 and 256): it only steers the first
    estimate; the optimiser measures the real limit."""
    gb = weights_bytes / 1e9
    kv = int(min(256, max(32, math.ceil(gb * 6))))
    return {
        "base_args": ["-np", "1", "-fa", "on", "--jinja", "-ctk", "q8_0", "-ctv", "q8_0"],
        "optional_args": [
            {"args": ["--load-mode", "none"], "probe": "--load-mode"},
            {"args": ["--fit", "on"], "probe": "--fit"},
            {"args": ["--cache-ram", "2048"], "probe": "--cache-ram"},
            {"args": ["--reasoning-budget", "4096"], "probe": "--reasoning-budget"},
        ],
        "sampling": [],
        "ctx_candidates": [8192, 16384, 32768, 65536],
        "min_ctx": 8192,
        "kv_mb_per_1k_ctx": kv,
    }


def slugify(text):
    t = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode("ascii").lower()
    t = re.sub(r"[^a-z0-9]+", "-", t).strip("-")
    return t[:40].strip("-")


def clean_name(text):
    if not isinstance(text, str):
        return ""
    t = "".join(c for c in re.sub(r"\s+", " ", text) if unicodedata.category(c)[0] != "C")
    return re.sub(r" +", " ", t).strip()[:NAME_MAX].strip()


def build_model(repo, weights, projector, name="", roles=("chat",), uncensored=False, moe=False,
                model_id="custom-new", alias="custom-new"):
    """A catalogue entry (same shape as catalog.json) for one chosen file."""
    quant = weights.get("quant") or quant_label(weights["file"])
    vid = re.sub(r"[^a-z0-9]+", "_", quant.lower()).strip("_")[:40] or "gguf"
    mm = None
    if projector:
        mm = {"repo": repo, "file": projector["file"], "size_bytes": int(projector["size_bytes"])}
    return {
        "id": model_id, "name": name or suggest_name(repo), "alias": alias,
        "roles": [r for r in ROLES if r in roles],
        "uncensored": bool(uncensored), "vision": bool(mm), "thinking": True,
        "arch": "moe" if moe else "dense",
        "description": "Added by you from Hugging Face. Settings start safe; optimise it to tune them for this computer.",
        "custom": True,
        "source": {"repo": repo, "file": weights["file"], "added": datetime.date.today().isoformat()},
        "variants": [{"id": vid, "quant": quant, "quality_rank": 1, "repo": repo, "file": weights["file"],
                      "size_bytes": int(weights["size_bytes"]), "mmproj": mm}],
        "recipe": generic_recipe(int(weights["size_bytes"])),
    }


def valid_entry(m):
    """True for a stored entry that is safe to use (the file may have been edited by hand)."""
    try:
        if not isinstance(m, dict) or not isinstance(m.get("id"), str) or not m["id"].startswith(ID_PREFIX):
            return False
        if not re.fullmatch(r"custom-[a-z0-9-]{1,60}", m["id"], re.ASCII) or not isinstance(m.get("name"), str):
            return False
        if not isinstance(m.get("alias"), str) or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,80}", m["alias"], re.ASCII):
            return False
        vs = m.get("variants")
        if not isinstance(vs, list) or len(vs) != 1 or not isinstance(vs[0], dict):
            return False
        v = vs[0]
        if not re.fullmatch(r"[a-z0-9_]{1,40}", str(v.get("id")), re.ASCII):
            return False
        if not REPO_RE.fullmatch(str(v.get("repo"))) or not safe_file(v.get("file")) or "mmproj" in v["file"].lower():
            return False
        if not isinstance(v.get("size_bytes"), int) or v["size_bytes"] <= 0:
            return False
        mm = v.get("mmproj")
        if mm is not None:
            if not isinstance(mm, dict) or not REPO_RE.fullmatch(str(mm.get("repo"))) or not safe_file(mm.get("file")):
                return False
            if "mmproj" not in mm["file"].lower() or not isinstance(mm.get("size_bytes"), int) or mm["size_bytes"] <= 0:
                return False
        if not isinstance(m.get("recipe"), dict) or not isinstance(m.get("roles"), list):
            return False
        return all(r in ROLES for r in m["roles"]) and bool(m["roles"])
    except (TypeError, KeyError, AttributeError):
        return False


# ------------------------------------------------------------------ storage (data folder)

def store_file(root=None):
    root = root if root is not None else _paths().data_root()
    return None if root is None else Path(root) / STORE_NAME


def load_entries(root=None):
    """Stored custom entries, in the order they were added. A missing or damaged file gives []
    (a damaged one is first kept aside as custom_models.json.damaged, see paths.keep_damaged).
    OSError when it cannot be read now (see paths.read_text)."""
    f = store_file(root)
    if f is None:
        return []
    try:
        text = _paths().read_text(f)
        if text is None:
            return []
        data = json.loads(text)
    except ValueError:                       # UnicodeDecodeError is a ValueError too
        data = None
    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, list):
        keep = getattr(_paths(), "keep_damaged", None)     # tests may swap in a smaller paths module
        if keep is not None:
            keep(f)
        return []
    return [m for m in models if valid_entry(m)]


def _save_entries(entries):
    p = _paths()
    f = store_file()
    if f is None:
        raise CustomError("Choose a storage folder first.")
    p.atomic_write_json(f, {"version": 1, "models": entries})


def remove_entry(model_id):
    """Forget a custom entry. Returns True when one was removed."""
    p = _paths()
    with p.SETTINGS_LOCK:
        entries = load_entries()
        keep = [m for m in entries if m.get("id") != model_id]
        if len(keep) == len(entries):
            return False
        _save_entries(keep)
        return True


def restore_entry(model):
    """Undo of remove_entry."""
    p = _paths()
    with p.SETTINGS_LOCK:
        entries = load_entries()
        if valid_entry(model) and not any(m["id"] == model["id"] for m in entries):
            _save_entries(entries + [model])


def _unique(base, taken):
    if base not in taken:
        return base
    n = 2
    while f"{base}-{n}" in taken:
        n += 1
    return f"{base}-{n}"


def add_entry(model, builtin):
    """Give the entry a unique id and alias, then store it. Built-in ids and aliases are never
    reused, nor ids of installed models, of removed ones that can still come back, or of existing model folders. Returns the stored entry."""
    p = _paths()
    with p.SETTINGS_LOCK:
        entries = load_entries()
        for m in entries:
            v = m["variants"][0]
            if v["repo"].lower() == model["variants"][0]["repo"].lower() and v["file"] == model["variants"][0]["file"]:
                raise CustomError(MSG_DUPLICATE.format(name=m.get("name") or m["id"]), 409)
        settings = p.load_settings() or {}
        installed = settings.get("models") or {}
        removed = settings.get("removed") if isinstance(settings.get("removed"), dict) else {}
        waiting = [n["custom"] for n in removed.values() if isinstance(n, dict) and isinstance(n.get("custom"), dict)]
        built = list((builtin or {}).get("models") or [])
        ids = {m.get("id") for m in built + entries} | set(installed) | set(removed)
        aliases = {m.get("alias") for m in built + entries + waiting} | {e.get("alias") for e in installed.values() if isinstance(e, dict)}
        root = p.data_root()
        folder = Path(root) / "models" if root is not None else None
        if folder is not None and folder.is_dir():
            ids |= {x.name.lower() for x in folder.iterdir()}
        slug = slugify(model.get("name")) or slugify(model["variants"][0]["repo"].split("/")[1]) or "model"
        slug = slug[:40].strip("-") or "model"
        model = dict(model)
        model["id"] = _unique(ID_PREFIX + slug, ids)
        model["alias"] = _unique(slug, aliases | ids)
        _save_entries(entries + [model])
        return model


# ------------------------------------------------------------------ the two actions

def lookup(text, hw):
    """What the Models page shows after "Look it up". Raises CustomError."""
    import recommend
    repo = parse_repo(text)
    found = parse_listing(fetch_listing(repo))
    if not found["weights"]:
        raise CustomError(MSG_SPLIT_ONLY if found["split_parts"] else MSG_NO_GGUF, 404)
    pre = default_projector(found["projectors"])
    pre_item = next((x for x in found["projectors"] if x["file"] == pre), None)
    files = []
    for w in found["weights"]:
        model = build_model(repo, w, pre_item)
        ev = recommend.evaluate_variant(model, model["variants"][0], hw)
        files.append({**w, "verdict": ev["verdict"], "reason": ev["reason"], "need_mb": ev["need_mb"],
                      "est_ctx": ev["est_ctx"]})
    return {"repo": repo, "name": suggest_name(repo), "files": files,
            "projectors": [{**x, "default": x["file"] == pre} for x in found["projectors"]],
            "split_parts": found["split_parts"]}


def prepare(body, hw, free_mb=None):
    """Check an install request against a fresh listing and this computer.
    Returns the catalogue entry (without its final id and alias). Raises CustomError."""
    import recommend
    if not isinstance(body, dict):
        raise CustomError(MSG_BAD_REPO)
    repo = parse_repo(body.get("repo"))
    file, mmproj = body.get("file"), body.get("mmproj")
    if not isinstance(file, str) or not file:
        raise CustomError(MSG_NO_FILE)
    if mmproj is not None and not isinstance(mmproj, str):
        raise CustomError(MSG_MMPROJ_NOT_LISTED)
    mmproj = mmproj or None
    name = clean_name(body.get("name"))
    if not name:
        raise CustomError(MSG_NO_NAME)
    roles = body.get("roles")
    if not isinstance(roles, list) or not all(isinstance(r, str) for r in roles) or any(r not in ROLES for r in roles):
        raise CustomError(MSG_BAD_ROLES)
    if not roles:
        raise CustomError(MSG_NO_ROLES)
    if "vision" in roles and not mmproj:
        raise CustomError(MSG_PICTURES_NEED_FILE)
    found = parse_listing(fetch_listing(repo))                 # never trust the browser's copy
    weights = next((w for w in found["weights"] if w["file"] == file), None)
    if weights is None:
        raise CustomError(MSG_FILE_NOT_LISTED, 409)
    projector = None
    if mmproj:
        projector = next((x for x in found["projectors"] if x["file"] == mmproj), None)
        if projector is None:
            raise CustomError(MSG_MMPROJ_NOT_LISTED, 409)
        if local_name(projector["file"]).lower() == local_name(weights["file"]).lower():
            raise CustomError(MSG_MMPROJ_NOT_LISTED, 409)
    model = build_model(repo, weights, projector, name, roles, bool(body.get("uncensored")), bool(body.get("moe")))
    variant = model["variants"][0]
    ev = recommend.evaluate_variant(model, variant, hw)
    if ev["verdict"] == "no" and body.get("confirm") is not True:
        raise CustomError(MSG_WONT_FIT.format(reason=ev["reason"]), 409, needs_confirm=True)
    total = variant["size_bytes"] + (projector["size_bytes"] if projector else 0)
    if free_mb is not None and total / 1048576 + DISK_MARGIN_MB > free_mb:
        raise CustomError(MSG_DISK.format(need=f"{(total / 1048576 + DISK_MARGIN_MB) / 1024:.1f}",
                                          free=f"{free_mb / 1024:.1f}"), 409)
    return model
