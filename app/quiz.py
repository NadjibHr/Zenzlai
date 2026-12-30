"""Quality test: ask an installed model short questions with known answers and count the right ones.

Three tests, with their questions in the quiz/ folder next to this file:
  reasoning  numeric questions; the model ends with "ANSWER: <number>", graded with a tolerance
  code       small Python functions; the model's code is run against hidden checks (and checked
             first when strict protection is on)
  pictures   questions about pictures shipped in quiz/pictures (only for models that read pictures)

One job per model, run in a background thread like the tuner: start / status / all_jobs / cancel.
The model is loaded through runner.start and the engine is always stopped at the end.
Scores are saved in settings.json under the model: "quality": {"reasoning": {"score", "total", "date"}};
the code test's entry also has "strict": true or false, the protection used for that run.

The code test is part of the default set for coding models (role "coder") and can be left out;
for other models it is offered but runs only when it is asked for by name.

Running code written by the model
---------------------------------
The code test runs programs written by the model on the user's computer. Each run has a
"strict protection" choice, off unless the request asks for it (start(..., strict=True)); it
is not remembered between runs, and the job and the saved code score record which was used.

Strict protection OFF (the default for a run):
  The program runs as an ordinary Python program, with the user's rights. Nothing checks it
  before it runs and nothing watches what it does: it CAN read, change or delete the user's
  files, use the network, and do anything else a program run by the user can do. What still
  applies is only what never refuses a correct answer: a separate Python process started with
  -I -S -B (no user site folder, no environment variables read), in a new empty temporary
  folder that is deleted afterwards, with a minimal environment, stdin closed, its output
  capped, print() output thrown away, the result written after a random marker, and killed
  after 5 seconds. Operating-system limits: on Windows a job object caps its memory and allows
  one process only (no child processes), and closing it kills the process; on macOS (and
  Linux) limits on CPU time, memory, file size (no file can be written or grown) and new
  processes (resource.setrlimit; macOS may ignore the memory limit). A demo block
  `if __name__ == "__main__":` is dropped before running. A program can also read the marker
  and fake its own score.

Strict protection ON: each program goes through three layers:
  1. A check before running (check_code): the code is parsed, never run, and refused unless it
     imports only a short list of pure modules (maths, text, collections...) and, from each,
     only a listed set of names. Helpers that look up an attribute from a text name or that
     build and run code are not on those lists (functools.wraps and update_wrapper, dataclasses,
     namedtuple, typing.NamedTuple, string.Formatter, operator.attrgetter...). The check also
     refuses names and attributes that reach files, programs, the network or Python's internals
     (open, exec, eval, __import__, getattr, type, any __dunder__ name, frame and generator
     internals such as gi_frame or f_back under any role, "{0.x}"-style lookups in format
     texts, class patterns with positions, metaclasses). Two further rules are only a best
     effort: texts containing "__" or an internal name are refused (a text can be put together
     at run time), and a private "_x" attribute is refused unless the code defines that name
     somewhere itself.
  2. A separate Python process, started with -I -S -B (no user site, no environment variables
     read), in a new empty temporary folder that is deleted afterwards, with a minimal
     environment, stdin closed, output capped, and a hard time limit after which it is killed.
     Everything the process needs is prepared first: the allowed modules are imported, the
     code and its checks are compiled and turned into plain functions, the way the result is
     written is warmed up. Then, just before the model's code runs, an audit hook is added that
     refuses EVERY audited event except id(): opening files, any os or process call, sockets,
     ctypes, imports of anything not already loaded, compile and exec, frame access
     (sys._getframe, gi_frame...), new audit hooks, changing a function's code. The hook keeps
     no state and reads no variable, so there is no switch for the code to find and turn off,
     even if it got hold of the runner's own frames or objects; Python offers no way to remove
     a hook. The result goes back through the output pipe that was already open; print()
     output is thrown away.
  3. Operating-system limits on that process: on macOS (and Linux) CPU time, memory, file size
     and no new processes (resource.setrlimit; macOS may ignore the memory limit); on Windows a
     job object caps its memory and forbids child processes, and closing it kills the process.
What this does NOT give: a real sandbox. The process still runs as the user, with the user's
rights. Layer 2 only covers what Python reports to audit hooks: a program that got past
layer 1 could still do the unreported things (for example look whether a path exists or can be
written, read the working folder's name, copy or write to the file handles it already has and
so fake its own score, or get the runner's frames through a signal handler, which hold nothing
that turns the hook off). This list comes from trying them on Windows; it is not complete. And
a flaw in
Python itself (a memory bug) could get around the hook altogether. On Windows nothing at the
operating-system level stops reading or writing the user's files if that happened. The layers
make an accident or an attempt by a model very unlikely to do harm, nothing more. They also
refuse some correct answers (for example ones using type(), dataclasses or functools.wraps),
which then score as wrong.

run_checks and grade_code use strict protection unless they are told otherwise; a test job
passes the choice made for the run.

Author: Zenzlawi
"""
import ast
import base64
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import catalogue
import paths
import runner

try:
    import tuner
except Exception:          # the tuner is optional for this module
    tuner = None

QUIZ_DIR = Path(__file__).resolve().parent / "quiz"
TESTS = ("reasoning", "code", "pictures")
TITLES = {"reasoning": "Reasoning", "code": "Code", "pictures": "Pictures"}

