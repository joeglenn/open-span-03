import pytest
from hypothesis import given
from hypothesis import strategies as st

from openspan03.domain.aggregation import (
    BoolAggregator,
    BoolState,
    HysteresisConfig,
    MajorityAggregator,
    MajorityConfig,
    MedianAggregator,
    MedianConfig,
    Transition,
)

beats = st.lists(st.one_of(st.none(), st.floats(min_value=0.0, max_value=1.0)), max_size=200)


@given(beats)
def test_on_needs_consecutive_positive_beats(seq):
    cfg = HysteresisConfig(enter_beats=3)
    agg = BoolAggregator(cfg)
    for i, p in enumerate(seq):
        transition = agg.update(p)
        if transition and transition.current is BoolState.ON:
            # no information (None) neither advances nor resets: look at the readings only
            window = [x for x in seq[: i + 1] if x is not None][-cfg.enter_beats :]
            assert len(window) == cfg.enter_beats
            assert all(x >= cfg.enter_p for x in window)


@given(beats)
def test_latched_never_leaves_on(seq):
    agg = BoolAggregator(HysteresisConfig(latch=True))
    seen_on = False
    for p in seq:
        agg.update(p)
        seen_on = seen_on or agg.state is BoolState.ON
        if seen_on:
            assert agg.state is BoolState.ON


@given(beats)
def test_state_depends_only_on_the_sequence(seq):
    a, b = BoolAggregator(), BoolAggregator()
    for p in seq:
        a.update(p)
        b.update(p)
    assert a.state is b.state


# Added to the reference tests: validation and examples for the bool aggregator.


@pytest.mark.parametrize(
    "kwargs",
    [
        {"enter_p": 0.4, "exit_p": 0.4},
        {"enter_p": 0.3, "exit_p": 0.5},
        {"enter_p": 1.1},
        {"exit_p": -0.1},
        {"enter_beats": 0},
        {"exit_beats": 0},
    ],
)
def test_hysteresis_config_rejects_bad_values(kwargs):
    with pytest.raises(ValueError, match=r"exit_p|beat"):
        HysteresisConfig(**kwargs)


@pytest.mark.parametrize("p", [-0.01, 1.01])
def test_update_rejects_probability_out_of_range(p):
    with pytest.raises(ValueError, match="p_yes"):
        BoolAggregator().update(p)


def test_on_then_off_then_reset():
    agg = BoolAggregator(HysteresisConfig(enter_beats=2, exit_beats=2))
    assert agg.update(0.9) is None
    assert agg.update(0.9) == Transition(BoolState.UNKNOWN, BoolState.ON)
    assert agg.update(0.95) is None
    assert agg.update(0.1) is None
    assert agg.update(0.5) is None  # neutral beat resets the streak
    assert agg.update(0.1) is None
    assert agg.update(0.1) == Transition(BoolState.ON, BoolState.OFF)
    agg.reset()
    assert agg.state is BoolState.UNKNOWN


def test_first_off_comes_from_unknown():
    agg = BoolAggregator(HysteresisConfig(exit_beats=1))
    assert agg.update(0.0) == Transition(BoolState.UNKNOWN, BoolState.OFF)
    assert agg.update(0.0) is None


# No information, durations and gaps (the debounce after the event-level benchmark).


def test_no_information_neither_advances_nor_resets_the_enter_streak():
    agg = BoolAggregator(HysteresisConfig(enter_beats=2))
    assert agg.update(0.9) is None
    assert agg.update(None) is None  # abstained or low confidence: no information
    assert agg.update(None) is None
    assert agg.update(0.9) == Transition(BoolState.UNKNOWN, BoolState.ON)


def test_no_information_neither_advances_nor_resets_the_exit_streak():
    agg = BoolAggregator(HysteresisConfig(enter_beats=1, exit_beats=2))
    agg.update(0.9)
    assert agg.update(0.1) is None
    assert agg.update(None) is None
    assert agg.update(0.1) == Transition(BoolState.ON, BoolState.OFF)


