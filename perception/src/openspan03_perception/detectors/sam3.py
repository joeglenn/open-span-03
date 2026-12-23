"""SAM 3 (Meta, "Segment Anything with Concepts") as a second open-vocabulary detector.

Loaded through transformers' own ``Sam3Model`` from a pinned local snapshot of
``facebook/sam3`` (gated on Hugging Face: the user accepts Meta's terms there first),
with network access off. No custom kernels, no compiled extensions.

Measured in Phase 0 round 2 and the SAM 3 round (docs/benchmarks/): on COCO, the most
accurate instance model tried for small targets, absent targets and counts, but several
times slower than OWLv2 and about 6 GB of GPU memory in bfloat16, so the app uses it for
count asks at a slow cadence, to confirm a target before an alert, or as the only
detector when the user chooses so; OWLv2 stays the per-beat box source.

Cost structure, which this adapter is built around: the ViT image encoder (1008 px,
32 layers) is most of the time and runs ONCE per frame; each phrase then costs a text
embedding (cached per phrase, LRU) and one pass of the small DETR encoder/decoder. All
phrases of a frame go through the DETR part as one batch. The mask decoder runs only
when masks are asked for.

Boxes: SAM 3 resizes the frame to a square without padding, so its normalised boxes
are already fractions of the frame. Score of an instance = sigmoid(logit) x presence,
where presence is the model's own "is the concept in the image at all" probability
(reported per phrase). Each phrase finds its own boxes; a phrase's score on another
phrase's box is its best score on a box of its own with IoU >= ``match_iou`` (0 if
none), which is what the shared negative-phrase rule needs.

Input sizes: the ViT uses 24 x 24 windows of 14 px patches, so sizes that are multiples
of 336 px (1008, 672, 336) avoid padded windows; any multiple of 14 runs. A smaller size
rebuilds the rotary tables for that size (weights unchanged).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt
import torch

from openspan03_perception.detector import DetectorInfo, PreparedFrame, RawDetections, iou_matrix
from openspan03_perception.encoder import Snapshot, offline_environment
from openspan03_perception.heatmap import decode_rgb
from openspan03_perception.service import LRU

LOG = logging.getLogger("openspan03_perception.detectors.sam3")

LICENCE = "SAM License (Meta; custom licence, weights and code)"
# Round 2 (COCO): own rule score >= 0.5 -> 1 % of absent targets get a box, 89 % of
# positives do; counts: threshold 0.6 chosen on half A of the count set.
BOX_THRESHOLD = 0.5
COUNT_THRESHOLD = 0.6
DEFAULT_SIZE = 1008
SUPPORTED_SIZES = (1008, 672, 336)
TEXT_MAX_LENGTH = 32  # the SAM 3 processor pads every prompt to 32 tokens

FloatArray = npt.NDArray[np.float32]
# (input_ids, attention_mask) for a list of prompts
Tokenizer = Callable[[list[str]], tuple[torch.Tensor, torch.Tensor]]


def resize_config(config: Any, image_size: int) -> Any:
    """``config`` (a Sam3Config) set up for a square input of ``image_size`` px."""
    if image_size < 14 or image_size % 14:
        raise ValueError(f"SAM 3 input size must be a multiple of 14 px, not {image_size}")
    det = getattr(config, "detector_config", None) or config
    vision = det.vision_config
    vision.backbone_config.image_size = image_size
    g = image_size // vision.backbone_config.patch_size
    vision.backbone_feature_sizes = [[4 * g, 4 * g], [2 * g, 2 * g], [g, g]]
    return det


def default_info(snapshot: Snapshot, device: str, dtype: str, input_size: int = DEFAULT_SIZE) -> DetectorInfo:
    return DetectorInfo(
        id="sam3",
        model_id=snapshot.repo,
        revision=snapshot.revision,
        device=device,
        dtype=dtype,
        input_size=input_size,
        box_threshold=BOX_THRESHOLD,
        count_threshold=COUNT_THRESHOLD,
        licence=LICENCE,
        masks=True,
    )


def cross_scores(
    boxes: Sequence[FloatArray], scores: Sequence[FloatArray], *, match_iou: float
) -> tuple[FloatArray, FloatArray]:
    """Per-phrase candidates -> one box list and a (Q, M) score matrix.

    Row q holds phrase q's own scores on its own boxes and, on every other box, the best
    score of one of its own boxes that overlaps it with IoU >= ``match_iou`` (else 0).
    """
    q = len(boxes)
    all_boxes = (
        np.concatenate([np.asarray(b, np.float32).reshape(-1, 4) for b in boxes])
        if q
        else np.zeros((0, 4), np.float32)
    )
    mat = np.zeros((q, len(all_boxes)), np.float32)
    start = 0
    for i, (b, s) in enumerate(zip(boxes, scores, strict=True)):
        n = len(s)
        if n:
            ious = iou_matrix(np.asarray(b, np.float32), all_boxes)  # (n, M)
            best = np.where(ious >= match_iou, np.asarray(s, np.float32)[:, None], 0.0).max(axis=0)
            mat[i] = best
            mat[i, start : start + n] = s
        start += n
    return all_boxes, mat


def inverse_sigmoid(x: torch.Tensor, eps: float = 1e-3) -> torch.Tensor:
    """As in transformers' SAM 3 code (its box refinement)."""
    x = x.clamp(min=0, max=1)
    return torch.log(x.clamp(min=eps) / (1 - x).clamp(min=eps))


