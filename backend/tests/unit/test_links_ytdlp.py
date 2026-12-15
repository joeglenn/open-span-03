"""The yt-dlp adapter: argument list, isolation of the child, reading its answer, scrubbing.

A small Python script stands in for yt-dlp where the logic is exact (output cap, deadline,
environment, error mapping). The last test runs the real yt-dlp when it is installed
(the dev image has the `webcams` extra): its option syntax and its refusal of a link no
site extractor knows, without any network.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from openspan03.adapters.links import ytdlp
from openspan03.adapters.links.scrub import host_label, scrub_resolved
from openspan03.adapters.links.ytdlp import (
    YtdlpOptions,
    YtdlpResolver,
    classify_error,
    expiry_of,
    parse_info,
    pick_format,
)
from openspan03.ports.links import LinkProblem

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
TOKEN_URL = "https://manifest.example/api/manifest/hls_playlist/expire/1796817600/id/abcdefghijklmnop/index.m3u8?sig=SECRETSIG123"


def fmt(
    fid: str,
    w: int | None,
    h: int | None,
    *,
    proto: str = "m3u8_native",
    acodec: str = "mp4a",
    tbr: float = 500.0,
    **kw: Any,
) -> dict[str, Any]:
    return {
        "format_id": fid,
        "url": f"https://m.example/{fid}/index.m3u8",
        "protocol": proto,
        "width": w,
        "height": h,
        "vcodec": "avc1",
        "acodec": acodec,
        "tbr": tbr,
        **kw,
    }


LADDER = [
    fmt("144", 256, 144),
    fmt("240", 426, 240),
    fmt("360", 640, 360),
    fmt("480", 854, 480),
    fmt("720", 1280, 720),
]


def info(**kw: Any) -> dict[str, Any]:
    return {
        "extractor_key": "Youtube",
        "title": "A harbour",
        "is_live": True,
        "live_status": "is_live",
        "formats": LADDER,
    } | kw


# ---- choosing the variant -----------------------------------------------------------------


def test_the_smallest_picture_at_or_above_448_px_wins() -> None:
    chosen = pick_format(LADDER, 448)
    assert chosen is not None
    assert chosen["format_id"] == "360"  # 426x240 is below 448 on its long side


def test_a_picture_of_exactly_448_qualifies_and_video_only_is_preferred() -> None:
    formats = [fmt("a", 448, 252), fmt("b", 448, 252, acodec="none"), fmt("c", 1280, 720)]
    chosen = pick_format(formats, 448)
    assert chosen is not None
    assert chosen["format_id"] == "b"


def test_the_long_side_counts_not_the_width() -> None:
    chosen = pick_format([fmt("tall", 252, 448), fmt("small", 200, 100)], 448)
    assert chosen is not None
    assert chosen["format_id"] == "tall"


def test_when_nothing_reaches_448_the_largest_wins() -> None:
    chosen = pick_format([fmt("a", 256, 144), fmt("b", 426, 240)], 448)
    assert chosen is not None
    assert chosen["format_id"] == "b"


def test_only_live_hls_variants_with_video_count() -> None:
    formats = [
        fmt("dash", 1280, 720, proto="http_dash_segments"),
        fmt("mp4", 1280, 720, proto="https"),
        fmt("audio", None, None, vcodec="none"),
        fmt("sb", 160, 90, format_note="storyboard"),
    ]
    formats[2]["vcodec"] = "none"
    assert pick_format(formats, 448) is None


def test_unknown_sizes_come_last() -> None:
    chosen = pick_format([fmt("x", None, None), fmt("y", 256, 144)], 448)
    assert chosen is not None
    assert chosen["format_id"] == "y"


def test_expiry_is_read_from_the_path_or_the_query() -> None:
    assert expiry_of(TOKEN_URL) == datetime.fromtimestamp(1796817600, UTC)
    assert expiry_of("https://a.example/x.m3u8?expires=1796817600&k=1") == datetime.fromtimestamp(
        1796817600, UTC
    )
    assert expiry_of("https://a.example/x.m3u8") is None


# ---- reading the answer -------------------------------------------------------------------


def test_parse_a_live_page() -> None:
    link = parse_info(info(), YtdlpOptions(), NOW)
    assert (link.kind, link.hls, link.title, link.live, link.width, link.extractor) == (
        "resolved",
        True,
        "A harbour",
        True,
        640,
        "Youtube",
    )
    assert link.resolved_at == NOW
    assert "url=" not in repr(link)  # the address stays out of repr


@pytest.mark.parametrize(
    ("status", "code"),
    [
        ("is_upcoming", "feed_scheduled"),
        ("was_live", "feed_ended"),
        ("post_live", "feed_ended"),
        ("not_live", "feed_not_live"),
    ],
)
def test_a_feed_that_is_not_live_has_its_own_code(status: str, code: str) -> None:
    with pytest.raises(LinkProblem) as err:
        parse_info(info(live_status=status, is_live=False), YtdlpOptions(), NOW)
    assert err.value.code == code


def test_no_hls_format_is_a_coded_problem() -> None:
    with pytest.raises(LinkProblem) as err:
        parse_info(info(formats=[fmt("m", 640, 360, proto="https")]), YtdlpOptions(), NOW)
    assert err.value.code == "no_live_format"


def test_the_allow_list_is_checked_on_the_answer_too() -> None:
    parse_info(info(), YtdlpOptions(extractors=("youtube",)), NOW)
    with pytest.raises(LinkProblem) as err:
        parse_info(info(extractor_key="Twitch"), YtdlpOptions(extractors=("youtube",)), NOW)
    assert err.value.code == "site_not_allowed"


@pytest.mark.parametrize(
    ("stderr", "code"),
    [
        ("ERROR: Unsupported URL: https://x.example/a", "unsupported_link"),
        ("ERROR: No suitable extractor found for URL https://x.example/...", "unsupported_link"),
        ("ERROR: [youtube] abc: This live event will begin in 3 hours.", "feed_scheduled"),
        ("ERROR: [youtube] abc: Premieres in 2 days", "feed_scheduled"),
        ("ERROR: [youtube] abc: This live stream recording is not available.", "feed_ended"),
        ("ERROR: [youtube] abc: Private video. Sign in if you've been granted access", "feed_private"),
        (
            "ERROR: [youtube] abc: Video unavailable. This video has been removed by the uploader",
            "feed_removed",
        ),
        (
            "ERROR: [youtube] abc: The uploader has not made this video available in your country",
            "feed_geo_blocked",
        ),
        ("ERROR: [youtube] abc: Sign in to confirm you're not a bot", "feed_login_required"),
        ("ERROR: [youtube] abc: Unable to download webpage: <urlopen error timed out>", "unreachable"),
        ("ERROR: something nobody has seen", "resolver_failed"),
        ("", "resolver_failed"),
    ],
)
def test_classify_error(stderr: str, code: str) -> None:
    assert classify_error(stderr) == code


# ---- the child process --------------------------------------------------------------------


def fake_command(tmp_path: Path, body: str) -> tuple[str, ...]:
    script = tmp_path / "fake_ytdlp.py"
    script.write_text(body)
    return (sys.executable, str(script))


def good_script(record: Path) -> str:
    answer = json.dumps(info())
    return (
        "import json, os, sys\n"
        f"seen = {{'argv': sys.argv[1:], 'env': dict(os.environ), 'cwd': os.getcwd()}}\n"
        f"open({str(record)!r}, 'w').write(json.dumps(seen))\n"
        f"print({answer!r})\n"
    )


async def test_the_child_gets_a_fixed_argument_list_a_clean_environment_and_its_own_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENSPAN03_INFERENCE_KEY_FILE", "/secret/key")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
    record = tmp_path / "seen.json"
    resolver = YtdlpResolver(YtdlpOptions(command=fake_command(tmp_path, good_script(record))))
    link = "https://www.youtube.com/watch?v=abc123&x=--exec"
    try:
        found = await resolver.resolve(link, now=NOW)
    finally:
        resolver.close()
    seen = json.loads(record.read_text())
    argv: list[str] = seen["argv"]
    assert argv[-2:] == ["--", link]  # the link cannot be read as an option
    for flag in (
        "--ignore-config",
        "--no-plugin-dirs",
        "--skip-download",
        "--dump-single-json",
        "--no-cache-dir",
        "--no-playlist",
    ):
        assert flag in argv
    assert "--cookies" not in argv
    assert not any(a.startswith(("--cookies", "--username", "--password", "--netrc")) for a in argv)
    assert argv[argv.index("--use-extractors") + 1] == "default,-generic"
    env = seen["env"]
    assert "OPENSPAN03_INFERENCE_KEY_FILE" not in env
    assert "HTTPS_PROXY" not in env
    assert env["HOME"] == seen["cwd"] or seen["cwd"].startswith(env["HOME"])
    assert not Path(seen["cwd"]).exists()  # the throw-away directory is gone
    assert found.title == "A harbour"


async def test_the_allow_list_goes_to_the_child(tmp_path: Path) -> None:
    record = tmp_path / "seen.json"
    options = YtdlpOptions(
        command=fake_command(tmp_path, good_script(record)), extractors=("youtube", "twitch")
    )
    resolver = YtdlpResolver(options)
    try:
        await resolver.resolve("https://www.youtube.com/watch?v=abc", now=NOW)
    finally:
        resolver.close()
    argv = json.loads(record.read_text())["argv"]
    assert argv[argv.index("--use-extractors") + 1] == "youtube,twitch"


async def test_a_slow_child_is_killed_at_the_deadline(tmp_path: Path) -> None:
    pidfile = tmp_path / "pid"
    body = f"import os, time\nopen({str(pidfile)!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)\n"
    resolver = YtdlpResolver(YtdlpOptions(command=fake_command(tmp_path, body), timeout_s=0.5))
    started = time.monotonic()
    try:
        with pytest.raises(LinkProblem) as err:
            await resolver.resolve("https://www.youtube.com/watch?v=abc")
    finally:
        resolver.close()
    assert err.value.code == "resolver_timeout"
    assert time.monotonic() - started < 5
    pid = int(pidfile.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


async def test_output_over_the_cap_is_a_problem_and_the_child_is_stopped(tmp_path: Path) -> None:
    body = "import sys\nwhile True:\n    sys.stdout.write('x' * 65536)\n    sys.stdout.flush()\n"
    resolver = YtdlpResolver(
        YtdlpOptions(command=fake_command(tmp_path, body), max_output_bytes=100_000, timeout_s=10)
    )
    try:
        with pytest.raises(LinkProblem) as err:
            await resolver.resolve("https://www.youtube.com/watch?v=abc")
    finally:
        resolver.close()
    assert err.value.code == "resolver_failed"
    assert "too large" in (err.value.raw or "")


async def test_a_noisy_stderr_does_not_block_the_child_and_its_end_is_kept(tmp_path: Path) -> None:
    body = "import sys\nsys.stderr.write('w' * 2_000_000)\nsys.stderr.write('\\nERROR: Unsupported URL: https://x.example/\\n')\nsys.exit(1)\n"
    resolver = YtdlpResolver(YtdlpOptions(command=fake_command(tmp_path, body), timeout_s=10))
    try:
        with pytest.raises(LinkProblem) as err:
            await resolver.resolve("https://x.example/")
    finally:
        resolver.close()
    assert err.value.code == "unsupported_link"  # the end of the text is kept


async def test_a_failed_run_maps_stderr_and_scrubs_it(tmp_path: Path) -> None:
    body = (
        "import sys\n"
        "sys.stderr.write('ERROR: [youtube] abc: Unable to download webpage: https://x.example/api/v1/abcdefghijklmnopqrstuv?token=SECRETTOKEN1\\n')\n"
        "sys.exit(1)\n"
    )
    resolver = YtdlpResolver(YtdlpOptions(command=fake_command(tmp_path, body)))
    try:
        with pytest.raises(LinkProblem) as err:
            await resolver.resolve("https://www.youtube.com/watch?v=abc&k=SECRETTOKEN1")
    finally:
        resolver.close()
    assert err.value.code == "unreachable"
    assert "SECRETTOKEN1" not in (err.value.raw or "")
    assert "abcdefghijklmnopqrstuv" not in (err.value.raw or "")
    assert "https://x.example/..." in (err.value.raw or "")


async def test_an_allow_list_turns_unsupported_into_site_not_allowed(tmp_path: Path) -> None:
    body = "import sys\nsys.stderr.write('ERROR: Unsupported URL: https://other.example/\\n')\nsys.exit(1)\n"
    resolver = YtdlpResolver(YtdlpOptions(command=fake_command(tmp_path, body), extractors=("youtube",)))
    try:
        with pytest.raises(LinkProblem) as err:
            await resolver.resolve("https://other.example/")
    finally:
        resolver.close()
    assert err.value.code == "site_not_allowed"


async def test_a_child_that_answers_with_junk_is_a_problem(tmp_path: Path) -> None:
    for body in ("print('not json')\n", "print('[1, 2]')\n"):
        resolver = YtdlpResolver(YtdlpOptions(command=fake_command(tmp_path, body)))
        try:
            with pytest.raises(LinkProblem) as err:
                await resolver.resolve("https://www.youtube.com/watch?v=abc")
        finally:
            resolver.close()
        assert err.value.code == "resolver_failed"


async def test_resolving_runs_in_a_named_worker_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    names: list[str] = []
    real = ytdlp.run_bounded

    def spy(argv: list[str], options: YtdlpOptions) -> tuple[int, bytes, bytes]:
        names.append(threading.current_thread().name)
        return real(argv, options)

    monkeypatch.setattr(ytdlp, "run_bounded", spy)
    resolver = YtdlpResolver(YtdlpOptions(command=fake_command(tmp_path, good_script(tmp_path / "r.json"))))
    try:
        await resolver.resolve("https://www.youtube.com/watch?v=abc", now=NOW)
    finally:
        resolver.close()
    assert names
    assert names[0].startswith("openspan03-resolve")


async def test_a_missing_resolver_is_a_coded_problem_with_a_way_to_enable_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ytdlp, "available", lambda: False)
    resolver = YtdlpResolver()
    assert not resolver.available
    with pytest.raises(LinkProblem) as err:
        await resolver.resolve("https://www.youtube.com/watch?v=abc")
    assert err.value.code == "resolver_missing"
    assert "openspan03[webcams]" in err.value.detail


def test_yt_dlp_is_not_imported_by_the_app() -> None:
    code = (
        "import sys, openspan03.api.app, openspan03.adapters.links.ytdlp as y; "
        "y.available(); print('yt_dlp' in sys.modules)"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)  # noqa: S603
    assert out.stdout.strip() == "False"


@pytest.mark.skipif(not ytdlp.available(), reason="yt-dlp is not installed (the webcams extra)")
async def test_real_yt_dlp_accepts_the_flags_and_refuses_a_link_no_site_extractor_knows() -> None:
    resolver = YtdlpResolver(YtdlpOptions(timeout_s=60))
    try:
        with pytest.raises(LinkProblem) as err:
            await resolver.resolve("https://not-a-webcam-site.invalid/some/page")
    finally:
        resolver.close()
    assert err.value.code == "unsupported_link", err.value.raw  # generic extractor is off


# ---- scrubbing ---------------------------------------------------------------------------


def test_host_label_and_scrub_hide_tokens_in_the_path_and_the_query() -> None:
    assert host_label(TOKEN_URL) == "https://manifest.example/..."
    text = f"HTTP error 403 for {TOKEN_URL} (sig=SECRETSIG123) and https://user:pw123456@h.example/a/b"
    clean = scrub_resolved(text, TOKEN_URL)
    for secret in ("SECRETSIG123", "abcdefghijklmnop", "hls_playlist", "pw123456", "1796817600"):
        assert secret not in clean
    assert "https://manifest.example/..." in clean
