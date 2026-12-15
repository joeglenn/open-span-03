"""Unit tests of the replay harness pieces (spanbench.events_e2e): exact logic, drawn data.

Run in the dev container:
    PYTHONPATH=/src/bench python -m pytest /src/bench/spanbench/tests/test_events_e2e.py
"""

from __future__ import annotations

import asyncio
import math
import unittest

from openspan03.domain.ask_rules import heuristic_spec
from openspan03.errors import InferenceProtocolError
from openspan03.ports.inference import DecisionRequest
from spanbench import events, events_e2e, events_report

JPEG = b"\xff\xd8\xff\xe0\x00\x04ab\xff\xd9"  # SOI, an APP0 segment, EOI
QUESTION = "Is someone breaking in or burgling this place?"


def row(t_ms: int, p_yes: float, p_no: float) -> dict:
    return {
        "label_id": "c1-class",
        "t_ms": t_ms,
        "model": "decision-4b",
        "labels": ["A", "B", "C"],
        "keys": ["yes", "no", "abstain"],
        "tokens": {"A": math.log(p_yes), "B": math.log(p_no), "C": math.log(0.05)},
    }


class TagTest(unittest.TestCase):
    def test_the_media_time_survives_in_a_comment_and_the_picture_is_untouched(self) -> None:
        tagged = events_e2e.tag_jpeg(JPEG, 12_400)
        self.assertEqual(events_e2e.read_tag(tagged), 12_400)
        self.assertTrue(tagged.startswith(b"\xff\xd8\xff\xfe"))
        self.assertTrue(tagged.endswith(JPEG[2:]))  # everything after SOI is the original

    def test_an_untagged_frame_is_an_error(self) -> None:
        with self.assertRaises(InferenceProtocolError):
            events_e2e.read_tag(JPEG)


class BackendTest(unittest.TestCase):
    def setUp(self) -> None:
        self.spec = heuristic_spec(QUESTION)
        self.backend = events_e2e.ReplayBackend(
            {("c1-class", 400): row(400, 0.9, 0.05)}, {self.spec.probe: "c1-class"}
        )

    def decide(self, t_ms: int):
        request = DecisionRequest(images=[events_e2e.tag_jpeg(JPEG, t_ms)], asks=[self.spec])
        return asyncio.run(self.backend.decide(request))

    def test_serves_the_saved_answer_of_the_frame(self) -> None:
        result = self.decide(400)
        self.assertEqual(self.spec.key_for(result.readouts[0].top), "yes")
        self.assertEqual(result.abstained, [False])
        self.assertEqual(self.backend.served, 1)

    def test_a_frame_without_a_saved_answer_is_an_error_not_a_guess(self) -> None:
        with self.assertRaises(InferenceProtocolError):
            self.decide(600)

    def test_the_readout_is_the_one_the_report_scores(self) -> None:
        readout, low_mass = events_report.readout_of(row(400, 0.9, 0.05))
        answer = events_report.to_answer(row(400, 0.9, 0.05))
        self.assertFalse(low_mass)
        self.assertAlmostEqual(answer.p_yes, readout.probs["A"])
        self.assertIsInstance(answer, events.Answer)


if __name__ == "__main__":
    unittest.main()
