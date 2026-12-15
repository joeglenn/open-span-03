# ruff: noqa: E501, PT018  # seed rows are long SQL lines; the read-back asserts one fact per tuple
"""One migration head, in the order 0001 -> 0002 -> 0004 -> 0003 -> 0005 -> 0006 (later
revisions are appended after it); the uploads step goes down and up again on top of the
memory tables; the localization tracks and decision diagnostics steps too.

Upgrade with data (task 8.4): for every revision of the chain the schema is built at that
revision, filled with representative rows (the seeds of that revision and the ones before
it), upgraded to head and read back through the app's repositories. Revisions are
discovered from the migration scripts: a new one is upgraded through by every build without
an edit here; add a seed for it when it changes the shape of the data."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from openspan03.adapters.persistence.crypto import SecretBox
from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.domain.models import OutboxStatus

# The chain as released so far, oldest first. Later revisions only extend it.
HISTORY = ["0001", "0002", "0004", "0003", "0005", "0006"]


def chain(cfg: Config) -> list[str]:
    """Every revision from the base to the head, oldest first, discovered from the scripts."""
    script = ScriptDirectory.from_config(cfg)
    return [s.revision for s in reversed(list(script.walk_revisions("base", "heads")))]


def head_of(cfg: Config) -> str:
    (head,) = ScriptDirectory.from_config(cfg).get_heads()
    return head


def test_single_head_and_order(migrated: Config) -> None:
    script = ScriptDirectory.from_config(migrated)
    assert len(script.get_heads()) == 1
    revisions = chain(migrated)
    assert revisions[: len(HISTORY)] == HISTORY  # released revisions are never reordered
    assert revisions[-1] == head_of(migrated)


async def _tables(engine: AsyncEngine) -> set[str]:
    async with engine.connect() as conn:
        rows = await conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))
        return set(rows.scalars())


async def test_uploads_down_and_up_over_memory(migrated: Config, engine: AsyncEngine) -> None:
    await asyncio.to_thread(command.downgrade, migrated, "0004")
    tables = await _tables(engine)
    assert "uploads" not in tables
    assert "memory_note_meta" in tables  # the memory step stays
    await asyncio.to_thread(command.upgrade, migrated, "head")
    assert "uploads" in await _tables(engine)
    async with engine.connect() as conn:
        assert await conn.scalar(text("SELECT version_num FROM alembic_version")) == head_of(migrated)


async def _columns(engine: AsyncEngine, table: str) -> set[str]:
    async with engine.connect() as conn:
        rows = await conn.execute(
            text("SELECT column_name FROM information_schema.columns WHERE table_name = :t"), {"t": table}
        )
        return set(rows.scalars())


async def test_localization_tracks_down_and_up(migrated: Config, engine: AsyncEngine) -> None:
    assert {"tracks", "count"} <= await _columns(engine, "localizations")
    await asyncio.to_thread(command.downgrade, migrated, "0003")
    cols = await _columns(engine, "localizations")
    assert "tracks" not in cols
    assert "boxes" in cols
    await asyncio.to_thread(command.upgrade, migrated, "head")
    assert {"tracks", "count"} <= await _columns(engine, "localizations")


async def test_decision_diagnostics_down_and_up(migrated: Config, engine: AsyncEngine) -> None:
    assert {"covered_mass", "readout_route"} <= await _columns(engine, "decisions")
    await asyncio.to_thread(command.downgrade, migrated, "0005")
    cols = await _columns(engine, "decisions")
    assert not {"covered_mass", "readout_route"} & cols
    assert "carried" in cols
    await asyncio.to_thread(command.upgrade, migrated, "head")
    assert {"covered_mass", "readout_route"} <= await _columns(engine, "decisions")


async def test_decision_state_source_down_and_up(migrated: Config, engine: AsyncEngine) -> None:
    assert "state_source" in await _columns(engine, "decisions")
    await asyncio.to_thread(command.downgrade, migrated, "0010")
    assert "state_source" not in await _columns(engine, "decisions")
    await asyncio.to_thread(command.upgrade, migrated, "head")
    assert "state_source" in await _columns(engine, "decisions")


async def test_camera_templates_down_and_up(migrated: Config, engine: AsyncEngine) -> None:
    assert {"name_key", "asks"} <= await _columns(engine, "camera_templates")
    async with engine.begin() as conn:
        await _run(
            conn,
            "INSERT INTO camera_templates (id, name, name_key, description, asks, created_at, updated_at) "
            "VALUES ('t1', 'Back door', 'back door', '', CAST(:asks AS jsonb), :at, :at)",
            asks=[{"question": "Is it dark?", "spec": ASK_SPEC}],
            at=T0,
        )
    async with engine.connect() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM camera_templates")) == 1
    with pytest.raises(IntegrityError):  # name_key is unique
        async with engine.begin() as conn:
            await _run(
                conn,
                "INSERT INTO camera_templates (id, name, name_key, description, asks, created_at, updated_at) "
                "VALUES ('t2', 'BACK door', 'back door', '', CAST(:asks AS jsonb), :at, :at)",
                asks=[{"question": "Is it dark?", "spec": ASK_SPEC}],
                at=T0,
            )
    await asyncio.to_thread(command.downgrade, migrated, "0012")
    assert "camera_templates" not in await _tables(engine)
    assert "guides" not in await _tables(engine)  # the step below stays down
    await asyncio.to_thread(command.upgrade, migrated, "head")
    assert "camera_templates" in await _tables(engine)
    async with engine.connect() as conn:  # a downgrade drops what the table held; up again: empty
        assert await conn.scalar(text("SELECT count(*) FROM camera_templates")) == 0


# --- upgrade with data ------------------------------------------------------------------------

# An ask spec as the first release stored it (plan section 2.4's example).
ASK_SPEC = {
    "kind": "bool",
    "probe": "Is a person lying on the floor in this frame?",
    "options": [
        {"label": "A", "key": "yes", "description": "A person is lying on the floor."},
        {"label": "B", "key": "no", "description": "Nobody is lying on the floor."},
        {"label": "C", "key": "abstain", "description": "The frame does not show enough to tell."},
    ],
    "target": "person lying on the floor",
    "cadence_hz": 2.0,
    "context": "frame",
    "aggregate": {
        "type": "hysteresis",
        "enter_p": 0.7,
        "exit_p": 0.4,
        "enter_beats": 2,
        "exit_beats": 3,
        "latch": False,
    },
    "abstain_below": 0.55,
    "escalate": {"on_transition": True, "low_confidence_streak": 5},
    "alert": {"on": "yes", "min_duration_s": 2, "cooldown_s": 60},
}
T0 = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
Seed = Callable[[AsyncConnection, SecretBox], Awaitable[None]]


async def _run(conn: AsyncConnection, sql: str, **params: object) -> None:
    await conn.execute(
        text(sql), {k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in params.items()}
    )


async def _has_table(conn: AsyncConnection, name: str) -> bool:
    return bool(await conn.scalar(text("SELECT to_regclass(:n) IS NOT NULL"), {"n": name}))


async def seed_0001(conn: AsyncConnection, box: SecretBox) -> None:
    """The baseline schema: one of everything the first release stored."""
    await _run(conn, "INSERT INTO users VALUES ('u1', 'admin', 'argon2-hash', true, :t)", t=T0)
    await _run(
        conn,
        "INSERT INTO sessions VALUES ('s1', 'u1', :t, :e, :t, '203.0.113.7')",
        t=T0,
        e=T0 + timedelta(days=7),
    )
    await _run(
        conn,
        "INSERT INTO api_tokens VALUES ('tok1', 'u1', 'ci', 'hash-of-token', 'osp_ab', :t, NULL, :t)",
        t=T0,
    )
    await _run(
        conn,
        "INSERT INTO streams VALUES ('st1', 'lobby', 'rtsp', :uri, 'balanced', 30, CAST(:sched AS jsonb), :t)",
        uri=box.encrypt("rtsp://cam:secret@192.0.2.1/stream"),
        sched={"days": [1, 2, 3], "from": "08:00", "to": "18:00"},
        t=T0,
    )
    await _run(
        conn,
        "INSERT INTO asks VALUES ('a1', 'st1', 'Is anyone in the lobby?', CAST(:spec AS jsonb), true, 0, :t)",
        spec=ASK_SPEC,
        t=T0,
    )
    await _run(
        conn, "INSERT INTO asks VALUES ('a2', 'st1', 'How many chairs are free?', NULL, false, 1, :t)", t=T0
    )
    await _run(
        conn,
        "INSERT INTO runs VALUES ('r1', 'st1', 'live', CAST(:m AS jsonb), :t, :e, CAST(:stats AS jsonb))",
        m={"fast": "qwen3.5-2b"},
        t=T0,
        e=T0 + timedelta(minutes=5),
        stats={"frames": 1500, "beats": 300},
    )
    for i in range(3):  # the default partition takes any month
        await _run(
            conn,
            "INSERT INTO decisions (run_id, ask_id, t_media_ms, wall_time, answer, confidence, probs, state,"
            " latency_ms, carried) VALUES ('r1', 'a1', :ms, :w, :ans, 0.9, CAST(:p AS jsonb), :st, 310.5, :c)",
            ms=i * 200,
            w=T0 + timedelta(milliseconds=i * 200),
            ans="yes" if i else "no",
            p={"yes": 0.9, "no": 0.1} if i else {"yes": 0.1, "no": 0.9},
            st="yes" if i else "no",
            c=i == 2,
        )
    await _run(
        conn,
        "INSERT INTO events VALUES ('e1', 'r1', 'a1', 'state_change', 'no', 'yes', 200, NULL, true, :f, false)",
        f="f1",
    )
    await _run(
        conn,
        "INSERT INTO frames VALUES ('f1', 'r1', 200, :t, 'r1/000000000200.jpg', '00ff00ff00ff00ff', NULL)",
        t=T0,
    )
    await _run(
        conn,
        "INSERT INTO localizations VALUES ('l1', 'r1', 'a1', 200, 2, 2, :grid, CAST(:b AS jsonb))",
        grid=b"\x00\x40\x80\xff",
        b=[[0.1, 0.2, 0.4, 0.6]],
    )
    await _run(
        conn,
        "INSERT INTO memory_notes (id, stream_id, run_id, start_ms, end_ms, level, text, entities, embedding,"
        " keyframe_id, created_at) VALUES ('n1', 'st1', 'r1', 0, 1000, 0, 'A person walks in.', ARRAY['person'],"
        " NULL, 'f1', :t)",
        t=T0,
    )
    await _run(
        conn,
        "INSERT INTO webhooks VALUES ('w1', 'pager', 'https://hooks.example/x', :sec, ARRAY['alert'], true, :t)",
        sec=box.encrypt("whsec_123"),
        t=T0,
    )
    await _run(
        conn,
        "INSERT INTO webhook_outbox VALUES ('o1', 'w1', CAST(:p AS jsonb), 'pending', 1, :t, 'timeout', :t, NULL)",
        p={"event": "alert", "id": "e1"},
        t=T0,
    )
    await _run(conn, "INSERT INTO settings VALUES ('theme', CAST(:v AS jsonb))", v={"dark": True})
    await _run(
        conn,
        "INSERT INTO audit_log VALUES ('au1', :t, 'login', 'u1', '203.0.113.7', CAST(:d AS jsonb))",
        t=T0,
        d={"ok": True},
    )
    if await _has_table(
        conn, "guides"
    ):  # revision 0012 dropped them: a seed of an older revision still runs there
        await _run(conn, "INSERT INTO guides VALUES ('g1', 'r1', 'Reset the router', 'ready', :t, :t)", t=T0)
        await _run(
            conn,
            "INSERT INTO guide_steps VALUES ('g1', 0, 1500, 0.25, 0.75, 'Open settings', 'Click the gear.', 'f1', NULL)",
        )


async def seed_0002(conn: AsyncConnection, box: SecretBox) -> None:
    """Nothing to add: the single-admin index only constrains the one admin that exists."""


async def seed_0004(conn: AsyncConnection, box: SecretBox) -> None:
    """Memory: wall-clock note spans and per-embedder vectors."""
    await _run(
        conn,
        "INSERT INTO memory_note_meta VALUES ('n1', 'st1', 0, :a, :b, 'scene-change', 1)",
        a=T0,
        b=T0 + timedelta(seconds=1),
    )
    await _run(
        conn,
        "INSERT INTO memory_note_vectors VALUES ('n1', 'embed-a', 3, CAST('[0.5,0.25,0.125]' AS vector))",
    )
    await _run(conn, "INSERT INTO frame_vectors VALUES ('f1', 'embed-a', 3, CAST('[0.1,0.2,0.3]' AS vector))")


async def seed_0003(conn: AsyncConnection, box: SecretBox) -> None:
    """Uploads: a file stream with its video."""
    await _run(
        conn,
        "INSERT INTO streams VALUES ('st2', 'clip', 'file', :uri, 'balanced', NULL, NULL, :t)",
        uri=box.encrypt("/data/uploads/0123456789abcdef0123456789abcdef.video"),
        t=T0,
    )
    await _run(
        conn,
        "INSERT INTO uploads VALUES ('up1', 'st2', 'clip.mp4', '0123456789abcdef0123456789abcdef.video', 8078251, 'mov,mp4', 'h264', 1280, 720,"
        " 36600, :t)",
        t=T0,
    )


async def seed_0005(conn: AsyncConnection, box: SecretBox) -> None:
    """Localization tracks and the detector's count."""
    await _run(
        conn,
        "INSERT INTO localizations VALUES ('l2', 'r1', 'a1', 400, 2, 2, :grid, CAST(:b AS jsonb),"
        " CAST(:tr AS jsonb), 2)",
        grid=b"\x01\x02\x03\x04",
        b=[],
        tr=[{"id": 7, "box": [0.1, 0.1, 0.3, 0.3], "score": 0.9}],
    )


