import ast
import io
import json
import logging
from pathlib import Path

import httpx
import pytest
from PIL import Image

from openspan03_mcp import cli, frames
from openspan03_mcp.config import Config, Secret, load_config
from openspan03_mcp.errors import OpenSpan03Error, problem_from, scrub

SRC = Path(__file__).resolve().parents[2] / "src" / "openspan03_mcp"


def test_secret_never_prints() -> None:
    s = Secret("osp_topsecret")
    assert "topsecret" not in repr(s) and "topsecret" not in str(s) and "topsecret" not in f"{s!r} {s}"
    c = Config(token=s, http_token=Secret("httpsecret"))
    assert "topsecret" not in repr(c) and "httpsecret" not in repr(c)
    assert s.reveal() == "osp_topsecret" and bool(s) and not Secret("")


def test_token_from_file_beats_env_and_flags_beat_env(tmp_path: Path) -> None:
    f = tmp_path / "t"
    f.write_text("  osp_fromfile\n")
    cfg = load_config(
        token_file=str(f),
        env={"OPENSPAN03_API_TOKEN": "osp_fromenv", "OPENSPAN03_URL": "http://env.example:1/"},
    )
    assert cfg.token.reveal() == "osp_fromfile" and cfg.base_url == "http://env.example:1"
    cfg = load_config(
        url="https://flag.example",
        env={"OPENSPAN03_API_TOKEN": "osp_fromenv", "OPENSPAN03_URL": "http://env.example"},
    )
    assert cfg.token.reveal() == "osp_fromenv" and cfg.base_url == "https://flag.example"


def test_bad_settings_are_refused_in_plain_words(tmp_path: Path) -> None:
    with pytest.raises(OpenSpan03Error, match="No API token"):
        load_config(env={})
    with pytest.raises(OpenSpan03Error, match="Cannot read"):
        load_config(token_file=str(tmp_path / "nope"), env={})
    empty = tmp_path / "empty"
    empty.write_text("\n")
    with pytest.raises(OpenSpan03Error, match="empty"):
        load_config(token_file=str(empty), env={})
    with pytest.raises(OpenSpan03Error, match="http://"):
        load_config(url="ftp://x", env={"OPENSPAN03_API_TOKEN": "t"})
    with pytest.raises(OpenSpan03Error, match="not a number"):
        load_config(env={"OPENSPAN03_API_TOKEN": "t", "OPENSPAN03_MCP_PORT": "x"})
    with pytest.raises(OpenSpan03Error, match="max-wait"):
        load_config(max_wait_s=0, env={"OPENSPAN03_API_TOKEN": "t"})
    with pytest.raises(OpenSpan03Error, match="frame-max-px"):
        load_config(frame_max_px=10, env={"OPENSPAN03_API_TOKEN": "t"})


def test_http_beyond_this_machine_needs_its_own_token(tmp_path: Path) -> None:
    env = {"OPENSPAN03_API_TOKEN": "t"}
    with pytest.raises(OpenSpan03Error, match="own"):
        load_config(transport="http", host="0.0.0.0", env=env)
    token = tmp_path / "h"
    token.write_text("bearer-secret\n")
    cfg = load_config(transport="http", host="0.0.0.0", http_token_file=str(token), env=env)
    assert cfg.exposed and cfg.http_token.reveal() == "bearer-secret"
    assert not load_config(transport="http", env=env).exposed  # 127.0.0.1 by default
    assert load_config(env=env).host == "127.0.0.1"


def test_tls_settings() -> None:
    env = {"OPENSPAN03_API_TOKEN": "t"}
    assert load_config(env=env).tls_verify is True
    assert load_config(insecure=True, env=env).tls_verify is False
    assert load_config(env={**env, "OPENSPAN03_TLS_VERIFY": "false"}).tls_verify is False
    assert load_config(ca_bundle="/x/ca.pem", env=env).tls_verify == "/x/ca.pem"
    assert (
        load_config(read_only=True, env=env).read_only
        and load_config(env={**env, "OPENSPAN03_MCP_READ_ONLY": "1"}).read_only
    )


def test_scrub_removes_credentials() -> None:
    text = scrub(
        "failed rtsp://admin:hunter2@192.0.2.5/x with Authorization: Bearer abc.def and osp_AbCdEf123456789 and mytoken",
        ("mytoken",),
    )
    assert "hunter2" not in text and "abc.def" not in text and "AbCdEf" not in text and "mytoken" not in text
    assert "rtsp://***@192.0.2.5/x" in text


def test_problem_text_uses_the_code_in_plain_words() -> None:
    err = problem_from(
        422,
        {
            "code": "request.invalid",
            "title": "Invalid",
            "detail": "x",
            "errors": [{"loc": ["body", "uri"], "msg": "bad scheme"}],
        },
    )
    assert str(err).startswith("request.invalid:") and "uri: bad scheme" in str(err) and err.status == 422
    unknown = problem_from(500, "<html>")
    assert unknown.code == "http.500"
    assert "Retry after 7" in str(problem_from(429, {"code": "link.rate_limited", "title": "t"}, "7"))


