"""Read an answer from the first-token probabilities of a decision request (plan 8.1)."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Readout:
    """Probability distribution over the option labels of one ask at one beat."""

    probs: Mapping[str, float]  # label -> probability, sums to 1.0
    top: str  # most probable label
    confidence: float  # probs[top]
    covered_mass: float  # share of the model's probability that fell on listed labels


def readout_from_logprobs(
    token_logprobs: Mapping[str, float],
    labels: Sequence[str],
    temperature: float = 1.0,
    floor_logprob: float = -30.0,
) -> Readout:
    """Softmax over the listed option labels only.

    token_logprobs holds the model's first-token candidates ({token_text: logprob}).
    Tokens are matched after stripping whitespace; several tokens for one label
    (" A" and "A") are summed. A label the model did not return gets floor_logprob.
    temperature > 1 flattens the distribution (calibration).
    """
    if not labels:
        raise ValueError("labels must not be empty")
    if len(set(labels)) != len(labels):
        raise ValueError("labels must be unique")
    if temperature <= 0:
        raise ValueError("temperature must be > 0")

    raw: dict[str, float] = {label: 0.0 for label in labels}
    for token, logprob in token_logprobs.items():
        key = token.strip()
        if key in raw:
            raw[key] += math.exp(logprob)
    covered = min(1.0, sum(raw.values()))

    scaled = {label: (math.log(p) if p > 0.0 else floor_logprob) / temperature for label, p in raw.items()}
    peak = max(scaled.values())
    exps = {label: math.exp(value - peak) for label, value in scaled.items()}
    total = sum(exps.values())
    probs = {label: value / total for label, value in exps.items()}
    top = max(probs, key=probs.__getitem__)
    return Readout(probs=probs, top=top, confidence=probs[top], covered_mass=covered)