LOAD_TIMEOUT = 300
TOKENS_THINKING = 6144       # thinking models write a long reasoning before the answer
TOKENS_PLAIN = 6144          # small models also reason out loud at length: measured, 2048 cut off 6 answers in 10
PROMPT_RESERVE = 1536        # room kept in the memory window for the question (and a picture)
TIMEOUT_THINKING = 600       # seconds allowed per question
TIMEOUT_PLAIN = 600
TOLERANCE = 0.01             # numeric answers: 1% either way

CODE_TIME_LIMIT = 5.0        # seconds per code task (all its checks together)
CODE_OUTPUT_LIMIT = 64 * 1024
CODE_MEMORY_MB = 512

# Modules the code may import, and the names it may take from each ("*": every public name
# that is not a module, from __all__ when the module has one). Kept small on purpose: the five
# tasks need little, and every extra helper is something to audit.
ALLOWED_NAMES = {
    "math": "*", "itertools": "*", "heapq": "*", "bisect": "*", "collections.abc": "*",
    "__future__": "*",
    "functools": frozenset({"reduce", "lru_cache", "cache", "cmp_to_key", "partial", "total_ordering"}),
    "collections": frozenset({"Counter", "defaultdict", "deque", "OrderedDict", "ChainMap", "abc"}),
    "string": frozenset({"ascii_letters", "ascii_lowercase", "ascii_uppercase", "digits", "hexdigits",
                         "octdigits", "punctuation", "printable", "whitespace", "capwords"}),
    "re": frozenset({"compile", "search", "match", "fullmatch", "split", "findall", "finditer", "sub",
                     "subn", "escape", "error", "Pattern", "Match", "NOFLAG", "A", "ASCII", "I",
                     "IGNORECASE", "M", "MULTILINE", "S", "DOTALL", "U", "UNICODE", "X", "VERBOSE"}),
    "operator": frozenset({"abs", "add", "and_", "concat", "contains", "countOf", "eq", "floordiv", "ge",
                           "getitem", "gt", "index", "indexOf", "inv", "invert", "is_", "is_not",
                           "itemgetter", "le", "lshift", "lt", "matmul", "mod", "mul", "ne", "neg",
                           "not_", "or_", "pos", "pow", "rshift", "sub", "truediv", "truth", "xor"}),
    "typing": frozenset({"Any", "AbstractSet", "Callable", "ChainMap", "Collection", "Counter",
                         "DefaultDict", "Deque", "Dict", "FrozenSet", "Generator", "Hashable",
                         "Iterable", "Iterator", "List", "Mapping", "MutableMapping",
                         "MutableSequence", "MutableSet", "NoReturn", "Optional", "OrderedDict",
                         "Reversible", "Sequence", "Set", "Sized", "Tuple", "Type", "Union",
                         "TYPE_CHECKING"}),
}
ALLOWED_MODULES = frozenset(ALLOWED_NAMES)
# names that may not appear at all (as a variable, a call, or an imported name)
FORBIDDEN_NAMES = frozenset({
    "open", "exec", "eval", "compile", "__import__", "input", "breakpoint", "globals", "locals",
    "vars", "getattr", "setattr", "delattr", "help", "exit", "quit", "memoryview", "copyright",
    "credits", "license", "attrgetter", "methodcaller", "Formatter", "get_type_hints", "ForwardRef",
    "update_wrapper", "wraps", "singledispatch", "singledispatchmethod", "namedtuple", "NamedTuple",
    "TypedDict", "make_dataclass", "dataclass", "TypeVar", "NewType",
    "type",               # type(name, bases, dict) builds classes with any names; isinstance() is enough
})
# attribute names that lead to modules or that hand out attribute lookups by text
FORBIDDEN_ATTRS = frozenset({
    "sys", "os", "builtins", "modules", "subprocess", "importlib", "io", "shutil", "socket",
    "ctypes", "inspect", "types", "gc", "posix", "nt", "marshal", "pickle", "mro",
    "attrgetter", "methodcaller", "Formatter", "get_type_hints", "ForwardRef", "format_map",
    "update_wrapper", "wraps", "register",
})
# frame, generator and code internals: refused as any name at all (attribute, variable, keyword,
# parameter, pattern), and inside texts (best effort: a text can be put together at run time)
FRAME_NAMES = frozenset({
    "gi_frame", "gi_code", "gi_yieldfrom", "cr_frame", "cr_code", "cr_await", "ag_frame", "ag_code",
    "ag_await", "tb_frame", "tb_next", "f_back", "f_globals", "f_locals", "f_builtins", "f_code",
    "f_trace", "cell_contents",
})
NOT_ALLOWED = "used something that is not allowed"

_jobs = {}
_order = []
_jobs_lock = threading.Lock()
_cancel = {}
_active = None
_sets = {}


class Cancelled(Exception):
    pass


class _Failed(Exception):
    pass


# ---------------------------------------------------------------- question sets

def load_set(test):
    """The question set of one test (cached)."""
    if test not in _sets:
        with open(QUIZ_DIR / f"{test}.json", encoding="utf-8") as f:
            _sets[test] = json.load(f)
    return _sets[test]


