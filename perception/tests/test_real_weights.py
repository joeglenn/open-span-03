"""Slow check with the real TIPSv2 snapshot. Run with:

    OPENSPAN03_PERCEPTION_MODEL_DIR=... OPENSPAN03_PERCEPTION_KEY_FILE=... pytest -m real_weights

Optional: OPENSPAN03_PERCEPTION_TEST_PORT (default 8113) and
OPENSPAN03_PERCEPTION_TEST_IMAGES ("path=target;path=target"). On a machine without
pytest, run ``python tests/real_weights_check.py`` instead (same check).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.real_weights_check import run_check, synthetic_frames

pytestmark = pytest.mark.real_weights


def test_service_matches_the_float32_reference():
    model_dir = os.environ.get("OPENSPAN03_PERCEPTION_MODEL_DIR")
    key_file = os.environ.get("OPENSPAN03_PERCEPTION_KEY_FILE")
    if not model_dir or not key_file:
        pytest.skip("set OPENSPAN03_PERCEPTION_MODEL_DIR and OPENSPAN03_PERCEPTION_KEY_FILE")
    frames = []
    for item in filter(None, os.environ.get("OPENSPAN03_PERCEPTION_TEST_IMAGES", "").split(";")):
        path, _, target = item.partition("=")
        frames.append((Path(path).read_bytes(), target))
    report = run_check(
        model_dir=model_dir,
        key_file=key_file,
        port=int(os.environ.get("OPENSPAN03_PERCEPTION_TEST_PORT", "8113")),
        frames=frames or synthetic_frames(),
        latency_requests=20,
        idle_unload_seconds=10,
    )
    assert report["r_min"] >= 0.99, report["images"]
    assert report["idle_unload"]["status_after"] == "ready"
    assert report["exit_code"] == 0
