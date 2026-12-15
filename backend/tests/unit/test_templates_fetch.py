"""Clip fetches against a local HTTP server: checksums, resume, the size cap, ranges,
no redirects, only manifest URLs, the ffmpeg builds, and a responsive event loop."""

from __future__ import annotations

import asyncio
import gc
import json
import subprocess
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest

from openspan03.clock import SystemClock
from openspan03.services.executors import Executors
from openspan03.services.templates import (
    ClipNotDownloadable,
    FetchStatus,
    TemplateService,
    load_manifest,
)
from tests.runtime_support import make_truth_clip
from tests.unit.templates_support import Served, http_server, sha256, write_manifest

DATA = bytes(range(256)) * 4096  # 1 MiB


@pytest.fixture
async def executors() -> AsyncIterator[Executors]:
    pools = Executors.create(image_threads=1)
    yield pools
    pools.shutdown(wait=True)


def service_for(
    tmp: Path,
    executors: Executors,
    base: str,
    files: dict[str, bytes],
    *,
    template: str = "traffic",
    build: dict[str, Any] | None = None,
    parts: list[dict[str, Any]] | None = None,
) -> TemplateService:
    if parts is None:
        parts = [
            {"url": base + path, "size": len(data), "sha256": sha256(data)} for path, data in files.items()
        ]
    path = write_manifest(tmp, {template: parts}, builds={template: build} if build else None)
    manifest = load_manifest(path, schemes=("http", "https"))
    return TemplateService(manifest, clips_dir=tmp / "clips", executors=executors, clock=SystemClock())


async def fetched(service: TemplateService, template: str = "traffic") -> FetchStatus:
    await service.fetch(template)
    async with asyncio.timeout(60):
        return await service.wait_fetch(template)


async def test_fetch_downloads_checks_and_places_the_clip(tmp_path: Path, executors: Executors) -> None:
    served = Served(files={"/clip.webm": DATA})
    with http_server(served) as base:
        service = service_for(tmp_path, executors, base, served.files)
        status = await fetched(service)
    assert status.state == "done", status
    assert (status.bytes_done, status.bytes_total) == (len(DATA), len(DATA))
    clip = tmp_path / "clips" / "traffic-v1.webm"
    assert clip.read_bytes() == DATA
    assert await service.clip_available(service.get("traffic"))
    assert not (tmp_path / "clips" / ".parts").exists()  # nothing left behind
    assert served.requests == [("/clip.webm", f"bytes=0-{len(DATA) - 1}")]  # the manifest's URL only


async def test_fetch_is_idempotent(tmp_path: Path, executors: Executors) -> None:
    served = Served(files={"/clip.webm": DATA})
    with http_server(served) as base:
        service = service_for(tmp_path, executors, base, served.files)
        first = await service.fetch("traffic")
        second = await service.fetch("traffic")  # while the first runs: reported, not started again
        assert first.state == "queued"
        assert second.state in ("queued", "downloading", "building", "done")
        await service.wait_fetch("traffic")
        again = await service.fetch("traffic")  # the clip is here: done, no request
    assert again.state == "done"
    assert len(served.requests) == 1


async def test_a_busy_server_is_retried_after_its_retry_after(tmp_path: Path, executors: Executors) -> None:
    served = Served(files={"/clip.webm": DATA}, busy=2)
    with http_server(served) as base:
        service = service_for(tmp_path, executors, base, served.files)
        status = await fetched(service)
    assert status.state == "done", status
    assert len(served.requests) == 3


async def test_a_server_that_stays_busy_fails_the_fetch(tmp_path: Path, executors: Executors) -> None:
    served = Served(files={"/clip.webm": DATA}, busy=10)
    with http_server(served) as base:
        service = service_for(tmp_path, executors, base, served.files)
        status = await fetched(service)
    assert status.state == "failed"
    assert status.error is not None
    assert "busy" in status.error
    assert len(served.requests) == 4


async def test_checksum_mismatch_fails_and_removes_the_part(tmp_path: Path, executors: Executors) -> None:
    served = Served(files={"/clip.webm": DATA})
    with http_server(served) as base:
        parts = [{"url": base + "/clip.webm", "size": len(DATA), "sha256": "0" * 64}]
        service = service_for(tmp_path, executors, base, served.files, parts=parts)
        status = await fetched(service)
    assert status.state == "failed"
    assert status.error is not None
    assert "sha256" in status.error
    assert not (tmp_path / "clips" / "traffic-v1.webm").exists()
    assert not list((tmp_path / "clips" / ".parts" / "traffic").glob("*"))


