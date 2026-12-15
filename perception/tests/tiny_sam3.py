"""A tiny random-weight SAM 3 (the real transformers classes, small config) for CPU tests."""

from __future__ import annotations

import hashlib
from typing import Any

import torch

from openspan03_perception.detector import DetectorInfo
from openspan03_perception.detectors.sam3 import Sam3Detector, Sam3Preparer

VOCAB = 99
TEXT_LEN = 8
IMAGE_SIZE = 56  # 4 x 4 patches of 14 px: one 2 x 2 window per quadrant
QUERIES = 10


def tiny_config(image_size: int = IMAGE_SIZE) -> Any:
    from transformers import Sam3Config

    g = image_size // 14
    hidden = 32
    return Sam3Config(
        vision_config={
            "backbone_config": {
                "hidden_size": hidden,
                "intermediate_size": 37,
                "num_hidden_layers": 2,
                "num_attention_heads": 2,
                "image_size": image_size,
                "patch_size": 14,
                "window_size": 2,
                "global_attn_indexes": [1],
                "pretrain_image_size": 28,
            },
            "fpn_hidden_size": hidden,
            "backbone_feature_sizes": [[4 * g, 4 * g], [2 * g, 2 * g], [g, g]],
        },
        text_config={
            "vocab_size": VOCAB + 1,
            "hidden_size": hidden,
            "intermediate_size": 37,
            "projection_dim": hidden,
            "num_hidden_layers": 1,
            "num_attention_heads": 2,
            "max_position_embeddings": TEXT_LEN,
            "bos_token_id": VOCAB - 1,
            "eos_token_id": VOCAB,
            "pad_token_id": 0,
        },
        geometry_encoder_config={
            "hidden_size": hidden,
            "num_layers": 1,
            "num_attention_heads": 2,
            "intermediate_size": 37,
        },
        detr_encoder_config={
            "hidden_size": hidden,
            "num_layers": 1,
            "num_attention_heads": 2,
            "intermediate_size": 37,
        },
        detr_decoder_config={
            "hidden_size": hidden,
            "num_layers": 1,
            "num_attention_heads": 2,
            "intermediate_size": 37,
            "num_queries": QUERIES,
        },
        mask_decoder_config={"hidden_size": hidden, "num_attention_heads": 2},
    )


def tiny_model(image_size: int = IMAGE_SIZE) -> torch.nn.Module:
    from transformers import Sam3Model

    torch.manual_seed(0)
    model: torch.nn.Module = Sam3Model(tiny_config(image_size))
    return model.eval()


def hash_tokenizer(prompts: list[str]) -> tuple[torch.Tensor, torch.Tensor]:
    """Deterministic ids padded to TEXT_LEN (CLIP style: BOS, words, EOS)."""
    ids = torch.zeros(len(prompts), TEXT_LEN, dtype=torch.long)
    mask = torch.zeros(len(prompts), TEXT_LEN, dtype=torch.long)
    for i, p in enumerate(prompts):
        words = p.split()[: TEXT_LEN - 2]
        ids[i, 0] = VOCAB - 1
        for j, w in enumerate(words):
            ids[i, 1 + j] = 1 + int(hashlib.sha256(w.encode()).hexdigest(), 16) % (VOCAB - 3)
        ids[i, 1 + len(words)] = VOCAB
        mask[i, : len(words) + 2] = 1
    return ids, mask


def tiny_preparer(image_size: int = IMAGE_SIZE) -> Sam3Preparer:
    from transformers import Sam3ImageProcessor

    return Sam3Preparer(Sam3ImageProcessor(size={"height": image_size, "width": image_size}), image_size)


def tiny_detector(image_size: int = IMAGE_SIZE, **kwargs: Any) -> Sam3Detector:
    return Sam3Detector(tiny_model(image_size), hash_tokenizer, device=torch.device("cpu"), **kwargs)


INFO = DetectorInfo(
    id="sam3",
    model_id="test/tiny-sam3",
    revision="2" * 40,
    device="cpu",
    dtype="float32",
    input_size=IMAGE_SIZE,
    box_threshold=0.0,
    count_threshold=0.5,
    licence="SAM License",
    masks=True,
)
