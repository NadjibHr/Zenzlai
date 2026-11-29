"""Find the best stable settings for each installed model, by measuring on this computer.

Per model:
  1. Build the argument list from the catalogue recipe, keeping only options the installed
     engine lists in its --help. Every usable option is switched on, plus a compact (q8_0)
     memory-window cache and, on graphics cards, "--fit on" with a small margin.
  2. Context ladder: find the largest stable memory window ("context") among the recipe's
     candidates. A first run at the smallest size gives a reference speed and the free graphics
     memory; when the catalogue gives the memory cost per 1k tokens, the ladder jumps to the
     largest size that should fit, then climbs one size at a time; if the jump fails it walks
     down. Without a memory reading it simply climbs. A size counts as stable when the engine
     loads, answers a short fixed request, stays alive, memory keeps a safety margin, and the
     writing speed stays at least COLLAPSE_RATIO of the best speed measured at a smaller size
     (a sharp drop means the model spilled out of fast memory).
  3. At the chosen size, compare a few options on the same request: each "tune": true recipe
     group is measured without it, then a larger batch (-ub) and, for MoE models that do not
     fit the graphics card, an expert cache. The fastest stable set is kept.
  4. Save args, ctx, measurements and trials in settings.json. The engine is always left stopped.

Author: Zenzlawi
"""
import datetime
import json
import os
import re
import subprocess
import sys
import threading
import urllib.request
import uuid
from pathlib import Path

import catalogue
import paths
import runner

try:
    import hardware
except Exception:          # detection module missing: tune on speed alone
    hardware = None

MAX_STARTS = 12            # engine starts allowed per model (a retry after a crash counts too)
MAX_CTX_RUNGS = 6          # context sizes tried at most, the first one included
COLLAPSE_RATIO = 0.80      # writing slower than 80% of the best smaller context = spilled
VRAM_MARGIN_MB = 150       # free graphics memory that must remain while answering
RAM_MARGIN_MB = 1024       # free system memory that must remain (not on Apple: pressure is used)
GAIN_GEN = 1.03            # an option wins if writing is 3% faster (reading at most 15% slower) ...
GAIN_PROMPT = 1.15         # ... or reading 15% faster (writing at most 3% slower)
LOAD_TIMEOUT = 300
REQUEST_TIMEOUT = 240
GEN_TOKENS = 200
UBATCH = "1024"
MOE_CACHE_MIB = "2048"
FIT_TARGET_MIB = "256"
STEPS_PER_MODEL = 9        # first guess for the progress bar, refined once the plan is known

_NOTES = (
    "the laser cutter needs a new lens on Tuesday; two orders of oak shelves are due on Thursday; "
    "the van is booked for deliveries on Friday morning; one carpenter is away on Monday; the glue "
    "supplier delivers on Wednesday afternoon; the dust extractor filter is overdue; a customer asked "
    "for a quote on twelve walnut boxes with engraved lids; the apprentice starts a safety course on "
    "Wednesday morning."
)
# Long enough (about 900 tokens) to fill more than one default reading batch of 512 tokens,
# so prompt reading speed and the -ub option are measured for real.
PROMPT = (
    "You are helping a small workshop plan its time. Read the notes of the last ten weeks.\n"
    + "".join(f"Week {i}: {_NOTES}\n" for i in range(1, 11))
    + "Write a day-by-day plan for next week, then list three risks and one improvement."
)
WARMUP_PROMPT = "Say hello in five words."

_jobs = {}
_order = []
_jobs_lock = threading.Lock()
_active = None             # id of the job being run
_cancel = {}               # job id -> threading.Event
_flags_cache = {}


class Cancelled(Exception):
    pass


# ---------------------------------------------------------------- engine options

def _parse_help(text):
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


