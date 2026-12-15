"""Real public webcams, end to end (opt in: OPENSPAN03_NET_TESTS=1, `./x test-net`; needs the internet).

Never part of the default gate. For every cam of the starter list (demos/webcams.json) this
resolves the link (the real yt-dlp for YouTube Live), runs a monitor on it for
OPENSPAN03_NET_SECONDS (default 75) through the full app: link service, ffmpeg source, stream
runtime, API, with a fake inference backend that answers without looking at the picture (no GPU,
no truth: only the pipeline is under test). It records, per cam:

- time to first frame; frames received against the 5 fps expected; frames dropped (latest wins);
- the playlist's live-edge age where the feed stamps its segments (a lower bound of the delay
  behind real time; `n/a` where it does not);
- the CPU of the ffmpeg child over a steady stretch (one figure; Thor is shared, so rough);
- recovery after ffmpeg is killed, and after the held video address is invalidated
  (a new lookup of the page, counted);
- a frame saved to OPENSPAN03_NET_REVIEW_DIR for a person to look at.

Two more cases: a feed that is not live (an ended YouTube broadcast) and a link no site
extractor knows. A cam that is offline today is a result (its coded reason is recorded), not
a failure of the module; what must hold is that every outcome is coded and nothing leaks.
"""

from __future__ import annotations

import json
import math
import os
import re
import signal
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.api.app import EngineOverrides, create_app
from openspan03.clock import SystemClock
from openspan03.config import Settings
from openspan03.domain.readout import readout_from_logprobs
from openspan03.ports.inference import DecisionRequest, DecisionResult
from openspan03.services.preview import decode_preview
from openspan03.services.webcams import LocalWebcam, Webcam, load_local_webcams, load_webcams
from tests.runtime_support import FAST_CONFIG
from tests.unit.api_support import PASSWORD

pytestmark = pytest.mark.skipif(
    os.environ.get("OPENSPAN03_NET_TESTS") != "1",
    reason="real public feeds need the internet: opt in with OPENSPAN03_NET_TESTS=1 (./x test-net)",
)

REPO = Path(__file__).resolve().parents[3]
SECONDS = float(os.environ.get("OPENSPAN03_NET_SECONDS", "75"))
REVIEW = Path(os.environ.get("OPENSPAN03_NET_REVIEW_DIR", "/tmp/openspan03-net-review"))  # noqa: S108
ENDED_YOUTUBE = "https://www.youtube.com/watch?v=tk0tfYDxrUA"  # a webcam broadcast that has ended
NOT_A_CAM = "https://example.com/"
CODED_OFFLINE = {
    "feed_ended", "feed_scheduled", "feed_not_live", "feed_private", "feed_removed", "feed_geo_blocked",
    "feed_login_required", "unreachable", "no_live_format", "resolver_failed", "resolver_timeout",
}  # fmt: skip
HZ = 5.0
QUICK = os.environ.get("OPENSPAN03_NET_QUICK") == "1"


def load_cams() -> list[Webcam | LocalWebcam]:
    """The shipped list, or the `*.json` lists of OPENSPAN03_NET_LIST_DIR (the local format),
    every n-th cam when OPENSPAN03_NET_SHARD=i/n."""
    listed = os.environ.get("OPENSPAN03_NET_LIST_DIR")
    cams: list[Webcam | LocalWebcam]
    if listed:
        local, problems = load_local_webcams(Path(listed))
        assert not problems, problems
        cams = [item.cam for item in local]
    else:
        cams = list(load_webcams(REPO / "demos" / "webcams.json").cams)
    shard = os.environ.get("OPENSPAN03_NET_SHARD")
    if shard:
        index, count = (int(x) for x in shard.split("/"))
        cams = cams[index::count]
    return cams


CAMS = load_cams()
SHARD = os.environ.get("OPENSPAN03_NET_SHARD", "0/1").replace("/", "of")


class ConstantBackend:
    """A DecisionBackend that never looks at the picture: it picks the last real option of each
    ask. The model is not what is tested here (and no GPU is used)."""

    async def decide(self, request: DecisionRequest) -> DecisionResult:
        readouts = []
        for spec in request.asks:
            labels = spec.labels()
            keep = [o for o in spec.options if o.key != "abstain"] or list(spec.options)
            choice = keep[-1].label
            readouts.append(
                readout_from_logprobs({lb: (-0.05 if lb == choice else -6.0) for lb in labels}, labels)
            )
        n = len(readouts)
        return DecisionResult(
            readouts=readouts,
            latency_ms=1.0,
            model="constant",
            abstained=[False] * n,
            prompt_tokens=[300] + [70] * (n - 1),
        )


