"""H6 (and task 0.6): server lifecycle of the fast model server.

Subcommands:
  load   stop the server, start it, and record load time (to /health 200), cold start to the
         first decision answer, process RSS and GPU memory (GTT + VRAM delta from sysfs).
         The start/stop commands are given as arguments, so nothing about the host is built in.
  sleep  the server must run with --sleep-idle-seconds N: records memory awake, time until
         /props reports is_sleeping, memory asleep, and the wake latency of the next decision.

    python3 h6_lifecycle.py load --label m --start-cmd "serve-script fast m" --stop-cmd "serve-script stop fast"
    python3 h6_lifecycle.py sleep --label m --idle 10
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
import time
import urllib.error
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import (  # noqa: E402
    Client,
    asks,
    base_parser,
    dump_json,
    gpu_gtt_used,
    gpu_vram_used,
    load_frames,
    pid_on_port,
    pid_rss,
    read_key,
    timings,
    unique,
    write_csv,
)
from h1_readout import body_a  # noqa: E402

MIB = 1024 * 1024


def health(c: Client) -> int:
    try:
        code, _, _ = c.get("/health")
        return code
    except (urllib.error.URLError, ConnectionError, TimeoutError, OSError):
        return 0


def decide(c: Client, frame: bytes) -> tuple[float, dict[str, Any]]:
    t0 = time.perf_counter()
    code, r, _ = c.post("/v1/chat/completions", body_a([frame], asks(1)[0]))
    dt = (time.perf_counter() - t0) * 1000
    if code != 200:
        raise RuntimeError(f"{code} {str(r)[:300]}")
    return dt, r


def port_of(url: str) -> int:
    tail = url.rstrip("/").rsplit(":", 1)[-1]
    return int(tail) if tail.isdigit() else 80


def cmd_load(a: Any, c: Client, frames: list[bytes]) -> dict[str, Any]:
    subprocess.run(shlex.split(a.stop_cmd), check=False, capture_output=True)
    t_wait = time.perf_counter()
    while health(c) != 0 and time.perf_counter() - t_wait < 30:
        time.sleep(0.1)
    time.sleep(3)
    gtt0, vram0 = gpu_gtt_used(), gpu_vram_used()
    t0 = time.perf_counter()
    proc = subprocess.Popen(shlex.split(a.start_cmd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    ready_s = -1.0
    while time.perf_counter() - t0 < a.timeout:
        if health(c) == 200:
            ready_s = time.perf_counter() - t0
            break
        if proc.poll() not in (None, 0):
            break
        time.sleep(0.05)
    if ready_s < 0:
        start_out = proc.communicate(timeout=a.timeout)[0]
        keys = ("load_to_health_s", "cold_start_to_first_answer_s", "first_answer_ms", "second_answer_ms_new_frame",
                "rss_mib", "gtt_delta_mib", "vram_delta_mib", "first_prompt_n", "modalities", "build")
        fail: dict[str, Any] = {"model": a.label, "loads": False, **{k: "" for k in keys}}
        fail["error"] = " ".join(start_out.split())[-300:]
        return fail
    first_ms, r = decide(c, unique(frames[0], "cold"))
    cold_s = time.perf_counter() - t0
    proc.communicate(timeout=a.timeout)  # the start command may poll /health on its own
    second_ms, _ = decide(c, unique(frames[1 % len(frames)], "warm"))
    pid = pid_on_port(port_of(a.url))
    props = c.props()
    return {
        "model": a.label,
        "loads": True,
        "load_to_health_s": round(ready_s, 2),
        "cold_start_to_first_answer_s": round(cold_s, 2),
        "first_answer_ms": round(first_ms, 1),
        "second_answer_ms_new_frame": round(second_ms, 1),
        "rss_mib": round(pid_rss(pid) / MIB),
        "gtt_delta_mib": round((gpu_gtt_used() - gtt0) / MIB),
        "vram_delta_mib": round((gpu_vram_used() - vram0) / MIB),
        "first_prompt_n": timings(r)["prompt_n"],
        "modalities": json.dumps(props.get("modalities")),
        "build": props.get("build_info"),
        "error": "",
    }


def cmd_sleep(a: Any, c: Client, frames: list[bytes]) -> dict[str, Any]:
    pid = pid_on_port(port_of(a.url))
    decide(c, unique(frames[0], "s0"))
    awake_ms, _ = decide(c, unique(frames[1 % len(frames)], "s1"))
    gtt_awake, rss_awake = gpu_gtt_used(), pid_rss(pid)
    t0 = time.perf_counter()
    slept_after = -1.0
    while time.perf_counter() - t0 < a.idle + 120:
        if c.props().get("is_sleeping"):
            slept_after = time.perf_counter() - t0
            break
        time.sleep(0.2)
    time.sleep(2)
    gtt_sleep, rss_sleep = gpu_gtt_used(), pid_rss(pid)
    wake_ms, _ = decide(c, unique(frames[2 % len(frames)], "wake"))
    after_ms, _ = decide(c, unique(frames[3 % len(frames)], "after"))
    return {
        "model": a.label,
        "idle_setting_s": a.idle,
        "sleeping_after_s": round(slept_after, 1),
        "gtt_awake_mib": round(gtt_awake / MIB),
        "gtt_asleep_mib": round(gtt_sleep / MIB),
        "gtt_released_mib": round((gtt_awake - gtt_sleep) / MIB),
        "rss_awake_mib": round(rss_awake / MIB),
        "rss_asleep_mib": round(rss_sleep / MIB),
        "decision_awake_ms": round(awake_ms, 1),
        "wake_first_decision_ms": round(wake_ms, 1),
        "next_decision_ms": round(after_ms, 1),
    }


def main() -> None:
    p = base_parser(__doc__ or "")
    p.add_argument("command", choices=["load", "sleep"])
    p.add_argument("--start-cmd", default="")
    p.add_argument("--stop-cmd", default="")
    p.add_argument("--idle", type=float, default=10.0)
    p.add_argument("--timeout", type=float, default=300.0)
    a = p.parse_args()
    c = Client(a.url, read_key(a.key_file))
    frames = [j for _, j in load_frames(a.images)]
    out = Path(a.out)
    res = cmd_load(a, c, frames) if a.command == "load" else cmd_sleep(a, c, frames)
    print(json.dumps(res, indent=1))
    dump_json(out / f"h6_{a.command}_{a.label}.json", res)
    write_csv(out / f"h6_{a.command}.csv", [res], append=True)


if __name__ == "__main__":
    main()