def supported_flags():
    """Options the installed engine accepts (read once from --help; nothing is loaded)."""
    cmd = runner.engine_command()
    if not cmd:
        return set()
    key = tuple(cmd)
    if key in _flags_cache:
        return set(_flags_cache[key])
    kw = {"creationflags": 0x08000000} if os.name == "nt" else {}     # CREATE_NO_WINDOW
    try:
        out = subprocess.run(cmd + ["--help"], capture_output=True, text=True, errors="replace",
                             timeout=60, stdin=subprocess.DEVNULL, **kw)
        flags = _parse_help((out.stdout or "") + "\n" + (out.stderr or ""))
    except Exception:
        flags = set()
    if flags:
        _flags_cache[key] = flags
    return set(flags)


# ---------------------------------------------------------------- jobs API

def busy():
    with _jobs_lock:
        return any(j["state"] in ("queued", "running") for j in _jobs.values())


def start(model_ids, chat_loading=False):
    """Start a tuning job for these models (one after the other) and return its id.

    Raises RuntimeError with a plain message when tuning cannot start now: tuning already
    running, a quality test running, or a model being loaded for the chat (runner.loading(), or
    chat_loading=True from the caller)."""
    if chat_loading or runner.loading() is not None:
        raise RuntimeError("A model is being loaded for the chat. Try again when it is ready.")
    quiz = sys.modules.get("quiz")          # not imported: quiz imports this module, and no test can be running
    if quiz is not None and quiz.busy():
        raise RuntimeError("A quality test is running. Wait for it to finish, or stop it, then try again.")
    ids = [m for m in (model_ids or []) if m]
    if not ids:
        raise RuntimeError("No model was chosen for tuning.")
    with _jobs_lock:
        if any(j["state"] in ("queued", "running") for j in _jobs.values()):
            raise RuntimeError("Tuning is already running.")
        jid = "tune-" + uuid.uuid4().hex[:8]
        _jobs[jid] = {"id": jid, "kind": "tune", "state": "queued", "model_id": ids[0],
                      "model_ids": ids, "step": 0, "steps_total": STEPS_PER_MODEL * len(ids),
                      "message": "Waiting to start.", "trials": [], "result": None,
                      "results": {}, "error": None}
        _order.append(jid)
        _cancel[jid] = threading.Event()
    threading.Thread(target=_run_job, args=(jid,), daemon=True, name=jid).start()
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
        runner.stop()          # interrupts a load or a request in progress
    return True


# ---------------------------------------------------------------- job runner

def _run_job(jid):
    global _active
    _active = jid
    ev = _cancel[jid]
    ids = _jobs[jid]["model_ids"]
    with _jobs_lock:
        _jobs[jid]["state"] = "running"
    failed = []
    try:
        for i, mid in enumerate(ids):
            if ev.is_set():
                raise Cancelled()
            prefix = f"Model {i + 1} of {len(ids)}: " if len(ids) > 1 else ""
            with _jobs_lock:
                _jobs[jid]["model_id"] = mid
                _jobs[jid]["message"] = prefix + "Getting ready."
            t = _ModelTuner(jid, mid, ev, prefix, models_after=len(ids) - i - 1)
            try:
                res = t.run()
            finally:
                runner.stop()
            if res is None:
                failed.append(t.error or "This model could not be tuned.")
            else:
                with _jobs_lock:
                    _jobs[jid]["results"][mid] = res
                    _jobs[jid]["result"] = res
        with _jobs_lock:
            j = _jobs[jid]
            j["step"] = j["steps_total"]
            if failed and len(failed) == len(ids):
                j["state"], j["error"], j["message"] = "error", failed[0], failed[0]
            else:
                j["state"] = "done"
                j["message"] = ("Finished." if not failed
                                else "Finished, but some models could not be tuned.")
                if failed:
                    j["error"] = " ".join(failed)
    except Cancelled:
        with _jobs_lock:
            _jobs[jid].update(state="cancelled", message="Tuning was stopped. Earlier settings were kept.")
    except Exception as e:
        with _jobs_lock:
            _jobs[jid].update(state="error", message="Tuning failed unexpectedly.",
                              error=f"Tuning failed unexpectedly ({type(e).__name__}: {e}).")
    finally:
        try:
            runner.stop()
        finally:
            _active = None


# ---------------------------------------------------------------- argument helpers

def _is_flag(tok):
    return len(tok) > 1 and tok[0] == "-" and (tok[1].isalpha() or (tok[1] == "-" and len(tok) > 2))


