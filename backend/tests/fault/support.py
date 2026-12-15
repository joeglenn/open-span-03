# ruff: noqa: PLR0917, E501, SIM105, S110, PLC0415, RUF007, S108
"""Helpers of the fault-injection suite (run by `./x fault-test` inside the runner container).

`Stack` is what a scenario talks to: the API through the production web container (Caddy),
the Docker engine (to stop, pause and kill this project's containers by name), the fault
rig (proxies and webhook receiver) and the fake node. `Watcher` samples, all the time and on
threads of its own, how long `/healthz` takes (the event loop stays responsive), whether
`/readyz` is ready, every watched stream's state and reason, the monitors' health, the
endpoints' health and the API container's memory, so a scenario can ask afterwards what a
user would have seen at any moment of the fault.
"""

from __future__ import annotations

import json
import os
import re
import statistics
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

PROJECT = os.environ.get("FAULT_PROJECT", "")
BASE = os.environ.get("FAULT_BASE", "http://web:8080")
RIG = os.environ.get("FAULT_RIG", "http://rig:9100")
NODE = os.environ.get("FAULT_NODE", "http://node:9001")
UPLOAD_CLIP = os.environ.get("FAULT_UPLOAD_CLIP", "")
RESULTS = os.environ.get("FAULT_RESULTS", "")
CAMERA_URL = "rtsp://viewer:view-secret@rig:8554/cam"
PASSWORD = "correct horse battery"
QUESTION = "Is there a person in the frame?"


