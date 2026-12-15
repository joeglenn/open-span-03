"""AskTracker: what a reading does to one ask (the bool debounce after the event benchmark)."""

from typing import Any

import pytest

from openspan03.domain.asks import AskOption, AskSpec, HysteresisAggregate, LatchRule, MajorityAggregate
from openspan03.domain.tracker import AskTracker, Reading

YES_NO_CANNOT = [
    AskOption(label="A", key="yes"),
    AskOption(label="B", key="no"),
    AskOption(label="C", key="abstain"),
]


def spec(aggregate: dict[str, Any] | None = None, **fields: Any) -> AskSpec:
    return AskSpec.model_validate(
        {
            "kind": "bool",
            "probe": "Is it so?",
            "options": [o.model_dump() for o in YES_NO_CANNOT],
            "aggregate": {"type": "hysteresis", **(aggregate or {})},
            **fields,
        }
    )


def reading(p_yes: float, p_no: float, *, readable: bool = True) -> Reading:
    """A reading as the runtime builds it: the answer is None when it abstained."""
    p_cannot = max(0.0, 1.0 - p_yes - p_no)
    probs = {"yes": p_yes, "no": p_no, "abstain": p_cannot}
    top = max(probs, key=probs.__getitem__)
    abstained = top == "abstain" or probs[top] < 0.55 or not readable
    return Reading(answer=None if abstained else top, confidence=probs[top], probs=probs, readable=readable)


YES = reading(0.9, 0.05)
NO = reading(0.03, 0.9)
CANNOT_TELL = reading(0.05, 0.05)  # "cannot tell" on top, p(yes) = p(no)


def feed_all(tracker: AskTracker, readings: list[Reading | None], step_ms: int = 500) -> list[str | None]:
    out = []
    for i, r in enumerate(readings):
        tracker.feed(i * step_ms, r)
        out.append(tracker.state())
    return out


# --- what counts as a reading -----------------------------------------------------------


def test_cannot_tell_on_top_is_no_information_and_does_not_reset_the_enter_streak() -> None:
    t = AskTracker("a", spec({"enter_beats": 2, "exit_s": 5.0}))
    states = feed_all(t, [YES, CANNOT_TELL, CANNOT_TELL, YES])
    assert states == ["unknown", "unknown", "unknown", "on"]


def test_a_low_confidence_reading_is_no_information() -> None:
    # yes 0.52 vs no 0.48: the pair is a coin flip, whatever "cannot tell" got
    t = AskTracker("a", spec({"enter_beats": 2, "exit_s": 5.0}))
    states = feed_all(t, [YES, reading(0.52, 0.48), YES])
    assert states[-1] == "on"


def test_the_decision_is_p_yes_relative_to_p_no() -> None:
    # "cannot tell" has most of the mass, but yes beats no clearly: yes is 0.75 of the pair
    weak_yes = reading(0.15, 0.05)
    assert weak_yes.answer is None  # the stored answer is an abstention
    t = AskTracker("a", spec({"enter_beats": 1, "exit_s": 5.0}))
    t.feed(0, weak_yes)
    assert t.state() == "on"


def test_an_unreadable_reading_is_no_information_even_when_it_looks_decisive() -> None:
    t = AskTracker("a", spec({"enter_beats": 1, "exit_s": 5.0}))
    t.feed(0, reading(0.97, 0.01, readable=False))
    assert t.state() == "unknown"


def test_a_reading_without_yes_or_no_mass_is_no_information() -> None:
    t = AskTracker("a", spec({"enter_beats": 1, "exit_s": 5.0}))
    t.feed(0, Reading(answer=None, confidence=1.0, probs={"yes": 0.0, "no": 0.0, "abstain": 1.0}))
    assert t.state() == "unknown"


def test_the_confidence_floor_is_the_asks_abstain_below() -> None:
    soft = reading(0.62, 0.38)  # 0.62 of the pair
    strict = AskTracker("a", spec({"enter_beats": 1, "exit_s": 5.0}, abstain_below=0.7))
    strict.feed(0, soft)
    assert strict.state() == "unknown"
    loose = AskTracker("a", spec({"enter_beats": 1, "exit_s": 5.0}, abstain_below=0.55))
    loose.feed(0, soft)
    assert loose.state() == "on"


# --- fast enter, slow exit by duration --------------------------------------------------


def test_default_enters_on_one_confident_reading_and_exits_after_a_duration() -> None:
    t = AskTracker("a", spec())
    cfg = t.spec.aggregate
    assert isinstance(cfg, HysteresisAggregate)
    assert cfg.enter_beats == 1
    assert cfg.exit_s is not None
    assert t.feed(0, YES) == ("unknown", "on")
    exit_ms = round(cfg.exit_s * 1000)
    assert t.feed(500, NO) is None
    assert t.feed(500 + exit_ms - 1, NO) is None
    assert t.feed(500 + exit_ms, NO) == ("on", "off")