def _flag_names(args):
    return {a for a in args if _is_flag(a)}


def _has(args, *names):
    return any(a in args for a in names)


def _drop_flag(args, flag):
    """args without `flag` and its value (if the next token is not itself an option)."""
    out, i = [], 0
    while i < len(args):
        if args[i] == flag:
            i += 1
            if i < len(args) and not _is_flag(args[i]):
                i += 1
            continue
        out.append(args[i])
        i += 1
    return out


def _contains_group(args, group):
    n = len(group)
    return any(args[i:i + n] == group for i in range(len(args) - n + 1))


def _remove_group(args, group):
    n = len(group)
    for i in range(len(args) - n + 1):
        if args[i:i + n] == group:
            return args[:i] + args[i + n:]
    return list(args)


def _group_name(group):
    names = {"--spec-type": "the draft helper", "--moe-cache-mib": "the expert cache",
             "-ub": "the larger batch", "--load-mode": "the loading mode"}
    for t in group:
        if t in names:
            return names[t]
    return "the option " + group[0]


def _ctx_label(ctx):
    return f"{ctx // 1024}k" if ctx % 1024 == 0 else str(ctx)


def _better(rec, ref):
    """True when rec is meaningfully faster than ref."""
    g, rg = rec["gen_tps"] or 0, ref["gen_tps"] or 0
    p, rp = rec["prompt_tps"] or 0, ref["prompt_tps"] or 0
    if g >= rg * GAIN_GEN and p >= rp * 0.85:
        return True
    return p >= rp * GAIN_PROMPT and g >= rg * 0.97


# ---------------------------------------------------------------- catalogue

def _catalog_model(mid):
    """Built-in or custom catalogue entry (see catalogue.py), or None."""
    return catalogue.find_model(mid)


# ---------------------------------------------------------------- one model

