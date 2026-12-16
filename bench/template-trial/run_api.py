#!/usr/bin/env python3
"""Run one camera template on one video file through the HTTP API and write the trial log.

    python3 bench/template-trial/run_api.py --base http://127.0.0.1:8633 \\
        --password-file pw.txt --setup-code-file setup-code --clip driveway-1.mp4 \\
        --template driveway --name "Trial driveway" --seconds 150 \\
        --out docs/benchmarks/data/template-trial-driveway-1.json

It makes the same calls as `frontend/e2e/template-trial.spec.ts` (upload the file, make a file
stream, apply the template, stop and start the run, wait until the clip has been analysed, read
the asks and the run's decisions) and writes the same log shape, so `summarize.py` prints its
table. The stack is a production-like one that points at the real model servers
(docs/img/README.md). Stdlib only.
"""

import argparse
import http.cookiejar
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from typing import Any


class Api:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

    def call(
        self, method: str, path: str, body: Any = None, content_type: str = "application/json"
    ) -> tuple[int, Any]:
        headers = {"Sec-Fetch-Site": "same-origin", "Origin": self.base}
        data: bytes | None = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            headers["Content-Type"] = content_type
        request = urllib.request.Request(
            self.base + path, data=data, method=method, headers=headers
        )
        try:
            with self.opener.open(request, timeout=600) as response:
                raw = response.read()
                return response.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode()[:500]


def upload(api: Api, clip: str) -> dict[str, Any]:
    boundary = uuid.uuid4().hex
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{os.path.basename(clip)}"\r\n'
        "Content-Type: video/mp4\r\n\r\n"
    ).encode()
    with open(clip, "rb") as handle:
        body = head + handle.read() + f"\r\n--{boundary}--\r\n".encode()
    status, uploaded = api.call(
        "POST", "/api/v1/uploads", body, f"multipart/form-data; boundary={boundary}"
    )
    if status >= 300:
        sys.exit(f"upload failed: {status} {uploaded}")
    return dict(uploaded)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--base", required=True)
    parser.add_argument("--password-file", required=True)
    parser.add_argument("--setup-code-file", help="needed on a fresh stack (first-run setup)")
    parser.add_argument("--clip", required=True)
    parser.add_argument(
        "--template", required=True, help="camera template id, e.g. driveway or shop-office"
    )
    parser.add_argument("--name", required=True)
    parser.add_argument("--seconds", type=float, required=True, help="length of the clip")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    api = Api(args.base)
    with open(args.password_file, encoding="utf-8") as handle:
        password = handle.read().strip()
    _, auth = api.call("GET", "/api/v1/auth/status")
    if auth.get("setup_required"):
        if not args.setup_code_file:
            sys.exit("the stack needs first-run setup: pass --setup-code-file")
        with open(args.setup_code_file, encoding="utf-8") as handle:
            code = handle.read().strip()
        print(
            "setup",
            api.call(
                "POST",
                "/api/v1/auth/setup",
                {"code": code, "password": password, "username": "admin"},
            )[0],
        )
    print(
        "login",
        api.call("POST", "/api/v1/auth/login", {"username": "admin", "password": password})[0],
    )

    uploaded = upload(api, args.clip)
    status, stream = api.call(
        "POST", "/api/v1/streams", {"kind": "file", "name": args.name, "upload_id": uploaded["id"]}
    )
    if status >= 300:
        sys.exit(f"stream failed: {status} {stream}")
    sid = stream["id"]
    status, _ = api.call(
        "POST", f"/api/v1/camera-templates/{args.template}/apply", {"stream_id": sid}
    )
    if status != 201:
        sys.exit(f"apply failed: {status}")
    api.call("POST", f"/api/v1/streams/{sid}/stop")
    status, _ = api.call("POST", f"/api/v1/streams/{sid}/start")
    if status != 200:
        sys.exit(f"start failed: {status}")
    started = time.time()
    while True:
        time.sleep(2)
        _, state = api.call("GET", f"/api/v1/streams/{sid}/status")
        if state["state"] in ("stopped", "failed") or state["head_ms"] >= args.seconds * 1000 - 500:
            break
        if time.time() - started > 900:
            sys.exit("timeout")
    print(
        "analysed",
        state["head_ms"],
        "ms in",
        int(time.time() - started),
        "s, state",
        state["state"],
    )
    _, runs = api.call("GET", f"/api/v1/streams/{sid}/runs")
    run = runs[0]["id"]
    _, asks = api.call("GET", f"/api/v1/streams/{sid}/asks")
    _, decisions = api.call("GET", f"/api/v1/runs/{run}/decisions?max_points=2000")
    log = {
        "template": args.template,
        "clip": os.path.basename(args.clip),
        "run": run,
        "asks": asks,
        "decisions": decisions,
    }
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(log, handle)
    print("wrote", args.out)


if __name__ == "__main__":
    main()