async def seed_0006(conn: AsyncConnection, box: SecretBox) -> None:
    """Decision diagnostics."""
    await _run(
        conn,
        "INSERT INTO decisions (run_id, ask_id, t_media_ms, wall_time, answer, confidence, probs, state,"
        " latency_ms, carried, covered_mass, readout_route) VALUES ('r1', 'a1', 600, :w, 'yes', 0.8,"
        " CAST(:p AS jsonb), 'yes', 280.0, false, 0.97, 'logit-bias')",
        w=T0 + timedelta(milliseconds=600),
        p={"yes": 0.8, "no": 0.2},
    )


async def seed_0007(conn: AsyncConnection, box: SecretBox) -> None:
    """Assisted guides: a guide that was still processing, with its steps."""
    if not await _has_table(conn, "guides"):  # revision 0012 dropped them
        return
    await _run(
        conn,
        "INSERT INTO guides (id, run_id, title, state, problem_code, progress, upload_id, owns_upload,"
        " duration_ms, width, height, settings, frame_seq, created_at, updated_at) VALUES ('g2', NULL,"
        " 'Recording', 'processing', NULL, 0.4, NULL, false, 61000, 1280, 720, CAST(:s AS jsonb), 2, :t, :t)",
        s={"selection": "fast_model", "trust_score": 0.8},
        t=T0,
    )
    await _run(
        conn,
        "INSERT INTO guide_steps (id, guide_id, index, t_ms, kind, x, y, score, p_clicked, origin, state,"
        " title, body, text_state, before_frame_id, after_frame_id, crop_frame_id, crop_box) VALUES"
        " ('s2', 'g2', 0, 4200, 'drag', 0.5, 0.25, 0.61, 0.7, 'detected', 'suggested', 'Drag the card', '',"
        " 'none', 'guide-g2/000000000004.jpg', NULL, NULL, CAST(:b AS jsonb))",
        b=[0.4, 0.1, 0.25, 0.33],
    )


