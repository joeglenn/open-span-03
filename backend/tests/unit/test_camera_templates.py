"""Camera templates: the four built-in ones, the user's own (CRUD, limits, scopes, audit) and
using one (a new stream from a link, or asks added to a stream; one transaction)."""

# ruff: noqa: PT018  # each check reads one fact of one response
from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from openspan03.domain.asks import AskSpec
from openspan03.domain.camera_templates import DESCRIPTION_MAX, MAX_TEMPLATE_ASKS
from openspan03.domain.models import AuditEntry
from openspan03.ports.repositories import Store, UnitOfWork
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
        assert 2 <= len(t["asks"]) <= 5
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


def test_the_built_in_sets_after_the_template_trial() -> None:
    """The sets as docs/templates.md lists them: the trial (docs/benchmarks/template-trial-more.md) took
    out the door-open and lights asks and reworded the window ask; the driveway description says what
    its asks count."""
    sets = {t.id: [a.question for a in t.asks] for t in BUILTIN_TEMPLATES}
    assert sets == {
        "front-door": [
            "Is a person at the door?",
            "How many people are in view?",
            "Is a package on the ground near the door?",
        ],
        "driveway": [
            "Is a car in the driveway?",
            "How many vehicles are in view?",
            "Is a person in view?",
            "Is a vehicle driving?",
        ],
        "yard": [
            "Is an animal in view?",
            "Which animal is in view?",
            "How many animals are in view?",
            "Is a person in view?",
        ],
        "shop-office": ["How many people are in view?", "Is anyone at the counter or desk?"],
    }
    driveway = next(t for t in BUILTIN_TEMPLATES if t.id == "driveway")
    window = driveway.asks[3].spec
    assert window.kind == "window" and window.window_s == 4.0 and window.target == "vehicle"
    assert window.probe.endswith("A parked vehicle is not driving.")
    assert "is any vehicle driving" in window.probe
    assert "count every vehicle in the camera's view, including a street or car park in the background" in (
        driveway.description
    )
    assert "suit a camera that sees only your own driveway" in driveway.description
    assert len(driveway.description) <= DESCRIPTION_MAX


def test_a_stream_made_from_a_template_keeps_its_own_copy_of_the_asks(api: Api) -> None:
    """Apply copies the question and the spec into ordinary asks of the stream: a stream made earlier is not
    touched by what a built-in set says later (the built-in has no `updated_at`, nothing to compare)."""
    r = api.client.post(f"{URL}/driveway/apply", json={"uri": RTSP, "name": "Drive"})
    assert r.status_code == 201, r.text
    sid = r.json()["stream"]["id"]
    asks = api.client.get(f"/api/v1/streams/{sid}/asks").json()
    assert [a["question"] for a in asks][-1] == "Is a vehicle driving?"
    driveway = next(t for t in BUILTIN_TEMPLATES if t.id == "driveway")
    assert asks[3]["spec"]["probe"] == driveway.asks[3].spec.probe
    assert api.client.get(f"{URL}/driveway").json()["updated_at"] is None  # no version to go stale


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


def test_the_limit_on_own_templates_is_a_409(tmp_path: Any, make_store: Callable[[], Store]) -> None:
    store = make_store()
    client, backend = make_api(tmp_path, store, max_camera_templates=1)
    with client:
        small = Api(client, store, tmp_path, backend)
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
    assert len(api.client.get(f"/api/v1/streams/{sid}/asks").json()) == 3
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
    assert len(body["added"]) == 2
    asks = api.client.get(f"/api/v1/streams/{stream}/asks").json()
    assert len(asks) == 4 and [a["position"] for a in asks] == sorted(a["position"] for a in asks)
    again = api.client.post(f"{URL}/front-door/apply", json={"stream_id": stream}).json()
    assert again["added"] == [] and len(again["skipped"]) == 3  # nothing twice
    assert_problem(
        api.client.post(f"{URL}/front-door/apply", json={"stream_id": "nope"}), 404, "resource.not_found"
    )


def test_the_asks_limit_is_a_plain_409_and_adds_nothing(
    tmp_path: Any, make_store: Callable[[], Store]
) -> None:
    store = make_store()
    client, backend = make_api(tmp_path, store, max_asks_per_stream=4)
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
        assert "holds 4 asks" in body["detail"] and "has 2" in body["detail"]
        assert len(client.get(f"/api/v1/streams/{stream}/asks").json()) == 2
        ok = client.post(
            f"{URL}/front-door/apply", json={"stream_id": stream, "asks": [{"index": 0}, {"index": 1}]}
        )
        assert ok.status_code == 201 and len(ok.json()["added"]) == 2


