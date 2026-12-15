# ruff: noqa: E501, SIM115, PLC0415, PT018, PLR0915, S608
"""Scenario 6: the data volume of the API is full. The volume is a small tmpfs that exists only
in this project's containers (`OPENSPAN03_FAULT_DATA_SIZE`, default 160 MB); the database is on
its own volume. A filler file takes the free space (real ENOSPC), and is removed to end the fault.

A: an upload in progress when the disk fills. B: a live run and an upload while it is full.
C: retention of old frames (the real retention path: the API restarts, housekeeping runs).
The backup tool's failure is checked by deploy/fault-test/host-checks.sh (it runs on the host)."""

from __future__ import annotations

import contextlib
import os
import time
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from tests.fault.support import (
    BASE,
    UPLOAD_CLIP,
    Stack,
    iso_to_epoch,
    observe,
    record,
    run_episode,
    run_rows,
    span,
    wait_until,
)


def df_free_kb(stack: Stack) -> int:
    _, out = stack.docker.exec("datavol", ["df", "-k", "/data"])
    return int(out.strip().splitlines()[-1].split()[3])


def progressing(stack: Stack, sid: str, seconds: float = 6) -> bool:
    """The stream's head moves (whatever its state says)."""
    h0 = stack.status(sid)["head_ms"]
    time.sleep(seconds)
    return bool(stack.status(sid)["head_ms"] > h0)


def fill(stack: Stack) -> None:
    stack.docker.exec(
        "datavol", ["sh", "-c", "dd if=/dev/zero of=/data/.fill bs=64k 2>/dev/null; sync; true"]
    )


def unfill(stack: Stack) -> None:
    stack.docker.exec("datavol", ["rm", "-f", "/data/.fill"])


def uploads_listing(stack: Stack) -> list[str]:
    _, out = stack.docker.exec("datavol", ["sh", "-c", "ls -A /data/uploads 2>/dev/null; true"])
    return sorted(x for x in out.split() if x)


def throttled_upload(stack: Stack, path: str, on_fraction: float, action: Any) -> tuple[int, str]:
    """POST a real clip slowly (about 2 MB/s); `action()` runs once when `on_fraction` of it is sent."""
    size = os.path.getsize(path)
    boundary = "faultboundary"
    head = f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="clip.mp4"\r\nContent-Type: video/mp4\r\n\r\n'.encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    fired = False

    def body() -> Iterator[bytes]:
        nonlocal fired
        yield head
        sent = 0
        with open(path, "rb") as fh:
            while chunk := fh.read(512 * 1024):
                yield chunk
                sent += len(chunk)
                time.sleep(0.25)
                if not fired and sent >= on_fraction * size:
                    fired = True
                    action()
        yield tail

    r = httpx.post(
        BASE + "/api/v1/uploads",
        content=body(),
        headers={
            "Authorization": f"Bearer {stack.token}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(head) + size + len(tail)),
        },
        timeout=300,
    )
    return r.status_code, r.text[:300]


@pytest.fixture(scope="module")
def monitor(stack: Stack) -> Iterator[str]:
    sid = stack.new_monitor("s6 camera", alert={"on": "yes", "min_duration_s": 0, "cooldown_s": 5})
    yield sid
    unfill(stack)
    stack.drop_monitor(sid)


