"""Camera templates: the four built-in ones, the user's own (CRUD, limits, scopes, audit) and
using one (a new stream from a link, or asks added to a stream; one transaction)."""

# ruff: noqa: PT018  # each check reads one fact of one response
from __future__ import annotations

from typing import Any

import pytest

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.domain.asks import AskSpec
from openspan03.domain.camera_templates import MAX_TEMPLATE_ASKS
from openspan03.domain.models import AuditEntry
from openspan03.ports.repositories import UnitOfWork
from openspan03.services.camera_templates import BUILTIN_TEMPLATES, same_wording
from tests.unit.api_support import (  # noqa: F401  # fixtures
    Api,
    api_fixture,
    assert_problem,
    make_api,
    make_store_fixture,
)

URL = "/api/v1/camera-templates"
RTSP = "rtsp://cam.example/front"
YES_NO = {
    "kind": "bool",
    "probe": "Is a person visible?",
    "options": [
        {"label": "A", "key": "yes", "description": "Yes."},
        {"label": "B", "key": "no", "description": "No."},
    ],
    "target": "person",
}


def own(
    name: str = "My door", questions: tuple[str, ...] = ("Is a person visible?", "Is it dark?")
) -> dict[str, Any]:
    return {
        "name": name,
        "description": "Around the back door.",
        "asks": [{"question": q} for q in questions],
    }


def make(api: Api, **kw: Any) -> dict[str, Any]:
    r = api.client.post(URL, json=own(**kw))
    assert r.status_code == 201, r.text
    body: dict[str, Any] = r.json()
    return body


def test_the_four_built_in_templates_are_valid_and_listed_first(api: Api) -> None:
    made = make(api, name="Aardvark cam")
    items = api.client.get(URL).json()
    assert [t["id"] for t in items[:4]] == ["front-door", "driveway", "yard", "shop-office"]
    assert [t["name"] for t in items[:4]] == [
        "Front door / entrance",
        "Driveway / parking",
        "Yard / wildlife feeder",
        "Shop or office interior",
    ]
    assert all(t["builtin"] and t["created_at"] is None for t in items[:4])
    assert items[4]["id"] == made["id"] and items[4]["builtin"] is False
    for t in items[:4]:
        assert 3 <= len(t["asks"]) <= 5
        for ask in t["asks"]:
            AskSpec.model_validate(ask["spec"])
            assert ask["preview"]


def test_built_in_asks_have_no_duplicates_and_alerts_only_where_suggested() -> None:
    for t in BUILTIN_TEMPLATES:
        questions = [a.question for a in t.asks]
        assert len(set(questions)) == len(questions)
        assert all(len(q) <= 60 for q in questions)
    alerts = {(t.id, a.question) for t in BUILTIN_TEMPLATES for a in t.asks if a.spec.alert is not None}
    assert alerts == {("front-door", "Is a person at the door?"), ("driveway", "Is a person in view?")}


def test_a_built_in_template_cannot_be_changed_or_deleted(api: Api) -> None:
    assert_problem(
        api.client.patch(f"{URL}/front-door", json={"name": "Mine"}), 403, "camera_template.builtin"
    )
    assert_problem(api.client.delete(f"{URL}/driveway"), 403, "camera_template.builtin")
    assert api.client.get(f"{URL}/yard").json()["name"] == "Yard / wildlife feeder"
    assert_problem(api.client.get(f"{URL}/nope"), 404, "resource.not_found")


def test_make_read_edit_delete_an_own_template(api: Api) -> None:
    made = make(api)
    assert made["name"] == "My door" and len(made["asks"]) == 2
    assert made["created_at"] and made["builtin"] is False
    assert api.client.get(f"{URL}/{made['id']}").json()["description"] == "Around the back door."
    r = api.client.patch(
        f"{URL}/{made['id']}", json={"name": "Back door", "asks": [{"question": "Is a car there?"}]}
    )
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Back door" and [a["question"] for a in r.json()["asks"]] == [
        "Is a car there?"
    ]
    assert r.json()["description"] == "Around the back door."
    assert api.client.delete(f"{URL}/{made['id']}").status_code == 204
    assert_problem(api.client.get(f"{URL}/{made['id']}"), 404, "resource.not_found")
    assert_problem(api.client.delete(f"{URL}/{made['id']}"), 404, "resource.not_found")