@pytest.fixture(scope="module")
def app_client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    data = tmp_path_factory.mktemp("netfeeds")
    app = create_app(
        Settings(
            fast_url="http://127.0.0.1:9",
            data_dir=data,
            resolver_min_interval_s=5,
            resolver_preview_per_minute=60,
            monitor_tick_s=1.0,
        ),
        store=InMemoryStore(),
        clock=SystemClock(),
        engine=EngineOverrides(decision_backend=ConstantBackend(), runtime_config=FAST_CONFIG),
    )
    with TestClient(app) as client:
        code = (data / "setup-code").read_text().strip()
        assert client.post("/api/v1/auth/setup", json={"code": code, "password": PASSWORD}).status_code == 201
        REVIEW.mkdir(parents=True, exist_ok=True)
        yield client


@pytest.fixture(scope="module", autouse=True)
def results() -> Iterator[list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    yield rows
    (REVIEW / f"results-{SHARD}.json").write_text(json.dumps(rows, indent=2))
    cols = [
        *("id", "kind", "outcome", "ttff_s", "frames", "expected", "fps", "dropped"),
        *("edge_age_s", "ffmpeg_cpu_pct", "kill_recover_s", "relookup_recover_s", "lookups"),
    ]
    print("\n" + " | ".join(cols))
    for row in rows:
        print(" | ".join(str(row.get(c, "")) for c in cols))


# ---- helpers ---------------------------------------------------------------------------------------


def cpu_ticks(pid: int) -> int | None:
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except OSError, IndexError:
        return None
    return int(fields[11]) + int(fields[12])  # utime + stime


def runtime_of(client: TestClient, stream_id: str) -> Any:
    return client.app.state.streams.runtime(stream_id)  # type: ignore[attr-defined]


def source_of(client: TestClient, stream_id: str) -> Any:
    runtime = runtime_of(client, stream_id)
    return None if runtime is None else runtime._source


def status_of(client: TestClient, stream_id: str) -> dict[str, Any]:
    body: dict[str, Any] = client.get(f"/api/v1/streams/{stream_id}/status").json()
    return body


def frames_of(client: TestClient, stream_id: str) -> int:
    return int(status_of(client, stream_id)["stats"].get("frames", 0))


def wait_frames_beyond(client: TestClient, stream_id: str, count: int, timeout_s: float) -> float | None:
    """Seconds until the frame counter is above `count`, or None."""
    start = time.monotonic()
    while time.monotonic() - start < timeout_s:
        if frames_of(client, stream_id) > count:
            return time.monotonic() - start
        time.sleep(0.2)
    return None


def edge_age(link: str, client: TestClient) -> tuple[float | None, float | None]:
    """(age of the newest complete segment's end, its duration) from the media playlist's
    program date times: how far behind real time the live edge is. None where not stamped."""
    service = client.app.state.links  # type: ignore[attr-defined]
    resolved = None
    try:
        resolved = _run(client, service.resolve(link, key="edge-probe", wait=False))
    except Exception:
        return None, None
    url = resolved.url
    with httpx.Client(timeout=15, follow_redirects=True, verify=False) as http:  # noqa: S501
        text = http.get(url).text
        if "#EXT-X-STREAM-INF" in text:  # a master playlist: the smallest variant that is >= 448 px
            lines = text.splitlines()
            variants = [
                (ln, lines[i + 1]) for i, ln in enumerate(lines) if ln.startswith("#EXT-X-STREAM-INF")
            ]
            pick = variants[0][1]
            for head, uri in variants:
                m = re.search(r"RESOLUTION=(\d+)x(\d+)", head)
                if m and max(int(m.group(1)), int(m.group(2))) >= 448:
                    pick = uri
                    break
            text = http.get(str(httpx.URL(url).join(pick))).text
    pdt = re.findall(r"#EXT-X-PROGRAM-DATE-TIME:(\S+)", text)
    extinf = re.findall(r"#EXTINF:([\d.]+)", text)
    if not pdt or not extinf:
        return None, float(extinf[-1]) if extinf else None
    last = datetime.fromisoformat(pdt[-1].replace("Z", "+00:00"))
    seg = float(extinf[-1])
    return round((datetime.now(UTC) - (last + timedelta(seconds=seg))).total_seconds(), 1), seg


def _run(client: TestClient, coro: Any) -> Any:
    portal = client.portal
    assert portal is not None

    async def go() -> Any:
        return await coro

    return portal.call(go)


def add_cam(client: TestClient, name: str, link: str, asks: list[dict[str, Any]]) -> str:
    r = client.post("/api/v1/streams", json={"name": name, "kind": "http", "uri": link})
    assert r.status_code == 201, r.text
    stream_id: str = r.json()["id"]
    for ask in asks:
        ar = client.post(f"/api/v1/streams/{stream_id}/asks", json=ask)
        assert ar.status_code == 201, ar.text
    return stream_id


def set_monitor(client: TestClient, stream_id: str, on: bool) -> None:
    r = client.patch(f"/api/v1/streams/{stream_id}/monitor", json={"enabled": on})
    assert r.status_code == 200, r.text


def receive_bytes(ws: Any, timeout_s: float) -> bytes | None:
    """The next binary WebSocket message within `timeout_s`, else None."""
    portal = ws.portal

    async def get() -> Any:
        with anyio.fail_after(timeout_s):
            return await ws._send_rx.receive()

    try:
        message = portal.call(get)
    except TimeoutError:
        return None
    data = message.get("bytes")
    return data if isinstance(data, bytes) else None


def save_frame(client: TestClient, stream_id: str, name: str) -> str | None:
    run_id = status_of(client, stream_id)["run_id"]
    if run_id is None:
        return None
    with client.websocket_connect(f"/ws/preview/{run_id}") as ws:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            raw = receive_bytes(ws, 3.0)
            if raw is not None:
                path = REVIEW / f"{name}.jpg"
                path.write_bytes(decode_preview(raw).jpeg)
                return str(path)
    return None


# ---- the starter list ----------------------------------------------------------------------------


def seconds_or_none(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


def measure_steady(client: TestClient, stream_id: str, row: dict[str, Any], t_start: float) -> None:
    """Frame rate and the ffmpeg child's CPU over a steady stretch; a frame for a person to look at."""
    time.sleep(8)
    pid = source_of(client, stream_id).pid
    ticks0, t0, frames0 = cpu_ticks(pid), time.monotonic(), frames_of(client, stream_id)
    row["saved_frame"] = save_frame(client, stream_id, row["id"])
    time.sleep(max(1.0, SECONDS / 2 - (time.monotonic() - t_start)))
    ticks1, t1, frames1 = cpu_ticks(pid), time.monotonic(), frames_of(client, stream_id)
    if ticks0 is not None and ticks1 is not None:
        row["ffmpeg_cpu_pct"] = round(100 * (ticks1 - ticks0) / os.sysconf("SC_CLK_TCK") / (t1 - t0), 1)
    row["fps"] = round((frames1 - frames0) / (t1 - t0), 2)


def measure_recovery(client: TestClient, stream_id: str, row: dict[str, Any]) -> None:
    """ffmpeg killed (the source restarts it); then the held address invalidated and ffmpeg killed
    again (the page is looked up again before it reconnects)."""
    before = frames_of(client, stream_id)
    os.kill(source_of(client, stream_id).pid, signal.SIGKILL)
    row["kill_recover_s"] = seconds_or_none(wait_frames_beyond(client, stream_id, before, 60))
    source = source_of(client, stream_id)
    session = source._link
    lookups_before = session.lookups
    session.invalidate()
    before = frames_of(client, stream_id)
    os.kill(source.pid, signal.SIGKILL)
    row["relookup_recover_s"] = seconds_or_none(wait_frames_beyond(client, stream_id, before, 90))
    row["lookups"] = session.lookups
    row["relookups"] = session.lookups - lookups_before


def measure_quick(client: TestClient, stream_id: str, row: dict[str, Any], t_start: float) -> None:
    """First frame is known: save a frame after about 10 s, then the frame rate until
    OPENSPAN03_NET_SECONDS have passed since the start."""
    time.sleep(max(0.0, 10 - (time.monotonic() - t_start)))
    row["saved_frame"] = save_frame(client, stream_id, row["id"])
    time.sleep(2)
    t0, frames0 = time.monotonic(), frames_of(client, stream_id)
    time.sleep(max(1.0, SECONDS - (time.monotonic() - t_start)))
    row["fps"] = round((frames_of(client, stream_id) - frames0) / (time.monotonic() - t0), 2)


def check_cam(client: TestClient, cam: Webcam | LocalWebcam, row: dict[str, Any]) -> dict[str, Any]:
    check: dict[str, Any] = client.post("/api/v1/streams/resolve-check", json={"uri": cam.link}).json()
    row["check"] = {k: check[k] for k in ("ok", "link_kind", "title", "live", "width", "height", "extractor")}
    row["check_problem"] = check["problem"]
    row["edge_age_s"], row["segment_s"] = (
        edge_age(cam.link, client) if check["ok"] and not QUICK else (None, None)
    )
    return check


@pytest.mark.parametrize("cam", CAMS, ids=[c.id for c in CAMS])
def test_a_starter_cam_on_the_full_runtime(
    cam: Webcam | LocalWebcam,
    app_client: TestClient,
    results: list[dict[str, Any]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = app_client
    row: dict[str, Any] = {"id": cam.id, "kind": cam.link_kind}
    results.append(row)
    check = check_cam(client, cam, row)
    if not check["ok"]:
        assert check["problem"]["code"] in CODED_OFFLINE, check
        row["outcome"] = f"offline: {check['problem']['code']}"
        return
    assert check["link_kind"] == cam.link_kind
    assert "manifest" not in json.dumps(check)  # the video address is not sent

    asks = [
        {"question": a.question, "spec": a.spec.model_dump(mode="json", exclude_none=True)} for a in cam.asks
    ]
    stream_id = add_cam(client, cam.id, cam.link, asks)
    t_start = time.monotonic()
    set_monitor(client, stream_id, True)
    first = wait_frames_beyond(client, stream_id, 0, 60)
    row["ttff_s"] = None if first is None else round(time.monotonic() - t_start, 1)
    if first is None:
        health = client.get(f"/api/v1/streams/{stream_id}/monitor").json()["health"]
        row["outcome"] = f"no frame: {health['reason']}"
        row["health"] = {k: health[k] for k in ("state", "reason", "detail")}
        set_monitor(client, stream_id, False)
        assert health["reason"] in CODED_OFFLINE | {"stalled", "bad_stream", "link_expired", "starting"}, (
            health
        )
        return

    if QUICK:
        measure_quick(client, stream_id, row, t_start)
    else:
        measure_steady(client, stream_id, row, t_start)
        measure_recovery(client, stream_id, row)
    time.sleep(max(0.0, SECONDS - (time.monotonic() - t_start)))
    status = status_of(client, stream_id)
    stats = status["stats"]
    row["frames"] = stats["frames"]
    row["expected"] = round(HZ * (time.monotonic() - t_start - (row["ttff_s"] or 0)))
    row["dropped"] = source_of(client, stream_id).dropped
    row["reconnects"] = stats.get("reconnects")
    row["state"] = status["state"]
    out = client.get(f"/api/v1/streams/{stream_id}").json()
    row["link_kind"], row["link_title"] = out["link_kind"], out["link_title"]
    set_monitor(client, stream_id, False)
    row["outcome"] = "ok"

    assert row["fps"] > 0
    if not QUICK:
        assert row["kill_recover_s"] is not None, "frames did not resume after ffmpeg was killed"
        assert row["relookup_recover_s"] is not None, (
            "frames did not resume after the address was invalidated"
        )
        assert row["relookups"] >= 1
    assert out["link_kind"] == cam.link_kind
    secret = re.compile(r"/expire/|googlevideo|[?&](sig|signature|token)=")
    leaks = [r.getMessage() for r in caplog.records if secret.search(r.getMessage())]
    assert not leaks, leaks[:2]
    assert math.isfinite(row["fps"])


# ---- a feed that is not live, a link nothing supports -----------------------------------------------


def _monitor_reason(client: TestClient, name: str, link: str, wait_s: float) -> dict[str, Any]:
    stream_id = add_cam(client, name, link, [{"question": "Is it daytime?"}])
    set_monitor(client, stream_id, True)
    deadline = time.monotonic() + wait_s
    health: dict[str, Any] = {}
    while time.monotonic() < deadline:
        health = client.get(f"/api/v1/streams/{stream_id}/monitor").json()["health"]
        if health["reason"] and health["reason"] not in (
            "starting",
            "restarting",
            "connecting",
            "opening_source",
        ):
            break
        time.sleep(0.5)
    set_monitor(client, stream_id, False)
    return health


def _record(results: list[dict[str, Any]], name: str, check: dict[str, Any], health: dict[str, Any]) -> None:
    problem = check["problem"]
    results.append(
        {
            "id": name,
            "kind": "-",
            "outcome": problem["code"] if problem else "live?",
            "check_problem": problem,
            "health": {k: health.get(k) for k in ("state", "reason", "detail")},
        }
    )


def test_a_feed_that_is_not_live_has_a_coded_reason(
    app_client: TestClient, results: list[dict[str, Any]]
) -> None:
    check = app_client.post("/api/v1/streams/resolve-check", json={"uri": ENDED_YOUTUBE}).json()
    health = _monitor_reason(app_client, "ended-feed", ENDED_YOUTUBE, 60)
    _record(results, "ended-feed", check, health)
    assert check["ok"] is False
    assert check["problem"]["code"].startswith("feed_"), check
    assert health["reason"] == check["problem"]["code"]
    assert health["detail"]


def test_an_unsupported_link_has_a_coded_reason(
    app_client: TestClient, results: list[dict[str, Any]]
) -> None:
    check = app_client.post("/api/v1/streams/resolve-check", json={"uri": NOT_A_CAM}).json()
    health = _monitor_reason(app_client, "not-a-cam", NOT_A_CAM, 40)
    _record(results, "not-a-cam", check, health)
    assert check["ok"] is False
    assert check["problem"]["code"] == "unsupported_link", check
    assert health["reason"] == "unsupported_link"
