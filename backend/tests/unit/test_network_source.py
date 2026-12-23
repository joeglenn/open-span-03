"""The camera source's supervisor, command line and credential handling, with a fake ffmpeg.

The fake ffmpeg is a small Python script: each run takes the next step of a plan file
(write N JPEG frames, print an error, exit or hang) and records its argv and the filter
graph it was handed through the pipe. Real ffmpeg runs in tests/integration.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest

from openspan03.adapters.sources.network import (
    HTTP_PROTOCOLS,
    RTSP_PROTOCOLS,
    NetworkOptions,
    NetworkSource,
    Timebase,
    build_network_command,
    classify,
    filter_graph,
    is_hls,
    printable,
)
from openspan03.adapters.sources.url_policy import UrlPolicy, UrlRejected
from openspan03.clock import FakeClock, SystemClock
from openspan03.errors import SourceError
from openspan03.ports.sources import Frame, SourceStatus, SupervisedSource

PASSWORD = "s3cr3t-Pa55"
URL = f"rtsp://admin:{PASSWORD}@192.0.2.10:554/stream1?token=t0ken-value"

FAKE = r"""#!{python}
import json, os, sys, time
plan_path = os.environ["FAKE_FFMPEG_PLAN"]
argv = sys.argv[1:]
graph = None
if "-/filter_complex" in argv:
    with open(argv[argv.index("-/filter_complex") + 1]) as fh:
        graph = fh.read()
with open(plan_path + ".log", "a") as fh:
    fh.write(json.dumps({{"argv": argv, "graph": graph, "t": time.monotonic()}}) + "\n")
with open(plan_path) as fh:
    plan = json.load(fh)
step = plan.pop(0) if len(plan) > 1 else plan[0]
with open(plan_path, "w") as fh:
    json.dump(plan, fh)
if step.get("stderr"):
    sys.stderr.write(step["stderr"] + "\n")
    sys.stderr.flush()
jpeg = open(step["jpeg"], "rb").read() if step.get("jpeg") else b""
out = sys.stdout.buffer
for i in range(step.get("frames", 0)):
    out.write(jpeg)
    out.flush()
    time.sleep(step.get("interval", 0.0))
if step.get("hang"):
    time.sleep(1000)
