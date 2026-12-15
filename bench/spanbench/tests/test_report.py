"""Unit tests for spanbench.report (needs openspan03.domain.readout on PYTHONPATH)."""

from __future__ import annotations

import math
import unittest
from typing import Any

from spanbench import report


def raw(
    run: str,
    i: str,
    truth: str,
    p_yes: float,
    cond: str = "base",
    scenario: str = "security",
    clip: str = "c1",
    keys: tuple[str, ...] = ("yes", "no"),
) -> dict[str, Any]:
    labels = ["A", "B", "C"][: len(keys)]
    probs = {"yes": p_yes, "no": 1.0 - p_yes, "abstain": 0.0}
    tokens = {lab: math.log(max(probs[k], 1e-9)) for lab, k in zip(labels, keys, strict=True)}
    return {
        "run": run,
        "id": i,
        "cond": cond,
        "scenario": scenario,
        "clip_id": clip,
        "kind": "bool",
        "frame": f"{i}.jpg",
        "truth": truth,
        "labels": labels,
        "keys": list(keys),
        "tokens": tokens,
    }


class ReportTest(unittest.TestCase):
    def test_row_reads_answer_by_key(self) -> None:
        r = report.to_row(raw("m@it64", "x", "no", 0.8, keys=("no", "yes")))
        # keys reversed: letter A = "no" (0.2), letter B = "yes" (0.8): the answer is "yes"
        self.assertEqual(r.pred, "yes")
        self.assertFalse(r.correct)
        self.assertEqual((r.model, r.setting), ("m", "it64"))
        self.assertAlmostEqual(r.confidence, 0.8)

    def test_gate_and_ranking(self) -> None:
        rows = []
        for n in range(10):
            ok = n < 9
            rows.append(report.to_row(raw("m", f"s{n}", "yes" if ok else "no", 0.9)))
            rows.append(report.to_row(raw("m", f"r{n}", "yes", 0.9, scenario="robot")))
        g = report.gate_values(rows, "m")
        self.assertAlmostEqual(g["security_bool"], 0.9)
        self.assertEqual(g["robot_bool"], 1.0)
        self.assertTrue(math.isnan(g["wildlife_species"]))
        self.assertFalse(report.gate_pass(g))
        rank = report.ranking(rows)
        self.assertEqual(rank[0]["run"], "m")
        self.assertAlmostEqual(rank[0]["accuracy_cell_mean"], 0.95)

    def test_abstain_rate_and_position_bias(self) -> None:
        letter_a = {"A": math.log(0.9), "B": math.log(0.1)}  # always answers the first letter
        rows = []
        for i, truth in (("a", "yes"), ("b", "no")):
            base = raw("m", i, truth, 0.0)
            shuf = raw("m", i, truth, 0.0, cond="shuffle", keys=("no", "yes"))
            base["tokens"] = shuf["tokens"] = letter_a
            rows += [report.to_row(base), report.to_row(shuf)]
        ab = raw("m", "a", "yes", 0.0, cond="abstain", keys=("yes", "no", "abstain"))
        ab["tokens"] = {"C": math.log(0.9), "A": math.log(0.1)}
        rows.append(report.to_row(ab))
        pos = report.position_bias(rows)[0]
        # the answer follows the letter, so every key flips when the order changes
        self.assertEqual(pos["answer_flip_rate"], 1.0)
        self.assertEqual(pos["accuracy_base"], 0.5)
        self.assertEqual(pos["kind"], "bool")
        # averaged over both orders the two letters tie: max() keeps the first key, "yes"
        self.assertEqual(pos["accuracy_both_orders"], 0.5)
        cell = report.cells(rows, {})[0]
        self.assertEqual(cell["abstain_rate"], 1.0)

    def test_calibration_and_paired(self) -> None:
        rows = [report.to_row(raw("a", f"x{n}", "yes", 0.9, clip=f"c{n}")) for n in range(8)] + [
            report.to_row(raw("b", f"x{n}", "yes" if n % 2 else "no", 0.9, clip=f"c{n}"))
            for n in range(8)
        ]
        temps = report.fit_temperatures(rows)
        cal = {c["run"]: c for c in report.calibration(rows, temps)}
        self.assertEqual(cal["a"]["n_fit"] + cal["a"]["n_eval"], 8)
        self.assertEqual(cal["a"]["accuracy_eval"], 1.0)
        pair = report.paired(rows, "a", "b")[0]
        self.assertEqual(pair["n"], 8)
        self.assertEqual(
            pair["both_right"] + pair["only_a"] + pair["only_b"] + pair["both_wrong"], 8
        )
        self.assertEqual(pair["only_b"], 0)

    def test_calibration_half_is_stable(self) -> None:
        self.assertIn(report.calibration_half("wl000"), (0, 1))
        self.assertEqual(report.calibration_half("wl000"), report.calibration_half("wl000"))

    def test_frame_subsets(self) -> None:
        def wl(i: str, frame: int, boxes: list[list[float]] | None = None) -> dict[str, Any]:
            lb: dict[str, Any] = {
                "id": i,
                "scenario": "wildlife",
                "clip_id": "wl1",
                "media_kind": "frames",
                "frame": frame,
                "ask": {"kind": "count", "question": "How many?", "options": []},
            }
            if boxes:
                lb["boxes"] = boxes
            return lb

        labels = [
            wl("night-small", 0, [[0.0, 0.0, 0.04, 0.04]]),
            wl("night-small-species", 0),  # same frame: inherits the box of the count label
            wl("day-big", 1, [[0.0, 0.0, 0.5, 0.5]]),
            {
                "id": "g",
                "scenario": "general",
                "clip_id": "g1",
                "media_kind": "video",
                "t_ms": 5,
                "ask": {"kind": "bool", "question": "Is there a person?", "options": []},
            },
        ]
        meta = {"wildlife_wl1_f000.jpg": {"sat": 0.1}, "wildlife_wl1_f001.jpg": {"sat": 20.0}}
        sub = report.frame_subsets(labels, meta)
        self.assertEqual(sub["wildlife_night"], {"night-small", "night-small-species"})
        self.assertEqual(sub["wildlife_small"], {"night-small", "night-small-species"})
        self.assertEqual(sub["general_people"], {"g"})

    def test_markdown_and_fmt(self) -> None:
        md = report.markdown([{"a": 0.5, "b": True, "c": math.nan}])
        self.assertIn("| 0.500 | yes | - |", md)

    def test_gate_table_with_exclusions(self) -> None:
        rows = [report.to_row(raw("m", f"s{n}", "yes" if n else "no", 0.9)) for n in range(5)]
        full = report.gate_table(rows)[0]
        self.assertEqual(full["security_bool_n"], 5)
        self.assertAlmostEqual(full["security_bool"], 0.8)
        self.assertLess(full["security_bool_ci_lo"], 0.8)
        self.assertFalse(full["gate_g0"])
        adj = report.gate_table(rows, frozenset({"s0"}))[0]
        self.assertEqual(adj["security_bool_n"], 4)
        self.assertEqual(adj["security_bool"], 1.0)

    def test_paired_cells_and_levers(self) -> None:
        rows = []
        for n in range(20):
            clip = f"c{n}"
            # run a right on even ids, run b right on all: b gains 10 labels, loses none
            rows.append(
                report.to_row(raw("a", f"x{n}", "yes", 0.9 if n % 2 == 0 else 0.1, clip=clip))
            )
            rows.append(report.to_row(raw("b", f"x{n}", "yes", 0.9, clip=clip)))
        pc = {p["cell"]: p for p in report.paired_cells(rows, "a", "b")}
        self.assertEqual(pc["all"]["only_b"], 10)
        self.assertEqual(pc["all"]["only_a"], 0)
        self.assertLess(pc["all"]["p_mcnemar"], 0.01)
        lev = report.lever_rows(rows, "a", "sys", "b")
        self.assertEqual(len(lev), 1)
        row = lev[0]
        self.assertEqual(row["cell"], "security_bool")
        self.assertEqual(row["fit_n"] + row["eval_n"], 20)
        self.assertTrue(row["kept_on_fit"])
        self.assertGreaterEqual(row["eval_delta"], 0.0)

    def test_both_orders_lever(self) -> None:
        rows = []
        for n in range(4):
            # listed order: wrong (p_yes 0.4); swapped order: strongly right -> average right
            rows.append(report.to_row(raw("a", f"x{n}", "yes", 0.4, clip=f"c{n}")))
            rows.append(report.to_row(raw("a", f"x{n}", "yes", 0.9, cond="shuffle", clip=f"c{n}")))
        lev = report.lever_rows(rows, "a", "both_orders")[0]
        self.assertEqual(lev["all_delta"], 1.0)

    def test_label_audit(self) -> None:
        rows = []
        for run in ("a", "b", "c"):
            rows.append(report.to_row(raw(run, "s1", "yes", 0.05)))  # all wrong, sure
            rows.append(report.to_row(raw(run, "s2", "yes", 0.4)))  # wrong, unsure
            rows.append(report.to_row(raw(run, "w1", "yes", 0.05, scenario="wildlife")))
        audit = report.label_audit(rows, ["a", "b", "c"], 0.8)
        self.assertEqual([a["id"] for a in audit], ["s1"])
        self.assertIn("no 0.95", audit[0]["answers"])

    def test_read_ids_keeps_only_label_wrong(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "v.csv"
            p.write_text("id,verdict\na,label wrong\nb,ambiguous\nc,model wrong\n")
            self.assertEqual(report.read_ids(p), frozenset({"a"}))
            q = Path(tmp) / "plain.csv"
            q.write_text("id\nx\ny\n")
            self.assertEqual(report.read_ids(q), frozenset({"x", "y"}))


if __name__ == "__main__":
    unittest.main()
