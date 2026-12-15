"""Unit tests for spanbench.metrics (stdlib unittest; pytest runs them too)."""

from __future__ import annotations

import math
import unittest

from spanbench import metrics


class AccuracyF1Test(unittest.TestCase):
    def test_accuracy(self) -> None:
        self.assertEqual(metrics.accuracy(["a", "b", "a", "b"], ["a", "b", "b", "b"]), 0.75)
        self.assertTrue(math.isnan(metrics.accuracy([], [])))

    def test_length_mismatch_raises(self) -> None:
        with self.assertRaises(ValueError):
            metrics.accuracy(["a"], [])

    def test_macro_f1_by_hand(self) -> None:
        truths = ["yes", "yes", "yes", "no"]
        preds = ["yes", "yes", "no", "no"]
        # yes: tp 2 fp 0 fn 1 -> 4/5; no: tp 1 fp 1 fn 0 -> 2/3
        self.assertAlmostEqual(metrics.macro_f1(truths, preds), (0.8 + 2 / 3) / 2)

    def test_macro_f1_counts_predicted_only_class(self) -> None:
        # "cat" never true but predicted once: F1 0 for it pulls the mean down.
        f1 = metrics.per_class_f1(["dog", "dog"], ["dog", "cat"])
        self.assertEqual(f1["cat"], 0.0)
        self.assertAlmostEqual(f1["dog"], 2 / 3)

    def test_confusion(self) -> None:
        cm = metrics.confusion(["a", "a", "b"], ["a", "b", "b"])
        self.assertEqual(cm, {"a": {"a": 1, "b": 1}, "b": {"b": 1}})

    def test_rate(self) -> None:
        self.assertEqual(metrics.rate(["abstain", "yes", "no", "abstain"], "abstain"), 0.5)


class CalibrationTest(unittest.TestCase):
    def test_ece_perfect_and_overconfident(self) -> None:
        self.assertEqual(metrics.expected_calibration_error([1.0, 1.0], [True, True]), 0.0)
        # all in the top bin, conf 0.95 acc 0.5
        self.assertAlmostEqual(
            metrics.expected_calibration_error([0.95] * 4, [True, False] * 2), 0.45
        )

    def test_ece_weights_bins_by_count(self) -> None:
        conf = [0.15, 0.15, 0.85, 0.85]
        ok = [False, False, True, True]
        # bin 1: |0 - 0.15| * 2/4, bin 8: |1 - 0.85| * 2/4
        self.assertAlmostEqual(metrics.expected_calibration_error(conf, ok), 0.15)

    def test_ece_rejects_out_of_range(self) -> None:
        with self.assertRaises(ValueError):
            metrics.expected_calibration_error([1.2], [True])

    def test_softmax_at_temperature(self) -> None:
        row = [math.log(0.8), math.log(0.2)]
        self.assertAlmostEqual(metrics.softmax_at(row, 1.0)[0], 0.8)
        hot = metrics.softmax_at(row, 1e6)
        self.assertAlmostEqual(hot[0], 0.5, places=4)
        sharp = metrics.softmax_at(row, 0.5)
        self.assertAlmostEqual(sharp[0], 0.64 / 0.68)

    def test_fit_temperature_flattens_an_overconfident_model(self) -> None:
        # 70 % right at confidence 0.99: the best temperature is > 1.
        right = [[math.log(0.99), math.log(0.01)]] * 7
        wrong = [[math.log(0.99), math.log(0.01)]] * 3
        t = metrics.fit_temperature(right + wrong, [0] * 7 + [1] * 3)
        self.assertGreater(t, 1.5)
        p = metrics.softmax_at(right[0], t)[0]
        self.assertAlmostEqual(p, 0.7, delta=0.02)

    def test_fit_temperature_empty_is_one(self) -> None:
        self.assertEqual(metrics.fit_temperature([], []), 1.0)

    def test_fit_temperature_lowers_nll(self) -> None:
        rows = [[math.log(0.6), math.log(0.4)]] * 9 + [[math.log(0.6), math.log(0.4)]]
        truth = [0] * 9 + [1]
        t = metrics.fit_temperature(rows, truth)
        self.assertLess(t, 1.0)
        self.assertLess(metrics.mean_nll(rows, truth, t), metrics.mean_nll(rows, truth, 1.0))


class DistributionAndBiasTest(unittest.TestCase):
    def test_quantiles(self) -> None:
        self.assertEqual(
            metrics.quantiles([1.0, 2.0, 3.0, 4.0, 5.0], [0.0, 0.5, 1.0]), [1.0, 3.0, 5.0]
        )
        self.assertEqual(metrics.quantiles([0.0, 1.0], [0.25]), [0.25])

    def test_flip_rate(self) -> None:
        self.assertEqual(metrics.flip_rate(["yes", "no", "no"], ["yes", "yes", "no"]), 1 / 3)

    def test_position_pick_excess(self) -> None:
        # always picks A while the truth is at A half the time
        self.assertEqual(metrics.position_pick_excess([0, 0, 0, 0], [0, 1, 0, 1]), 0.5)
        self.assertEqual(metrics.position_pick_excess([0, 1], [0, 1]), 0.0)

    def test_pick_histogram(self) -> None:
        self.assertEqual(metrics.pick_histogram([2, 0, 2]), {0: 1, 2: 2})

    def test_mcnemar_exact(self) -> None:
        self.assertEqual(metrics.mcnemar_p(0, 0), 1.0)
        self.assertEqual(metrics.mcnemar_p(3, 3), 1.0)
        # 0 vs 6 discordant pairs: 2 * 0.5**6
        self.assertAlmostEqual(metrics.mcnemar_p(0, 6), 2 / 64)
        self.assertAlmostEqual(metrics.mcnemar_p(6, 0), metrics.mcnemar_p(0, 6))

    def test_wilson_interval(self) -> None:
        lo, hi = metrics.wilson_interval(80, 100)
        self.assertAlmostEqual(lo, 0.711, places=3)
        self.assertAlmostEqual(hi, 0.867, places=3)
        self.assertTrue(all(map(math.isnan, metrics.wilson_interval(0, 0))))


if __name__ == "__main__":
    unittest.main()
