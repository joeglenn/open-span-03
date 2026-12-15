"""The picture size on REAL footage, through the real backend (PostgreSQL) and the product's own file
source: the size every stream really gets, the stored frames at that size, what the perception client
sends, and whether the change gate (thresholds tuned at 448 px) decides the same at the other sizes.

Always: the committed camera-trap fixture (640 x 480). With OPENSPAN03_REAL_CLIPS: the robot, general and
screen clips (1280 x 720) and the security clips (320 x 240: smaller than every step, so nothing may be
enlarged). The model is the truth-computing fake: what is checked is the frames, sizes and decisions
around it.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from openspan03.adapters.perception.client import DETECT_MAX_SIDE, downscale_jpeg
from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.adapters.sources.ffmpeg import FfmpegFileSource, FfmpegOptions, MjpegParser
from openspan03.domain.change import ChangeGate, decode_gray
from openspan03.domain.frame_side import FRAME_SIDE_STEPS
from openspan03.services.preview import PREVIEW_MAX_SIDE, fit_preview
from openspan03.services.uploads import probe_video
from tests.unit.api_support import RED_Q, Api, make_api

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "camera_trap_heron.webm"
REAL = os.environ.get("OPENSPAN03_REAL_CLIPS")


def clips() -> list[tuple[str, Path, tuple[int, int]]]:
    """(name, file, (width, height)) of the clips this run can use; the size is what ffprobe says
    (the general clips include portrait ones)."""
    found = [FIXTURE] if FIXTURE.exists() else []
    named = [("fixture-camera-trap", p) for p in found]
    if REAL is not None:
        root = Path(REAL)
        for name, pattern in (
            ("security", "security/clips/*.mp4"),
            ("robot", "robot/clips/*.mp4"),
            ("general", "general/clips/*.mp4"),
            ("screen", "screen/clips/*.mp4"),
        ):
            files = sorted(root.glob(pattern))
            if files:
                named.append((name, files[0]))
    out = []
    for name, path in named:
        info = probe_video(path)
        assert info.width, path
        assert info.height, path
        out.append((name, path, (info.width, info.height)))
    return out


def size_of(jpeg: bytes) -> tuple[int, int]:
    frames = MjpegParser(max_frame_bytes=len(jpeg) + 1).feed(jpeg)
    return frames[0].width, frames[0].height


async def frames_at(path: Path, side: int, count: int) -> list[bytes]:
    source = FfmpegFileSource(path, options=FfmpegOptions(max_side=side, fps=5))
    out: list[bytes] = []
    async for frame in source.frames():
        out.append(frame.jpeg)
        if len(out) >= count:
            break
    await source.close()
    return out


@pytest.fixture
def api(tmp_path: Path, sql_store: SqlStore) -> Iterator[Api]:
    client, backend = make_api(tmp_path, sql_store)
    with client:
        a = Api(client, sql_store, tmp_path, backend)
        a.login()
        yield a


@pytest.mark.parametrize("choice", [None, 672, 896, 1280, 1920])
def test_a_real_clip_runs_at_the_size_chosen_and_never_above_its_own(api: Api, choice: int | None) -> None:
    seen: list[str] = []
    for name, path, (w, h) in clips():
        upload = api.upload(path, filename=path.name)
        body: dict[str, Any] = {"name": f"{name}-{choice}", "kind": "file", "upload_id": upload["id"]}
        if choice is not None:
            body["frame_max_side"] = choice
        created = api.client.post("/api/v1/streams", json=body)
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        wanted = choice or 448
        assert created.json()["frame_side_in_effect"] == wanted  # what a start would use
        api.seed_asks(sid, (RED_Q,))
        assert api.client.post(f"/api/v1/streams/{sid}/start", json={"mode": "batch"}).status_code == 200
        final = api.wait_done(sid)
        assert final["state"] == "stopped", final
        expected = min(wanted, max(w, h))
        assert (w, h) == (upload["width"], upload["height"])
        assert final["frame_side_in_effect"] == expected, (name, final["frame_side_in_effect"])
        assert ("source_smaller" in final["frame_side_notes"]) is (expected < wanted), (
            name,
            final["frame_side_notes"],
        )
        # the stored frame of the middle of the run has exactly that size
        run_id = final["run_id"]
        thumb = api.client.get(f"/api/v1/runs/{run_id}/frame", params={"t_ms": 1000})
        assert thumb.status_code == 200, thumb.text
        fw, fh = size_of(thumb.content)
        assert max(fw, fh) == expected, (name, fw, fh)
        assert abs(fw / fh - w / h) < 0.02  # the shape of the clip is kept
        seen.append(f"{name}: {w}x{h} -> {fw}x{fh} (setting {choice})")
    print("\n" + "\n".join(seen))


def test_the_perception_client_keeps_the_shape_of_every_real_frame_it_sends() -> None:
    """A box is a fraction of the frame, so what matters is that the picture sent has the frame's own
    shape at any frame size (its long side is cut to what the detector takes)."""
    for name, path, (w, h) in clips():
        for side in FRAME_SIDE_STEPS:
            [frame] = asyncio.run(frames_at(path, side, 1))
            sent = downscale_jpeg(frame, max_side=DETECT_MAX_SIDE)
            fw, fh = size_of(frame)
            sw, sh = size_of(sent)
            assert max(sw, sh) <= DETECT_MAX_SIDE
            assert abs(sw / sh - fw / fh) < 0.01, (name, side, (fw, fh), (sw, sh))
            assert abs(fw / fh - w / h) < 0.02


def gate_run(frames: list[bytes]) -> tuple[list[bool], list[float]]:
    gate = ChangeGate()
    changed: list[bool] = []
    mads: list[float] = []
    for jpeg in frames:
        result = gate.observe(decode_gray(jpeg, reduce=2))
        changed.append(result.changed)
        mads.append(result.mad if np.isfinite(result.mad) else 0.0)
    return changed, mads


def test_the_change_gate_decides_alike_on_real_footage_at_every_size() -> None:
    """The gate's two thresholds were tuned on 448 px frames. On real clips the same gate, run over
    the frames of each size, marks the same frames as changed (the share that agrees is printed)."""
    lines: list[str] = []
    bad: list[str] = []
    for name, path, (w, h) in clips():
        if max(w, h) <= 448:
            continue  # the source is not larger than the default: every step gives the same frames
        base_changed, base_mad = gate_run(asyncio.run(frames_at(path, 448, 100)))
        assert len(base_changed) >= 20, name
        for side in (672, 896, 1280):
            changed, mad = gate_run(asyncio.run(frames_at(path, side, 100)))
            agree = sum(a == b for a, b in zip(base_changed, changed, strict=True)) / len(changed)
            drift = float(np.mean(np.abs(np.array(base_mad) - np.array(mad))))
            lines.append(
                f"{name} {w}x{h}: {side} px vs 448 px: gate agrees on {agree:.1%} of {len(changed)} frames, "
                f"mean MAD drift {drift:.2f}"
            )
            if agree < 0.8 or drift >= 1.0:
                bad.append(lines[-1])
    print("\n" + "\n".join(lines))
    # One noisy camera-trap clip at its native 640 px against the same clip shrunk to 448 px is the
    # weakest case measured (84 % of 25 frames, 4 flipped, drift 0.93); every 720p clip is at 96-100 %.
    assert not bad, bad


def test_the_preview_never_grows_with_the_picture_size_on_real_footage() -> None:
    for name, path, _size in clips():
        for side in (448, 1280):
            [frame] = asyncio.run(frames_at(path, side, 1))
            out = fit_preview(frame)
            assert max(size_of(out)) <= PREVIEW_MAX_SIDE, (name, side)
            if max(size_of(frame)) <= PREVIEW_MAX_SIDE:
                assert out is frame