class _ModelTuner:
    def __init__(self, jid, model_id, cancel_ev, prefix, models_after):
        self.jid, self.mid, self.ev, self.prefix = jid, model_id, cancel_ev, prefix
        self.models_after = models_after
        self.planned = STEPS_PER_MODEL
        self.done_steps = 0
        self.trials = []
        self.error = None
        self.spawn0 = runner.spawn_count()

    # ---- progress and cancel
    def say(self, msg):
        self.done_steps += 1
        self.planned = max(self.planned, self.done_steps)
        with _jobs_lock:
            j = _jobs[self.jid]
            j["message"] = self.prefix + msg
            j["step"] += 1
            j["steps_total"] = max(j["step"], j["step"] + (self.planned - self.done_steps)
                                   + STEPS_PER_MODEL * self.models_after)

    def check(self):
        if self.ev.is_set():
            raise Cancelled()

    def starts_left(self):
        return MAX_STARTS - (runner.spawn_count() - self.spawn0)

    def can_try(self):
        # a failing start costs two engine starts (the runner retries once)
        return self.starts_left() >= 2

    # ---- inputs
    def load_inputs(self):
        settings = paths.load_settings() or {}
        model = (settings.get("models") or {}).get(self.mid)
        if not model:
            raise ValueError("This model is not installed.")
        self.backend = settings.get("backend") or "cpu"
        self.model = model
        cat = _catalog_model(self.mid) or {}
        self.recipe = dict(cat.get("recipe") or {})
        self.arch = cat.get("arch")
        self.weights_mb = 0
        try:
            root = Path(paths.data_root())
            self.weights_mb = (root / model["file"]).stat().st_size // (1024 * 1024)
            if model.get("mmproj"):
                self.weights_mb += (root / model["mmproj"]).stat().st_size // (1024 * 1024)
        except (OSError, KeyError, TypeError):
            pass

    def build_args(self, flags):
        """(base args, always-on groups, "tune" groups, sampling), with supported options only."""
        r = self.recipe
        if not r:   # not in the catalogue any more: keep what is installed, minus the context
            base = _drop_flag(_drop_flag(list(self.model.get("args") or []), "-c"), "--ctx-size")
            return base, [], [], []
        base = list(r.get("base_args") or [])
        kept, tune = [], []
        for g in r.get("optional_args") or []:
            group = list(g.get("args") or [])
            probe = g.get("probe")
            if not group or (probe and probe not in flags):
                continue
            if any(t not in flags for t in _flag_names(group)):
                continue
            (tune if g.get("tune") else kept).append(group)
        # compact memory-window cache: half the memory, speed about the same
        if not _has(base, "-ctk", "--cache-type-k") and {"-ctk", "-ctv"} <= flags:
            base += ["-ctk", "q8_0", "-ctv", "q8_0"]
        # graphics cards: let the engine fill the card, keeping a small margin
        if self.backend in ("cuda", "vulkan") and "--fit" in flags and not _has(base, "--fit", "-fit"):
            base += ["--fit", "on"]
            if "--fit-target" in flags and not _has(base, "--fit-target", "-fitt"):
                base += ["--fit-target", FIT_TARGET_MIB]
        for t in [t for t in _flag_names(base) if t not in flags]:
            base = _drop_flag(base, t)
        sampling = list(r.get("sampling") or [])
        for t in [t for t in _flag_names(sampling) if t not in flags]:
            sampling = _drop_flag(sampling, t)
        return base, kept, tune, sampling

    # ---- one measurement
    def trial(self, label, ctx, args, message):
        self.check()
        self.say(message)
        full = list(args) + ["-c", str(ctx)] + list(self.sampling)
        rec = {"model_id": self.mid, "label": label, "ctx": ctx, "args": full, "ok": False,
               "prompt_tps": None, "gen_tps": None, "load_s": None, "vram_free_mb": None, "note": ""}
        r = runner.start(self.mid, args_override=full, timeout=LOAD_TIMEOUT, should_abort=self.ev.is_set)
        self.check()
        rec["load_s"] = r.get("seconds")
        if not r.get("ok"):
            rec["note"] = "Did not start: " + (r.get("error") or "unknown reason")
            return self.record(rec)
        watch = _MemWatch()
        watch.start()
        m = None
        try:
            _ask(8, WARMUP_PROMPT)                   # warm-up, not measured, different text
            m = _ask(GEN_TOKENS, PROMPT)
        except Exception as e:
            gone = runner.running() is None
            for _ in range(20):                     # a crash closes the connection just before the exit
                if gone:
                    break
                self.ev.wait(0.1)
                gone = runner.running() is None
            rec["note"] = ("The engine stopped while answering." if gone
                           else f"The request failed ({type(e).__name__}).")
        finally:
            low = watch.stop()
        self.check()
        rec["vram_free_mb"] = low["vram_free_mb"]
        if m is not None:
            rec["prompt_tps"], rec["gen_tps"] = m
            if runner.running() is None:
                rec["note"] = "The engine stopped after answering."
            elif not m[1]:
                rec["note"] = "No speed was reported."
            elif low["vram_free_mb"] is not None and low["vram_free_mb"] < VRAM_MARGIN_MB:
                rec["note"] = f"Graphics memory nearly full ({low['vram_free_mb']} MB free)."
            elif (self.backend != "metal" and low["ram_free_mb"] is not None
                  and low["ram_free_mb"] < RAM_MARGIN_MB):
                rec["note"] = f"System memory nearly full ({low['ram_free_mb']} MB free)."
            elif low["pressure"] in ("warn", "critical"):
                rec["note"] = "The computer ran short of memory."
            else:
                rec["ok"] = True
        runner.stop()
        return self.record(rec)

    def record(self, rec):
        self.trials.append(rec)
        with _jobs_lock:
            _jobs[self.jid]["trials"].append(dict(rec))
        return rec

    # ---- the procedure
    def run(self):
        try:
            self.load_inputs()
        except ValueError as e:
            self.error = str(e)
            return None
        self.say("Checking which options this engine supports.")
        flags = supported_flags()
        if not flags:
            self.error = "The AI engine did not respond. Install it again from the Models page."
            return None
        runner.stop()
        before = _memory()
        base, kept, tune, self.sampling = self.build_args(flags)
        min_ctx = int(self.recipe.get("min_ctx") or 0)
        cands = sorted({int(c) for c in (self.recipe.get("ctx_candidates") or []) if int(c) >= min_ctx})
        if not cands:
            cands = [int(self.model.get("ctx") or 8192)]
        moe_knob = (self.arch == "moe" and "--moe-cache-mib" in flags and self.backend in ("cuda", "vulkan"))
        self.planned = 1 + min(len(cands), MAX_CTX_RUNGS) + len(tune) + 1 + int(moe_knob)

        # ---------- context ladder, every usable option switched on
        current = base + [t for g in kept for t in g] + [t for g in tune for t in g]
        first = self.trial("start", cands[0], current,
                           f"Starting the model with a small memory window ({_ctx_label(cands[0])}).")
        if not first["ok"] and (kept or tune) and self.can_try():
            current, kept, tune = list(base), [], []
            first = self.trial("basic settings", cands[0], current,
                               f"Trying again with the basic settings only ({_ctx_label(cands[0])}).")
        if not first["ok"]:
            self.error = ("This model could not run on this computer, even with the smallest memory "
                          "window. " + first["note"])
            self.save(None)
            return None
        best = first
        best_gen = first["gen_tps"]
        rungs = 1
        queue = self.ladder(cands, first)
        descending = False
        while queue and rungs < MAX_CTX_RUNGS and self.can_try():
            ctx = queue.pop(0)
            rec = self.trial(f"context {_ctx_label(ctx)}", ctx, current,
                             (f"Trying a larger memory window ({_ctx_label(ctx)})." if not descending
                              else f"Trying a slightly smaller memory window ({_ctx_label(ctx)})."))
            rungs += 1
            if rec["ok"] and rec["gen_tps"] < COLLAPSE_RATIO * best_gen:
                rec["ok"] = False
                rec["note"] = (f"Too slow at this size ({rec['gen_tps']:.0f} tokens/s instead of about "
                               f"{best_gen:.0f}): the model no longer fits in fast memory.")
                with _jobs_lock:
                    _jobs[self.jid]["trials"][-1] = dict(rec)
            if rec["ok"]:
                best, best_gen = rec, max(best_gen, rec["gen_tps"])
                if descending:
                    break
                continue
            if descending:
                continue
            lower = sorted((c for c in cands if best["ctx"] < c < ctx), reverse=True)
            if not lower:
                break
            queue, descending = lower, True
        ctx = best["ctx"]

        # ---------- A/B at that context
        for g in tune:
            if not self.can_try():
                break
            name = _group_name(g)
            without = _remove_group(current, g)
            rec = self.trial(f"without {name}", ctx, without,
                             f"Comparing the speed without {name}, with the {_ctx_label(ctx)} memory window.")
            if rec["ok"] and _better(rec, best):
                current, best = without, rec
        knobs = []
        if _has(flags, "-ub", "--ubatch-size") and not _has(current, "-ub", "--ubatch-size"):
            knobs.append(("larger batch", current + ["-ub", UBATCH], "Checking whether reading in bigger pieces is faster"))
        if moe_knob and not _has(current, "--moe-cache-mib") and not self.fits_gpu(before, ctx):
            knobs.append(("expert cache", current + ["--moe-cache-mib", MOE_CACHE_MIB],
                          "Trying a graphics-memory cache for the expert layers"))
        for label, args, msg in knobs:
            if not self.can_try():
                break
            rec = self.trial(label, ctx, args, f"{msg}, with the {_ctx_label(ctx)} memory window.")
            if rec["ok"] and rec["gen_tps"] >= COLLAPSE_RATIO * best_gen and _better(rec, best):
                current, best = args, rec

        self.save(best)
        with _jobs_lock:
            _jobs[self.jid]["message"] = self.prefix + (
                f"Saved: memory window {_ctx_label(best['ctx'])}, writing about {best['gen_tps']:.0f} tokens per second.")
        return {"ctx": best["ctx"], "gen_tps": best["gen_tps"], "prompt_tps": best["prompt_tps"]}

    def ladder(self, cands, first):
        """Sizes to try after the first, in order.

        With a free graphics-memory reading and the catalogue's memory cost per 1k tokens, start
        at the largest size that should fit, then go up; otherwise climb from the bottom."""
        rest = [c for c in cands if c > first["ctx"]]
        kv = self.recipe.get("kv_mb_per_1k_ctx")
        free = first.get("vram_free_mb")
        if not rest or not kv or free is None:
            return rest
        room = free - VRAM_MARGIN_MB
        fit = [c for c in rest if (c - first["ctx"]) / 1024 * float(kv) <= room]
        if not fit:
            return rest
        return [c for c in rest if c >= fit[-1]]

    def fits_gpu(self, before, ctx):
        """Whether weights plus memory window fit the free graphics memory measured before loading."""
        free = before.get("vram_free_mb")
        if free is None:
            return True
        kv = float(self.recipe.get("kv_mb_per_1k_ctx") or 0)
        return self.weights_mb + ctx / 1024 * kv + VRAM_MARGIN_MB <= free

    # ---- settings
    def save(self, best):
        trials = [{k: v for k, v in t.items() if k != "model_id"} for t in self.trials]
        with paths.SETTINGS_LOCK:
            s = paths.load_settings() or {}
            m = (s.get("models") or {}).get(self.mid)
            if m is None:            # removed meanwhile: do not bring it back
                return
            m["trials"] = trials
            if best is not None:
                m["args"] = list(best["args"])
                m["ctx"] = best["ctx"]
                m["measured"] = {"prompt_tps": best["prompt_tps"], "gen_tps": best["gen_tps"],
                                 "load_s": best["load_s"], "date": datetime.date.today().isoformat()}
                m["tuned"] = True
            paths.save_settings(s)


