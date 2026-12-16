#!/usr/bin/env python3
"""Drives a running Open-Span-03 stack for the backup/restore proof (`./x backup-test`).

    drive.py seed  <base url> <setup code file> <clip> <state.json>
    drive.py check <base url> <state.json>

`seed` sets the admin up, makes an API token, uploads the clip, runs it in batch mode with
two asks to the end of the media and records what the API answers (stream, run, timeline,
events, frame images, media bytes) in the state file. `check` asks the same questions of a
restored stack and fails on any difference. Standard library only: it runs on the Docker host.
"""

from __future__ import annotations

import hashlib
import http.cookiejar
import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from typing import Any

PASSWORD = "correct horse battery"
QUESTIONS = ("Is there a red square in the frame?", "How many white boxes are in the strip at the bottom?")


class Client:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def call(
        self, method: str, path: str, body: Any = None, *, headers: dict[str, str] | None = None, raw: bytes | None = None
    ) -> tuple[int, dict[str, str], bytes]:
        hdrs = dict(headers or {})
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=hdrs)
        try:
            with self.opener.open(req, timeout=120) as resp:
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read()

    def json(self, method: str, path: str, body: Any = None, *, ok: tuple[int, ...] = (200, 201), **kw: Any) -> Any:
        status, _, data = self.call(method, path, body, **kw)
        if status not in ok:
            raise SystemExit(f"{method} {path}: HTTP {status} {data[:300]!r}")
        return json.loads(data) if data else None


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def multipart(filename: str, content: bytes) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    head = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        "Content-Type: video/mp4\r\n\r\n"
    ).encode()
    return head + content + f"\r\n--{boundary}--\r\n".encode(), f"multipart/form-data; boundary={boundary}"