SEEDS: dict[str, Seed] = {
    "0001": seed_0001,
    "0002": seed_0002,
    "0004": seed_0004,
    "0003": seed_0003,
    "0005": seed_0005,
    "0006": seed_0006,
    "0007": seed_0007,
}


async def read_back(store: SqlStore, seeded: list[str]) -> None:
    """Everything the seeds of `seeded` stored, read through the repositories at head."""
    async with store.unit_of_work() as uow:
        admin = await uow.users.get_by_username("admin")
        assert admin is not None and admin.is_admin and admin.password_hash == "argon2-hash"
        assert [t.name for t in await uow.tokens.list_for_user("u1")] == ["ci"]
        assert (await uow.sessions.get("s1")) is not None
        lobby = await uow.streams.get("st1")
        assert lobby is not None
        assert (lobby.uri, lobby.kind.value, lobby.retention_days) == (
            "rtsp://cam:secret@192.0.2.1/stream",
            "rtsp",
            30,
        )
        assert lobby.schedule == {"days": [1, 2, 3], "from": "08:00", "to": "18:00"}
        assert lobby.detail == "standard"  # a stream from before 0008 stays on the default server
        asks = await uow.asks.list_for_stream("st1")
        assert [(a.id, a.enabled, a.spec is None) for a in asks] == [("a1", True, False), ("a2", False, True)]
        run = await uow.runs.get("r1")
        assert run is not None and run.models == {"fast": "qwen3.5-2b"} and run.stats["beats"] == 300
        rows = await uow.decisions.in_range("r1")
        by_t = {d.t_media_ms: d for d in rows}
        assert set(by_t) == ({0, 200, 400, 600} if "0006" in seeded else {0, 200, 400})
        assert (by_t[0].answer, by_t[200].answer, by_t[400].carried) == ("no", "yes", True)
        assert by_t[200].probs == {"yes": 0.9, "no": 0.1}
        # rows written before 0006 have no diagnostics; later ones keep theirs
        assert (by_t[200].covered_mass, by_t[200].readout_route) == (None, None)
        if "0006" in seeded:
            assert (by_t[600].covered_mass, by_t[600].readout_route) == (0.97, "logit-bias")
        events = await uow.events.list_for_run("r1")
        assert [(e.id, e.kind.value, e.to_state, e.frame_id) for e in events] == [
            ("e1", "state_change", "yes", "f1")
        ]
        frame = await uow.frames.get("f1")
        assert frame is not None and frame.path == "r1/000000000200.jpg" and frame.phash == "00ff00ff00ff00ff"
        locs = {x.id: x for x in await uow.localizations.list_for_run("r1")}
        assert locs["l1"].grid == b"\x00\x40\x80\xff" and len(locs["l1"].boxes) == 1
        assert locs["l1"].tracks == [] and locs["l1"].count is None  # defaults for rows from before 0005
        if "0005" in seeded:
            assert locs["l2"].count == 2 and locs["l2"].tracks[0].id == 7
        notes = await uow.notes.list_for_stream("st1")
        assert [(n.id, n.text, n.entities, n.keyframe_id) for n in notes] == [
            ("n1", "A person walks in.", ["person"], "f1")
        ]
        hook = await uow.webhooks.get("w1")
        assert hook is not None and hook.enabled and hook.events == ["alert"]
        item = await uow.outbox.get("o1")
        assert item is not None
        assert (item.status, item.attempts, item.last_error) == (OutboxStatus.PENDING, 1, "timeout")
        assert item.payload == {"event": "alert", "id": "e1"}
        assert await uow.settings.get("theme") == {"dark": True}
        assert [e.action for e in await uow.audit.list_recent()] == ["login"]
        if "0003" in seeded:
            upload = await uow.uploads.get_for_stream("st2")
            assert upload is not None and (upload.size_bytes, upload.video_codec) == (8078251, "h264")
            clip = await uow.streams.get("st2")
            assert clip is not None and clip.uri == "/data/uploads/0123456789abcdef0123456789abcdef.video"


