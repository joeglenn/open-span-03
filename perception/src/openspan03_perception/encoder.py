"""TIPSv2 encoder: snapshot checks, device choice, and the fast GPU paths.

The model's own code is executed (``trust_remote_code``), so it is loaded only from a
local snapshot directory whose files match the table shipped with the service
(``pins.json``: repo, commit and sha256 of every file), with network access off.
``XFORMERS_DISABLED`` is set so every machine takes the same code path.

GPU paths measured in Phase 0 (H7):

- the patch-embedding convolution is computed as reshape + matrix product (equal up
  to float32 rounding) and cuDNN/MIOpen is disabled, so no kernel compilation runs;
- the vision tower's attention uses ``scaled_dot_product_attention`` (2.4x faster on
  the image tower, outputs within 0.006);
- patch features use "value attention" in the last block (as in the TIPSv2
  zero-shot segmentation demo); the global embedding uses the normal path;
- bfloat16 autocast on the GPU (Pearson r >= 0.997 against float32 on CPU).
"""

from __future__ import annotations

import gc
import hashlib
import json
import logging
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import torch
import torch.nn.functional as F

LOG = logging.getLogger("openspan03_perception.encoder")

PINS_FILE = Path(__file__).with_name("pins.json")
# Files a snapshot must not hold: pickle-based weights run code when loaded.
_PICKLE_SUFFIXES = (".bin", ".pt", ".pth", ".pkl", ".pickle", ".ckpt")


class SnapshotError(Exception):
    """The model directory is not a usable pinned snapshot."""


@dataclass(frozen=True, slots=True)
class Snapshot:
    path: Path
    repo: str
    revision: str


def load_pins() -> list[dict[str, Any]]:
    """The pinned snapshots shipped with the service (pins.json)."""
    data = json.loads(PINS_FILE.read_text(encoding="utf-8"))
    snapshots = data["snapshots"]
    if not isinstance(snapshots, list):
        raise SnapshotError(f"{PINS_FILE} is not a pin table")
    return snapshots


# Replaced in tests; production reads the shipped table.
PINS: list[dict[str, Any]] = load_pins()


def offline_environment() -> None:
    """Network off for Hugging Face code, xFormers off (same code path everywhere)."""
    os.environ["XFORMERS_DISABLED"] = "1"
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_snapshot(model_dir: str | Path) -> Snapshot:
    """Check that a local model directory is one of the pinned snapshots (pins.json).

    The model's Python files are run (``trust_remote_code``), so what is in the directory must
    be exactly what was published at the pinned commit. The snapshot is identified by the
    sha256 of its ``config.json``; then, at every start:

    - every ``.py`` file in the directory (any depth) must be listed in the pin with the same
      sha256, and every pinned ``.py`` file must be there: a changed, added or missing code file
      refuses the start;
    - every other pinned file except the weights must be present with the same sha256;
    - weight files (``*.safetensors``) must be present with the pinned size (they are data, not
      code, and are big: ``hf download`` has already checked their hash);
    - pickle-based weight files (``*.bin``, ``*.pt``, ...) are refused: loading them runs code.

    The pins ship with the service, not with the model directory, so nobody who can write to
    the model directory can also change what it is checked against.
    """
    path = Path(model_dir).expanduser().resolve()
    if not path.is_dir():
        raise SnapshotError(f"model directory {path} does not exist")
    config = path / "config.json"
    if not config.is_file():
        raise SnapshotError(f"{path} has no config.json")
    config_hash = _sha256(config)
    pin = next((p for p in PINS if p["files"].get("config.json", {}).get("sha256") == config_hash), None)
    if pin is None:
        known = ", ".join(str(p["repo"]) for p in PINS)
        raise SnapshotError(
            f"{path} is not one of the pinned snapshots ({known}); refusing to run model code that "
            "was not published at a pinned commit (docs/perception.md, 'Download the models')"
        )
    files: dict[str, dict[str, Any]] = pin["files"]
    for found in sorted(p for p in path.rglob("*") if p.is_file()):
        rel = found.relative_to(path).as_posix()
        if rel.endswith(_PICKLE_SUFFIXES):
            raise SnapshotError(
                f"{path}: {rel} is a pickle file and would run code when loaded; not running it"
            )
        if rel.endswith(".py") and rel not in files:
            raise SnapshotError(
                f"{path}: {rel} is a Python file that is not part of the pinned snapshot; not running it"
            )
    for name, want in files.items():
        file = path / name
        if not file.is_file():
            raise SnapshotError(
                f"{path} lacks {name} of the pinned snapshot {pin['repo']}: download it again"
            )
        if name.endswith(".safetensors"):
            if file.stat().st_size != want["size"]:
                raise SnapshotError(f"{file} has the wrong size for {pin['repo']} (a partial download?)")
        elif _sha256(file) != want["sha256"]:
            what = "Python file" if name.endswith(".py") else "file"
            raise SnapshotError(
                f"{file} is not the pinned {what} of {pin['repo']} (sha256 differs); not running it"
            )
    return Snapshot(path=path, repo=str(pin["repo"]), revision=str(pin["revision"]))