def can_see(entry):
    """True when the installed model reads pictures (it has an image projector that this engine can use)."""
    e = entry or {}
    return bool(e.get("vision") and e.get("mmproj")) and (not e.get("mmproj_engine") or runner.reads_pictures(e, paths.load_settings() or {}))


def offered_tests(entry):
    return ["reasoning", "code"] + (["pictures"] if can_see(entry) else [])


def default_tests(entry):
    """The tests run when none are named, and the ones the page ticks first. The code test is in
    it for coding models only; for the others it is offered but left unticked."""
    out = ["reasoning"]
    if "coder" in ((entry or {}).get("roles") or []):
        out.append("code")
    if can_see(entry):
        out.append("pictures")
    return out


def choose_tests(entry, tests=None):
    """The tests to run, in a fixed order. Raises ValueError with a plain message."""
    if not tests:
        return default_tests(entry)
    if not isinstance(tests, (list, tuple)) or not all(isinstance(t, str) for t in tests):
        raise ValueError("The list of tests was not understood.")
    for t in tests:
        if t not in TESTS:
            raise ValueError(f"There is no test called {t!r}.")
    if "pictures" in tests and not can_see(entry):
        raise ValueError("This model cannot read pictures, so it cannot take the pictures test.")
    return [t for t in TESTS if t in tests]


# ---------------------------------------------------------------- grading

_THINK = re.compile(r"<think>.*?</think>", re.S | re.I)
_NUM = re.compile(r"(?<![\w.])-?(?:\d{1,3}(?:[,   ]\d{3})+|\d+)(?:\.\d+)?(?:[eE][-+]?\d+)?")
_MARK = re.compile(r"\banswer\b\s*\**\s*[:=]", re.I)


def visible_text(text):
    """The answer without its thinking part. Empty when the thinking was never closed."""
    t = _THINK.sub("", text or "")
    if re.search(r"<think>", t, re.I):
        return ""
    return t.strip()


def _to_float(token):
    return float(re.sub(r"[,   ]", "", token))


def extract_number(text):
    """The final number of an answer: the first number after the last "ANSWER:", else the last
    number in the text. None when there is none."""
    t = visible_text(text).replace("−", "-")
    if not t:
        return None
    marks = list(_MARK.finditer(t))
    if marks:
        m = _NUM.search(t, marks[-1].end())
        return _to_float(m.group(0)) if m else None
    found = _NUM.findall(t)
    return _to_float(found[-1]) if found else None


def answer_text(text):
    """The text of the final answer: the line after the last "ANSWER:", else the last line."""
    t = visible_text(text)
    if not t:
        return ""
    marks = list(_MARK.finditer(t))
    if marks:
        rest = t[marks[-1].end():].strip()
        return rest.splitlines()[0] if rest else ""
    lines = [ln for ln in t.splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def _fmt(x):
    return str(int(x)) if float(x).is_integer() else f"{x:g}"


def grade_number(text, expected, tol=TOLERANCE):
    """(ok, note) for a numeric answer."""
    got = extract_number(text)
    if got is None:
        return False, "No number was found in the answer."
    ok = abs(got - expected) <= max(abs(expected) * tol, 1e-9)
    return ok, "" if ok else f"Answered {_fmt(got)}, expected {_fmt(expected)}."


def grade_words(text, accept, reject=()):
    """(ok, note) for a one-word answer: an accepted word and no rejected one."""
    ans = answer_text(text)
    words = set(re.findall(r"[a-z]+", ans.lower()))
    ok = any(a in words for a in accept) and not any(r in words for r in reject)
    if ok:
        return True, ""
    shown = ans.strip()[:40] or "nothing"
    return False, f"Answered {shown!r}, expected {accept[0]!r}."


def extract_code(text):
    """The longest fenced code block of the answer, or the whole answer when it has none."""
    t = visible_text(text)
    blocks = re.findall(r"```[^\n]*\n(.*?)```", t, re.S)
    if blocks:
        return max(blocks, key=len)
    m = re.search(r"```[^\n]*\n(.*)$", t, re.S)       # opened but never closed
    return m.group(1) if m else t


# ---------------------------------------------------------------- code check before running

def _is_dunder(name):
    return name.startswith("__") and name.endswith("__") and len(name) > 4


def _is_main_guard(node):
    """`if __name__ == "__main__":` - a demo block that never runs here; it is dropped."""
    t = node.test if isinstance(node, ast.If) else None
    return (isinstance(t, ast.Compare) and isinstance(t.left, ast.Name) and t.left.id == "__name__"
            and len(t.ops) == 1 and isinstance(t.ops[0], ast.Eq) and len(t.comparators) == 1
            and isinstance(t.comparators[0], ast.Constant) and t.comparators[0].value == "__main__")


def _module(name):
    import importlib
    return importlib.import_module(name)


def _name_ok(modname, name):
    """True when `name` may be taken from the allowed module `modname`."""
    allowed = ALLOWED_NAMES.get(modname)
    if allowed is None or name.startswith("_"):
        return False
    if allowed == "*":
        public = getattr(_module(modname), "__all__", None)
        return name in public if public is not None else True
    return name in allowed


def _identifiers(node):
    """Every identifier a node writes in the source (whatever its role)."""
    if isinstance(node, ast.Name):
        yield node.id
    elif isinstance(node, ast.Attribute):
        yield node.attr
    elif isinstance(node, ast.arg):
        yield node.arg
    elif isinstance(node, ast.keyword) and node.arg:
        yield node.arg
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        yield node.name
    elif isinstance(node, ast.alias):
        yield node.name
        if node.asname:
            yield node.asname
    elif isinstance(node, (ast.Global, ast.Nonlocal)):
        yield from node.names
    elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
        yield node.name
    elif isinstance(node, ast.MatchMapping) and node.rest:
        yield node.rest
    elif isinstance(node, ast.MatchClass):
        yield from node.kwd_attrs


def _own_private(tree):
    """Private ("_x") names the code defines itself: those it may read back as attributes."""
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            out.add(node.id)
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):
            out.add(node.attr)
        elif isinstance(node, ast.arg):
            out.add(node.arg)
    return {n for n in out if n.startswith("_")}


