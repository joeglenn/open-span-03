"""A tiny random-weight stand-in with TIPSv2's module layout and interface.

Same attribute names as the real model (vision_encoder.patch_embed.proj, blocks with
norm1/attn(qkv, proj, num_heads)/ls1/norm2/mlp/ls2, norm, num_register_tokens,
prepare_tokens_with_masks; encode_text(list[str]); config.temperature, embed_dim,
img_size, patch_size), so the real TipsEncoder code runs on it, fast, on the CPU.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

import torch
from torch import nn

from openspan03_perception.encoder import ImageFeatures, TipsEncoder


@dataclass
class TinyConfig:
    embed_dim: int = 16
    img_size: int = 448
    patch_size: int = 14
    temperature: float = 0.05
    num_heads: int = 2
    depth: int = 2


class Attention(nn.Module):
    """The DINOv2/TIPSv2 attention maths (explicit softmax)."""

    def __init__(self, dim: int, num_heads: int) -> None:
        super().__init__()
        self.num_heads = num_heads
        self.scale = (dim // num_heads) ** -0.5
        self.qkv = nn.Linear(dim, dim * 3)
        self.proj = nn.Linear(dim, dim)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        b, n, c = x.shape
        qkv = self.qkv(x).reshape(b, n, 3, self.num_heads, c // self.num_heads).permute(2, 0, 3, 1, 4)
        q, k, v = qkv[0] * self.scale, qkv[1], qkv[2]
        attn = (q @ k.transpose(-2, -1)).softmax(dim=-1)
        out: torch.Tensor = self.proj((attn @ v).transpose(1, 2).reshape(b, n, c))
        return out


class LayerScale(nn.Module):
    def __init__(self, dim: int) -> None:
        super().__init__()
        self.gamma = nn.Parameter(torch.full((dim,), 0.5))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return x * self.gamma


class Block(nn.Module):
    def __init__(self, dim: int, num_heads: int) -> None:
        super().__init__()
        self.norm1 = nn.LayerNorm(dim)
        self.attn = Attention(dim, num_heads)
        self.ls1 = LayerScale(dim)
        self.norm2 = nn.LayerNorm(dim)
        self.mlp = nn.Sequential(nn.Linear(dim, dim * 2), nn.GELU(), nn.Linear(dim * 2, dim))
        self.ls2 = LayerScale(dim)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = x + self.ls1(self.attn(self.norm1(x)))
        out: torch.Tensor = x + self.ls2(self.mlp(self.norm2(x)))
        return out


class PatchEmbed(nn.Module):
    def __init__(self, dim: int, patch: int) -> None:
        super().__init__()
        self.proj: nn.Module = nn.Conv2d(3, dim, kernel_size=patch, stride=patch)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        out: torch.Tensor = self.proj(x)
        return out.flatten(2).transpose(1, 2)


class VisionEncoder(nn.Module):
    def __init__(self, cfg: TinyConfig) -> None:
        super().__init__()
        grid = cfg.img_size // cfg.patch_size
        self.num_register_tokens = 1
        self.patch_embed = PatchEmbed(cfg.embed_dim, cfg.patch_size)
        self.cls_token = nn.Parameter(torch.randn(1, 1, cfg.embed_dim) * 0.1)
        self.register_tokens = nn.Parameter(torch.randn(1, 1, cfg.embed_dim) * 0.1)
        self.pos_embed = nn.Parameter(torch.randn(1, 1 + grid * grid, cfg.embed_dim) * 0.1)
        self.blocks = nn.ModuleList([Block(cfg.embed_dim, cfg.num_heads) for _ in range(cfg.depth)])
        self.norm = nn.LayerNorm(cfg.embed_dim)

    def prepare_tokens_with_masks(self, x: torch.Tensor) -> torch.Tensor:
        x = self.patch_embed(x)
        x = torch.cat((self.cls_token.expand(x.shape[0], -1, -1), x), dim=1) + self.pos_embed
        reg = self.register_tokens.expand(x.shape[0], -1, -1)
        return torch.cat((x[:, :1], reg, x[:, 1:]), dim=1)

    def forward(self, x: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        x = self.prepare_tokens_with_masks(x)
        for blk in self.blocks:
            x = blk(x)
        x = self.norm(x)
        return x[:, :1], x[:, 1:2], x[:, 2:]


class TinyTips(nn.Module):
    """Text side: a hashed bag of words through an embedding and a linear layer."""

    VOCAB = 997

    def __init__(self, cfg: TinyConfig | None = None, seed: int = 0) -> None:
        super().__init__()
        torch.manual_seed(seed)
        self.config = cfg or TinyConfig()
        self.vision_encoder = VisionEncoder(self.config)
        self.word = nn.EmbeddingBag(self.VOCAB, self.config.embed_dim, mode="mean")
        self.text_proj = nn.Linear(self.config.embed_dim, self.config.embed_dim)
        self.text_calls = 0
        self.text_prompts = 0

    def _ids(self, text: str) -> list[int]:
        words = text.lower().replace(".", " ").split() or ["<empty>"]
        return [int.from_bytes(hashlib.sha256(w.encode()).digest()[:4], "big") % self.VOCAB for w in words]

    @property
    def device(self) -> torch.device:
        return self.cls_device()

    def cls_device(self) -> torch.device:
        return self.vision_encoder.cls_token.device

    @torch.no_grad()
    def encode_text(self, texts: list[str]) -> torch.Tensor:
        self.text_calls += 1
        self.text_prompts += len(texts)
        ids = [self._ids(t) for t in texts]
        flat = torch.tensor([i for seq in ids for i in seq], device=self.device)
        offsets = torch.tensor([0, *[len(s) for s in ids[:-1]]], device=self.device).cumsum(0)
        out: torch.Tensor = self.text_proj(self.word(flat, offsets))
        return out

    @torch.no_grad()
    def encode_image(self, pixels: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        out: tuple[torch.Tensor, torch.Tensor, torch.Tensor] = self.vision_encoder(pixels.to(self.device))
        return out


class CountingEncoder(TipsEncoder):
    """TipsEncoder on the tiny model that counts image encodes and closes."""

    def __init__(self, model: TinyTips | None = None, *, fast_paths: bool = True) -> None:
        self.tiny = model or TinyTips()
        super().__init__(
            self.tiny,
            device=torch.device("cpu"),
            model_id="test/tiny-tips",
            revision="0" * 40,
            fast_paths=fast_paths,
        )
        self.image_calls = 0
        self.image_frames = 0
        self.closed = False

    def encode_images(self, pixels: torch.Tensor) -> ImageFeatures:
        self.image_calls += 1
        self.image_frames += int(pixels.shape[0])
        return super().encode_images(pixels)

    def close(self) -> None:
        self.closed = True
        super().close()