async def read_back_guides_gone(engine: AsyncEngine) -> None:
    """The seeds of 0001 and 0007 put guides in; revision 0012 dropped them with the tables."""
    assert not {"guides", "guide_steps"} & await _tables(engine)


async def upgrade_with_data(cfg: Config, engine: AsyncEngine, box: SecretBox, revision: str) -> None:
    """Build the schema at `revision`, fill it, go to head, read it back."""
    await asyncio.to_thread(command.downgrade, cfg, "base")
    await asyncio.to_thread(command.upgrade, cfg, revision)
    seeded = chain(cfg)[: chain(cfg).index(revision) + 1]
    async with engine.begin() as conn:
        for rev in seeded:
            if rev in SEEDS:
                await SEEDS[rev](conn, box)
    await asyncio.to_thread(command.upgrade, cfg, "head")
    async with engine.connect() as conn:
        assert await conn.scalar(text("SELECT version_num FROM alembic_version")) == head_of(cfg)
    await read_back(SqlStore(engine, box), seeded)
    await read_back_guides_gone(engine)
    await read_back_camera_templates(engine, box)


async def read_back_camera_templates(engine: AsyncEngine, box: SecretBox) -> None:
    """Revision 0013 adds the table, so no older seed has a row for it: a template written at head
    (an ask spec in the shape the app writes today) is read through the repository, so a later change
    to the ask model that stops it reading fails here and not on the Templates page."""
    async with engine.begin() as conn:
        await _run(
            conn,
            "INSERT INTO camera_templates (id, name, name_key, description, asks, created_at, updated_at) "
            "VALUES ('t-head', 'Back door', 'back door', 'The yard side.', CAST(:asks AS jsonb), :at, :at)",
            asks=[{"question": "Is it dark?", "spec": ASK_SPEC}],
            at=T0,
        )
    async with SqlStore(engine, box).unit_of_work() as uow:
        (template,) = await uow.camera_templates.list_all()
        assert (template.id, template.name, template.description) == ("t-head", "Back door", "The yard side.")
        assert (
            template.asks[0].question == "Is it dark?"
            and template.asks[0].spec.target == "person lying on the floor"
        )
        assert (await uow.camera_templates.get("t-head")) == template


