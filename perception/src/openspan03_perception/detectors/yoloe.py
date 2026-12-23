"""YOLOE open-vocabulary detector through the ``ultralytics`` package (optional).

``ultralytics`` is AGPL-3.0 and is NOT a dependency of this repo: nothing is vendored
and nothing is installed automatically. Install it yourself into the service's Python
(or a separate directory on PYTHONPATH) to use ``--detector yoloe``; see
docs/perception.md. Without it the service reports the detector as not installed.

``YOLO_AUTOINSTALL=False`` and ``YOLO_OFFLINE=True`` are set before the import: by
default ultralytics pip-installs missing requirements into the running environment and
downloads assets, which a service must never do.

Measured (Phase 0 round 2): YOLOE-26l-seg at 640 px, small-object point hit 0.62, p50
38 ms (shared GPU, upper bound). A new phrase set costs a class re-embedding (about
10 s measured with the 80 COCO names): the vocabulary is cached and only changed when
the union of the batch's phrases is new.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

from openspan03_perception.detector import DetectorInfo, DetectorUnavailable, PreparedFrame, RawDetections
from openspan03_perception.heatmap import decode_rgb
from openspan03_perception.service import LRU

PACKAGE = "ultralytics"
LICENCE = "AGPL-3.0 (ultralytics code and YOLOE weights; installed separately)"
BOX_THRESHOLD = 0.1
COUNT_THRESHOLD = 0.1  # phase 0: best count threshold for YOLOE-26l on half A
INPUT_SIZE = 640


def installed() -> bool:
    """True when the optional package can be imported (checked without importing it)."""
    return importlib.util.find_spec(PACKAGE) is not None


def safe_environment() -> None:
    os.environ["YOLO_AUTOINSTALL"] = "False"
    os.environ["YOLO_OFFLINE"] = "True"


def import_yoloe() -> Any:
    """The ``ultralytics.YOLOE`` class, or DetectorUnavailable when not installed."""
    if not installed():
        raise DetectorUnavailable(
            "the yoloe detector needs the optional 'ultralytics' package (AGPL-3.0), which is "
            "not installed; see docs/perception.md"
        )
    safe_environment()
    module = importlib.import_module(PACKAGE)
    return module.YOLOE


def default_info(weights: Path, device: str, dtype: str = "float32") -> DetectorInfo:
    return DetectorInfo(
        id="yoloe",
        model_id=weights.name,
        revision="",
        device=device,
        dtype=dtype,
        input_size=INPUT_SIZE,
        box_threshold=BOX_THRESHOLD,
        count_threshold=COUNT_THRESHOLD,
        licence=LICENCE,
    )


def prepare(jpeg: bytes) -> PreparedFrame:
    """JPEG -> RGB image (ultralytics resizes and pads itself)."""
    img = decode_rgb(jpeg)
    w, h = img.size
    return PreparedFrame(width=w, height=h, data=img)


class YoloeDetector:
    def __init__(self, model: Any, *, device: str, imgsz: int = INPUT_SIZE) -> None:
        self.model = model
        self.device = device
        self.imgsz = imgsz
        self.vocabulary: tuple[str, ...] = ()
        self.text_cache: LRU[str, Any] = LRU(0)  # the vocabulary is the cache
        self.vocabulary_changes = 0

    @classmethod
    def load(cls, weights: Path, device: str, *, imgsz: int = INPUT_SIZE) -> YoloeDetector:
        if not weights.is_file():
            raise DetectorUnavailable(f"YOLOE weights not found: {weights}")
        yoloe = import_yoloe()
        return cls(yoloe(str(weights)), device=device, imgsz=imgsz)

    def _set_vocabulary(self, phrases: Sequence[str]) -> None:
        wanted = tuple(sorted(set(phrases)))
        if wanted and wanted != self.vocabulary:
            self.model.set_classes(list(wanted))
            self.vocabulary = wanted
            self.vocabulary_changes += 1

    def detect(
        self, frames: Sequence[PreparedFrame], phrases: Sequence[Sequence[str]]
    ) -> list[RawDetections]:
        self._set_vocabulary([p for ps in phrases for p in ps])
        index = {name: i for i, name in enumerate(self.vocabulary)}
        out: list[RawDetections] = []
        results = self.model.predict(
            [f.data for f in frames],
            imgsz=self.imgsz,
            conf=0.01,
            device=self.device,
            verbose=False,
            max_det=300,
        )
        for frame, ps, r in zip(frames, phrases, results, strict=True):
            xyxy = np.asarray(r.boxes.xyxy.cpu().tolist(), dtype=np.float32).reshape(-1, 4)
            conf = np.asarray(r.boxes.conf.cpu().tolist(), dtype=np.float32).reshape(-1)
            cls = np.asarray(r.boxes.cls.cpu().tolist(), dtype=np.int64).reshape(-1)
            boxes = xyxy / np.array([frame.width, frame.height, frame.width, frame.height], np.float32)
            scores = np.zeros((len(ps), len(conf)), dtype=np.float32)
            for q, phrase in enumerate(ps):
                scores[q] = np.where(cls == index.get(phrase, -1), conf, 0.0)
            out.append(RawDetections(boxes=np.clip(boxes, 0.0, 1.0), scores=scores))
        return out

    def close(self) -> None:
        self.model = None
