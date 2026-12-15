from __future__ import annotations

import json
import logging
from typing import Any

import pytest

import openspan03_perception.__main__ as cli
from openspan03_perception.app import SERVICE_KEY
from openspan03_perception.encoder import TipsEncoder
from tests.pins import pin_snapshot
from tests.tiny_tips import CountingEncoder

REV = "a" * 40


def _snapshot(tmp_path, marker: bool = True):
    model = tmp_path / "model"
    model.mkdir(exist_ok=True)
    (model / "config.json").write_text(json.dumps({"vision_config": {"image_size": 448, "patch_size": 14}}))
    if marker:
        pin_snapshot(model, "google/tipsv2-l14", REV)
    key = tmp_path / "key"
    key.write_text("k3y\n")
    key.chmod(0o600)
    return model, key


def test_defaults():
    args = cli.parse_args(["--key-file", "k", "--model-dir", "m"])
    assert (args.port, args.device, args.dtype, args.idle_unload_seconds) == (8103, "auto", "auto", 300.0)


def test_bad_dark_threshold_is_a_usage_error():
    with pytest.raises(SystemExit):
        cli.parse_args(["--key-file", "k", "--model-dir", "m", "--dark-threshold", "3"])


def test_refuses_a_snapshot_that_is_not_pinned(tmp_path, caplog):
    model, key = _snapshot(tmp_path, marker=False)
    with caplog.at_level(logging.ERROR):
        assert cli.main(["--key-file", str(key), "--model-dir", str(model)]) == 2
    assert "not one of the pinned snapshots" in caplog.text


def test_refuses_an_empty_or_missing_key(tmp_path):
    model, key = _snapshot(tmp_path)
    key.write_text("  \n")
    assert cli.main(["--key-file", str(key), "--model-dir", str(model)]) == 2
    assert cli.main(["--key-file", str(tmp_path / "nokey"), "--model-dir", str(model)]) == 2


def test_warns_on_a_readable_key_file(tmp_path, caplog):
    _, key = _snapshot(tmp_path)
    key.chmod(0o644)
    with caplog.at_level(logging.WARNING):
        assert cli.read_key(str(key)) == "k3y"
    assert "chmod 600" in caplog.text


def test_main_wires_the_service(tmp_path, monkeypatch, caplog):
    model, key = _snapshot(tmp_path)
    captured = {}

    def fake_run_app(app, **kwargs):
        captured["app"] = app
        captured["kwargs"] = kwargs

    monkeypatch.setattr("aiohttp.web.run_app", fake_run_app)
    monkeypatch.setattr(TipsEncoder, "load", classmethod(lambda cls, *a, **k: CountingEncoder()))
    with caplog.at_level(logging.INFO):
        rc = cli.main(
            ["--key-file", str(key), "--model-dir", str(model), "--device", "cpu", "--port", "8113", "--lazy"]
        )
    assert rc == 0
    assert captured["kwargs"]["port"] == 8113
    assert captured["kwargs"]["handler_cancellation"] is True  # abandoned requests leave the queue
    service = captured["app"][SERVICE_KEY]
    assert service.dark_threshold == 0.94  # the L/14 profile
    assert service.info.grid == 32
    assert "torch" in caplog.text
    assert REV in caplog.text
    assert "device cpu" in caplog.text


def test_detector_defaults():
    args = cli.parse_args(["--key-file", "k", "--model-dir", "m"])
    assert (args.detector, args.detector_dir, args.detector_dtype) == ("owlv2", None, "auto")


def _owl_snapshot(tmp_path, marker: bool = True):
    owl = tmp_path / "owl"
    owl.mkdir()
    (owl / "config.json").write_text("{}")
    (owl / "preprocessor_config.json").write_text(
        json.dumps({"image_processor_type": "Owlv2ImageProcessor", "size": {"height": 960, "width": 960}})
    )
    if marker:
        pin_snapshot(owl, "google/owlv2-base-patch16-ensemble", REV)
    return owl


def _detector_app(tmp_path: Any, monkeypatch: Any, extra: list[str]) -> Any:
    model, key = _snapshot(tmp_path)
    captured: dict[str, Any] = {}
    monkeypatch.setattr("aiohttp.web.run_app", lambda app, **kw: captured.update(app=app))
    monkeypatch.setattr(TipsEncoder, "load", classmethod(lambda cls, *a, **k: CountingEncoder()))
    rc = cli.main(["--key-file", str(key), "--model-dir", str(model), "--device", "cpu", "--lazy", *extra])
    assert rc == 0
    return captured["app"]


def test_owlv2_detector_is_wired_on_the_model_thread(tmp_path, monkeypatch):
    from openspan03_perception.app import DETECTOR_KEY, DETECTOR_PROBLEM_KEY

    owl = _owl_snapshot(tmp_path)
    app = _detector_app(tmp_path, monkeypatch, ["--detector-dir", str(owl)])
    det = app[DETECTOR_KEY]
    assert (det.info.id, det.info.model_id, det.info.revision) == (
        "owlv2",
        "google/owlv2-base-patch16-ensemble",
        REV,
    )
    assert (det.info.dtype, det.info.input_size) == ("float32", 960)
    assert det.executor is app[SERVICE_KEY].model_executor
    assert app[DETECTOR_PROBLEM_KEY] == ""


@pytest.mark.parametrize(
    ("extra", "problem"),
    [
        ([], "no --detector-dir"),
        (["--detector", "none"], "disabled"),
        (["--detector", "yoloe"], "not installed"),
        (["--detector-dir", "/nonexistent/owl"], "does not exist"),
    ],
)
def test_missing_detector_is_reported_not_fatal(tmp_path, monkeypatch, extra, problem):
    from openspan03_perception.app import DETECTOR_KEY, DETECTOR_PROBLEM_KEY

    app = _detector_app(tmp_path, monkeypatch, extra)
    assert app.get(DETECTOR_KEY) is None
    assert problem in app[DETECTOR_PROBLEM_KEY]


def test_unpinned_detector_snapshot_is_refused(tmp_path, monkeypatch):
    from openspan03_perception.app import DETECTOR_KEY, DETECTOR_PROBLEM_KEY

    owl = _owl_snapshot(tmp_path, marker=False)
    app = _detector_app(tmp_path, monkeypatch, ["--detector-dir", str(owl)])
    assert app.get(DETECTOR_KEY) is None
    assert "not one of the pinned snapshots" in app[DETECTOR_PROBLEM_KEY]


def test_yoloe_needs_weights_when_installed(tmp_path, monkeypatch):
    from openspan03_perception.app import DETECTOR_KEY, DETECTOR_PROBLEM_KEY
    from openspan03_perception.detectors import yoloe

    monkeypatch.setattr(yoloe, "installed", lambda: True)
    app = _detector_app(tmp_path, monkeypatch, ["--detector", "yoloe"])
    assert "no --detector-weights" in app[DETECTOR_PROBLEM_KEY]
    app = _detector_app(
        tmp_path, monkeypatch, ["--detector", "yoloe", "--detector-weights", str(tmp_path / "x.pt")]
    )
    assert "not found" in app[DETECTOR_PROBLEM_KEY]
    weights = tmp_path / "yoloe-26l-seg.pt"
    weights.write_bytes(b"x")
    app = _detector_app(tmp_path, monkeypatch, ["--detector", "yoloe", "--detector-weights", str(weights)])
    assert app[DETECTOR_KEY].info.id == "yoloe"