def record(
    scenario: str,
    case: str,
    expected: str,
    observed: str,
    verdict: str,
    recovery_s: float | None = None,
    **extra: Any,
) -> None:
    """One row of the report (verdict: holds or defect)."""
    row = {
        "scenario": scenario,
        "case": case,
        "expected": expected,
        "observed": observed,
        "verdict": verdict,
        "recovery_s": None if recovery_s is None else round(recovery_s, 1),
        **extra,
    }
    print(f"RESULT {json.dumps(row)}")
    if RESULTS:
        with open(RESULTS, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")


def wait_until(pred: Callable[[], Any], timeout: float, *, every: float = 1.0, what: str = "") -> Any:
    deadline = time.monotonic() + timeout
    while True:
        value = pred()
        if value:
            return value
        if time.monotonic() > deadline:
            raise TimeoutError(f"timed out after {timeout:g} s: {what}")
        time.sleep(every)


# --- Docker engine over its socket ----------------------------------------------------------------


def demux(stream: bytes) -> str:
    """The payload of Docker's multiplexed attach stream (8-byte frame headers)."""
    out, i = bytearray(), 0
    while i + 8 <= len(stream):
        size = int.from_bytes(stream[i + 4 : i + 8], "big")
        out += stream[i + 8 : i + 8 + size]
        i += 8 + size
    return out.decode("utf-8", "replace")


class Docker:
    def __init__(self, project: str) -> None:
        self.project = project
        self.http = httpx.Client(
            transport=httpx.HTTPTransport(uds="/var/run/docker.sock"), base_url="http://docker", timeout=300
        )

    def name(self, service: str) -> str:
        return f"{self.project}-{service}-1"

    def action(self, service: str, verb: str, **params: Any) -> None:
        r = self.http.post(f"/containers/{self.name(service)}/{verb}", params=params)
        if r.status_code not in (204, 304):
            raise RuntimeError(f"docker {verb} {service}: {r.status_code} {r.text[:200]}")

    def inspect(self, service: str) -> dict[str, Any]:
        r = self.http.get(f"/containers/{self.name(service)}/json")
        r.raise_for_status()
        data: dict[str, Any] = r.json()
        return data

    def log_tail(
        self, service: str, lines: int = 400, *, skip: tuple[str, ...] = ("uvicorn.access", '"httpx"')
    ) -> list[str]:
        """The last log lines of a container without the access and client lines (for a report on a failure)."""
        r = self.http.get(
            f"/containers/{self.name(service)}/logs",
            params={"stdout": 1, "stderr": 1, "tail": lines},
            timeout=60,
        )
        return [ln[:300] for ln in demux(r.content).splitlines() if not any(w in ln for w in skip)][-25:]

    def log_since(
        self, service: str, since: float, *, skip: tuple[str, ...] = ('"httpx"',), keep: int = 60
    ) -> list[str]:
        """Log lines of a container since an epoch time, access lines kept only when they are not 200/204/503"""
        r = self.http.get(
            f"/containers/{self.name(service)}/logs",
            params={"stdout": 1, "stderr": 1, "since": int(since)},
            timeout=60,
        )
        lines = [
            ln
            for ln in demux(r.content).splitlines()
            if not any(w in ln for w in skip)
            and not ("uvicorn.access" in ln and re.search(r'" (200|204|503)"', ln))
        ]
        return [ln[:400] for ln in lines][:keep]

    def update(self, service: str, *, memory: int, swap: int) -> None:
        r = self.http.post(
            f"/containers/{self.name(service)}/update", json={"Memory": memory, "MemorySwap": swap}
        )
        if r.status_code != 200:
            raise RuntimeError(f"docker update {service}: {r.status_code} {r.text[:200]}")

    def running(self, service: str) -> bool:
        return bool(self.inspect(service)["State"]["Running"])

    def health(self, service: str) -> str:
        return str(self.inspect(service)["State"].get("Health", {}).get("Status", "none"))

    def exec(self, service: str, cmd: list[str], *, user: str = "", timeout: float = 90) -> tuple[int, str]:
        """Run a command in a container (no TTY, like `docker exec -T`); (exit code, stdout+stderr)."""
        r = self.http.post(
            f"/containers/{self.name(service)}/exec",
            json={"Cmd": cmd, "AttachStdout": True, "AttachStderr": True, "Tty": False, "User": user},
            timeout=timeout,
        )
        r.raise_for_status()
        exec_id = r.json()["Id"]
        out = self.http.post(f"/exec/{exec_id}/start", json={"Detach": False, "Tty": False}, timeout=timeout)
        code = self.http.get(f"/exec/{exec_id}/json", timeout=timeout).json()["ExitCode"]
        return int(code), demux(out.content)

    def working_set_mb(self, service: str) -> float:
        r = self.http.get(
            f"/containers/{self.name(service)}/stats", params={"stream": "false", "one-shot": "true"}
        )
        mem = r.json()["memory_stats"]
        return float(mem["usage"] - mem.get("stats", {}).get("inactive_file", 0)) / 2**20

    def rss_mb(self, service: str, pid: int = 1) -> float:
        _, out = self.exec(service, ["cat", f"/proc/{pid}/status"])
        for line in out.splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
        return -1.0

    def sql(self, query: str) -> str:
        code, out = self.exec("db", ["psql", "-U", "openspan03", "-d", "openspan03", "-tA", "-c", query])
        if code != 0:
            raise RuntimeError(f"psql: {out[:300]}")
        return out.strip()

    def processes(self, service: str) -> list[tuple[int, str]]:
        """(pid, command name) of every process in the container."""
        _, out = self.exec(
            service,
            ["sh", "-c", 'for p in /proc/[0-9]*; do echo "${p#/proc/} $(cat $p/comm 2>/dev/null)"; done'],
        )
        rows = []
        for line in out.splitlines():
            parts = line.strip().split(" ", 1)
            if len(parts) == 2 and parts[0].isdigit():
                rows.append((int(parts[0]), parts[1].strip()))
        return rows


# --- the rig and the fake node --------------------------------------------------------------------


class Rig:
    def __init__(self) -> None:
        self.http = httpx.Client(base_url=RIG, timeout=10)
        self.node = httpx.Client(base_url=NODE, timeout=10)

    def proxy(self, name: str, mode: str = "pass", ms: int = 0) -> None:
        self.http.post(f"/proxy/{name}", json={"mode": mode, "ms": ms}).raise_for_status()

    def reset(self) -> None:
        self.http.post("/reset", json={}).raise_for_status()

    def receiver(self, mode: str = "ok", ms: int = 0, status: int = 500) -> None:
        self.http.post("/receiver", json={"mode": mode, "ms": ms, "status": status}).raise_for_status()

    def deliveries(self, *, with_cleared: bool = False) -> list[dict[str, Any]]:
        """What the receiver recorded since the last `clear_deliveries`; `with_cleared` adds what
        earlier clears removed (a test that judges alerts it did not watch arrive needs all of it)."""
        data: list[dict[str, Any]] = self.http.get("/receiver/deliveries").json()
        if with_cleared:
            data = sorted([*self.archived_deliveries(), *data], key=lambda d: d["seq"])
        return data

    def archived_deliveries(self) -> list[dict[str, Any]]:
        """Attempts the receiver recorded before a `clear_deliveries` removed them from the list."""
        data: list[dict[str, Any]] = self.http.get("/receiver/archive").json()
        return data

    def clear_deliveries(self) -> None:
        self.http.post("/receiver/reset", json={}).raise_for_status()

    def node_control(self, **kw: float) -> dict[str, Any]:
        data: dict[str, Any] = self.node.post("/control", json=kw).json()
        return data


# --- the API ---------------------------------------------------------------------------------------


class ApiError(AssertionError):
    pass


class Api:
    def __init__(self, base: str = BASE, token: str | None = None) -> None:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.http = httpx.Client(base_url=base, timeout=30, headers=headers)

    def call(self, method: str, path: str, body: Any = None, **kw: Any) -> httpx.Response:
        return self.http.request(
            method, "/api/v1" + path if not path.startswith("/api") else path, json=body, **kw
        )

    def get(self, path: str, **kw: Any) -> httpx.Response:
        return self.call("GET", path, **kw)

    def json(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        ok: tuple[int, ...] = (200, 201, 202, 204),
        **kw: Any,
    ) -> Any:
        r = self.call(method, path, body, **kw)
        if r.status_code not in ok:
            raise ApiError(f"{method} {path}: {r.status_code} {r.text[:400]}")
        return r.json() if r.content else None

    def upload(self, path: str) -> dict[str, Any]:
        with open(path, "rb") as fh:
            r = self.http.post(
                "/api/v1/uploads", files={"file": (os.path.basename(path), fh, "video/mp4")}, timeout=300
            )
        if r.status_code != 201:
            raise ApiError(f"upload: {r.status_code} {r.text[:300]}")
        data: dict[str, Any] = r.json()
        return data


# --- sampling -------------------------------------------------------------------------------------


@dataclass(slots=True)
class Sample:
    t: float
    ready: int = 0
    ready_checks: dict[str, str] = field(default_factory=dict)
    streams: dict[str, dict[str, Any]] = field(default_factory=dict)
    monitors: dict[str, dict[str, Any]] = field(default_factory=dict)
    endpoints: dict[str, dict[str, Any]] = field(default_factory=dict)
    storage: dict[str, Any] | None = None  # `storage` of system status (the data disk)


class Watcher:
    """Samples in the background; query it by time window afterwards."""

    def __init__(self, api: Api, docker: Docker) -> None:
        self.api, self.docker = api, docker
        self.health: list[tuple[float, float, int]] = []  # (t, seconds, status; 0 = no answer)
        self.samples: list[Sample] = []
        self.ready_samples: list[Sample] = []  # `/readyz` alone, on its own thread, stamped when answered
        self.memory: list[tuple[float, float, float]] = []  # (t, working set MB, RSS MB of pid 1)
        self.stream_ids: list[str] = []
        self._stop = threading.Event()
        self._threads = [
            threading.Thread(target=self._health_loop, name="fault-health", daemon=True),
            threading.Thread(target=self._state_loop, name="fault-state", daemon=True),
            threading.Thread(target=self._ready_loop, name="fault-ready", daemon=True),
            threading.Thread(target=self._memory_loop, name="fault-memory", daemon=True),
        ]

    def start(self) -> None:
        for thread in self._threads:
            thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _health_loop(self) -> None:
        with httpx.Client(base_url=BASE, timeout=10) as client:
            while not self._stop.wait(0.25):
                t0 = time.perf_counter()
                try:
                    status = client.get("/healthz").status_code
                except httpx.HTTPError:
                    status = 0
                self.health.append((time.time(), time.perf_counter() - t0, status))

    def _ready_loop(self) -> None:
        """`/readyz` has its own thread: the state loop below waits on routes that wait for a
        frozen database (up to 8 s each), which made a not-ready answer look 14 s late."""
        with httpx.Client(base_url=BASE, timeout=10) as client:
            while not self._stop.wait(0.5):
                try:
                    ready = client.get("/readyz")
                    sample = Sample(t=time.time(), ready=ready.status_code)
                    sample.ready_checks = (ready.json() or {}).get("checks", {})
                except httpx.HTTPError, ValueError:
                    sample = Sample(t=time.time(), ready=0)
                self.ready_samples.append(sample)

    def _state_loop(self) -> None:
        with httpx.Client(base_url=BASE, timeout=10, headers=dict(self.api.http.headers)) as client:
            while not self._stop.wait(1.0):
                sample = Sample(t=time.time())
                for sid in list(self.stream_ids):
                    try:
                        status = client.get(f"/api/v1/streams/{sid}/status")
                        if status.status_code == 200:
                            sample.streams[sid] = status.json()
                        mon = client.get(f"/api/v1/streams/{sid}/monitor")
                        if mon.status_code == 200:
                            sample.monitors[sid] = mon.json().get("health", {})
                    except httpx.HTTPError, ValueError:
                        pass
                try:
                    system = client.get("/api/v1/system/status")
                    if system.status_code == 200:
                        sample.endpoints = {e["name"]: e for e in system.json()["endpoints"]}
                        sample.storage = system.json().get("storage")
                except httpx.HTTPError, ValueError, KeyError:
                    pass
                self.samples.append(sample)

    def _memory_loop(self) -> None:
        while not self._stop.wait(5.0):
            try:
                self.memory.append(
                    (time.time(), self.docker.working_set_mb("api"), self.docker.rss_mb("api"))
                )
            except Exception:
                pass

    # --- queries -----------------------------------------------------------------------------

    def window(self, t0: float, t1: float) -> list[Sample]:
        return [s for s in self.samples if t0 <= s.t <= t1]

    def ready_window(self, t0: float, t1: float) -> list[Sample]:
        return [s for s in self.ready_samples if t0 <= s.t <= t1]

    def latency(self, t0: float, t1: float) -> dict[str, float]:
        rows = [(lat, st) for t, lat, st in self.health if t0 <= t <= t1]
        lats = sorted(lat for lat, st in rows if st == 200)
        if not lats:
            return {"n": 0, "p50_ms": -1, "p95_ms": -1, "max_ms": -1, "failed": len(rows)}
        return {
            "n": len(lats),
            "p50_ms": round(statistics.median(lats) * 1000, 1),
            "p95_ms": round(lats[int(0.95 * (len(lats) - 1))] * 1000, 1),
            "max_ms": round(lats[-1] * 1000, 1),
            "failed": len(rows) - len(lats),
        }

    def mem(self, t0: float, t1: float) -> tuple[float, float]:
        """(working set MB, RSS MB): the last sample in the window; -1 when none."""
        rows = [(w, r) for t, w, r in self.memory if t0 <= t <= t1]
        return (round(rows[-1][0], 1), round(rows[-1][1], 1)) if rows else (-1.0, -1.0)

    def states(self, t0: float, t1: float, sid: str) -> list[tuple[str, str | None]]:
        """The (state, reason) the stream showed in the window, in order, repeats removed."""
        out: list[tuple[str, str | None]] = []
        for s in self.window(t0, t1):
            status = s.streams.get(sid)
            if status is None:
                continue
            item = (status["state"], status.get("reason"))
            if not out or out[-1] != item:
                out.append(item)
        return out


# --- a stack ---------------------------------------------------------------------------------------


class Stack:
    def __init__(self) -> None:
        self.docker = Docker(PROJECT)
        self.rig = Rig()
        self.anon = Api()
        self.api = Api()
        self.watcher: Watcher | None = None
        self.token = ""

    def bootstrap(self) -> None:
        wait_until(lambda: self.anon.get("/auth/status").status_code == 200, 120, what="API answers")
        if self.anon.json("GET", "/auth/status").get("setup_required"):
            _, code = self.docker.exec("api", ["cat", "/data/setup-code"])
            self.anon.json("POST", "/auth/setup", {"code": code.strip(), "password": PASSWORD})
        else:
            self.anon.json("POST", "/auth/login", {"password": PASSWORD})
        self.token = self.anon.json("POST", "/tokens", {"name": f"fault-{uuid.uuid4().hex[:6]}"})["token"]
        self.api = Api(token=self.token)
        self.watcher = Watcher(self.api, self.docker)
        self.watcher.start()
        wait_until(lambda: self.rig.http.get("/state").status_code == 200, 60, what="rig answers")

    def heal(self) -> None:
        """All faults removed, the database and the API running (also after a test that failed mid-fault)."""
        self.rig.reset()
        self.docker.exec("datavol", ["rm", "-f", "/data/.fill"])
        for service in ("datavol", "db", "api"):
            if self.docker.inspect(service)["State"].get("Paused"):
                self.docker.action(service, "unpause")
            if not self.docker.running(service):
                self.docker.action(service, "start")
        wait_until(lambda: self.anon.http.get("/readyz").status_code == 200, 180, what="ready")

    def session_api(self) -> Api:
        """A client with a cookie session (not a token): for the 'sessions survive' checks."""
        api = Api()
        api.json("POST", "/auth/login", {"password": PASSWORD})
        return api

    def new_monitor(
        self, name: str, *, alert: dict[str, Any] | None = None, wait_running: bool = True
    ) -> str:
        spec = self.api.json("POST", "/asks/compile", {"question": QUESTION})["spec"]
        if alert is not None:
            spec["alert"] = alert
        stream = self.api.json("POST", "/streams", {"name": name, "kind": "rtsp", "uri": CAMERA_URL})
        sid: str = stream["id"]
        self.api.json("POST", f"/streams/{sid}/asks", {"question": QUESTION, "spec": spec})
        self.api.json("PATCH", f"/streams/{sid}/monitor", {"enabled": True})
        if self.watcher is not None:
            self.watcher.stream_ids.append(sid)
        if wait_running:
            self.wait_running(sid)
        return sid

    def status(self, sid: str) -> dict[str, Any]:
        data: dict[str, Any] = self.api.json("GET", f"/streams/{sid}/status")
        return data

    def wait_running(self, sid: str, timeout: float = 90) -> dict[str, Any]:
        def ok() -> dict[str, Any] | None:
            st = self.status(sid)
            return st if st["state"] == "running" and st.get("head_ms", 0) > 0 else None

        try:
            return wait_until(ok, timeout, what=f"stream {sid} running")  # type: ignore[no-any-return]
        except TimeoutError as exc:
            raise TimeoutError(f"{exc}; last status {self.status(sid)}") from None

    def drop_monitor(self, sid: str) -> None:
        self.api.call("PATCH", f"/streams/{sid}/monitor", {"enabled": False})
        self.api.call("POST", f"/streams/{sid}/stop")
        if self.watcher is not None and sid in self.watcher.stream_ids:
            self.watcher.stream_ids.remove(sid)
        wait_until(
            lambda: self.api.call("DELETE", f"/streams/{sid}").status_code in (204, 404),
            60,
            what="delete stream",
        )

    def decisions(self, run_id: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        cursor = ""
        while True:
            page = self.api.json(
                "GET", f"/runs/{run_id}/decisions/rows?limit=1000" + (f"&cursor={cursor}" if cursor else "")
            )
            rows += page["items"]
            cursor = page.get("next_cursor") or ""
            if not cursor:
                return rows

    def events(self, run_id: str) -> list[dict[str, Any]]:
        data: list[dict[str, Any]] = self.api.json("GET", f"/runs/{run_id}/events")
        return data


def iso_to_epoch(text: str) -> float:
    from datetime import datetime

    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


@dataclass(slots=True)
class Episode:
    """One fault: when it was applied and removed, and what was seen meanwhile."""

    stream_id: str
    t_pre: float
    t_apply: float
    t_clear: float
    t_recovered: float | None
    t_end: float

    @property
    def recover_s(self) -> float | None:
        return None if self.t_recovered is None else self.t_recovered - self.t_clear


def run_episode(
    stack: Stack,
    sid: str,
    apply: Callable[[], None],
    clear: Callable[[], None],
    *,
    pre_s: float = 20,
    fault_s: float = 30,
    recover_timeout_s: float = 180,
    settle_s: float = 15,
    recovered: Callable[[], bool] | None = None,
    progress_only: bool = False,
) -> Episode:
    """Run a monitored stream, apply the fault, hold it, remove it, wait for recovery by itself.

    Recovery = the stream is `running` and its head moved after the fault was removed (or
    `recovered()` says so). Nothing else is done to the app: no restart, no click."""
    stack.wait_running(sid)
    t_pre = time.time()
    time.sleep(pre_s)
    t_apply = time.time()
    applied = False
    try:
        apply()
        applied = True
        time.sleep(fault_s)
    finally:
        if not applied:
            clear()  # a failed apply may have left part of the fault in place
    t_clear = time.time()
    # the head from the watcher's last sample: the API itself may be unable to answer (database down)
    last = [s.streams[sid] for s in (stack.watcher.samples[-5:] if stack.watcher else []) if sid in s.streams]
    head_at_clear = int(last[-1].get("head_ms", 0)) if last else 0
    clear()

    def back() -> bool:
        try:
            st = stack.status(sid)
        except ApiError, httpx.HTTPError:
            return False
        if recovered is not None:
            return recovered()
        if progress_only:
            return int(st.get("head_ms", 0)) > head_at_clear and st["state"] not in ("failed", "stopped")
        return st["state"] == "running" and int(st.get("head_ms", 0)) > head_at_clear

    t_recovered: float | None = None
    deadline = time.time() + recover_timeout_s
    while time.time() < deadline:
        if back():
            t_recovered = time.time()
            break
        time.sleep(0.5)
    time.sleep(settle_s)
    return Episode(sid, t_pre, t_apply, t_clear, t_recovered, time.time())


def beats_per_second(rows: list[dict[str, Any]], t0: float, t1: float) -> float:
    n = sum(1 for r in rows if t0 <= iso_to_epoch(r["wall_time"]) <= t1)
    return n / max(t1 - t0, 1e-9)


def gaps(rows: list[dict[str, Any]], ask_id: str) -> Iterator[tuple[int, int]]:
    """(t_ms, gap in ms to the next stored row) of one ask, in time order."""
    times = sorted(r["t_ms"] for r in rows if r["ask_id"] == ask_id)
    yield from ((a, b - a) for a, b in zip(times, times[1:], strict=False))


def tmp_dir() -> Path:
    return Path(os.environ.get("FAULT_TMP", "/tmp"))


# --- what a fault looked like ----------------------------------------------------------------------


def stuck_running_s(samples: list[Sample], sid: str) -> float:
    """Longest stretch in `samples` where the stream says `running` but its head does not move."""
    longest, start, head = 0.0, None, None
    for s in samples:
        st = s.streams.get(sid)
        if st is None:
            continue
        if st["state"] == "running" and st.get("head_ms") == head and start is not None:
            longest = max(longest, s.t - start)
        elif st["state"] == "running":
            start, head = s.t, st.get("head_ms")
        else:
            start, head = None, None
    return longest


def run_rows(stack: Stack, sid: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """All stored decisions and events of every run of the stream (rows carry their run id)."""
    runs = stack.api.json("GET", f"/streams/{sid}/runs")
    rows: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    for run in runs:
        rows += [{**r, "run_id": run["id"]} for r in stack.decisions(run["id"])]
        events += stack.events(run["id"])
    return rows, events


def event_chain_problems(events: list[dict[str, Any]]) -> list[str]:
    """Duplicate events, and events whose from-state is not the previous event's to-state."""
    problems: list[str] = []
    seen: set[tuple[str, str, int]] = set()
    by_ask: dict[str, list[dict[str, Any]]] = {}
    for e in sorted(events, key=lambda e: (e["start_ms"], e["id"])):
        if e["kind"] != "state_change":
            continue
        key = (e["run_id"], e["ask_id"], e["start_ms"])
        if key in seen:
            problems.append(f"duplicate event at {e['start_ms']}")
        seen.add(key)
        by_ask.setdefault(e["run_id"] + e["ask_id"], []).append(e)
    for chain in by_ask.values():
        for a, b in zip(chain, chain[1:], strict=False):
            if b["from_state"] != a["to_state"]:
                problems.append(
                    f"event at {b['start_ms']} goes from {b['from_state']} but the one before ended in {a['to_state']}"
                )
    return problems


def observe(stack: Stack, ep: Episode, endpoint: str | None = None) -> dict[str, Any]:
    """The facts every fault scenario asks about, from the watcher's samples and the stored rows."""
    w = stack.watcher
    assert w is not None
    sid = ep.stream_id
    fault = w.window(ep.t_apply, ep.t_clear)
    detail: dict[str, Any] = {
        "recover_s": ep.recover_s,
        "states_fault": w.states(ep.t_apply, ep.t_clear, sid),
        "states_after": w.states(ep.t_clear, ep.t_end, sid),
        "healthz_fault": w.latency(ep.t_apply, ep.t_clear),
        "healthz_all": w.latency(ep.t_pre, ep.t_end),
        "ready_fault": sorted({s.ready for s in fault}),
        "stuck_running_s": round(stuck_running_s(fault, sid), 1),
        "mem_before": w.mem(ep.t_pre - 30, ep.t_apply),
        "mem_end_of_fault": w.mem(ep.t_clear - 10, ep.t_clear),
        "mem_after": w.mem(ep.t_end - 15, ep.t_end),
    }
    first_bad = next(
        (s.t - ep.t_apply for s in fault if s.streams.get(sid, {}).get("state") != "running"), None
    )
    detail["first_not_running_s"] = None if first_bad is None else round(first_bad, 1)
    if endpoint is not None:
        detail["endpoint_fault"] = sorted(
            {
                (e.get("state"), e.get("breaker"), (e.get("detail") or "")[:80])
                for s in fault
                if (e := s.endpoints.get(endpoint)) is not None
            },
            key=str,
        )
        after = [s.endpoints.get(endpoint, {}).get("state") for s in w.window(ep.t_end - 10, ep.t_end)]
        detail["endpoint_after"] = sorted({str(a) for a in after})
    rows, events = run_rows(stack, sid)
    detail["rows_total"] = len(rows)
    keys = [(r["run_id"], r["ask_id"], r["t_ms"]) for r in rows]
    detail["duplicate_rows"] = len(keys) - len(set(keys))
    in_fault = [r for r in rows if ep.t_apply + 8 <= iso_to_epoch(r["wall_time"]) <= ep.t_clear]
    detail["rows_in_fault"] = len(in_fault)
    detail["rows_per_s_pre"] = round(beats_per_second(rows, ep.t_pre + 5, ep.t_apply), 2)
    if ep.t_recovered is not None:
        detail["rows_per_s_after"] = round(beats_per_second(rows, ep.t_recovered + 2, ep.t_end), 2)
        burst = max(
            (
                beats_per_second(rows, t, t + 2)
                for t in [ep.t_clear + i for i in range(0, int(ep.t_end - ep.t_clear) - 2)]
            ),
            default=0,
        )
        detail["max_rows_per_s_after_clear"] = round(burst, 2)
    detail["event_problems"] = event_chain_problems(events)
    detail["events"] = len(events)
    detail["runs"] = len({r["run_id"] for r in rows})
    sample_first = next((s.streams.get(sid) for s in w.window(ep.t_pre, ep.t_end) if sid in s.streams), None)
    sample_last = next(
        (s.streams.get(sid) for s in reversed(w.window(ep.t_pre, ep.t_end)) if sid in s.streams), None
    )
    if sample_first and sample_last:
        detail["dropped_beats"] = (
            sample_first["stats"].get("dropped_beats", 0),
            sample_last["stats"].get("dropped_beats", 0),
        )
        detail["dropped_rows"] = sample_last.get("dropped_rows", 0)
    return detail


class EventPoller:
    """Polls a stream's latest run for events and remembers when each was first seen, and
    with which `confirmed` value (None: pending or unconfirmed)."""

    def __init__(self, stack: Stack, sid: str) -> None:
        self.stack, self.sid = stack, sid
        self.first_seen: dict[str, tuple[float, bool | None, int, str | None]] = {}
        self.latest: dict[str, dict[str, Any]] = {}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="fault-events", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        with httpx.Client(base_url=BASE, timeout=10, headers=dict(self.stack.api.http.headers)) as client:
            while not self._stop.wait(0.5):
                try:
                    runs = client.get(f"/api/v1/streams/{self.sid}/runs").json()
                    if not runs:
                        continue
                    for e in client.get(f"/api/v1/runs/{runs[0]['id']}/events").json():
                        self.latest[e["id"]] = e
                        self.first_seen.setdefault(
                            e["id"], (time.time(), e["confirmed"], e["start_ms"], e["to_state"])
                        )
                except httpx.HTTPError, ValueError, KeyError, TypeError:
                    pass

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(5)

    def between(self, t0: float, t1: float) -> list[tuple[str, tuple[float, bool | None, int, str | None]]]:
        return [(i, v) for i, v in self.first_seen.items() if t0 <= v[0] <= t1]


def timed(fn: Callable[[], Any]) -> tuple[Any, float]:
    t0 = time.perf_counter()
    try:
        return fn(), time.perf_counter() - t0
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"[:200], time.perf_counter() - t0


def compile_probe(stack: Stack, question: str, sid: str | None = None) -> dict[str, Any]:
    """`POST /asks/compile` as a client sees it: status, seconds, where the spec came from."""

    def call() -> dict[str, Any]:
        r = stack.api.call(
            "POST", "/asks/compile", {"question": question, **({"stream_id": sid} if sid else {})}, timeout=90
        )
        body = r.json() if r.status_code == 200 else {}
        return {
            "status": r.status_code,
            "source": body.get("source"),
            "warnings": body.get("warnings"),
            "code": None if r.status_code == 200 else r.text[:200],
        }

    result, took = timed(call)
    return {**(result if isinstance(result, dict) else {"error": result}), "seconds": round(took, 1)}


def memory_ask_probe(
    stack: Stack, question: str = "Does a person walk through the scene?", timeout: float = 90
) -> dict[str, Any]:
    """`POST /memory/ask` read to its end: status, seconds, the answer's start or the problem code."""

    def call() -> dict[str, Any]:
        r = stack.api.call("POST", "/memory/ask", {"question": question}, timeout=timeout)
        return {"status": r.status_code, "body": r.text[:300].replace("\n", " ")}

    result, took = timed(call)
    return {**(result if isinstance(result, dict) else {"error": result}), "seconds": round(took, 1)}


def in_background(fn: Callable[[], Any], after_s: float) -> dict[str, Any]:
    """Run `fn` on a thread `after_s` seconds from now; the result lands in the returned dict."""
    holder: dict[str, Any] = {}

    def run() -> None:
        time.sleep(after_s)
        holder["result"] = fn()

    thread = threading.Thread(target=run, name="fault-probe", daemon=True)
    holder["thread"] = thread
    thread.start()
    return holder


class Probe:
    """Calls `fn` every `every` seconds on a thread; keeps (start time, result, seconds) of each call."""

    def __init__(self, fn: Callable[[], Any], every: float = 2.0) -> None:
        self.fn, self.every = fn, every
        self.results: list[tuple[float, Any, float]] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="fault-probe-loop", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            t0 = time.time()
            try:
                value: Any = self.fn()
            except Exception as exc:
                value = type(exc).__name__
            self.results.append((t0, value, time.time() - t0))
            self._stop.wait(self.every)

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(45)

    def values(self, t0: float, t1: float) -> list[Any]:
        return [v for t, v, _ in self.results if t0 <= t <= t1]

    def slowest(self, t0: float, t1: float) -> float:
        """Seconds the slowest call that started in [t0, t1] took."""
        return max((s for t, _, s in self.results if t0 <= t <= t1), default=0.0)


def yes_starts(node: dict[str, Any], t0: float, t1: float) -> int:
    """How many times the fake node's answer turned to yes in [t0, t1] (it is yes first)."""
    period = float(node["flip_period_s"])
    base = float(node["t0"])
    k = 0
    n = 0
    while base + k * 2 * period <= t1:
        if base + k * 2 * period >= t0:
            n += 1
        k += 1
    return n


# --- how long a fault lasts -----------------------------------------------------------------------
#
# Every injected duration and fixed wait goes through `span(short, long)`: the short value by default,
# the original long one with FAULT_LONG=1 (one long variant of each case). FAULT_SCALE multiplies
# whichever is chosen (0.5: half). The short values are chosen against the product's own timeouts
# (docs/operations.md, "What happens when things break"); the bounds the tests assert are unchanged.

LONG = os.environ.get("FAULT_LONG", "") in ("1", "true", "yes")
SCALE = float(os.environ.get("FAULT_SCALE", "1") or 1)


def span(short: float, long: float | None = None) -> int:
    """Seconds: `short` by default, `long` (default: the same) with FAULT_LONG=1; times FAULT_SCALE."""
    chosen = long if LONG and long is not None else short
    return max(1, round(chosen * SCALE))


def known_defect(request: Any, name: str, cases: set[str], reason: str) -> None:
    """Mark the running test `xfail(strict=True)` when `name` is a case with a known defect: the
    suite documents it, and goes red the day the defect is fixed (remove the call then)."""
    import pytest

    if name in cases:
        request.node.add_marker(pytest.mark.xfail(strict=True, reason=reason, raises=AssertionError))