def box_cxcywh_to_xyxy(x: torch.Tensor) -> torch.Tensor:
    cx, cy, w, h = x.unbind(-1)
    return torch.stack([cx - 0.5 * w, cy - 0.5 * h, cx + 0.5 * w, cy + 0.5 * h], dim=-1)


class Sam3Preparer:
    """JPEG -> resized, normalised pixels (CPU pool; needs no weights)."""

    def __init__(self, image_processor: Any, image_size: int = DEFAULT_SIZE) -> None:
        self.processor = image_processor
        self.image_size = image_size

    @classmethod
    def load(cls, snapshot: Snapshot, image_size: int = DEFAULT_SIZE) -> Sam3Preparer:
        offline_environment()
        from transformers import Sam3ImageProcessor  # noqa: PLC0415

        proc = Sam3ImageProcessor.from_pretrained(str(snapshot.path), local_files_only=True)
        return cls(proc, image_size)

    def __call__(self, jpeg: bytes) -> PreparedFrame:
        return self.prepare_image(decode_rgb(jpeg))

    def prepare_image(self, img: Any) -> PreparedFrame:
        w, h = img.size
        size = {"height": self.image_size, "width": self.image_size}
        pixels = self.processor(images=img, size=size, return_tensors="pt")["pixel_values"]
        return PreparedFrame(width=w, height=h, data=pixels)


@dataclass(frozen=True, slots=True)
class Heads:
    """DETR-stage outputs for Q phrases on one frame (device tensors)."""

    scores: torch.Tensor  # (Q, N) sigmoid(logit) x presence
    boxes: torch.Tensor  # (Q, N, 4) x0 y0 x1 y1 in [0, 1] of the model input
    presence: torch.Tensor  # (Q,)
    masks: torch.Tensor | None  # (Q, N, h, w) mask logits, or None


