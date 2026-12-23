"""Crop-and-zoom for the heatmap route (Phase 0 round 2: adopted for small targets).

A second 448 px pass on a square crop of side ``min(W, H) / zoom`` centred on the first
pass's peak (clamped to the frame). Measured on 100 small COCO targets with TIPSv2-B/14:
point hit 0.32 -> 0.44 at about 1.9x the time (36 ms p50, shared GPU).

Merged grid: ``grid * zoom`` cells a side over the whole frame. Outside the crop the
first pass is repeated ``zoom`` times along each axis; inside the crop each cell takes
the zoomed pass, sampled at the cell centre. (A maximum of both passes inside the crop
was tried first: on 100 small COCO targets it kept the first pass's wrong peak too often,
point hit 0.34 against 0.33 without zoom. Large objects keep their first-pass extent
outside the crop, which is what the benchmark's crop cut off.)
"""

from __future__ import annotations

import math

import numpy as np
import numpy.typing as npt

Grid = npt.NDArray[np.float32]
MAX_ZOOM = 4


def peak(grid: npt.NDArray[np.floating]) -> tuple[float, float]:
    """Centre of the highest cell as fractions (x, y) of the frame (first one on ties)."""
    g = np.asarray(grid)
    r, c = np.unravel_index(int(np.argmax(g)), g.shape)
    return ((c + 0.5) / g.shape[1], (r + 0.5) / g.shape[0])


def crop_box(width: int, height: int, fx: float, fy: float, zoom: float) -> tuple[int, int, int, int]:
    """Square crop (x0, y0, x1, y1) in pixels, side min(W, H) / zoom, centred on (fx, fy)
    as fractions of the frame, shifted to stay inside it."""
    if zoom < 1:
        raise ValueError("zoom must be >= 1")
    side = min(width, height) / zoom
    x0 = min(max(fx * width - side / 2, 0.0), width - side)
    y0 = min(max(fy * height - side / 2, 0.0), height - side)
    x0r, y0r = round(x0), round(y0)
    s = max(1, round(side))
    return (x0r, y0r, min(width, x0r + s), min(height, y0r + s))


def merge(base: Grid, zoomed: Grid, crop: tuple[float, float, float, float], factor: int) -> Grid:
    """The zoomed grid pasted into the base grid on a ``factor`` times finer grid.

    ``crop`` is (x0, y0, x1, y1) as fractions of the frame.
    """
    if factor < 1:
        raise ValueError("factor must be >= 1")
    b = np.asarray(base, dtype=np.float32)
    z = np.asarray(zoomed, dtype=np.float32)
    out = np.repeat(np.repeat(b, factor, axis=0), factor, axis=1)
    rows, cols = out.shape
    x0, y0, x1, y1 = crop
    zr, zc = z.shape
    for r in range(rows):
        cy = (r + 0.5) / rows
        if not y0 <= cy < y1:
            continue
        zy = min(zr - 1, math.floor((cy - y0) / (y1 - y0) * zr))
        for c in range(cols):
            cx = (c + 0.5) / cols
            if not x0 <= cx < x1:
                continue
            zx = min(zc - 1, math.floor((cx - x0) / (x1 - x0) * zc))
            out[r, c] = z[zy, zx]
    merged: Grid = out
    return merged
