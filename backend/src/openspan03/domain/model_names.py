"""The name the app uses for a model, taken from what its server reports.

A llama-server started without `--alias` reports its model file's path as the model id
(`/home/me/models/embed.gguf`); a hand-made node may report a name with spaces or one that is
far too long. The memory embedder's name is part of every stored vector's identity and has a
strict shape, so every name that comes from a server goes through `safe_model_name` first.
One rule, here: a name that already fits is kept as it is (an alias, `org/model:tag`); anything
else is cut to its last path component and its unusable characters become `-`.
"""

from __future__ import annotations

import hashlib
import re

MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}")
MAX_NAME_CHARS = 200
_SEPARATORS = re.compile(r"[\\/]+")
_DRIVE_PATH = re.compile(r"[A-Za-z]:[\\/]")  # `D:/models/x.gguf` fits the pattern but is a path
_UNUSABLE = re.compile(r"[^A-Za-z0-9._:@+-]+")


def safe_model_name(reported: str | None) -> str | None:
    """A name the app accepts for `reported`, or None when the server reported nothing.

    Stable: the same input always gives the same name, and a usable name is returned
    unchanged (so the result of this function is a fixed point of it).
    """
    if reported is None:
        return None
    text = reported.strip()
    if MODEL_NAME.fullmatch(text) and not _DRIVE_PATH.match(text):
        return text
    last = _SEPARATORS.split(text.rstrip("\\/"))[-1].strip()
    if not last:
        return None
    cleaned = _UNUSABLE.sub("-", last)
    cleaned = re.sub(r"^[^A-Za-z0-9]+", "", cleaned)[:MAX_NAME_CHARS]
    if cleaned:
        return cleaned
    # Nothing usable is left (only symbols or letters outside ASCII): a short hash keeps the
    # name stable and different models apart.
    return "model-" + hashlib.sha256(last.encode()).hexdigest()[:10]
