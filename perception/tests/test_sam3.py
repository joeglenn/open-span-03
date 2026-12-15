"""SAM 3 adapter (detectors/sam3.py) with a tiny random-weight model on the CPU."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest
import torch

from openspan03_perception.detectors.sam3 import (
    SUPPORTED_SIZES,
    cross_scores,
    resize_config,
)
from tests.conftest import make_jpeg
from tests.tiny_sam3 import IMAGE_SIZE, QUERIES, hash_tokenizer, tiny_config, tiny_detector, tiny_preparer

# --- exact logic ------------------------------------------------------------------------


def test_cross_scores_match_other_phrases_boxes_by_iou():
    # phrase 0 found boxes A, B; phrase 1 found A' (overlaps A) and C
    boxes = [
        np.array([[0.1, 0.1, 0.3, 0.3], [0.6, 0.6, 0.9, 0.9]], np.float32),
        np.array([[0.11, 0.1, 0.31, 0.3], [0.0, 0.7, 0.1, 0.8]], np.float32),
    ]
    scores = [np.array([0.9, 0.4], np.float32), np.array([0.7, 0.2], np.float32)]
    all_boxes, mat = cross_scores(boxes, scores, match_iou=0.7)
    assert all_boxes.shape == (4, 4)
    np.testing.assert_allclose(mat[0], [0.9, 0.4, 0.9, 0.0])  # phrase 0 on A' = its A score
    np.testing.assert_allclose(mat[1], [0.7, 0.0, 0.7, 0.2])  # phrase 1 on A = its A' score


def test_cross_scores_empty():
    all_boxes, mat = cross_scores([np.zeros((0, 4), np.float32)], [np.zeros(0, np.float32)], match_iou=0.7)
    assert all_boxes.shape == (0, 4)
    assert mat.shape == (1, 0)


def test_resize_config_sets_backbone_and_feature_sizes():
    cfg = resize_config(tiny_config(), 112)
    vc = cfg.vision_config
    assert vc.backbone_config.image_size == 112
    assert vc.backbone_feature_sizes == [[32, 32], [16, 16], [8, 8]]
    with pytest.raises(ValueError, match="multiple of 14"):
        resize_config(tiny_config(), 100)
    assert 1008 in SUPPORTED_SIZES
    assert all(s % 336 == 0 for s in SUPPORTED_SIZES)


# --- the adapter against the model's own forward ------------------------------------------


def _reference(det: Any, frame: Any, phrase: str) -> tuple[Any, Any, Any, Any]:
    ids, mask = hash_tokenizer([phrase])
    with torch.no_grad():
        out = det.model(pixel_values=frame.data, input_ids=ids, attention_mask=mask)
    scores = out.pred_logits.sigmoid() * out.presence_logits.sigmoid()
    return scores[0], out.pred_boxes[0], out.presence_logits.sigmoid()[0, 0], out.pred_masks[0]


def test_split_path_equals_the_model_forward_for_each_phrase():
    det = tiny_detector(min_score=0.0)
    frame = tiny_preparer()(make_jpeg(1, size=(120, 80)))
    assert tuple(frame.data.shape) == (1, 3, IMAGE_SIZE, IMAGE_SIZE)
    assert (frame.width, frame.height) == (120, 80)
    phrases = ["dog", "red car", "person"]
    heads = det.run_heads(frame.data, phrases, masks=True)
    for q, phrase in enumerate(phrases):
        ref_scores, ref_boxes, ref_presence, ref_masks = _reference(det, frame, phrase)
        torch.testing.assert_close(heads.scores[q], ref_scores, atol=1e-5, rtol=1e-4)
        torch.testing.assert_close(heads.boxes[q], ref_boxes, atol=1e-5, rtol=1e-4)
        torch.testing.assert_close(heads.presence[q], ref_presence, atol=1e-5, rtol=1e-4)
        assert heads.masks is not None
        torch.testing.assert_close(heads.masks[q], ref_masks, atol=1e-4, rtol=1e-3)
    no_masks = det.run_heads(frame.data, phrases, masks=False)
    assert no_masks.masks is None
    torch.testing.assert_close(no_masks.scores, heads.scores)


def test_detect_returns_per_phrase_scores_presence_and_frame_boxes():
    det = tiny_detector(min_score=0.0)
    prep = tiny_preparer()
    a, b = prep(make_jpeg(1)), prep(make_jpeg(2, size=(64, 128)))
    outs = det.detect([a, b], [["dog", "cat"], ["person"]])
    assert outs[0].scores.shape == (2, 2 * QUERIES)  # every query of both phrases kept at min 0
    assert outs[1].scores.shape == (1, QUERIES)
    for o in outs:
        assert np.all((o.boxes >= 0) & (o.boxes <= 1))
        assert np.all((o.scores >= 0) & (o.scores <= 1))
        assert o.presence is not None
        assert o.masks is None
    assert outs[0].presence is not None
    assert outs[0].presence.shape == (2,)
    # own block of phrase 0 = its sigmoid(logit) x presence (best first), as the model computes it
    ref_scores, _, ref_presence, _ = _reference(det, a, "dog")
    np.testing.assert_allclose(outs[0].scores[0, :QUERIES], np.sort(ref_scores.numpy())[::-1], atol=1e-5)
    assert outs[0].presence[0] == pytest.approx(float(ref_presence), abs=1e-5)
    # batching frames does not change a frame's result
    alone = det.detect([a], [["dog", "cat"]])[0]
    np.testing.assert_allclose(alone.scores, outs[0].scores, atol=1e-5)


def test_detect_min_score_drops_weak_candidates_and_masks_follow_boxes():
    det = tiny_detector(min_score=0.0)
    frame = tiny_preparer()(make_jpeg(4))
    full = det.detect([frame], [["dog"]], masks=True)[0]
    assert full.masks is not None
    assert full.masks.shape[0] == full.boxes.shape[0] == QUERIES
    assert full.masks.dtype == np.bool_
    cut = float(np.median(full.scores[0]))
    det.min_score = cut
    part = det.detect([frame], [["dog"]], masks=True)[0]
    assert part.boxes.shape[0] == int((full.scores[0] >= cut).sum())
    assert part.masks is not None
    assert part.masks.shape[0] == part.boxes.shape[0]


def test_text_cache_and_empty_phrase_list():
    det = tiny_detector()
    frame = tiny_preparer()(make_jpeg(3))
    det.detect([frame], [["dog", "cat"]])
    assert det.text_cache.stats()["misses"] == 2
    det.detect([frame], [["cat", "dog", "dog"]])
    assert det.text_cache.stats()["hits"] >= 2
    (out,) = det.detect([frame], [[]])
    assert out.boxes.shape == (0, 4)
    assert out.scores.shape == (0, 0)


def test_smaller_input_size_runs():
    det = tiny_detector(image_size=28)
    frame = tiny_preparer(28)(make_jpeg(5))
    (out,) = det.detect([frame], [["dog"]])
    assert out.scores.shape[0] == 1
