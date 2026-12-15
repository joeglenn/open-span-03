import math

import pytest

from openspan03.domain.readout import readout_from_logprobs


def test_softmax_is_restricted_to_listed_labels():
    r = readout_from_logprobs({"A": math.log(0.6), "B": math.log(0.2), "the": math.log(0.2)}, ["A", "B"])
    assert r.top == "A"
    assert r.probs["A"] == pytest.approx(0.75)
    assert r.covered_mass == pytest.approx(0.8)


def test_whitespace_variants_are_merged():
    r = readout_from_logprobs({" A": math.log(0.3), "A": math.log(0.3), "B": math.log(0.4)}, ["A", "B"])
    assert r.probs["A"] == pytest.approx(0.6)


def test_no_listed_label_gives_uniform_and_zero_mass():
    r = readout_from_logprobs({"x": -0.1}, ["A", "B", "C"])
    assert r.covered_mass == 0.0
    assert r.confidence == pytest.approx(1 / 3)


# Added to the reference tests: argument validation and calibration.


def test_empty_labels_are_rejected():
    with pytest.raises(ValueError, match="empty"):
        readout_from_logprobs({"A": 0.0}, [])


def test_duplicate_labels_are_rejected():
    with pytest.raises(ValueError, match="unique"):
        readout_from_logprobs({"A": 0.0}, ["A", "A"])


@pytest.mark.parametrize("temperature", [0.0, -1.0])
def test_non_positive_temperature_is_rejected(temperature: float):
    with pytest.raises(ValueError, match="temperature"):
        readout_from_logprobs({"A": 0.0}, ["A", "B"], temperature=temperature)


def test_temperature_above_one_flattens():
    logprobs = {"A": math.log(0.9), "B": math.log(0.1)}
    sharp = readout_from_logprobs(logprobs, ["A", "B"])
    flat = readout_from_logprobs(logprobs, ["A", "B"], temperature=2.0)
    assert flat.top == sharp.top == "A"
    assert 0.5 < flat.confidence < sharp.confidence
    assert sum(flat.probs.values()) == pytest.approx(1.0)


def test_covered_mass_is_capped_at_one():
    r = readout_from_logprobs({"A": 0.0, " A": 0.0}, ["A", "B"])
    assert r.covered_mass == 1.0