def test_a_spec_with_options_survives_the_round_trip(api: Api) -> None:
    spec = dict(
        YES_NO, localize={"heatmap": False}, alert={"on": "yes", "min_duration_s": 1, "cooldown_s": 30}
    )
    body = {"name": "With spec", "asks": [{"question": "Is a person visible?", "spec": spec}]}
    r = api.client.post(URL, json=body)
    assert r.status_code == 201, r.text
    ask = r.json()["asks"][0]
    assert ask["spec"]["localize"]["heatmap"] is False and ask["suggests_alert"] is True
    assert ask["spec"]["alert"]["cooldown_s"] == 30


def test_names_are_unique_per_install_ignoring_case_and_built_in_names_are_taken(api: Api) -> None:
    make(api, name="Back door")
    assert_problem(api.client.post(URL, json=own("  back   DOOR ")), 409, "resource.conflict")
    assert_problem(api.client.post(URL, json=own("front door / ENTRANCE")), 409, "resource.conflict")
    other = make(api, name="Garage")
    assert_problem(
        api.client.patch(f"{URL}/{other['id']}", json={"name": "back door"}), 409, "resource.conflict"
    )
    assert_problem(
        api.client.patch(f"{URL}/{other['id']}", json={"name": "Driveway / parking"}),
        409,
        "resource.conflict",
    )
    assert api.client.patch(f"{URL}/{other['id']}", json={"name": "garage"}).status_code == 200  # itself


@pytest.mark.parametrize(
    "body",
    [
        {"name": "", "asks": [{"question": "Is it dark?"}]},
        {"name": "x" * 81, "asks": [{"question": "Is it dark?"}]},
        {"name": "ok", "description": "d" * 501, "asks": [{"question": "Is it dark?"}]},
        {"name": "ok", "asks": []},
        {"name": "ok", "asks": [{"question": "q"}] * (MAX_TEMPLATE_ASKS + 1)},
        {"name": "ok", "asks": [{"question": "q" * 501}]},
        {"name": "ok", "asks": [{"question": "   "}]},
        {"name": "ok", "asks": [{"question": "Is it dark?"}], "extra": 1},
        {"name": "ok", "asks": [{"question": "Is it dark?", "spec": {"kind": "bool"}}]},
    ],
)
def test_validation_limits(api: Api, body: dict[str, Any]) -> None:
    assert_problem(api.client.post(URL, json=body), 422, "request.invalid")


def test_the_limit_on_own_templates_is_a_409(tmp_path: Any) -> None:
    client, backend = make_api(tmp_path, InMemoryStore(), max_camera_templates=1)
    with client:
        small = Api(client, InMemoryStore(), tmp_path, backend)
        small.login()
        make(small, name="One")
        assert_problem(client.post(URL, json=own("Two")), 409, "limit.camera_templates")


def test_a_read_token_lists_and_reads_but_cannot_write(api: Api) -> None:
    made = make(api)
    token = api.client.post("/api/v1/tokens", json={"name": "ro", "scope": "read"}).json()["token"]
    h = {"Authorization": f"Bearer {token}"}
    assert api.client.get(URL, headers=h).status_code == 200
    assert api.client.get(f"{URL}/{made['id']}", headers=h).status_code == 200
    for r in (
        api.client.post(URL, json=own("Z"), headers=h),
        api.client.patch(f"{URL}/{made['id']}", json={"name": "Z"}, headers=h),
        api.client.delete(f"{URL}/{made['id']}", headers=h),
        api.client.post(f"{URL}/front-door/apply", json={"uri": RTSP, "name": "x"}, headers=h),
    ):
        assert_problem(r, 403, "token.read_only")


