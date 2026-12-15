"""The template routes on the fake engine: gallery, clip_missing, runs (new and reused
streams), fetch through the API with a local server, and the auth gate."""

from __future__ import annotations

import shutil
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.services.auth import SETUP_CODE_FILE
from openspan03.services.templates import TemplateService, load_manifest
from tests.runtime_support import make_truth_clip
from tests.unit.api_support import PASSWORD, assert_problem
from tests.unit.templates_support import (
    AnyAnswerBackend,
    Served,
    http_server,
    make_template_api,
    sha256,
    write_manifest,
)

TERMINAL = {"stopped", "failed"}


class Gallery:
    def __init__(self, client: TestClient, data_dir: Path, backend: AnyAnswerBackend) -> None:
        self.client, self.data_dir, self.backend = client, data_dir, backend
        self.clips = data_dir / "demos"

    def place(self, clip: Path, template: str) -> None:
        names = {"wildlife": "wildlife-v1.mp4", "robot": "robot-v1.mp4", "security": "security-v1.mp4"}
        self.clips.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(clip, self.clips / names[template])

    def run(self, template: str, **body: Any) -> dict[str, Any]:
        r = self.client.post(f"/api/v1/templates/{template}/run", json=body or None)
        assert r.status_code == 200, r.text
        out: dict[str, Any] = r.json()
        return out

    def wait_done(self, stream_id: str, timeout_s: float = 30.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_s
        status: dict[str, Any] = {}
        while time.monotonic() < deadline:
            status = self.client.get(f"/api/v1/streams/{stream_id}/status").json()
            if status["state"] in TERMINAL:
                return status
            time.sleep(0.05)
        raise AssertionError(f"not done: {status}")


@pytest.fixture(scope="module")
def clip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_truth_clip(tmp_path_factory.mktemp("clip") / "truth.mp4", seconds=4)


@pytest.fixture
def gallery(tmp_path: Path) -> Iterator[Gallery]:
    client, backend = make_template_api(tmp_path, InMemoryStore())
    with client:
        code = (tmp_path / SETUP_CODE_FILE).read_text().strip()
        assert client.post("/api/v1/auth/setup", json={"code": code, "password": PASSWORD}).status_code == 201
        yield Gallery(client, tmp_path, backend)


def test_the_gallery_lists_the_five_templates(gallery: Gallery) -> None:
    r = gallery.client.get("/api/v1/templates")
    assert r.status_code == 200, r.text
    items = r.json()
    assert [t["id"] for t in items] == ["wildlife", "security", "robot", "traffic", "screen"]
    for t in items:
        assert t["clip_available"] is False
        assert t["fetch"]["state"] == "idle"
        assert t["clip"]["sources"][0]["license_quote"]
        assert all(a["spec"] and "expect" in a for a in t["asks"])
    wildlife = items[0]
    assert wildlife["fetch"]["bytes_total"] == wildlife["clip"]["download_bytes"] > 0
    assert items[4]["clip"]["origin"] == "generated"
    one = gallery.client.get("/api/v1/templates/robot").json()
    assert one == items[2]


def test_unknown_templates_are_404(gallery: Gallery) -> None:
    c = gallery.client
    assert_problem(c.get("/api/v1/templates/nope"), 404, "template.not_found")
    assert_problem(c.post("/api/v1/templates/nope/run"), 404, "template.not_found")
    assert_problem(c.post("/api/v1/templates/nope/fetch"), 404, "template.not_found")


def test_running_without_the_clip_says_how_to_fetch_it(gallery: Gallery) -> None:
    body = assert_problem(gallery.client.post("/api/v1/templates/wildlife/run"), 409, "template.clip_missing")
    assert "demos/fetch wildlife" in body["detail"]
    assert "/api/v1/templates/wildlife/fetch" in body["detail"]
    screen = assert_problem(gallery.client.post("/api/v1/templates/screen/run"), 409, "template.clip_missing")
    assert "demos/record-screen" in screen["detail"]


def test_the_screen_clip_is_recorded_not_downloaded(gallery: Gallery) -> None:
    body = assert_problem(
        gallery.client.post("/api/v1/templates/screen/fetch"), 409, "template.clip_not_downloadable"
    )
    assert "demos/record-screen" in body["detail"]


def test_a_template_run_watches_the_clip_with_its_asks(gallery: Gallery, clip: Path) -> None:
    c = gallery.client
    gallery.place(clip, "wildlife")
    assert c.get("/api/v1/templates/wildlife").json()["clip_available"] is True
    out = gallery.run("wildlife")
    assert (out["mode"], out["reused_stream"], out["already_running"]) == ("batch", False, False)
    sid, run_id = out["stream_id"], out["run_id"]
    stream = c.get(f"/api/v1/streams/{sid}").json()
    assert stream["name"] == "Wildlife camera trap (demo)"
    assert stream["kind"] == "file"
    assert stream["cadence_preset"] == "balanced"
    assert stream["upload"]["size"] == clip.stat().st_size
    template = c.get("/api/v1/templates/wildlife").json()
    asks = c.get(f"/api/v1/streams/{sid}/asks").json()
    assert [(a["question"], a["spec"]) for a in asks] == [
        (a["question"], a["spec"]) for a in template["asks"]
    ]
    status = gallery.wait_done(sid)
    assert (status["state"], status["reason"]) == ("stopped", "end of media"), status
    decisions = c.get(f"/api/v1/runs/{run_id}/decisions").json()
    assert {s["ask_id"] for s in decisions["series"]} == {a["id"] for a in asks}
    assert gallery.backend.kinds == {"choice", "count", "bool"}
    assert c.get(f"/api/v1/runs/{run_id}/events").status_code == 200
    # the clip in the demos dir is linked, not moved: deleting the stream keeps it
    assert c.delete(f"/api/v1/streams/{sid}").status_code == 204
    assert (gallery.clips / "wildlife-v1.mp4").stat().st_size == clip.stat().st_size


def test_a_second_run_reuses_the_stream_and_its_asks(gallery: Gallery, clip: Path) -> None:
    c = gallery.client
    gallery.place(clip, "robot")
    first = gallery.run("robot")
    gallery.wait_done(first["stream_id"])
    sid = first["stream_id"]
    asks = c.get(f"/api/v1/streams/{sid}/asks").json()
    edited = c.patch(f"/api/v1/streams/{sid}/asks/{asks[0]['id']}", json={"enabled": False})
    assert edited.status_code == 200, edited.text
    gallery.wait_done(sid)
    again = gallery.run("robot", mode="batch")
    assert again["stream_id"] == sid
    assert again["reused_stream"] is True
    assert again["run_id"] != first["run_id"]
    gallery.wait_done(sid)
    after = c.get(f"/api/v1/streams/{sid}/asks").json()
    assert [a["enabled"] for a in after] == [False, True, True, True]  # the user's edit is kept
    fresh = gallery.run("robot", new_stream=True)
    assert fresh["stream_id"] != sid
    assert fresh["reused_stream"] is False
    assert c.get(f"/api/v1/streams/{fresh['stream_id']}").json()["name"] == "Robot arm (demo 2)"
    gallery.wait_done(fresh["stream_id"])


def test_a_stream_without_enabled_asks_gets_the_template_asks_again(gallery: Gallery, clip: Path) -> None:
    c = gallery.client
    gallery.place(clip, "robot")
    first = gallery.run("robot")
    sid = first["stream_id"]
    gallery.wait_done(sid)
    for a in c.get(f"/api/v1/streams/{sid}/asks").json():
        assert c.delete(f"/api/v1/streams/{sid}/asks/{a['id']}").status_code == 204
    again = gallery.run("robot")
    assert again["stream_id"] == sid
    gallery.wait_done(sid)
    assert len(c.get(f"/api/v1/streams/{sid}/asks").json()) == 4


def test_a_running_template_is_reported_not_restarted(gallery: Gallery, clip: Path) -> None:
    gallery.place(clip, "security")
    live = gallery.run("security", mode="live")  # real time: the 4 s clip is still running
    again = gallery.run("security", mode="live")
    assert again["already_running"] is True
    assert (again["stream_id"], again["run_id"]) == (live["stream_id"], live["run_id"])
    assert again["status"]["state"] in ("starting", "running")
    gallery.client.post(f"/api/v1/streams/{live['stream_id']}/stop")


def test_fetch_through_the_api(gallery: Gallery, tmp_path: Path) -> None:
    data = bytes(range(256)) * 2048
    served = Served(files={"/clip.webm": data})
    with http_server(served) as base:
        manifest = write_manifest(
            tmp_path, {"traffic": [{"url": base + "/clip.webm", "size": len(data), "sha256": sha256(data)}]}
        )
        app: Any = gallery.client.app
        app.state.templates = TemplateService(
            load_manifest(manifest, schemes=("http", "https")),
            clips_dir=gallery.clips,
            executors=app.state.executors,
            clock=app.state.clock,
        )
        r = gallery.client.post("/api/v1/templates/traffic/fetch")
        assert r.status_code == 202, r.text
        assert r.json()["state"] in ("queued", "downloading", "building", "done")
        deadline = time.monotonic() + 30
        status: dict[str, Any] = {}
        while time.monotonic() < deadline:
            status = gallery.client.get("/api/v1/templates/traffic/fetch").json()
            if status["state"] in ("done", "failed"):
                break
            time.sleep(0.05)
    assert status == {"template_id": "traffic", "state": "done", "bytes_done": len(data),
                      "bytes_total": len(data), "error": None}  # fmt: skip
    assert gallery.client.get("/api/v1/templates/traffic").json()["clip_available"] is True


def test_templates_need_a_login(tmp_path: Path) -> None:
    client, _ = make_template_api(tmp_path, InMemoryStore())
    with client:
        assert_problem(client.get("/api/v1/templates"), 401, "auth.required")
        assert_problem(client.post("/api/v1/templates/wildlife/fetch"), 401, "auth.required")
