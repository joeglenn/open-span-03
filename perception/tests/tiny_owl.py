"""A tiny random-weight OWLv2 (the real transformers classes, small config) for CPU tests."""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Sequence
from typing import Any

import torch

from openspan03_perception.detector import DetectorInfo, PreparedFrame, RawDetections
from openspan03_perception.detectors.owlv2 import Owlv2Detector, Owlv2Preparer
from openspan03_perception.service import LRU

VOCAB = 99
IMAGE_SIZE = 64


def tiny_model() -> torch.nn.Module:
    from transformers import Owlv2Config, Owlv2ForObjectDetection

    torch.manual_seed(0)
    config = Owlv2Config(
        text_config={
            "vocab_size": VOCAB + 1,
            "hidden_size": 32,
            "intermediate_size": 37,
            "num_hidden_layers": 1,
            "num_attention_heads": 2,
            "max_position_embeddings": 16,
            "bos_token_id": VOCAB - 1,
            "eos_token_id": VOCAB,
            "pad_token_id": 0,
        },
        vision_config={
            "hidden_size": 32,
            "intermediate_size": 37,
            "num_hidden_layers": 1,
            "num_attention_heads": 2,
            "image_size": IMAGE_SIZE,
            "patch_size": 16,
        },
        projection_dim=32,
    )
    model: torch.nn.Module = Owlv2ForObjectDetection(config)
    # Random box heads saturate every box to the frame edge; a zero last layer gives
    # one patch-sized box per patch (the box bias alone), which is what tests need.
    head: torch.nn.Module = model.box_head  # type: ignore[assignment]
    last = [m for m in head.modules() if isinstance(m, torch.nn.Linear)][-1]
    torch.nn.init.zeros_(last.weight)
    torch.nn.init.zeros_(last.bias)
    return model.eval()


def hash_tokenizer(prompts: list[str]) -> tuple[torch.Tensor, torch.Tensor]:
    """Deterministic ids; the last token is the highest id (OWL pools at argmax = EOS)."""
    ids = torch.zeros(len(prompts), 16, dtype=torch.long)
    mask = torch.zeros(len(prompts), 16, dtype=torch.long)
    for i, p in enumerate(prompts):
        words = p.split()[:14]
        for j, w in enumerate(words):
            ids[i, j] = 1 + int(hashlib.sha256(w.encode()).hexdigest(), 16) % (VOCAB - 2)
        ids[i, len(words)] = VOCAB
        mask[i, : len(words) + 1] = 1
    return ids, mask


def tiny_preparer() -> Owlv2Preparer:
    from transformers import Owlv2ImageProcessor

    return Owlv2Preparer(Owlv2ImageProcessor(size={"height": IMAGE_SIZE, "width": IMAGE_SIZE}))


def tiny_detector(**kwargs: object) -> Owlv2Detector:
    return Owlv2Detector(tiny_model(), hash_tokenizer, device=torch.device("cpu"), **kwargs)  # type: ignore[arg-type]


INFO = DetectorInfo(
    id="owlv2",
    model_id="test/tiny-owlv2",
    revision="1" * 40,
    device="cpu",
    dtype="float32",
    input_size=IMAGE_SIZE,
    box_threshold=0.0,
    count_threshold=0.5,
    licence="Apache-2.0",
)


class CountingDetector:
    """Wraps the tiny OWLv2 and records each call and the thread it ran on."""

    built = 0

    def __init__(self, delay: float = 0.0) -> None:
        self.inner = tiny_detector(min_score=0.0)
        self.text_cache: LRU[str, Any] = self.inner.text_cache
        self.calls: list[tuple[int, list[list[str]]]] = []
        self.threads: list[str] = []
        self.delay = delay
        self.closed = False
        CountingDetector.built += 1

    def detect(
        self, frames: Sequence[PreparedFrame], phrases: Sequence[Sequence[str]]
    ) -> list[RawDetections]:
        self.calls.append((len(frames), [list(p) for p in phrases]))
        self.threads.append(threading.current_thread().name)
        if self.delay:
            import time

            time.sleep(self.delay)
        return self.inner.detect(frames, phrases)

    def close(self) -> None:
        self.closed = True
        self.inner.close()
