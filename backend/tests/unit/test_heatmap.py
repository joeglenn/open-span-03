import numpy as np
import pytest

from openspan03.domain.heatmap import (
    GridBox,
    decode_grid,
    display_grid,
    encode_grid,
    grid_boxes,
    iou,
    merge_boxes,
)


def blob_grid(*centres: tuple[int, int], size: int = 32, radius: int = 3, peak: float = 0.98) -> np.ndarray:
    grid = np.full((size, size), 0.02, np.float32)
    y, x = np.mgrid[0:size, 0:size]
    for cy, cx in centres:
        grid = np.maximum(grid, peak * np.exp(-((x - cx) ** 2 + (y - cy) ** 2) / (2.0 * radius**2)))
    out: np.ndarray = grid.astype(np.float32)
    return out


def test_dark_frame_stays_dark() -> None:
    # A frame without the target: everything below the model's dark_below threshold.
    grid = np.random.default_rng(0).uniform(0.0, 0.9, (32, 32)).astype(np.float32)
    shown = display_grid(grid, dark_below=0.94)
    assert shown.shape == (32, 32)
    assert not shown.any()


def test_lit_frame_is_the_probability_grid() -> None:
    grid = blob_grid((10, 10))
    shown = display_grid(grid, dark_below=0.94)
    assert np.allclose(shown, grid)


def test_floor_scales_values_above_it() -> None:
    grid = np.array([[0.1, 0.5], [0.75, 1.0]], np.float32)
    shown = display_grid(grid, dark_below=0.9, floor=0.5)
    assert np.allclose(shown, [[0.0, 0.0], [0.5, 1.0]])


def test_not_min_max() -> None:
    # Min-max would stretch a uniform low grid to full brightness; this rule keeps it dark,
    # and a lit grid keeps its absolute values (a weak spot does not become white).
    low = np.full((4, 4), 0.3, np.float32)
    low[0, 0] = 0.31
    assert not display_grid(low, dark_below=0.5).any()
    lit = np.full((4, 4), 0.6, np.float32)
    lit[1, 1] = 0.95
    assert display_grid(lit, dark_below=0.9)[0, 0] == pytest.approx(0.6)


def test_display_grid_validates() -> None:
    with pytest.raises(ValueError, match="2-D"):
        display_grid(np.zeros(4, np.float32), dark_below=0.5)
    with pytest.raises(ValueError, match="floor"):
        display_grid(np.zeros((2, 2), np.float32), dark_below=0.5, floor=1.0)


def test_one_blob_one_box() -> None:
    boxes = grid_boxes(blob_grid((8, 20)), threshold=0.5)
    assert len(boxes) == 1
    box = boxes[0]
    x0, y0, x1, y1 = box.box
    assert x0 < 20 / 32 < x1
    assert y0 < 8 / 32 < y1
    assert 0.0 <= x0 < x1 <= 1.0
    assert 0.0 <= y0 < y1 <= 1.0
    assert box.score == pytest.approx(0.98, abs=1e-3)


def test_two_blobs_two_boxes_sorted_by_score() -> None:
    grid = np.maximum(blob_grid((6, 6), peak=0.7), blob_grid((24, 24), peak=0.95))
    boxes = grid_boxes(grid, threshold=0.5)
    assert len(boxes) == 2
    assert boxes[0].score > boxes[1].score
    assert boxes[0].box[0] > 0.5  # the stronger blob is bottom right
    assert grid_boxes(grid, threshold=0.5, max_boxes=1) == boxes[:1]


def test_empty_grid_no_box() -> None:
    assert grid_boxes(np.zeros((32, 32), np.float32), threshold=0.5) == []


def test_min_area_drops_specks() -> None:
    grid = np.zeros((32, 32), np.float32)
    grid[3, 3] = 0.9
    grid[10:16, 10:16] = 0.8
    boxes = grid_boxes(grid, threshold=0.5, min_area=4)
    assert len(boxes) == 1
    assert boxes[0].box == pytest.approx((10 / 32, 10 / 32, 16 / 32, 16 / 32))
    assert boxes[0].area == 36


def test_diagonal_cells_join() -> None:
    grid = np.zeros((8, 8), np.float32)
    grid[2, 2] = grid[3, 3] = 0.9
    assert len(grid_boxes(grid, threshold=0.5)) == 1


def test_codec_round_trip() -> None:
    grid = blob_grid((5, 9), (20, 27))
    data = encode_grid(grid)
    assert isinstance(data, str)
    back = decode_grid(data)
    assert back.shape == grid.shape
    assert np.max(np.abs(back - grid)) <= 0.5 / 255 + 1e-6
    assert decode_grid(encode_grid(np.zeros((3, 5), np.float32))).shape == (3, 5)


def test_codec_size() -> None:
    # A realistic grid (smooth blobs plus a little noise) fits in about 1 KB.
    rng = np.random.default_rng(1)
    grid = np.clip(blob_grid((8, 8), (20, 25)) + rng.normal(0, 0.01, (32, 32)), 0, 1)
    assert len(encode_grid(grid)) <= 1100


def test_codec_rejects_garbage() -> None:
    with pytest.raises(ValueError, match="grid"):
        decode_grid("not base64!")
    with pytest.raises(ValueError, match="grid"):
        decode_grid(encode_grid(np.zeros((2, 2), np.float32))[:-4] + "AAAA")
    with pytest.raises(ValueError, match="2-D"):
        encode_grid(np.zeros(4, np.float32))


def test_iou() -> None:
    assert iou((0, 0, 1, 1), (0, 0, 1, 1)) == 1.0
    assert iou((0, 0, 0.5, 0.5), (0.5, 0.5, 1, 1)) == 0.0
    assert iou((0, 0, 0.5, 1), (0.25, 0, 0.75, 1)) == pytest.approx(1 / 3)
    assert iou((0.2, 0.2, 0.2, 0.2), (0.2, 0.2, 0.2, 0.2)) == 0.0


def test_merge_boxes_by_iou() -> None:
    a = GridBox(box=(0.1, 0.1, 0.5, 0.5), score=0.9, area=10)
    b = GridBox(box=(0.15, 0.1, 0.55, 0.5), score=0.7, area=10)
    c = GridBox(box=(0.7, 0.7, 0.9, 0.9), score=0.8, area=4)
    merged = merge_boxes([b, c, a], iou_threshold=0.5)
    assert len(merged) == 2
    assert merged[0].box == pytest.approx((0.1, 0.1, 0.55, 0.5))
    assert merged[0].score == 0.9
    assert merged[0].area == 20
    assert merged[1] == c
    assert merge_boxes([], iou_threshold=0.5) == []
