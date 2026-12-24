"""Structured health: a stable reason code, a short sentence, the scrubbed raw text and notes,
on the stream status and on the monitor (services/health_cause.py).

The sources here are scripted status sequences (exact logic: which part goes into which
field, and that no credential gets through). The same fields on a real RTSP feed with the
cable cut and restored are in tests/integration/test_live_api_real.py.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator, Sequence
from dataclasses import replace

import pytest

from openspan03.api.schemas import StreamStatusOut
from openspan03.clock import FakeClock
from openspan03.domain.models import RunMode
from openspan03.ports.sources import Frame, SourceStatus, StatusListener
from openspan03.services.executors import Executors
from openspan03.services.health_cause import (
    DEEP_SLOW_DETAIL,
    RAW_MAX,
    Cause,
    HealthNote,
    is_healthy,
    note_for_problem,
    notes_for,
    source_detail,
    terminal_cause,
    trim_raw,
)
from openspan03.services.stream_runtime import (
    ASKS_CHANGED,
    Lifecycle,
    StreamRuntime,
    StreamStatus,
    status_topic,
)
from tests.runtime_support import (
    FAST_CONFIG,
    RED,
    TruthBackend,
    make_deps,
    new_run,
    runtime_asks,
    scene_frames,
    stream_and_asks,
)
from tests.unit.test_monitors import Rig, camera, running

PASSWORD = "hunter2-not-for-logs"
URL = f"rtsp://admin:{PASSWORD}@cam.example:554/stream"
FFMPEG_DUMP = (
    f"[rtsp @ 0x5c74403d7fc0] method DESCRIBE failed: 401 Unauthorized for {URL} | "
    f"[in#0 @ 0x55] Error opening input: Server returned 401 Unauthorized (authorization failed) {URL}"
)


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=2, io_threads=1)
    yield pools
    pools.shutdown()


# --- the pure pieces ------------------------------------------------------------------------


def test_raw_is_scrubbed_collapsed_and_capped() -> None:
    raw = trim_raw(FFMPEG_DUMP)
    assert raw is not None
    assert PASSWORD not in raw
    assert "***" in raw
    long = trim_raw("x" * 2000)
    assert long is not None
    assert len(long) == RAW_MAX
    assert trim_raw("   \n ") is None
    assert trim_raw(None) is None
    assert trim_raw("a\n\n  b\tc") == "a b c"


def test_raw_masks_secret_pairs_too() -> None:
    raw = trim_raw("GET /x?password=hunter2&token=abc failed; Authorization: Bearer osp_secretvalue123")
    assert raw is not None
    assert "hunter2" not in raw
    assert "secretvalue123" not in raw


@pytest.mark.parametrize(
    ("problem", "code"),
    [
        ("deep endpoint not configured: state changes are not confirmed", "deep_not_configured"),
        ("deep endpoint down: state changes are not confirmed", "deep_down"),
        ("perception endpoint not configured: no heatmaps", "perception_not_configured"),
        ("perception endpoint not configured: no localization", "perception_not_configured"),
        ("perception endpoint down: no heatmaps", "perception_down"),
        ("perception unavailable: timeout", "perception_unavailable"),
        ("heatmaps unavailable: the model could not be loaded", "heatmaps_unavailable"),
        ("perception has no detector (cpu only): heatmap boxes only", "perception_no_detector"),
        ("something else entirely", "endpoint_note"),
    ],
)
def test_endpoint_problems_become_coded_notes(problem: str, code: str) -> None:
    note = note_for_problem(problem)
    assert note.code == code
    assert note.text


def test_notes_are_unique_by_code() -> None:
    notes = notes_for(
        [
            "perception endpoint not configured: no heatmaps",
            "perception endpoint not configured: no localization",
            "deep endpoint down: state changes are not confirmed",
        ]
    )
    assert [n.code for n in notes] == ["perception_not_configured", "deep_down"]


def test_terminal_causes() -> None:
    assert terminal_cause(False, "end of media").code == "ended"
    assert terminal_cause(False, "stopped by user").code == "stopped"
    failed = terminal_cause(True, "source failed after 3 restarts: SourceError: no frame")
    assert failed.code == "failed"
    assert failed.detail is not None
    assert "source stage" in failed.detail
    assert failed.raw == "source failed after 3 restarts: SourceError: no frame"


def test_status_out_followable_and_kind() -> None:
    def status(state: Lifecycle, mode: str, kind: str | None = "rtsp") -> StreamStatus:
        return StreamStatus("s", "r", RunMode(mode), state, None, {}, 0.0, 0.0, 0.0, None, source_kind=kind)

    live = StreamStatusOut.of(status(Lifecycle.RUNNING, "live"))
    assert (live.followable, live.source_kind) == (True, "rtsp")
    assert StreamStatusOut.of(status(Lifecycle.DEGRADED, "live")).followable is True
    assert StreamStatusOut.of(status(Lifecycle.STOPPED, "live")).followable is False
    assert StreamStatusOut.of(status(Lifecycle.FAILED, "live")).followable is False
    assert StreamStatusOut.of(status(Lifecycle.RUNNING, "batch", "file")).followable is False
    assert StreamStatusOut.of(status(Lifecycle.RUNNING, "live", None)).source_kind is None


# --- a runtime whose source is down -------------------------------------------------------------


class Down:
    """A supervised live source: a few frames, then it reports `status` and waits."""

    supervises_stalls = True

    def __init__(self, status: SourceStatus) -> None:
        self._down = status
        self._frames = scene_frames(4)
        self._listener: StatusListener | None = None
        self.status = SourceStatus("connecting", "connecting")
        self.resume = asyncio.Event()
        self.closed = False

    @property
    def live(self) -> bool:
        return True

    def set_status_listener(self, listener: StatusListener | None) -> None:
        self._listener = listener

    def _set(self, status: SourceStatus) -> None:
        self.status = status
        if self._listener is not None:
            self._listener(status)

    async def frames(self) -> AsyncIterator[Frame]:
        self._set(SourceStatus("running"))
        for i, frame in enumerate(self._frames):
            if self.closed:
                return
            if i == 2:
                self._set(self._down)
                await self.resume.wait()
                self._set(SourceStatus("running"))
            await asyncio.sleep(0.01)
            yield frame

    async def close(self) -> None:
        self.closed = True


async def degraded_status(
    executors: Executors, source: Down, problems: Sequence[str] = ()
) -> tuple[StreamRuntime, StreamStatus]:
    stream, asks = stream_and_asks((RED,))
    deps = make_deps(TruthBackend(), executors=executors, optional_problems=lambda specs: list(problems))
    statuses = deps.bus.subscribe(status_topic(stream.id))
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream, RunMode.LIVE),
        asks=runtime_asks(asks),
        source_factory=lambda start: source,
        deps=deps,
        config=replace(FAST_CONFIG, stall_s=0.1),
        source_kind="rtsp",
    )
    await runtime.start()
    while True:
        status: StreamStatus = await asyncio.wait_for(statuses.get(), 5)
        # the endpoint notes alone make the run degraded first; wait for the source's cause
        if status.state is Lifecycle.DEGRADED and status.cause.code != "reduced":
            return runtime, status


async def test_source_cause_is_the_code_and_endpoint_notes_stay_apart(executors: Executors) -> None:
    down = Down(SourceStatus("degraded", "auth_failed", FFMPEG_DUMP, 2, 60.0))
    notes = [
        "perception endpoint not configured: no heatmaps",
        "deep endpoint not configured: state changes are not confirmed",
    ]
    runtime, status = await degraded_status(executors, down, notes)
    try:
        assert status.cause.code == "auth_failed"
        assert [n.code for n in status.cause.notes] == ["perception_not_configured", "deep_not_configured"]
        out = StreamStatusOut.of(status)
        assert out.reason_code == "auth_failed"
        assert out.detail == "The camera refused the user name or password."
        assert out.raw is not None
        assert "401 Unauthorized" in out.raw
        assert [n.code for n in out.notes] == ["perception_not_configured", "deep_not_configured"]
        assert out.followable is True
        assert out.source_kind == "rtsp"
        # the old one-line reason is unchanged: the cause and the endpoint lines mixed
        assert out.reason is not None
        assert out.reason.startswith("source auth_failed")
        assert "perception endpoint not configured" in out.reason
        # nothing secret anywhere, and the sentence is not an ffmpeg dump
        blob = out.model_dump_json()
        assert PASSWORD not in blob
        assert out.detail is not None
        assert "0x" not in out.detail
        assert "rtsp" not in out.detail
        assert out.raw is not None
        assert len(out.raw) <= RAW_MAX
    finally:
        down.resume.set()
        await runtime.stop()


@pytest.mark.parametrize(
    ("reason", "sentence"),
    [
        ("unreachable", "The camera cannot be reached."),
        ("stalled", "The camera stopped sending frames."),
        ("bad_stream", "The camera sends video that cannot be decoded."),
    ],
)
async def test_each_source_reason_has_its_sentence(executors: Executors, reason: str, sentence: str) -> None:
    down = Down(SourceStatus("degraded", reason, "Connection refused", 1, 1.0))
    runtime, status = await degraded_status(executors, down)
    try:
        assert (status.cause.code, status.cause.detail) == (reason, sentence)
        assert status.cause.notes == ()
        assert status.cause.raw == "Connection refused"
    finally:
        down.resume.set()
        await runtime.stop()


async def test_only_notes_is_a_reduced_run_and_a_stop_is_a_cause(executors: Executors) -> None:
    down = Down(SourceStatus("degraded", "unreachable", "x"))
    down.resume.set()  # never actually down for long
    stream, asks = stream_and_asks((RED,))
    deps = make_deps(
        TruthBackend(delay_s=0.01),
        executors=executors,
        optional_problems=lambda specs: ["deep endpoint down: state changes are not confirmed"],
    )
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream, RunMode.LIVE),
        asks=runtime_asks(asks),
        source_factory=lambda start: Down(SourceStatus("running")),
        deps=deps,
        config=FAST_CONFIG,
    )
    await runtime.start()
    for _ in range(300):
        if runtime.state is Lifecycle.DEGRADED:
            break
        await asyncio.sleep(0.01)
    status = runtime.status()
    assert status.cause.code == "reduced"
    assert [n.code for n in status.cause.notes] == ["deep_down"]
    final = await runtime.stop("stopped by user")
    assert final.cause.code == "stopped"
    assert final.cause.notes == ()


async def degraded_runtime(executors: Executors, problems: list[str]) -> tuple[StreamRuntime, StreamStatus]:
    stream, asks = stream_and_asks((RED,))
    deps = make_deps(
        TruthBackend(delay_s=0.01), executors=executors, optional_problems=lambda specs: problems
    )
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream, RunMode.LIVE),
        asks=runtime_asks(asks),
        source_factory=lambda start: Down(SourceStatus("running")),
        deps=deps,
        config=FAST_CONFIG,
    )
    await runtime.start()
    for _ in range(300):
        if runtime.state is Lifecycle.DEGRADED:
            break
        await asyncio.sleep(0.01)
    return runtime, runtime.status()


@pytest.mark.parametrize(
    ("problem", "healthy"),
    [
        ("deep endpoint not configured: state changes are not confirmed", True),
        ("perception endpoint not configured: no heatmaps", True),
        ("perception has no detector (cpu only): heatmap boxes only", True),
        ("deep endpoint down: state changes are not confirmed", False),
        ("perception endpoint down: no heatmaps", False),
        ("perception unavailable: timeout", False),
        ("something else entirely", False),
    ],
)
async def test_degraded_only_for_optional_services_is_healthy(
    executors: Executors, problem: str, healthy: bool
) -> None:
    runtime, status = await degraded_runtime(executors, [problem])
    out = StreamStatusOut.of(status)
    assert (out.state, out.reason_code) == ("degraded", "reduced")  # the state machine is unchanged
    assert out.healthy is healthy
    await runtime.stop()


async def test_a_mixed_set_of_notes_is_not_healthy_and_running_is(executors: Executors) -> None:
    runtime, status = await degraded_runtime(
        executors,
        ["deep endpoint not configured: x", "perception endpoint down: y"],
    )
    assert StreamStatusOut.of(status).healthy is False
    await runtime.stop()
    runtime, _ = await degraded_runtime(executors, [])  # nothing missing: running, never degraded
    for _ in range(300):
        if runtime.state is Lifecycle.RUNNING:
            break
        await asyncio.sleep(0.01)
    assert StreamStatusOut.of(runtime.status()).healthy is True
    await runtime.stop()


def test_healthy_table_by_state_and_cause() -> None:
    other = Cause("unreachable", "x")
    assert is_healthy("running", Cause())
    assert not is_healthy("starting", Cause())
    assert not is_healthy("paused", Cause("fast_endpoint_down"))
    assert not is_healthy("stopped", Cause("stopped"))
    assert not is_healthy("failed", Cause("failed"))
    assert not is_healthy("idle", Cause())
    assert not is_healthy("degraded", other)
    assert not is_healthy(
        "degraded", Cause("high_detail_unavailable")
    )  # a set-up server that is not answering
    assert is_healthy("degraded", Cause("high_detail_not_configured"))  # nothing was ever set up
    assert is_healthy("degraded", Cause("reduced", notes=(HealthNote("deep_not_configured", "x"),)))
    assert not is_healthy("degraded", Cause("reduced", notes=(HealthNote("high_detail_unavailable", "x"),)))
    assert not is_healthy("degraded", Cause("reduced", notes=(HealthNote("disk_full", "x"),)))


async def test_a_restart_for_changed_asks_has_its_own_code(executors: Executors) -> None:
    assert terminal_cause(False, ASKS_CHANGED).code == "asks_changed"
    assert terminal_cause(True, ASKS_CHANGED).code == "failed"  # a real failure is never relabelled
    runtime, _ = await degraded_runtime(executors, [])
    final = await runtime.stop(ASKS_CHANGED)
    out = StreamStatusOut.of(final)
    assert (out.state, out.reason, out.reason_code) == ("stopped", ASKS_CHANGED, "asks_changed")
    assert out.detail == "Restarting with the changed asks."


# --- the monitor ---------------------------------------------------------------------------------


async def test_monitor_health_carries_the_same_fields(executors: Executors) -> None:
    down = Down(SourceStatus("degraded", "unreachable", f"Connection refused to {URL}", 1, 5.0))
    rig = Rig(FakeClock())
    rig.monitors.source_factory = lambda stream: lambda start: down
    try:
        stream = await camera(rig.store)
        await rig.monitors.reconcile()
        for _ in range(300):
            runtime = rig.manager.runtime(stream.id)
            if runtime is not None and runtime.state is Lifecycle.DEGRADED:
                break
            await asyncio.sleep(0.01)
        assert running(rig, stream.id)
        async with rig.store.unit_of_work() as uow:
            asks = await uow.asks.list_for_stream(stream.id)
        health = rig.monitors.health(stream, None, asks)
        assert health.state == "degraded"
        assert health.reason == "unreachable"
        assert health.detail == "The camera cannot be reached."
        assert health.raw is not None
        assert PASSWORD not in health.raw
        assert "Connection refused" in health.raw
        assert isinstance(health.notes, tuple)
    finally:
        down.resume.set()
        await rig.close()


async def test_monitor_health_codes_when_nothing_runs() -> None:
    rig = Rig(FakeClock())
    try:
        off = await camera(rig.store, enabled=False)
        assert rig.monitors.health(off, None, []).reason is None
        bare = await camera(rig.store)
        health = rig.monitors.health(bare, None, [])
        assert (health.reason, health.detail) == ("no_asks", "No enabled asks.")
        assert health.notes == ()
        assert health.raw is None
    finally:
        await rig.close()


def test_cause_is_a_value() -> None:
    assert Cause("a", "b", None, (HealthNote("c", "d"),)) == Cause("a", "b", None, (HealthNote("c", "d"),))


# --- links: pages and offline feeds ---------------------------------------------------------------

LINK_CODES = [
    "resolver_missing",
    "resolver_failed",
    "resolver_timeout",
    "resolver_busy",
    "resolver_rate_limited",
    "unsupported_link",
    "site_not_allowed",
    "feed_ended",
    "feed_scheduled",
    "feed_not_live",
    "feed_private",
    "feed_removed",
    "feed_geo_blocked",
    "feed_login_required",
    "no_live_format",
    "link_expired",
]


@pytest.mark.parametrize("code", LINK_CODES)
async def test_a_feed_problem_has_its_own_code_and_a_plain_sentence(executors: Executors, code: str) -> None:
    sentence = source_detail(code)
    assert sentence != source_detail("no-such-code")  # not the generic fallback
    assert sentence.endswith((".", "soon."))
    assert "ffmpeg" not in sentence.lower()
    source = Down(SourceStatus("degraded", code, "ERROR: [x] gone", 1, 30.0))
    runtime, status = await degraded_status(executors, source)
    try:
        assert status.cause.code == code
        assert status.cause.detail == sentence
        assert status.cause.raw == "ERROR: [x] gone"
        out = StreamStatusOut.of(status)
        assert (out.reason_code, out.detail) == (code, sentence)
    finally:
        source.resume.set()
        await runtime.stop()


def test_a_missing_resolver_says_how_to_enable_it() -> None:
    assert "openspan03[webcams]" in source_detail("resolver_missing")


def test_the_camera_sentences_are_unchanged() -> None:
    assert source_detail("unreachable") == "The camera cannot be reached."
    assert source_detail("blocked") == "This address is not allowed by the camera URL policy."


# --- every problem that makes a stream `degraded` says what it is ------------------------------------

_DISK = HealthNote("disk_full", "The data disk is full (1 MB free): new frames are skipped.", "ENOSPC")


async def _degraded_with(
    executors: Executors,
    problems: list[str],
    notes: list[HealthNote] | None = None,
    *,
    deep_slow: bool = False,
) -> tuple[StreamRuntime, StreamStatus]:
    stream, asks = stream_and_asks((RED,))
    deps = make_deps(
        TruthBackend(delay_s=0.01),
        executors=executors,
        optional_problems=lambda specs: problems,
        optional_notes=(lambda specs: notes) if notes is not None else None,
    )
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=new_run(stream, RunMode.LIVE),
        asks=runtime_asks(asks),
        source_factory=lambda start: Down(SourceStatus("running")),
        deps=deps,
        config=replace(FAST_CONFIG, deep_note_ttl_s=3600.0),
    )
    await runtime.start()
    if deep_slow:
        runtime._deep_missed("no answer within 6 s")
    for _ in range(300):
        if runtime.state is Lifecycle.DEGRADED:
            break
        await asyncio.sleep(0.01)
    return runtime, runtime.status()


@pytest.mark.parametrize(
    ("problems", "notes", "deep_slow", "cause", "note_codes", "healthy"),
    [
        # the deep model missed its deadline: said as itself, not as `reduced`
        ([], None, True, "deep_endpoint_slow", [], False),
        # a full disk: said as itself
        (["data disk full: frames are not being kept"], [_DISK], False, "disk_full", [], False),
        # a worse cause stays the cause, the others are notes beside it
        (
            ["data disk full: x", "deep endpoint down: x"],
            [_DISK],
            True,
            "disk_full",
            ["deep_endpoint_slow"],
            False,
        ),
        # an optional part that is not set up or is down is what `reduced` says
        (["deep endpoint not configured: x"], None, False, "reduced", ["deep_not_configured"], True),
        (["deep endpoint down: x"], None, False, "reduced", ["deep_down"], False),
        (
            ["perception endpoint not configured: x"],
            None,
            False,
            "reduced",
            ["perception_not_configured"],
            True,
        ),
        (["perception endpoint down: x"], None, False, "reduced", ["perception_down"], False),
        (["perception unavailable: timeout"], None, False, "reduced", ["perception_unavailable"], False),
        (["perception has no detector (cpu only)"], None, False, "reduced", ["perception_no_detector"], True),
        # slow deep model beside a missing optional part: slow is the cause, the part a note
        (["perception endpoint down: x"], None, True, "deep_endpoint_slow", ["perception_down"], False),
    ],
)
async def test_every_problem_that_degrades_a_stream_has_a_truthful_cause(  # noqa: PLR0917
    executors: Executors,
    problems: list[str],
    notes: list[HealthNote] | None,
    deep_slow: bool,
    cause: str,
    note_codes: list[str],
    healthy: bool,
) -> None:
    runtime, status = await _degraded_with(executors, problems, notes, deep_slow=deep_slow)
    assert status.cause.code == cause
    assert [n.code for n in status.cause.notes] == note_codes
    assert StreamStatusOut.of(status).healthy is healthy
    await runtime.stop()


async def test_the_deep_cause_is_the_sentence_for_people_and_goes_after_the_ttl(executors: Executors) -> None:
    runtime, status = await _degraded_with(executors, [], deep_slow=True)
    assert status.cause.detail == DEEP_SLOW_DETAIL
    assert "fewer features" not in str(status.cause.detail)
    assert status.cause.raw == "no answer within 6 s"
    runtime._deep_answered()  # the next answered confirmation clears it
    for _ in range(300):
        if runtime.state is Lifecycle.RUNNING:
            break
        await asyncio.sleep(0.01)
    assert runtime.state is Lifecycle.RUNNING
    await runtime.stop()