def snapshot(c: Client, token: str, stream_id: str, run_id: str, frame_times: list[int]) -> dict[str, Any]:
    """Everything the proof compares, as plain data (hashes for the binary parts)."""
    snap: dict[str, Any] = {}
    snap["streams"] = c.json("GET", "/api/v1/streams")
    snap["run"] = c.json("GET", f"/api/v1/runs/{run_id}")
    snap["runs"] = c.json("GET", f"/api/v1/streams/{stream_id}/runs")
    snap["timeline"] = c.json("GET", f"/api/v1/runs/{run_id}/decisions?max_points=200")
    snap["rows"] = c.json("GET", f"/api/v1/runs/{run_id}/decisions/rows?limit=500")
    snap["rows"].pop("server_time", None)  # the clock of the answer and the age of each row move on
    for item in snap["rows"]["items"]:
        item.pop("age_ms", None)
    snap["events"] = c.json("GET", f"/api/v1/runs/{run_id}/events")
    snap["frames"] = {}
    for t in frame_times:
        status, hdrs, data = c.call("GET", f"/api/v1/runs/{run_id}/frame?t_ms={t}")
        snap["frames"][str(t)] = [status, hdrs.get("x-frame-t-ms"), sha(data), len(data)]
    status, _, media = c.call("GET", f"/api/v1/streams/{stream_id}/media", headers={"Range": "bytes=0-1048575"})
    snap["media"] = [status, sha(media), len(media)]
    status, _, me = c.call("GET", "/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    snap["token_me"] = [status, json.loads(me).get("username") if status == 200 else None]
    return snap


def seed(base: str, code_file: str, clip: str, state_file: str) -> None:
    c = Client(base)
    code = open(code_file, encoding="utf-8").read().strip()
    c.json("POST", "/api/v1/auth/setup", {"code": code, "password": PASSWORD})
    token = c.json("POST", "/api/v1/tokens", {"name": "backup-proof"})["token"]
    content = open(clip, "rb").read()
    raw, ctype = multipart("clip.mp4", content)
    upload = c.json("POST", "/api/v1/uploads", raw=raw, headers={"Content-Type": ctype})
    stream = c.json("POST", "/api/v1/streams", {"name": "backup proof", "kind": "file", "upload_id": upload["id"]})
    for q in QUESTIONS:
        c.json("POST", f"/api/v1/streams/{stream['id']}/asks", {"question": q})
    # the first ask starts the run by itself (batch mode for a file); start is a no-op then
    c.json("POST", f"/api/v1/streams/{stream['id']}/start", {"mode": "batch"}, ok=(200, 409))
    deadline = time.monotonic() + 600
    status: dict[str, Any] = {}
    while time.monotonic() < deadline:
        status = c.json("GET", f"/api/v1/streams/{stream['id']}/status")
        if status["state"] in ("stopped", "failed") and status["reason"] != "asks changed":
            break
        time.sleep(1)
    if (status["state"], status["reason"]) != ("stopped", "end of media"):
        raise SystemExit(f"the run did not finish: {status}")
    run_id = status["run_id"]
    head = status["head_ms"]
    times = sorted({0, head // 4, head // 2, 3 * head // 4, head})
    snap = snapshot(c, token, stream["id"], run_id, times)
    state = {
        "stream_id": stream["id"],
        "run_id": run_id,
        "token": token,
        "frame_times": times,
        "upload_bytes": len(content),
        "snapshot": snap,
    }
    with open(state_file, "w", encoding="utf-8") as fh:
        json.dump(state, fh)
    beats = sum(len(s["t_ms"]) for s in snap["timeline"]["series"])
    print(f"seed: stream {stream['id']}, run {run_id}, head {head} ms, {beats} timeline points, "
          f"{len(snap['events'])} events, frames at {times}")


def resnap(base: str, state_file: str) -> None:
    """Take the snapshot again (after the test changed rows behind the API's back: the retention
    mark and the cooling-off), so `check` compares with what the API said just before the backup."""
    state = json.load(open(state_file, encoding="utf-8"))
    c = Client(base)
    c.json("POST", "/api/v1/auth/login", {"password": PASSWORD})
    state["snapshot"] = snapshot(c, state["token"], state["stream_id"], state["run_id"], state["frame_times"])
    with open(state_file, "w", encoding="utf-8") as fh:
        json.dump(state, fh)


def check(base: str, state_file: str) -> None:
    state = json.load(open(state_file, encoding="utf-8"))
    c = Client(base)
    c.json("POST", "/api/v1/auth/login", {"password": PASSWORD})  # the admin password survived
    me = c.json("GET", "/api/v1/auth/me")
    now = snapshot(c, state["token"], state["stream_id"], state["run_id"], state["frame_times"])
    before = state["snapshot"]
    bad = [k for k in before if before[k] != now[k]]
    for key in bad:
        print(f"check: DIFFERENT {key}: before {json.dumps(before[key])[:300]} / after {json.dumps(now[key])[:300]}")
    ok_frames = sum(1 for v in now["frames"].values() if v[0] == 200)
    print(f"check: login as {me['username']} ok; {len(before) - len(bad)}/{len(before)} answers identical; "
          f"{ok_frames}/{len(now['frames'])} frame images served; token works: {now['token_me'][0] == 200}")
    if bad:
        raise SystemExit(1)


def frame_status(base: str, state_file: str, frame_id: str) -> None:
    """Print the HTTP status of GET /frames/<id>.jpg and the body's sha256 (a signed-in call)."""
    state = json.load(open(state_file, encoding="utf-8"))
    c = Client(base)
    status, _, data = c.call(
        "GET", f"/api/v1/frames/{frame_id}.jpg", headers={"Authorization": f"Bearer {state['token']}"}
    )
    print(status, sha(data) if status == 200 else "-")


if __name__ == "__main__":
    cmd, *args = sys.argv[1:] or ["?"]
    if cmd == "seed" and len(args) == 4:
        seed(*args)
    elif cmd == "check" and len(args) == 2:
        check(*args)
    elif cmd == "resnap" and len(args) == 2:
        resnap(*args)
    elif cmd == "frame" and len(args) == 3:
        frame_status(*args)
    else:
        raise SystemExit(__doc__)
