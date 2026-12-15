"""Every demo template end to end on its REAL clip (owner rule: demos run on real footage).

With OPENSPAN03_REAL_CLIPS pointing at the bench directory, each template whose clip is in
`<OPENSPAN03_REAL_CLIPS>/demos/<file>` (fetched with demos/fetch, the screen clip recorded
with demos/record-screen) is run through the API in batch on the truth-free fake model:
the clip is probed as the manifest says, every ask gets answers, and the timeline,
events and frames are readable. Templates whose clip is absent are skipped by name.

Also built here on real photos: the wildlife clip from the bench's camera-trap frames
(the manifest's photos are bench photos; their sha256 must match), with the same
ffmpeg steps the fetcher runs.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.clock import SystemClock
from openspan03.services.auth import SETUP_CODE_FILE
from openspan03.services.executors import Executors
from openspan03.services.templates import TemplateService, load_manifest, sha256_file
from openspan03.services.uploads import probe_video
from tests.unit.api_support import PASSWORD
from tests.unit.templates_support import MANIFEST, make_template_api

REAL = os.environ.get("OPENSPAN03_REAL_CLIPS")
TEMPLATES = ["wildlife", "security", "robot", "traffic", "screen"]
TERMINAL = {"stopped", "failed"}


def real_clip(template_id: str) -> Path:
    if REAL is None:
        pytest.skip("real footage: set OPENSPAN03_REAL_CLIPS to the bench directory")
    clip = load_manifest(MANIFEST).get(template_id).clip
    assert clip is not None
    path = Path(REAL) / "demos" / clip.file
    if not path.is_file():
        pytest.skip(f"{template_id}: {path} not present (demos/fetch {template_id})")
    return path


@pytest.fixture
def client_for(tmp_path: Path, sql_store: SqlStore) -> Iterator[Any]:
    made: list[Any] = []

    def make(clip: Path) -> Any:  # a TestClient
        clips = tmp_path / "demos"
        clips.mkdir(exist_ok=True)
        shutil.copyfile(clip, clips / clip.name)  # the bench mount is read-only
        client, backend = make_template_api(tmp_path, sql_store)
        # the alert ask of the security template says yes throughout: its rule must fire
        backend.say_yes.add("Is a person visible in this frame?")
        client.__enter__()
        made.append(client)
        code = (tmp_path / SETUP_CODE_FILE).read_text().strip()
        assert client.post("/api/v1/auth/setup", json={"code": code, "password": PASSWORD}).status_code == 201
        return client

    yield make
    for c in made:
        c.__exit__(None, None, None)


@pytest.mark.parametrize("template_id", TEMPLATES)
def test_template_end_to_end_on_its_real_clip(template_id: str, client_for: Any) -> None:
    clip_path = real_clip(template_id)
    template = load_manifest(MANIFEST).get(template_id)
    assert template.clip is not None
    video = template.clip.video
    probed = probe_video(clip_path)
    assert (probed.video_codec, probed.width, probed.height) == (video.codec, video.width, video.height)
    assert probed.duration_ms is not None
    slack = 0.5 if template.clip.origin == "download" else 3.0  # recordings vary in length
    assert abs(probed.duration_ms / 1000 - video.duration_s) <= slack
    c = client_for(clip_path)
    listed = {t["id"]: t for t in c.get("/api/v1/templates").json()}
    assert listed[template_id]["clip_available"] is True
    r = c.post(f"/api/v1/templates/{template_id}/run", json={"mode": "batch"})
    assert r.status_code == 200, r.text
    out = r.json()
    sid, run_id = out["stream_id"], out["run_id"]
    deadline = time.monotonic() + 600
    status: dict[str, Any] = {}
    while time.monotonic() < deadline:
        status = c.get(f"/api/v1/streams/{sid}/status").json()
        if status["state"] in TERMINAL:
            break
        time.sleep(0.2)
    assert (status["state"], status["reason"]) == ("stopped", "end of media"), status
    asks = c.get(f"/api/v1/streams/{sid}/asks").json()
    assert [a["question"] for a in asks] == [a.question for a in template.asks]
    series = {s["ask_id"]: s for s in c.get(f"/api/v1/runs/{run_id}/decisions").json()["series"]}
    for a in asks:
        s = series.get(a["id"])
        assert s is not None, f"no answers for {a['question']!r}"
        assert any(ans is not None for ans in s["answer"]), a["question"]
    events = c.get(f"/api/v1/runs/{run_id}/events")
    assert events.status_code == 200
    alerting = [a for a, t in zip(asks, template.asks, strict=True) if t.spec.alert is not None]
    alerts = [e for e in events.json() if e["kind"] == "alert"]
    assert {e["ask_id"] for e in alerts} == {a["id"] for a in alerting}, alerts
    if alerting:  # one incident (the hall is "occupied" all along): exactly one alert
        assert len(alerts) == 1
        assert alerts[0]["start_ms"] < 1000  # stamped with the incident's start (docs/alerts.md)
    head = status["head_ms"]
    assert head >= video.duration_s * 1000 - 1000
    frame = c.get(f"/api/v1/runs/{run_id}/frame", params={"t_ms": head // 2})
    assert frame.status_code == 200
    assert frame.headers["content-type"] == "image/jpeg"
    beats = status["stats"].get("beats")
    print(f"\n{template_id}: {clip_path.name} {probed.video_codec} {probed.width}x{probed.height} "
          f"{probed.duration_ms / 1000:.1f} s, {beats} beats, {len(asks)} asks answered")  # fmt: skip


def test_the_wildlife_clip_builds_from_the_bench_photos(tmp_path: Path) -> None:
    """The fetcher's stills steps on the real camera-trap photos (sizes 4000x3000 and
    2048x1536 mixed), matched to the manifest by sha256."""
    if REAL is None:
        pytest.skip("real footage: set OPENSPAN03_REAL_CLIPS to the bench directory")
    template = load_manifest(MANIFEST).get("wildlife")
    clip = template.clip
    assert clip is not None
    assert clip.build is not None
    photos = {sha256_file(p): p for p in Path(REAL).glob("wildlife/clips/wl0*/frame_*.jpg")}
    parts_dir = tmp_path / "clips" / ".parts" / "wildlife"
    parts_dir.mkdir(parents=True)
    paths = []
    for i, part in enumerate(clip.parts):
        assert part.sha256 in photos, f"photo {i} of the manifest is not a bench photo"
        target = parts_dir / f"{i:03d}.jpg"
        shutil.copyfile(photos[part.sha256], target)
        paths.append(target)

    async def build() -> None:
        executors = Executors.create(image_threads=1)
        try:
            service = TemplateService(
                load_manifest(MANIFEST),
                clips_dir=tmp_path / "clips",
                executors=executors,
                clock=SystemClock(),
            )
            assert clip.build is not None
            await service.fetcher._build("wildlife", clip.build, paths, tmp_path / "clips" / clip.file)
        finally:
            executors.shutdown(wait=True)

    asyncio.run(build())
    built = tmp_path / "clips" / clip.file
    out = subprocess.run(  # noqa: S603  # fixed arguments
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",  # noqa: S607
         "stream=codec_name,width,height:format=duration", "-of", "json", str(built)],
        check=True, capture_output=True, text=True, timeout=60,
    ).stdout  # fmt: skip
    info = json.loads(out)
    s = info["streams"][0]
    assert (s["codec_name"], s["width"], s["height"]) == (
        clip.video.codec,
        clip.video.width,
        clip.video.height,
    )
    assert abs(float(info["format"]["duration"]) - clip.video.duration_s) <= 0.3