def test_no_information_does_not_count_as_a_beat():
    agg = BoolAggregator(HysteresisConfig(enter_beats=2))
    for _ in range(10):
        assert agg.update(None) is None
    assert agg.state is BoolState.UNKNOWN  # nothing was learned


def test_an_informative_reading_between_the_thresholds_still_resets():
    agg = BoolAggregator(HysteresisConfig(enter_beats=2))
    agg.update(0.9)
    agg.update(0.5)
    assert agg.update(0.9) is None


def test_exit_by_duration_not_by_count():
    cfg = HysteresisConfig(enter_beats=1, exit_s=2.0)
    agg = BoolAggregator(cfg)
    agg.update(0.9, 0)
    assert agg.update(0.0, 1000) is None  # the confident no begins
    assert agg.update(0.0, 2500) is None  # 1.5 s
    assert agg.update(0.0, 3000) == Transition(BoolState.ON, BoolState.OFF)  # 2.0 s, 3 readings


@pytest.mark.parametrize("step", [100, 500, 1000, 2000, 3000])
def test_exit_duration_holds_at_any_cadence(step):
    agg = BoolAggregator(HysteresisConfig(enter_beats=1, exit_s=2.0))
    agg.update(0.9, 0)
    t, switched = 0, None
    while t < 10_000 and switched is None:
        t += step
        switched = agg.update(0.0, t)
    # the first no is at `step`; off at the first reading 2.0 s or more after it
    assert t == step + -(-2000 // step) * step


def test_a_reading_for_a_positive_restarts_the_exit_duration():
    agg = BoolAggregator(HysteresisConfig(enter_beats=1, exit_s=2.0))
    agg.update(0.9, 0)
    agg.update(0.0, 1000)
    agg.update(0.9, 2000)  # back to yes
    assert agg.update(0.0, 3000) is None
    assert agg.update(0.0, 4900) is None
    assert agg.update(0.0, 5000) == Transition(BoolState.ON, BoolState.OFF)


def test_no_information_does_not_restart_the_exit_duration():
    agg = BoolAggregator(HysteresisConfig(enter_beats=1, exit_s=2.0))
    agg.update(0.9, 0)
    agg.update(0.0, 1000)
    agg.update(None, 1500)
    agg.update(None, 2000)
    assert agg.update(0.0, 3000) == Transition(BoolState.ON, BoolState.OFF)


def test_a_long_gap_without_information_breaks_the_streak():
    agg = BoolAggregator(HysteresisConfig(enter_beats=1, exit_s=2.0, stale_s=5.0))
    agg.update(0.9, 0)
    agg.update(0.0, 1000)
    # 30 s with nothing: the first no is too old to count with the next one
    assert agg.update(0.0, 31000) is None
    assert agg.update(0.0, 33000) == Transition(BoolState.ON, BoolState.OFF)


def test_a_gap_under_the_limit_keeps_the_streak():
    agg = BoolAggregator(HysteresisConfig(enter_beats=2, stale_s=5.0))
    agg.update(0.9, 0)
    assert agg.update(0.9, 4000) == Transition(BoolState.UNKNOWN, BoolState.ON)


def test_a_long_gap_resets_the_enter_streak_too():
    agg = BoolAggregator(HysteresisConfig(enter_beats=2, stale_s=5.0))
    agg.update(0.9, 0)
    assert agg.update(0.9, 20000) is None


def test_exit_by_duration_needs_a_time():
    agg = BoolAggregator(HysteresisConfig(exit_s=2.0))
    with pytest.raises(ValueError, match="t_ms"):
        agg.update(0.0)


def test_force_sets_a_state_and_clears_the_streaks():
    agg = BoolAggregator(HysteresisConfig(enter_beats=2, exit_s=2.0))
    agg.update(0.9, 0)
    agg.force(BoolState.OFF)
    assert agg.state is BoolState.OFF
    assert agg.update(0.9, 500) is None  # the streak began again
    assert agg.update(0.9, 1000) == Transition(BoolState.OFF, BoolState.ON)


@pytest.mark.parametrize("kwargs", [{"exit_s": 0.0}, {"exit_s": -1.0}, {"stale_s": 0.0}])
def test_duration_settings_must_be_positive(kwargs):
    with pytest.raises(ValueError, match="positive"):
        HysteresisConfig(**kwargs)


# Majority over a short window, for choice asks.

keys = st.sampled_from(["cat", "dog", "fox"])
answers = st.lists(st.one_of(st.none(), keys), max_size=200)


@pytest.mark.parametrize(("window", "min_votes"), [(0, 1), (3, 0), (3, 4)])
def test_majority_config_rejects_bad_values(window, min_votes):
    with pytest.raises(ValueError, match=r"window|min_votes"):
        MajorityConfig(window=window, min_votes=min_votes)


def test_majority_needs_min_votes_in_window():
    agg = MajorityAggregator(MajorityConfig(window=5, min_votes=3))
    assert agg.update("cat") is None
    assert agg.update("dog") is None
    assert agg.update("cat") is None
    t = agg.update("cat")
    assert t is not None
    assert (t.previous, t.current) == (None, "cat")
    assert agg.state == "cat"
    assert agg.update("dog") is None
    assert agg.state == "cat"  # window cat dog cat cat dog: dog has 2 of 5
    t = agg.update("dog")
    assert t is not None
    assert (t.previous, t.current) == ("cat", "dog")
    agg.reset()
    assert agg.state is None


def test_majority_abstentions_take_a_slot_but_no_vote():
    agg = MajorityAggregator(MajorityConfig(window=3, min_votes=2))
    agg.update("cat")
    agg.update(None)
    agg.update(None)
    assert agg.update("cat") is None  # first cat has aged out: one vote only
    assert agg.state is None


@given(answers)
def test_majority_state_has_min_votes_when_it_changes(seq):
    cfg = MajorityConfig(window=5, min_votes=3)
    agg = MajorityAggregator(cfg)
    for i, answer in enumerate(seq):
        t = agg.update(answer)
        if t is not None:
            window = seq[max(0, i - cfg.window + 1) : i + 1]
            assert window.count(t.current) >= cfg.min_votes
            assert t.previous != t.current
        assert agg.state is None or agg.state in seq[: i + 1]


@given(answers)
def test_majority_is_deterministic(seq):
    a, b = MajorityAggregator(), MajorityAggregator()
    for answer in seq:
        assert a.update(answer) == b.update(answer)


# Median for count asks.

counts = st.lists(st.one_of(st.none(), st.integers(min_value=0, max_value=50)), max_size=200)


def test_median_config_rejects_bad_window():
    with pytest.raises(ValueError, match="window"):
        MedianConfig(window=0)


def test_median_rejects_negative_counts():
    with pytest.raises(ValueError, match="count"):
        MedianAggregator().update(-1)


def test_median_ignores_a_single_spike():
    agg = MedianAggregator(MedianConfig(window=5))
    t = agg.update(2)
    assert t is not None
    assert (t.previous, t.current) == (None, 2)
    for _ in range(3):
        assert agg.update(2) is None
    assert agg.update(9) is None
    assert agg.state == 2
    assert agg.update(None) is None
    agg.reset()
    assert agg.state is None


def test_median_follows_a_lasting_change():
    agg = MedianAggregator(MedianConfig(window=3))
    for c in (1, 1, 1):
        agg.update(c)
    assert agg.update(4) is None
    t = agg.update(4)
    assert t is not None
    assert (t.previous, t.current) == (1, 4)


@given(counts)
def test_median_state_is_within_window_range(seq):
    cfg = MedianConfig(window=5)
    agg = MedianAggregator(cfg)
    for i, c in enumerate(seq):
        agg.update(c)
        window = [x for x in seq[max(0, i - cfg.window + 1) : i + 1] if x is not None]
        if window:
            assert agg.state is not None
            assert min(window) <= agg.state <= max(window)


@given(st.integers(min_value=0, max_value=100), st.integers(min_value=1, max_value=20))
def test_median_of_constant_is_constant(value, n):
    agg = MedianAggregator()
    for _ in range(n):
        agg.update(value)
    assert agg.state == value
