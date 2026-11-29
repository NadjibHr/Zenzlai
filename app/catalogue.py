"""One catalogue for the whole app: the built-in models (catalog.json, shipped with the app) followed
by the models the user added from Hugging Face (custom_models.json in the data folder, see custom.py).

Every module that needs the catalogue goes through load() or find_model(), so a custom model is
downloaded, optimised, tested, picked and reported like any other. A custom entry can never take
the place of a built-in one: an entry whose id or alias is already used is left out.

Author: Zenzlawi
"""
import json
from pathlib import Path

import custom


def _paths():
    import paths                      # looked up at call time: tests may swap the module
    return paths


def builtin_file():
    return Path(_paths().APP_DIR) / "catalog.json"


def read_builtin(path=None):
    """The shipped catalogue. Raises OSError or ValueError when it is missing or damaged."""
    with open(path or builtin_file(), "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("catalog.json is not an object")
    return data


def merge(builtin, customs):
    """A new catalogue: the built-in one with the custom entries appended (never shadowing)."""
    out = dict(builtin or {})
    models = list(out.get("models") or [])
    ids = {m.get("id") for m in models}
    aliases = {m.get("alias") for m in models}
    for m in customs or []:
        if m.get("id") in ids or m.get("alias") in aliases:
            continue
        ids.add(m.get("id"))
        aliases.add(m.get("alias"))
        models.append(m)
    out["models"] = models
    return out


def custom_models():
    try:
        return custom.load_entries()
    except Exception:                 # no data folder yet, or an unreadable one: no custom models
        return []


def load(builtin=None):
    """Built-in + custom catalogue. builtin: an already loaded built-in catalogue (else read it)."""
    return merge(read_builtin() if builtin is None else builtin, custom_models())


def find_model(model_id, builtin=None):
    """The catalogue entry of one model, or None (also when the catalogue cannot be read)."""
    try:
        cat = load(builtin)
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    return next((m for m in cat.get("models") or [] if m.get("id") == model_id), None)


def is_custom(model):
    return bool((model or {}).get("custom"))
