"""The FrameStore contract against the on-disk frame ring."""

from __future__ import annotations

from pathlib import Path

import pytest

from openspan03.adapters.storage.disk_frames import DiskFrameStore
from openspan03.ports.storage import FrameStore
from tests.contract.suites.ports import FrameStoreContract


class TestDiskFrameStore(FrameStoreContract):
    @pytest.fixture(params=["disk"])
    def frame_store(self, tmp_path: Path) -> FrameStore:
        return DiskFrameStore(tmp_path / "frames")
