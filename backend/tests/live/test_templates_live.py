"""Live: a demo template on the real fast endpoint (`./x test-live`, task 7.2).

Skipped unless OPENSPAN03_FAST_URL and OPENSPAN03_LIVE_CLIP are set. The clip names the
template: its codec, size and length are matched against demos/manifest.json (run once
per template with that template's clip). The template is run in batch through POST
/templates/{id}/run on an in-memory store; then every ask's answers are printed as a
timeline (5 s buckets) and at 25, 50 and 75 % of the clip, for a person to compare with
those frames. Asserted: every ask is answered; nothing about accuracy (that is the
benchmark's job, and the GPU is shared).
"""

from __future__ import annotations

import os
import shutil
import time
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.api.app import create_app
from openspan03.clock import SystemClock
from openspan03.config import Settings
from openspan03.services.auth import SETUP_CODE_FILE
from openspan03.services.templates import Template, find_manifest, load_manifest
from openspan03.services.uploads import probe_video

CLIP = os.environ.get("OPENSPAN03_LIVE_CLIP", "")
pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not os.environ.get("OPENSPAN03_FAST_URL"), reason="OPENSPAN03_FAST_URL not set"),
    pytest.mark.skipif(
        not CLIP or not Path(CLIP).is_file(), reason="OPENSPAN03_LIVE_CLIP not set or missing"
    ),
]
RUN_TIMEOUT_S = 1800.0
BUCKET_MS = 5000


def template_of(clip: Path) -> Template:
    path = find_manifest(None)
    assert path is not None
    probed = probe_video(clip)
    assert probed.duration_ms is not None
    seconds = probed.duration_ms / 1000
    shape = (probed.video_codec, probed.width, probed.height)
    for t in load_manifest(path).templates:
        v = t.clip.video if t.clip is not None else None
        slack = 0.6 if t.clip is not None and t.clip.origin == "download" else 3.0  # recordings vary
        if v is not None and (v.codec, v.width, v.height) == shape and abs(v.duration_s - seconds) <= slack:
            return t
    pytest.skip(f"{clip} is not the clip of any template")
    raise AssertionError  # unreachable: skip raises


def wait_fast_ready(client: TestClient, timeout_s: float = 90.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        endpoints = client.get("/api/v1/system/status").json()["endpoints"]
        if next(e for e in endpoints if e["name"] == "fast")["state"] == "ready":
            return
        time.sleep(1.0)
    raise AssertionError("fast endpoint not ready")


def rows(client: TestClient, run_id: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        params: dict[str, Any] = {"limit": 5000}
        if cursor:
            params["cursor"] = cursor
        page = client.get(f"/api/v1/runs/{run_id}/decisions/rows", params=params).json()
        out += page["items"]
        cursor = page["next_cursor"]
        if not cursor:
            return out


def test_template_on_the_real_fast_endpoint(tmp_path: Path) -> None:
    clip = Path(CLIP)
    template = template_of(clip)
    assert template.clip is not None
    clips = tmp_path / "demos"
    clips.mkdir()
    shutil.copyfile(clip, clips / template.clip.file)
    app = create_app(
        Settings(data_dir=tmp_path, demo_clips_dir=clips), store=InMemoryStore(), clock=SystemClock()
    )
    with TestClient(app) as c:
        code = (tmp_path / SETUP_CODE_FILE).read_text().strip()
        assert (
            c.post("/api/v1/auth/setup", json={"code": code, "password": "live test password"}).status_code
            == 201
        )
        wait_fast_ready(c)
        r = c.post(f"/api/v1/templates/{template.id}/run", json={"mode": "batch"})
        assert r.status_code == 200, r.text
        sid, run_id = r.json()["stream_id"], r.json()["run_id"]
        started = time.monotonic()
        status: dict[str, Any] = {}
        while time.monotonic() - started < RUN_TIMEOUT_S:
            status = c.get(f"/api/v1/streams/{sid}/status").json()
            if status["state"] in ("stopped", "failed"):
                break
            time.sleep(1.0)
        assert (status["state"], status["reason"]) == ("stopped", "end of media"), status
        asks = c.get(f"/api/v1/streams/{sid}/asks").json()
        decisions = rows(c, run_id)
        events = c.get(f"/api/v1/runs/{run_id}/events").json()
    head = status["head_ms"]
    beats = status["stats"].get("beats")
    print(f"\n=== {template.id}: {template.clip.file}, {head / 1000:.1f} s, {beats} beats")
    checks = [round(head * f) for f in (0.25, 0.5, 0.75)]
    for a in asks:
        mine = [d for d in decisions if d["ask_id"] == a["id"] and not d["carried"]]
        answered = [d for d in mine if d["answer"] is not None]
        print(f"\n--- {a['question']} ({a['spec']['kind']}): {len(answered)} answers, "
              f"{len(mine) - len(answered)} abstained")  # fmt: skip
        line = []
        for start in range(0, head + 1, BUCKET_MS):
            bucket = [d for d in mine if start <= d["t_ms"] < start + BUCKET_MS]
            top = Counter(d["answer"] or "-" for d in bucket).most_common(1)
            state = bucket[-1]["state"] if bucket else None
            line.append(f"{start // 1000:>3}s {top[0][0] if top else '.'}/{state}")
        print("  " + " | ".join(line))
        for t in checks:
            near = min(mine, key=lambda d: abs(d["t_ms"] - t)) if mine else None
            if near is not None:
                print(f"  at {t / 1000:5.1f} s (beat {near['t_ms']}): answer={near['answer']} "
                      f"conf={near['confidence']:.2f} state={near['state']}")  # fmt: skip
        assert answered, f"no answers for {a['question']!r}"
    by_ask = {a["id"]: a["question"] for a in asks}
    print("\nevents:")
    for e in events:
        print(f"  {e['kind']} {by_ask.get(e['ask_id'], '-')!r} {e['from_state']}->{e['to_state']} "
              f"{e['start_ms'] / 1000:.1f}-{(e['end_ms'] or 0) / 1000:.1f} s")  # fmt: skip