def _format_ok(text):
    """True when a format text only places values ("{}", "{0}", "{x:>5}") and never looks up
    an attribute or an item ("{0.attr}", "{0[key]}"), also inside nested format specs."""
    import string
    try:
        parts = list(string.Formatter().parse(text))
    except (ValueError, TypeError):
        return False
    for _, field, spec, _ in parts:
        if field is not None and ("." in field or "[" in field):
            return False
        if spec and not _format_ok(spec):
            return False
    return True


def check_code(source):
    """(ok, reason, code_to_run). The code is parsed, never run. See the module notes."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, MemoryError, RecursionError):
        return False, "The code could not be read as Python.", None
    tree.body = [n for n in tree.body if not _is_main_guard(n)]
    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    module_names = {}                 # name bound by "import x" -> module name
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name not in ALLOWED_MODULES:
                    return False, NOT_ALLOWED + f" (import {a.name})", None
                if a.asname:
                    module_names[a.asname] = a.name
                else:
                    top = a.name.split(".")[0]
                    module_names[top] = top
        elif isinstance(node, ast.ImportFrom):
            if node.level or node.module not in ALLOWED_MODULES:
                return False, NOT_ALLOWED + f" (import from {node.module})", None
            mod = _module(node.module)
            for a in node.names:
                if a.name == "*" or a.name in FORBIDDEN_NAMES:
                    return False, NOT_ALLOWED + f" ({a.name})", None
                obj = getattr(mod, a.name, None)
                if isinstance(obj, type(ast)):
                    if obj.__name__ not in ALLOWED_MODULES:
                        return False, NOT_ALLOWED + f" ({a.name})", None
                elif not _name_ok(node.module, a.name):
                    return False, NOT_ALLOWED + f" ({node.module}.{a.name})", None
    for name in module_names:
        if name in FORBIDDEN_NAMES or _is_dunder(name):
            return False, NOT_ALLOWED + f" ({name})", None
    own = _own_private(tree)
    for node in ast.walk(tree):
        for ident in _identifiers(node):
            if ident in FRAME_NAMES:
                return False, NOT_ALLOWED + f" ({ident})", None
        if isinstance(node, ast.Name):
            if node.id in FORBIDDEN_NAMES or _is_dunder(node.id):
                return False, NOT_ALLOWED + f" ({node.id})", None
            if node.id in module_names:
                bad = _module_use(node, parents, module_names[node.id])
                if bad:
                    return False, NOT_ALLOWED + f" ({bad})", None
        elif isinstance(node, ast.Attribute):
            if _is_dunder(node.attr) or node.attr in FORBIDDEN_ATTRS:
                return False, NOT_ALLOWED + f" (.{node.attr})", None
            if node.attr.startswith("_") and node.attr not in own:
                return False, NOT_ALLOWED + f" (.{node.attr})", None
            if node.attr == "format" and not (isinstance(node.value, ast.Constant)
                                              and isinstance(node.value.value, str)
                                              and _format_ok(node.value.value)):
                return False, NOT_ALLOWED + " (.format with a lookup or on a text built at run time)", None
        elif isinstance(node, ast.alias):
            if node.asname and (node.asname in FORBIDDEN_NAMES or _is_dunder(node.asname)):
                return False, NOT_ALLOWED + f" ({node.asname})", None
        elif isinstance(node, ast.arg):
            if node.arg in FORBIDDEN_NAMES or _is_dunder(node.arg):
                return False, NOT_ALLOWED + f" ({node.arg})", None
        elif isinstance(node, ast.keyword):
            if node.arg and _is_dunder(node.arg):
                return False, NOT_ALLOWED + f" ({node.arg})", None
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name in FORBIDDEN_NAMES:
                return False, NOT_ALLOWED + f" ({node.name})", None
            if isinstance(node, ast.ClassDef) and node.keywords:
                return False, NOT_ALLOWED + " (a class with a metaclass or class options)", None
        elif isinstance(node, ast.MatchClass):
            if node.patterns:               # positions are matched through __match_args__ names
                return False, NOT_ALLOWED + " (a class pattern with positions)", None
            for k in node.kwd_attrs:
                if _is_dunder(k) or k in FORBIDDEN_ATTRS or (k.startswith("_") and k not in own):
                    return False, NOT_ALLOWED + f" ({k})", None
        elif isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            v = node.value if isinstance(node.value, str) else node.value.decode("latin-1")
            if "__" in v or any(f in v for f in FRAME_NAMES):
                return False, NOT_ALLOWED + " (a text containing __ or an internal name)", None
    for node in ast.walk(tree):     # string annotations would be run as code by some helpers
        for ann in _annotations(node):
            if any(isinstance(n, ast.Constant) and isinstance(n.value, str) for n in ast.walk(ann)):
                return False, NOT_ALLOWED + " (a text used as a type)", None
    try:
        return True, "", ast.unparse(tree)
    except Exception:
        return False, "The code could not be read as Python.", None


def _annotations(node):
    if isinstance(node, ast.arg) and node.annotation is not None:
        yield node.annotation
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.returns is not None:
        yield node.returns
    elif isinstance(node, ast.AnnAssign):
        yield node.annotation


def _module_use(node, parents, modname):
    """None when a module name is only used as `module.attribute...` reaching allowed things."""
    if not isinstance(node.ctx, ast.Load):
        return f"{node.id} replaced"
    obj = _module(modname)
    cur, used = node, False
    while isinstance(obj, type(ast)):        # follow module.module.thing while it names modules
        up = parents.get(cur)
        if not (isinstance(up, ast.Attribute) and up.value is cur):
            break
        used = True
        if up.attr.startswith("_") or not isinstance(up.ctx, ast.Load):
            return f"{node.id}.{up.attr}"
        nxt = getattr(obj, up.attr, None)
        if isinstance(nxt, type(ast)):
            if nxt.__name__ not in ALLOWED_MODULES:
                return f"{node.id}.{up.attr}"
        elif not _name_ok(obj.__name__, up.attr):
            return f"{obj.__name__}.{up.attr}"
        obj, cur = nxt, up
    return None if used else f"{node.id} used on its own"


# ---------------------------------------------------------------- running checked code

_HARNESS = r'''
import sys


def guard(event, args):
    # Added just before the model's code runs; Python has no way to remove it. It keeps no
    # state and reads no variable that could be changed: every audited event is refused,
    # except id(). Anything the runner needs afterwards raises no audited event.
    if event == "builtins.id":
        return
    raise PermissionError("not allowed: " + event)


def main():
    nonce = sys.argv[1]
    source, checks, allowed = %(source)r, %(checks)r, %(allowed)r
    cpu, mem = %(cpu)d, %(mem)d
    import json, importlib
    real_out = sys.stdout
    try:                                   # macOS and Linux; Windows uses a job object instead
        import resource
        for name, value in (("RLIMIT_CPU", (cpu, cpu + 1)), ("RLIMIT_AS", (mem, mem)),
                            ("RLIMIT_DATA", (mem, mem)), ("RLIMIT_FSIZE", (0, 0)),
                            ("RLIMIT_NPROC", (0, 0)), ("RLIMIT_CORE", (0, 0))):
            try:
                resource.setrlimit(getattr(resource, name), value)
            except (AttributeError, ValueError, OSError):
                pass
    except ImportError:
        pass
    for m in allowed:                      # everything the code may import is loaded now
        importlib.import_module(m)
    try:
        code = compile(source, "<solution>", "exec")
        tests = [compile(c, "<check>", "eval") for c in checks]
    except BaseException as e:
        real_out.write(nonce + json.dumps({"error": "compile", "detail": type(e).__name__}) + "\n")
        return
    # Plain functions: calling them raises no "exec" event, so the guard needs no exception.
    function = type(guard)
    ns = {"__name__": "solution"}
    program = function(code, ns)
    probes = [function(t, ns) for t in tests]
    json.dumps({"passed": [True, False], "error": "run", "detail": "x"})     # warm up the writer

    class Sink:                            # print() output is counted and thrown away
        def write(self, s):
            return len(s)

        def flush(self):
            pass
    sys.stdout = sys.stderr = Sink()
    sys.addaudithook(guard)                # from here on: no files, processes, imports, frames...
    try:
        program()
    except BaseException as e:
        result = {"error": "run", "detail": type(e).__name__}
    else:
        passed = []
        for probe in probes:
            try:
                passed.append(probe() is True)
            except BaseException:
                passed.append(False)
        result = {"passed": passed}
    real_out.write(nonce + json.dumps(result) + "\n")
    real_out.flush()


main()
'''

# Strict protection off: the same process, folder, limits, marker and output handling, but no
# audit hook. The program runs freely, as the user, until it ends or is killed.
_HARNESS_OPEN = r'''
import sys


def main():
    nonce = sys.argv[1]
    source, checks = %(source)r, %(checks)r
    cpu, mem = %(cpu)d, %(mem)d
    import json, types
    real_out = sys.stdout
    try:                                   # macOS and Linux; Windows uses a job object instead
        import resource
        for name, value in (("RLIMIT_CPU", (cpu, cpu + 1)), ("RLIMIT_AS", (mem, mem)),
                            ("RLIMIT_DATA", (mem, mem)), ("RLIMIT_FSIZE", (0, 0)),
                            ("RLIMIT_NPROC", (0, 0)), ("RLIMIT_CORE", (0, 0))):
            try:
                resource.setrlimit(getattr(resource, name), value)
            except (AttributeError, ValueError, OSError):
                pass
    except ImportError:
        pass
    try:
        code = compile(source, "<solution>", "exec")
        tests = [compile(c, "<check>", "eval") for c in checks]
    except BaseException as e:
        real_out.write(nonce + json.dumps({"error": "compile", "detail": type(e).__name__}) + "\n")
        return
    module = types.ModuleType("solution")  # a real module, so helpers that look one up work
    sys.modules["solution"] = module
    ns = module.__dict__

    class Sink:                            # print() output is counted and thrown away
        def write(self, s):
            return len(s)

        def flush(self):
            pass
    sys.stdout = sys.stderr = Sink()
    try:
        exec(code, ns)
    except BaseException as e:
        result = {"error": "run", "detail": type(e).__name__}
    else:
        passed = []
        for test in tests:
            try:
                passed.append(eval(test, ns) is True)
            except BaseException:
                passed.append(False)
        result = {"passed": passed}
    real_out.write(nonce + json.dumps(result) + "\n")
    real_out.flush()


main()
'''


def _python():
    """The real interpreter. A virtual environment's python.exe on Windows can be a small
    launcher that starts the real one as a second process, which a kill would not reach."""
    base = getattr(sys, "_base_executable", None)
    if base and Path(base).is_file():
        return base
    return sys.executable


def _child_env():
    env = {}
    if os.name == "nt":
        for k in ("SYSTEMROOT", "SystemRoot"):
            if os.environ.get(k):
                env["SYSTEMROOT"] = os.environ[k]
                break
    return env


def _windows_job(proc, mem_mb):
    """Put the child in a job object: memory cap, no child processes, killed when closed.
    Returns the job handle, or None when it could not be set up (the time limit still applies)."""
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class IoCounters(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]

        class Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class Extended(ctypes.Structure):
            _fields_ = [("Basic", Basic), ("Io", IoCounters), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = Extended()
        # process memory limit | one active process | kill on close | no error dialog on a crash
        info.Basic.LimitFlags = 0x100 | 0x8 | 0x2000 | 0x400
        info.Basic.ActiveProcessLimit = 1
        info.ProcessMemoryLimit = mem_mb * 1024 * 1024
        ok = k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)) and \
            k32.AssignProcessToJobObject(job, int(proc._handle))
        if not ok:
            k32.CloseHandle(job)
            return None
        return (k32, job)
    except Exception:
        return None


def _close_job(job):
    if job:
        try:
            job[0].CloseHandle(job[1])
        except Exception:
            pass


def _remove_tree(path):
    for _ in range(25):
        try:
            shutil.rmtree(path)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            time.sleep(0.1)
    return not Path(path).exists()


def run_checks(source, checks, time_limit=CODE_TIME_LIMIT, strict=True):
    """Run code and its checks in a separate process.

    Returns {"passed": [bool, ...]} or {"error": "timeout|compile|run|crash", "detail": str}.
    strict=True (the default): with the audit hook; do not call it with code that did not pass
    check_code. strict=False: no hook, the code runs freely (see the module notes)."""
    work = Path(tempfile.mkdtemp(prefix="localai-quiz-"))
    proc = job = None
    try:
        nonce = uuid.uuid4().hex
        script = work / "run_check.py"
        script.write_text((_HARNESS if strict else _HARNESS_OPEN) % {"source": source, "checks": list(checks),
                                      "allowed": sorted(ALLOWED_MODULES), "cpu": int(time_limit) + 1,
                                      "mem": CODE_MEMORY_MB * 1024 * 1024}, encoding="utf-8")
        kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                  cwd=str(work), env=_child_env())
        if os.name == "nt":
            kw["creationflags"] = 0x08000000                  # CREATE_NO_WINDOW
        else:
            kw["start_new_session"] = True
        proc = subprocess.Popen([_python(), "-I", "-S", "-B", "-X", "utf8", str(script), nonce], **kw)
        if os.name == "nt":
            job = _windows_job(proc, CODE_MEMORY_MB)
        chunks, size = [], [0]

        def reader():
            while True:
                b = proc.stdout.read(4096)
                if not b:
                    return
                if size[0] < CODE_OUTPUT_LIMIT:
                    chunks.append(b)
                size[0] += len(b)
        t = threading.Thread(target=reader, daemon=True)
        t.start()
        try:
            proc.wait(timeout=time_limit)
        except subprocess.TimeoutExpired:
            _kill(proc)
            t.join(timeout=2)
            return {"error": "timeout", "detail": f"no result within {time_limit:g} seconds"}
        t.join(timeout=2)
        out = b"".join(chunks)[:CODE_OUTPUT_LIMIT].decode("utf-8", "replace")
        for line in out.splitlines():
            if line.startswith(nonce):
                try:
                    return json.loads(line[len(nonce):])
                except ValueError:
                    break
        return {"error": "crash", "detail": f"the program stopped without a result (code {proc.returncode})"}
    finally:
        if proc is not None and proc.poll() is None:
            _kill(proc)
        if proc is not None and proc.stdout:
            try:
                proc.stdout.close()
            except OSError:
                pass
        _close_job(job)
        _remove_tree(work)


def _kill(proc):
    try:
        if os.name == "nt":
            proc.kill()
        else:
            import signal
            os.killpg(proc.pid, signal.SIGKILL)       # its own session: nothing else is in the group
    except (OSError, ProcessLookupError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def drop_main_block(source):
    """The code without its `if __name__ == "__main__":` demo blocks (unchanged when it has
    none), or None when it cannot be read as Python. No other check is made."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, MemoryError, RecursionError):
        return None
    kept = [n for n in tree.body if not _is_main_guard(n)]
    if len(kept) == len(tree.body):
        return source
    tree.body = kept
    try:
        return ast.unparse(tree)
    except Exception:
        return None