def test_the_stream_limit_leaves_no_half_made_stream(tmp_path: Any, make_store: Callable[[], Store]) -> None:
    store = make_store()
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


# --- review: rollback, credentials, nulls, names, the lock, the stale template -------------------


def test_apply_to_a_new_stream_rolls_back_the_stream_when_the_asks_are_over_the_limit(
    tmp_path: Any, make_store: Callable[[], Store]
) -> None:
    """The stream row is written first and the ask limit is checked after it: nothing may remain."""
    store = make_store()
    client, backend = make_api(tmp_path, store, max_asks_per_stream=2)
    with client:
        api = Api(client, store, tmp_path, backend)
        api.login()
        r = client.post(f"{URL}/front-door/apply", json={"uri": RTSP, "name": "Front"})
        body = assert_problem(r, 409, "limit.asks")
        assert "holds 2 asks" in body["detail"] and "adds 3" in body["detail"]
        assert client.get("/api/v1/streams").json() == []
        ok = client.post(
            f"{URL}/front-door/apply", json={"uri": RTSP, "name": "Front", "asks": [{"index": 1}]}
        )
        assert ok.status_code == 201  # the name was free again


def test_a_link_with_credentials_is_never_echoed_or_logged_or_audited(
    api: Api, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "s3cretpw"
    caplog.set_level(0)
    r = api.client.post(
        f"{URL}/front-door/apply", json={"uri": f"rtsp://viewer:{secret}@cam.example/x", "name": "Cred"}
    )
    assert r.status_code == 201, r.text
    assert secret not in r.text and "viewer" not in r.text and "uri" not in r.json()["stream"]
    refused = api.client.post(
        f"{URL}/front-door/apply", json={"uri": f"rtsp://viewer:{secret}@169.254.169.254/x", "name": "Cred2"}
    )
    assert_problem(refused, 422, "request.invalid")
    assert secret not in refused.text
    taken = api.client.post(
        f"{URL}/front-door/apply", json={"uri": f"rtsp://viewer:{secret}@other.example/x", "name": "Cred"}
    )
    assert_problem(taken, 409, "resource.conflict")
    assert secret not in taken.text

    async def recent(uow: UnitOfWork) -> list[AuditEntry]:
        return await uow.audit.list_recent(limit=50)

    assert secret not in repr([e.detail for e in api.read(recent)])
    assert secret not in caplog.text


@pytest.mark.parametrize(
    "body",
    [{"name": None}, {"asks": None}, {"description": None}, {"name": None, "asks": None}],
)
def test_patch_with_null_fields_is_a_422_and_changes_nothing(api: Api, body: dict[str, Any]) -> None:
    made = make(api)
    assert_problem(api.client.patch(f"{URL}/{made['id']}", json=body), 422, "request.invalid")
    assert api.client.get(f"{URL}/{made['id']}").json()["name"] == "My door"


def test_names_that_only_differ_in_how_they_are_written_are_the_same_name(api: Api) -> None:
    make(api, name="Café door")
    for look_alike in (
        "Cafe\u0301 door",
        "CAFÉ  door",
        "Caf\u00e9\u200b door",
        "\uff23afé door",
    ):  # NFD, spacing, zero width, full width
        assert_problem(api.client.post(URL, json=own(look_alike)), 409, "resource.conflict")
    assert_problem(api.client.post(URL, json=own("Front\u200b door / entrance")), 409, "resource.conflict")
    assert api.client.post(URL, json=own("Cafe door")).status_code == 201  # an accent is a difference


def test_the_cheap_refusals_come_before_any_question_is_compiled(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openspan03.api.routers import camera_templates as module  # noqa: PLC0415

    compiled: list[str] = []
    real = module._template_asks

    async def spy(items: Any, compiler: Any) -> Any:
        compiled.append("compile")
        return await real(items, compiler)

    monkeypatch.setattr(module, "_template_asks", spy)
    made = make(api, name="Mine")
    compiled.clear()
    asks = [{"question": "Is it dark?"}]
    assert_problem(
        api.client.post(URL, json={"name": "front DOOR / entrance", "asks": asks}), 409, "resource.conflict"
    )
    assert_problem(
        api.client.patch(f"{URL}/{made['id']}", json={"name": "Driveway / parking", "asks": asks}),
        409,
        "resource.conflict",
    )
    assert_problem(api.client.patch(f"{URL}/nope", json={"asks": asks}), 404, "resource.not_found")
    assert_problem(api.client.patch(f"{URL}/front-door", json={"asks": asks}), 403, "camera_template.builtin")
    assert compiled == []
    assert api.client.patch(f"{URL}/{made['id']}", json={"asks": asks}).status_code == 200
    assert compiled == ["compile"]


def test_the_cap_is_checked_before_compiling_too(
    tmp_path: Any, make_store: Callable[[], Store], monkeypatch: pytest.MonkeyPatch
) -> None:
    from openspan03.api.routers import camera_templates as module  # noqa: PLC0415

    compiled: list[str] = []

    async def never(items: Any, compiler: Any) -> Any:
        compiled.append("compile")
        raise AssertionError("compiled")

    store = make_store()
    client, backend = make_api(tmp_path, store, max_camera_templates=1)
    with client:
        Api(client, store, tmp_path, backend).login()
        make(Api(client, store, tmp_path, backend), name="One")
        monkeypatch.setattr(module, "_template_asks", never)
        assert_problem(client.post(URL, json=own("Two")), 409, "limit.camera_templates")
        assert compiled == []


def test_apply_runs_under_the_watch_lock_of_its_target(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two applies to one stream (or two new streams) must be one after the other: the lock is what makes the
    ask limit and the unique name hold. This fails if the lock is taken away or changes key."""
    from openspan03.api.routers import camera_templates as module  # noqa: PLC0415
    from openspan03.api.routers import streams as streams_module  # noqa: PLC0415
    from openspan03.api.routers.streams import watch_lock as real  # noqa: PLC0415

    seen: list[str] = []

    def spy(request: Any, key: str) -> Any:
        seen.append(key)
        return real(request, key)

    monkeypatch.setattr(module, "watch_lock", spy)
    monkeypatch.setattr(streams_module, "watch_lock", spy)  # stream_lock's, for an existing stream
    api.client.post(f"{URL}/front-door/apply", json={"uri": RTSP, "name": "Front"})
    stream = api.client.post("/api/v1/streams", json={"name": "Door", "kind": "rtsp", "uri": RTSP}).json()[
        "id"
    ]
    api.client.post(f"{URL}/front-door/apply", json={"stream_id": stream})
    assert seen == [module.NEW_STREAM_LOCK, stream]


def test_a_template_changed_after_it_was_opened_is_not_applied(api: Api) -> None:
    made = make(api)
    seen = made["updated_at"]
    api.client.patch(f"{URL}/{made['id']}", json={"asks": [{"question": "Is a bike there?"}]})
    stale = api.client.post(
        f"{URL}/{made['id']}/apply", json={"uri": RTSP, "name": "Back", "if_updated_at": seen}
    )
    assert_problem(stale, 409, "resource.conflict")
    assert streams(api) == []
    now = api.client.get(f"{URL}/{made['id']}").json()["updated_at"]
    ok = api.client.post(
        f"{URL}/{made['id']}/apply", json={"uri": RTSP, "name": "Back", "if_updated_at": now}
    )
    assert ok.status_code == 201 and [a["question"] for a in ok.json()["added"]] == ["Is a bike there?"]
    assert (
        api.client.post(
            f"{URL}/front-door/apply", json={"uri": RTSP, "name": "F", "if_updated_at": None}
        ).status_code
        == 201
    )


def test_apply_names_a_stream_as_post_streams_does(api: Api) -> None:
    """One rule for both: the name is stored as typed, as POST /streams does it."""
    r = api.client.post(f"{URL}/driveway/apply", json={"uri": RTSP, "name": "Back  gate"})
    assert r.status_code == 201 and r.json()["stream"]["name"] == "Back  gate"
    p = api.client.post("/api/v1/streams", json={"name": "Back  gate 2", "kind": "rtsp", "uri": RTSP})
    assert p.status_code == 201 and p.json()["name"] == "Back  gate 2"
    long = "n" * 200
    assert (
        api.client.post(f"{URL}/driveway/apply", json={"uri": "rtsp://b.example/x", "name": long}).status_code
        == 201
    )
    assert_problem(
        api.client.post(f"{URL}/driveway/apply", json={"uri": "rtsp://c.example/x", "name": long + "n"}),
        422,
        "request.invalid",
    )
