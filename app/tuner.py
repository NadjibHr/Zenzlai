"""Find the best stable settings for each installed model, by measuring on this computer.

Per model:
  1. Build the argument list from the catalogue recipe, keeping only options the installed
     engine lists in its --help. Every usable option is switched on, plus a compact (q8_0)
     memory-window cache and, on graphics cards, "--fit on" with a small margin.
  2. Context ladder: find the largest stable memory window ("context") among the recipe's
     candidates and, when the engine reports the model's own limit, the sizes above them. A first
     run at the smallest size gives a reference speed and the free graphics
     memory; when the catalogue gives the memory cost per 1k tokens, the ladder jumps to the
     largest size that should fit, then climbs one size at a time; if the jump fails it walks
     down. Without a memory reading it simply climbs. A size counts as stable when the engine
     loads, answers a short fixed request, stays alive, memory keeps a safety margin, the
     writing speed stays at least COLLAPSE_RATIO of the best speed measured at a smaller size
     (a sharp drop means the model spilled out of fast memory), and enough normal memory stays
     free for the rest of the PC (recommend.ram_limits).
  3. At the chosen size, compare a few options on the same request: each "tune": true recipe
     group is measured without it, then a larger batch (-ub) and, for MoE models that do not
     fit the graphics card, an expert cache. The fastest stable set is kept; a close result is
     measured once more and the averages decide.
  4. Save args, ctx, measurements and trials in settings.json. The engine is always left stopped.

Each trial says whether it was kept and why. Exactly one is kept as soon as one start has worked.

Author: Zenzlawi
"""
import datetime
import json
import sys
import threading
import urllib.request
import uuid
from pathlib import Path

import catalogue
import paths
import recommend
import runner

try:
    import hardware
except Exception:          # detection module missing: tune on speed alone
    hardware = None

MAX_STARTS = 12            # engine starts allowed per model (a retry after a crash counts too)
MAX_CTX_RUNGS = 6          # context sizes tried at most, the first one included
MAX_CTX = 262144           # no size above this is tried, even when the model could take it
COLLAPSE_RATIO = 0.80      # writing or reading slower than 80% of the best smaller context = spilled
VRAM_MARGIN_MB = 150       # free graphics memory that must remain while answering
SPARE_VRAM_MB = 1024       # the same for a size above the catalogue's list: the whole window is taken at every start, and other programs use the card too
RAM_MARGIN_MB = 1024       # free system memory that must remain (not on Apple: pressure is used)
GAIN_GEN = 1.03            # an option wins if writing is 3% faster (reading at most 15% slower) ...
GAIN_PROMPT = 1.15         # ... or reading 15% faster (writing at most 3% slower)
KEEP_GEN, KEEP_PROMPT = 0.97, 0.85     # the slowest the other one may get
CLOSE_GEN, CLOSE_PROMPT = (1.01, 1.05), (1.10, 1.20)       # so near the limits above that a second measurement decides
RAM_STEP_MB = 1024         # a smaller difference in free normal memory can come from other programs
RAM_SHORT = 0.15           # hardware.py calls less free memory than this a shortage, which no trial survives
LOAD_TIMEOUT = 300
REQUEST_TIMEOUT = 240
GEN_TOKENS = 200
UBATCH = "1024"
MOE_CACHE_MIB = "2048"
FIT_TARGET_MIB = "256"
FIT, FIT_TARGET = ("--fit", "-fit"), ("--fit-target", "-fitt")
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
FIRST, AGAIN, AGAIN_FAILED = "Starting point", "Close result: measured once more", "failed when it was measured again"

_jobs = {}
_order = []
_jobs_lock = threading.Lock()
_active = None             # id of the job being run
_cancel = {}               # job id -> threading.Event
_parse_help, supported_flags = runner.parse_help, runner.supported_flags


class Cancelled(Exception):
    pass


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
            except Exception:
                t.unfinished()
                raise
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


