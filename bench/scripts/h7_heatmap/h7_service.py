"""Throwaway Phase 0 (H7) perception service: TIPSv2 text-conditioned heatmaps.

Not the product service. It exists to measure whether TIPSv2 heatmaps run well
on a ROCm GPU next to the decision model.

Endpoints
---------
GET  /health        -> {"status", "model", "device", "dtype", ...}
POST /v1/heatmap    multipart/form-data:
    image      JPEG bytes (any size; resized to 448x448)
    targets    JSON array of phrases (1..8)
    negatives  JSON array of phrases (optional)
    format     "json" (float lists, default) or "u8" (uint8+zlib, base64)
  -> {"grid": 32, "phrases": [{"phrase", "prob", "sim_min", "sim_max",
      "prob_max"}], "global_embedding": [...], "timing_ms": {...}}

``prob`` per target is softmax over {target, negatives...} of
patch-text cosine similarity / temperature, taken at the target. Without
negatives it is a softmax over the 1,024 patches (a spatial distribution).

The module is also imported by the benchmark scripts (``load_model``,
``Heatmapper``), so the in-process results and the HTTP results come from the
same code.

Notes for the GPU path
- The vision tower's attention (explicit q@k^T, softmax, @v) is replaced by
  torch scaled_dot_product_attention (same maths, fused kernel).
- cuDNN/MIOpen is disabled and the patch-embedding Conv2d is replaced by an
  exact reshape + matrix product, so no MIOpen kernel compilation happens.
- On the GPU the image and text towers run under bfloat16 autocast.
- Run with XFORMERS_DISABLED=1 and HF_HUB_OFFLINE=1 (set below if missing).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import logging
import os
import threading
import time
import zlib
from pathlib import Path
from typing import Any

os.environ.setdefault("XFORMERS_DISABLED", "1")
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

import numpy as np  # noqa: E402
import torch  # noqa: E402
import torch.nn.functional as F  # noqa: E402
from PIL import Image  # noqa: E402

LOG = logging.getLogger("h7")
IMG = 448
PATCH = 14
GRID = IMG // PATCH
MAX_TARGETS = 8
MAX_NEGATIVES = 32
# Prompt templates. "tcl" is the 9-template ensemble the TIPSv2 demo uses for
# zero-shot segmentation (embeddings averaged, then L2-normalised).
TEMPLATES: dict[str, list[str]] = {
    "plain": ["{}"],
    "photo": ["a photo of a {}."],
    "tcl": [
        "itap of a {}.", "a bad photo of a {}.", "a origami {}.",
        "a photo of the large {}.", "a {} in a video game.", "art of the {}.",
        "a photo of the small {}.", "a photo of many {}.", "a photo of {}s.",
    ],
}


class MatmulPatchProj(torch.nn.Module):
    """Drop-in replacement for a Conv2d with kernel == stride == patch.

    (B, C, H, W) -> (B, D, H/p, W/p), computed as reshape + matrix product.
    """

    def __init__(self, conv: torch.nn.Conv2d) -> None:
        super().__init__()
        kh, kw = conv.kernel_size
        if conv.stride != (kh, kw) or conv.padding != (0, 0) or conv.groups != 1:
            raise ValueError("only non-overlapping patch convolutions are supported")
        self.kh, self.kw = kh, kw
        self.out_ch = conv.out_channels
        w = conv.weight.detach().reshape(conv.out_channels, -1)  # D, C*kh*kw
        self.weight = torch.nn.Parameter(w.t().contiguous(), requires_grad=False)
        b = conv.bias.detach() if conv.bias is not None else torch.zeros(self.out_ch)
        self.bias = torch.nn.Parameter(b.clone(), requires_grad=False)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        b, c, h, w = x.shape
        gh, gw = h // self.kh, w // self.kw
        # B, C, gh, kh, gw, kw -> B, gh, gw, C, kh, kw  (same order as conv weight)
        p = x.reshape(b, c, gh, self.kh, gw, self.kw).permute(0, 2, 4, 1, 3, 5)
        p = p.reshape(b, gh * gw, c * self.kh * self.kw)
        y = torch.addmm(self.bias, p.reshape(-1, p.shape[-1]), self.weight)
        return y.reshape(b, gh, gw, self.out_ch).permute(0, 3, 1, 2)


def _sdpa_attention_forward(self: Any, x: torch.Tensor) -> torch.Tensor:
    """Same maths as the model's Attention.forward, via scaled_dot_product_attention."""
    b, n, c = x.shape
    h = self.num_heads
    qkv = self.qkv(x).reshape(b, n, 3, h, c // h).permute(2, 0, 3, 1, 4)
    o = F.scaled_dot_product_attention(qkv[0], qkv[1], qkv[2])
    return self.proj(o.transpose(1, 2).reshape(b, n, c))


def pick_device(name: str) -> torch.device:
    if name == "auto":
        if torch.cuda.is_available():
            return torch.device("cuda")
        LOG.warning("device=auto: no GPU visible, using CPU")
        return torch.device("cpu")
    return torch.device(name)


def load_model(model_dir: str, device: torch.device, matmul_patch: bool = True,
               sdpa: bool = True) -> Any:
    from transformers import AutoModel

    torch.backends.cudnn.enabled = False  # no MIOpen kernels / compilation
    model = AutoModel.from_pretrained(
        str(Path(model_dir).expanduser()), trust_remote_code=True, dtype=torch.float32
    )
    model.eval()
    if matmul_patch:
        pe = model.vision_encoder.patch_embed
        pe.proj = MatmulPatchProj(pe.proj)
    if sdpa:
        for blk in model.vision_encoder.blocks:
            blk.attn.forward = _sdpa_attention_forward.__get__(blk.attn)
    return model.to(device)


def jpeg_to_tensor(data: bytes) -> torch.Tensor:
    img = Image.open(io.BytesIO(data)).convert("RGB").resize((IMG, IMG), Image.BILINEAR)
    arr = np.asarray(img, dtype=np.float32) / 255.0
    return torch.from_numpy(arr).permute(2, 0, 1).unsqueeze(0).contiguous()


def _autocast(device: torch.device, bf16: bool) -> Any:
    if device.type == "cuda" and bf16:
        return torch.autocast("cuda", dtype=torch.bfloat16)
    return torch.autocast("cpu", enabled=False)


class Heatmapper:
    """Model wrapper with a text-embedding cache. Thread-safe via one lock."""

    def __init__(self, model: Any, device: torch.device, bf16: bool = True,
                 features: str = "value", templates: str = "tcl") -> None:
        if features not in ("value", "plain") or templates not in TEMPLATES:
            raise ValueError("features: value|plain; templates: " + "|".join(TEMPLATES))
        self.model = model
        self.features = features
        self.templates = templates
        self.device = device
        self.bf16 = bf16 and device.type == "cuda"
        self.temperature = float(model.config.temperature)
        self.dim = int(model.config.embed_dim)
        self._text_cache: dict[tuple[str, str], torch.Tensor] = {}
        self.lock = threading.Lock()

    def _sync(self) -> None:
        if self.device.type == "cuda":
            torch.cuda.synchronize()

    @torch.no_grad()
    def text(self, phrases: list[str], use_cache: bool = True,
             templates: str | None = None) -> torch.Tensor:
        tset = templates or self.templates
        tmpl = TEMPLATES[tset]
        keys = [(tset, p) for p in phrases]
        missing = list(dict.fromkeys(k for k in keys if not use_cache or k not in self._text_cache))
        fresh: dict[tuple[str, str], torch.Tensor] = {}
        if missing:
            prompts = [t.format(p) for _, p in missing for t in tmpl]
            with _autocast(self.device, self.bf16):
                emb = self.model.encode_text(prompts).float()
            emb = emb.reshape(len(missing), len(tmpl), -1).mean(dim=1)
            fresh = dict(zip(missing, F.normalize(emb, dim=-1), strict=True))
            if use_cache:
                self._text_cache.update(fresh)
        return torch.stack([fresh[k] if k in fresh else self._text_cache[k] for k in keys])

    @torch.no_grad()
    def image_all(self, pixels: torch.Tensor, value: bool = True) -> dict[str, torch.Tensor]:
        """Global embedding plus patch features, plain and value-attention.

        "plain" = the model's normal patch tokens. "value" replaces the last
        block's attention by its value path (as in the TIPSv2 zero-shot
        segmentation demo). The global token always comes from the normal path.
        """
        ve = self.model.vision_encoder
        nreg = 1 + int(ve.num_register_tokens)
        with _autocast(self.device, self.bf16):
            x = ve.prepare_tokens_with_masks(pixels.to(self.device, non_blocking=True))
            for blk in ve.blocks[:-1]:
                x = blk(x)
            blk = ve.blocks[-1]
            full = ve.norm(blk(x))
            out = {"cls": full[:, 0], "plain": full[:, nreg:]}
            if not value:
                return {k: F.normalize(t.float(), dim=-1) for k, t in out.items()}
            b, n, c = x.shape
            nh = blk.attn.num_heads
            qkv = blk.attn.qkv(blk.norm1(x)).reshape(b, n, 3, nh, c // nh)
            v = qkv[:, :, 2].reshape(b, n, c)
            xv = x + blk.ls1(blk.attn.proj(v))
            xv = xv + blk.ls2(blk.mlp(blk.norm2(xv)))
            out["value"] = ve.norm(xv)[:, nreg:]
        return {k: F.normalize(t.float(), dim=-1) for k, t in out.items()}

    @torch.no_grad()
    def image(self, pixels: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        o = self.image_all(pixels, value=self.features == "value")
        return o["cls"], o[self.features]

    @torch.no_grad()
    def run(
        self,
        pixels: torch.Tensor,
        targets: list[str],
        negatives: list[str],
        use_cache: bool = True,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        with self.lock:
            txt = self.text(targets + negatives, use_cache=use_cache)
            self._sync()
            t1 = time.perf_counter()
            cls, patches = self.image(pixels)
            sim = patches[0] @ txt.t()  # 1024 x (T+N)
            nt = len(targets)
            logits = sim / self.temperature
            if negatives:
                probs = []
                for i in range(nt):
                    cols = torch.cat([logits[:, i : i + 1], logits[:, nt:]], dim=1)
                    probs.append(cols.softmax(dim=1)[:, 0])
                prob = torch.stack(probs, dim=1)
            else:
                prob = logits[:, :nt].softmax(dim=0)
            sim_t = sim[:, :nt].t().reshape(nt, GRID, GRID).cpu()
            prob_t = prob.t().reshape(nt, GRID, GRID).cpu()
            cls_c = cls[0].cpu()
            t2 = time.perf_counter()
        return {
            "sim": sim_t,
            "prob": prob_t,
            "cls": cls_c,
            "text_ms": (t1 - t0) * 1000,
            "image_ms": (t2 - t1) * 1000,
        }


def _encode_u8(grid: torch.Tensor) -> str:
    g = grid.clamp(0, 1).mul(255).round().to(torch.uint8).numpy().tobytes()
    return base64.b64encode(zlib.compress(g, 6)).decode()


def build_app(hm: Heatmapper, key: str, model_name: str) -> Any:
    from aiohttp import web

    started = time.time()
    stats = {"requests": 0}

    def authorized(req: Any) -> bool:
        return req.headers.get("Authorization", "") == f"Bearer {key}"

    async def health(req: Any) -> Any:
        if not authorized(req):
            return web.json_response({"error": "unauthorized"}, status=401)
        info: dict[str, Any] = {
            "status": "ok",
            "model": model_name,
            "device": str(hm.device),
            "dtype": "bfloat16-autocast" if hm.bf16 else "float32",
            "features": hm.features,
            "templates": hm.templates,
            "grid": GRID,
            "image_size": IMG,
            "embed_dim": hm.dim,
            "requests": stats["requests"],
            "uptime_s": round(time.time() - started, 1),
            "pid": os.getpid(),
            "ld_preload": os.environ.get("LD_PRELOAD", ""),
        }
        if hm.device.type == "cuda":
            info["gpu_name"] = torch.cuda.get_device_name(0)
            info["torch_alloc_mb"] = round(torch.cuda.memory_allocated() / 2**20, 1)
            info["torch_max_alloc_mb"] = round(torch.cuda.max_memory_allocated() / 2**20, 1)
            info["torch_reserved_mb"] = round(torch.cuda.memory_reserved() / 2**20, 1)
        return web.json_response(info)

    async def heatmap(req: Any) -> Any:
        if not authorized(req):
            return web.json_response({"error": "unauthorized"}, status=401)
        t_in = time.perf_counter()
        form = await req.post()
        try:
            image = form["image"]
            data = image.file.read() if hasattr(image, "file") else bytes(image)
            targets = json.loads(form["targets"])
            negatives = json.loads(form.get("negatives", "[]") or "[]")
            fmt = str(form.get("format", "json"))
            use_cache = str(form.get("cache", "1")) != "0"
            if not (isinstance(targets, list) and 1 <= len(targets) <= MAX_TARGETS):
                raise ValueError(f"targets: 1..{MAX_TARGETS} phrases")
            if not (isinstance(negatives, list) and len(negatives) <= MAX_NEGATIVES):
                raise ValueError(f"negatives: 0..{MAX_NEGATIVES} phrases")
            targets = [str(t) for t in targets]
            negatives = [str(n) for n in negatives]
        except (KeyError, ValueError, TypeError) as exc:
            return web.json_response({"error": f"bad request: {exc}"}, status=400)
        try:
            pixels = jpeg_to_tensor(data)
        except Exception as exc:  # noqa: BLE001 - any decode failure is a 400
            return web.json_response({"error": f"bad image: {exc}"}, status=400)
        t_dec = time.perf_counter()
        res = await asyncio.to_thread(hm.run, pixels, targets, negatives, use_cache)
        phrases = []
        for i, t in enumerate(targets):
            p, s = res["prob"][i], res["sim"][i]
            item: dict[str, Any] = {
                "phrase": t,
                "sim_min": round(float(s.min()), 5),
                "sim_max": round(float(s.max()), 5),
                "prob_max": round(float(p.max()), 5),
            }
            if fmt == "u8":
                item["prob_u8_zlib_b64"] = _encode_u8(p / max(float(p.max()), 1e-12))
            else:
                item["prob"] = [[round(v, 5) for v in row] for row in p.tolist()]
                item["sim"] = [[round(v, 5) for v in row] for row in s.tolist()]
            phrases.append(item)
        emb = res["cls"]
        body = {
            "model": model_name,
            "grid": GRID,
            "phrases": phrases,
            "global_embedding": (
                base64.b64encode(emb.half().numpy().tobytes()).decode()
                if fmt == "u8"
                else [round(v, 6) for v in emb.tolist()]
            ),
            "timing_ms": {
                "decode": round((t_dec - t_in) * 1000, 2),
                "text": round(res["text_ms"], 2),
                "image": round(res["image_ms"], 2),
                "total": round((time.perf_counter() - t_in) * 1000, 2),
            },
        }
        stats["requests"] += 1
        return web.json_response(body)

    app = web.Application(client_max_size=16 * 2**20)
    app.router.add_get("/health", health)
    app.router.add_post("/v1/heatmap", heatmap)
    return app


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8103)
    ap.add_argument("--key-file", required=True)
    ap.add_argument("--model-dir", required=True)
    ap.add_argument("--device", default="auto", help="auto | cuda | cpu")
    ap.add_argument("--fp32", action="store_true", help="no bfloat16 autocast on GPU")
    ap.add_argument("--features", default="value", choices=["value", "plain"])
    ap.add_argument("--templates", default="tcl", choices=list(TEMPLATES))
    ap.add_argument("--no-warmup", action="store_true")
    ap.add_argument("--no-sdpa", action="store_true", help="keep the model's own attention")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    from aiohttp import web

    key = Path(args.key_file).expanduser().read_text().strip()
    device = pick_device(args.device)
    t0 = time.perf_counter()
    model = load_model(args.model_dir, device, sdpa=not args.no_sdpa)
    hm = Heatmapper(model, device, bf16=not args.fp32, features=args.features,
                   templates=args.templates)
    LOG.info("loaded %s on %s in %.1fs", args.model_dir, device, time.perf_counter() - t0)
    if not args.no_warmup:
        buf = io.BytesIO()
        Image.new("RGB", (IMG, IMG), (90, 120, 160)).save(buf, "JPEG")
        for _ in range(3):
            hm.run(jpeg_to_tensor(buf.getvalue()), ["warmup"], ["background"], use_cache=False)
        LOG.info("warm-up done")
    name = Path(args.model_dir).expanduser().name
    web.run_app(build_app(hm, key, name), host=args.host, port=args.port, access_log=None)


if __name__ == "__main__":
    main()
