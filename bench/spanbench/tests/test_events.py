"""Unit tests for spanbench.events: interval truth, the product state machine replay,
event scoring and the clip bootstrap. Drawn numbers only: exact logic, no model.

Run in the dev container (needs the backend package for the state machine):
    PYTHONPATH=/src/bench python -m pytest /src/bench/spanbench/tests/test_events.py
"""

from __future__ import annotations

import math
import unittest

import numpy as np

from openspan03.domain.ask_rules import ABSTAIN_BELOW, CADENCE_HZ
from openspan03.domain.asks import HysteresisAggregate
from openspan03.domain.tracker import AskTracker
from spanbench import events

BEAT = events.BEAT_MS


def label(
    pos: list[list[int]], neg: list[list[int]], ignore: list[list[int]] | None = None
) -> dict:
    return {
        "id": "c1-incident",
        "clip_id": "c1",
        "positives": pos,
        "negatives": neg,
        "ignore": ignore or [],
    }


def yes(p: float = 0.9) -> events.Answer:
    return events.Answer(p_yes=p, p_no=1 - p, confidence=max(p, 1 - p), abstain=False)


def no(p: float = 0.1) -> events.Answer:
    return yes(p)


class TruthTest(unittest.TestCase):
    def test_half_open_intervals_and_ignore(self) -> None:
        lb = label([[1000, 2000]], [[0, 800]], [[800, 1000]])
        self.assertEqual(events.truth_at(lb, 0), "no")
        self.assertIsNone(events.truth_at(lb, 800))  # ignore
        self.assertEqual(events.truth_at(lb, 1000), "yes")
        self.assertEqual(events.truth_at(lb, 1999), "yes")
        self.assertIsNone(events.truth_at(lb, 2000))  # outside every list


class ProductDefaultsTest(unittest.TestCase):
    def test_product_setting_is_read_from_the_backend(self) -> None:
        agg = HysteresisAggregate()
        p = events.PRODUCT
        self.assertEqual(
            (p.enter_p, p.exit_p, p.enter_beats, p.exit_s, p.stale_s),
            (agg.enter_p, agg.exit_p, agg.enter_beats, agg.exit_s, agg.stale_s),
        )
        self.assertEqual(p.cadence_hz, CADENCE_HZ["bool"])
        self.assertEqual(p.abstain_below, ABSTAIN_BELOW)
        self.assertEqual(p.ma, 1)
        self.assertEqual(p.aggregate(), agg)

    def test_the_replay_builds_the_products_own_tracker(self) -> None:
        spec = events.ask_spec(events.PRODUCT)
        self.assertEqual(spec.aggregate, HysteresisAggregate())
        self.assertIsInstance(AskTracker("a", spec), AskTracker)


class AnswerTest(unittest.TestCase):
    def test_what_the_product_reads_from_an_answer(self) -> None:
        s = events.PRODUCT
        self.assertTrue(events.informative(yes(0.9), s))
        # the pair is a coin flip: no information
        self.assertFalse(events.informative(events.Answer(0.5, 0.45, 0.5, False), s))
        # "cannot tell" on top but yes clearly ahead of no: the product reads yes
        self.assertTrue(events.informative(events.Answer(0.2, 0.1, 0.7, True), s))
        # "cannot tell" on top and yes = no: nothing
        self.assertFalse(events.informative(events.Answer(0.1, 0.1, 0.8, True), s))
        # too little mass read: nothing, however decisive it looks
        self.assertFalse(events.informative(events.Answer(0.9, 0.05, 0.9, False, low_mass=True), s))
        self.assertEqual(yes(0.9).raw(), "yes")
        self.assertEqual(no(0.2).raw(), "no")

    def test_the_confidence_floor_is_a_setting(self) -> None:
        soft = events.Answer(0.62, 0.38, 0.62, False)
        self.assertTrue(events.informative(soft, events.Setting(abstain_below=0.55)))
        self.assertFalse(events.informative(soft, events.Setting(abstain_below=0.65)))

    def test_from_readout_uses_option_keys(self) -> None:
        a = events.answer_from_probs({"yes": 0.6, "no": 0.1, "abstain": 0.3})
        self.assertAlmostEqual(a.p_yes, 0.6)
        self.assertFalse(a.abstain)
        b = events.answer_from_probs({"yes": 0.2, "no": 0.3, "abstain": 0.5})
        self.assertTrue(b.abstain)
        self.assertEqual(b.raw(), "no")
        c = events.answer_from_probs({"yes": 0.9, "no": 0.05}, low_mass=True)
        self.assertTrue(c.low_mass)
        self.assertFalse(c.abstain)

    def test_the_reading_is_the_runtimes(self) -> None:
        r = events.Answer(0.2, 0.1, 0.7, True).reading(0.55)
        self.assertIsNone(r.answer)  # stored as an abstention
        self.assertEqual(r.probs, {"yes": 0.2, "no": 0.1, "abstain": 0.7000000000000001})
        smoothed = yes(0.9).reading(0.55, 0.7)
        self.assertEqual((smoothed.probs["yes"], smoothed.probs["no"]), (0.7, 0.30000000000000004))