def test_exit_does_not_depend_on_the_cadence() -> None:
    cfg = HysteresisAggregate(enter_beats=1, exit_s=4.0)
    for step in (250, 500, 1000, 2000):
        t = AskTracker("a", spec(cfg.model_dump()))
        t.feed(0, YES)
        now, changed = 0, None
        while changed is None and now < 20_000:
            now += step
            changed = t.feed(now, NO)
        assert changed == ("on", "off")
        assert 4000 <= now - step < 4000 + step  # first no at `step`, off 4 s later


def test_a_yes_in_the_middle_of_the_exit_restarts_it() -> None:
    t = AskTracker("a", spec({"enter_beats": 1, "exit_s": 2.0}))
    t.feed(0, YES)
    t.feed(500, NO)
    t.feed(1500, YES)
    assert t.feed(2000, NO) is None
    assert t.feed(3999, NO) is None
    assert t.feed(4000, NO) == ("on", "off")


def test_legacy_count_exit_when_exit_s_is_null() -> None:
    t = AskTracker("a", spec({"enter_beats": 1, "exit_s": None, "exit_beats": 3}))
    t.feed(0, YES)
    assert t.feed(500, NO) is None
    assert t.feed(1000, NO) is None
    assert t.feed(1500, NO) == ("on", "off")


# --- unsettled and the staleness display -------------------------------------------------


def test_a_no_information_reading_leaves_the_ask_settled() -> None:
    t = AskTracker("a", spec({"enter_beats": 2, "exit_s": 5.0}))
    t.feed(0, YES)
    t.last = YES
    assert t.unsettled()  # one yes toward on, not on yet: ask again
    t.feed(500, CANNOT_TELL)
    t.last = CANNOT_TELL
    assert not t.unsettled()  # nothing points anywhere


def test_unsettled_follows_the_reading_not_the_stored_answer() -> None:
    t = AskTracker("a", spec({"enter_beats": 2, "exit_s": 5.0}))
    t.last = reading(0.15, 0.05)  # stored as an abstention, but it reads yes
    assert t.unsettled()


def test_state_shows_unknown_after_a_stretch_without_information() -> None:
    t = AskTracker("a", spec({"enter_beats": 1, "exit_s": 5.0, "stale_s": 10.0}))
    t.feed(0, YES)
    assert t.state() == "on"
    for now in range(500, 10_001, 500):
        t.feed(now, CANNOT_TELL)
        assert t.state() == "on", now
    t.feed(10_500, CANNOT_TELL)
    assert t.state() == "unknown"  # 10.5 s without a reading: no stale confident yes
    t.feed(11_000, YES)
    assert t.state() == "on"  # information is back; the state underneath never changed


def test_the_staleness_display_makes_no_state_change() -> None:
    t = AskTracker("a", spec({"enter_beats": 1, "exit_s": 5.0, "stale_s": 10.0}))
    t.feed(0, YES)
    assert t.feed(10_500, CANNOT_TELL) is None
    assert t.feed(11_000, YES) is None  # on -> (shown unknown) -> on is no event


def test_carried_beats_keep_the_state_fresh_only_while_the_carried_answer_has_information() -> None:
    t = AskTracker("a", spec({"enter_beats": 1, "exit_s": 5.0, "stale_s": 10.0}))
    t.feed(0, YES)
    t.last = YES
    for now in range(500, 60_000, 500):
        t.carry(now)  # a static scene: the same informative answer is carried
        assert t.state() == "on"
    u = AskTracker("a", spec({"enter_beats": 1, "exit_s": 5.0, "stale_s": 10.0}))
    u.feed(0, YES)
    u.last = CANNOT_TELL
    u.carry(5_000)
    assert u.state() == "on"
    u.carry(10_500)
    assert u.state() == "unknown"


def test_a_slow_ask_is_not_stale_before_four_of_its_own_beats() -> None:
    slow = spec({"enter_beats": 1, "exit_s": 5.0, "stale_s": 10.0}, cadence_hz=0.2)  # a beat every 5 s
    t = AskTracker("a", slow)
    t.feed(0, YES)
    t.tick(19_000)
    assert t.state() == "on"
    t.tick(20_500)
    assert t.state() == "unknown"
    fast = AskTracker("a", spec({"enter_beats": 1, "exit_s": 5.0, "stale_s": 10.0}, cadence_hz=5.0))
    fast.feed(0, YES)
    fast.tick(10_500)
    assert fast.state() == "unknown"  # stale_s itself when it is the longer