@pytest.fixture(scope="module")
def episode(stack: Stack, monitor: str) -> dict[str, Any]:
    sid = monitor
    obs: dict[str, Any] = {"free_kb_start": df_free_kb(stack)}
    # A: an upload in progress when the disk fills
    before = uploads_listing(stack)
    status, text = throttled_upload(stack, UPLOAD_CLIP, 0.3, lambda: fill(stack))
    obs["A"] = {
        "status": status,
        "body": text,
        "files_before": before,
        "files_after": uploads_listing(stack),
        "free_kb_full": df_free_kb(stack),
    }
    unfill(stack)
    wait_until(lambda: progressing(stack, sid), 120, every=1, what="frames flow again after space is back")
    time.sleep(span(10, 30))
    st = stack.status(sid)
    obs["A"]["state_after"] = (st["state"], st["reason"])
    obs["A"]["restarts"] = st["stats"].get("restarts")
    # the run of phase B starts clean (a new monitor)
    stack.drop_monitor(sid)
    sid = stack.new_monitor("s6 camera B", alert={"on": "yes", "min_duration_s": 0, "cooldown_s": 5})
    obs["sid"] = sid
    time.sleep(span(5, 10))
    # B: a live run and an upload on a full disk
    probes: dict[str, Any] = {}

    def apply() -> None:
        fill(stack)

        def attempt() -> None:
            time.sleep(10)
            t0 = time.time()
            r = stack.api.call(
                "POST",
                "/uploads",
                files={"file": ("clip.mp4", open(UPLOAD_CLIP, "rb"), "video/mp4")},
                timeout=120,
            )
            probes["upload"] = {
                "status": r.status_code,
                "seconds": round(time.time() - t0, 1),
                "body": r.text[:200],
            }
            probes["list"] = stack.api.get("/streams").status_code
            probes["ready"] = stack.anon.http.get("/readyz").status_code
            probes["login"] = stack.session_api().get("/auth/me").status_code

        import threading

        t = threading.Thread(target=attempt, daemon=True)
        t.start()
        probes["thread"] = t

    ep = run_episode(
        stack,
        sid,
        apply,
        lambda: unfill(stack),
        pre_s=span(10, 15),
        fault_s=span(60, 75),
        recover_timeout_s=120,
        settle_s=span(10, 20),
    )
    probes["thread"].join(150)
    obs["B"] = observe(stack, ep)
    obs["B"]["probes"] = {k: v for k, v in probes.items() if k != "thread"}
    obs["B"]["files_after"] = uploads_listing(stack)
    obs["B"]["free_kb_after"] = df_free_kb(stack)
    runs = stack.api.json("GET", f"/streams/{sid}/runs")
    obs["B"]["runs"] = len(runs)
    final = stack.status(sid)
    obs["B"]["state_after"] = (final["state"], final["reason"])
    obs["B"]["restarts"] = final["stats"].get("restarts")
    obs["B"]["run_states"] = [(r["active"], r["ended_at"] is not None) for r in runs[:4]]
    _, events = run_rows(stack, sid)
    fault_events = [e for e in events if ep.t_apply <= wait_time(stack, runs, e) <= ep.t_clear]
    codes: dict[int, int] = {}
    for e in fault_events:
        if e.get("frame_url"):
            c = stack.api.get(e["frame_url"]).status_code
            codes[c] = codes.get(c, 0) + 1
    obs["B"]["event_frames_in_fault"] = codes
    obs["B"].update(disk_note_timing(stack, sid, ep))
    stack.drop_monitor(sid)
    return obs


def disk_note_timing(stack: Stack, sid: str, ep: Any) -> dict[str, Any]:
    """From the watcher's samples: when the stream's `disk_full` note appeared and went again, and what
    system status said about the disk."""
    w = stack.watcher
    assert w is not None
    samples = w.window(ep.t_apply, ep.t_end)

    def has_note(sample: Any) -> bool:
        return any(n.get("code") == "disk_full" for n in sample.streams.get(sid, {}).get("notes", []))

    first = next((s.t for s in samples if has_note(s)), None)
    cleared = next((s.t for s in samples if s.t > ep.t_clear and not has_note(s)), None)
    note = next(
        (n for s in samples for n in s.streams.get(sid, {}).get("notes", []) if n.get("code") == "disk_full"),
        None,
    )
    levels = sorted({s.storage["level"] for s in w.window(ep.t_apply, ep.t_clear) if s.storage})
    return {
        "disk_note_after_s": None if first is None else round(first - ep.t_apply, 1),
        "disk_note_cleared_s": None if cleared is None else round(cleared - ep.t_clear, 1),
        "disk_note": note,
        "storage_levels": levels,
    }


def wait_time(stack: Stack, runs: list[dict[str, Any]], event: dict[str, Any]) -> float:
    run = next(r for r in runs if r["id"] == event["run_id"])
    return float(iso_to_epoch(run["started_at"]) + event["start_ms"] / 1000)


def test_an_upload_in_progress_fails_cleanly_and_leaves_no_partial_file(episode: dict[str, Any]) -> None:
    a = episode["A"]
    assert a["status"] == 507 and "upload.no_space" in a["body"], a
    assert a["files_after"] == a["files_before"], a


def test_a_new_upload_on_a_full_disk_is_refused_with_a_coded_problem(episode: dict[str, Any]) -> None:
    up = episode["B"]["probes"]["upload"]
    assert up["status"] == 507 and "upload.no_space" in up["body"] and up["seconds"] <= 15, up
    assert episode["B"]["files_after"] == episode["A"]["files_before"]