def test_every_released_revision_has_a_seed() -> None:
    assert set(HISTORY) <= set(SEEDS)


async def test_each_revision_upgrades_to_head_with_data(
    migrated: Config, engine: AsyncEngine, box: SecretBox
) -> None:
    """The database at every revision of the chain, not only the first one."""
    revisions = chain(migrated)
    try:
        for revision in revisions:
            await upgrade_with_data(migrated, engine, box, revision)
    finally:  # the shared database goes back to head for the other tests
        await asyncio.to_thread(command.upgrade, migrated, "head")
    assert len(revisions) >= len(HISTORY)


async def test_guides_down_and_up_keep_existing_rows(migrated: Config, engine: AsyncEngine) -> None:
    """0007 turns finished guides into `ready` ones with kept, detected steps and back (the
    guide tables themselves are dropped by 0012, so this stops at 0007)."""
    await asyncio.to_thread(command.downgrade, migrated, "0006")
    cols = await _columns(engine, "guides")
    assert "status" in cols
    assert not {"state", "upload_id", "settings", "frame_seq", "progress"} & cols
    assert not {"id", "kind", "state", "crop_box", "text_state"} & await _columns(engine, "guide_steps")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO guides (id, title, status, created_at, updated_at) "
                "VALUES ('g1', 'Old', 'draft', now(), now())"
            )
        )
        await conn.execute(
            text(
                "INSERT INTO guide_steps (guide_id, index, t_ms, title, body) VALUES "
                "('g1', 0, 10, 'a', ''), ('g1', 1, 20, 'b', '')"
            )
        )
    await asyncio.to_thread(command.upgrade, migrated, "0007")
    async with engine.connect() as conn:
        assert await conn.scalar(text("SELECT state FROM guides WHERE id = 'g1'")) == "ready"
        rows = (await conn.execute(text("SELECT id, state, origin, text_state FROM guide_steps"))).all()
        assert len(rows) == 2
        assert len({r[0] for r in rows}) == 2  # each step got its own id
        assert {tuple(r[1:]) for r in rows} == {("kept", "detected", "written")}
    await asyncio.to_thread(command.downgrade, migrated, "0006")
    async with engine.connect() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM guide_steps")) == 2
    await asyncio.to_thread(command.upgrade, migrated, "0007")
    assert {"state", "upload_id", "settings", "frame_seq", "progress", "problem_code"} <= await _columns(
        engine, "guides"
    )
    await asyncio.to_thread(command.upgrade, migrated, "head")  # 0012 drops the tables and these rows
    assert not {"guides", "guide_steps"} & await _tables(engine)


