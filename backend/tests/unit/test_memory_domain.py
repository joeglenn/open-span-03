"""Pure memory rules (plan 2.7): note triggers, working context, rollup windows, fusion,
retention cut-offs and event history."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta

import pytest

from openspan03.domain.asks import AskSpec
from openspan03.domain.change import ChangeConfig, ChangeResult
from openspan03.domain.memory import (
    ContextConfig,
    EmbeddedVector,
    EmbedderId,
    Note,
    NoteLevel,
    NoteTrigger,
    RetentionPolicy,
    Trigger,
    TriggerConfig,
    TriggerReason,
    build_working_context,
    change_distance,
    decision_cutoff,
    droppable_partitions,
    estimate_tokens,
    fallback_rollup,
    history_state,
    parse_note_draft,
    query_terms,
    rrf_fuse,
    scene_view,
    term_coverage,
    window_end,
    window_floor,
)
from openspan03.domain.models import Event, EventKind

T0 = datetime(2026, 3, 4, 10, 7, 31, tzinfo=UTC)


def bool_spec(*, latch: bool = False) -> AskSpec:
    return AskSpec.model_validate(
        {
            "kind": "bool",
            "probe": "Has a collision happened?",
            "options": [{"label": "A", "key": "yes"}, {"label": "B", "key": "no"}],
            "aggregate": {"type": "hysteresis", "latch": latch},
        }
    )


def event(ask: str, to: str, start: int, *, confirmed: bool | None = None) -> Event:
    return Event(
        id=f"e{start}{to}",
        run_id="r1",
        ask_id=ask,
        kind=EventKind.STATE_CHANGE,
        to_state=to,
        start_ms=start,
        confirmed=confirmed,
    )


# --- embedders and vectors ----------------------------------------------------------------


def test_embedder_id_is_validated() -> None:
    e = EmbedderId("qwen3-embedding-0.6b", 1024)
    assert e.key == "qwen3-embedding-0.6b#1024"
    with pytest.raises(ValueError, match="dim"):
        EmbedderId("x", 0)
    with pytest.raises(ValueError, match="name"):
        EmbedderId("bad'name", 8)


def test_vector_must_match_its_embedder() -> None:
    e = EmbedderId("tips", 3)
    v = EmbeddedVector(e, (1.0, 0.0, 0.0))
    assert v.values == (1.0, 0.0, 0.0)
    with pytest.raises(ValueError, match="3 dimensions"):
        EmbeddedVector(e, (1.0, 0.0))
    with pytest.raises(ValueError, match="finite"):
        EmbeddedVector(e, (float("nan"), 0.0, 0.0))


# --- notes ------------------------------------------------------------------------------


def test_note_checks_its_span() -> None:
    with pytest.raises(ValueError, match="wall_end"):
        Note(
            id="n",
            stream_id="s",
            level=NoteLevel.SCENE,
            text="x",
            start_ms=0,
            end_ms=0,
            wall_start=T0,
            wall_end=T0 - timedelta(seconds=1),
            created_at=T0,
        )


def test_note_draft_keeps_two_sentences_and_clean_entities() -> None:
    draft = parse_note_draft(
        {
            "text": "  A red van parks.  The driver unloads two boxes! Then he leaves. More.",
            "entities": ["red van", "Red van", " driver ", "", "x" * 100],
        }
    )
    assert draft.text == "A red van parks. The driver unloads two boxes!"
    assert draft.entities == ["red van", "driver", "x" * 60]


@pytest.mark.parametrize("value", [{"text": ""}, {"entities": []}, [], {"text": 3, "entities": []}])
def test_note_draft_rejects_bad_answers(value: object) -> None:
    with pytest.raises(ValueError, match="note"):
        parse_note_draft(value)


def test_note_draft_caps_length() -> None:
    draft = parse_note_draft({"text": "word " * 200, "entities": []})
    assert len(draft.text) <= 300


# --- triggers ----------------------------------------------------------------------------


def feed(trigger: NoteTrigger, samples: list[tuple[int, float, bool]], now: float = 0.0) -> list[Trigger]:
    fired: list[Trigger] = []
    for t_ms, distance, changed in samples:
        trigger.on_scene(t_ms, distance, changed=changed)
        got = trigger.poll(t_ms, now + t_ms / 1000)
        if got is not None:
            fired.append(got)
    return fired


def test_static_scene_never_triggers() -> None:
    trigger = NoteTrigger(TriggerConfig(periodic_s=10))
    assert feed(trigger, [(t, 0.1, False) for t in range(0, 600_000, 200)]) == []


def test_sustained_scene_change_triggers_once() -> None:
    trigger = NoteTrigger(TriggerConfig(scene_distance=2.0, scene_beats=3, periodic_s=1000))
    samples = [(0, 0.0, False), (200, 3.0, True), (400, 3.0, True), (600, 3.0, True), (800, 3.0, True)]
    fired = feed(trigger, samples)
    assert [(f.reason, f.t_ms) for f in fired] == [(TriggerReason.SCENE, 600)]


def test_continuous_change_is_one_scene_change_until_it_settles() -> None:
    trigger = NoteTrigger(TriggerConfig(scene_beats=2, min_gap_s=0, periodic_s=1000))
    busy = [(t, 4.0, True) for t in range(0, 2000, 200)]
    assert len(feed(trigger, busy)) == 1
    again = [(2000, 0.0, False), (2200, 4.0, True), (2400, 4.0, True)]
    assert [f.t_ms for f in feed(trigger, again)] == [2400]


def test_a_short_flicker_is_no_scene_change() -> None:
    trigger = NoteTrigger(TriggerConfig(scene_beats=3, periodic_s=1000))
    samples = [(0, 5.0, True), (200, 5.0, True), (400, 0.0, False), (600, 5.0, True), (800, 0.1, False)]
    assert feed(trigger, samples) == []


def test_periodic_only_when_something_changed() -> None:
    trigger = NoteTrigger(TriggerConfig(periodic_s=10, scene_beats=99))
    small = [(t, 1.1, t == 3000) for t in range(0, 30_000, 1000)]
    fired = feed(trigger, small)
    assert [(f.reason, f.t_ms) for f in fired] == [(TriggerReason.PERIODIC, 10_000)]


def test_the_first_frame_is_the_baseline_not_a_change() -> None:
    """Seen on a real camera that never moved: the event note of the run's start cleared the
    flag, the first frame (distance inf, changed) set it again, and a second note followed a
    minute later saying the scene was unchanged, in every run."""
    trigger = NoteTrigger(TriggerConfig(periodic_s=60, heartbeat_s=900))
    trigger.on_event(0, "e1")
    assert trigger.poll(0, 0.0) is not None  # the event note
    samples = [(0, math.inf, True)] + [(t, 0.1, False) for t in range(200, 600_000, 200)]
    assert feed(trigger, samples) == []


def test_a_static_scene_still_gets_a_note_every_heartbeat() -> None:
    trigger = NoteTrigger(TriggerConfig(periodic_s=60, heartbeat_s=300))
    samples = [(0, math.inf, True)] + [(t, 0.1, False) for t in range(1000, 700_000, 1000)]
    fired = feed(trigger, samples)
    assert [(f.reason, f.t_ms) for f in fired] == [
        (TriggerReason.PERIODIC, 300_000),
        (TriggerReason.PERIODIC, 600_000),
    ]


def test_state_change_counts_as_change_for_periodic() -> None:
    trigger = NoteTrigger(TriggerConfig(periodic_s=10))
    trigger.on_scene(0, 0.0, changed=False)
    trigger.on_state_change()
    assert trigger.poll(9_999, 0) is None
    fired = trigger.poll(10_000, 0)
    assert fired is not None
    assert fired.reason is TriggerReason.PERIODIC


def test_event_triggers_with_its_own_time_and_debounce_coalesces() -> None:
    trigger = NoteTrigger(TriggerConfig(min_gap_s=5, periodic_s=1000))
    trigger.on_event(1000, "e1")
    first = trigger.poll(1200, 1.2)
    assert first is not None
    assert (first.reason, first.t_ms, first.event_id) == (TriggerReason.EVENT, 1000, "e1")
    trigger.on_event(2000, "e2")
    trigger.on_event(3000, "e3")
    assert trigger.poll(3200, 3.2) is None  # within the debounce
    later = trigger.poll(6200, 6.2)
    assert later is not None
    assert (later.reason, later.event_ids) == (TriggerReason.EVENT, ("e2", "e3"))  # one note for both
    assert later.t_ms == 3000
    assert trigger.coalesced == 1


def test_event_outranks_scene_in_pending() -> None:
    trigger = NoteTrigger(TriggerConfig(min_gap_s=5, scene_beats=1, periodic_s=1000))
    trigger.on_event(0, "e0")
    assert trigger.poll(0, 0) is not None
    trigger.on_event(1000, "e1")
    trigger.on_scene(1200, 9.0, changed=True)
    got = trigger.poll(6000, 6)
    assert got is not None
    assert got.reason is TriggerReason.EVENT


def test_rate_cap_per_wall_window() -> None:
    trigger = NoteTrigger(TriggerConfig(min_gap_s=0, max_per_window=2, window_s=60, periodic_s=1000))
    fired = 0
    for i in range(5):
        trigger.on_event(i * 1000, f"e{i}")
        if trigger.poll(i * 1000, float(i)) is not None:
            fired += 1
    assert fired == 2
    assert trigger.poll(10_000, 61.0) is not None  # the window moved on


def test_trigger_config_is_validated() -> None:
    with pytest.raises(ValueError, match="scene_beats"):
        TriggerConfig(scene_beats=0)
    with pytest.raises(ValueError, match="max_per_window"):
        TriggerConfig(max_per_window=0)


# --- working context -------------------------------------------------------------------------


def test_context_fits_the_token_budget_whatever_the_input() -> None:
    cfg = ContextConfig(max_tokens=120)
    lines = build_working_context(
        rollup="R " * 400,
        notes=["N1 " * 300, "N2 " * 300, "N3 " * 300],
        states=[(f"Question {i} " * 20, "on") for i in range(10)],
        config=cfg,
    )
    assert lines
    payload = json.dumps({"notes": list(lines)}, ensure_ascii=False, separators=(",", ":"))
    assert estimate_tokens(payload) <= cfg.max_tokens


def test_context_holds_rollup_last_two_notes_and_states() -> None:
    lines = build_working_context(
        rollup="Quiet morning in the yard.",
        notes=["old note", "A van arrived.", "The van left."],
        states=[("Is a van in view?", "off")],
    )
    assert lines == (
        "Earlier: Quiet morning in the yard.",
        "Note: A van arrived.",
        "Note: The van left.",
        'Now: "Is a van in view?" = off',
    )


def test_context_is_empty_without_input() -> None:
    assert build_working_context(rollup=None, notes=[], states=[]) == ()


def test_estimate_tokens_is_conservative_for_non_ascii() -> None:
    assert estimate_tokens("abc") == 1
    assert estimate_tokens("ééé") == 2  # six bytes
    with pytest.raises(ValueError, match="chars_per_token"):
        ContextConfig(chars_per_token=0)


# --- rollup windows ------------------------------------------------------------------------


def test_windows_are_utc_aligned() -> None:
    assert window_floor(T0, NoteLevel.TEN_MINUTES) == datetime(2026, 3, 4, 10, 0, tzinfo=UTC)
    assert window_floor(T0, NoteLevel.HOUR) == datetime(2026, 3, 4, 10, 0, tzinfo=UTC)
    assert window_floor(T0, NoteLevel.DAY) == datetime(2026, 3, 4, tzinfo=UTC)
    start = window_floor(T0.replace(minute=17), NoteLevel.TEN_MINUTES)
    assert window_end(start, NoteLevel.TEN_MINUTES) == datetime(2026, 3, 4, 10, 20, tzinfo=UTC)
    with pytest.raises(ValueError, match="rollup level"):
        window_floor(T0, NoteLevel.SCENE)


def test_fallback_rollup_is_deterministic_and_bounded() -> None:
    texts = ["A van arrived. It was red.", "A van arrived. It was red.", "The gate closed."]
    out = fallback_rollup(texts, max_chars=60)
    assert out == fallback_rollup(texts, max_chars=60)
    assert out.startswith("A van arrived.")
    assert out.count("A van arrived.") == 1  # duplicates once
    assert len(out) <= 60
    assert fallback_rollup([], max_chars=60) == ""
    long = fallback_rollup(["word " * 100], max_chars=40)
    assert long.endswith("…")
    assert len(long) <= 40


# --- fusion ----------------------------------------------------------------------------------


def test_query_terms_and_coverage() -> None:
    assert query_terms("When did the red vans leave the parking lot?") == [
        "red",
        "van",
        "leave",
        "park",
        "lot",
    ]
    assert term_coverage("red van parking", "A red van parks.") == 1.0
    assert term_coverage("red giraffe", "A red van.") == 0.5
    assert term_coverage("the of", "anything") == 0.0


def test_rrf_rewards_agreement_and_breaks_ties_by_id() -> None:
    fused = rrf_fuse({"text": ["a", "b", "c"], "vector": ["b", "a", "d"], "image": []}, k=60)
    ids = [f.id for f in fused]
    assert set(ids[:2]) == {"a", "b"}
    assert ids[:2] == ["a", "b"]  # same score, same best rank: id order
    assert fused[0].ranks == {"text": 1, "vector": 2}
    assert ids[2:] == ["c", "d"]  # rank 3 in one list each: id order


def test_rrf_weights_and_empty() -> None:
    assert rrf_fuse({}) == []
    fused = rrf_fuse({"text": ["a"], "vector": ["b"]}, weights={"vector": 2.0})
    assert [f.id for f in fused] == ["b", "a"]


# --- retention -----------------------------------------------------------------------------


def test_decision_cutoff() -> None:
    now = datetime(2026, 5, 1, tzinfo=UTC)
    assert decision_cutoff(None, now) is None
    assert decision_cutoff(30, now) == now - timedelta(days=30)


def test_partitions_drop_only_when_every_stream_allows() -> None:
    parts = [
        ("decisions_y2026m01", datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 2, 1, tzinfo=UTC)),
        ("decisions_y2026m02", datetime(2026, 2, 1, tzinfo=UTC), datetime(2026, 3, 1, tzinfo=UTC)),
        ("decisions_y2026m03", datetime(2026, 3, 1, tzinfo=UTC), datetime(2026, 4, 1, tzinfo=UTC)),
    ]
    cutoffs = [datetime(2026, 3, 5, tzinfo=UTC), datetime(2026, 2, 10, tzinfo=UTC)]
    assert droppable_partitions(parts, cutoffs) == ["decisions_y2026m01"]
    assert droppable_partitions(parts, [*cutoffs, None]) == []  # a stream keeps forever
    assert droppable_partitions(parts, []) == []  # no streams: nothing to decide


def test_retention_policy_defaults() -> None:
    policy = RetentionPolicy()
    assert policy.note_days == 30
    with pytest.raises(ValueError, match="note_days"):
        RetentionPolicy(note_days=0)


# --- event history (task 4.8) ----------------------------------------------------------------


def test_latched_ask_stays_on_after_its_event() -> None:
    spec = bool_spec(latch=True)
    events = [event("a", "on", 5000, confirmed=True), event("a", "off", 9000)]
    assert history_state(spec, "a", events) == "on"


def test_rejected_latch_events_do_not_count() -> None:
    spec = bool_spec(latch=True)
    assert history_state(spec, "a", [event("a", "on", 5000, confirmed=False)]) is None
    assert history_state(spec, "a", [event("b", "on", 5000)]) is None


def test_non_latched_asks_take_the_last_standing_state() -> None:
    spec = bool_spec()
    events = [event("a", "on", 5000), event("a", "off", 9000), event("a", "on", 12000, confirmed=False)]
    assert history_state(spec, "a", events) == "off"
    assert history_state(spec, "a", []) is None


def test_change_distance_scales_by_the_gate_thresholds() -> None:
    assert change_distance(2.0, 4, mad_threshold=2.0, hash_threshold=8) == 1.0
    assert change_distance(1.0, 16, mad_threshold=2.0, hash_threshold=8) == 2.0
    assert change_distance(float("inf"), 64, mad_threshold=2.0, hash_threshold=8) == float("inf")
    assert change_distance(0.5, 0, mad_threshold=0.0, hash_threshold=0) == float("inf")
    assert change_distance(0.0, 0, mad_threshold=0.0, hash_threshold=0) == 0.0


def test_a_brightness_step_re_asks_the_model_but_is_not_a_scene_change() -> None:
    """The real still night camera: mean brightness hunting by 4 to 6 grey levels, no structure change.
    The scene view stays under the trigger's distance of 2.0 and is not 'changed', so it neither
    writes a scene_change note nor makes a periodic note due."""
    cfg = ChangeConfig()
    step = ChangeResult(changed=True, mad=4.3, hamming=1, mad_scene=1.9)
    distance, changed = scene_view(step, cfg)
    assert distance < 1.0
    assert not changed
    trigger = NoteTrigger(TriggerConfig(min_gap_s=0))
    fired = []
    for i in range(3000):  # 10 minutes at 5 beats a second, the gate "changed" on every beat
        trigger.on_scene(i * 200, distance, changed=changed)
        got = trigger.poll(i * 200, i * 0.2)
        if got is not None:
            fired.append(got.reason)
    assert fired == []


def test_a_real_change_still_makes_a_scene_note() -> None:
    cfg = ChangeConfig()
    moved = ChangeResult(changed=True, mad=9.0, hamming=14, mad_scene=8.6)
    distance, changed = scene_view(moved, cfg)
    assert distance >= 2.0
    assert changed
    trigger = NoteTrigger(TriggerConfig(min_gap_s=0))
    reasons = []
    for i in range(5):
        trigger.on_scene(i * 200, distance, changed=changed)
        got = trigger.poll(i * 200, i * 0.2)
        if got is not None:
            reasons.append(got.reason)
    assert reasons == [TriggerReason.SCENE]


def test_without_a_scene_measure_the_gate_mad_is_used() -> None:
    cfg = ChangeConfig()
    assert scene_view(ChangeResult(changed=True, mad=4.0, hamming=0), cfg) == (2.0, True)
    assert scene_view(ChangeResult(changed=False, mad=0.5, hamming=1), cfg) == (0.25, False)


# --- events of one beat make one note ------------------------------------------------------------


def test_an_event_of_the_same_beat_after_the_note_fired_is_covered_by_that_note() -> None:
    """Seen on a real install: two asks turned on in the same beat (onset 4467 ms both); the deep model
    confirmed them one after the other, so the second event came after the first note had fired and
    got a second note 5 s later."""
    trigger = NoteTrigger(TriggerConfig(min_gap_s=5, periodic_s=1000, heartbeat_s=0))
    trigger.on_event(4467, "e1")
    first = trigger.poll(4667, 4.7)
    assert first is not None
    assert (first.reason, first.event_ids) == (TriggerReason.EVENT, ("e1",))
    trigger.on_event(4467, "e2")  # same onset, later
    assert trigger.poll(4867, 4.9) is None
    assert trigger.poll(10_000, 10.0) is None  # no second note when the gap is over
    assert trigger.coalesced == 1


def test_an_event_a_few_seconds_later_is_its_own_note() -> None:
    trigger = NoteTrigger(TriggerConfig(min_gap_s=0, periodic_s=1000, heartbeat_s=0))
    trigger.on_event(1000, "e1")
    assert trigger.poll(1200, 1.2) is not None
    trigger.on_event(1000 + 2000, "e2")  # a different moment: the frame of the first note does not show it
    got = trigger.poll(3200, 3.2)
    assert got is not None
    assert got.event_ids == ("e2",)


def test_events_waiting_together_keep_every_event_in_one_trigger() -> None:
    trigger = NoteTrigger(TriggerConfig(min_gap_s=0, periodic_s=1000))
    trigger.on_event(1000, "e1")
    trigger.on_event(1000, "e2")
    got = trigger.poll(1200, 1.2)
    assert got is not None
    assert got.event_ids == ("e1", "e2")
    assert got.event_id == "e1"


def test_the_note_answer_has_a_nothing_new_flag_that_defaults_to_false() -> None:
    assert parse_note_draft({"text": "A skyline.", "entities": [], "nothing_new": True}).nothing_new is True
    assert parse_note_draft({"text": "A skyline.", "entities": []}).nothing_new is False
    with pytest.raises(ValueError, match="nothing_new"):
        parse_note_draft({"text": "A skyline.", "entities": [], "nothing_new": "yes"})