def test_the_database_on_its_own_volume_keeps_working(episode: dict[str, Any]) -> None:
    p = episode["B"]["probes"]
    assert (p["list"], p["ready"], p["login"]) == (200, 200, 200), p
    assert episode["B"]["rows_in_fault"] > 0, "decisions stopped being stored while the data volume was full"


def test_the_live_run_survives_a_full_disk(episode: dict[str, Any]) -> None:
    """The frame store skips the frames it cannot write (disk_frames.py); the analysis goes on."""
    b = episode["B"]
    assert all(s != "failed" for s, _ in b["states_fault"]), b["states_fault"]
    assert b["stuck_running_s"] <= 10
    assert b["runs"] == 1, f"the full disk made the monitor start {b['runs']} runs"


def test_the_stream_says_the_disk_is_full(episode: dict[str, Any]) -> None:
    """A coded note `disk_full` with a plain sentence appears within a few beats and goes when writes work."""
    b = episode["B"]
    reasons = " ".join(str(r) for _, r in b["states_fault"]).lower()
    assert "disk" in reasons, b["states_fault"]
    assert b["disk_note_after_s"] is not None and b["disk_note_after_s"] <= 15, b["disk_note_after_s"]
    assert b["disk_note_cleared_s"] is not None and b["disk_note_cleared_s"] <= 20, b["disk_note_cleared_s"]
    note = b["disk_note"]
    assert "full" in note["text"] and "skipped" in note["text"] and "free of" in note["text"], note
    assert note["raw"] and "ENOSPC" in note["raw"], note


def test_system_status_shows_the_disk_full_and_its_thresholds(episode: dict[str, Any]) -> None:
    b = episode["B"]
    assert "full" in b["storage_levels"], b["storage_levels"]


def test_the_app_recovers_by_itself_when_space_is_back(episode: dict[str, Any]) -> None:
    b = episode["B"]
    assert b["recover_s"] is not None and b["recover_s"] <= 60, b["recover_s"]
    assert b["runs"] <= 2, f"the full disk made the monitor start {b['runs']} runs"


def test_event_frames_taken_while_full_are_a_clean_404(episode: dict[str, Any]) -> None:
    codes = episode["B"]["event_frames_in_fault"]
    assert set(codes) <= {200, 404}, codes


def test_the_event_loop_stays_responsive(episode: dict[str, Any]) -> None:
    lat = episode["B"]["healthz_fault"]
    assert lat["failed"] == 0 and lat["max_ms"] < 1500, lat


def test_zz_record(episode: dict[str, Any]) -> None:
    a, b = episode["A"], episode["B"]
    bad = []
    if not (a["status"] == 507 and a["files_after"] == a["files_before"]):
        bad.append("upload in progress")
    if b["recover_s"] is None or b["recover_s"] > 60:
        bad.append("recovery")
    if any(s == "failed" for s, _ in b["states_fault"]) or b["runs"] > 2:
        bad.append("run failed or restarted")
    observed = (
        f"A upload mid-flight: {a['status']} {a['body'][:90]!r}, files {len(a['files_before'])}->{len(a['files_after'])}; "
        f"B full for 75 s: stream {b['states_fault']}, runs {b['runs']} {b['run_states']}, upload {b['probes'].get('upload')}, "
        f"list/ready/login {b['probes'].get('list')}/{b['probes'].get('ready')}/{b['probes'].get('login')}, rows in fault {b['rows_in_fault']}, "
        f"event frames {b['event_frames_in_fault']}, healthz max {b['healthz_fault']['max_ms']} ms; free KB {episode['free_kb_start']}->{a['free_kb_full']}->{b['free_kb_after']}"
    )
    record(
        "6 disk",
        "data volume full",
        "coded problems, no partial file, db unaffected, recovers by itself",
        observed + (f" PROBLEMS: {bad}" if bad else ""),
        "holds" if not bad else "defect",
        b["recover_s"],
    )