async def test_removing_guides_deletes_them_with_their_steps_and_click_events(
    migrated: Config, engine: AsyncEngine, box: SecretBox
) -> None:
    """A database at 0011 with guides (finished and processing, with steps), their uploads and a
    `click` event: head has no guide tables, no click event, and keeps everything else."""
    revisions = chain(migrated)
    at_0011 = revisions[: revisions.index("0011") + 1]
    try:
        await asyncio.to_thread(command.downgrade, migrated, "base")
        await asyncio.to_thread(command.upgrade, migrated, "0011")
        async with engine.begin() as conn:
            for rev in at_0011:
                if rev in SEEDS:
                    await SEEDS[rev](conn, box)
            await _run(
                conn,
                "INSERT INTO events VALUES ('e-click', 'r1', NULL, 'click', NULL, NULL, 300, NULL, NULL, NULL, false)",
            )
            await _run(
                conn,
                "INSERT INTO uploads (id, stream_id, original_name, stored_name, size_bytes, format_name, created_at)"
                " VALUES ('up-guide', NULL, 'rec.webm', 'aa.video', 10, 'matroska', :t)",
                t=T0,
            )
            await _run(conn, "UPDATE guides SET upload_id = 'up-guide', owns_upload = true WHERE id = 'g2'")
        await asyncio.to_thread(command.upgrade, migrated, "head")
        async with engine.connect() as conn:
            assert not {"guides", "guide_steps"} & await _tables(engine)
            kinds = (await conn.execute(text("SELECT id, kind FROM events ORDER BY id"))).all()
            assert [tuple(r) for r in kinds] == [("e1", "state_change")]
            # the recording is an upload like any other that no stream uses: the sweep deletes it
            assert await conn.scalar(text("SELECT count(*) FROM uploads WHERE id = 'up-guide'")) == 1
        await read_back(SqlStore(engine, box), at_0011)
    finally:
        await asyncio.to_thread(command.upgrade, migrated, "head")


async def test_the_removal_of_guides_goes_down_to_empty_tables_and_up_again(
    migrated: Config, engine: AsyncEngine
) -> None:
    await asyncio.to_thread(command.downgrade, migrated, "0011")
    try:
        assert {"guides", "guide_steps"} <= await _tables(engine)
        assert {"id", "state", "upload_id", "video_codec", "settings", "frame_seq"} <= await _columns(
            engine, "guides"
        )
        assert {"id", "kind", "p_clicked", "text_state", "crop_box"} <= await _columns(engine, "guide_steps")
        async with engine.connect() as conn:
            assert await conn.scalar(text("SELECT count(*) FROM guides")) == 0
            assert await conn.scalar(text("SELECT count(*) FROM guide_steps")) == 0
    finally:
        await asyncio.to_thread(command.upgrade, migrated, "head")
    assert not {"guides", "guide_steps"} & await _tables(engine)
