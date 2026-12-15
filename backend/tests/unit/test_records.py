from datetime import UTC, datetime, timedelta

import pytest
from pydantic import BaseModel, ValidationError

from openspan03.domain.asks import AskOption, AskSpec
from openspan03.domain.models import (
    NOTE_EMBEDDING_DIM,
    ApiToken,
    Ask,
    AuditEntry,
    FrameRecord,
    Localization,
    MemoryNote,
    OutboxItem,
    OutboxStatus,
    Run,
    RunMode,
    Session,
    Stream,
    StreamKind,
    User,
    Webhook,
    float32,
    new_id,
)

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
SPEC = AskSpec(
    kind="bool",
    probe="Is the door open?",
    options=[AskOption(label="A", key="yes"), AskOption(label="B", key="no")],
)


def examples() -> list[BaseModel]:
    return [
        Stream(id="s1", name="Door", kind=StreamKind.RTSP, uri="rtsp://u:p@cam/1", created_at=NOW),
        Ask(id="a1", stream_id="s1", question="Is the door open?", spec=SPEC, created_at=NOW),
        Run(id="r1", stream_id="s1", mode=RunMode.LIVE, models={"fast": "m"}, started_at=NOW),
        FrameRecord(
            id="f1", run_id="r1", t_media_ms=0, wall_time=NOW, path="r1/0.jpg", phash="0123456789abcdef"
        ),
        Localization(id="l1", run_id="r1", ask_id="a1", t_media_ms=0, w=2, h=2, grid=b"\x00\x01\x02\xff"),
        MemoryNote(
            id="n1",
            stream_id="s1",
            start_ms=0,
            end_ms=10,
            text="a cat",
            embedding=[0.0] * NOTE_EMBEDDING_DIM,
            created_at=NOW,
        ),
        User(id="u1", username="admin", password_hash="h", created_at=NOW),
        Session(id="x", user_id="u1", created_at=NOW, expires_at=NOW, last_seen_at=NOW),
        ApiToken(id="t1", user_id="u1", name="ci", token_hash="h", prefix="osp_abcd", created_at=NOW),
        Webhook(id="w1", name="hook", url="https://example.com/h", secret="k", created_at=NOW),
        OutboxItem(id="o1", webhook_id="w1", payload={"a": 1}, next_attempt_at=NOW, created_at=NOW),
        AuditEntry(id="e1", at=NOW, action="auth.login", detail={"ok": True}),
    ]


@pytest.mark.parametrize("record", examples(), ids=lambda r: type(r).__name__)
def test_json_round_trip(record: BaseModel) -> None:
    assert type(record).model_validate_json(record.model_dump_json()) == record


def test_new_id_is_unique_and_time_ordered() -> None:
    ids = [new_id() for _ in range(100)]
    assert len(set(ids)) == 100
    assert all(len(i) == 32 for i in ids)
    assert ids == sorted(ids)


def test_run_end_before_start_rejected() -> None:
    with pytest.raises(ValidationError, match="ended_at"):
        Run(id="r", stream_id="s", mode=RunMode.BATCH, started_at=NOW, ended_at=NOW - timedelta(seconds=1))


def test_localization_grid_size_checked() -> None:
    with pytest.raises(ValidationError, match="w \\* h"):
        Localization(id="l", run_id="r", ask_id="a", t_media_ms=0, w=2, h=2, grid=b"\x00")


def test_memory_note_checks() -> None:
    with pytest.raises(ValidationError, match="end_ms"):
        MemoryNote(id="n", stream_id="s", start_ms=5, end_ms=1, text="x", created_at=NOW)
    with pytest.raises(ValidationError, match="dimensions"):
        MemoryNote(id="n", stream_id="s", start_ms=0, end_ms=1, text="x", embedding=[1.0], created_at=NOW)
    with pytest.raises(ValidationError):
        MemoryNote(id="n", stream_id="s", start_ms=0, end_ms=1, level=4, text="x", created_at=NOW)


def test_frame_phash_format() -> None:
    with pytest.raises(ValidationError):
        FrameRecord(id="f", run_id="r", t_media_ms=0, wall_time=NOW, path="p", phash="xyz")


def test_outbox_defaults() -> None:
    item = OutboxItem(id="o", webhook_id="w", payload={}, next_attempt_at=NOW, created_at=NOW)
    assert item.status is OutboxStatus.PENDING
    assert item.attempts == 0


def test_embeddings_rounded_to_float32() -> None:
    frame = FrameRecord(id="f", run_id="r", t_media_ms=0, wall_time=NOW, path="p", embedding=[0.1])
    assert frame.embedding == [0.10000000149011612]
    assert float32(None) is None
