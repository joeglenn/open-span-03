"""OWLv2 open-vocabulary detector (default). Needs only torch, torchvision and transformers.

Measured in Phase 0 round 2 (docs/benchmarks/phase0-perception-round2.md):
google/owlv2-base-patch16-ensemble at 960 px, bfloat16 autocast: small-object point hit
0.73, box IoU >= 0.5 0.69, p50 82 ms on the inference GPU (shared, upper bound); float32
gives the same quality at about 7x the time. Prompt: ``a photo of a {phrase}``.

The weights are loaded from a pinned local snapshot (checked against ``pins.json``,
see encoder.read_snapshot) with network access off. The text side is split from the
image side so that phrase embeddings are cached (LRU) and one image forward serves
every phrase of a frame: image tower once per frame, then the class head per phrase set.

OWLv2's processor pads the frame to a square at the bottom and right before resizing,
so a box in the model's [0, 1] space maps to the frame by ``* side / width`` (x) and
``* side / height`` (y), ``side = max(width, height)``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import Any

import numpy as np
import torch

from openspan03_perception.detector import DetectorInfo, PreparedFrame, RawDetections
from openspan03_perception.encoder import Snapshot, offline_environment
from openspan03_perception.heatmap import decode_rgb
from openspan03_perception.service import LRU

LOG = logging.getLogger("openspan03_perception.detectors.owlv2")

PROMPT = "a photo of a {}"
LICENCE = "Apache-2.0 (weights and code)"
BOX_THRESHOLD = 0.1  # phase 0: negatives with a box 4 %, positives kept 95 %
COUNT_THRESHOLD = 0.35  # phase 0: best count threshold on half A of the count set
# The processor pads to a square of the longer side in floating point: 8192 px would take about 10 GB.
MAX_PADDED_SIDE = 1920  # twice the model's input, and Full HD unchanged
TEXT_MAX_LENGTH = 16  # the OWLv2 processor pads every query to 16 tokens

# (input_ids, attention_mask) for a list of prompts
Tokenizer = Callable[[list[str]], tuple[torch.Tensor, torch.Tensor]]


def default_info(snapshot: Snapshot, device: str, dtype: str, input_size: int = 960) -> DetectorInfo:
    return DetectorInfo(
        id="owlv2",
        model_id=snapshot.repo,
        revision=snapshot.revision,
        device=device,
        dtype=dtype,
        input_size=input_size,
        box_threshold=BOX_THRESHOLD,
        count_threshold=COUNT_THRESHOLD,
        licence=LICENCE,
    )


class Owlv2Preparer:
    """JPEG -> padded, resized, normalised pixels (CPU pool; needs no weights)."""

    def __init__(self, image_processor: Any) -> None:
        self.processor = image_processor

    @classmethod
    def load(cls, snapshot: Snapshot) -> Owlv2Preparer:
        offline_environment()
        from transformers import Owlv2ImageProcessor  # noqa: PLC0415

        return cls(Owlv2ImageProcessor.from_pretrained(str(snapshot.path), local_files_only=True))

    def __call__(self, jpeg: bytes) -> PreparedFrame:
        return self.prepare_image(decode_rgb(jpeg))

    def prepare_image(self, img: Any) -> PreparedFrame:
        w, h = img.size
        img.thumbnail((MAX_PADDED_SIDE, MAX_PADDED_SIDE))  # smaller pictures stay as they are
        pixels = self.processor(images=img, return_tensors="pt")["pixel_values"]
        return PreparedFrame(width=w, height=h, data=pixels)


class Owlv2Detector:
    def __init__(
        self,
        model: Any,
        tokenizer: Tokenizer,
        *,
        device: torch.device,
        dtype: torch.dtype = torch.float32,
        text_cache_size: int = 1024,
        prompt: str = PROMPT,
        min_score: float = 0.01,
    ) -> None:
        model.eval()
        self.model: Any = model.to(device)
        self.tokenizer = tokenizer
        self.device = device
        self.dtype = dtype
        self.prompt = prompt
        self.min_score = min_score  # candidates under this for every phrase are dropped early
        self.text_cache: LRU[str, Any] = LRU(text_cache_size)

    @classmethod
    def load(
        cls, snapshot: Snapshot, device: torch.device, dtype: torch.dtype, *, text_cache_size: int = 1024
    ) -> Owlv2Detector:
        offline_environment()
        from transformers import AutoTokenizer, Owlv2ForObjectDetection  # noqa: PLC0415

        torch.backends.cudnn.enabled = False  # no MIOpen/cuDNN kernel compilation
        path = str(snapshot.path)
        model = Owlv2ForObjectDetection.from_pretrained(path, dtype=torch.float32, local_files_only=True)
        tok = AutoTokenizer.from_pretrained(path, local_files_only=True)

        def tokenize(prompts: list[str]) -> tuple[torch.Tensor, torch.Tensor]:
            enc = tok(
                prompts,
                padding="max_length",
                truncation=True,
                max_length=TEXT_MAX_LENGTH,
                return_tensors="pt",
            )
            return enc["input_ids"], enc["attention_mask"]

        return cls(model, tokenize, device=device, dtype=dtype, text_cache_size=text_cache_size)

    # --- model thread ----------------------------------------------------------------

    def _autocast(self) -> Any:
        if self.dtype == torch.float32:
            return torch.autocast(self.device.type, enabled=False)
        return torch.autocast(self.device.type, dtype=self.dtype)

    def _text(self, phrases: Sequence[str]) -> dict[str, torch.Tensor]:
        found: dict[str, torch.Tensor] = {}
        missing: list[str] = []
        for p in dict.fromkeys(phrases):
            vec = self.text_cache.get(p)
            if vec is None:
                missing.append(p)
            else:
                found[p] = vec
        if missing:
            ids, mask = self.tokenizer([self.prompt.format(p) for p in missing])
            with self._autocast():
                out = self.model.owlv2.get_text_features(
                    input_ids=ids.to(self.device), attention_mask=mask.to(self.device)
                )
            emb = getattr(out, "pooler_output", out).float()
            for i, p in enumerate(missing):
                vec = emb[i].detach()
                found[p] = vec
                self.text_cache.put(p, vec)
        return found

    @torch.no_grad()
    def detect(
        self, frames: Sequence[PreparedFrame], phrases: Sequence[Sequence[str]]
    ) -> list[RawDetections]:
        text = self._text([p for ps in phrases for p in ps])
        pixels = torch.cat([f.data for f in frames], dim=0).to(self.device, non_blocking=True)
        with self._autocast():
            feature_map, _ = self.model.image_embedder(pixel_values=pixels)
            b, gh, gw, d = feature_map.shape
            feats = feature_map.reshape(b, gh * gw, d)
            boxes = self.model.box_predictor(feats, feature_map)  # (B, N, 4) cx cy w h in [0, 1]
        out: list[RawDetections] = []
        for i, (frame, ps) in enumerate(zip(frames, phrases, strict=True)):
            boxes_i = boxes[i].float()
            xyxy = torch.stack(
                [
                    boxes_i[:, 0] - boxes_i[:, 2] / 2,
                    boxes_i[:, 1] - boxes_i[:, 3] / 2,
                    boxes_i[:, 0] + boxes_i[:, 2] / 2,
                    boxes_i[:, 1] + boxes_i[:, 3] / 2,
                ],
                dim=1,
            )
            side = float(max(frame.width, frame.height))
            scale = torch.tensor(
                [side / frame.width, side / frame.height, side / frame.width, side / frame.height],
                device=xyxy.device,
            )
            xyxy = (xyxy * scale).clamp(0.0, 1.0)
            if not ps:
                out.append(RawDetections(np.zeros((0, 4), np.float32), np.zeros((0, 0), np.float32)))
                continue
            queries = torch.stack([text[p] for p in ps]).to(self.device)[None]  # (1, Q, D)
            mask = torch.ones(1, len(ps), dtype=torch.bool, device=self.device)
            with self._autocast():
                logits, _ = self.model.class_predictor(feats[i : i + 1], queries, mask)
            scores = torch.sigmoid(logits[0].float()).t()  # (Q, N)
            keep = (scores.max(dim=0).values >= self.min_score).nonzero().flatten()
            out.append(
                RawDetections(
                    boxes=xyxy[keep].cpu().numpy().astype(np.float32),
                    scores=scores[:, keep].cpu().numpy().astype(np.float32),
                )
            )
        return out

    def close(self) -> None:
        self.model = None
        self.text_cache.clear()