async def test_a_broken_download_resumes_with_a_range_request(tmp_path: Path, executors: Executors) -> None:
    served = Served(files={"/clip.webm": DATA}, cut_after=300_000)
    with http_server(served) as base:
        service = service_for(tmp_path, executors, base, served.files)
        broken = await fetched(service)
        assert broken.state == "failed", broken
        assert broken.error is not None
        assert "resume" in broken.error
        part = tmp_path / "clips" / ".parts" / "traffic" / "000.webm"
        kept = part.stat().st_size
        assert 0 < kept <= 300_000
        served.cut_after = None
        status = await fetched(service)
    assert status.state == "done", status
    assert served.requests[-1] == ("/clip.webm", f"bytes={kept}-{len(DATA) - 1}")
    assert (tmp_path / "clips" / "traffic-v1.webm").read_bytes() == DATA


async def test_resume_starts_over_when_the_server_ignores_ranges(
    tmp_path: Path, executors: Executors
) -> None:
    served = Served(files={"/clip.webm": DATA}, ignore_range=True)
    part = tmp_path / "clips" / ".parts" / "traffic" / "000.webm"
    part.parent.mkdir(parents=True)
    part.write_bytes(DATA[:1000])
    with http_server(served) as base:
        service = service_for(tmp_path, executors, base, served.files)
        status = await fetched(service)
    assert status.state == "done", status
    assert served.requests == [("/clip.webm", f"bytes=1000-{len(DATA) - 1}")]
    assert (tmp_path / "clips" / "traffic-v1.webm").read_bytes() == DATA


async def test_a_complete_part_on_disk_is_checked_not_downloaded(
    tmp_path: Path, executors: Executors
) -> None:
    served = Served(files={"/clip.webm": DATA})
    part = tmp_path / "clips" / ".parts" / "traffic" / "000.webm"
    part.parent.mkdir(parents=True)
    part.write_bytes(DATA)
    with http_server(served) as base:
        service = service_for(tmp_path, executors, base, served.files)
        status = await fetched(service)
    assert status.state == "done"
    assert served.requests == []


async def test_more_bytes_than_the_manifest_says_stops_the_download(
    tmp_path: Path, executors: Executors
) -> None:
    served = Served(files={"/clip.webm": DATA}, extra=b"x" * 5000)
    with http_server(served) as base:
        parts = [{"url": base + "/clip.webm", "size": len(DATA), "sha256": sha256(DATA)}]
        service = service_for(tmp_path, executors, base, served.files, parts=parts)
        status = await fetched(service)
    assert status.state == "failed"
    assert status.error is not None
    assert "more than the expected" in status.error
    assert not list((tmp_path / "clips" / ".parts" / "traffic").glob("*"))


async def test_a_range_part_downloads_only_its_bytes(tmp_path: Path, executors: Executors) -> None:
    served = Served(files={"/big.webm": DATA})
    piece = DATA[1000:1500]
    with http_server(served) as base:
        parts = [{"url": base + "/big.webm", "range_start": 1000, "size": 500, "sha256": sha256(piece)}]
        service = service_for(tmp_path, executors, base, served.files, parts=parts)
        status = await fetched(service)
        assert status.state == "done", status
        assert served.requests == [("/big.webm", "bytes=1000-1499")]
        assert (tmp_path / "clips" / "traffic-v1.webm").read_bytes() == piece
        (tmp_path / "clips" / "traffic-v1.webm").unlink()
        served.ignore_range = True  # a server that sends the whole file instead is refused
        refused = await fetched(service)
    assert refused.state == "failed"
    assert refused.error is not None
    assert "ignored the byte range" in refused.error


async def test_redirects_are_not_followed(tmp_path: Path, executors: Executors) -> None:
    served = Served(files={"/elsewhere.webm": DATA}, redirect={"/clip.webm": "/elsewhere.webm"})
    with http_server(served) as base:
        parts = [{"url": base + "/clip.webm", "size": len(DATA), "sha256": sha256(DATA)}]
        service = service_for(tmp_path, executors, base, served.files, parts=parts)
        status = await fetched(service)
    assert status.state == "failed"
    assert status.error is not None
    assert "HTTP 302" in status.error
    assert [p for p, _ in served.requests] == ["/clip.webm"]