def grade_code(text, checks, strict=True):
    """(ok, note) for an answer to a code question. strict: with the check before running and
    the audit hook (the default); False runs the code freely (see the module notes)."""
    if not checks:
        return False, "This question has no checks."
    code = extract_code(text)
    if not code.strip():
        return False, "No code was found in the answer."
    if strict:
        ok, reason, source = check_code(code)
        if not ok:
            return False, ("The code " + reason + ".") if reason.startswith(NOT_ALLOWED) else reason
    else:
        source = drop_main_block(code)
        if source is None:
            return False, "The code could not be read as Python."
    r = run_checks(source, checks, strict=strict)
    if "passed" in r:
        n = sum(1 for p in r["passed"] if p)
        total = len(checks)
        return n == total and total > 0, "" if n == total else f"Passed {n} of {total} checks."
    if r.get("error") == "timeout":
        return False, f"The code took longer than {CODE_TIME_LIMIT:g} seconds (it may never finish)."
    if r.get("error") in ("compile", "run"):
        return False, f"The code stopped with an error ({r.get('detail')})."
    return False, "The code stopped unexpectedly."


# ---------------------------------------------------------------- jobs API

def busy():
    with _jobs_lock:
        return any(j["state"] in ("queued", "running") for j in _jobs.values())


def _catalog_model(mid):
    """Built-in or custom catalogue entry (see catalogue.py), or None."""
    return catalogue.find_model(mid)