def more_sizes(cands, limit):
    """Sizes above the catalogue's list, each twice the one before, as far as the model goes. None when the engine reports no limit."""
    out, size = [], cands[-1] * 2
    while size <= min(limit or 0, MAX_CTX):
        out.append(size)
        size *= 2
    return out


def _speeds(rec, ref):
    """(writing, reading): how many times faster rec is than ref. A speed that was not reported counts as the same."""
    return tuple(rec[k] / ref[k] if rec[k] and ref[k] else 1 for k in ("gen_tps", "prompt_tps"))


def _better(rec, ref):
    """True when rec is meaningfully faster than ref."""
    g, p = _speeds(rec, ref)
    return (g >= GAIN_GEN and p >= KEEP_PROMPT) or (p >= GAIN_PROMPT and g >= KEEP_GEN)


def _close(rec, ref):
    """True when the difference is so near the limits of _better that a second measurement should decide."""
    g, p = _speeds(rec, ref)
    if (g > CLOSE_GEN[1] and p >= KEEP_PROMPT) or (p > CLOSE_PROMPT[1] and g >= KEEP_GEN):
        return False                                    # clearly better already
    return (CLOSE_GEN[0] <= g and p >= KEEP_PROMPT) or (CLOSE_PROMPT[0] <= p and g >= KEEP_GEN)


# ---------------------------------------------------------------- what is said about a trial

def _percent(ratio):
    """1.1496 is 14.9: cut to one decimal, not rounded, so that a result just below a limit does not read like the limit."""
    return int(round((ratio - 1) * 1000, 6)) / 10


def _changes(rec, ref):
    """[(percent, percent needed, too slow, "writes 4 % faster")] for writing and reading, without what is about the same."""
    out = []
    for word, ratio, gain, keep in zip(("writes", "reads"), _speeds(rec, ref), (GAIN_GEN, GAIN_PROMPT), (KEEP_GEN, KEEP_PROMPT)):
        pct = _percent(ratio)
        if abs(pct) >= 1:
            out.append((pct, _percent(gain), ratio < keep, f"{word} {abs(pct):g} % {'faster' if pct > 0 else 'slower'}"))
    return out


def _bigger(rec, first):
    """Why a bigger memory is kept, compared with the starting point."""
    times = rec["ctx"] / first["ctx"]
    slower = [text for pct, _, _, text in _changes(rec, first) if pct <= -3]
    return f"{'twice' if times == 2 else f'{round(times, 1):g} times'} the memory, {', '.join(slower) or 'same speed'}"


def _faster(rec, ref):
    return ", ".join(c[3] for c in sorted(_changes(rec, ref), reverse=True))


def _not_faster(rec, ref):
    """Why an option that works is not kept."""
    changes = _changes(rec, ref)
    gains, losses = [c for c in changes if c[0] > 0], [c for c in changes if c[0] < 0]
    if not gains:
        return ", ".join(c[3] for c in losses) or "same speed"
    pct, needed, _, text = max(gains, key=lambda c: c[0] / c[1])
    price = [c[3] for c in losses if c[2]]
    return f"{text}, but {price[0]}" if price else f"{text}, {needed:g} % is needed"


def _new_record(model_id, label, ctx, args):
    return {"model_id": model_id, "label": label, "ctx": ctx, "args": args, "ok": False, "prompt_tps": None, "gen_tps": None,
            "load_s": None, "vram_free_mb": None, "ram_free_mb": None, "note": "", "kept": False, "why": ""}


