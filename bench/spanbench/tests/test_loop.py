"""Unit tests for spanbench.loop: the truth lookup, the loop replay over count and choice asks
(drawn numbers: exact logic, no model), the intervals and the answer scoring.

Run in the dev container (needs the backend package for the trackers):
    PYTHONPATH=/src/bench python -m pytest /src/bench/spanbench/tests/test_loop.py
"""

from __future__ import annotations

import unittest

from openspan03.domain.ask_rules import heuristic_spec
from openspan03.domain.tracker import Reading
from spanbench import events, loop

BEAT = loop.BEAT_MS
ALL = (1 << events.CHANGE_WINDOW) - 1


def label(clip: str, frame: int, kind: str, truth: str) -> dict:
    return {
        "scenario": "wildlife",
        "clip_id": clip,
        "frame": frame,
        "truth": truth,
        "ask": {"kind": kind},
    }


def reading(key: str) -> Reading:
    return Reading(answer=key, confidence=0.9, probs={key: 0.9})


class TruthTest(unittest.TestCase):
    def test_truth_by_clip_frame_and_ask(self) -> None:
        got = loop.frame_truth(
            [
                label("wl1", 0, "count", "2"),
                label("wl1", 0, "choice", "deer"),
                label("wl1", 1, "count", "0"),
                label("wl1", 1, "bool", "no"),  # not scored here
            ]
        )
        self.assertEqual(got, {"wl1": {0: {"count": "2", "species": "deer"}, 1: {"count": "0"}}})

    def test_the_report_half_is_the_evaluation_half_of_the_hash_split(self) -> None:
        halves = {loop.is_report(f"wl{i:03d}") for i in range(33)}
        self.assertEqual(halves, {True, False})


class ReplayTest(unittest.TestCase):
    def specs(self) -> dict:
        return {name: heuristic_spec(q) for name, q in loop.ASKS.items()}

    def test_the_median_count_has_a_value_at_once_the_majority_choice_after_three_votes(
        self,
    ) -> None:
        n = 30  # 6 s at 5 fps; both asks are due once a second
        t = [i * BEAT for i in range(n)]
        readings = {"count": [reading("1")] * n, "species": [reading("dog")] * n}
        states = loop.replay_asks(self.specs(), readings, [ALL] * n, t)
        self.assertEqual(states["count"][0], "1")
        self.assertEqual(states["species"][:10], ["waiting"] * 10)
        self.assertEqual(states["species"][10], "dog")  # the third reading, at 2 s

    def test_a_carried_beat_feeds_nothing(self) -> None:
        # a static scene: the unsettled ask is asked again, a settled one is carried
        n = 30
        t = [i * BEAT for i in range(n)]
        readings = {"count": [reading("2")] * n, "species": [reading("deer")] * n}
        states = loop.replay_asks(self.specs(), readings, [0] * n, t)
        self.assertEqual(states["count"][-1], "2")


class ScoreTest(unittest.TestCase):
    def test_exact_and_within_one(self) -> None:
        o = loop.Obs("c", 0, "2", "3")
        self.assertFalse(loop.exact(o))
        self.assertTrue(loop.within_one(o))
        self.assertFalse(loop.within_one(loop.Obs("c", 0, "2", "waiting")))
        self.assertFalse(loop.within_one(loop.Obs("c", 0, "0", "2")))
        self.assertTrue(loop.within_one(loop.Obs("c", 0, "10", "11_plus")))

    def test_wilson_interval(self) -> None:
        lo, hi = loop.wilson(29, 45)
        self.assertAlmostEqual(lo, 0.499, places=2)
        self.assertAlmostEqual(hi, 0.768, places=2)

    def test_bootstrap_resamples_clips(self) -> None:
        obs = [loop.Obs("a", 0, "1", "1")] * 5 + [loop.Obs("b", 0, "1", "0")] * 5
        acc, lo, hi = loop.clip_bootstrap(obs, loop.exact, n=500)
        self.assertEqual(acc, 0.5)
        self.assertEqual((lo, hi), (0.0, 1.0))  # one clip right, one wrong: nothing is certain
        same = [loop.Obs(c, 0, "1", "1") for c in "abc"]
        self.assertEqual(loop.clip_bootstrap(same, loop.exact, n=100), (1.0, 1.0, 1.0))
