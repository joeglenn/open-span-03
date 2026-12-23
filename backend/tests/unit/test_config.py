import os
from pathlib import Path

import pytest

from openspan03.config import Settings, load_settings
from openspan03.errors import ConfigError

FAST = "http://inference-host:8101"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("OPENSPAN03_"):
            monkeypatch.delenv(key)


def test_no_address_is_required_any_more() -> None:
    """The app starts without a fast address: Settings > Models sets it (docs/providers.md)."""
    s = load_settings()
    assert s.fast_url is None
    assert s.deep_url is None


def test_the_fast_address_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENSPAN03_FAST_URL", FAST)
    s = load_settings()
    assert str(s.fast_url) == FAST
    assert s.deep_url is None
    assert s.perception_url is None
    assert s.embed_url is None
    assert s.inference_key_file is None
    assert s.database_url.startswith("postgresql+asyncpg://")
    assert s.data_dir == Path("/data")


def test_all_settings_from_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    key = tmp_path / "key"
    key.write_text("secret-token\n")
    monkeypatch.setenv("OPENSPAN03_FAST_URL", FAST)
    monkeypatch.setenv("OPENSPAN03_DEEP_URL", "http://inference-host:8102")
    monkeypatch.setenv("OPENSPAN03_PERCEPTION_URL", "http://inference-host:8103")
    monkeypatch.setenv("OPENSPAN03_EMBED_URL", "http://inference-host:8104")
    monkeypatch.setenv("OPENSPAN03_INFERENCE_KEY_FILE", str(key))
    monkeypatch.setenv("OPENSPAN03_DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/x")
    monkeypatch.setenv("OPENSPAN03_DATA_DIR", str(tmp_path))
    s = load_settings()
    assert str(s.deep_url) == "http://inference-host:8102"
    assert str(s.perception_url) == "http://inference-host:8103"
    assert str(s.embed_url) == "http://inference-host:8104"
    assert s.inference_key_file == key
    assert s.inference_key() == "secret-token"
    assert s.database_url == "postgresql+asyncpg://u:p@db:5432/x"
    assert s.data_dir == tmp_path


def test_no_key_file_means_no_key() -> None:
    assert Settings(fast_url=FAST).inference_key() is None


@pytest.mark.parametrize(
    ("env", "value"),
    [
        ("OPENSPAN03_FAST_URL", "not a url"),
        ("OPENSPAN03_DEEP_URL", "ftp://inference-host:8102"),
        ("OPENSPAN03_DATABASE_URL", "mysql://nope"),
        ("OPENSPAN03_LOG_LEVEL", "loud"),
    ],
)
def test_invalid_value_names_the_setting(monkeypatch: pytest.MonkeyPatch, env: str, value: str) -> None:
    monkeypatch.setenv("OPENSPAN03_FAST_URL", FAST)
    monkeypatch.setenv(env, value)
    with pytest.raises(ConfigError) as info:
        load_settings()
    assert info.value.setting == env
    assert env in str(info.value)


def test_log_level_is_read_in_any_case(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENSPAN03_LOG_LEVEL", "debug")
    assert load_settings().log_level == "DEBUG"


def test_missing_key_file_is_a_config_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OPENSPAN03_FAST_URL", FAST)
    monkeypatch.setenv("OPENSPAN03_INFERENCE_KEY_FILE", str(tmp_path / "absent"))
    with pytest.raises(ConfigError) as info:
        load_settings()
    assert info.value.setting == "OPENSPAN03_INFERENCE_KEY_FILE"


def test_empty_key_file_means_no_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    key = tmp_path / "key"
    key.write_text("  \n")
    monkeypatch.setenv("OPENSPAN03_FAST_URL", FAST)
    monkeypatch.setenv("OPENSPAN03_INFERENCE_KEY_FILE", str(key))
    assert load_settings().inference_key() is None


def test_key_is_not_in_repr(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    key = tmp_path / "key"
    key.write_text("secret-token")
    monkeypatch.setenv("OPENSPAN03_FAST_URL", FAST)
    monkeypatch.setenv("OPENSPAN03_INFERENCE_KEY_FILE", str(key))
    assert "secret-token" not in repr(load_settings())


def test_the_high_detail_server_is_optional_and_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENSPAN03_FAST_URL", FAST)
    assert load_settings().fast_hd_url is None
    monkeypatch.setenv("OPENSPAN03_FAST_HD_URL", "http://inference-host:8105/")
    assert load_settings().fast_hd_url == "http://inference-host:8105"
    monkeypatch.setenv("OPENSPAN03_FAST_HD_URL", "ftp://nope")
    with pytest.raises(ConfigError) as info:
        load_settings()
    assert info.value.setting == "OPENSPAN03_FAST_HD_URL"
