"""Change gate (plan 2.3 step 1): has the picture changed enough to ask the model again?

Two cheap measures on a grey thumbnail, both against the last EVALUATED frame (not the
previous frame, so a slow drift adds up until it fires):

- MAD: mean absolute difference of the thumbnails, in grey levels (0-255);
- dHash: a 64-bit difference hash (is each pixel of a 9x8 thumbnail brighter than its
  right neighbour by more than a small dead band?) compared by Hamming distance. The
  dead band keeps flat areas from flipping bits on sensor noise.

The frame counts as changed when either measure reaches its threshold.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np
import numpy.typing as npt

GrayImage = npt.NDArray[np.float32]
# Any grey (H, W) or BGR (H, W, 3) image of uint8 or float pixels, as OpenCV returns them.
Image = npt.NDArray[Any]
_HASH_W, _HASH_H = 9, 8


@dataclass(frozen=True, slots=True)
class ChangeConfig:
    mad_threshold: float = 2.0  # grey levels, mean over the thumbnail
    hash_threshold: int = 8  # differing dHash bits out of 64
    thumb_size: int = 32  # the thumbnail is thumb_size x thumb_size
    hash_dead_band: float = 2.0  # grey levels
    # Whole-frame brightness steps up to this many grey levels are not a scene change (auto
    # exposure of a night camera moved the mean by 4 to 6, up to 6.8, on a still scene).
    exposure_band: float = 8.0

    def __post_init__(self) -> None:
        if self.mad_threshold < 0 or self.hash_dead_band < 0 or self.exposure_band < 0:
            raise ValueError("mad_threshold, hash_dead_band and exposure_band must not be negative")
        if not 0 <= self.hash_threshold <= 64:
            raise ValueError("hash_threshold must be between 0 and 64")
        if self.thumb_size < _HASH_W:
            raise ValueError(f"thumb_size must be at least {_HASH_W}")


@dataclass(frozen=True, slots=True)
class ChangeResult:
    changed: bool
    mad: float  # grey levels; inf for the first frame
    hamming: int  # 64 for the first frame
    # The scene measure (memory notes): `mad` with a whole-frame brightness shift taken out (the
    # mean-removed MAD, plus whatever part of the shift exceeds `exposure_band`). None: not known.
    mad_scene: float | None = None


def thumbnail(image: Image, size: int) -> GrayImage:
    """Grey size x size thumbnail (area average) of a grey or BGR image."""
    grey: Image
    if image.ndim == 3 and image.shape[2] == 3:
        grey = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    elif image.ndim == 2:
        grey = image
    else:
        raise ValueError("image must be grey (H, W) or BGR (H, W, 3)")
    small = cv2.resize(grey, (size, size), interpolation=cv2.INTER_AREA)
    return small.astype(np.float32)


def _hash_bits(thumb: GrayImage, dead_band: float) -> npt.NDArray[np.bool_]:
    tiny = cv2.resize(thumb, (_HASH_W, _HASH_H), interpolation=cv2.INTER_AREA)
    return np.asarray(tiny[:, :-1] > tiny[:, 1:] + dead_band).ravel()


def dhash(image: Image, dead_band: float = 2.0) -> int:
    """64-bit difference hash of an image."""
    bits = _hash_bits(thumbnail(image, 32), dead_band)
    return int("".join("1" if b else "0" for b in bits), 2)


def decode_gray(jpeg: bytes, *, reduce: int = 2) -> npt.NDArray[np.uint8]:
    """Decode a JPEG straight to grey at 1/reduce size (1, 2, 4 or 8): fast enough per beat."""
    flags = {
        1: cv2.IMREAD_GRAYSCALE,
        2: cv2.IMREAD_REDUCED_GRAYSCALE_2,
        4: cv2.IMREAD_REDUCED_GRAYSCALE_4,
        8: cv2.IMREAD_REDUCED_GRAYSCALE_8,
    }[reduce]
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), flags)
    if image is None:
        raise ValueError("not a decodable JPEG")
    return np.asarray(image, dtype=np.uint8)


@dataclass(slots=True)
class _Ref:
    thumb: GrayImage
    bits: npt.NDArray[np.bool_]


@dataclass(slots=True)
class ChangeGate:
    config: ChangeConfig = field(default_factory=ChangeConfig)
    _ref: _Ref | None = None

    def _summarise(self, image: Image) -> _Ref:
        thumb = thumbnail(image, self.config.thumb_size)
        return _Ref(thumb, _hash_bits(thumb, self.config.hash_dead_band))

    def _diff(self, a: _Ref, b: _Ref) -> ChangeResult:
        delta = b.thumb - a.thumb
        mad = float(np.mean(np.abs(delta)))
        shift = float(np.mean(delta))
        flat = float(np.mean(np.abs(delta - shift)))
        hamming = int(np.count_nonzero(a.bits != b.bits))
        changed = mad >= self.config.mad_threshold or hamming >= self.config.hash_threshold
        mad_scene = flat + max(0.0, abs(shift) - self.config.exposure_band)
        return ChangeResult(changed=changed, mad=mad, hamming=hamming, mad_scene=mad_scene)

    def compare(self, image: Image) -> ChangeResult:
        """Compare with the last evaluated frame; the first frame is always changed."""
        if self._ref is None:
            return ChangeResult(changed=True, mad=float("inf"), hamming=64, mad_scene=float("inf"))
        return self._diff(self._ref, self._summarise(image))

    def mark_evaluated(self, image: Image) -> None:
        """This frame was sent to the model: later frames are compared with it."""
        self._ref = self._summarise(image)

    def observe(self, image: Image) -> ChangeResult:
        """compare(), and mark the frame evaluated when it changed."""
        current = self._summarise(image)
        if self._ref is None:
            self._ref = current
            return ChangeResult(changed=True, mad=float("inf"), hamming=64, mad_scene=float("inf"))
        result = self._diff(self._ref, current)
        if result.changed:
            self._ref = current
        return result

    def reset(self) -> None:
        self._ref = None

    @staticmethod
    def pair(a: Image, b: Image, config: ChangeConfig | None = None) -> ChangeResult:
        """Compare two frames directly with a throwaway gate."""
        gate = ChangeGate(config or ChangeConfig())
        gate.mark_evaluated(a)
        return gate.compare(b)