class Sam3Detector:
    def __init__(
        self,
        model: Any,
        tokenizer: Tokenizer,
        *,
        device: torch.device,
        dtype: torch.dtype = torch.float32,
        text_cache_size: int = 1024,
        min_score: float = 0.01,
        match_iou: float = 0.7,
        max_candidates: int = 100,
    ) -> None:
        model.eval()
        self.model: Any = model.to(device)
        self.tokenizer = tokenizer
        self.device = device
        self.dtype = dtype
        self.min_score = min_score  # candidates under this are dropped early
        self.match_iou = match_iou
        self.max_candidates = max_candidates  # per phrase, best first
        self.text_cache: LRU[str, tuple[torch.Tensor, torch.Tensor]] = LRU(text_cache_size)

    @classmethod
    def load(
        cls,
        snapshot: Snapshot,
        device: torch.device,
        dtype: torch.dtype,
        *,
        image_size: int = DEFAULT_SIZE,
        text_cache_size: int = 1024,
    ) -> Sam3Detector:
        offline_environment()
        from transformers import AutoTokenizer, Sam3Config, Sam3Model  # noqa: PLC0415

        torch.backends.cudnn.enabled = False  # no MIOpen/cuDNN kernel compilation
        path = str(snapshot.path)
        config = resize_config(Sam3Config.from_pretrained(path, local_files_only=True), image_size)
        model = Sam3Model.from_pretrained(path, config=config, dtype=torch.float32, local_files_only=True)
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

    def text(self, phrases: Sequence[str]) -> tuple[torch.Tensor, torch.Tensor]:
        """(Q, L, D) prompt features and (Q, L) bool mask, from the phrase cache."""
        found: dict[str, tuple[torch.Tensor, torch.Tensor]] = {}
        missing: list[str] = []
        for p in dict.fromkeys(phrases):
            hit = self.text_cache.get(p)
            if hit is None:
                missing.append(p)
            else:
                found[p] = hit
        if missing:
            ids, mask = self.tokenizer(missing)
            with self._autocast():
                out = self.model.get_text_features(
                    input_ids=ids.to(self.device), attention_mask=mask.to(self.device)
                )
            feats = out.pooler_output.float()
            for i, p in enumerate(missing):
                item = (feats[i].detach(), mask[i].to(self.device).bool())
                found[p] = item
                self.text_cache.put(p, item)
        return (
            torch.stack([found[p][0] for p in phrases]),
            torch.stack([found[p][1] for p in phrases]),
        )

    def vision(self, pixels: torch.Tensor) -> Any:
        """The image encoder: once per frame (B frames in one call)."""
        with self._autocast():
            return self.model.get_vision_features(pixel_values=pixels.to(self.device, non_blocking=True))

    def heads(self, vision: Any, index: int, phrases: Sequence[str], *, masks: bool) -> Heads:
        """The DETR stage for frame ``index`` of ``vision`` and every phrase in one batch."""
        m = self.model
        q = len(phrases)
        text, text_mask = self.text(phrases)
        fpn = [f[index : index + 1].expand(q, *f.shape[1:]) for f in vision.fpn_hidden_states[:-1]]
        pos = [p[index : index + 1].expand(q, *p.shape[1:]) for p in vision.fpn_position_encoding[:-1]]
        with self._autocast():
            enc = m.detr_encoder(
                vision_features=[fpn[-1]],
                text_features=text,
                vision_pos_embeds=[pos[-1]],
                text_mask=text_mask,
            )
            dec = m.detr_decoder(
                vision_features=enc.last_hidden_state,
                text_features=enc.text_features,
                vision_pos_encoding=enc.pos_embeds_flattened,
                text_mask=text_mask,
                spatial_shapes=enc.spatial_shapes,
            )
            hidden = dec.intermediate_hidden_states
            offsets = m.detr_decoder.box_head(hidden)
            boxes = box_cxcywh_to_xyxy((inverse_sigmoid(dec.reference_boxes) + offsets).sigmoid())[-1]
            logits = m.dot_product_scoring(
                decoder_hidden_states=hidden, text_features=enc.text_features, text_mask=text_mask
            ).squeeze(-1)[-1]
            presence = dec.presence_logits[-1].float().sigmoid().reshape(q)
            mask_logits = None
            if masks:
                mask_logits = m.mask_decoder(
                    decoder_queries=hidden[-1],
                    backbone_features=fpn,
                    encoder_hidden_states=enc.last_hidden_state,
                    prompt_features=text,
                    prompt_mask=text_mask,
                ).pred_masks
        scores = logits.float().sigmoid() * presence[:, None]
        return Heads(scores=scores, boxes=boxes.float(), presence=presence, masks=mask_logits)

    @torch.no_grad()
    def run_heads(self, pixels: torch.Tensor, phrases: Sequence[str], *, masks: bool = False) -> Heads:
        """Image encoder + DETR stage for one frame (tests and benchmarks)."""
        return self.heads(self.vision(pixels), 0, phrases, masks=masks)

    @torch.no_grad()
    def detect(
        self, frames: Sequence[PreparedFrame], phrases: Sequence[Sequence[str]], masks: bool = False
    ) -> list[RawDetections]:
        out: list[RawDetections] = []
        vision = self.vision(torch.cat([f.data for f in frames], dim=0)) if frames else None
        for i, ps in enumerate(phrases):
            if not ps:
                out.append(RawDetections(np.zeros((0, 4), np.float32), np.zeros((0, 0), np.float32)))
                continue
            unique = list(dict.fromkeys(ps))
            h = self.heads(vision, i, unique, masks=masks)
            boxes_q: list[FloatArray] = []
            scores_q: list[FloatArray] = []
            masks_q: list[npt.NDArray[np.bool_]] = []
            for k in range(len(unique)):
                s = h.scores[k]
                keep = (s >= self.min_score).nonzero().flatten()
                keep = keep[torch.argsort(s[keep], descending=True)][: self.max_candidates]
                boxes_q.append(h.boxes[k, keep].clamp(0.0, 1.0).cpu().numpy().astype(np.float32))
                scores_q.append(s[keep].cpu().numpy().astype(np.float32))
                if h.masks is not None:
                    masks_q.append((h.masks[k, keep] > 0).cpu().numpy())
            all_boxes, mat = cross_scores(boxes_q, scores_q, match_iou=self.match_iou)
            row = {p: j for j, p in enumerate(unique)}
            presence = h.presence.cpu().numpy().astype(np.float32)
            out.append(
                RawDetections(
                    boxes=all_boxes,
                    scores=mat[[row[p] for p in ps]],
                    presence=presence[[row[p] for p in ps]],
                    masks=np.concatenate(masks_q) if masks_q else None,
                )
            )
        return out

    def close(self) -> None:
        self.model = None
        self.text_cache.clear()
