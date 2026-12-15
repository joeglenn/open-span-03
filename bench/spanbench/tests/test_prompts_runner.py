"""Unit tests for spanbench.prompts and the pure parts of spanbench.runner."""

from __future__ import annotations

import base64
import json
import math
import tempfile
import unittest
from pathlib import Path

from spanbench import prompts, runner


class OptionsTest(unittest.TestCase):
    def test_bool_base_and_abstain(self) -> None:
        base = prompts.build_options("x", "bool", ["yes", "no"], "base")
        self.assertEqual([(o.label, o.key) for o in base], [("A", "yes"), ("B", "no")])
        abst = prompts.build_options("x", "bool", ["yes", "no"], "abstain")
        self.assertEqual([o.key for o in abst], ["yes", "no", "abstain"])
        self.assertEqual(abst[-1].label, "C")
        self.assertEqual(abst[-1].description, prompts.ABSTAIN_DESCRIPTION)

    def test_count_has_twelve_keys(self) -> None:
        opts = prompts.build_options("x", "count", [], "base")
        self.assertEqual([o.key for o in opts], [*map(str, range(11)), "more"])
        self.assertEqual(opts[-1].label, "L")
        self.assertEqual(opts[3].description, "Exactly 3.")

    def test_shuffle_is_seeded_and_never_identity(self) -> None:
        keys = ["a", "b", "c", "d"]
        one = [o.key for o in prompts.build_options("label-1", "choice", keys, "shuffle")]
        again = [o.key for o in prompts.build_options("label-1", "choice", keys, "shuffle")]
        self.assertEqual(one, again)
        self.assertEqual(sorted(one), keys)
        for i in range(50):
            swapped = [
                o.key for o in prompts.build_options(f"id{i}", "bool", ["yes", "no"], "shuffle")
            ]
            self.assertEqual(swapped, ["no", "yes"])

    def test_unknown_condition_and_kind(self) -> None:
        with self.assertRaises(ValueError):
            prompts.build_options("x", "bool", ["yes", "no"], "other")
        with self.assertRaises(ValueError):
            prompts.build_options("x", "other", ["yes", "no"], "base")

    def test_too_many_options(self) -> None:
        with self.assertRaises(ValueError):
            prompts.build_options("x", "choice", [f"k{i}" for i in range(24)], "abstain")

    def test_descriptions(self) -> None:
        self.assertEqual(prompts.describe("choice", "road_accident"), "road accident")
        self.assertEqual(prompts.describe("count", "more"), "More than 10.")
        self.assertEqual(prompts.describe("bool", "yes"), "Yes.")


class RequestTest(unittest.TestCase):
    def test_task_json_is_decision_format(self) -> None:
        opts = prompts.build_options("x", "bool", ["yes", "no"], "base")
        task = json.loads(prompts.task_json("Is it raining?", opts))
        self.assertEqual(set(task), {"state", "question", "options"})
        self.assertEqual(task["options"][0], {"label": "A", "key": "yes", "description": "Yes."})

    def test_request_shape(self) -> None:
        body = prompts.build_request(
            b"\xff\xd8jpeg", "{}", extra={"chat_template_kwargs": {"x": 1}}
        )
        self.assertEqual(body["max_tokens"], 1)
        self.assertEqual(body["temperature"], 0)
        self.assertTrue(body["logprobs"])
        self.assertEqual(body["top_logprobs"], 20)
        self.assertTrue(body["cache_prompt"])
        self.assertEqual(body["chat_template_kwargs"], {"x": 1})
        system, user = body["messages"]
        self.assertEqual(system["role"], "system")
        image, text = user["content"]
        self.assertEqual(image["type"], "image_url")
        self.assertTrue(
            image["image_url"]["url"].endswith(base64.b64encode(b"\xff\xd8jpeg").decode())
        )
        self.assertEqual(text, {"type": "text", "text": "{}"})

    def test_parse_first_token(self) -> None:
        resp = {
            "choices": [
                {
                    "logprobs": {
                        "content": [
                            {
                                "token": "A",
                                "logprob": -0.1,
                                "top_logprobs": [
                                    {"token": "A", "logprob": -0.1},
                                    {"token": " B", "logprob": -2.5},
                                    {"token": "A", "logprob": -9.0},
                                ],
                            }
                        ]
                    }
                }
            ]
        }
        self.assertEqual(prompts.parse_first_token(resp), {"A": -0.1, " B": -2.5})

    def test_parse_first_token_rejects_missing_logprobs(self) -> None:
        with self.assertRaises(ValueError):
            prompts.parse_first_token({"choices": [{"message": {"content": "A"}}]})

    def test_split_layout_and_two_frames(self) -> None:
        body = prompts.build_request([b"one", b"two"], "TASK", layout="split")
        system, images, task = body["messages"]
        self.assertEqual(system["role"], "system")
        self.assertEqual([p["type"] for p in images["content"]], ["image_url", "image_url"])
        self.assertEqual(task, {"role": "user", "content": "TASK"})
        with self.assertRaises(ValueError):
            prompts.build_request(b"x", "t", layout="other")

    def test_system_lines(self) -> None:
        self.assertEqual(prompts.system_for("generic", "security"), prompts.SYSTEM)
        task = prompts.system_for("task", "security")
        self.assertTrue(task.startswith(prompts.SYSTEM))
        self.assertIn("security", task)
        with self.assertRaises(ValueError):
            prompts.system_for("other", "security")

    def test_logit_bias_route(self) -> None:
        fields = prompts.logit_bias_fields({"A": 32, "B": 33}, ["A", "B"])
        self.assertEqual(fields["logit_bias"], {"32": 100, "33": 100})
        self.assertEqual(fields["top_k"], 2)
        self.assertTrue(fields["post_sampling_probs"])
        resp = {
            "choices": [
                {
                    "logprobs": {
                        "content": [
                            {
                                "top_probs": [
                                    {"token": "A", "prob": 0.75},
                                    {"token": "B", "prob": 0.25},
                                ]
                            }
                        ]
                    }
                }
            ]
        }
        got = prompts.parse_post_sampling(resp)
        self.assertAlmostEqual(math.exp(got["A"]), 0.75)
        with self.assertRaises(ValueError):
            prompts.parse_post_sampling({"choices": [{}]})

    def test_systemone_request_and_answer(self) -> None:
        opts = prompts.build_options("x", "bool", ["yes", "no"], "shuffle")
        q = prompts.systemone_question("Is it raining?", opts)
        self.assertEqual(q["type"], "choice")
        self.assertEqual(list(q["criteria"]), ["no", "yes"])  # option order is kept
        body = prompts.build_systemone([b"jpeg"], {"x": q})
        self.assertTrue(body["images"][0].startswith("data:image/jpeg;base64,"))
        self.assertEqual(body["state"], prompts.STATE)
        tokens = prompts.parse_systemone({"probabilities": {"no": 0.2, "yes": 0.8}}, opts)
        self.assertAlmostEqual(math.exp(tokens["B"]), 0.8)  # letter B is "yes" here
        self.assertAlmostEqual(math.exp(tokens["A"]), 0.2)


