"""The frame-size choice of a stream (domain logic): the steps, the install default and the
operator's cap, and what the model server does with a frame of each size. Exact logic: no model."""

from __future__ import annotations

import pytest

from openspan03.domain.frame_side import (
    FRAME_SIDE_STEPS,
    exceeds_model_input,
    is_step,
    model_input,
    reference_frame,
    resolve_side,
    side_in_effect,
)


def test_the_steps_start_at_the_default_and_the_two_measured_sizes_are_steps() -> None:
    assert FRAME_SIDE_STEPS[0] == 448
    assert {448, 896} <= set(FRAME_SIDE_STEPS)
    assert list(FRAME_SIDE_STEPS) == sorted(FRAME_SIDE_STEPS)
    assert not is_step(500)
    assert is_step(672)


def test_no_choice_means_the_install_default() -> None:
    side = resolve_side(None, default=448, limit=1920)
    assert (side.side, side.requested, side.notes) == (448, None, ())


def test_a_choice_below_the_cap_is_taken_as_it_is() -> None:
    side = resolve_side(896, default=448, limit=1920)
    assert (side.side, side.requested, side.notes) == (896, 896, ())


def test_a_choice_above_the_cap_runs_at_the_cap_with_a_note() -> None:
    side = resolve_side(1920, default=448, limit=896)
    assert (side.side, side.requested, side.notes) == (896, 1920, ("capped_by_operator",))


def test_an_install_default_above_the_cap_is_capped_too() -> None:
    side = resolve_side(None, default=1280, limit=896)
    assert (side.side, side.notes) == (896, ("capped_by_operator",))


def test_a_choice_equal_to_the_cap_is_not_capped() -> None:
    assert resolve_side(896, default=448, limit=896).notes == ()


def test_a_camera_smaller_than_the_choice_is_reported_at_its_own_size() -> None:
    assert side_in_effect(896, (640, 480)) == 640
    assert side_in_effect(896, (480, 640)) == 640
    assert side_in_effect(448, (1920, 1080)) == 448
    assert side_in_effect(896, None) == 896


# What the model server makes of a frame. The 448 x 336 rows are the prompt-token counts read
# by hand from the two servers (docs/models.md: 280 and 554 for one real frame, no system text,
# no task): the image is 266 and 540 tokens, the rest is the chat template's own 14.
@pytest.mark.parametrize(("tokens", "expected"), [(256, (608, 448, 266)), (512, (864, 640, 540))])
def test_the_measured_prompt_tokens_of_a_448_by_336_frame(
    tokens: int, expected: tuple[int, int, int]
) -> None:
    assert model_input(448, 336, tokens) == expected
    assert expected[2] + 14 == {256: 280, 512: 554}[tokens]


@pytest.mark.parametrize("side", FRAME_SIDE_STEPS)
@pytest.mark.parametrize("tokens", [256, 512])
def test_a_frame_above_the_token_budget_is_scaled_down_to_fit_it(side: int, tokens: int) -> None:
    w, h = reference_frame(side)
    out_w, out_h, n = model_input(w, h, tokens)
    assert out_w % 32 == 0
    assert out_h % 32 == 0
    if w * h > tokens * 1024:  # more pixels than the budget: scaled down to fit
        assert n <= tokens


def test_at_256_tokens_a_frame_of_896_and_one_of_1920_reach_the_model_as_the_same_grid() -> None:
    small = model_input(*reference_frame(896), 256)
    big = model_input(*reference_frame(1920), 256)
    assert small == big  # the pixels above ~700 px are thrown away by the server
    assert model_input(*reference_frame(448), 256)[:2] == (704, 384)  # 448 px is enlarged


def test_the_note_says_more_than_half_the_pixels_are_lost() -> None:
    flags = {s: exceeds_model_input(*reference_frame(s), 256) for s in FRAME_SIDE_STEPS}
    assert flags == {448: False, 672: False, 896: False, 1280: True, 1920: True}
    flags = {s: exceeds_model_input(*reference_frame(s), 512) for s in FRAME_SIDE_STEPS}
    assert flags == {448: False, 672: False, 896: False, 1280: False, 1920: True}


def test_model_input_refuses_nonsense() -> None:
    with pytest.raises(ValueError, match="positive"):
        model_input(0, 10, 256)