def resolve_device(name: str) -> torch.device:
    """auto: CUDA or ROCm through torch.cuda when a GPU is visible, else CPU."""
    if name == "auto":
        return torch.device("cuda" if torch.cuda.is_available() else "cpu")
    if name not in ("cuda", "cpu"):
        raise ValueError(f"device must be auto, cuda or cpu, not {name!r}")
    if name == "cuda" and not torch.cuda.is_available():
        raise ValueError("device=cuda but torch sees no GPU")
    return torch.device(name)


def resolve_dtype(name: str, device: torch.device) -> torch.dtype:
    """auto: bfloat16 autocast on the GPU, float32 on the CPU."""
    if name == "auto":
        return torch.bfloat16 if device.type == "cuda" else torch.float32
    if name in ("float32", "fp32"):
        return torch.float32
    if name in ("bfloat16", "bf16"):
        return torch.bfloat16
    raise ValueError(f"dtype must be auto, float32 or bfloat16, not {name!r}")


def device_name(device: torch.device) -> str:
    if device.type == "cuda":
        return f"cuda ({torch.cuda.get_device_name(device)})"
    return "cpu"


@dataclass(frozen=True, slots=True)
class ImageFeatures:
    """L2-normalised float32 features on the encoder's device."""

    global_embedding: torch.Tensor  # (B, D)
    patches: torch.Tensor  # (B, grid * grid, D)


class Encoder(Protocol):
    """What the service needs from a model. ``TipsEncoder`` is the real one."""

    model_id: str
    revision: str
    device: torch.device
    dtype: torch.dtype
    embed_dim: int
    image_size: int
    grid: int
    temperature: float

    def encode_text(self, prompts: Sequence[str]) -> torch.Tensor:
        """(n, D) float32 text embeddings, not normalised."""
        ...

    def encode_images(self, pixels: torch.Tensor) -> ImageFeatures:
        """``pixels``: (B, 3, image_size, image_size) float32 in [0, 1] on the CPU."""
        ...

    def close(self) -> None:
        """Drop the weights and give device memory back."""
        ...


class MatmulPatchProj(torch.nn.Module):
    """Drop-in for a Conv2d with kernel == stride and no padding: reshape + matmul.

    (B, C, H, W) -> (B, D, H/k, W/k). Avoids MIOpen/cuDNN convolution kernels.
    """

    def __init__(self, conv: torch.nn.Conv2d) -> None:
        super().__init__()
        kh, kw = conv.kernel_size
        if conv.stride != (kh, kw) or conv.padding != (0, 0) or conv.groups != 1 or conv.dilation != (1, 1):
            raise ValueError("only non-overlapping patch convolutions are supported")
        self.kh, self.kw = kh, kw
        self.out_ch = conv.out_channels
        weight = conv.weight.detach().reshape(conv.out_channels, -1)
        self.weight = torch.nn.Parameter(weight.t().contiguous(), requires_grad=False)
        bias = conv.bias.detach() if conv.bias is not None else torch.zeros(self.out_ch)
        self.bias = torch.nn.Parameter(bias.clone(), requires_grad=False)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        b, c, h, w = x.shape
        gh, gw = h // self.kh, w // self.kw
        # B, C, gh, kh, gw, kw -> B, gh, gw, C, kh, kw (the conv weight's order)
        p = x.reshape(b, c, gh, self.kh, gw, self.kw).permute(0, 2, 4, 1, 3, 5)
        p = p.reshape(b * gh * gw, c * self.kh * self.kw)
        y = torch.addmm(self.bias.to(p.dtype), p, self.weight.to(p.dtype))
        return y.reshape(b, gh, gw, self.out_ch).permute(0, 3, 1, 2)


