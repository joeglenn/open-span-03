# ruff: noqa: PT018
"""Finding F10: a full data disk shows on the stream (note `disk_full`) within a beat, clears when
writes work again, and system status shows free space with a warning before it is full."""

from __future__ import annotations

import errno
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.storage import disk_frames
from openspan03.adapters.storage.disk_frames import DiskFrameStore, WriteState
from openspan03.clock import FakeClock
from openspan03.config import Settings, load_settings
from openspan03.errors import ConfigError
from openspan03.services.executors import Executors
from openspan03.services.storage_health import DiskUsage, StorageConfig, StorageHealth, human_bytes
from openspan03.services.stream_manager import EndpointView
from openspan03.services.stream_runtime import Lifecycle
from tests.runtime_support import TruthBackend
from tests.unit.api_support import Api, make_api
from tests.unit.test_stream_runtime import run_scene

MB = 1_000_000


class FakeWrites:
    def __init__(self) -> None:
        self.state = WriteState(0, None, None)

    def write_state(self) -> WriteState:
        return self.state


def health(writes: FakeWrites, clock: FakeClock, free_mb: int = 50, total_mb: int = 1000, **config: Any):
    h = StorageHealth(
        writes,
        clock,
        Path("/data/frames"),
        StorageConfig(**config),
        gauge=lambda p: DiskUsage(total_mb * MB, free_mb * MB),
    )
    return h


async def test_the_note_names_the_code_the_free_space_and_what_is_skipped() -> None:
    writes, clock = FakeWrites(), FakeClock()
    h = health(writes, clock, free_mb=3, total_mb=160)
    await h.refresh()
    assert h.note() is None and h.problem() is None
    writes.state = WriteState(412, clock.monotonic(), None)
    note = h.note()
    assert note is not None
    assert note.code == "disk_full"
    assert "3.0 MB free of 160 MB" in note.text
    assert "frames are skipped" in note.text and "analysis goes on" in note.text
    assert note.raw is not None and "ENOSPC" in note.raw and "412" in note.raw
    assert h.problem() == "data disk full: frames are not being kept"


async def test_it_clears_when_a_write_worked_and_three_seconds_passed() -> None:
    writes, clock = FakeWrites(), FakeClock()
    h = health(writes, clock)
    writes.state = WriteState(1, 10.0, None)
    clock.advance(10)
    assert h.writes_failing()
    writes.state = WriteState(1, 10.0, 11.0)  # a write worked after the failure
    clock.advance(1.5)  # monotonic is 11.5: 1.5 s after the failure
    assert h.writes_failing(), "debounced: a disk at the edge must not flap"
    clock.advance(2)
    assert not h.writes_failing()
    writes.state = WriteState(2, 14.0, 11.0)  # full again
    assert h.writes_failing()


async def test_status_warns_before_the_disk_is_full() -> None:
    writes, clock = FakeWrites(), FakeClock()
    assert health(writes, clock).snapshot().level == "unknown"
    ok = health(writes, clock, free_mb=300)
    await ok.refresh()
    assert ok.snapshot().level == "ok"
    low = health(writes, clock, free_mb=99)  # 9.9 % free of 1000 MB: under the 10 % warning
    await low.refresh()
    snap = low.snapshot()
    assert snap.level == "low"
    assert (snap.warn_free_percent, snap.low_water_percent, snap.high_water_percent) == (10.0, 5.0, 8.0)
    assert snap.free_percent == 9.9
    writes.state = WriteState(5, clock.monotonic(), None)
    assert low.snapshot().level == "full"
    assert low.snapshot().frames_skipped == 5


def test_marks_must_be_in_order() -> None:
    with pytest.raises(ValueError, match="low-water"):
        StorageConfig(low_water_percent=9, high_water_percent=8)
    with pytest.raises(ValueError, match="low-water"):
        StorageConfig(warn_free_percent=7, high_water_percent=8)
    with pytest.raises(ValueError, match="positive"):
        StorageConfig(check_s=0)


def test_the_settings_check_the_marks_and_name_them(monkeypatch: pytest.MonkeyPatch) -> None:
    s = Settings(fast_url="http://f")
    assert (s.disk_warn_free_percent, s.disk_low_water_percent, s.disk_high_water_percent) == (10, 5, 8)
    assert s.disk_emergency_sweep is True and s.disk_last_resort is False
    monkeypatch.setenv("OPENSPAN03_FAST_URL", "http://f")
    monkeypatch.setenv("OPENSPAN03_DISK_LOW_WATER_PERCENT", "9")
    with pytest.raises(ConfigError, match="LOW_WATER_PERCENT"):
        load_settings()