def test_tick_alone_ages_the_state() -> None:
    t = AskTracker("a", spec({"enter_beats": 1, "exit_s": 5.0, "stale_s": 10.0}))
    t.feed(0, YES)
    t.tick(9_000)
    assert t.state() == "on"
    t.tick(10_001)
    assert t.state() == "unknown"


def test_unknown_is_shown_for_an_off_ask_too() -> None:
    t = AskTracker("a", spec({"enter_beats": 1, "exit_s": 1.0, "stale_s": 10.0}))
    t.feed(0, NO)
    t.feed(1000, NO)
    assert t.state() == "off"
    t.tick(12_000)
    assert t.state() == "unknown"


def test_a_latched_ask_that_fired_stays_fired() -> None:
    latch = spec({"latch": True, "enter_beats": 1, "stale_s": 10.0}, latch=LatchRule(on="yes").model_dump())
    t = AskTracker("a", latch)
    t.feed(0, YES)
    t.tick(600_000)
    assert t.state() == "on"


def test_an_ask_that_never_had_information_has_no_stale_state() -> None:
    t = AskTracker("a", spec({"stale_s": 1.0}))
    t.tick(60_000)
    assert t.state() == "unknown"


def test_a_long_gap_between_readings_does_not_chain_them() -> None:
    t = AskTracker("a", spec({"enter_beats": 2, "exit_s": 5.0, "stale_s": 10.0}))
    t.feed(0, YES)
    assert t.feed(60_000, YES) is None  # a minute apart: not two in a row
    assert t.feed(60_500, YES) == ("unknown", "on")


# --- sensitivity --------------------------------------------------------------------------


def test_strict_needs_several_readings_in_a_row() -> None:
    t = AskTracker("a", spec({"sensitivity": "strict"}))
    assert t.feed(0, YES) is None
    assert t.feed(500, YES) is None
    assert t.feed(1000, YES) == ("unknown", "on")


def test_strict_asks_for_a_higher_probability_than_responsive() -> None:
    maybe = reading(0.62, 0.30)  # 0.67 of the pair
    strict = AskTracker("a", spec({"sensitivity": "strict"}))
    responsive = AskTracker("a", spec({"sensitivity": "responsive"}))
    for tr in (strict, responsive):
        for i in range(5):
            tr.feed(i * 500, maybe)
    assert responsive.state() == "on"
    assert strict.state() == "unknown"


# --- resume, events, other kinds ------------------------------------------------------


@pytest.mark.parametrize("state", ["on", "off"])
def test_prime_brings_a_fresh_tracker_to_a_stored_state(state: str) -> None:
    t = AskTracker("a", spec())
    t.prime(state)
    assert t.state() == state
    assert t.established


def test_a_neutral_reading_breaks_the_run_an_abstention_does_not() -> None:
    t = AskTracker("a", spec({"enter_beats": 2, "exit_s": 5.0}))
    t.feed(0, YES)
    t.feed(500, reading(0.3, 0.65))  # informative, between the thresholds: resets
    t.feed(1000, YES)
    assert t.feed(1500, YES) == ("unknown", "on")
    assert t.onset("on", 1500) == 1000


def test_the_event_onset_is_the_first_reading_of_the_run_even_across_no_information() -> None:
    t = AskTracker("a", spec({"enter_beats": 2, "exit_s": 5.0}))
    t.feed(0, NO)
    t.feed(500, YES)
    t.feed(1000, CANNOT_TELL)
    change = t.feed(1500, YES)
    assert change == ("unknown", "on")
    assert t.onset("on", 1500) == 500  # the run began with the first yes; the gap broke nothing


def test_choice_asks_are_unchanged_an_abstention_takes_a_window_slot() -> None:
    # Pinned: the benchmark covered bool asks only; this is the documented majority rule.
    choice = AskSpec(
        kind="choice",
        probe="Which?",
        options=[
            AskOption(label="A", key="cat"),
            AskOption(label="B", key="dog"),
            AskOption(label="C", key="abstain"),
        ],
        aggregate=MajorityAggregate(window=5, min_votes=3),
    )
    t = AskTracker("a", choice)
    cat = Reading(answer="cat", confidence=0.9, probs={"cat": 0.9})
    none = Reading(answer=None, confidence=0.4, probs={"abstain": 0.4})
    for i, r in enumerate([cat, none, cat, none, cat]):
        t.feed(i, r)
    assert t.state() == "cat"  # three votes inside the window of five
    other = AskTracker("a", choice)
    for i, r in enumerate([cat, none, none, none, cat]):
        other.feed(i, r)
    assert other.state() is None  # two votes in five: no state (abstentions dilute, not reset)