def start(model_id, tests=None, chat_loading=False, strict=False):
    """Start a quality test of one installed model and return the job id.

    strict: run the code test's programs with strict protection (off unless asked for).
    Raises ValueError (bad request) or RuntimeError (cannot start now) with a plain message."""
    if not isinstance(strict, bool):
        raise ValueError("The choice for strict protection was not understood.")
    if chat_loading or runner.loading() is not None:
        raise RuntimeError("A model is being loaded for the chat. Try again when it is ready.")
    if tuner is not None and tuner.busy():
        raise RuntimeError("Optimising is running. Wait for it to finish, or cancel it, then try again.")
    entry = ((paths.load_settings() or {}).get("models") or {}).get(model_id)
    if not entry:
        raise ValueError("That model is not installed.")
    chosen = choose_tests(entry, tests)
    plan = [(t, q) for t in chosen for q in load_set(t)["questions"]]
    with _jobs_lock:
        if any(j["state"] in ("queued", "running") for j in _jobs.values()):
            raise RuntimeError("A quality test is already running.")
        jid = "quiz-" + uuid.uuid4().hex[:8]
        _jobs[jid] = {"id": jid, "kind": "quiz", "state": "queued", "model_id": model_id, "tests": chosen,
                      "strict": strict, "step": 0, "steps_total": len(plan), "message": "Waiting to start.", "results": [],
                      "scores": {t: {"score": 0, "total": len(load_set(t)["questions"])} for t in chosen},
                      "error": None}
        _order.append(jid)
        _cancel[jid] = threading.Event()
    threading.Thread(target=_run_job, args=(jid, plan), daemon=True, name=jid).start()
    return jid


