"""Picture work: decode, draw the optional overlay, downscale, re-encode. Runs in a worker thread.

Pillow releases the GIL while it decodes and resizes, and the work still stays off the event
loop (the server runs it on its own small named pool, see `Service`).
"""

from __future__ import annotations

import io
import zlib
from dataclasses import dataclass

from PIL import Image, ImageDraw, UnidentifiedImageError

from openspan03_mcp.errors import OpenSpan03Error

MAX_INPUT_PIXELS = 60_000_000  # refuse picture bombs before decoding
MAX_JPEG_BYTES = 900_000
Image.MAX_IMAGE_PIXELS = MAX_INPUT_PIXELS


@dataclass(frozen=True)
class Prepared:
    jpeg: bytes
    width: int
    height: int
    original_width: int
    original_height: int


def prepare(
    data: bytes,
    max_px: int,
    boxes: list[list[float]] | None = None,
    grid: tuple[int, int, bytes] | None = None,
) -> Prepared:
    """A JPEG whose longer side is at most `max_px`, with boxes (fractions x0,y0,x1,y1) and a
    heatmap (w, h, zlib-compressed uint8 grid) drawn when given."""
    try:
        with Image.open(io.BytesIO(data)) as opened:
            if opened.width * opened.height > MAX_INPUT_PIXELS:
                raise OSError("picture too large")
            opened.load()
            image = opened.convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise OpenSpan03Error(
            "The server sent something that is not a readable picture.", code="frame.bad"
        ) from None
    original = image.size
    if grid is not None:
        image = _heat(image, grid)
    if boxes:
        _draw_boxes(image, boxes)
    scale = max_px / max(image.size)
    if scale < 1.0:
        image = image.resize(
            (max(1, round(image.width * scale)), max(1, round(image.height * scale))),
            Image.Resampling.LANCZOS,
        )
    jpeg = _encode(image, 82)
    if len(jpeg) > MAX_JPEG_BYTES:
        jpeg = _encode(image, 60)
    return Prepared(jpeg, image.width, image.height, original[0], original[1])


def _encode(image: Image.Image, quality: int) -> bytes:
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=quality, optimize=True)
    return out.getvalue()


def _draw_boxes(image: Image.Image, boxes: list[list[float]]) -> None:
    draw = ImageDraw.Draw(image)
    w, h = image.size
    width = max(2, round(max(w, h) / 300))
    for box in boxes[:50]:
        if len(box) != 4:
            continue
        x0, y0, x1, y1 = (min(max(float(v), 0.0), 1.0) for v in box)
        draw.rectangle((x0 * w, y0 * h, x1 * w, y1 * h), outline=(255, 40, 40), width=width)


def _heat(image: Image.Image, grid: tuple[int, int, bytes]) -> Image.Image:
    gw, gh, packed = grid
    if not (0 < gw <= 512 and 0 < gh <= 512):
        return image
    try:
        raw = zlib.decompressobj().decompress(packed, gw * gh)
    except zlib.error:
        return image
    if len(raw) != gw * gh:
        return image
    heat = Image.frombytes("L", (gw, gh), raw).resize(image.size, Image.Resampling.BILINEAR)
    red = Image.new("RGB", image.size, (255, 30, 30))
    mask = heat.point(lambda v: int(v * 0.55))
    return Image.composite(red, image, mask)