def sdpa_attention_forward(attn: Any, x: torch.Tensor) -> torch.Tensor:
    """The TIPSv2/DINOv2 Attention.forward maths via scaled_dot_product_attention."""
    b, n, c = x.shape
    h = int(attn.num_heads)
    qkv = attn.qkv(x).reshape(b, n, 3, h, c // h).permute(2, 0, 3, 1, 4)
    out = F.scaled_dot_product_attention(qkv[0], qkv[1], qkv[2])
    result: torch.Tensor = attn.proj(out.transpose(1, 2).reshape(b, n, c))
    return result


def apply_fast_paths(model: Any) -> None:
    """Patch embedding as matmul, SDPA attention in every vision block."""
    patch_embed = model.vision_encoder.patch_embed
    if isinstance(patch_embed.proj, torch.nn.Conv2d):
        patch_embed.proj = MatmulPatchProj(patch_embed.proj)
    for blk in model.vision_encoder.blocks:
        blk.attn.forward = sdpa_attention_forward.__get__(blk.attn)


class TipsEncoder:
    """A TIPSv2 model (or anything with the same module layout) on one device."""

    def __init__(
        self,
        model: Any,
        *,
        device: torch.device,
        dtype: torch.dtype = torch.float32,
        model_id: str,
        revision: str,
        fast_paths: bool = True,
    ) -> None:
        if fast_paths:
            apply_fast_paths(model)
        model.eval()
        self.model: Any = model.to(device)
        self.device = device
        self.dtype = dtype
        self.model_id = model_id
        self.revision = revision
        cfg = model.config
        self.embed_dim = int(cfg.embed_dim)
        self.image_size = int(cfg.img_size)
        self.grid = self.image_size // int(cfg.patch_size)
        self.temperature = float(cfg.temperature)

    @classmethod
    def load(
        cls,
        snapshot: Snapshot,
        device: torch.device,
        dtype: torch.dtype,
        *,
        fast_paths: bool = True,
    ) -> TipsEncoder:
        offline_environment()
        from transformers import AutoModel  # noqa: PLC0415 - needs the offline environment first

        torch.backends.cudnn.enabled = False  # no MIOpen/cuDNN kernels or compilation
        model = AutoModel.from_pretrained(
            str(snapshot.path), trust_remote_code=True, dtype=torch.float32, local_files_only=True
        )
        return cls(
            model,
            device=device,
            dtype=dtype,
            model_id=snapshot.repo,
            revision=snapshot.revision,
            fast_paths=fast_paths,
        )

    def _autocast(self) -> Any:
        if self.dtype == torch.float32:
            return torch.autocast(self.device.type, enabled=False)
        return torch.autocast(self.device.type, dtype=self.dtype)

    @torch.no_grad()
    def encode_text(self, prompts: Sequence[str]) -> torch.Tensor:
        with self._autocast():
            emb = self.model.encode_text(list(prompts))
        return emb.float()  # type: ignore[no-any-return]

    @torch.no_grad()
    def encode_images(self, pixels: torch.Tensor) -> ImageFeatures:
        ve = self.model.vision_encoder
        skip = 1 + int(ve.num_register_tokens)
        with self._autocast():
            x = ve.prepare_tokens_with_masks(pixels.to(self.device, non_blocking=True))
            for blk in ve.blocks[:-1]:
                x = blk(x)
            last = ve.blocks[-1]
            full = ve.norm(last(x))
            # Value attention: the last block's attention replaced by its value path.
            b, n, c = x.shape
            nh = int(last.attn.num_heads)
            qkv = last.attn.qkv(last.norm1(x)).reshape(b, n, 3, nh, c // nh)
            v = qkv[:, :, 2].reshape(b, n, c)
            xv = x + last.ls1(last.attn.proj(v))
            xv = xv + last.ls2(last.mlp(last.norm2(xv)))
            patches = ve.norm(xv)[:, skip:]
        return ImageFeatures(
            global_embedding=F.normalize(full[:, 0].float(), dim=-1),
            patches=F.normalize(patches.float(), dim=-1),
        )

    def close(self) -> None:
        self.model = None
        release_device_memory(self.device)


def release_device_memory(device: torch.device) -> None:
    gc.collect()
    if device.type == "cuda":
        torch.cuda.synchronize(device)
        torch.cuda.empty_cache()


def synchronize(device: torch.device) -> None:
    if device.type == "cuda":
        torch.cuda.synchronize(device)
