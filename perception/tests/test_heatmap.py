from __future__ import annotations

import base64
import io
import zlib

import numpy as np
import pytest
import torch
import torch.nn.functional as F
from PIL import Image

from openspan03_perception.heatmap import (
    DEFAULT_NEGATIVES,
    PROFILES,
    InvalidImage,
    decode_grid,
    decode_vector,
    encode_grid,
    encode_vector,
    filter_negatives,
    jpeg_to_pixels,
    normalise_phrase,
    profile_for,
    prompts_for,
    target_grid,
)
from tests.conftest import make_jpeg


def test_grid_codec_round_trip():
    rng = np.random.default_rng(0)
    grid = rng.random((32, 32)).astype(np.float32)
    out = decode_grid(encode_grid(grid), 32, 32)
    assert out.dtype == np.uint8
    assert out.shape == (32, 32)
    assert np.abs(out.astype(np.float32) / 255 - grid).max() <= 0.5 / 255 + 1e-6


def test_grid_codec_is_uint8_zlib_base64_row_major():
    grid = np.zeros((2, 3), dtype=np.float32)
    grid[0, 2] = 1.0
    grid[1, 0] = 0.5
    raw = zlib.decompress(base64.b64decode(encode_grid(grid)))
    assert list(raw) == [0, 0, 255, 128, 0, 0]


def test_grid_codec_clips_and_checks_size():
    out = decode_grid(encode_grid(np.array([[-1.0, 2.0]])), 2, 1)
    assert out.tolist() == [[0, 255]]
    with pytest.raises(ValueError, match="expected"):
        decode_grid(encode_grid(np.zeros((2, 2))), 3, 3)


def test_zero_grid_compresses_small():
    assert len(encode_grid(np.zeros((32, 32)))) < 40


def test_vector_codec_round_trip():
    vec = np.linspace(-1, 1, 768).astype(np.float32)
    out = decode_vector(encode_vector(vec))
    assert out.dtype == np.dtype("<f4")
    assert np.array_equal(out, vec)


def test_filter_negatives_drops_shared_words_and_duplicates():
    assert "table" not in filter_negatives(DEFAULT_NEGATIVES, "dining table")
    assert "tree" not in filter_negatives(DEFAULT_NEGATIVES, "Tree  ")
    assert filter_negatives(DEFAULT_NEGATIVES, "person") == list(DEFAULT_NEGATIVES)
    assert filter_negatives(["Wall", "wall", " "], "dog") == ["wall"]


def test_normalise_phrase():
    assert normalise_phrase("  A  Red\tCar ") == "a red car"


def test_prompts_ensemble_has_nine_templates():
    assert len(prompts_for("dog", "ensemble")) == 9
    assert prompts_for("dog", "plain") == ["dog"]


def test_profiles():
    assert PROFILES["google/tipsv2-b14"].dark_threshold == 0.99
    assert PROFILES["google/tipsv2-l14"].dark_threshold == 0.94
    assert profile_for("someone/else").dark_threshold == 0.99


def _unit(t: torch.Tensor) -> torch.Tensor:
    return F.normalize(t, dim=-1)


def test_target_grid_is_softmax_against_negatives():
    gen = torch.Generator().manual_seed(1)
    patches = _unit(torch.randn(16, 8, generator=gen))
    target = _unit(torch.randn(8, generator=gen))
    negs = _unit(torch.randn(3, 8, generator=gen))
    out = target_grid(patches, target, negs, temperature=0.1, grid=4, dark_threshold=0.0)
    logits = torch.cat([patches @ target[:, None], patches @ negs.t()], dim=1) / 0.1
    expected = logits.softmax(dim=1)[:, 0].reshape(4, 4).numpy()
    assert np.allclose(out.grid, expected, atol=1e-6)
    assert out.raw_max == pytest.approx(float(expected.max()))
    assert not out.dark
    assert out.dark_threshold == 0.0


def test_target_grid_dark_rule_zeroes_the_grid():
    gen = torch.Generator().manual_seed(2)
    patches = _unit(torch.randn(16, 8, generator=gen))
    target = _unit(torch.randn(8, generator=gen))
    negs = _unit(torch.randn(3, 8, generator=gen))
    lit = target_grid(patches, target, negs, temperature=0.1, grid=4, dark_threshold=0.0)
    dark = target_grid(patches, target, negs, temperature=0.1, grid=4, dark_threshold=lit.raw_max + 1e-3)
    assert dark.dark
    assert not dark.grid.any()
    assert dark.raw_max == pytest.approx(lit.raw_max)


def test_target_grid_without_negatives_is_min_max_cosine():
    patches = _unit(torch.tensor([[1.0, 0.0], [0.0, 1.0], [1.0, 1.0], [-1.0, 0.0]]))
    target = torch.tensor([1.0, 0.0])
    out = target_grid(patches, target, torch.zeros(0, 2), temperature=0.1, grid=2, dark_threshold=0.99)
    assert out.grid.max() == pytest.approx(1.0)
    assert out.grid.min() == pytest.approx(0.0)
    assert out.raw_max == pytest.approx(1.0)
    assert out.dark is False
    assert out.dark_threshold is None


def test_jpeg_to_pixels_shape_and_range():
    px = jpeg_to_pixels(make_jpeg(3), 448)
    assert px.shape == (1, 3, 448, 448)
    assert px.dtype == torch.float32
    assert float(px.min()) >= 0.0
    assert float(px.max()) <= 1.0


@pytest.mark.parametrize(
    "data",
    [b"", b"hello", b"\xff\xd8\xff\xe0garbage-after-signature"],
)
def test_jpeg_to_pixels_rejects_garbage(data):
    with pytest.raises(InvalidImage):
        jpeg_to_pixels(data, 448)


def test_jpeg_to_pixels_rejects_png():
    buf = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buf, "PNG")
    with pytest.raises(InvalidImage, match="JPEG"):
        jpeg_to_pixels(buf.getvalue(), 448)


def test_jpeg_to_pixels_rejects_huge_images():
    buf = io.BytesIO()
    Image.new("L", (8200, 8), 0).save(buf, "JPEG")
    with pytest.raises(InvalidImage, match="each side"):
        jpeg_to_pixels(buf.getvalue(), 448)