def test_writes_are_audited(api: Api) -> None:
    made = make(api)
    api.client.patch(f"{URL}/{made['id']}", json={"description": "New."})
    api.client.delete(f"{URL}/{made['id']}")

    async def recent(uow: UnitOfWork) -> list[AuditEntry]:
        return await uow.audit.list_recent(limit=50)

    actions = [e.action for e in api.read(recent) if e.action.startswith("camera_template.")]
    assert sorted(actions) == ["camera_template.create", "camera_template.delete", "camera_template.update"]
    entry = next(e for e in api.read(recent) if e.action == "camera_template.create")
    assert entry.actor_user_id and entry.detail["template_id"] == made["id"]


# --- using a template ----------------------------------------------------------------------------


def streams(api: Api) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = api.client.get("/api/v1/streams").json()
    return out


def test_apply_makes_a_stream_with_all_the_asks_and_does_not_start_it(api: Api) -> None:
    r = api.client.post(f"{URL}/front-door/apply", json={"uri": RTSP, "name": "Front"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["created_stream"] is True and body["stream"]["kind"] == "rtsp"
    assert [a["question"] for a in body["added"]] == [a.question for a in BUILTIN_TEMPLATES[0].asks]
    assert body["skipped"] == []
    assert all(a["spec"]["alert"] is None for a in body["added"])  # suggested alerts are off unless chosen
    sid = body["stream"]["id"]
    assert api.status(sid)["state"] == "idle"
    assert len(api.client.get(f"/api/v1/streams/{sid}/asks").json()) == 4
    assert "uri" not in body["stream"]


def test_apply_with_a_choice_of_asks_and_a_kept_alert(api: Api) -> None:
    r = api.client.post(
        f"{URL}/front-door/apply",
        json={"uri": RTSP, "name": "Front", "asks": [{"index": 2}, {"index": 0, "alert": True}]},
    )
    assert r.status_code == 201, r.text
    added = r.json()["added"]
    assert [a["question"] for a in added] == [
        "Is a person at the door?",
        "Is a package on the ground near the door?",
    ]
    assert added[0]["spec"]["alert"]["on"] == "yes" and added[1]["spec"].get("alert") is None


def test_an_https_link_becomes_an_http_stream_and_the_link_rules_are_the_same(api: Api) -> None:
    ok = api.client.post(
        f"{URL}/driveway/apply", json={"uri": "https://www.youtube.com/watch?v=abc", "name": "Y"}
    )
    assert ok.status_code == 201 and ok.json()["stream"]["kind"] == "http"
    for bad in (
        "ftp://cam.example/x",
        "rtsp://169.254.169.254/x",
        "http://127.0.0.1:8080/x",
        "rtsp://cam example/x",
    ):
        r = api.client.post(f"{URL}/driveway/apply", json={"uri": bad, "name": "Bad"})
        assert_problem(r, 422, "request.invalid")
    assert [s["name"] for s in streams(api)] == ["Y"]  # the refused ones left nothing


def test_apply_to_a_taken_name_or_a_full_install_leaves_nothing_behind(api: Api) -> None:
    api.client.post("/api/v1/streams", json={"name": "Front", "kind": "rtsp", "uri": RTSP})
    r = api.client.post(f"{URL}/front-door/apply", json={"uri": "rtsp://other.example/x", "name": "Front"})
    assert_problem(r, 409, "resource.conflict")
    assert len(streams(api)) == 1


def test_apply_body_must_name_one_target(api: Api) -> None:
    for body in (
        {},
        {"uri": RTSP},
        {"uri": RTSP, "name": "x", "stream_id": "abc"},
        {"stream_id": "abc", "name": "x"},
        {"uri": RTSP, "name": "x", "asks": [{"index": 0}, {"index": 0}]},
    ):
        assert_problem(api.client.post(f"{URL}/front-door/apply", json=body), 422, "request.invalid")
    assert_problem(
        api.client.post(f"{URL}/front-door/apply", json={"uri": RTSP, "name": "x", "asks": [{"index": 9}]}),
        422,
        "request.invalid",
    )
    assert_problem(
        api.client.post(f"{URL}/nope/apply", json={"uri": RTSP, "name": "x"}), 404, "resource.not_found"
    )
    assert streams(api) == []


def test_adding_to_an_existing_stream_skips_the_same_wording(api: Api) -> None:
    stream = api.client.post("/api/v1/streams", json={"name": "Door", "kind": "rtsp", "uri": RTSP}).json()[
        "id"
    ]
    api.add_ask(stream, "is a person at the door")  # same wording, case and question mark aside
    api.add_ask(stream, "Is it raining?")
    r = api.client.post(f"{URL}/front-door/apply", json={"stream_id": stream})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["created_stream"] is False
    assert body["skipped"] == ["Is a person at the door?"]
    assert len(body["added"]) == 3
    asks = api.client.get(f"/api/v1/streams/{stream}/asks").json()
    assert len(asks) == 5 and [a["position"] for a in asks] == sorted(a["position"] for a in asks)
    again = api.client.post(f"{URL}/front-door/apply", json={"stream_id": stream}).json()
    assert again["added"] == [] and len(again["skipped"]) == 4  # nothing twice
    assert_problem(
        api.client.post(f"{URL}/front-door/apply", json={"stream_id": "nope"}), 404, "resource.not_found"
    )


def test_the_asks_limit_is_a_plain_409_and_adds_nothing(tmp_path: Any) -> None:
    store = InMemoryStore()
    client, backend = make_api(tmp_path, store, max_asks_per_stream=5)
    with client:
        api = Api(client, store, tmp_path, backend)
        api.login()
        stream = client.post("/api/v1/streams", json={"name": "Door", "kind": "rtsp", "uri": RTSP}).json()[
            "id"
        ]
        api.add_ask(stream, "Is it raining?")
        api.add_ask(stream, "Is it snowing?")
        r = client.post(f"{URL}/front-door/apply", json={"stream_id": stream})
        body = assert_problem(r, 409, "limit.asks")
        assert "holds 5 asks" in body["detail"] and "has 2" in body["detail"]
        assert len(client.get(f"/api/v1/streams/{stream}/asks").json()) == 2
        ok = client.post(
            f"{URL}/front-door/apply", json={"stream_id": stream, "asks": [{"index": 0}, {"index": 1}]}
        )
        assert ok.status_code == 201 and len(ok.json()["added"]) == 2


def test_the_stream_limit_leaves_no_half_made_stream(tmp_path: Any) -> None:
    store = InMemoryStore()
    client, backend = make_api(tmp_path, store, max_streams=1)
    with client:
        api = Api(client, store, tmp_path, backend)
        api.login()
        client.post("/api/v1/streams", json={"name": "A", "kind": "rtsp", "uri": RTSP})
        assert_problem(
            client.post(f"{URL}/yard/apply", json={"uri": RTSP, "name": "B"}), 409, "limit.streams"
        )
        assert [s["name"] for s in client.get("/api/v1/streams").json()] == ["A"]


def test_a_user_template_can_be_applied_and_a_deleted_one_not(api: Api) -> None:
    made = make(api)
    r = api.client.post(f"{URL}/{made['id']}/apply", json={"uri": RTSP, "name": "Back"})
    assert r.status_code == 201 and len(r.json()["added"]) == 2
    api.client.delete(f"{URL}/{made['id']}")
    assert len(api.client.get(f"/api/v1/streams/{r.json()['stream']['id']}/asks").json()) == 2  # kept
    assert_problem(
        api.client.post(f"{URL}/{made['id']}/apply", json={"uri": RTSP, "name": "Again"}),
        404,
        "resource.not_found",
    )


def test_same_wording() -> None:
    assert same_wording("Is a person at the door?", "  is a PERSON   at the door ")
    assert not same_wording("Is a person at the door?", "Is a person at the gate?")
