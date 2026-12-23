import os
import stat
from datetime import date
from pathlib import Path

import pytest

from openspan03.adapters.persistence.crypto import SecretBox, load_or_create_key
from openspan03.adapters.persistence.db import _next_month, async_url, include_name, partition_name
from openspan03.adapters.persistence.tables import Vector
from openspan03.errors import ConfigError


def test_async_url() -> None:
    assert async_url("postgresql://u@h/db") == "postgresql+asyncpg://u@h/db"
    assert async_url("postgresql+asyncpg://u@h/db") == "postgresql+asyncpg://u@h/db"


def test_partition_names_and_months() -> None:
    assert partition_name(date(2026, 3, 1)) == "decisions_y2026m03"
    assert _next_month(date(2026, 12, 1)) == date(2027, 1, 1)
    assert _next_month(date(2026, 1, 1)) == date(2026, 2, 1)


def test_key_file_created_0600_and_reused(tmp_path: Path) -> None:
    path = tmp_path / "secret.key"
    key = load_or_create_key(path)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert load_or_create_key(path) == key


def test_a_new_key_file_is_synced_with_its_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The database holds rows encrypted with it: a power cut must not lose a key just made.
    synced: list[str] = []
    real = os.fsync

    def fsync(fd: int) -> None:
        synced.append(os.readlink(f"/proc/self/fd/{fd}"))
        real(fd)

    monkeypatch.setattr(os, "fsync", fsync)
    path = tmp_path / "secret.key"
    load_or_create_key(path)
    assert synced == [str(path), str(tmp_path)]
    synced.clear()
    load_or_create_key(path)  # an existing key is only read
    assert synced == []


def test_key_file_readable_by_others_is_warned_about(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "secret.key"
    load_or_create_key(path)
    path.chmod(0o644)
    with caplog.at_level("WARNING"):
        load_or_create_key(path)
    assert "0644" in caplog.text
    assert "chmod 600" in caplog.text


def test_bad_key_file(tmp_path: Path) -> None:
    path = tmp_path / "secret.key"
    path.write_text("not a key")
    with pytest.raises(ConfigError, match="SECRET_KEY_FILE"):
        load_or_create_key(path)


def test_secret_box_round_trip_and_wrong_key(tmp_path: Path) -> None:
    box = SecretBox(load_or_create_key(tmp_path / "a"))
    token = box.encrypt("rtsp://u:pw-hunter2@cam/1")
    assert "hunter2" not in token  # long enough not to turn up in the base64 by chance
    assert box.decrypt(token) == "rtsp://u:pw-hunter2@cam/1"
    other = SecretBox(load_or_create_key(tmp_path / "b"))
    with pytest.raises(ConfigError, match="wrong key"):
        other.decrypt(token)


def test_vector_type_text_form() -> None:
    v = Vector(3)
    assert v.get_col_spec() == "vector(3)"
    assert Vector().get_col_spec() == "vector"
    bind = v.bind_processor(None)  # type: ignore[arg-type]  # the processors ignore the dialect
    result = v.result_processor(None, None)  # type: ignore[arg-type]  # the processors ignore the dialect
    assert bind(None) is None
    assert bind([1, 0.5, -2]) == "[1.0,0.5,-2.0]"
    assert result(None) is None
    assert result("[1,0.5,-2]") == [1.0, 0.5, -2.0]
    assert result("[]") == []


def test_include_name_skips_partitions() -> None:
    assert not include_name("decisions_default", "table", {})
    assert include_name("decisions", "table", {})
    assert include_name("decisions_default_idx", "index", {})
