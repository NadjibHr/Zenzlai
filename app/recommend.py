"""Which catalogue models fit this machine, and how well.

Author: Zenzlawi

Pure functions: no file, network or hardware access. Input is the catalogue
(catalog.json) and a hardware profile from hardware.detect().
"""

from __future__ import annotations

import re

MIB = 1024 * 1024

# Working memory the engine needs on top of the weights and the context
# (compute buffers, scratch space): a fixed part plus a small share of the
# weights. Kept small on purpose: the desktop reserve is already taken out
# of gpu_budget_mb.
MARGIN_FIXED_MB = 256
MARGIN_FRACTION = 0.02

# Apple unified memory: past the Metal limit, llama.cpp keeps some layers on
# the processor side of the same memory. That works (slower) as long as the
# whole model still leaves macOS this much memory.
UNIFIED_OS_RESERVE_MB = 4096
UNIFIED_OS_RESERVE_FRACTION = 0.20

# Below this share of the model running from normal memory, the slowdown on
# a graphics card is small. Calibrated on a 16 GB card where a 16.5 GB model
# with an image projector (about 12 % over) still runs at full speed.
SMALL_SPILL_FRACTION = 0.15
SPILL_USABLE_FRACTION = 0.85
MOE_MIN_GPU_SHARE = 0.52

# What must stay free for everything else on a Windows PC. Below the first limit a model is suggested only with a caution,
# below the second one never. The limits shrink with the memory.
RAM_CAUTION_MB, RAM_LOW_MB = 12 * 1024, 6 * 1024
SYSTEM_RAM_MB = 16 * 1024          # Windows and the programs that are always open; at most half of the memory
CONVERSATION_CACHE_MB = 2048       # "--cache-ram" of every recipe
EXPERT_CACHE = "--moe-cache-mib"   # takes this much of the card, so as much more of the model goes to normal memory

# Versions squeezed to 1 or 2 bits lose too much for the model's published scores to describe them.
TWO_BIT = re.compile(r"(?:^|-)I?Q[12]_", re.I)


def _gb(mb: float) -> str:
    value = round(mb / 1024, 1)
    return f"{value:.0f}" if value == int(value) else f"{value:.1f}"


def _pair(need_mb: float, have_mb: float) -> tuple[str, str]:
    """Format two sizes so that different values never look the same."""
    a, b = _gb(need_mb), _gb(have_mb)
    if a == b and need_mb != have_mb:
        a, b = f"{need_mb / 1024:.2f}", f"{have_mb / 1024:.2f}"
    return a, b


def _variant_size_mb(variant: dict) -> tuple[float, float]:
    weights = variant.get("size_bytes", 0) / MIB
    mmproj = variant.get("mmproj") or {}
    return weights, (0.0 if mmproj.get("on_demand") else mmproj.get("size_bytes", 0) / MIB)


def need_mb(variant: dict, recipe: dict, ctx: int | None = None) -> int:
    """Memory one variant needs at a given context size (default: min_ctx).

    need = weights + image projector (mmproj), unless it is loaded only for pictures
         + context memory (kv_mb_per_1k_ctx x ctx / 1024)
         + margin (256 MB + 2 % of the weights) for the engine's buffers.
    """
    weights, mmproj = _variant_size_mb(variant)
    ctx = ctx or recipe.get("min_ctx", 8192)
    kv = recipe.get("kv_mb_per_1k_ctx", 0) * ctx / 1024
    margin = MARGIN_FIXED_MB + MARGIN_FRACTION * weights
    return int(round(weights + mmproj + kv + margin))


def _ceilings(hw: dict) -> tuple[int, int]:
    """(fast ceiling, slow ceiling) in MB for this machine."""
    gpu = max(0, int(hw.get("gpu_budget_mb") or 0))
    ram = max(0, int(hw.get("ram_budget_mb") or 0))
    unified = bool((hw.get("gpu") or {}).get("unified")) and hw.get("backend") == "metal"
    if unified:
        total = int(hw.get("ram_mb") or 0)
        reserve = max(UNIFIED_OS_RESERVE_MB, int(total * UNIFIED_OS_RESERVE_FRACTION))
        return gpu, max(gpu, total - reserve)
    # Split between graphics memory and normal memory is never perfect: keep 15 % back.
    # Measured on a 16 GB card with 32 GB of RAM: a 29.7 GB model loads, a 36.3 GB one does not.
    return gpu, gpu + int(ram * SPILL_USABLE_FRACTION) if gpu > 0 else ram


