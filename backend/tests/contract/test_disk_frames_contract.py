"""The FrameStore contract against the on-disk frame ring."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from openspan03.adapters.storage.disk_frames import DiskFrameStore
from openspan03.clock import Clock
from openspan03.ports.storage import FrameStore
from tests.contract.suites.ports import FrameStoreContract


class TestDiskFrameStore(FrameStoreContract):
    @pytest.fixture(params=["disk"])
    def frame_store(self, tmp_path: Path) -> FrameStore:
        return DiskFrameStore(tmp_path / "frames")

    @pytest.fixture
    def frame_store_with_clock(self, tmp_path: Path) -> Callable[[Clock], FrameStore]:
        return lambda clock: DiskFrameStore(tmp_path / "aged", clock=clock)
