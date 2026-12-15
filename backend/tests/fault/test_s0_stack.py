"""The stack itself, before any fault: real footage runs, the harness sees it."""

from __future__ import annotations

import time

from tests.fault.support import UPLOAD_CLIP, Stack, wait_until


def test_a_real_clip_runs_as_a_live_camera_and_as_a_batch(stack: Stack) -> None:
    sid = stack.new_monitor("s0 camera")
    time.sleep(12)
    status = stack.status(sid)
    assert status["state"] == "running"
    assert status["mode"] == "live"
    assert status["head_ms"] > 5000
    assert stack.rig.node_control()["last_frame_bytes"] > 1000  # real JPEG frames reached the node

    upload = stack.api.upload(UPLOAD_CLIP)
    batch = stack.api.json(
        "POST", "/streams", {"name": "s0 batch", "kind": "file", "upload_id": upload["id"]}
    )
    stack.api.json("POST", f"/streams/{batch['id']}/asks", {"question": "Is there a person in the frame?"})
    done = wait_until(
        lambda: (
            (st := stack.status(batch["id"]))["state"] == "stopped" and st["reason"] == "end of media" and st
        ),
        300,
        what="batch ends",
    )
    assert done["stats"]["frames"] > 300
    stack.drop_monitor(sid)