async def test_bearer_guard() -> None:
    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    guarded = cli.BearerGuard(inner, "s3cret")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=guarded), base_url="http://t") as c:
        assert (await c.get("/mcp")).status_code == 401
        assert (await c.get("/mcp", headers={"Authorization": "Bearer wrong"})).status_code == 401
        assert (await c.get("/mcp", headers={"Authorization": "Basic s3cret"})).status_code == 401
        assert (await c.get("/mcp", headers={"Authorization": "Bearer "})).status_code == 401
        ok = await c.get("/mcp", headers={"Authorization": "Bearer s3cret"})
        assert ok.status_code == 200 and ok.text == "ok"
        assert (await c.get("/mcp")).headers["www-authenticate"] == "Bearer"


def test_log_records_are_redacted() -> None:
    record = logging.LogRecord("x", logging.ERROR, "f", 1, "token %s leaked", ("osp_abc1234567890",), None)
    assert cli.RedactFilter(("osp_abc1234567890",)).filter(record)
    assert "osp_abc" not in record.getMessage()


def test_cli_reports_bad_config_and_never_prints_the_token(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OPENSPAN03_API_TOKEN", raising=False)
    monkeypatch.delenv("OPENSPAN03_API_TOKEN_FILE", raising=False)
    assert cli.main([]) == 2
    assert "No API token" in capsys.readouterr().err
    monkeypatch.setenv("OPENSPAN03_API_TOKEN", "osp_neverprinted12345")
    assert cli.main(["--transport", "http", "--host", "0.0.0.0"]) == 2
    err = capsys.readouterr().err
    assert "osp_neverprinted" not in err and "bearer token" in err
    with pytest.raises(SystemExit) as stop:
        cli.main(["--version"])
    assert stop.value.code == 0


async def test_check_command_prints_a_summary_without_the_token(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.unit.fake_api import TOKEN, FakeApi

    fake = FakeApi()
    real = httpx.AsyncClient

    def patched(*args: object, **kwargs: object) -> httpx.AsyncClient:
        kwargs["transport"] = fake.transport()
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("openspan03_mcp.client.httpx.AsyncClient", patched)
    assert await cli.check(Config(base_url="http://api.test", token=Secret(TOKEN), read_only=True)) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {
        "ok": True,
        "openspan03_version": "1.2.3",
        "signed_in_as": "admin",
        "via": "token",
        "token_scope": "write (server does not report a scope)",
        "read_only": True,
        "api": "basic (older server: some calls take more requests)",
    }
    fake.auth_ok = False
    assert await cli.check(Config(base_url="http://api.test", token=Secret(TOKEN))) == 1
    err = capsys.readouterr().err
    assert "FAILED" in err and TOKEN not in err


def test_the_package_imports_nothing_from_the_backend() -> None:
    """A thin client: it may use the HTTP API only, so it can run on any machine."""
    offenders = []
    for path in SRC.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else []
            )
            offenders += [
                f"{path.name}: {n}"
                for n in names
                if n == "openspan03" or n.startswith(("openspan03.", "sqlalchemy", "asyncpg", "alembic"))
            ]
    assert offenders == []


def jpeg_of(w: int, h: int) -> bytes:
    out = io.BytesIO()
    Image.effect_noise((w, h), 80).convert("RGB").save(out, format="JPEG", quality=95)
    return out.getvalue()


def test_frames_downscale_keeps_aspect_and_bounds_size() -> None:
    big = jpeg_of(3000, 2000)
    pic = frames.prepare(big, 800)
    assert (pic.width, pic.height) == (800, 533) and (pic.original_width, pic.original_height) == (3000, 2000)
    assert len(pic.jpeg) <= frames.MAX_JPEG_BYTES
    small = frames.prepare(jpeg_of(300, 200), 800)
    assert (small.width, small.height) == (300, 200)  # never upscaled
    with pytest.raises(OpenSpan03Error, match="readable picture"):
        frames.prepare(b"garbage", 800)
    with pytest.raises(OpenSpan03Error, match="readable picture"):
        frames.prepare(b"", 800)


def test_frames_refuse_picture_bombs() -> None:
    bomb = io.BytesIO()
    Image.new("L", (9000, 9000)).save(bomb, format="PNG")  # 81 megapixels
    with pytest.raises(OpenSpan03Error, match="readable picture"):
        frames.prepare(bomb.getvalue(), 800)


def test_bad_heatmap_data_is_ignored_not_fatal() -> None:
    pic = frames.prepare(jpeg_of(100, 100), 100, boxes=[[0, 0, 2, 2], [1, 2, 3]], grid=(4, 4, b"not zlib"))
    assert pic.width == 100
