"""The upload -> asks -> run -> WebSocket -> timeline -> thumbnail -> media flow on REAL
video (owner rule: pipelines are tested on real footage as well as on drawn clips).

Always: the committed camera-trap fixture (tests/fixtures/camera_trap_heron.webm, VP9,
640x480, CDLA-Permissive, see demos/ATTRIBUTIONS.md). With OPENSPAN03_REAL_CLIPS pointing
at the bench directory (mounted read-only by `./x test-int` / `./x cov`): the first
security clip (security/clips/*.mp4), the first general clip (general/clips/*.mp4) and a
camera-trap sequence (wildlife/clips/<id>/frame_*.jpg) packed at full resolution into an
MPEG-4 part 2 QuickTime file with the shipped ffmpeg, so codecs, containers and sizes differ.

The model is the truth-computing fake (its answers on real frames mean nothing): what is
checked is everything around it, on real decoding, probing, frames and files.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest

from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.services.uploads import probe_video
from tests.unit.api_support import Api, assert_problem, make_api, read_until_end, receive_json

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "camera_trap_heron.webm"
REAL = os.environ.get("OPENSPAN03_REAL_CLIPS")
QUESTIONS = ("Is there an animal in the frame?", "How many people are visible?")
MIME = {".webm": "video/webm", ".mp4": "video/mp4", ".mov": "video/mp4"}  # QuickTime is served as MP4
BEAT_MS = 200


def probe(path: Path) -> dict[str, Any]:
    out = subprocess.run(  # noqa: S603  # fixed arguments, a test clip
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",  # noqa: S607  # ffprobe on PATH
         "stream=codec_name,width,height:format=duration", "-of", "json", str(path)],
        check=True, capture_output=True, text=True, timeout=60,
    ).stdout  # fmt: skip
    data = json.loads(out)
    s = data["streams"][0]
    return {
        "codec": s["codec_name"],
        "w": s["width"],
        "h": s["height"],
        "ms": float(data["format"]["duration"]) * 1000,
    }


def first(pattern: str) -> Path:
    assert REAL is not None
    found = sorted(Path(REAL).glob(pattern))
    if not found:
        pytest.fail(f"OPENSPAN03_REAL_CLIPS has no {pattern}")
    return found[0]


def camera_trap_avi(out_dir: Path) -> Path:
    """A camera-trap sequence (photos about 1 s apart) as a full-resolution QuickTime file."""
    frames = first("wildlife/clips/*/frame_000.jpg").parent
    out = out_dir / f"{frames.name}.mov"
    subprocess.run(  # noqa: S603  # fixed arguments, a bench directory
        ["ffmpeg", "-v", "error", "-y", "-framerate", "1",  # noqa: S607  # ffmpeg on PATH
         "-i", str(frames / "frame_%03d.jpg"), "-vf", "fps=5", "-c:v", "mpeg4", "-q:v", "4", str(out)],
        check=True, timeout=120,
    )  # fmt: skip
    return out


CLIPS = ["fixture-camera-trap-vp9", "real-security-h264", "real-general-h264", "real-camera-trap-mpeg4"]


@pytest.fixture(params=CLIPS)
def clip(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Path:
    name: str = request.param
    if name.startswith("fixture"):
        return FIXTURE
    if REAL is None:
        pytest.skip(
            "real footage: set OPENSPAN03_REAL_CLIPS to the bench directory (security/, general/, wildlife/)"
        )
    if name == "real-security-h264":
        return first("security/clips/*.mp4")
    if name == "real-general-h264":
        return first("general/clips/*.mp4")
    return camera_trap_avi(tmp_path_factory.mktemp("real"))


@pytest.fixture
def api(tmp_path: Path, sql_store: SqlStore) -> Iterator[Api]:
    client, backend = make_api(tmp_path, sql_store)
    with client:
        a = Api(client, sql_store, tmp_path, backend)
        a.login()
        yield a


def test_real_footage_through_the_api(api: Api, clip: Path) -> None:
    c = api.client
    info = probe(clip)
    # 1. upload: probed by content, stored, described
    upload = api.upload(clip, filename=clip.name)
    assert upload["size"] == clip.stat().st_size
    assert (upload["video_codec"], upload["width"], upload["height"]) == (info["codec"], info["w"], info["h"])
    assert upload["browser_playable"] is {"vp9": True, "h264": True, "mpeg4": False}[info["codec"]]
    assert abs(upload["duration_ms"] - info["ms"]) <= 250
    sid = c.post(
        "/api/v1/streams", json={"name": clip.stem, "kind": "file", "upload_id": upload["id"]}
    ).json()["id"]
    run_id = api.status(sid)["run_id"]
    # The first ask starts the run. Its decisions are held until both asks are in: a run on
    # a short clip can be over before the second ask arrives on a slow machine (the second ask
    # would then start a new run after the end this test reads up to).
    api.backend.gate = threading.Event()
    with c.websocket_connect(f"/ws/runs/{run_id}") as ws:
        assert receive_json(ws)["type"] == "status"
        # 2. asks compiled with a sample frame of this clip
        ask_ids = []
        for q in QUESTIONS:
            r = c.post("/api/v1/asks/compile", json={"question": q, "stream_id": sid})
            assert r.status_code == 200, r.text
            compiled = r.json()
            assert compiled["preview"]
            r = c.post(f"/api/v1/streams/{sid}/asks", json={"question": q, "spec": compiled["spec"]})
            assert r.status_code == 201, r.text
            ask_ids.append(r.json()["id"])
        api.backend.gate.set()
        # 3. the WebSocket: beats in order to the end of the media
        messages = read_until_end(ws, limit=20_000)
    end = messages[-1]
    assert (end["state"], end["reason"]) == ("stopped", "end of media"), end
    beats = [m for m in messages if m["type"] == "beat"]
    times = [b["t_ms"] for b in beats]
    assert times == sorted(set(times))
    assert times[-1] == end["head_ms"]
    assert info["ms"] - 2 * BEAT_MS <= times[-1] <= info["ms"]
    last = {a["ask_id"]: a for a in beats[-1]["asks"]}
    assert set(last) == set(ask_ids)
    assert all(0.0 <= a["confidence"] <= 1.0 for a in last.values())
    # 4. the timeline: downsampled for the whole run, every beat when zoomed in
    whole = c.get(f"/api/v1/runs/{run_id}/decisions", params={"max_points": 10}).json()
    assert {s["ask_id"] for s in whole["series"]} == set(ask_ids)
    assert all(len(s["t_ms"]) <= 11 for s in whole["series"])
    zoom = c.get(f"/api/v1/runs/{run_id}/decisions", params={"from_ms": 0, "to_ms": 1000}).json()
    assert zoom["step_ms"] == 0
    assert c.get(f"/api/v1/runs/{run_id}/events").status_code == 200
    # 5. a hover thumbnail: a real JPEG of the clip's shape
    thumb = c.get(f"/api/v1/runs/{run_id}/frame", params={"t_ms": int(info["ms"] // 2)})
    assert thumb.status_code == 200, thumb.text
    assert thumb.headers["content-type"] == "image/jpeg"
    img = cv2.imdecode(np.frombuffer(thumb.content, np.uint8), cv2.IMREAD_COLOR)
    assert img is not None
    assert abs(img.shape[1] / img.shape[0] - info["w"] / info["h"]) < 0.02
    assert float(img.std()) > 5  # a picture, not a blank frame
    check_media(api, sid, clip)
    print(
        f"\nreal footage {clip.name}: {info['codec']} {info['w']}x{info['h']} {info['ms'] / 1000:.1f} s, "
        f"{len(beats)} beats, last {times[-1]} ms"
    )


def check_media(api: Api, sid: str, clip: Path) -> None:
    """The video itself, by byte range."""
    c = api.client
    data = clip.read_bytes()
    part = c.get(f"/api/v1/streams/{sid}/media", headers={"Range": "bytes=100-1099"})
    assert part.status_code == 206
    assert part.headers["content-type"] == MIME[clip.suffix]
    assert part.headers["content-range"] == f"bytes 100-1099/{len(data)}"
    assert part.content == data[100:1100]
    tail = c.get(f"/api/v1/streams/{sid}/media", headers={"Range": "bytes=-500"})
    assert tail.content == data[-500:]
    beyond = c.get(f"/api/v1/streams/{sid}/media", headers={"Range": f"bytes={len(data)}-"})
    assert_problem(beyond, 416, "media.range_not_satisfiable")
    assert beyond.headers["content-range"] == f"bytes */{len(data)}"


# --- uploads and probing on real files ------------------------------------------------------


def real_files() -> list[Path]:
    """The fixture, and with OPENSPAN03_REAL_CLIPS every security, general and screen clip."""
    found = [FIXTURE]
    if REAL is not None:
        for pattern in ("security/clips/*.mp4", "general/clips/*.mp4", "screen/clips/*.mp4"):
            found += sorted(Path(REAL).glob(pattern))
    return found


def test_probe_reads_real_clips_within_its_limits() -> None:
    """ffprobe under its address-space and CPU limits and bounded probing still reads
    every real clip, with the size ffprobe reports without limits."""
    files = real_files()
    for path in files:
        info = probe(path)
        result = probe_video(path)
        assert (result.video_codec, result.width, result.height) == (info["codec"], info["w"], info["h"]), (
            path
        )
        assert result.duration_ms is not None
        assert abs(result.duration_ms - info["ms"]) <= 250, path
    print(f"\nprobed {len(files)} real files within the limits")


def ffmpeg(*args: str) -> None:
    subprocess.run(  # noqa: S603  # fixed arguments, test files
        ["ffmpeg", "-v", "error", "-y", *args],  # noqa: S607  # ffmpeg on PATH
        check=True, timeout=120,
    )  # fmt: skip


def test_real_cover_art_and_truncated_files_are_refused(api: Api, tmp_path: Path) -> None:
    """A real frame as an MP4's cover art only, and real clips cut short (an MP4 whose
    index is at the end, as a copy that stopped half way), are not videos (415)."""
    cover = tmp_path / "cover.jpg"
    ffmpeg("-i", str(FIXTURE), "-frames:v", "1", "-c:v", "mjpeg", str(cover))
    song = tmp_path / "song.m4a"
    ffmpeg("-i", str(cover), "-c:v", "mjpeg", "-disposition:v", "attached_pic", "-f", "mp4", str(song))
    sources = [FIXTURE] + ([first("security/clips/*.mp4")] if REAL is not None else [])
    bad = [song]
    for i, source in enumerate(sources):
        whole = tmp_path / f"whole{i}.mp4"
        ffmpeg("-i", str(source), "-c", "copy", "-f", "mp4", str(whole))
        cut = tmp_path / f"cut{i}.mp4"
        cut.write_bytes(whole.read_bytes()[: whole.stat().st_size // 2])
        bad.append(cut)
    for path in bad:
        with path.open("rb") as f:
            r = api.client.post("/api/v1/uploads", files={"file": (path.name, f, "video/mp4")})
        assert_problem(r, 415, "upload.unsupported_type")
    assert list((api.data_dir / "uploads").iterdir()) == []
    # the whole remuxed clip itself is fine, sent with (short) transport padding
    data = (tmp_path / "whole0.mp4").read_bytes()
    body = (
        b'--b0undary \t\r\nContent-Disposition: form-data; name="file"; filename="heron.mp4"\r\n\r\n'
        + data + b"\r\n--b0undary--\r\n"
    )  # fmt: skip
    r = api.client.post(
        "/api/v1/uploads", content=body, headers={"Content-Type": "multipart/form-data; boundary=b0undary"}
    )
    assert r.status_code == 201, r.text
    assert r.json()["video_codec"] == "vp9"