class RunnerTest(unittest.TestCase):
    def test_frame_name(self) -> None:
        video = {"scenario": "robot", "clip_id": "rb1", "media_kind": "video", "t_ms": 500}
        frames = {"scenario": "wildlife", "clip_id": "wl1", "media_kind": "frames", "frame": 2}
        self.assertEqual(runner.frame_name(video), "robot_rb1_t500.jpg")
        self.assertEqual(runner.frame_name(frames), "wildlife_wl1_f002.jpg")

    def _label(self, i: str, t: int, kind: str = "bool") -> dict[str, object]:
        return {
            "id": i,
            "scenario": "robot",
            "clip_id": "rb1",
            "media_kind": "video",
            "t_ms": t,
            "ask": {"kind": kind, "question": "?", "options": ["yes", "no"]},
            "truth": "yes",
        }

    def test_jobs_group_by_frame(self) -> None:
        labels = [self._label("a", 1), self._label("b", 2), self._label("c", 1)]
        order = [(lb["id"], c) for lb, c in runner.jobs(labels, ["base", "abstain"])]
        self.assertEqual(
            order,
            [
                ("a", "base"),
                ("a", "abstain"),
                ("c", "base"),
                ("c", "abstain"),
                ("b", "base"),
                ("b", "abstain"),
            ],
        )

    def test_load_labels_skips_other_kinds_and_done_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            lines = [self._label("a", 1), self._label("b", 1, "other")]
            (d / "robot.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n")
            got = runner.load_labels(d)
            self.assertEqual([x["id"] for x in got], ["a"])
            out = d / "r.jsonl"
            out.write_text(json.dumps({"id": "a", "cond": "base"}) + "\n")
            self.assertEqual(runner.done_keys(out), {("a", "base")})
            self.assertEqual(runner.done_keys(d / "missing.jsonl"), set())

    def test_pair_settings(self) -> None:
        lb = self._label("a", 5000)
        lb["scenario"] = "security"
        self.assertEqual(runner.prev_frame_name(lb, 1000), "security_rb1_t5000_prev1000.jpg")
        on = runner.Settings(pair_ms=1000)
        self.assertTrue(on.pair_applies(lb))
        self.assertFalse(runner.Settings().pair_applies(lb))
        lb_choice = {**lb, "ask": {"kind": "choice", "question": "?", "options": ["a", "b"]}}
        self.assertFalse(on.pair_applies(lb_choice))
        with self.assertRaises(ValueError):
            runner.Settings(route="other")

    def test_profiles(self) -> None:
        import argparse

        args = argparse.Namespace(profile="lfm3", extra=None, route=None)
        runner.apply_profile(args)
        self.assertEqual(args.route, "logit-bias")
        self.assertEqual(
            json.loads(args.extra), {"chat_template_kwargs": {"enable_thinking": False}}
        )
        args = argparse.Namespace(profile="systemone", extra=None, route=None)
        runner.apply_profile(args)
        self.assertEqual(args.route, "systemone")
        self.assertIsNone(args.extra)
        args = argparse.Namespace(profile=None, extra='{"x": 1}', route=None)
        runner.apply_profile(args)
        self.assertEqual((args.route, args.extra), ("logprobs", '{"x": 1}'))


if __name__ == "__main__":
    unittest.main()
