"""Heatmap maths, prompts, per-model profiles and the wire codecs (no model, no I/O)."""

from __future__ import annotations

import base64
import io
import re
import zlib
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import torch
from PIL import Image, UnidentifiedImageError

# The 9-template ensemble from the TIPSv2 zero-shot segmentation demo ("tcl" in the
# Phase 0 report): embeddings of all templates averaged, then L2-normalised.
TEMPLATES: dict[str, tuple[str, ...]] = {
    "plain": ("{}",),
    "photo": ("a photo of a {}.",),
    "ensemble": (
        "itap of a {}.",
        "a bad photo of a {}.",
        "a origami {}.",
        "a photo of the large {}.",
        "a {} in a video game.",
        "art of the {}.",
        "a photo of the small {}.",
        "a photo of many {}.",
        "a photo of {}s.",
    ),
}
HEATMAP_TEMPLATES = "ensemble"

# The 12-word "stuff" set: best pointing accuracy in Phase 0 for both model sizes.
DEFAULT_NEGATIVES: tuple[str, ...] = (
    "background",
    "wall",
    "floor",
    "ground",
    "sky",
    "ceiling",
    "road",
    "grass",
    "tree",
    "building",
    "table",
    "water",
)


@dataclass(frozen=True, slots=True)
class ModelProfile:
    """Per-model defaults. ``dark_threshold``: the highest target probability seen on
    frames without the target (50 COCO frames, Phase 0 section 8)."""

    dark_threshold: float


PROFILES: dict[str, ModelProfile] = {
    "google/tipsv2-b14": ModelProfile(dark_threshold=0.99),
    "google/tipsv2-l14": ModelProfile(dark_threshold=0.94),
}
FALLBACK_PROFILE = ModelProfile(dark_threshold=0.99)


def profile_for(model_id: str) -> ModelProfile:
    return PROFILES.get(model_id, FALLBACK_PROFILE)


_SPACES = re.compile(r"\s+")


def normalise_phrase(text: str) -> str:
    """The cache key of a phrase. TIPSv2's tokenizer lower-cases, so this is lossless."""
    return _SPACES.sub(" ", text).strip().lower()


def filter_negatives(negatives: Sequence[str], target: str) -> list[str]:
    """Drop negatives that share a word with the target (they would suppress it)."""
    words = set(normalise_phrase(target).split())
    out: list[str] = []
    for neg in negatives:
        n = normalise_phrase(neg)
        if n and not (set(n.split()) & words) and n not in out:
            out.append(n)
    return out


def prompts_for(phrase: str, templates: str) -> list[str]:
    return [t.format(phrase) for t in TEMPLATES[templates]]


@dataclass(frozen=True, slots=True)
class TargetGrid:
    """One target's heatmap. ``grid`` is row-major (grid x grid) in [0, 1]."""

    grid: np.ndarray
    raw_max: float
    dark: bool
    dark_threshold: float | None


def target_grid(
    patches: torch.Tensor,
    target: torch.Tensor,
    negatives: torch.Tensor,
    *,
    temperature: float,
    grid: int,
    dark_threshold: float,
) -> TargetGrid:
    """Heatmap of one target on one frame.

    ``patches`` (N, D) and the text vectors are L2-normalised. With negatives, each
    patch's value is the softmax probability of the target among {target, negatives}
    of cosine / temperature; ``raw_max`` is its maximum and the grid is all zero when
    ``raw_max < dark_threshold`` (dark frame). Without negatives the grid is the
    min-max normalised cosine and ``raw_max`` the highest cosine; no dark rule.
    """
    sims = patches @ torch.cat([target[None], negatives], dim=0).t()  # N x (1 + K)
    if negatives.shape[0] == 0:
        cos = sims[:, 0]
        lo, hi = float(cos.min()), float(cos.max())
        values = (cos - lo) / (hi - lo) if hi > lo else torch.zeros_like(cos)
        arr = values.reshape(grid, grid).cpu().numpy().astype(np.float32)
        return TargetGrid(grid=arr, raw_max=hi, dark=False, dark_threshold=None)
    prob = (sims / temperature).softmax(dim=1)[:, 0]
    raw_max = float(prob.max())
    dark = raw_max < dark_threshold
    arr = prob.reshape(grid, grid).cpu().numpy().astype(np.float32)
    if dark:
        arr = np.zeros_like(arr)
    return TargetGrid(grid=arr, raw_max=raw_max, dark=dark, dark_threshold=dark_threshold)


# --- wire codecs -------------------------------------------------------------------

GRID_ENCODING = "u8-zlib-base64"
VECTOR_ENCODING = "f32le-base64"


def encode_grid(grid: np.ndarray) -> str:
    """[0, 1] floats -> uint8 (round(v * 255)), row-major, zlib, base64."""
    u8 = np.clip(np.rint(np.asarray(grid, dtype=np.float64) * 255.0), 0, 255).astype(np.uint8)
    return base64.b64encode(zlib.compress(u8.tobytes(), 6)).decode("ascii")


def decode_grid(data: str, w: int, h: int) -> np.ndarray:
    """Inverse of ``encode_grid``: (h, w) uint8."""
    raw = zlib.decompress(base64.b64decode(data))
    if len(raw) != w * h:
        raise ValueError(f"grid holds {len(raw)} values, expected {w * h}")
    return np.frombuffer(raw, dtype=np.uint8).reshape(h, w)


def encode_vector(vec: np.ndarray) -> str:
    return base64.b64encode(np.asarray(vec, dtype="<f4").tobytes()).decode("ascii")


def decode_vector(data: str) -> np.ndarray:
    return np.frombuffer(base64.b64decode(data), dtype="<f4")


# --- frames ------------------------------------------------------------------------

MAX_SIDE = 8192
MAX_PIXELS = 36_000_000  # 8K UHD is 33 MP; 8192 x 8192 (67 MP) decodes to 200 MB from a few KB
JPEG_MAGIC = b"\xff\xd8\xff"


class InvalidImage(ValueError):
    """Not a decodable JPEG within the size limits."""


def decode_rgb(data: bytes) -> Image.Image:
    """JPEG bytes -> RGB PIL image, with the heatmap route's checks."""
    if not data.startswith(JPEG_MAGIC):
        raise InvalidImage("not a JPEG (missing the JPEG signature)")
    try:
        with Image.open(io.BytesIO(data)) as img:
            if img.format != "JPEG":
                raise InvalidImage("not a JPEG")
            w, h = img.size
            if not (1 <= w <= MAX_SIDE and 1 <= h <= MAX_SIDE) or w * h > MAX_PIXELS:
                raise InvalidImage(
                    f"image is {w}x{h}; each side must be 1..{MAX_SIDE} px and the picture at most "
                    f"{MAX_PIXELS // 1_000_000} megapixels"
                )
            return img.convert("RGB")
    except InvalidImage:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise InvalidImage(f"cannot decode the JPEG: {exc}") from exc


def to_pixels(img: Image.Image, size: int) -> torch.Tensor:
    """(1, 3, size, size) float32 in [0, 1], bilinear, as the heatmap route does."""
    rgb = img.resize((size, size), Image.Resampling.BILINEAR)
    arr = np.asarray(rgb, dtype=np.float32) / 255.0
    return torch.from_numpy(arr).permute(2, 0, 1).unsqueeze(0).contiguous()


def jpeg_to_pixels(data: bytes, size: int) -> torch.Tensor:
    """JPEG bytes -> (1, 3, size, size) float32 in [0, 1] (bilinear resize, no normalising)."""
    return to_pixels(decode_rgb(data), size)