# ---------------------------------------------------------------- measuring

def _memory():
    if hardware is None:
        return {"vram_free_mb": None, "ram_free_mb": None, "pressure": None}
    try:
        m = hardware.live_memory() or {}
    except Exception:
        m = {}
    return {"vram_free_mb": m.get("vram_free_mb"), "ram_free_mb": m.get("ram_free_mb"),
            "pressure": m.get("pressure")}


class _MemWatch:
    """Reads live memory about every 2.5 seconds (plus once at the start and once at the end) and keeps
    the lowest values seen. Not more often: on NVIDIA each reading starts nvidia-smi, and hardware.live_memory
    reads graphics and system memory together, so both share this pace."""
    RANK = {None: 0, "normal": 0, "warn": 1, "critical": 2}
    EVERY_S = 2.5

    def __init__(self):
        self.low = _memory()
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._loop, daemon=True)

    def _merge(self, m):
        for k in ("vram_free_mb", "ram_free_mb"):
            if m[k] is not None and (self.low[k] is None or m[k] < self.low[k]):
                self.low[k] = m[k]
        if self.RANK.get(m["pressure"], 0) > self.RANK.get(self.low["pressure"], 0):
            self.low["pressure"] = m["pressure"]

    def _loop(self):
        while not self._stop.wait(self.EVERY_S):
            self._merge(_memory())

    def start(self):
        self._t.start()

    def stop(self):
        self._stop.set()
        self._t.join(timeout=2)
        if runner.running() is not None:      # a reading after the engine stopped means nothing
            self._merge(_memory())
        return dict(self.low)


def _ask(max_tokens, text):
    """One fixed chat request. Returns (prompt_tps, gen_tps) from the server's timings.

    cache_prompt is off so the whole prompt is read every time (a cached prompt would make
    the reading speed meaningless)."""
    body = {"messages": [{"role": "user", "content": text}], "max_tokens": max_tokens,
            "stream": False, "seed": 42, "ignore_eos": True, "cache_prompt": False}
    req = urllib.request.Request(runner.base_url() + "/v1/chat/completions",
                                 json.dumps(body).encode("utf-8"), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as r:
        data = json.loads(r.read())
    t = data.get("timings") or {}
    p, g = t.get("prompt_per_second"), t.get("predicted_per_second")
    return (round(float(p), 1) if p else None, round(float(g), 1) if g else None)