def _fail(rec, note, why):
    rec.update(ok=False, note=note, why="Not kept: " + why)
    return rec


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
        self.best = None           # the trial that is kept so far
        self.limit = None          # the model's own largest memory window, as far as the engine reports it
        self.ram = self.low = None                # normal memory of this PC, and how much of it must stay free
        self.listed = None         # the largest size of the catalogue's list
        self.start_ram = None      # normal memory left with the first setting that worked
        self.error = None
        self.spawn0 = runner.spawn_count()
        with _jobs_lock:
            self.earlier = list(_jobs[jid]["trials"])     # of the models before this one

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
        self.variant = model.get("variant_id")
        cat = _catalog_model(self.mid) or {}
        self.recipe = dict(cat.get("recipe") or {})
        self.arch = cat.get("arch")
        self.weights_mb = 0
        try:
            root = Path(paths.data_root())
            self.weights_mb = (root / model["file"]).stat().st_size // (1024 * 1024)
            if model.get("mmproj") and not model.get("mmproj_on_demand"):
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
            if g.get("tune"):
                tune.append(group)
            elif group[0] in FIT + FIT_TARGET:
                base += group                  # so the basic settings have it too: without it a model bigger than the card may not start
            else:
                kept.append(group)
        # compact memory-window cache: half the memory, speed about the same
        if not _has(base, "-ctk", "--cache-type-k") and {"-ctk", "-ctv"} <= flags:
            base += ["-ctk", "q8_0", "-ctv", "q8_0"]
        # graphics cards: let the engine fill the card, keeping a small margin
        if self.backend in ("cuda", "vulkan") and "--fit" in flags:
            have = base + [t for g in kept + tune for t in g]
            if not _has(have, *FIT):
                base += ["--fit", "on"]
            if "--fit-target" in flags and not _has(have, *FIT_TARGET):
                base += ["--fit-target", FIT_TARGET_MIB]
        for t in [t for t in _flag_names(base) if t not in flags]:
            base = _drop_flag(base, t)
        sampling = list(r.get("sampling") or [])
        for t in [t for t in _flag_names(sampling) if t not in flags]:
            sampling = _drop_flag(sampling, t)
        return base, kept, tune, sampling

    # ---- one measurement
    def measure(self, label, ctx, args, message, retry=True):
        """Start the engine with these settings, ask once, stop it. "ok" means that it is stable, not that it is kept."""
        self.check()
        self.say(message)
        rec = _new_record(self.mid, label, ctx, args)
        r = runner.start(self.mid, args_override=args, timeout=LOAD_TIMEOUT, should_abort=self.ev.is_set, retry=retry)
        self.check()
        rec["load_s"] = r.get("seconds")
        if not r.get("ok"):
            return _fail(rec, "Did not start: " + (r.get("error") or "unknown reason"), "did not start")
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
            if gone:
                _fail(rec, "The engine stopped while answering.", "stopped while answering")
            else:
                _fail(rec, f"The request failed ({type(e).__name__}).", "gave no answer")
        finally:
            low = watch.stop()
        self.check()
        rec["vram_free_mb"], rec["ram_free_mb"] = low["vram_free_mb"], low["ram_free_mb"]
        if m is not None:
            rec["prompt_tps"], rec["gen_tps"] = m
            if runner.running() is None:
                _fail(rec, "The engine stopped after answering.", "stopped after answering")
            elif not m[1]:
                _fail(rec, "No speed was reported.", "its speed could not be measured")
            elif low["vram_free_mb"] is not None and low["vram_free_mb"] < self.spare(ctx):
                _fail(rec, f"Graphics memory nearly full ({low['vram_free_mb']} MB free).", "the graphics card is almost full")
            elif (self.backend != "metal" and low["ram_free_mb"] is not None
                  and low["ram_free_mb"] < RAM_MARGIN_MB):
                _fail(rec, f"System memory nearly full ({low['ram_free_mb']} MB free).", "leaves almost no memory for the rest of your PC")
            elif low["pressure"] in ("warn", "critical"):
                _fail(rec, "The computer ran short of memory.", "the computer ran short of memory")
            else:
                rec["ok"] = True
                self.limit = self.limit or runner.context_limit()
        runner.stop()
        return rec

    def trial(self, label, ctx, args, message):
        """Measure a new setting and put it on the list."""
        rec = self.measure(label, ctx, list(args) + ["-c", str(ctx)] + list(self.sampling), message)
        self.trials.append(rec)
        self.publish()
        return rec

    def again(self, rec, reserved):
        """Measure a setting once more; its speeds become the averages. `reserved`: starts that must be left afterwards."""
        if "runs" in rec:
            return True
        self.planned += 1
        new = self.measure(rec["label"], rec["ctx"], rec["args"], "Two settings are very close. Measuring once more to be sure.",
                           retry=self.starts_left() - reserved >= 2)
        if not new["ok"]:
            _fail(rec, new["note"], AGAIN_FAILED)
            return False
        both = (dict(rec), new)
        rec["runs"] = [[r["prompt_tps"], r["gen_tps"]] for r in both]
        for key in ("prompt_tps", "gen_tps"):
            got = [r[key] for r in both if r[key]]
            rec[key] = round(sum(got) / len(got), 1) if got else None
        for key in ("vram_free_mb", "ram_free_mb"):
            rec[key] = min((r[key] for r in both if r[key] is not None), default=None)
        return True

    # ---- the decisions
    def publish(self):
        with _jobs_lock:
            _jobs[self.jid]["trials"] = self.earlier + [dict(t) for t in self.trials]

    def keep(self, rec, why, old=None):
        """rec takes the place of the setting kept so far, which gets the reason `old`. "kept" is set nowhere else: there is never a second one."""
        if self.best is not None:
            self.best["kept"] = False
            if self.best["why"] != FIRST:
                self.best["why"] = "Not kept: " + old
        self.best = rec
        rec.update(kept=True, why=why if why == FIRST else "Kept: " + why)
        self.publish()

    def unfinished(self):
        """Nothing was saved: the best so far must not read like the setting that is in use."""
        for t in self.trials:
            if t["why"] == AGAIN:
                t["why"] = "Not decided: optimising did not finish"
        if self.best is not None:
            self.best["why"] = "Best so far, but not used: optimising did not finish"
        self.publish()

    def tight(self, rec):
        """True when it leaves the rest of the PC less normal memory than it needs."""
        return self.low is not None and rec["ram_free_mb"] is not None and rec["ram_free_mb"] < self.low

    def too_tight(self, rec):
        """Drops a setting that leaves too little normal memory, when the best one so far leaves enough or this one takes even more."""
        if not self.tight(rec) or (self.tight(self.best) and rec["ram_free_mb"] >= self.lowest()):
            return False
        _fail(rec, f"Leaves only {rec['ram_free_mb']} MB of normal memory.", f"leaves only {recommend._gb(rec['ram_free_mb'])} GB for the rest of your PC")
        self.publish()
        return True

    def lowest(self):
        """MB of normal memory below which nothing is kept. A model that is short of it from the start may not take much more."""
        return (self.start_ram or 0) - RAM_STEP_MB if self.tight(self.best) else self.low

    def spare(self, ctx):
        """MB of the graphics card that must stay free at this size."""
        return SPARE_VRAM_MB if self.listed and ctx > self.listed else VRAM_MARGIN_MB

    def room_for(self, ctx):
        """False when this size would by calculation take the memory of the rest of the PC: then it is not even started, because
        a start like that can stop every other program. Counted from the last measurement; what the card has no room for goes to normal memory."""
        best, kv = self.best, self.recipe.get("kv_mb_per_1k_ctx")
        more = (ctx - best["ctx"]) / 1024 * float(kv or 0)
        if self.listed and ctx > self.listed and best["vram_free_mb"] is not None and best["vram_free_mb"] - more < SPARE_VRAM_MB:
            return False
        if self.low is None or not kv or best["ram_free_mb"] is None:
            return True
        card = max(0, (best["vram_free_mb"] or 0) - VRAM_MARGIN_MB)
        left = best["ram_free_mb"] - max(0, more - card)
        return left >= max(self.lowest(), self.ram * RAM_SHORT)

    def compare(self, rec, waiting):
        """Whether an option takes the place of the best setting so far, at the same memory window: enough memory for the rest of
        the PC first, then speed. `waiting`: options still to be tried. Their starts are not spent on a second measurement."""
        best = self.best
        if not rec["ok"] or self.too_tight(rec):
            return False
        if (self.tight(best) and (rec["ram_free_mb"] or 0) - best["ram_free_mb"] >= RAM_STEP_MB and not self.tight(rec)
                and rec["gen_tps"] >= COLLAPSE_RATIO * best["gen_tps"]):
            now, before = recommend._gb(rec["ram_free_mb"]), recommend._gb(best["ram_free_mb"])
            self.keep(rec, f"leaves {now} GB for the rest of your PC, not {before} GB", f"leaves only {before} GB for the rest of your PC")
            return True
        if _close(rec, best) and self.starts_left() - 2 * waiting >= 2:
            rec["why"] = AGAIN
            self.publish()
            if not self.again(rec, 2 * waiting + 1):
                self.publish()
                return False
            if self.too_tight(rec):
                return False
            if not self.again(best, 2 * waiting):
                self.keep(rec, "the setting before it " + AGAIN_FAILED, AGAIN_FAILED)
                return True
        if _better(rec, best):
            self.keep(rec, _faster(rec, best), "a setting with the same conversation memory did better")
            return True
        rec["why"] = "Not kept: " + _not_faster(rec, best)
        self.publish()
        return False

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
        if before["ram_mb"] and self.backend != "metal":        # a Mac has one memory for everything and reports pressure instead
            self.ram, self.low = before["ram_mb"], recommend.ram_limits(before["ram_mb"])[1]
        base, kept, tune, self.sampling = self.build_args(flags)
        min_ctx = int(self.recipe.get("min_ctx") or 0)
        cands = sorted({int(c) for c in (self.recipe.get("ctx_candidates") or []) if int(c) >= min_ctx})
        if not cands:
            cands = [int(self.model.get("ctx") or 8192)]
        moe_knob = (self.arch == "moe" and "--moe-cache-mib" in flags and self.backend in ("cuda", "vulkan"))
        self.planned = 1 + min(len(cands), MAX_CTX_RUNGS) + len(tune) + 1 + int(moe_knob)

        # ---------- context ladder, every usable option switched on
        current = base + [t for g in kept for t in g] + [t for g in tune for t in g]
        first = self.trial("start", cands[0], current, "Starting the model with safe settings and a small conversation memory.")
        if not first["ok"] and (kept or tune) and self.can_try():
            current, kept, tune = list(base), [], []
            first = self.trial("basic settings", cands[0], current, "Trying again with the basic settings only.")
        if not first["ok"]:
            self.error = ("This model could not run on this computer, even with the smallest conversation "
                          "memory. " + first["note"])
            self.save(None)
            return None
        self.keep(first, FIRST)
        self.start_ram = first["ram_free_mb"]
        fastest = {k: first[k] or 0 for k in ("gen_tps", "prompt_tps")}
        if self.limit:                          # the engine cuts off what is above it, so a bigger size would only take memory
            cands = [c for c in cands if c <= max(self.limit, cands[0])]
            if self.recipe:
                self.listed = cands[-1]
                cands += more_sizes(cands, self.limit)
        rungs = 1
        queue = self.ladder(cands, first)
        self.planned = self.done_steps + min(len(queue), MAX_CTX_RUNGS - 1) + len(tune) + 1 + int(moe_knob)
        descending = False
        while queue and rungs < MAX_CTX_RUNGS and self.can_try():
            ctx = queue.pop(0)
            if not self.room_for(ctx):
                if descending:
                    continue
                break                           # the sizes after it need even more
            rec = self.trial(f"context {_ctx_label(ctx)}", ctx, current,
                             (f"Trying a bigger conversation memory ({_ctx_label(ctx)} tokens)." if not descending
                              else f"Trying a slightly smaller conversation memory ({_ctx_label(ctx)} tokens)."))
            rungs += 1
            for key, slow in (("gen_tps", "Too slow"), ("prompt_tps", "Reads too slowly")):
                if rec["ok"] and rec[key] and rec[key] < COLLAPSE_RATIO * fastest[key]:
                    _fail(rec, f"{slow} at this size ({rec[key]:.0f} tokens/s instead of about {fastest[key]:.0f}): "
                               "the model no longer fits in fast memory.", f"{slow.lower()} at this size")
                    self.publish()
            if rec["ok"] and not self.too_tight(rec):
                fastest = {k: max(v, rec[k] or 0) for k, v in fastest.items()}
                self.keep(rec, _bigger(rec, first), "a bigger conversation memory works as well")
                if descending:
                    break
                continue
            if descending:
                continue
            lower = sorted((c for c in cands if self.best["ctx"] < c < ctx), reverse=True)
            if not lower:
                break
            queue, descending = lower, True
        ctx = self.best["ctx"]

        # ---------- A/B at that context: (label, options, added or taken away, message)
        options = [(f"without {_group_name(g)}", g, False, "Measuring with one of the extra options switched off.") for g in tune]
        if _has(flags, "-ub", "--ubatch-size") and not _has(current, "-ub", "--ubatch-size"):
            options.append(("larger batch", ["-ub", UBATCH], True, "Checking whether reading in bigger pieces is faster."))
        if moe_knob and not _has(current, "--moe-cache-mib") and not self.fits_gpu(before, ctx):
            options.append(("expert cache", ["--moe-cache-mib", MOE_CACHE_MIB], True,
                            "Trying to keep often used parts of the model on the graphics card."))
        self.planned = self.done_steps + len(options)
        for i, (label, group, add, msg) in enumerate(options, 1):
            if not self.can_try():
                break
            args = current + group if add else _remove_group(current, group)
            if self.compare(self.trial(label, ctx, args, msg), len(options) - i):
                current = args

        best = self.best
        if best["why"] == FIRST:
            best["why"] = "Kept: nothing better was found"
        elif best["label"].startswith("context"):
            best["why"] = "Kept: " + _bigger(best, first)       # its speed can be an average by now
        self.publish()
        if not self.save(best):
            self.unfinished()
            self.error = "This model was removed or replaced by another version while it was being optimised, so nothing was saved."
            return None
        with _jobs_lock:
            _jobs[self.jid]["message"] = self.prefix + (
                f"Saved: conversation memory {_ctx_label(best['ctx'])} tokens, writing about {best['gen_tps']:.0f} tokens per second.")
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
        fit = [c for c in rest if (c - first["ctx"]) / 1024 * float(kv) <= free - self.spare(c)]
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
        """False when the model is gone, or is another version now: what was measured does not belong to it."""
        trials = [{k: v for k, v in t.items() if k != "model_id"} for t in self.trials]
        with paths.SETTINGS_LOCK:
            s = paths.load_settings() or {}
            m = (s.get("models") or {}).get(self.mid)
            if m is None or m.get("variant_id") != self.variant:
                return False
            if best is not None or not m.get("tuned"):      # a try that failed does not replace the result that is in use
                m["trials"] = trials
            if best is not None:
                m["args"] = list(best["args"])
                m["ctx"] = best["ctx"]
                m["measured"] = {"prompt_tps": best["prompt_tps"], "gen_tps": best["gen_tps"],
                                 "load_s": best["load_s"], "ram_free_mb": best["ram_free_mb"], "date": datetime.date.today().isoformat()}
                m["tuned"] = True
            paths.save_settings(s)
        return True


# ---------------------------------------------------------------- measuring

def _memory():
    if hardware is None:
        return {"vram_free_mb": None, "ram_free_mb": None, "pressure": None, "ram_mb": None}
    try:
        m = hardware.live_memory() or {}
    except Exception:
        m = {}
    return {"vram_free_mb": m.get("vram_free_mb"), "ram_free_mb": m.get("ram_free_mb"),
            "pressure": m.get("pressure"), "ram_mb": m.get("ram_mb")}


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
