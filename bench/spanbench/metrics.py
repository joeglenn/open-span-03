"""Accuracy and calibration metrics for spanbench (stdlib only, pure functions)."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Hashable, Sequence

ECE_BINS = 10


def accuracy(truths: Sequence[str], preds: Sequence[str]) -> float:
    _same_length(truths, preds)
    if not truths:
        return float("nan")
    return sum(t == p for t, p in zip(truths, preds, strict=True)) / len(truths)


def confusion(truths: Sequence[str], preds: Sequence[str]) -> dict[str, dict[str, int]]:
    """counts[truth][pred]."""
    _same_length(truths, preds)
    out: dict[str, dict[str, int]] = {}
    for t, p in zip(truths, preds, strict=True):
        row = out.setdefault(t, {})
        row[p] = row.get(p, 0) + 1
    return out


def per_class_f1(truths: Sequence[str], preds: Sequence[str]) -> dict[str, float]:
    """F1 per class, over every class that occurs in truths or preds."""
    _same_length(truths, preds)
    classes = sorted(set(truths) | set(preds))
    out: dict[str, float] = {}
    for c in classes:
        tp = sum(t == c and p == c for t, p in zip(truths, preds, strict=True))
        fp = sum(t != c and p == c for t, p in zip(truths, preds, strict=True))
        fn = sum(t == c and p != c for t, p in zip(truths, preds, strict=True))
        denom = 2 * tp + fp + fn
        out[c] = 2 * tp / denom if denom else 0.0
    return out


def macro_f1(truths: Sequence[str], preds: Sequence[str]) -> float:
    """Unweighted mean of per-class F1 over classes seen in truths or preds."""
    f1 = per_class_f1(truths, preds)
    return sum(f1.values()) / len(f1) if f1 else float("nan")


def rate(values: Sequence[str], target: str) -> float:
    """Share of values equal to target (e.g. the abstention rate)."""
    return sum(v == target for v in values) / len(values) if values else float("nan")


def expected_calibration_error(
    confidences: Sequence[float], corrects: Sequence[bool], bins: int = ECE_BINS
) -> float:
    """ECE with equal-width confidence bins: sum over bins of n_b/n * |acc_b - conf_b|.

    Confidence 1.0 falls in the last bin; 0.0 in the first.
    """
    _same_length(confidences, corrects)
    if bins < 1:
        raise ValueError("bins must be >= 1")
    n = len(confidences)
    if n == 0:
        return float("nan")
    sums_conf = [0.0] * bins
    sums_acc = [0.0] * bins
    counts = [0] * bins
    for c, ok in zip(confidences, corrects, strict=True):
        if not 0.0 <= c <= 1.0:
            raise ValueError(f"confidence out of range: {c}")
        b = min(bins - 1, int(c * bins))
        sums_conf[b] += c
        sums_acc[b] += 1.0 if ok else 0.0
        counts[b] += 1
    return sum(abs(sums_acc[b] - sums_conf[b]) / n for b in range(bins) if counts[b])


def softmax_at(log_probs: Sequence[float], temperature: float) -> list[float]:
    """Re-scale a log-probability row by 1/temperature and renormalise.

    Equal to readout_from_logprobs(..., temperature) for rows that came from it at T=1,
    because a softmax is unchanged by a constant shift.
    """
    if temperature <= 0:
        raise ValueError("temperature must be > 0")
    scaled = [lp / temperature for lp in log_probs]
    peak = max(scaled)
    exps = [math.exp(v - peak) for v in scaled]
    total = sum(exps)
    return [e / total for e in exps]


def log_row(probs: Sequence[float], floor: float = 1e-300) -> list[float]:
    return [math.log(max(p, floor)) for p in probs]


def mean_nll(
    rows: Sequence[Sequence[float]], truth_idx: Sequence[int], temperature: float
) -> float:
    """Mean negative log-likelihood of the true option, rows are log-probabilities."""
    _same_length(rows, truth_idx)
    if not rows:
        return float("nan")
    total = 0.0
    for row, t in zip(rows, truth_idx, strict=True):
        total -= math.log(max(softmax_at(row, temperature)[t], 1e-300))
    return total / len(rows)


def temperature_grid(lo: float = 0.05, hi: float = 100.0, steps: int = 331) -> list[float]:
    a, b = math.log(lo), math.log(hi)
    return [math.exp(a + (b - a) * i / (steps - 1)) for i in range(steps)]


def fit_temperature(
    rows: Sequence[Sequence[float]], truth_idx: Sequence[int], grid: Sequence[float] | None = None
) -> float:
    """Temperature that minimises the NLL of the true option (grid search, log spacing).

    Ties go to the value closest to 1. Returns 1.0 for an empty set.
    """
    if not rows:
        return 1.0
    candidates = list(grid) if grid is not None else temperature_grid()
    best_t, best = 1.0, mean_nll(rows, truth_idx, 1.0)
    for t in candidates:
        v = mean_nll(rows, truth_idx, t)
        if v < best - 1e-12 or (
            abs(v - best) <= 1e-12 and abs(math.log(t)) < abs(math.log(best_t))
        ):
            best_t, best = t, v
    return best_t


def quantiles(values: Sequence[float], qs: Sequence[float]) -> list[float]:
    """Nearest-rank-with-interpolation quantiles (same as statistics 'inclusive')."""
    if not values:
        return [float("nan")] * len(qs)
    s = sorted(values)
    out = []
    for q in qs:
        if not 0.0 <= q <= 1.0:
            raise ValueError("quantile out of range")
        pos = q * (len(s) - 1)
        lo = math.floor(pos)
        hi = min(lo + 1, len(s) - 1)
        out.append(s[lo] + (s[hi] - s[lo]) * (pos - lo))
    return out


def flip_rate(first: Sequence[Hashable], second: Sequence[Hashable]) -> float:
    """Share of items whose answer key differs between two option orders."""
    _same_length(first, second)
    if not first:
        return float("nan")
    return sum(a != b for a, b in zip(first, second, strict=True)) / len(first)


def position_pick_excess(
    pred_pos: Sequence[int], truth_pos: Sequence[int], position: int = 0
) -> float:
    """How much more often the model picks `position` than the truth sits there.

    Positive: the model favours that letter regardless of content (letter-position bias).
    """
    _same_length(pred_pos, truth_pos)
    if not pred_pos:
        return float("nan")
    n = len(pred_pos)
    return sum(p == position for p in pred_pos) / n - sum(t == position for t in truth_pos) / n


def pick_histogram(positions: Sequence[int]) -> dict[int, int]:
    return dict(sorted(Counter(positions).items()))


def mcnemar_p(only_a: int, only_b: int) -> float:
    """Two-sided exact McNemar p-value from the discordant pair counts (binomial, p = 0.5)."""
    n = only_a + only_b
    if n == 0:
        return 1.0
    k = min(only_a, only_b)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2.0**n
    return min(1.0, 2.0 * tail)


def wilson_interval(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95 % Wilson score interval of a proportion."""
    if n == 0:
        return (float("nan"), float("nan"))
    p = successes / n
    denom = 1.0 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def _same_length(a: Sequence[object], b: Sequence[object]) -> None:
    if len(a) != len(b):
        raise ValueError(f"length mismatch: {len(a)} != {len(b)}")