def _moe_stays_fast(need: int, hw: dict, fast_ceiling: int, slow_ceiling: int) -> bool:
    """A mixture-of-experts model on a separate graphics card stays fast with part of its
    weights in normal memory, as long as about half of it is on the card. Measured on a
    16 GB card: 60 tokens per second with 52 % on the card, about 100 with 68 %."""
    if hw.get("backend") == "metal" or fast_ceiling <= 0 or need > slow_ceiling:
        return False
    return fast_ceiling >= need * MOE_MIN_GPU_SHARE


def ram_limits(ram_mb: int) -> tuple[int, int]:
    """(caution below, low below) in MB."""
    return min(RAM_CAUTION_MB, ram_mb * 3 // 8), min(RAM_LOW_MB, ram_mb * 3 // 16)


def ram_level(left_mb: int, ram_mb: int) -> str:
    caution, low = ram_limits(ram_mb)
    return "ok" if left_mb >= caution else "caution" if left_mb >= low else "low"


def ram_left(need: int, recipe: dict, hw: dict) -> tuple[int | None, str]:
    """(MB of normal memory left for everything else, "ok" / "caution" / "low"). A Mac has one memory for everything and
    its own reserve in _ceilings, so it is not judged here."""
    ram = int(hw.get("ram_mb") or 0)
    if not ram or hw.get("backend") == "metal":
        return None, "ok"
    free = ram - min(SYSTEM_RAM_MB, ram // 2) - CONVERSATION_CACHE_MB
    card = max(0, int(hw.get("gpu_budget_mb") or 0))
    over = max(0, need - card)
    expert = 0
    for group in recipe.get("optional_args") or []:
        args = group.get("args") or []
        if card and over and EXPERT_CACHE in args:
            expert = int(args[args.index(EXPERT_CACHE) + 1])
    # need_mb is on the safe side: a model measured at 11 % over the card left as much memory free as one inside it.
    if card and not expert and over <= need * SMALL_SPILL_FRACTION:
        return free, "ok"
    left = free - over - expert
    return left, ram_level(left, ram)


def ram_note(left_mb: int | None, level: str) -> str | None:
    if level == "ok" or left_mb is None:
        return None
    amount = f"about {left_mb / 1024:.0f} GB" if left_mb >= 1024 else "almost no memory"
    return f"Leaves {amount} for everything else on this PC."


def ram_measured(left_mb: int, ram_mb: int, date: str | None) -> str | None:
    """The same for what the optimiser measured, which takes the place of the estimate."""
    if ram_level(left_mb, ram_mb) == "ok":
        return None
    amount = f"{_gb(left_mb)} GB" if left_mb >= 1024 else "almost no memory"
    return f"Leaves {amount} for everything else on this PC, measured{f' on {date}' if date else ''}."


def _est_ctx(variant: dict, recipe: dict, ceiling: int) -> int:
    best = recipe.get("min_ctx", 8192)
    for ctx in sorted(recipe.get("ctx_candidates") or []):
        if ctx >= best and need_mb(variant, recipe, ctx) <= ceiling:
            best = ctx
    return best


def _reason(verdict: str, need: int, hw: dict, fast_ceiling: int, slow_ceiling: int,
            moe: bool) -> str:
    unified = hw.get("backend") == "metal"
    if verdict == "fast" and need > fast_ceiling:
        a, b = _pair(need, fast_ceiling)
        return (f"Needs about {a} GB and the graphics card has about {b} GB free for it; the rest runs from "
                "normal memory, which this kind of model handles well, so it should still run fast.")
    if verdict == "fast":
        if unified:
            a, b = _pair(need, fast_ceiling)
            return (f"Needs about {a} GB and this Mac lets the graphics chip use about {b} GB, "
                    "so it should run fast.")
        a, b = _pair(need, fast_ceiling)
        return f"Needs about {a} GB of graphics memory and about {b} GB is available, so it should run fast."
    if verdict == "no":
        a, b = _pair(need, slow_ceiling)
        return (f"Needs about {a} GB of memory; this computer can give it only about {b} GB "
                "and still keep running smoothly, so it will not work here.")
    # slow
    if fast_ceiling <= 0:
        a, b = _pair(need, slow_ceiling)
        return (f"No suitable graphics chip was found, so it runs on the processor using about {a} GB "
                f"of the {b} GB of memory it can take; it will be slow.")
    if unified:
        a, b = _pair(need, fast_ceiling)
        return (f"Needs about {a} GB, more than the {b} GB this Mac lets the graphics chip use, "
                "so part of it runs on the processor and it will be slower.")
    a, b = _pair(need, fast_ceiling)
    head = f"Needs about {a} GB of graphics memory; this computer has about {b} GB free for it, so "
    spill = (need - fast_ceiling) / need if need else 0
    if moe:
        return head + ("part of it runs from normal memory; this kind of model copes well with that, "
                       "so it should stay fairly quick.")
    if spill <= SMALL_SPILL_FRACTION:
        return head + "a small part runs from normal memory and it will be a little slower."
    return head + "part of it runs from normal memory and it will be slower."


def evaluate_variant(model: dict, variant: dict, hw: dict) -> dict:
    """Verdict for one variant.

    fast: need (weights + mmproj + context at min_ctx + margin) <= gpu_budget_mb.
    slow: need <= gpu_budget_mb + ram_budget_mb (on a Mac: <= RAM minus an OS
          reserve, with part of the model on the processor; with no graphics
          chip: everything on the processor).
    no:   anything larger.
    A mixture-of-experts model ("arch": "moe") only reads a few experts per
    word, so weights left in normal memory cost far less speed than with a
    dense model: on a separate graphics card it is still "fast" when about
    half of it fits on the card (see _moe_stays_fast).
    """
    recipe = model.get("recipe") or {}
    fast_ceiling, slow_ceiling = _ceilings(hw)
    need = need_mb(variant, recipe)
    if fast_ceiling > 0 and need <= fast_ceiling:
        verdict, ceiling = "fast", fast_ceiling
    elif model.get("arch") == "moe" and _moe_stays_fast(need, hw, fast_ceiling, slow_ceiling):
        verdict, ceiling = "fast", slow_ceiling
    elif need <= slow_ceiling:
        verdict, ceiling = "slow", slow_ceiling
    else:
        verdict, ceiling = "no", 0
    mmproj = variant.get("mmproj") or {}
    left, level = ram_left(need, recipe, hw)
    return {
        "variant_id": variant.get("id"),
        "verdict": verdict,
        "reason": _reason(verdict, need, hw, fast_ceiling, slow_ceiling, model.get("arch") == "moe"),
        "need_mb": need,
        "est_ctx": _est_ctx(variant, recipe, ceiling) if verdict != "no" else None,
        "download_bytes": int(variant.get("size_bytes", 0)) + int(mmproj.get("size_bytes", 0) if mmproj else 0),
        "ram_left_mb": left,
        "ram_level": level,
        "ram_note": ram_note(left, level),
    }


def evaluate(catalog: dict, hw: dict) -> list[dict]:
    """One entry per catalogue model, in catalogue order.

    best_quality and fastest are None when no version runs here, and also when each one leaves the PC too little memory.
    """
    results = []
    for model in catalog.get("models") or []:
        variants = model.get("variants") or []
        evals = [evaluate_variant(model, v, hw) for v in variants]
        by_id = {v.get("id"): v for v in variants}

        def pick(key) -> str | None:
            for level in ("ok", "caution"):          # memory first: a fast model is no use when the PC stops responding
                for verdict in ("fast", "slow"):
                    fits = [e for e in evals if e["verdict"] == verdict and e["ram_level"] == level]
                    if fits:
                        return max(fits, key=key)["variant_id"]
            return None

        def rank(e):
            return by_id[e["variant_id"]].get("quality_rank", 0)

        def smallness(e):
            return -e["download_bytes"]

        results.append({"model_id": model.get("id"), "variants": evals,
                        "best_quality": pick(rank), "fastest": pick(smallness)})
    return results


def smartest(catalog: dict, evaluation: list[dict]) -> dict | None:
    """The most intelligent model for this machine, from the catalogue's "intelligence" levels.

    The highest level that runs fast, else the highest that works slower. "slower" names a smarter
    model that only works slower. Models without a level, uncensored ones and the user's own are never picked,
    nor a version that leaves little memory; only on a PC where every one does, those with a caution count.
    """
    by_id = {e.get("model_id"): e for e in evaluation}
    for ram_level in ("ok", "caution"):
        top: dict = {}
        for model in catalog.get("models") or []:
            level = model.get("intelligence")
            if not level or model.get("uncensored") or model.get("custom"):
                continue
            verdicts = {e["variant_id"]: e["verdict"] for e in (by_id.get(model.get("id")) or {}).get("variants") or []
                        if e["ram_level"] == ram_level}
            usable = [v for v in model.get("variants") or [] if not TWO_BIT.search(v.get("quant") or "")]
            for verdict in ("fast", "slow"):
                fits = [v for v in usable if verdicts.get(v.get("id")) == verdict]
                if fits and (verdict not in top or level > top[verdict][0]):
                    best = max(fits, key=lambda v: v.get("quality_rank", 0))
                    top[verdict] = (level, {"model_id": model["id"], "variant_id": best["id"]})
        if top:
            break
    else:
        return None
    verdict = "fast" if "fast" in top else "slow"
    level, pick = top[verdict]
    slower = top["slow"][1] if verdict == "fast" and "slow" in top and top["slow"][0] > level else None
    return {**pick, "verdict": verdict, "slower": slower}


def starters(catalog: dict, evaluation: list[dict]) -> list[dict]:
    """The choices of the first setup: [{"id", "title", "models": [{"model_id", "variant_id"}], "bytes"}].

    One tiny fast chat model, the most intelligent model, one model for each job. A choice with the same models as an earlier
    one is left out. Uncensored models and the user's own are never picked. All come from the best group this PC has: enough
    memory left comes before fast, as in best_quality; empty when every version leaves almost no memory.
    """
    by_id = {e.get("model_id"): e for e in evaluation}
    size, groups = {}, {}
    for model in catalog.get("models") or []:
        ev = by_id.get(model.get("id")) or {}
        for e in ev.get("variants") or []:
            size[model["id"], e["variant_id"]] = e["download_bytes"]
            if e["variant_id"] == ev.get("best_quality") and not model.get("uncensored") and not model.get("custom"):
                groups.setdefault((e["ram_level"] != "ok", e["verdict"] != "fast"), []).append((model, e["variant_id"]))
    usable = groups[min(groups)] if groups else []
    chats = [x for x in usable if "chat" in (x[0].get("roles") or [])]
    quick = [min(chats, key=lambda x: size[x[0]["id"], x[1]])] if chats else []
    everything = []
    for role in ("coder", "reason", "chat", "vision"):
        pick = next((x for x in usable if (x[0].get("roles") or [None])[0] == role), None)
        if pick and not (role == "vision" and any(m.get("vision") for m, _ in everything)):
            everything.append(pick)
    top = smartest(catalog, evaluation)
    out = []
    for sid, title, picks in (("quick", "Quick start", [(m["id"], v) for m, v in quick]),
                              ("smartest", "The smartest", [(top["model_id"], top["variant_id"])] if top else []),
                              ("everything", "Everything", [(m["id"], v) for m, v in everything])):
        models = [{"model_id": m, "variant_id": v} for m, v in picks]
        if models and {m for m, _ in picks} not in [{x["model_id"] for x in s["models"]} for s in out]:
            out.append({"id": sid, "title": title, "models": models, "bytes": sum(size[p] for p in picks)})
    return out


def voice_choice(catalog: dict, hw: dict) -> str | None:
    """Largest voice model whose min_ram_mb fits this machine's memory.

    Falls back to the smallest voice model when none fits, and returns None
    only when the catalogue has no voice model.
    """
    voices = catalog.get("voice") or []
    if not voices:
        return None
    ram = int(hw.get("ram_mb") or 0)
    fitting = [v for v in voices if v.get("min_ram_mb", 0) <= ram]
    if fitting:
        return max(fitting, key=lambda v: v.get("size_bytes", 0)).get("id")
    return min(voices, key=lambda v: v.get("size_bytes", 0)).get("id")
