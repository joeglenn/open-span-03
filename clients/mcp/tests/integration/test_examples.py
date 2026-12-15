"""The scripts of examples/ (docs/examples.md), run for real against the backend so they cannot rot."""

import json
import os
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest

from tests.integration.conftest import REPO

EXAMPLES = REPO / "examples"
BENCH_CLIP = Path("/bench/general/clips/gen007.mp4")


@pytest.fixture
def env(api_url: str, token: str, password: str) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", ""),
        "HOME": "/tmp",  # noqa: S108
        "OPENSPAN03_URL": api_url,
        "OPENSPAN03_TOKEN": token,
        "OPENSPAN03_PASSWORD": password,
    }


@pytest.fixture
def http(api_url: str, token: str):
    with httpx.Client(
        base_url=api_url + "/api/v1", timeout=30, headers={"Authorization": f"Bearer {token}"}
    ) as c:
        yield c


def keep(out_dir: Path | None, name: str, text: str) -> None:
    if out_dir is not None:
        (out_dir / name).write_text(text)


def make_camera(http: httpx.Client, rtsp_url: str, streams: list[str], question: str) -> str:
    body = {"name": f"example-{uuid.uuid4().hex[:6]}", "kind": "rtsp", "uri": rtsp_url}
    sid = str(http.post("/streams", json=body).json()["id"])
    streams.append(sid)
    assert http.post(f"/streams/{sid}/asks", json={"question": question}).status_code == 201
    assert http.patch(f"/streams/{sid}/monitor", json={"enabled": True}).status_code == 200
    return sid


def wait_for_run(http: httpx.Client, sid: str) -> None:
    for _ in range(60):
        status = http.get(f"/streams/{sid}/status").json()
        if status["run_id"] and status["state"] in ("running", "degraded") and status["head_ms"] > 0:
            return
        time.sleep(1)
    pytest.fail("the stream never started running")


