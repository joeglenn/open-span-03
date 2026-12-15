# ruff: noqa: PT018  # one fact per tuple in the asserts
"""The picture size of one stream (`frame_max_side`): stored, validated, held to the operator's
cap, applied by every source kind from the stream's next start, reported as in effect; the
parts of the pipeline that use the frame stay correct at any size (stored coordinates are
fractions, the preview keeps its size, the change gate decides the same). Exact logic and the
API on drawn clips (sizes and fractions are computed); the same questions on real footage are in
tests/integration/test_frame_size_real.py."""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest

from openspan03.adapters.perception.client import DETECT_MAX_SIDE, downscale_jpeg
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.sources.ffmpeg import FfmpegOptions, MjpegParser
from openspan03.adapters.sources.network import NetworkOptions, filter_graph
from openspan03.adapters.sources.push import PushHub, PushLimits
from openspan03.domain.change import ChangeGate, decode_gray
from openspan03.domain.frame_side import FRAME_SIDE_STEPS
from openspan03.domain.models import RunMode, Stream, StreamKind
from openspan03.services import source_factory as sf
from openspan03.services.preview import PREVIEW_MAX_SIDE, fit_preview
from openspan03.services.stream_manager import default_source_factory
from tests.runtime_support import T0, draw, make_truth_clip
from tests.unit.api_support import RED_Q, Api, assert_problem, make_api


def encode(img: np.ndarray[Any, np.dtype[np.uint8]], quality: int = 90) -> bytes:
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    assert ok
    return bytes(buf)


def size_of(jpeg: bytes) -> tuple[int, int]:
    frames = MjpegParser(max_frame_bytes=len(jpeg) + 1).feed(jpeg)
    return frames[0].width, frames[0].height


def at(scene: np.ndarray[Any, np.dtype[np.uint8]], side: int) -> bytes:
    """The 16:9 scene as a JPEG whose long side is `side`."""
    size = (side, round(side * 9 / 16))
    return encode(np.asarray(cv2.resize(scene, size, interpolation=cv2.INTER_AREA), np.uint8))