ALL = (1 << events.CHANGE_WINDOW) - 1  # changed against every earlier frame


# the first round's counts (enter 2 at 0.7, exit 3 readings at 0.4), for the loop's own tests
LEGACY = {"enter_p": 0.7, "exit_p": 0.4, "enter_beats": 2, "exit_s": None, "exit_beats": 3}


def replay(answers: list, masks: list[int], setting: events.Setting) -> events.Replay:
    t = [i * BEAT for i in range(len(answers))]
    return events.replay_clip({"a": answers}, masks, t, setting)


class ConfirmReplayTest(unittest.TestCase):
    """The deep model's check of a change into `on` (StreamRuntime._on_change, inline form)."""

    def run_confirm(self, verdicts: list[bool | None]) -> tuple[events.Replay, list[int]]:
        s = events.Setting(cadence_hz=5.0)  # the product's defaults, a reading every beat
        answers = [no()] * 30 + [yes()] * 40  # off for 6 s (settled), then yes for 8 s
        t = [i * BEAT for i in range(len(answers))]
        calls: list[int] = []

        def confirm(aid: str, i: int, state: str) -> bool | None:
            calls.append(i)
            return verdicts[len(calls) - 1] if len(calls) <= len(verdicts) else True

        return events.replay_clip(
            {"a": answers}, [ALL] * len(answers), t, s, confirm=confirm
        ), calls

    def test_a_rejected_change_is_rolled_back_and_held_for_the_cooldown(self) -> None:
        r, calls = self.run_confirm([False])
        hold_end = 30 + int(events.REJECT_COOLDOWN_S * 1000) // BEAT
        self.assertEqual(r.states["a"][30:hold_end], ["off"] * (hold_end - 30))
        self.assertEqual(r.states["a"][hold_end], "on")  # the cooldown is over: asked again
        self.assertEqual(calls, [30, hold_end])
        self.assertEqual([e[1] for e in r.events["a"]], ["on"])  # only the confirmed change

    def test_a_confirmed_change_is_the_same_as_no_check(self) -> None:
        r, calls = self.run_confirm([True])
        plain = events.replay_clip(
            {"a": [no()] * 30 + [yes()] * 40},
            [ALL] * 70,
            [i * BEAT for i in range(70)],
            events.Setting(cadence_hz=5.0),
        )
        self.assertEqual(r.states, plain.states)
        self.assertEqual(calls, [30])

    def test_the_baseline_and_a_change_to_off_are_never_checked(self) -> None:
        _, calls = self.run_confirm([True])
        self.assertEqual(calls, [30])  # the first settling in off (beat 23) is no event


