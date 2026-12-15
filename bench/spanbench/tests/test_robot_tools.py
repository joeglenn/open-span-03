"""Unit tests for the robot tune tools: wording variants, the deep model's P(A), the paired
difference and the tune scorer's settings parser. Drawn numbers: exact logic, no model.

Run in the dev container:
    PYTHONPATH=/src/bench python -m pytest /src/bench/spanbench/tests/test_robot_tools.py
"""

from __future__ import annotations

import math
import unittest

from openspan03.domain.ask_rules import heuristic_spec
from spanbench import confirm, events, robot_tune, variants


class VariantsTest(unittest.TestCase):
    def test_a_containment_question_gets_the_inside_wording(self) -> None:
        spec = variants.containment_both(heuristic_spec("Is the pen in the mug?"))
        tail = "not just next to it, on it or held above it"
        self.assertEqual(spec.probe, f"Is the pen inside the mug, {tail}?")
        by_key = {o.key: o.description for o in spec.options}
        # `in-both` builds the option text from the rewritten probe, so the container's name
        # carries the probe's tail: these are the texts the benchmark measured.
        self.assertEqual(by_key["yes"], f"Yes: the pen is clearly inside the mug, {tail}.")
        self.assertTrue(by_key["no"].startswith(f"No: the pen is outside the mug, {tail} ("))
        self.assertEqual(by_key["abstain"], variants.ABSTAIN_DESCRIPTION)

    def test_options_alone_use_the_clean_container_name(self) -> None:
        spec = variants.containment_options(heuristic_spec("Is the pen in the mug?"))
        by_key = {o.key: o.description for o in spec.options}
        self.assertEqual(by_key["yes"], "Yes: the pen is clearly inside the mug.")
        self.assertEqual(spec.probe, "Is the pen in the mug?")

    def test_the_options_and_their_letters_do_not_move(self) -> None:
        plain = heuristic_spec("Is the marker in the cup?")
        spec = variants.containment_both(plain)
        self.assertEqual(
            [(o.label, o.key) for o in spec.options], [(o.label, o.key) for o in plain.options]
        )
        self.assertEqual((spec.aggregate, spec.cadence_hz), (plain.aggregate, plain.cadence_hz))

    def test_other_questions_are_left_alone(self) -> None:
        for q in ("Is the dog barking?", "Is a person visible?", "Is the light on?"):
            spec = heuristic_spec(q)
            self.assertEqual(variants.VARIANTS["robot-both"](spec), spec, q)

    def test_the_gripper_question_gets_option_text_only(self) -> None:
        plain = heuristic_spec("Is the robot's gripper closed?")
        spec = variants.gripper_options(plain)
        self.assertEqual(spec.probe, plain.probe)
        self.assertIn("pressed together", {o.key: o.description for o in spec.options}["yes"])
        self.assertEqual(
            variants.gripper_options(heuristic_spec("Is the door open?")).options,
            heuristic_spec("Is the door open?").options,
        )


class PLetterTest(unittest.TestCase):
    def resp(self, tops: list[tuple[str, float]]) -> dict:
        return {
            "choices": [
                {
                    "logprobs": {
                        "content": [
                            {
                                "top_logprobs": [
                                    {"token": t, "logprob": math.log(p)} for t, p in tops
                                ]
                            }
                        ]
                    }
                }
            ]
        }

    def test_a_against_b_with_spaces_and_other_tokens_ignored(self) -> None:
        got = confirm.p_letter(self.resp([("A", 0.6), (" B", 0.2), ("The", 0.1)]))
        self.assertAlmostEqual(got or 0.0, 0.75)

    def test_no_letter_is_no_answer(self) -> None:
        self.assertIsNone(confirm.p_letter(self.resp([("The", 0.9)])))
        self.assertIsNone(confirm.p_letter({}))


class SettingParserTest(unittest.TestCase):
    def test_named_settings_and_overrides(self) -> None:
        self.assertEqual(robot_tune.parse_setting("default")[1], events.PRODUCT)
        self.assertEqual(robot_tune.parse_setting("strict")[1].sensitivity, "strict")
        s = robot_tune.parse_setting("enter=0.7,exit=0.1,xs=8,floor=0.5,eb=2")[1]
        self.assertEqual(
            (s.enter_p, s.exit_p, s.exit_s, s.abstain_below, s.enter_beats), (0.7, 0.1, 8.0, 0.5, 2)
        )


class PairedDiffTest(unittest.TestCase):
    def score(self, clip: str, tp: int, fn: int, tn: int, fp: int) -> events.ClipScore:
        c = events.Counts(tp=tp, fp=fp, tn=tn, fn=fn)
        return events.ClipScore(clip, f"{clip}-x", (), 0, (), 1000, 0, 1000, c, c)

    def test_the_difference_is_b_minus_a_and_zero_for_identical_runs(self) -> None:
        a = [self.score(c, 2, 2, 4, 0) for c in "abcd"]
        b = [self.score(c, 4, 0, 4, 0) for c in "abcd"]
        d, lo, _ = robot_tune.paired_diff(a, b, "bal_state", 200)
        self.assertAlmostEqual(d, 0.25)
        self.assertGreater(lo, 0.0)
        same, lo2, hi2 = robot_tune.paired_diff(a, a, "bal_state", 200)
        self.assertEqual((same, lo2, hi2), (0.0, 0.0, 0.0))