def test_retention_removes_frames_of_a_run_older_than_the_stream_retention(
    stack: Stack, episode: dict[str, Any]
) -> None:
    """A file stream with `retention_days` 1 and a finished run that ended 3 days ago (its row and
    its files are made old): after the API restarts, the age pass removes the run's ring frames.
    Frames an event or a note points to stay, so an event keeps its picture."""
    del episode  # the disk is free again here
    upload = stack.api.upload(UPLOAD_CLIP)
    stream = stack.api.json(
        "POST",
        "/streams",
        {"name": "s6 retention", "kind": "file", "upload_id": upload["id"], "retention_days": 1},
    )
    stack.api.json("POST", f"/streams/{stream['id']}/asks", {"question": "Is there a person in the frame?"})
    done = wait_until(
        lambda: (
            (st := stack.status(stream["id"]))["state"] == "stopped" and st["reason"] == "end of media" and st
        ),
        300,
    )
    run_id = done["run_id"]
    run_dir = f"/data/frames/{run_id}"
    assert stack.docker.exec("datavol", ["test", "-d", run_dir])[0] == 0
    stack.docker.exec("datavol", ["sh", "-c", f"find {run_dir} -exec touch -d '3 days ago' {{}} + ; true"])
    stack.docker.sql(
        f"update runs set started_at = now() - interval '3 days 1 hour', ended_at = now() - interval '3 days' "
        f"where id = '{run_id}'"
    )

    def count(where: str) -> int:
        _, out = stack.docker.exec("datavol", ["sh", "-c", f"find {where} -name '*.jpg' 2>/dev/null | wc -l"])
        return int(out.strip() or 0)

    stack.docker.action("api", "restart", t=10)
    wait_until(lambda: stack.anon.http.get("/readyz").status_code == 200, 120, what="ready")
    # the age pass runs about 5 s after the start; wait for its result, not for a fixed time
    with contextlib.suppress(TimeoutError):
        wait_until(lambda: count(f"{run_dir}/ring") == 0, span(45, 90), every=3, what="the age pass")
    ring_left, all_left = count(f"{run_dir}/ring"), count(run_dir)
    used = int(
        stack.docker.sql(
            f"select count(*) from frames f where f.run_id = '{run_id}' and "
            "(exists (select 1 from events e where e.frame_id = f.id) "
            "or exists (select 1 from memory_notes n where n.keyframe_id = f.id))"
        )
    )
    status = stack.api.json("GET", "/system/status")["storage"]
    stack.api.call("DELETE", f"/streams/{stream['id']}")
    assert ring_left == 0, f"{ring_left} ring frames of a run past its stream's retention are still there"
    assert all_left <= used, (all_left, used)  # what is left is what events and notes use
    assert status["age"]["passes"] >= 1 and status["age"]["frames_deleted"] > 0, status["age"]


def clear_other_runs(stack: Stack) -> None:
    """Delete the finished batch streams earlier scenarios left (their runs keep fresh frames on the
    volume). The pass counts every frame it may not take as part of what it could free in total, so
    the 'other data' case needs a volume whose only frames are its own."""
    listing = stack.api.json("GET", "/streams")
    streams = listing["items"] if isinstance(listing, dict) else listing
    for s in streams:
        if s["kind"] == "file":
            stack.api.call("DELETE", f"/streams/{s['id']}")  # a running one answers 409: it is left
    _, left = stack.docker.exec("datavol", ["sh", "-c", "ls -A /data/frames 2>/dev/null; true"])
    assert not left.split(), f"frames of other runs are still on the volume: {left.split()}"