def status(job_id):
    with _jobs_lock:
        j = _jobs.get(job_id)
        return json.loads(json.dumps(j)) if j else None


def all_jobs():
    with _jobs_lock:
        return [json.loads(json.dumps(_jobs[j])) for j in _order]


def cancel(job_id):
    with _jobs_lock:
        j = _jobs.get(job_id)
        if not j or j["state"] not in ("queued", "running"):
            return False
        _cancel[job_id].set()
        j["message"] = "Stopping..."
    if _active == job_id:
        runner.stop()          # interrupts a load or a question in progress
    return True


# ---------------------------------------------------------------- the job

def _update(jid, **kw):
    with _jobs_lock:
        _jobs[jid].update(kw)


def _finish(jid, **kw):
    """Stop the engine first, then report the end: busy() stays true until the engine is down."""
    try:
        runner.stop()
    finally:
        _update(jid, **kw)


def _score_line(scores):
    return " · ".join(f"{TITLES[t]} {v['score']}/{v['total']}" for t, v in scores.items())


def _run_job(jid, plan):
    global _active
    _active = jid
    ev = _cancel[jid]
    mid = _jobs[jid]["model_id"]
    strict = _jobs[jid]["strict"]
    try:
        if ev.is_set():
            raise Cancelled()
        _update(jid, state="running", message="Loading the model.")
        entry = ((paths.load_settings() or {}).get("models") or {}).get(mid)
        if not entry:
            raise _Failed("That model is not installed any more.")
        cat = _catalog_model(mid) or {}
        thinking = bool(cat.get("thinking", True))
        ctx = int(entry.get("ctx") or 8192)
        max_tokens = max(512, min(TOKENS_THINKING if thinking else TOKENS_PLAIN, ctx - PROMPT_RESERVE))
        timeout = TIMEOUT_THINKING if thinking else TIMEOUT_PLAIN

        def load(pictures):
            r = runner.start(mid, timeout=LOAD_TIMEOUT, should_abort=ev.is_set, pictures=pictures)
            if ev.is_set():
                raise Cancelled()
            if not r.get("ok"):
                raise _Failed("The model did not start: " + (r.get("error") or "unknown reason"))
        eyes = plan[0][0] == "pictures"
        load(eyes)
        alias = entry.get("alias") or mid
        by_test = {}
        for t, _ in plan:
            by_test[t] = by_test.get(t, 0) + 1
        right = {t: 0 for t in by_test}
        seen = {t: 0 for t in by_test}
        for t, q in plan:
            if ev.is_set():
                raise Cancelled()
            if entry.get("mmproj_on_demand") and eyes != (t == "pictures"):
                eyes = not eyes
                _update(jid, message="Loading the model with its picture part." if eyes else "Loading the model.")
                load(eyes)
            seen[t] += 1
            _update(jid, message=f"{TITLES[t]}: question {seen[t]} of {by_test[t]} ({q['label']}).")
            ok, note = _ask_and_grade(t, q, alias, max_tokens, timeout, ev, strict)
            if ev.is_set():
                raise Cancelled()
            right[t] += int(ok)
            with _jobs_lock:
                j = _jobs[jid]
                j["results"].append({"test": t, "question": q["label"], "ok": ok, "note": note})
                j["step"] += 1
                j["scores"][t]["score"] = right[t]
            if seen[t] == by_test[t]:
                _save_score(mid, t, right[t], by_test[t], strict if t == "code" else None)
        with _jobs_lock:
            scores = json.loads(json.dumps(_jobs[jid]["scores"]))
        _finish(jid, state="done", message="Finished: " + _score_line(scores) + ".")
    except Cancelled:
        _finish(jid, state="cancelled", message="The test was stopped. Tests that had finished were saved.")
    except _Failed as e:
        _finish(jid, state="error", message=str(e), error=str(e))
    except Exception as e:
        msg = f"The test failed unexpectedly ({type(e).__name__}: {e})."
        _finish(jid, state="error", message="The test failed unexpectedly.", error=msg)
    finally:
        try:
            runner.stop()
        finally:
            _active = None


