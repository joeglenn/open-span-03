"""Count asks: the model's readings of two real runs replayed through the tracker alone.

Two runs of camera templates showed a count state that did not follow the model's answers: on the
front door demo clip the answer was 1 from 59 s and the state stayed 0 to the end (90 s); on a shop
clip the answer was 2 from 33 s and the state 0 until 46 s, then the people left at about 52 s and
the state stayed 1 to the end of the clip while the answers were "cannot tell" (confidence 0.41 to
0.51) and then 0 at 0.71 to 0.84. The fresh readings below are those of the two logs (media second,
answer, confidence; "-" is an abstention; carried beats feed no aggregator and are left out).

Replayed through `AskTracker` (the median of the last 5 readings) they settle within a few seconds
in both runs, low-confidence zeros and abstentions included: the count rule has no confidence floor
and no streak an abstention could reset. So neither lag came from the reading rule; both came from
the detector's count, which drives a count ask's state when fresh and was a reused, never refreshed
count of an earlier frame (tests/unit/test_localization_still_scene.py).
"""

from __future__ import annotations

from openspan03.domain.asks import AskOption, AskSpec, MedianAggregate
from openspan03.domain.tracker import AskTracker, Reading

KEYS = [*(str(n) for n in range(11)), "11_plus"]
SPEC = AskSpec(
    kind="count",
    probe="How many people are visible in this frame?",
    options=[AskOption(label=chr(65 + i), key=k) for i, k in enumerate([*KEYS, "abstain"])],
    cadence_hz=1.0,
    aggregate=MedianAggregate(window=5),
    target="person",
)

FRONT_DOOR = (
    "0:0:1.0 1:0:0.97 2:0:0.95 3:0:0.98 4:0:0.99 5:0:0.99 7:0:1.0 9:0:1.0 11:0:1.0 13:0:1.0 15:0:1.0 "
    "17:0:1.0 19:0:1.0 21:0:1.0 23:0:1.0 25:0:1.0 27:0:1.0 29:0:1.0 31:0:1.0 33:0:1.0 35:0:1.0 "
    "37:0:1.0 39:0:1.0 41:0:1.0 43:0:1.0 45:0:1.0 47:0:1.0 49:0:1.0 51:0:1.0 53:0:1.0 55:0:1.0 "
    "57:0:1.0 59:1:0.81 60:1:0.94 61:1:0.96 62:1:0.96 63:1:0.98 64:1:0.98 65:1:0.97 66:1:0.97 "
    "67:1:0.97 68:1:0.97 69:1:0.98 70:1:0.97 71:1:0.99 72:1:0.97 73:1:0.99 74:1:0.99 75:1:0.98 "
    "76:1:0.99 77:1:0.99 78:1:0.99 79:1:0.99 80:1:0.99 81:1:0.99 82:1:0.98 83:1:0.98 84:1:0.98 "
    "85:1:0.98 86:1:0.98 87:1:0.99 88:1:0.98 89:1:0.99 "
)
SHOP_2 = (
    "0:0:1.0 1:0:1.0 2:0:1.0 3:0:1.0 4:0:1.0 5:0:1.0 7:0:1.0 9:0:1.0 11:0:1.0 13:0:1.0 15:0:1.0 "
    "17:0:1.0 19:0:0.99 21:0:1.0 23:0:1.0 25:-:0.54 27:0:1.0 29:0:1.0 31:0:0.59 33:2:0.96 34:2:0.89 "
    "35:2:0.77 36:1:0.92 37:2:0.63 38:2:0.89 39:2:0.95 40:2:0.96 41:2:0.95 42:2:0.96 43:2:0.92 "
    "44:2:0.98 45:2:0.97 46:2:0.98 47:2:0.99 48:2:0.99 49:2:0.99 50:2:0.99 51:2:0.78 52:1:0.57 "
    "53:0:0.94 54:-:0.51 56:-:0.43 58:-:0.49 60:-:0.47 62:-:0.43 64:-:0.41 66:-:0.46 68:-:0.48 "
    "70:-:0.5 72:0:0.78 73:0:0.79 74:0:0.77 75:0:0.77 76:0:0.78 77:0:0.79 78:0:0.8 79:0:0.81 80:0:0.8 "
    "81:0:0.76 82:0:0.73 83:0:0.84 84:0:0.83 85:0:0.72 86:0:0.78 87:0:0.71 88:0:0.78 89:0:0.79 "
    "90:0:0.75 91:1:0.96 92:1:0.98 93:1:0.97 94:1:0.94 96:1:0.91 98:0:0.75 99:0:0.7 100:-:0.36 "
    "102:-:0.37 104:-:0.47 106:-:0.44 108:-:0.34 110:-:0.34 112:-:0.38 114:1:0.69 116:-:0.5 "
    "118:-:0.32 120:-:0.4 122:1:0.65 124:-:0.47 125:1:0.78 126:1:0.79 127:1:0.79 128:1:0.72 "
)


def replay(log: str) -> dict[int, str | None]:
    """The tracker's state after each fresh reading, by media second."""
    tracker = AskTracker("c1", SPEC)
    states: dict[int, str | None] = {}
    for item in log.split():
        t, answer, confidence = item.split(":")
        key = None if answer == "-" else answer
        tracker.feed(int(t) * 1000, Reading(answer=key, confidence=float(confidence), probs={}))
        states[int(t)] = tracker.state()
    return states


def first(states: dict[int, str | None], value: str, after: int) -> int:
    return min(t for t, s in states.items() if t >= after and s == value)


def test_the_front_door_readings_alone_settle_two_seconds_after_the_person_arrives() -> None:
    states = replay(FRONT_DOOR)
    assert states[57] == "0"
    assert first(states, "1", 59) == 61  # third reading of 1 in the window of five
    assert all(s == "1" for t, s in states.items() if t >= 61)


def test_the_shop_readings_alone_rise_in_two_seconds_and_come_down_when_the_people_leave() -> None:
    states = replay(SHOP_2)
    assert states[31] == "0"
    assert first(states, "2", 33) == 35  # not 46 as the run showed
    assert first(states, "0", 53) == 58  # abstentions take a slot but give no value
    assert all(s == "0" for t, s in states.items() if 72 <= t <= 90)  # zeros at 0.71-0.84 count


def test_a_low_confidence_zero_counts_like_a_sure_one() -> None:
    tracker = AskTracker("c1", SPEC)
    for t in range(3):
        tracker.feed(t * 1000, Reading(answer="2", confidence=0.99, probs={}))
    assert tracker.state() == "2"
    for t in range(3, 6):
        tracker.feed(t * 1000, Reading(answer="0", confidence=0.72, probs={}))
    assert tracker.state() == "0"


def test_abstentions_alone_hold_the_count() -> None:
    tracker = AskTracker("c1", SPEC)
    for t in range(3):
        tracker.feed(t * 1000, Reading(answer="1", confidence=0.99, probs={}))
    for t in range(3, 10):
        tracker.feed(t * 1000, Reading(answer=None, confidence=0.45, probs={}))
    assert tracker.state() == "1"  # nothing says otherwise: the last count stays