def test_curl_quickstart(
    env: dict[str, str], rtsp_url: str, streams_to_delete: list[str], out_dir: Path | None
) -> None:
    done = subprocess.run(
        ["bash", str(EXAMPLES / "curl_quickstart.sh"), rtsp_url],
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    keep(out_dir, "example-curl.txt", done.stdout + done.stderr)
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    stream = next(line.split(": ", 1)[1] for line in lines if line.startswith("stream: "))
    streams_to_delete.append(stream)
    assert (
        any(line.startswith("token: osp_") for line in lines) and env["OPENSPAN03_TOKEN"] not in done.stdout
    )
    assert '"kind": "bool"' in done.stdout or '"kind":"bool"' in done.stdout
    assert '"state": "running"' in done.stdout or '"state": "degraded"' in done.stdout
    assert any('"value"' in line and '"age_ms"' in line and '"status"' in line for line in lines), (
        "no answer was printed"
    )


def test_follow_run_prints_changes(
    env: dict[str, str], rtsp_url: str, http: httpx.Client, streams_to_delete: list[str], out_dir: Path | None
) -> None:
    sid = make_camera(http, rtsp_url, streams_to_delete, "How many people are visible?")
    wait_for_run(http, sid)
    done = subprocess.run(
        [sys.executable, str(EXAMPLES / "follow_run.py"), sid, "15"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    keep(out_dir, "example-follow.txt", done.stdout + done.stderr)
    assert done.returncode == 0, done.stderr
    assert "status: " in done.stdout and "stopped after 15 s" in done.stdout
    assert "now: " in done.stdout, "the snapshot of the current answers was not printed"


def test_webhook_receiver_and_alert_rule(
    env: dict[str, str],
    rtsp_url: str,
    http: httpx.Client,
    streams_to_delete: list[str],
    out_dir: Path | None,
    tmp_path: Path,
) -> None:
    ip = socket.gethostbyname(socket.gethostname())
    port = 9099
    hook = subprocess.run(
        ["bash", str(EXAMPLES / "alert_rule.sh"), "webhook", f"http://{ip}:{port}/"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert hook.returncode == 0, hook.stderr
    created = json.loads(hook.stdout)
    assert created["secret"].startswith("whsec_")
    log = (tmp_path / "receiver.log").open("w+")
    receiver = subprocess.Popen(
        [sys.executable, str(EXAMPLES / "webhook_receiver.py"), created["secret"], str(port)],
        stdout=log,
        stderr=subprocess.STDOUT,
        env=env,
    )
    try:
        sid = http.post(
            "/streams", json={"name": f"example-{uuid.uuid4().hex[:6]}", "kind": "rtsp", "uri": rtsp_url}
        ).json()["id"]
        streams_to_delete.append(sid)
        # The fake model never sees a person in the real clip, but its count of 'people' moves,
        # so the rule alerts on the option "1" (the documented example uses "yes").
        rule = subprocess.run(
            ["bash", str(EXAMPLES / "alert_rule.sh"), "ask", sid, "How many people are visible?", "1"],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert rule.returncode == 0, rule.stdout + rule.stderr
        assert json.loads(rule.stdout)["alert"]["on"] == "1"
        assert http.patch(f"/streams/{sid}/monitor", json={"enabled": True}).status_code == 200
        seen = ""
        for _ in range(90):
            log.seek(0)
            seen = log.read()
            if seen.startswith("alert ") or "\nalert " in seen:
                break
            time.sleep(1)
        keep(
            out_dir,
            "example-webhook.txt",
            f"webhook: {json.dumps({k: (v if k != 'secret' else 'whsec_...') for k, v in created.items()})}\nrule: {rule.stdout}\nreceiver printed:\n{seen}",
        )
        assert "alert " in seen, f"the receiver got nothing: {seen!r}"
        payload = json.loads(
            next(line for line in seen.splitlines() if line.startswith("alert ")).split(" ", 1)[1]
        )
        assert payload["type"] == "alert" and payload["stream"]["id"] == sid and payload["state"]
    finally:
        receiver.terminate()
        receiver.wait(timeout=10)
        http.delete(f"/webhooks/{created['id']}")


def test_push_frames_from_real_footage(
    env: dict[str, str], tmp_path: Path, out_dir: Path | None, http: httpx.Client
) -> None:
    frames = tmp_path / "frames"
    frames.mkdir()
    source = (
        ["-i", str(BENCH_CLIP)]
        if BENCH_CLIP.exists()
        else ["-f", "lavfi", "-i", "testsrc2=size=640x360:rate=5"]
    )
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-threads",
            "2",
            *source,
            "-vf",
            "fps=5,scale=640:-2",
            "-frames:v",
            "25",
            str(frames / "f%03d.jpg"),
        ],
        check=True,
        timeout=120,
    )
    assert len(list(frames.glob("*.jpg"))) == 25
    done = subprocess.run(
        [sys.executable, str(EXAMPLES / "push_frames.py"), str(frames), "5"],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    keep(
        out_dir,
        "example-push.txt",
        f"(frames from {'a real bench clip' if BENCH_CLIP.exists() else 'a generated test pattern'})\n"
        + done.stdout
        + done.stderr,
    )
    assert done.returncode == 0, done.stderr
    sent = next(line for line in done.stdout.splitlines() if line.startswith("sent "))
    acknowledged = int(sent.split(", ")[1].split(" ")[0])
    assert acknowledged >= 20, done.stdout
    stream = next(line.split(": ", 1)[1] for line in done.stdout.splitlines() if line.startswith("stream: "))
    http.post(f"/streams/{stream}/stop")
    for _ in range(20):
        if http.delete(f"/streams/{stream}").status_code in (204, 404):
            break
        time.sleep(0.5)
    if not BENCH_CLIP.exists():
        pytest.skip("passed on a generated pattern only: OPENSPAN03_BENCH_DIR (real footage) was not mounted")