def _ask_and_grade(test, q, alias, max_tokens, timeout, ev, strict=True):
    data = load_set(test)
    prompt = data["instructions"] + "\n\n" + q["prompt"]
    if test == "pictures":
        img = base64.b64encode((QUIZ_DIR / "pictures" / q["file"]).read_bytes()).decode("ascii")
        content = [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + img}},
                   {"type": "text", "text": prompt}]
    else:
        content = prompt
    try:
        text, finish = _ask(alias, content, max_tokens, timeout)
    except TimeoutError:
        return False, f"No answer within {timeout} seconds."
    except urllib.error.HTTPError as e:
        if ev.is_set():
            raise Cancelled()
        return False, f"The model did not accept the question (error {e.code})."
    except (urllib.error.URLError, OSError, ValueError) as e:
        if ev.is_set():
            raise Cancelled()
        if isinstance(e, TimeoutError) or "timed out" in str(e):
            return False, f"No answer within {timeout} seconds."
        for _ in range(20):                      # a crash closes the connection just before the exit
            if runner.running() is None:
                break
            ev.wait(0.1)
        if runner.running() is None:
            raise _Failed("The model stopped during the test. It may have run out of memory, "
                          "or it was stopped from the chat.")
        return False, f"The question could not be sent ({type(e).__name__})."
    if finish == "length":
        return False, "The answer was cut off before the end (too long)."
    if test == "reasoning" or (test == "pictures" and q.get("kind") == "number"):
        return grade_number(text, q["answer"])
    if test == "pictures":
        return grade_words(text, q["accept"], q.get("reject") or [])
    return grade_code(text, q["checks"], strict=strict)


def _ask(alias, content, max_tokens, timeout):
    """One question. Returns (answer text, finish_reason)."""
    body = {"model": alias, "messages": [{"role": "user", "content": content}], "stream": False,
            "temperature": 0, "seed": 1, "max_tokens": max_tokens}
    req = urllib.request.Request(runner.base_url() + "/v1/chat/completions",
                                 json.dumps(body).encode("utf-8"), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read())
    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    return str(msg.get("content") or ""), choice.get("finish_reason")


def _save_score(mid, test, score, total, strict=None):
    """strict: the protection used, recorded for the code test (None: not recorded)."""
    with paths.SETTINGS_LOCK:
        s = paths.load_settings() or {}
        m = (s.get("models") or {}).get(mid)
        if m is None:              # removed meanwhile: do not bring it back
            return
        q = m.get("quality")
        if not isinstance(q, dict):
            q = m["quality"] = {}
        q[test] = {"score": score, "total": total, "date": datetime.date.today().isoformat()}
        if strict is not None:
            q[test]["strict"] = bool(strict)
        paths.save_settings(s)