class ReplayTest(unittest.TestCase):
    def test_changing_scene_every_beat_enter_and_exit(self) -> None:
        s = events.Setting(**LEGACY, cadence_hz=5.0)
        answers = [no(), yes(), yes(), yes(), no(), no(), no(), no()]
        r = replay(answers, [ALL] * 8, s)
        self.assertEqual(
            r.states["a"], ["unknown", "unknown", "on", "on", "on", "on", "off", "off"]
        )
        self.assertEqual(r.evaluated, [True] * 8)

    def test_static_scene_is_asked_until_settled_then_carried_unfed(self) -> None:
        s = events.Setting(**LEGACY, cadence_hz=5.0)
        r = replay([yes()] * 14, [0] * 14, s)
        # beat 0 is new; beat 1 is asked again (the reading points away from "unknown");
        # then settled: carried until the answer is 2 s old (beat 1 at 200 ms -> 2200 ms)
        self.assertEqual(r.evaluated[:3], [True, True, False])
        self.assertEqual(r.evaluated.index(True, 2), 11)
        self.assertEqual(r.states["a"][:3], ["unknown", "on", "on"])

    def test_one_wrong_reading_on_a_static_scene_does_not_turn_on(self) -> None:
        s = events.Setting(**{**LEGACY, "exit_beats": 1}, cadence_hz=5.0)
        answers = [no()] * 5 + [yes()] + [no()] * 4
        masks = [0] * 10
        masks[5] = ALL  # the frame changes once
        r = replay(answers, masks, s)
        self.assertNotIn("on", r.states["a"])
        self.assertTrue(r.evaluated[6])  # asked again, not carried

    def test_cadence_and_missing_answers(self) -> None:
        s = events.Setting(cadence_hz=2.0)
        answers = [no() if i % 2 == 0 else None for i in range(10)]
        r = replay(answers, [ALL] * 10, s)
        self.assertEqual(sum(r.evaluated), 4)  # 2 Hz over 2 s
        self.assertEqual(r.missing, sum(1 for i, e in enumerate(r.evaluated) if e and i % 2))

    def test_asks_of_one_stream_are_evaluated_together(self) -> None:
        s = events.Setting(**{**LEGACY, "exit_beats": 1}, cadence_hz=5.0)
        t = [i * BEAT for i in range(6)]
        r = events.replay_clip({"a": [no()] * 6, "b": [yes()] * 6}, [0] * 6, t, s)
        # b stays unsettled until on; a settles at once but is asked with b
        self.assertEqual(r.evaluated[:3], [True, True, False])
        self.assertEqual(r.states["b"][1], "on")

    def test_no_information_neither_advances_nor_resets(self) -> None:
        s = events.Setting(**{**LEGACY, "exit_beats": 1}, cadence_hz=5.0)
        mid = events.Answer(0.5, 0.45, 0.5, False)  # under abstain_below
        r = replay([yes(), mid, yes(), yes()], [ALL] * 4, s)
        self.assertEqual(r.states["a"], ["unknown", "unknown", "on", "on"])

    def test_events_are_the_state_changes_the_runtime_would_store(self) -> None:
        s = events.Setting(enter_beats=1, exit_s=1.0, cadence_hz=5.0)
        r = replay(
            [no(), no(), no(), yes(), yes(), no(), no(), no(), no(), no(), no(), no()],
            [ALL] * 12,
            s,
        )
        # on at the first yes (unknown before: 0.4 s of no is not an exit yet), then off after
        # 1 s of no, dated to the first no of the run
        self.assertEqual(r.events["a"], [("unknown", "on", 3 * BEAT), ("on", "off", 5 * BEAT)])
        baseline = replay([no()] * 8, [ALL] * 8, s)
        self.assertEqual(baseline.events["a"], [])  # the first state an ask settles in is no event
        again = replay([yes()] * 3, [ALL] * 3, s)
        self.assertEqual(again.events["a"], [("unknown", "on", 0)])  # starts on: an event

    def test_a_long_run_of_no_information_shows_unknown(self) -> None:
        s = events.Setting(enter_beats=1, exit_s=60.0, stale_s=2.0, cadence_hz=5.0)
        nothing = events.Answer(0.1, 0.1, 0.8, True)
        r = replay([yes()] + [nothing] * 14, [ALL] * 15, s)
        self.assertEqual(r.states["a"][:11], ["on"] * 11)  # up to 2.0 s after the yes
        self.assertEqual(r.states["a"][11:], ["unknown"] * 4)

    def test_a_carried_beat_with_information_keeps_the_state_fresh(self) -> None:
        s = events.Setting(enter_beats=1, exit_s=60.0, stale_s=2.0, cadence_hz=5.0)
        r = replay([yes()] * 30, [0] * 30, s)  # a static scene: carried, two seconds at a time
        self.assertEqual(set(r.states["a"]), {"on"})

    def test_a_reduced_reading_rate_keeps_a_share_of_the_due_beats(self) -> None:
        n = 60  # 12 s: the saved rate (2 Hz) is due on 24 beats
        answers = [yes()] * n
        for keep, period, hz in ((1, 1, 2.0), (1, 2, 1.0), (1, 3, 2 / 3), (2, 3, 4 / 3)):
            s = events.Setting(keep=keep, period=period)
            self.assertAlmostEqual(s.rate_hz, hz)
            r = replay(answers, [ALL] * n, s)
            self.assertEqual(sum(r.evaluated), 24 * keep // period)

    def test_the_exit_duration_is_the_same_at_a_lower_rate(self) -> None:
        answers = [yes()] + [no()] * 59
        for keep, period in ((1, 1), (1, 2), (1, 3)):
            s = events.Setting(enter_beats=1, exit_s=2.0, keep=keep, period=period)
            r = replay(answers, [ALL] * 60, s)
            off = r.states["a"].index("off")
            self.assertGreaterEqual(off * BEAT, 2000)
            self.assertLess(
                off * BEAT, 2000 + 3000
            )  # 2 s after the first no, plus two reading gaps

    def test_exit_is_a_duration_at_any_cadence(self) -> None:
        for hz in (2.0, 5.0):
            s = events.Setting(enter_beats=1, exit_s=2.0, cadence_hz=hz)
            r = replay([yes()] + [no()] * 29, [ALL] * 30, s)
            off = r.states["a"].index("off")
            first_no = next(i for i, e in enumerate(r.evaluated) if e and i > 0)
            self.assertGreaterEqual((off - first_no) * BEAT, 2000)
            self.assertLess((off - first_no) * BEAT, 2000 + 1000 / hz + BEAT)

    def test_moving_average_smooths_a_single_spike(self) -> None:
        kw = {**LEGACY, "enter_beats": 1, "exit_beats": 1, "cadence_hz": 5.0}
        answers = [no(0.1), no(0.1), yes(0.95), no(0.1), no(0.1)]
        self.assertIn("on", replay(answers, [ALL] * 5, events.Setting(**kw)).states["a"])
        smooth = replay(answers, [ALL] * 5, events.Setting(**kw, ma=3)).states["a"]
        self.assertNotIn("on", smooth)

    def test_cannot_tell_on_top_is_read_as_yes_against_no(self) -> None:
        unsure = events.Answer(p_yes=0.3, p_no=0.05, confidence=0.65, abstain=True)
        kw = {"enter_beats": 1, "exit_s": 5.0, "cadence_hz": 5.0}
        self.assertEqual(
            replay([unsure] * 3, [ALL] * 3, events.Setting(**kw)).states["a"], ["on"] * 3
        )
        nothing = events.Answer(p_yes=0.1, p_no=0.1, confidence=0.8, abstain=True)
        self.assertEqual(
            replay([nothing] * 3, [ALL] * 3, events.Setting(**kw)).states["a"], ["unknown"] * 3
        )

    def test_latest_raw(self) -> None:
        self.assertEqual(events.latest_raw([None, yes(), None, no()]), ["no", "yes", "yes", "no"])


class ChangeMaskTest(unittest.TestCase):
    def test_static_and_changing_frames(self) -> None:
        static = [np.full((64, 64), 100, np.uint8)] * 4
        self.assertEqual(events.change_masks(static), [0, 0, 0, 0])
        rng = np.random.default_rng(0)
        noisy = [rng.integers(0, 255, (64, 64), dtype=np.uint8) for _ in range(4)]
        self.assertEqual(events.change_masks(noisy), [0, 0b1, 0b11, 0b111])


class ScoreTest(unittest.TestCase):
    def setUp(self) -> None:
        # 20 beats = 4 s; negative 0-1.4 s, ignore 1.4-2 s, positive 2-3 s, ignore after
        self.lb = label([[2000, 3000]], [[0, 1400]], [[1400, 2000], [3000, 4000]])
        self.t = [i * BEAT for i in range(20)]

    def test_found_overlap_and_delay(self) -> None:
        states = ["off"] * 20
        for i in range(13, 17):  # on from 2.6 s to 3.2 s
            states[i] = "on"
        raws = ["no"] * 20
        sc = events.score_clip(self.lb, self.t, states, raws)
        self.assertEqual(len(sc.events), 1)
        ev = sc.events[0]
        self.assertTrue(ev.found)
        self.assertAlmostEqual(ev.overlap, 2 / 5)  # beats 2.6, 2.8 of 2.0-2.8
        self.assertEqual(ev.delay_ms, 600)
        self.assertEqual(sc.false_alarms, 0)
        self.assertEqual(sc.neg_ms, 7 * BEAT)
        self.assertEqual(sc.flips, 2)

    def test_false_alarm_only_in_negatives(self) -> None:
        states = ["off"] * 20
        states[2] = states[3] = "on"  # inside the negative span
        states[8] = "on"  # inside ignore only: not counted
        sc = events.score_clip(self.lb, self.t, states, ["no"] * 20)
        self.assertEqual(sc.false_alarms, 1)
        self.assertFalse(sc.events[0].found)
        self.assertIsNone(sc.events[0].delay_ms)

    def test_run_into_the_positive_is_not_a_false_alarm(self) -> None:
        states = ["off"] * 6 + ["on"] * 10 + ["off"] * 4  # 1.2 s .. 3.2 s
        sc = events.score_clip(self.lb, self.t, states, ["no"] * 20)
        self.assertEqual(sc.false_alarms, 0)
        self.assertEqual(sc.events[0].delay_ms, 0)

    def test_frame_counts_state_and_raw(self) -> None:
        states = ["unknown"] * 2 + ["off"] * 18  # unknown counts as not on
        raws = ["yes"] * 20
        sc = events.score_clip(self.lb, self.t, states, raws)
        # 7 negative beats, 5 positive beats
        self.assertEqual(sc.state, events.Counts(tp=0, fp=0, tn=7, fn=5))
        self.assertEqual(sc.raw, events.Counts(tp=5, fp=7, tn=0, fn=0))


class AggregateTest(unittest.TestCase):
    def _scores(self) -> list[events.ClipScore]:
        lb = label([[0, 1000]], [[1000, 3000]])
        t = [i * BEAT for i in range(15)]
        hit = events.score_clip(lb, t, ["on"] * 5 + ["off"] * 10, ["yes"] * 5 + ["no"] * 10)
        lb2 = dict(lb, clip_id="c2")
        miss = events.score_clip(lb2, t, ["off"] * 15, ["no"] * 15)
        return [hit, miss]

    def test_metrics(self) -> None:
        m = events.metrics(self._scores())
        self.assertEqual(m["events"], 2)
        self.assertAlmostEqual(m["recall_any"], 0.5)
        self.assertAlmostEqual(m["recall_50"], 0.5)
        self.assertEqual(m["delay_median_s"], 0.0)
        self.assertAlmostEqual(m["neg_h"], 2 * 10 * BEAT / 3.6e6)
        self.assertEqual(m["fa_per_h"], 0.0)
        self.assertAlmostEqual(m["acc_state"], 25 / 30)
        self.assertAlmostEqual(m["bal_state"], (0.5 + 1.0) / 2)
        self.assertAlmostEqual(m["acc_raw"], 25 / 30)

    def test_bootstrap_is_seeded_and_brackets_the_estimate(self) -> None:
        sc = self._scores() * 5
        for i, s in enumerate(sc):
            sc[i] = s.with_clip(f"k{i}")
        lo, hi = events.bootstrap(sc, "recall_any", n=300, seed=1)
        lo2, hi2 = events.bootstrap(sc, "recall_any", n=300, seed=1)
        self.assertEqual((lo, hi), (lo2, hi2))
        self.assertLessEqual(lo, 0.5)
        self.assertGreaterEqual(hi, 0.5)

    def test_empty_metrics_are_nan(self) -> None:
        m = events.metrics([])
        self.assertTrue(math.isnan(m["recall_any"]))


class ReportPiecesTest(unittest.TestCase):
    def test_grid_holds_the_product_default_and_the_documented_setting(self) -> None:
        from spanbench import events_report

        settings = events_report.grid()
        self.assertIn(events.PRODUCT, settings)
        self.assertIn(events_report.DOCUMENTED, settings)
        self.assertTrue(all(s.exit_p < s.enter_p for s in settings))
        # beyond the first round's edges: exit_p under 0.1, exits longer than 4.5 s
        self.assertLess(min(s.exit_p for s in settings), 0.1)
        self.assertGreater(max(s.exit_s or 0 for s in settings), 4.5)

    def test_selection_is_balanced_accuracy_then_fewer_false_alarms(self) -> None:
        from spanbench import events_report

        def row(bal: float, fa: float, flips: float, **kw: float) -> events_report.SweepRow:
            m = {
                "bal_state": bal,
                "fa_per_h": fa,
                "flips_per_h": flips,
                "recall_any": 0.5,
                "acc_state": 0.8,
            }
            return events.Setting(**kw), {("security", "all"): m, ("robot", "all"): m}  # type: ignore[arg-type]

        best = row(0.800, 30.0, 90.0, enter_p=0.5)
        tied_fewer_alarms = row(0.797, 5.0, 100.0, enter_p=0.6)  # within the tie band
        clearly_worse = row(0.760, 0.0, 10.0, enter_p=0.7)
        ranked = events_report.rank([best, clearly_worse, tied_fewer_alarms], [("security", "all")])
        self.assertEqual([r[0].enter_p for r in ranked], [0.6, 0.5, 0.7])

    def test_objective_weighs_the_groups_equally(self) -> None:
        from spanbench import events_report

        a = {"bal_state": 0.9, "fa_per_h": 2.0, "flips_per_h": 10.0}
        b = {"bal_state": 0.5, "fa_per_h": 4.0, "flips_per_h": 30.0}
        r = (events.Setting(), {("security", "all"): a, ("robot", "all"): b})
        self.assertEqual(
            events_report.objective(r, [("security", "all"), ("robot", "all")]), (0.7, 3.0, 20.0)
        )

    def test_paired_raw_counts_discordant_beats(self) -> None:
        from spanbench import events_report

        lb = label([[0, 400]], [[400, 800]])
        metas = {"c1": {"t_ms": [0, 200, 400, 600]}}
        beats = [0, 200, 400, 600]
        a = dict(zip([("c1-incident", t) for t in beats], [yes(), no(), no(), no()], strict=True))
        b = dict(zip([("c1-incident", t) for t in beats], [yes(), yes(), no(), yes()], strict=True))
        res = events_report.paired_raw([lb], metas, a, b, n_boot=50, seed=0)
        self.assertEqual(res["beats"], 4)
        self.assertEqual((res["only_a"], res["only_b"]), (1, 1))
        self.assertAlmostEqual(res["acc_a"], 0.75)
        self.assertAlmostEqual(res["acc_b"], 0.75)


if __name__ == "__main__":
    unittest.main()