def emergency_episode(
    stack: Stack, name: str, *, old: bool, leave_kb: int, note: str | None, alone: bool = False
) -> dict[str, Any]:
    """A finished run's frames (4 MB) on the data volume, made 3 days old when `old`, then the volume
    filled with a filler file to within `leave_kb` of full (under the 3 % low-water mark of this stack).
    Returns what the volume and the frames looked like once the pass had decided."""
    if alone:
        clear_other_runs(stack)
    upload = stack.api.upload(UPLOAD_CLIP)
    stream = stack.api.json("POST", "/streams", {"name": name, "kind": "file", "upload_id": upload["id"]})
    stack.api.json("POST", f"/streams/{stream['id']}/asks", {"question": "Is there a person in the frame?"})
    done = wait_until(
        lambda: (
            (st := stack.status(stream["id"]))["state"] == "stopped" and st["reason"] == "end of media" and st
        ),
        300,
    )
    run_dir = f"/data/frames/{done['run_id']}"
    if old:
        stack.docker.exec(
            "datavol", ["sh", "-c", f"find {run_dir} -exec touch -d '3 days ago' {{}} + ; true"]
        )

    def frames_kb() -> int:
        _, out = stack.docker.exec("datavol", ["sh", "-c", f"du -sk {run_dir} 2>/dev/null | cut -f1"])
        return int(out.strip() or 0)

    out: dict[str, Any] = {"kb_before": frames_kb(), "uploads": uploads_listing(stack)}
    assert out["kb_before"] > 0
    stack.docker.exec(
        "datavol",
        [
            "sh",
            "-c",
            # fallocate takes the space at once; a slow dd would pass through the low-water band and
            # the pass could (rightly) delete frames while the disk is still filling
            f"n=$(( {max(df_free_kb(stack) - leave_kb, 1)} )); fallocate -l ${{n}}k /data/.fill 2>/dev/null "
            "|| dd if=/dev/zero of=/data/.fill bs=1k count=$n 2>/dev/null; sync; true",
        ],
    )
    out["free_full"] = df_free_kb(stack)
    passes_before = stack.api.json("GET", "/system/status")["storage"]["emergency"]["passes"]

    def decided() -> dict[str, Any] | None:
        # a deleting pass counts up; a pass that decides not to delete sets the note (the code asked for)
        storage: dict[str, Any] = stack.api.json("GET", "/system/status")["storage"]
        if note is not None:
            return storage if (storage["note"] or {}).get("code") == note else None
        return storage if storage["emergency"]["passes"] > passes_before else None

    t0 = time.time()
    try:
        out["status"] = wait_until(decided, 120, every=3, what="the emergency pass")
    except TimeoutError as exc:
        _, logs = stack.docker.exec(
            "datavol", ["sh", "-c", "df -k /data; du -sk /data/frames /data/uploads; true"]
        )
        last = stack.api.json("GET", "/system/status")["storage"]
        raise AssertionError(f"no decision (wanted note {note}): {last}; {logs}; frames {out}") from exc
    out["took_s"] = time.time() - t0
    out["free_after"], out["kb_after"] = df_free_kb(stack), frames_kb()
    out["uploads_after"] = uploads_listing(stack)
    unfill(stack)
    out["healthz"] = stack.watcher.latency(t0, time.time()) if stack.watcher else {}
    stack.api.call("DELETE", f"/streams/{stream['id']}")
    return out


def test_the_emergency_pass_frees_the_oldest_frames_when_the_disk_runs_low(
    stack: Stack, episode: dict[str, Any]
) -> None:
    """Old frames of a finished run, the volume filled to within 2 MB (under the 3 % low-water mark): the
    pass deletes them down to the high-water mark, counts them, leaves the uploads alone, and says so."""
    del episode
    e = emergency_episode(stack, "s6 emergency", old=True, leave_kb=2000, note=None)
    emergency = e["status"]["emergency"]
    assert emergency["frames_deleted"] > 0 and emergency["bytes_freed"] > 0, emergency
    assert emergency["last_resort_frames"] == 0 and emergency["last_result"], emergency
    assert "oldest first" in emergency["last_result"], emergency
    assert e["status"]["note"] is None, e["status"]["note"]
    assert e["kb_after"] < e["kb_before"] and e["free_after"] > e["free_full"], e
    assert e["uploads_after"] == e["uploads"], e  # uploads are never touched
    assert e["took_s"] <= 100, e["took_s"]
    assert e["healthz"].get("failed", 0) == 0 and e["healthz"].get("max_ms", 0) < 1500, e["healthz"]


def test_fresh_frames_are_kept_by_the_floor_and_the_status_says_so(
    stack: Stack, episode: dict[str, Any]
) -> None:
    """The same disk with frames that are minutes old: the 24 h floor keeps them, nothing is deleted, the
    status note is `disk_recent_floor`."""
    del episode
    e = emergency_episode(stack, "s6 floor", old=False, leave_kb=2000, note="disk_recent_floor")
    note = e["status"]["note"]
    assert note and note["code"] == "disk_recent_floor", e["status"]
    assert e["kb_after"] == e["kb_before"], e  # nothing was deleted


def test_when_other_data_fills_the_disk_open_spans_frames_are_not_deleted(
    stack: Stack, episode: dict[str, Any]
) -> None:
    """Old frames, but the filler (other data) leaves only 200 KB: the frames (about 4 MB) could not
    bring the volume to the high-water mark, so none is deleted and the note says the disk is filled by
    something else. The volume holds no other frames: with fresh frames of other runs beside them the
    note would be `disk_recent_floor` instead (still nothing deleted; a unit test covers that), and
    the full suite leaves such runs from scenarios 0 and 1."""
    del episode
    e = emergency_episode(
        stack, "s6 other data", old=True, leave_kb=200, note="disk_full_other_data", alone=True
    )
    note = e["status"]["note"]
    assert note and note["code"] == "disk_full_other_data", e["status"]
    assert "would not help" in note["text"], note
    assert e["kb_after"] == e["kb_before"], e  # nothing was deleted