@pytest.fixture(name="big_clip", scope="module")
def big_clip_fixture(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The truth scene at 1280 x 720 (drawn: only the size matters here)."""
    root = tmp_path_factory.mktemp("big")
    frames = root / "frames"
    frames.mkdir()
    for i in range(10):
        cv2.imwrite(str(frames / f"{i:04d}.png"), draw(i * 200, w=1280, h=720))
    out = root / "big.mp4"
    subprocess.run(  # noqa: S603
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-framerate", "5",  # noqa: S607
         "-i", str(frames / "%04d.png"), "-c:v", "mpeg4", "-q:v", "2", "-pix_fmt", "yuv420p", str(out)],
        check=True,
    )  # fmt: skip
    return out


@pytest.fixture(name="small_clip", scope="module")
def small_clip_fixture(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_truth_clip(tmp_path_factory.mktemp("small") / "truth.mp4", seconds=2)  # 320 x 240


def make_api_with(tmp_path: Path, **settings: Any) -> Iterator[Api]:
    store = InMemoryStore()
    client, backend = make_api(tmp_path, store, **settings)
    with client:
        api = Api(client, store, tmp_path, backend)
        api.login()
        yield api


@pytest.fixture(name="api")
def api_fixture(tmp_path: Path) -> Iterator[Api]:
    yield from make_api_with(tmp_path)


@pytest.fixture(name="capped_api")
def capped_api_fixture(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Api]:
    yield from make_api_with(tmp_path_factory.mktemp("capped"), frame_max_side_limit=896)


def new_stream(api: Api, name: str, **extra: Any) -> dict[str, Any]:
    r = api.client.post("/api/v1/streams", json={"name": name, "kind": "push", **extra})
    assert r.status_code == 201, r.text
    body: dict[str, Any] = r.json()
    return body


# --- the setting through the API --------------------------------------------------------------------


def test_a_stream_without_a_choice_uses_the_install_default(api: Api) -> None:
    s = new_stream(api, "a")
    assert (s["frame_max_side"], s["frame_side_in_effect"], s["frame_side_notes"]) == (None, 448, [])
    assert api.client.get("/api/v1/streams").json()[0]["frame_max_side"] is None


@pytest.mark.parametrize("step", FRAME_SIDE_STEPS)
def test_every_step_is_stored_and_read_back(api: Api, step: int) -> None:
    s = new_stream(api, "a", frame_max_side=step)
    assert s["frame_max_side"] == step
    assert api.client.get(f"/api/v1/streams/{s['id']}").json()["frame_max_side"] == step
    stored = api.read(lambda u: u.streams.get(s["id"]))
    assert stored is not None and stored.frame_max_side == step


def test_the_choice_changes_and_goes_back_to_the_default(api: Api) -> None:
    s = new_stream(api, "a")
    r = api.client.patch(f"/api/v1/streams/{s['id']}", json={"frame_max_side": 896})
    assert r.status_code == 200 and (r.json()["frame_max_side"], r.json()["frame_side_in_effect"]) == (
        896,
        896,
    )
    api.client.patch(f"/api/v1/streams/{s['id']}", json={"name": "renamed"})  # other edits keep it
    assert api.client.get(f"/api/v1/streams/{s['id']}").json()["frame_max_side"] == 896
    r = api.client.patch(f"/api/v1/streams/{s['id']}", json={"frame_max_side": None})
    assert (r.json()["frame_max_side"], r.json()["frame_side_in_effect"]) == (None, 448)


@pytest.mark.parametrize("value", [0, 100, 449, 500, 1000, 1921, 4000, -448])
def test_a_size_that_is_not_a_step_is_refused_with_a_code_that_lists_the_steps(api: Api, value: int) -> None:
    problem = assert_problem(
        api.client.post("/api/v1/streams", json={"name": "a", "kind": "push", "frame_max_side": value}),
        422,
        "stream.frame_size_invalid",
    )
    assert "448, 672, 896, 1280, 1920" in problem["detail"]
    s = new_stream(api, "b")
    assert_problem(
        api.client.patch(f"/api/v1/streams/{s['id']}", json={"frame_max_side": value}),
        422,
        "stream.frame_size_invalid",
    )
    assert api.client.get(f"/api/v1/streams/{s['id']}").json()["frame_max_side"] is None


def test_a_size_that_is_not_a_number_is_a_plain_request_error(api: Api) -> None:
    assert_problem(
        api.client.post("/api/v1/streams", json={"name": "a", "kind": "push", "frame_max_side": "big"}),
        422,
        "request.invalid",
    )


def test_a_bad_size_on_a_file_stream_is_refused(api: Api, small_clip: Path) -> None:
    upload = api.upload(small_clip)
    r = api.client.post(
        "/api/v1/streams",
        json={"name": "f", "kind": "file", "upload_id": upload["id"], "frame_max_side": 777},
    )
    assert_problem(r, 422, "stream.frame_size_invalid")


def test_a_camera_stream_takes_the_choice_and_a_monitor_edits_it(api: Api) -> None:
    r = api.client.post(
        "/api/v1/streams",
        json={"name": "cam", "kind": "rtsp", "uri": "rtsp://cam.example/x", "frame_max_side": 672},
    )
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    monitor = api.client.get(f"/api/v1/streams/{sid}/monitor").json()
    assert (monitor["frame_max_side"], monitor["frame_side_in_effect"]) == (672, 672)
    r = api.client.patch(f"/api/v1/streams/{sid}/monitor", json={"frame_max_side": 1280})
    assert r.status_code == 200, r.text
    assert (r.json()["frame_max_side"], r.json()["frame_side_in_effect"]) == (1280, 1280)
    assert api.client.get(f"/api/v1/streams/{sid}").json()["frame_max_side"] == 1280
    assert api.client.get("/api/v1/monitors").json()[0]["frame_max_side"] == 1280
    assert_problem(
        api.client.patch(f"/api/v1/streams/{sid}/monitor", json={"frame_max_side": 300}),
        422,
        "stream.frame_size_invalid",
    )
    r = api.client.patch(f"/api/v1/streams/{sid}/monitor", json={"cadence_preset": "balanced"})
    assert r.json()["frame_max_side"] == 1280  # an edit of something else keeps it
    r = api.client.patch(f"/api/v1/streams/{sid}/monitor", json={"frame_max_side": None})
    assert r.json()["frame_max_side"] is None


def test_the_system_status_lists_the_default_the_cap_and_the_steps(api: Api) -> None:
    assert api.client.get("/api/v1/system/status").json()["frame_size"] == {
        "default": 448,
        "limit": 1920,
        "steps": [448, 672, 896, 1280, 1920],
    }


def test_the_system_status_shows_a_lowered_cap(capped_api: Api) -> None:
    assert capped_api.client.get("/api/v1/system/status").json()["frame_size"]["limit"] == 896


# --- the operator's cap -----------------------------------------------------------------------------


def test_a_stream_above_the_cap_runs_at_the_cap_and_says_so(capped_api: Api) -> None:
    s = new_stream(capped_api, "a", frame_max_side=1920)
    assert (s["frame_max_side"], s["frame_side_in_effect"]) == (1920, 896)  # the choice stays as made
    assert "capped_by_operator" in s["frame_side_notes"]
    fine = new_stream(capped_api, "b", frame_max_side=896)
    assert (fine["frame_side_in_effect"], "capped_by_operator" in fine["frame_side_notes"]) == (896, False)


def test_a_step_the_model_cannot_use_at_standard_detail_carries_a_note(api: Api) -> None:
    assert new_stream(api, "a", frame_max_side=896)["frame_side_notes"] == []
    assert new_stream(api, "b", frame_max_side=1280)["frame_side_notes"] == ["beyond_model_input"]
    assert new_stream(api, "c", frame_max_side=1920)["frame_side_notes"] == ["beyond_model_input"]


# --- every source kind uses the stream's size ----------------------------------------------------------


def file_stream(side: int | None) -> Stream:
    return Stream(
        id="s1", name="clip", kind=StreamKind.FILE, uri="/data/clip.mp4", frame_max_side=side, created_at=T0
    )


@pytest.fixture(name="factories")
def factories_fixture() -> Iterator[sf.SourceFactories]:
    previous = sf.default_source_factories()
    installed = sf.SourceFactories(
        file=FfmpegOptions(max_side=448), network=NetworkOptions(max_side=448), frame_side_limit=1280
    )
    sf.set_default_source_factories(installed)
    yield installed
    sf.set_default_source_factories(previous)


@pytest.mark.parametrize(("choice", "expected"), [(None, 448), (672, 672), (1280, 1280), (1920, 1280)])
def test_a_file_stream_is_built_with_the_choice_held_to_the_cap(
    factories: sf.SourceFactories, choice: int | None, expected: int
) -> None:
    for mode in (RunMode.LIVE, RunMode.BATCH):
        source = default_source_factory(file_stream(choice), mode)(0)
        assert source.options.max_side == expected  # type: ignore[attr-defined]
    assert factories.file.max_side == 448  # the install default itself is not touched


@pytest.mark.parametrize(("choice", "expected"), [(None, 448), (896, 896), (1920, 1280)])
def test_a_camera_stream_is_built_with_the_choice_held_to_the_cap(
    factories: sf.SourceFactories, choice: int | None, expected: int
) -> None:
    stream = Stream(
        id="c1",
        name="cam",
        kind=StreamKind.RTSP,
        uri="rtsp://cam.example/x",
        frame_max_side=choice,
        created_at=T0,
    )
    source = factories.for_stream(stream, RunMode.LIVE)(0)
    assert source._options.max_side == expected  # type: ignore[attr-defined]
    assert factories.network.max_side == 448


def test_the_camera_filter_never_enlarges_and_uses_the_side() -> None:
    graph = filter_graph("rtsp://cam.example/x", NetworkOptions(max_side=896))
    assert "min(896,iw)" in graph and "min(896,ih)" in graph and "decrease" in graph


async def test_a_push_stream_scales_frames_down_to_its_size_and_never_up() -> None:
    hub = PushHub(limits=PushLimits(max_side=448))
    big = encode(draw(0, w=1280, h=720))
    small = encode(draw(0, w=320, h=240))
    for opened, jpeg, expected in (
        (hub.open("a"), big, (448, 252)),
        (hub.open("b", max_side=896), big, (896, 504)),
        (hub.open("c", max_side=896), small, (320, 240)),
    ):
        verdict = await opened.push(jpeg)
        assert verdict.accepted, verdict
        frame = await asyncio.wait_for(anext(opened.frames().__aiter__()), 5)
        assert (frame.width, frame.height) == expected
        assert size_of(frame.jpeg) == expected
        opened.end()


async def test_a_push_stream_built_by_the_factory_gets_its_own_limit() -> None:
    hub = PushHub(limits=PushLimits(max_side=448))
    factories = sf.SourceFactories(push_hub=hub, frame_side_limit=1280)
    stream = Stream(id="p1", name="p", kind=StreamKind.PUSH, frame_max_side=1920, created_at=T0)
    source = factories.for_stream(stream, RunMode.LIVE)(0)
    assert source.limits.max_side == 1280  # type: ignore[attr-defined]
    assert hub.limits.max_side == 448


# --- a run: sizes, status, and when a change applies --------------------------------------------------


def start(api: Api, sid: str) -> None:
    r = api.client.post(f"/api/v1/streams/{sid}/start", json={"mode": "batch"})
    assert r.status_code == 200, r.text


def test_a_run_reports_the_size_it_uses_and_the_camera_smaller_than_it(api: Api, small_clip: Path) -> None:
    sid = api.file_stream(small_clip)["id"]
    api.client.patch(f"/api/v1/streams/{sid}", json={"frame_max_side": 896})
    api.seed_asks(sid, (RED_Q,))
    start(api, sid)
    final = api.wait_done(sid)
    assert final["state"] == "stopped"
    # the clip is 320 px: nothing is enlarged, and the status says what the model really got
    assert final["frame_side_in_effect"] == 320
    assert "source_smaller" in final["frame_side_notes"]


def test_a_big_clip_runs_at_the_size_asked_for(api: Api, big_clip: Path) -> None:
    sid = api.file_stream(big_clip)["id"]
    api.client.patch(f"/api/v1/streams/{sid}", json={"frame_max_side": 896})
    api.seed_asks(sid, (RED_Q,))
    start(api, sid)
    final = api.wait_done(sid)
    assert final["frame_side_in_effect"] == 896 and "source_smaller" not in final["frame_side_notes"]


def test_a_change_applies_from_the_next_start_not_to_the_running_stream(api: Api, big_clip: Path) -> None:
    api.backend.delay_s = 0.12
    sid = api.file_stream(big_clip)["id"]
    api.seed_asks(sid, (RED_Q,))
    start(api, sid)
    first = api.status(sid)
    assert first["frame_side_in_effect"] == 448
    r = api.client.patch(f"/api/v1/streams/{sid}", json={"frame_max_side": 896})
    assert r.status_code == 200 and r.json()["frame_side_in_effect"] == 896  # what a start now would use
    during = api.status(sid)
    assert during["run_id"] == first["run_id"] and during["frame_side_in_effect"] == 448
    api.wait_done(sid)
    start(api, sid)
    assert api.status(sid)["frame_side_in_effect"] == 896
    api.wait_done(sid)


# --- what else uses the frame ---------------------------------------------------------------------------


@pytest.mark.parametrize("side", FRAME_SIDE_STEPS)
def test_the_preview_keeps_its_size_whatever_the_frame_size(side: int) -> None:
    frame = at(draw(0, w=1920, h=1080), side)
    out = fit_preview(frame)
    assert max(size_of(out)) == min(side, PREVIEW_MAX_SIDE)
    if side <= PREVIEW_MAX_SIDE:
        assert out is frame  # nothing decoded, nothing re-encoded


def test_a_preview_message_does_not_grow_with_the_setting() -> None:
    scene = draw(0, w=1920, h=1080)
    sizes = {s: len(fit_preview(at(scene, s))) for s in (448, 896, 1920)}
    assert max(sizes.values()) <= 1.5 * sizes[448] + 2000  # re-encoded at one size: about the same bytes


def red_box(jpeg: bytes) -> tuple[float, float, float, float]:
    """The red region of the picture as fractions of it (a stand-in detector working on the
    pixels it is handed, as the perception service does)."""
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert img is not None
    h, w = img.shape[:2]
    ys, xs = np.nonzero((img[:, :, 2] > 150) & (img[:, :, 1] < 100) & (img[:, :, 0] < 100))
    return xs.min() / w, ys.min() / h, (xs.max() + 1) / w, (ys.max() + 1) / h


def test_boxes_are_fractions_and_agree_at_every_frame_size() -> None:
    """The perception client shrinks what it sends; a box is a fraction of the frame, so the
    same scene at 448, 896 and 1920 px gives the same box within a pixel of the smallest."""
    scene = np.zeros((1080, 1920, 3), np.uint8)
    scene[200:420, 600:1000] = (0, 0, 255)  # BGR red
    truth = (600 / 1920, 200 / 1080, 1000 / 1920, 420 / 1080)
    for side in FRAME_SIDE_STEPS:
        sent = downscale_jpeg(at(scene, side), max_side=DETECT_MAX_SIDE)
        assert max(size_of(sent)) <= DETECT_MAX_SIDE
        box = red_box(sent)
        assert all(abs(a - b) < 2.5 / 448 for a, b in zip(box, truth, strict=True)), (side, box)


def test_the_change_gate_decides_alike_at_every_frame_size() -> None:
    """Thumbnails are 32 x 32 averages, so the thresholds tuned at 448 px carry over: the same
    pair of scenes is 'changed' or 'unchanged' at each size, and the measures stay close."""
    rng = np.random.default_rng(7)
    base = np.full((1080, 1920, 3), 90, np.uint8)
    base[300:700, 400:900] = (200, 120, 60)
    noisy = np.clip(base.astype(np.int16) + rng.normal(0, 3, base.shape), 0, 255).astype(np.uint8)
    moved = base.copy()
    moved[300:700, 400:900] = 90
    moved[300:700, 1100:1600] = (200, 120, 60)
    shifted = np.clip(base.astype(np.int16) + 1, 0, 255).astype(np.uint8)
    pairs = {"noise": (base, noisy), "moved": (base, moved), "light": (base, shifted)}
    verdicts: dict[str, set[bool]] = {}
    mads: dict[str, list[float]] = {}
    for name, (a, b) in pairs.items():
        for side in FRAME_SIDE_STEPS:
            gate = ChangeGate()
            gate.mark_evaluated(decode_gray(at(a, side), reduce=2))
            result = gate.compare(decode_gray(at(b, side), reduce=2))
            verdicts.setdefault(name, set()).add(result.changed)
            mads.setdefault(name, []).append(result.mad)
    assert verdicts == {"noise": {False}, "moved": {True}, "light": {False}}
    for name, values in mads.items():
        assert max(values) - min(values) < 0.6, (name, values)
