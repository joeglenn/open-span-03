from __future__ import annotations

import os
import sys
import types
from typing import Any, ClassVar

import numpy as np
import pytest

from openspan03_perception.detector import DetectorUnavailable, PreparedFrame
from openspan03_perception.detectors import yoloe
from tests.conftest import make_jpeg


def test_not_installed_in_this_environment():
    # The repo never depends on ultralytics (AGPL-3.0): the test image has no copy of it.
    assert yoloe.installed() is False
    with pytest.raises(DetectorUnavailable, match="not installed"):
        yoloe.import_yoloe()


class _T:
    def __init__(self, values: list[Any]) -> None:
        self.values = values

    def cpu(self):
        return self

    def tolist(self):
        return self.values


class FakeYOLOE:
    imported_with: ClassVar[dict[str, str]] = {}

    def __init__(self, weights: str) -> None:
        self.weights = weights
        self.classes: list[str] = []
        self.set_calls = 0

    def set_classes(self, names):
        self.classes = list(names)
        self.set_calls += 1

    def predict(self, images, **kw):
        out = []
        for img in images:
            w, h = img.size
            boxes = types.SimpleNamespace(
                xyxy=_T([[0, 0, w / 2, h / 2], [w / 2, h / 2, w, h]]),
                conf=_T([0.9, 0.4]),
                cls=_T([0, 1]),
            )
            out.append(types.SimpleNamespace(boxes=boxes))
        return out


@pytest.fixture
def fake_ultralytics(monkeypatch):
    module = types.ModuleType("ultralytics")

    def yoloe_class() -> type[FakeYOLOE]:
        FakeYOLOE.imported_with = {
            "YOLO_AUTOINSTALL": os.environ.get("YOLO_AUTOINSTALL", ""),
            "YOLO_OFFLINE": os.environ.get("YOLO_OFFLINE", ""),
        }
        return FakeYOLOE

    module.__getattr__ = lambda name: yoloe_class() if name == "YOLOE" else None  # type: ignore[method-assign]
    monkeypatch.setitem(sys.modules, "ultralytics", module)
    monkeypatch.setattr(yoloe, "installed", lambda: True)
    monkeypatch.delenv("YOLO_AUTOINSTALL", raising=False)
    return module


def test_import_turns_auto_install_and_downloads_off(fake_ultralytics):
    assert yoloe.import_yoloe() is FakeYOLOE
    assert FakeYOLOE.imported_with == {"YOLO_AUTOINSTALL": "False", "YOLO_OFFLINE": "True"}


def test_load_needs_the_weights_file(fake_ultralytics, tmp_path):
    with pytest.raises(DetectorUnavailable, match="not found"):
        yoloe.YoloeDetector.load(tmp_path / "missing.pt", "cpu")
    weights = tmp_path / "yoloe-26l-seg.pt"
    weights.write_bytes(b"x")
    det = yoloe.YoloeDetector.load(weights, "cpu")
    assert det.model.weights == str(weights)
    info = yoloe.default_info(weights, "cpu")
    assert (info.id, info.model_id, info.input_size) == ("yoloe", "yoloe-26l-seg.pt", 640)
    assert "AGPL" in info.licence


def test_detect_maps_classes_to_phrase_rows_and_caches_the_vocabulary():
    model = FakeYOLOE("w")
    det = yoloe.YoloeDetector(model, device="cpu")
    frame = yoloe.prepare(make_jpeg(1, size=(200, 100)))
    assert isinstance(frame, PreparedFrame)
    assert (frame.width, frame.height) == (200, 100)
    (out,) = det.detect([frame], [["dog", "cat"]])
    assert model.classes == ["cat", "dog"]  # sorted vocabulary: class 0 = cat, 1 = dog
    np.testing.assert_allclose(out.boxes, [[0, 0, 0.5, 0.5], [0.5, 0.5, 1, 1]])
    np.testing.assert_allclose(out.scores, [[0.0, 0.4], [0.9, 0.0]])  # rows: dog, cat
    det.detect([frame, frame], [["cat"], ["dog"]])
    assert model.set_calls == 1  # same union of phrases: no re-embedding
    det.detect([frame], [["bird"]])
    assert model.set_calls == 2
    det.close()
    assert det.model is None
