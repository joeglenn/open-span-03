"""The size of the frames the models see: one install default, one optional choice per stream.

Exact logic, no I/O:

- `FRAME_SIDE_STEPS`: the sizes a stream may ask for (the longest side, in pixels).
- `FrameSide` / `resolve_side`: what a stream's choice means on this install (the install
  default when the stream has none, then the operator's cap, `OPENSPAN03_FRAME_MAX_SIDE_LIMIT`).
- `model_input`: what the model server does with a frame. The image-token count fixes how
  many pixels the server can use, so a bigger frame is scaled down there. This repeats the
  server's own resize rule for the Qwen-VL family (llama.cpp tools/mtmd, `smart_resize`):
  edges rounded to multiples of 32, the pixel count pulled into [tokens x 1024, tokens x 1024]
  when min and max tokens are the same number, which is how the node starts its servers.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Final, Literal

# Steps rather than any number: a handful of sizes is easy to choose from, compare and test
# (448 and 896 are the two the benchmarks measured), and the model server works in 32 px
# cells, so values between two steps would mostly land in the same cell grid anyway.
FRAME_SIDE_STEPS: Final = (448, 672, 896, 1280, 1920)
DEFAULT_FRAME_SIDE: Final = 448
MAX_FRAME_SIDE_LIMIT: Final = 1920
MIN_FRAME_SIDE_LIMIT: Final = 224

FrameSideNote = Literal["capped_by_operator", "source_smaller", "beyond_model_input"]

# Image tokens of the two fast servers at the node's default profile (docs/models.md).
STANDARD_IMAGE_TOKENS: Final = 256
HIGH_DETAIL_IMAGE_TOKENS: Final = 512
_CELL: Final = 32  # patch 16 x spatial merge 2
_PIXELS_PER_TOKEN: Final = _CELL * _CELL


@dataclass(frozen=True, slots=True)
class FrameSide:
    """What a stream's frame-size choice comes to on this install."""

    side: int  # the longest side the source scales to (never above the source's own size)
    requested: int | None  # the stream's own choice (None: the install default)
    notes: tuple[FrameSideNote, ...] = ()


def is_step(value: int) -> bool:
    return value in FRAME_SIDE_STEPS


def resolve_side(requested: int | None, *, default: int, limit: int) -> FrameSide:
    """The stream's choice (or the install default) held to the operator's cap."""
    wanted = default if requested is None else requested
    if wanted > limit:
        return FrameSide(limit, requested, ("capped_by_operator",))
    return FrameSide(wanted, requested)


def side_in_effect(configured: int, seen: tuple[int, int] | None) -> int:
    """The longest side of what the models get: the configured side, or the camera's own size
    when that is smaller (sources never scale up)."""
    if seen is None:
        return configured
    return min(configured, max(seen))


def _round_half_even(x: float) -> int:
    return round(x)  # Python's round() is half-to-even, like the server's nearbyint


def model_input(width: int, height: int, tokens: int) -> tuple[int, int, int]:
    """(width, height, image tokens) the model server turns a `width` x `height` frame into when
    it is started with the same minimum and maximum image tokens."""
    if width < 1 or height < 1 or tokens < 1:
        raise ValueError("width, height and tokens must be positive")
    budget = tokens * _PIXELS_PER_TOKEN
    h_bar = _round_half_even(height / _CELL) * _CELL
    w_bar = _round_half_even(width / _CELL) * _CELL
    if h_bar * w_bar > budget:
        beta = math.sqrt(height * width / budget)
        h_bar = math.floor(height / beta / _CELL) * _CELL
        w_bar = math.floor(width / beta / _CELL) * _CELL
    elif h_bar * w_bar < budget:
        beta = math.sqrt(budget / (height * width))
        h_bar = math.ceil(height * beta / _CELL) * _CELL
        w_bar = math.ceil(width * beta / _CELL) * _CELL
    w_bar, h_bar = max(_CELL, w_bar), max(_CELL, h_bar)
    return w_bar, h_bar, (w_bar // _CELL) * (h_bar // _CELL)


def reference_frame(side: int) -> tuple[int, int]:
    """A 16:9 frame whose long side is `side`: the widest common shape, which gets the most
    pixels through a token budget."""
    return side, max(1, round(side * 9 / 16))


def exceeds_model_input(width: int, height: int, tokens: int) -> bool:
    """True when the server must throw away more than half of the frame's pixels."""
    w, h, _ = model_input(width, height, tokens)
    return width * height > 2 * w * h
