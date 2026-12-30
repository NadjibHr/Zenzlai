"""Model picking and voice input for the local interface.

Two small jobs live here:

* Picking: a prompt is turned into a role (vision, coder, reason, chat) with plain keyword
  rules, then mapped onto the models that are really installed, with fallbacks.
* Voice: speech to text with faster-whisper. The model is loaded the first time it is
  needed, from the data root's voice/<id>/ folder, and unload() really frees it.

Nothing here starts an engine or touches the network.
"""
import gc
import io
import os
import re
import threading
import time

# ---------------------------------------------------------------- picking rules

CODE = re.compile(r"```|\b(code|coding|script|function|class|method|program|implement|refactor|debug|bug|traceback|stack trace|"
                  r"exception|compile|compiler|unit tests?|regex|sql|html|css|javascript|typescript|python|c\+\+|rust|golang|"
                  r"bash|powershell|bpy|blender script|arduino sketch|api endpoint|json schema|dockerfile|makefile)\b", re.I)
REASON = re.compile(r"\b(calculate|compute|how many|how much|resistor|resistance|voltage|current|ohms?|capacitor|inductor|"
                    r"transistor|mosfet|op-?amp|circuit|schematic|pcb|firmware|microcontroller|timer|prescaler|uart|i2c|spi|pwm|"
                    r"baud|adc|interrupt|plan|roadmap|architecture|design|trade-?offs?|compare|analy[sz]e|prove|derive|"
                    r"estimate|probability|equation|formula|step by step|why does|why is)\b|\d\s?(v|mv|ma|a|hz|khz|mhz|ohm|k|uf|nf|pf|w|mw)\b", re.I)

# When no installed model has the wanted role, try these next.
FALLBACKS = {
    "coder": ["coder", "reason", "chat"],
    "reason": ["reason", "chat", "coder"],
    "chat": ["chat", "reason", "coder"],
    "vision": ["vision"],
}
ROLE_WORDS = {"coder": "code", "reason": "reasoning", "chat": "chat", "vision": "images"}


def pick_role(text, has_image=False):
    """The role this prompt needs. Order: picture, code to write, careful reasoning, everything else."""
    if has_image:
        return "vision"
    text = text or ""
    if CODE.search(text):
        return "coder"
    if REASON.search(text):
        return "reason"
    return "chat"


def _has_role(m, role):
    roles = m.get("roles") or []
    if role == "vision":
        return bool(m.get("vision")) or "vision" in roles
    return role in roles


def _rank(m, role):
    """Lower sorts first: a model made for this role, already tuned, then the faster one. For a picture the smartest comes first."""
    roles = m.get("roles") or []
    primary = 0 if roles[:1] == [role] else 1
    tuned = 0 if m.get("tuned") else 1
    smart = -(m.get("intelligence") or 0) if role == "vision" else 0
    return (smart, primary, tuned, -(m.get("gen_tps") or 0.0), m.get("model_id") or "")


def pick_model(text, has_image, uncensored, installed):
    """-> (model_id or None, role, note or None). Only models in `installed` can be returned.

    `installed` is the list in /api/state: dicts with model_id, roles, uncensored, vision, tuned, gen_tps.
    Uncensored models are used only when `uncensored` is true, and then only as a preference:
    a role with no uncensored model (a coder, say) still gets its normal model.
    """
    role = pick_role(text, has_image)
    pool = [m for m in installed if uncensored or not m.get("uncensored")]
    hidden = len(installed) - len(pool)
    for r in FALLBACKS[role]:
        cands = [m for m in pool if _has_role(m, r)]
        if uncensored:
            wanted = [m for m in cands if m.get("uncensored")]
            cands = wanted or cands
        if cands:
            best = sorted(cands, key=lambda m: _rank(m, r))[0]
            note = None
            if r != role:
                note = f"No installed model is made for {ROLE_WORDS[role]}, so a {ROLE_WORDS[r]} model was picked."
            return best["model_id"], role, note
    if role == "vision":
        for missing, when in (("add", "its picture part is added on the Models page"), ("engine", "the engine is updated in Settings")):
            m = next((m for m in pool if m.get("pictures") == missing), None)
            if m:
                return None, role, f"{m['name']} can read pictures once {when}."
        m = next((m for m in installed if _has_role(m, "vision")), None)
        if m:
            return None, role, f"{m['name']} can read pictures, but it is uncensored. Switch uncensored picking on, or choose it yourself."
        return None, role, "None of the installed models can read pictures. Add one from the Models page, or remove the picture."
    if hidden and not pool:
        return None, role, "Only uncensored models are installed. Switch uncensored picking on, or choose a model yourself."
    return None, role, "No model is installed yet. Add one from the Models page."


# ---------------------------------------------------------------- voice

_LOCK = threading.RLock()
_model = None
_model_id = None


def _voice_root():
    import paths
    root = paths.data_root()
    return None if root is None else root / "voice"


def voice_dir(voice_id):
    root = _voice_root()
    return None if (root is None or not voice_id) else root / voice_id


def voice_files_present(voice_id):
    d = voice_dir(voice_id)
    return bool(d and (d / "model.bin").is_file())


def cpu_threads(hw=None):
    """Threads for speech recognition, derived from this machine (never a fixed number).

    Uses the performance cores on Apple Silicon, the physical cores elsewhere, capped at 8 because
    speech recognition stops scaling long before that and the model engine needs the rest.
    """
    base = None
    if hw:
        cpu = hw.get("cpu") or {}
        base = cpu.get("performance_cores") or cpu.get("physical_cores")
    if not base:
        base = (os.cpu_count() or 4) // 2
    return max(2, min(8, int(base)))


def is_loaded():
    return _model is not None


def load(voice_id, hw=None):
    """Load the speech model the first time it is needed. Returns it, or raises RuntimeError."""
    global _model, _model_id
    with _LOCK:
        if _model is not None and _model_id == voice_id:
            return _model
        if _model is not None:
            unload()
        if not voice_files_present(voice_id):
            raise RuntimeError("The voice model is not installed. Add it from the Models page.")
        try:
            from faster_whisper import WhisperModel
        except ImportError as e:
            raise RuntimeError("The voice component is missing. Run the installer again to add it.") from e
        _model = WhisperModel(str(voice_dir(voice_id)), device="cpu", compute_type="int8", cpu_threads=cpu_threads(hw))
        _model_id = voice_id
        return _model


def unload():
    """Drop the speech model so its memory goes back to the system at once."""
    global _model, _model_id
    with _LOCK:
        w, _model, _model_id = _model, None, None
        del w
    gc.collect()


def transcribe(blob, voice_id, hw=None):
    """Recorded audio (any container the decoder reads), French or English speech -> English text."""
    w = load(voice_id, hw)
    t0 = time.time()
    with _LOCK:                                   # one recording at a time; unload() waits for it
        segs, info = w.transcribe(io.BytesIO(blob), task="translate", beam_size=5, vad_filter=True)
        lang = info.language
        if lang not in ("en", "fr"):              # only these two are expected: take the likelier one
            probs = dict(info.all_language_probs or [])
            lang = "fr" if probs.get("fr", 0) >= probs.get("en", 0) else "en"
            segs, info = w.transcribe(io.BytesIO(blob), task="translate", language=lang, beam_size=5, vad_filter=True)
        text = " ".join(s.text.strip() for s in segs).strip()
    return {"text": text, "language": lang, "seconds": round(time.time() - t0, 1)}
