"""Slow check of /v1/detect and crop-and-zoom on real COCO images, against a running
service with the real OWLv2 and TIPSv2 snapshots. Run with:

    OPENSPAN03_PERCEPTION_TEST_URL=http://127.0.0.1:8108 OPENSPAN03_PERCEPTION_KEY_FILE=... \\
    OPENSPAN03_COCO_POINTING=<dir with manifest.json and images/> pytest -m real_weights

On a machine without pytest, run ``python tests/real_detect_check.py`` (same check).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.real_detect_check import run

pytestmark = pytest.mark.real_weights


def test_detector_and_zoom_hit_rates_match_the_benchmark():
    url = os.environ.get("OPENSPAN03_PERCEPTION_TEST_URL")
    key_file = os.environ.get("OPENSPAN03_PERCEPTION_KEY_FILE")
    data = os.environ.get("OPENSPAN03_COCO_POINTING")
    if not url or not key_file or not data:
        pytest.skip(
            "set OPENSPAN03_PERCEPTION_TEST_URL, OPENSPAN03_PERCEPTION_KEY_FILE, OPENSPAN03_COCO_POINTING"
        )
    key = Path(key_file).expanduser().read_text().strip()
    sizes = ["small", "medium", "large"]
    report = run(url, key, Path(data), per_class=30, negatives=30, tolerance=0.1, sizes=sizes)
    assert report["pass"], report["checks"]