async def test_a_recorded_clip_is_not_downloadable(tmp_path: Path, executors: Executors) -> None:
    service = service_for(tmp_path, executors, "http://127.0.0.1:9", {"/x.webm": DATA})
    with pytest.raises(ClipNotDownloadable, match="record-screen"):
        await service.fetch("screen")
    assert (await service.fetch_status("screen")).state == "idle"


# --- builds (ffmpeg, the shipped LGPL build) ----------------------------------------------------


def probe(path: Path) -> dict[str, Any]:
    out = subprocess.run(  # noqa: S603  # fixed arguments, a test file
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",  # noqa: S607
         "stream=codec_name,width,height:format=duration", "-of", "json", str(path)],
        check=True, capture_output=True, text=True, timeout=60,
    ).stdout  # fmt: skip
    data = json.loads(out)
    s = data["streams"][0]
    return {
        "codec": s["codec_name"],
        "w": s["width"],
        "h": s["height"],
        "s": float(data["format"]["duration"]),
    }


async def test_stills_build_holds_each_photo(tmp_path: Path, executors: Executors) -> None:
    """Exact logic on drawn photos (sizes differ on purpose); real camera-trap photos are
    built in tests/integration/test_templates_real.py."""
    photos = {}
    for i, (w, h) in enumerate([(640, 480), (800, 600), (640, 480)]):
        img = np.full((h, w, 3), 40 * (i + 1), np.uint8)
        ok, jpg = cv2.imencode(".jpg", img)
        assert ok
        photos[f"/p{i}.jpg"] = jpg.tobytes()
    served = Served(files=photos)
    with http_server(served) as base:
        build = {"kind": "stills", "hold_s": 1.5, "width": 320, "height": 240}
        service = service_for(tmp_path, executors, base, served.files, template="wildlife", build=build)
        status = await fetched(service, "wildlife")
    assert status.state == "done", status
    info = probe(tmp_path / "clips" / "wildlife-v1.mp4")
    assert (info["codec"], info["w"], info["h"]) == ("mpeg4", 320, 240)
    assert abs(info["s"] - 4.5) <= 0.3


@pytest.mark.parametrize(
    ("build", "seconds"),
    [({"kind": "remux", "itsscale": 2}, 8.0), ({"kind": "trim", "start_s": 1, "duration_s": 2}, 2.0)],
    ids=["remux", "trim"],
)
async def test_remux_and_trim_copy_the_video(
    tmp_path: Path, executors: Executors, build: dict[str, Any], seconds: float
) -> None:
    source = make_truth_clip(tmp_path / "src.mp4", seconds=4)
    served = Served(files={"/clip.mp4": source.read_bytes()})
    with http_server(served) as base:
        service = service_for(tmp_path, executors, base, served.files, template="robot", build=build)
        status = await fetched(service, "robot")
    assert status.state == "done", status
    info = probe(tmp_path / "clips" / "robot-v1.mp4")
    assert info["codec"] == "mpeg4"  # copied, not re-encoded
    assert abs(info["s"] - seconds) <= 1.0  # stream copy cuts at key frames


async def test_a_failing_build_reports_ffmpeg(tmp_path: Path, executors: Executors) -> None:
    served = Served(files={"/clip.mp4": b"not a video" * 100})
    with http_server(served) as base:
        build = {"kind": "remux", "itsscale": 4}
        service = service_for(tmp_path, executors, base, served.files, template="robot", build=build)
        status = await fetched(service, "robot")
    assert status.state == "failed"
    assert status.error is not None
    assert "building the robot clip failed" in status.error
    assert not (tmp_path / "clips" / "robot-v1.mp4").exists()
    assert not list((tmp_path / "clips").glob(".robot*"))  # no temporary file left


async def test_the_event_loop_stays_responsive_while_fetching(tmp_path: Path, executors: Executors) -> None:
    """Writes and hashing run in the upload pool: the loop never stalls for long."""
    big = DATA * 48  # 48 MiB
    served = Served(files={"/clip.webm": big})
    gaps: list[float] = []
    done = asyncio.Event()

    async def ticker() -> None:
        last = time.perf_counter()
        while not done.is_set():
            await asyncio.sleep(0.005)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    gc.collect()
    gc.freeze()
    try:
        with http_server(served) as base:
            service = service_for(tmp_path, executors, base, served.files)
            tick = asyncio.create_task(ticker())
            status = await fetched(service)
            done.set()
            await tick
    finally:
        gc.unfreeze()
    assert status.state == "done", status
    assert max(gaps) < 0.1, f"event loop stalled {max(gaps) * 1000:.0f} ms"