def test_human_bytes() -> None:
    assert [human_bytes(n) for n in (12, 3_200_000, 160_000_000, 2_500_000_000_000)] == [
        "12 B",
        "3.2 MB",
        "160 MB",
        "2500 GB",
    ]


# --- the frame store's record ---------------------------------------------------------------


def raising(code: int):
    def write(path: Path, data: bytes, mtime: float | None = None) -> None:
        raise OSError(code, "injected")

    return write


async def test_the_frame_store_records_failures_and_the_next_good_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    store = DiskFrameStore(tmp_path, clock=clock)
    assert store.write_state() == WriteState(0, None, None)
    real = disk_frames._write_atomic
    monkeypatch.setattr(disk_frames, "_write_atomic", raising(errno.ENOSPC))
    clock.advance(5)
    await store.put("run1", 0, b"x")
    assert store.write_state() == WriteState(1, 5.0, None)
    monkeypatch.setattr(disk_frames, "_write_atomic", real)
    clock.advance(1)
    await store.put("run1", 200, b"y")
    assert store.write_state() == WriteState(1, 5.0, 6.0)


# --- the streams -------------------------------------------------------------------------------


def test_every_stream_gets_the_problem_and_the_note_from_the_endpoint_view() -> None:
    writes, clock = FakeWrites(), FakeClock()
    h = health(writes, clock)
    view = EndpointView(None, storage=h)
    assert view.problems([]) == [] and view.notes([]) == []
    writes.state = WriteState(3, 0.0, None)
    assert view.problems([]) == ["data disk full: frames are not being kept"]
    assert [n.code for n in view.notes([])] == ["disk_full"]


@pytest.fixture
def executors() -> Iterator[Executors]:
    pools = Executors.create(image_threads=4, io_threads=2)
    yield pools
    pools.shutdown()


async def test_a_running_stream_shows_the_full_disk_and_drops_it_when_writes_work(
    executors: Executors, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real DiskFrameStore, a real runtime: the first 25 frames hit a full disk (ENOSPC), the
    rest are written. The status must go degraded with the `disk_full` note, and back to running."""
    clock = FakeClock()
    store = DiskFrameStore(tmp_path, clock=clock, executor=executors.io)
    real = disk_frames._write_atomic
    calls = {"n": 0}

    def write(path: Path, data: bytes, mtime: float | None = None) -> None:
        calls["n"] += 1
        clock.advance(0.2)
        if calls["n"] <= 25:
            raise OSError(errno.ENOSPC, "No space left on device")
        real(path, data, mtime)

    monkeypatch.setattr(disk_frames, "_write_atomic", write)
    h = StorageHealth(
        store, clock, tmp_path, StorageConfig(clear_after_s=0.5), gauge=lambda p: DiskUsage(160 * MB, 2 * MB)
    )
    await h.refresh()
    view = EndpointView(None, storage=h)
    _, (_, _, statuses), ids = await run_scene(
        executors,
        InMemoryStore(),
        TruthBackend(),
        frame_store=store,
        optional_problems=view.problems,
        optional_notes=view.notes,
    )
    assert ids["status"].state is Lifecycle.STOPPED
    assert store.write_failures == 25
    degraded = [s for s in statuses if s.state is Lifecycle.DEGRADED]
    assert degraded, [(s.state.value, s.reason) for s in statuses]
    first = degraded[0]
    assert "data disk full" in str(first.reason)
    assert first.cause.code == "disk_full"  # said as itself, not as "an optional part is missing"
    assert first.cause.notes == ()
    assert "2.0 MB free of 160 MB" in str(first.cause.detail)
    assert first.cause.raw and "ENOSPC" in first.cause.raw
    later = statuses[statuses.index(first) :]
    assert any(s.state is Lifecycle.RUNNING for s in later), "it clears once writes work again"


# --- the status route ----------------------------------------------------------------------------


def test_the_system_status_has_the_disk_and_its_thresholds(tmp_path: Path) -> None:
    store = InMemoryStore()
    client, backend = make_api(tmp_path, store)
    with client:
        Api(client, store, tmp_path, backend).login()
        body = client.get("/api/v1/system/status").json()
        storage = body["storage"]
        assert storage["level"] in {"ok", "low"}
        assert storage["total_bytes"] > 0 and storage["free_bytes"] > 0
        assert (
            storage["warn_free_percent"],
            storage["low_water_percent"],
            storage["high_water_percent"],
        ) == (
            10.0,
            5.0,
            8.0,
        )
        assert storage["writes_failing"] is False and storage["frames_skipped"] == 0
        assert storage["emergency"]["enabled"] is True and storage["emergency"]["last_resort"] is False
        assert storage["emergency"]["passes"] == 0 and storage["age"]["passes"] == 0