sys.exit(step.get("code", 0))
"""


def make_jpeg(path: Path) -> str:
    img = np.zeros((48, 64, 3), np.uint8)
    img[10:30, 10:40] = (0, 0, 255)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    path.write_bytes(buf.tobytes())
    return str(path)


class FakeFfmpeg:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.script = tmp_path / "ffmpeg"
        self.script.write_text(FAKE.format(python=sys.executable))
        self.script.chmod(0o755)
        self.plan = tmp_path / "plan.json"
        self.jpeg = make_jpeg(tmp_path / "f.jpg")
        monkeypatch.setenv("FAKE_FFMPEG_PLAN", str(self.plan))

    def set_plan(self, *steps: dict[str, Any]) -> None:
        self.plan.write_text(json.dumps([{"jpeg": self.jpeg, **s} for s in steps]))

    def runs(self) -> list[dict[str, Any]]:
        log = Path(str(self.plan) + ".log")
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text().splitlines()]


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeFfmpeg:
    return FakeFfmpeg(tmp_path, monkeypatch)


ALLOW_ALL = UrlPolicy.for_streams()


def fast_options(fake: FakeFfmpeg, **kw: Any) -> NetworkOptions:
    base: dict[str, Any] = {
        "ffmpeg": str(fake.script),
        "connect_timeout_s": 2.0,
        "stall_s": 0.5,
        "backoff_base_s": 0.05,
        "backoff_max_s": 0.1,
        "auth_backoff_s": 5.0,
        "auth_backoff_max_s": 10.0,
        "stop_timeout_s": 1.0,
    }
    return NetworkOptions(**(base | kw))


async def take(source: NetworkSource, n: int, *, timeout: float = 10.0) -> list[Frame]:
    out: list[Frame] = []

    async def run() -> None:
        async for frame in source.frames():
            out.append(frame)
            if len(out) >= n:
                return

    await asyncio.wait_for(run(), timeout)
    return out


# ---- command line ------------------------------------------------------------------------


def test_hidden_url_is_not_on_the_command_line() -> None:
    cmd = build_network_command(URL, NetworkOptions())
    joined = " ".join(cmd.argv)
    assert PASSWORD not in joined
    assert "192.0.2.10" not in joined
    assert "t0ken" not in joined
    assert cmd.argv[cmd.argv.index("-/filter_complex") + 1] == "/dev/fd/{graph_fd}"
    assert cmd.argv[cmd.argv.index("-map") + 1] == "[out]"
    assert cmd.argv[-1] == "pipe:1"
    assert cmd.graph is not None
    assert cmd.graph.startswith("movie=")
    assert cmd.graph.endswith("[out]")
    assert "format_name=rtsp" in cmd.graph
    assert "rtsp_transport=tcp" in cmd.graph
    assert "protocol_whitelist=tcp\\,tls" in cmd.graph  # "," escaped for the graph
    assert "fps=5,scale=" in cmd.graph


def test_graph_escapes_every_special_character() -> None:
    url = "rtsp://u:p;a,s's=w@cam:554/a:b[1];c'd,e"
    graph = filter_graph(url, NetworkOptions())
    movie = graph.split(",fps=", 1)[0]
    # No unescaped graph separators inside the movie filter's arguments.
    unescaped = [c for i, c in enumerate(movie) if c in ",;[]'" and movie[i - 1] != "\\"]
    assert unescaped == []


def test_argv_mode_keeps_the_options_before_the_input() -> None:
    cmd = build_network_command(URL, NetworkOptions(hide_url=False))
    argv = cmd.argv
    assert cmd.graph is None
    i = argv.index("-i")
    assert argv[i + 1] == URL
    assert argv[argv.index("-rtsp_transport") + 1] == "tcp"
    assert argv[argv.index("-protocol_whitelist") + 1] == RTSP_PROTOCOLS
    assert argv[argv.index("-timeout") + 1] == "10000000"
    assert argv.index("-rtsp_transport") < i
    assert argv.index("-f") < i
    assert PASSWORD not in printable(argv, URL)


def test_http_options() -> None:
    cmd = build_network_command("https://cam.example/live.mjpg", NetworkOptions(hide_url=False))
    argv = cmd.argv
    assert argv[argv.index("-protocol_whitelist") + 1] == HTTP_PROTOCOLS
    assert argv[argv.index("-reconnect") + 1] == "0"
    assert argv[argv.index("-tls_verify") + 1] == "0"
    assert argv[argv.index("-use_wallclock_as_timestamps") + 1] == "1"
    assert "-f" not in argv[: argv.index("-i")]
    hls = build_network_command(
        "https://cam.example/live/index.m3u8?x=1", NetworkOptions(hide_url=False)
    ).argv
    assert hls[hls.index("-vf") + 1].startswith("realtime,fps=5,")
    assert hls[hls.index("-live_start_index") + 1] == "-1"
    assert "-use_wallclock_as_timestamps" not in hls
    verified = build_network_command(
        "https://cam.example/a.mjpg", NetworkOptions(hide_url=False, tls_verify=True, ca_file="/ca.pem")
    ).argv
    assert verified[verified.index("-tls_verify") + 1] == "1"
    assert verified[verified.index("-ca_file") + 1] == "/ca.pem"


def test_is_hls() -> None:
    assert is_hls("http://x/a/b.m3u8")
    assert is_hls("https://x/a.M3U8?token=1")
    assert not is_hls("http://x/video.mjpg")
    assert not is_hls("rtsp://x/a.m3u8")


@pytest.mark.parametrize(
    ("stderr", "code", "had", "reason"),
    [
        ("method DESCRIBE failed: 401 Unauthorized", 1, False, "auth_failed"),
        ("Server returned 403 Forbidden (access denied)", 1, True, "auth_failed"),
        ("Connection to tcp://cam:554 failed: Connection refused", 1, False, "unreachable"),
        ("Connection timed out", 1, True, "stalled"),
        ("method DESCRIBE failed: 404 Not Found", 1, False, "unreachable"),
        ("Invalid data found when processing input", 1, False, "bad_stream"),
        # Status codes are whole numbers: digits inside a pointer or a port are not a status.
        ("[tcp @ 0x5c74403d7fc0] tcp://cam:9 failed: Connection refused", 1, False, "unreachable"),
        ("[tcp @ 0x603e02bb6f00] tcp://cam:40353 failed: Connection refused", 1, False, "unreachable"),
        ("[tcp @ 0x7f5031c0] tcp://cam:15030 failed: Connection refused", 1, False, "unreachable"),
        ("", 0, True, "ended"),
        ("", 1, False, "unreachable"),
        ("", 255, True, "stalled"),
    ],
)
def test_classify(stderr: str, code: int, had: bool, reason: str) -> None:
    assert classify(stderr, code=code, had_frames=had) == reason


@pytest.mark.parametrize(
    "kwargs",
    [
        {"fps": 0},
        {"max_side": 8},
        {"quality": 1},
        {"stall_s": 0},
        {"backoff_base_s": 5, "backoff_max_s": 1},
        {"decoder_threads": 0},
    ],
)
def test_options_validate(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):  # noqa: PT011
        NetworkOptions(**kwargs)


def test_timebase_is_wall_clock_from_the_start_offset() -> None:
    clock = FakeClock()
    tb = Timebase(clock, start_ms=5000)
    assert tb.now_ms() == 5000
    clock.advance(2.5)
    assert tb.now_ms() == 7500
    assert tb.now_ms(floor_ms=9000) == 9000


def test_policy_runs_before_anything() -> None:
    with pytest.raises(UrlRejected):
        NetworkSource("file:///etc/passwd")
    with pytest.raises(UrlRejected):
        NetworkSource("concat:rtsp://a|rtsp://b")


# ---- supervisor --------------------------------------------------------------------------


async def test_frames_and_statuses(fake: FakeFfmpeg) -> None:
    fake.set_plan({"frames": 6, "interval": 0.11, "hang": True})
    statuses: list[SourceStatus] = []
    source = NetworkSource(URL, options=fast_options(fake), policy=ALLOW_ALL, on_status=statuses.append)
    assert isinstance(source, SupervisedSource)
    assert source.live
    assert source.status.state == "connecting"
    frames = await take(source, 4)
    await source.close()
    assert [f.seq for f in frames] == [0, 1, 2, 3]
    times = [f.t_media_ms for f in frames]
    assert times == sorted(times)
    assert times[-1] - times[0] >= 250  # wall-clock media time
    assert all((f.width, f.height) == (64, 48) for f in frames)
    assert [s.state for s in statuses] == ["running", "closed"]
    # The URL went through the pipe, not the command line.
    run = fake.runs()[0]
    assert PASSWORD not in " ".join(run["argv"])
    assert run["graph"] is not None
    assert PASSWORD in run["graph"]


async def test_reconnects_after_the_server_goes_away(fake: FakeFfmpeg) -> None:
    fake.set_plan(
        {"frames": 3, "interval": 0.11, "code": 1, "stderr": "Connection reset by peer"},
        {"code": 1, "stderr": "Connection to tcp://192.0.2.10:554 failed: Connection refused"},
        {"frames": 50, "interval": 0.11, "hang": True},
    )
    statuses: list[SourceStatus] = []
    source = NetworkSource(URL, options=fast_options(fake), policy=ALLOW_ALL, on_status=statuses.append)
    frames = await take(source, 6)
    await source.close()
    states = [(s.state, s.reason) for s in statuses]
    assert states[:4] == [
        ("running", None),
        ("degraded", "stalled"),
        ("degraded", "unreachable"),
        ("running", None),
    ]
    assert source.attempts == 3
    assert source.reconnects == 2
    assert [f.seq for f in frames] == list(range(6))
    times = [f.t_media_ms for f in frames]
    assert times == sorted(times)


async def test_wrong_password_backs_off_without_a_retry_storm(fake: FakeFfmpeg) -> None:
    fake.set_plan({"code": 1, "stderr": f"[rtsp] method DESCRIBE failed: 401 Unauthorized {URL}"})
    statuses: list[SourceStatus] = []
    source = NetworkSource(URL, options=fast_options(fake), policy=ALLOW_ALL, on_status=statuses.append)
    task = asyncio.create_task(take(source, 1, timeout=30))
    await asyncio.sleep(1.5)
    assert source.attempts == 1  # the next try is seconds away, not milliseconds
    status = source.status
    assert (status.state, status.reason) == ("degraded", "auth_failed")
    assert status.retry_in_s is not None
    assert status.retry_in_s >= 2.5
    assert status.detail is not None
    assert PASSWORD not in status.detail
    assert "t0ken-value" not in status.detail
    await source.close()
    await asyncio.wait_for(task, 2)  # close ends the backoff at once


async def test_stall_watchdog_restarts_ffmpeg(fake: FakeFfmpeg) -> None:
    fake.set_plan(
        {"frames": 2, "interval": 0.11, "hang": True},
        {"frames": 30, "interval": 0.11, "hang": True},
    )
    statuses: list[SourceStatus] = []
    source = NetworkSource(URL, options=fast_options(fake), policy=ALLOW_ALL, on_status=statuses.append)
    frames = await take(source, 4)
    await source.close()
    assert ("degraded", "stalled") in [(s.state, s.reason) for s in statuses]
    assert source.attempts == 2
    assert len(frames) == 4


async def test_no_first_frame_is_unreachable(fake: FakeFfmpeg) -> None:
    fake.set_plan({"hang": True}, {"frames": 30, "interval": 0.11, "hang": True})
    statuses: list[SourceStatus] = []
    options = fast_options(fake, connect_timeout_s=0.5)
    source = NetworkSource(URL, options=options, policy=ALLOW_ALL, on_status=statuses.append)
    await take(source, 1)
    await source.close()
    assert statuses[0].reason == "unreachable"
    assert statuses[0].detail == "no first frame for 0.5 s"


async def test_latest_wins_never_queues(fake: FakeFfmpeg) -> None:
    fake.set_plan({"frames": 40, "interval": 0.0, "hang": True})
    source = NetworkSource(URL, options=fast_options(fake), policy=ALLOW_ALL)
    got: list[Frame] = []
    async for frame in source.frames():
        got.append(frame)
        await asyncio.sleep(0.3)  # a slow consumer
        if len(got) == 2:
            break
    await source.close()
    assert source.dropped >= 30  # the burst was dropped, not queued
    assert len(got) == 2


async def test_end_of_stream_finishes_or_reconnects(fake: FakeFfmpeg) -> None:
    fake.set_plan({"frames": 3, "interval": 0.2, "code": 0})
    source = NetworkSource(URL, options=fast_options(fake, on_end="finish"), policy=ALLOW_ALL)
    frames = [f async for f in source.frames()]
    assert len(frames) == 3
    assert source.attempts == 1

    for url, reason in (("http://192.0.2.10/live.mjpg", "ended"), (URL, "unreachable")):
        fake.set_plan(
            {"frames": 2, "interval": 0.11, "code": 0}, {"frames": 30, "interval": 0.11, "hang": True}
        )
        statuses: list[SourceStatus] = []
        source = NetworkSource(url, options=fast_options(fake), policy=ALLOW_ALL, on_status=statuses.append)
        await take(source, 4)
        await source.close()
        assert ("degraded", reason) in [(s.state, s.reason) for s in statuses]


async def test_bad_stream(fake: FakeFfmpeg) -> None:
    fake.set_plan(
        {"code": 1, "stderr": "Invalid data found when processing input"},
        {"frames": 30, "interval": 0.11, "hang": True},
    )
    statuses: list[SourceStatus] = []
    source = NetworkSource(URL, options=fast_options(fake), policy=ALLOW_ALL, on_status=statuses.append)
    await take(source, 1)
    await source.close()
    assert (statuses[0].state, statuses[0].reason) == ("degraded", "bad_stream")


async def test_blocked_address_fails_for_good(fake: FakeFfmpeg) -> None:
    fake.set_plan({"frames": 3})
    source = NetworkSource(
        "rtsp://u:pw-xyz@127.0.0.1/x",
        options=fast_options(fake),
        policy=UrlPolicy.for_streams(block_internal=True),
    )
    with pytest.raises(SourceError) as info:
        await take(source, 1)
    assert info.value.reason == "blocked"
    assert "pw-xyz" not in str(info.value)
    assert source.status.state == "failed"
    assert fake.runs() == []


async def test_unresolvable_name_is_retried(fake: FakeFfmpeg) -> None:
    async def no_dns(host: str, port: int) -> list[str]:
        raise OSError("Name or service not known")

    fake.set_plan(
        {"code": 1, "stderr": "Failed to resolve hostname cam.invalid"}, {"frames": 5, "interval": 0.11}
    )
    policy = UrlPolicy(block_internal=True, resolver=no_dns)
    source = NetworkSource("rtsp://cam.invalid/x", options=fast_options(fake), policy=policy)
    await take(source, 1)
    await source.close()
    assert source.attempts == 2


async def test_missing_ffmpeg(tmp_path: Path) -> None:
    source = NetworkSource(URL, options=NetworkOptions(ffmpeg=str(tmp_path / "nope")), policy=ALLOW_ALL)
    with pytest.raises(SourceError) as info:
        await take(source, 1)
    assert info.value.reason == "ffmpeg_missing"


async def test_frames_iterates_once(fake: FakeFfmpeg) -> None:
    fake.set_plan({"frames": 1})
    source = NetworkSource(URL, options=fast_options(fake, on_end="finish"), policy=ALLOW_ALL)
    _ = [f async for f in source.frames()]
    with pytest.raises(RuntimeError):
        _ = [f async for f in source.frames()]


async def test_credentials_never_reach_logs_errors_or_statuses(
    fake: FakeFfmpeg, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    leak = f"Could not open {URL}: rtsp://admin:{PASSWORD}@192.0.2.10 401 Unauthorized password={PASSWORD}"
    fake.set_plan({"code": 1, "stderr": leak})
    statuses: list[SourceStatus] = []
    source = NetworkSource(
        URL,
        options=fast_options(fake, auth_backoff_s=0.05, auth_backoff_max_s=0.05),
        policy=ALLOW_ALL,
        on_status=statuses.append,
    )
    task = asyncio.create_task(take(source, 1, timeout=30))
    while source.attempts < 3:
        await asyncio.sleep(0.05)
    await source.close()
    await task
    text = "\n".join(
        [r.getMessage() + " " + json.dumps({k: str(v) for k, v in vars(r).items()}) for r in caplog.records]
    )
    text += "\n".join(f"{s.reason} {s.detail}" for s in statuses)
    assert "admin" in text or "192.0.2.10" in text  # the logs do say which camera
    assert PASSWORD not in text
    assert "t0ken-value" not in text
    assert source.display_url == "rtsp://192.0.2.10:554/stream1"
    assert "s3cr3t" not in repr(source.__dict__.get("display_url"))


async def test_status_listener_errors_are_contained(fake: FakeFfmpeg) -> None:
    fake.set_plan({"frames": 3, "interval": 0.2, "code": 0})

    def broken(status: SourceStatus) -> None:
        raise RuntimeError("listener bug")

    source = NetworkSource(
        URL, options=fast_options(fake, on_end="finish"), policy=ALLOW_ALL, on_status=broken
    )
    frames = [f async for f in source.frames()]
    assert len(frames) == 3
    source.set_status_listener(None)
    await source.close()


async def test_jitter_stays_in_range(fake: FakeFfmpeg) -> None:
    fake.set_plan({"code": 1, "stderr": "Connection refused"}, {"frames": 3, "interval": 0.11})
    statuses: list[SourceStatus] = []
    source = NetworkSource(
        URL,
        options=fast_options(fake, backoff_base_s=0.2, backoff_max_s=0.2),
        policy=ALLOW_ALL,
        rng=random.Random(1),  # noqa: S311
        on_status=statuses.append,
        clock=SystemClock(),
    )
    await take(source, 1)
    await source.close()
    retry = statuses[0].retry_in_s
    assert retry is not None
    assert 0.1 <= retry <= 0.2


async def test_a_camera_offline_for_a_thousand_attempts_is_still_retried(fake: FakeFfmpeg) -> None:
    fake.set_plan(
        {"code": 1, "stderr": "Connection refused"},
        {"code": 1, "stderr": "401 Unauthorized"},
        {"frames": 3, "interval": 0.02},
    )
    waits = {"auth_backoff_s": 0.05, "auth_backoff_max_s": 0.1}
    waits |= {"offline_backoff_s": 0.05, "offline_backoff_max_s": 0.1}
    source = NetworkSource(URL, options=fast_options(fake, **waits), policy=ALLOW_ALL)
    source._failures = source._auth_failures = source._offline_failures = 1100
    await source._back_off("feed_not_live", "a link that is not live")
    assert len(await take(source, 1)) == 1
