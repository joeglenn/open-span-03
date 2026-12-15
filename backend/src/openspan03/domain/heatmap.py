"""Heatmap grids (plan 2.6): what to show, where the boxes are, how to send it.

Display rule (measured in docs/benchmarks/phase0-heatmap.md, section 8): when the
grid's maximum is below the model's `dark_below` threshold the frame does not contain
the target and an all-zero grid is shown; otherwise the probability grid itself,
rescaled above an optional floor. Plain min-max normalisation is not used: it lights
every frame, including frames without the target.
"""

from __future__ import annotations

import base64
import binascii
import struct
import zlib
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt

Grid = npt.NDArray[np.float32]
BoxXYXY = tuple[float, float, float, float]  # x0, y0, x1, y1 as fractions of the frame

_CODEC_VERSION = 1
_HEADER = struct.Struct(">BHH")  # version, height, width
_NEIGHBOURS = tuple((dy, dx) for dy in (-1, 0, 1) for dx in (-1, 0, 1) if (dy, dx) != (0, 0))


def _as_grid(grid: npt.NDArray[Any]) -> Grid:
    arr = np.asarray(grid, dtype=np.float32)
    if arr.ndim != 2:
        raise ValueError("grid must be 2-D (rows, columns)")
    return arr


def display_grid(probs: npt.NDArray[Any], *, dark_below: float, floor: float = 0.0) -> Grid:
    """The grid to show: all zero when the target is absent, else probabilities above `floor`."""
    grid = _as_grid(probs)
    if not 0.0 <= floor < 1.0:
        raise ValueError("floor must be in [0, 1)")
    if grid.size == 0 or float(grid.max()) < dark_below:
        return np.zeros_like(grid)
    shown: Grid = np.clip((grid - floor) / (1.0 - floor), 0.0, 1.0).astype(np.float32)
    return shown


@dataclass(frozen=True, slots=True)
class GridBox:
    box: BoxXYXY
    score: float  # highest grid value inside the component
    area: int  # cells above the threshold


def grid_boxes(
    grid: npt.NDArray[Any], *, threshold: float, min_area: int = 1, max_boxes: int = 5
) -> list[GridBox]:
    """Boxes around the 8-connected components of cells >= threshold, best score first."""
    values = _as_grid(grid)
    rows, cols = values.shape
    above = values >= threshold
    seen = np.zeros_like(above)
    boxes: list[GridBox] = []
    for start_y, start_x in zip(*np.nonzero(above), strict=True):
        if seen[start_y, start_x]:
            continue
        seen[start_y, start_x] = True
        stack = [(int(start_y), int(start_x))]
        cells: list[tuple[int, int]] = []
        while stack:
            y, x = stack.pop()
            cells.append((y, x))
            for dy, dx in _NEIGHBOURS:
                ny, nx = y + dy, x + dx
                if 0 <= ny < rows and 0 <= nx < cols and above[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    stack.append((ny, nx))
        if len(cells) < min_area:
            continue
        ys = [c[0] for c in cells]
        xs = [c[1] for c in cells]
        box = (min(xs) / cols, min(ys) / rows, (max(xs) + 1) / cols, (max(ys) + 1) / rows)
        score = float(max(values[c] for c in cells))
        boxes.append(GridBox(box=box, score=score, area=len(cells)))
    boxes.sort(key=lambda b: b.score, reverse=True)
    return boxes[:max_boxes]


def encode_grid(grid: npt.NDArray[Any]) -> str:
    """uint8 + zlib + base64, with the shape in a small header (a 32x32 grid: about 1 KB)."""
    values = _as_grid(grid)
    rows, cols = values.shape
    quantised = np.rint(np.clip(values, 0.0, 1.0) * 255.0).astype(np.uint8)
    payload = _HEADER.pack(_CODEC_VERSION, rows, cols) + quantised.tobytes()
    return base64.b64encode(zlib.compress(payload, 9)).decode("ascii")


def decode_grid(data: str) -> Grid:
    try:
        payload = zlib.decompress(base64.b64decode(data, validate=True))
        version, rows, cols = _HEADER.unpack_from(payload)
    except (binascii.Error, zlib.error, struct.error, ValueError) as exc:
        raise ValueError("invalid grid encoding") from exc
    body = payload[_HEADER.size :]
    if version != _CODEC_VERSION or len(body) != rows * cols:
        raise ValueError("invalid grid encoding")
    grid: Grid = (np.frombuffer(body, np.uint8).reshape(rows, cols) / 255.0).astype(np.float32)
    return grid


def iou(a: BoxXYXY, b: BoxXYXY) -> float:
    """Intersection over union of two boxes; 0 when either is empty."""
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def merge_boxes(boxes: Iterable[GridBox], *, iou_threshold: float) -> list[GridBox]:
    """Greedy merge, best score first: a box overlapping a kept one by >= iou_threshold joins it
    (union box, best score, summed area). Used to merge heatmap and VLM grounding boxes."""
    kept: list[GridBox] = []
    for box in sorted(boxes, key=lambda b: b.score, reverse=True):
        for i, other in enumerate(kept):
            if iou(box.box, other.box) >= iou_threshold:
                union = (
                    min(box.box[0], other.box[0]),
                    min(box.box[1], other.box[1]),
                    max(box.box[2], other.box[2]),
                    max(box.box[3], other.box[3]),
                )
                kept[i] = GridBox(box=union, score=max(box.score, other.score), area=box.area + other.area)
                break
        else:
            kept.append(box)
    return kept


def beat_grid(grid: npt.NDArray[Any]) -> str:
    """The beat / REST wire form: [0, 1] -> uint8 (round(v * 255)), row-major, zlib, base64
    (no header: `w` and `h` travel next to it)."""
    u8 = np.rint(np.clip(_as_grid(grid), 0.0, 1.0) * 255.0).astype(np.uint8)
    return base64.b64encode(zlib.compress(u8.tobytes(), 6)).decode("ascii")


def component_boxes(grid: npt.NDArray[Any], *, relative: float = 0.5, max_boxes: int = 3) -> list[GridBox]:
    """Boxes around the hot components of a probability grid: cells at or above
    `relative` of the way from the grid's minimum to its maximum (Phase 0's box rule).
    An all-equal grid (a dark frame is all zero) has no box."""
    values = _as_grid(grid)
    if values.size == 0:
        return []
    lo, hi = float(values.min()), float(values.max())
    if hi <= lo or hi <= 0.0:
        return []
    norm = (values - lo) / (hi - lo)
    return grid_boxes(norm, threshold=relative, max_boxes=max_boxes)
