"""H7 in-process checks on the inference node (needs torch; not stdlib-only).

1. Patch embedding: reshape + matrix product vs the original Conv2d, on CPU in
   float32 (layer output and full image-tower output), max abs diff.
2. bfloat16 GPU heatmaps (matmul patch embed + SDPA attention) vs a float32
   CPU reference (the model's original Conv2d and attention code),
   service defaults (value-attention patch features, 9-template ensemble):
   Pearson correlation per image of the probability grid and of the raw
   similarity grid, argmax agreement, cosine of the global embedding.
   Also float32 GPU vs float32 CPU, to separate the bfloat16 effect.
3. Memory: GTT/VRAM used (sysfs) before load, after load, after a 4-phrase
   request; torch peak allocation.

Usage: python h7_checks.py --model-dir DIR --data DIR --out FILE [--n 24]
"""

from __future__ import annotations

import argparse
import glob
import json
import time
from pathlib import Path
from typing import Any

import h7_pointing as hp
import h7_service as hs
import torch


def sysfs_mem() -> dict[str, int]:
    out: dict[str, int] = {}
    for kind in ("gtt", "vram"):
        tot = 0
        for f in glob.glob(f"/sys/class/drm/card*/device/mem_info_{kind}_used"):
            tot += int(Path(f).read_text())
        out[kind] = tot
    return out


def pearson(a: torch.Tensor, b: torch.Tensor) -> float:
    a = a.flatten().double()
    b = b.flatten().double()
    a = a - a.mean()
    b = b - b.mean()
    den = float(a.norm() * b.norm())
    return float((a * b).sum()) / den if den > 0 else float("nan")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-dir", required=True)
    ap.add_argument("--data", required=True, help="dir with manifest.json and images/")
    ap.add_argument("--out", required=True)
    ap.add_argument("--n", type=int, default=24)
    args = ap.parse_args()
    data = Path(args.data).expanduser()
    man = json.loads((data / "manifest.json").read_text())
    res: dict[str, Any] = {"model": Path(args.model_dir).name}
    cpu = torch.device("cpu")
    torch.set_num_threads(16)

    # --- 1. patch embedding equality (CPU, float32)
    ref = hs.load_model(args.model_dir, cpu, matmul_patch=False, sdpa=False)
    conv = ref.vision_encoder.patch_embed.proj
    mm = hs.MatmulPatchProj(conv)
    items = man["pointing"][: args.n]
    pix = [hs.jpeg_to_tensor(hp.read_image(data, man, it["image_id"])) for it in items]
    gen = torch.Generator().manual_seed(0)
    inputs = [*pix[:4], torch.rand(1, 3, hs.IMG, hs.IMG, generator=gen)]
    layer_diff = 0.0
    layer_scale = 0.0
    with torch.no_grad():
        for x in inputs:
            a, b = conv(x), mm(x)
            layer_diff = max(layer_diff, float((a - b).abs().max()))
            layer_scale = max(layer_scale, float(a.abs().max()))
    mmodel = hs.load_model(args.model_dir, cpu, matmul_patch=True, sdpa=False)
    tower_diff = 0.0
    for x in inputs[:3]:
        o1 = ref.encode_image(x)
        o2 = mmodel.encode_image(x)
        tower_diff = max(tower_diff, float((o1.patch_tokens - o2.patch_tokens).abs().max()))
    res["patch_embed"] = {
        "inputs": len(inputs),
        "layer_max_abs_diff": layer_diff,
        "layer_max_abs_value": layer_scale,
        "tower_patch_tokens_max_abs_diff": tower_diff,
    }
    del mmodel
    print("patch_embed", res["patch_embed"], flush=True)

    # --- 2. reference outputs on CPU float32 (original conv model)
    ref_hm = hs.Heatmapper(ref, cpu, bf16=False)
    negs_all = hp.NEG_SETS["stuff"]
    refs = []
    t0 = time.perf_counter()
    for it, x in zip(items, pix, strict=True):
        tgt = it["category"]
        negs = hp.filter_negatives(negs_all, it["category"])
        refs.append(ref_hm.run(x, [tgt], negs, use_cache=False))
    res["cpu_fp32_ms_per_image"] = (time.perf_counter() - t0) * 1000 / len(items)
    del ref, ref_hm

    # --- 3. GPU: memory + bf16 and fp32 comparisons
    if not torch.cuda.is_available():
        raise SystemExit("no GPU visible: refusing to continue (no silent CPU fallback)")
    gpu = torch.device("cuda")
    mem0 = sysfs_mem()
    gmodel = hs.load_model(args.model_dir, gpu, matmul_patch=True)
    torch.cuda.synchronize()
    mem1 = sysfs_mem()
    out: dict[str, Any] = {}
    for mode, bf16 in (("bf16", True), ("fp32", False)):
        hm = hs.Heatmapper(gmodel, gpu, bf16=bf16)
        per = []
        for it, x, r in zip(items, pix, refs, strict=True):
            tgt = it["category"]
            negs = hp.filter_negatives(negs_all, it["category"])
            g = hm.run(x, [tgt], negs, use_cache=False)
            per.append(
                {
                    "image_id": it["image_id"],
                    "prob_r": pearson(g["prob"][0], r["prob"][0]),
                    "sim_r": pearson(g["sim"][0], r["sim"][0]),
                    "argmax_same": int(g["sim"][0].argmax()) == int(r["sim"][0].argmax()),
                    "prob_max_abs_diff": float((g["prob"][0] - r["prob"][0]).abs().max()),
                    "cls_cos": float((g["cls"] * r["cls"]).sum()),
                }
            )
        out[mode] = per
        pr = [p["prob_r"] for p in per]
        sr = [p["sim_r"] for p in per]
        print(mode, "prob_r min", min(pr), "sim_r min", min(sr), flush=True)
    res["gpu_vs_cpu"] = out
    # memory after a 4-phrase request
    hm = hs.Heatmapper(gmodel, gpu, bf16=True)
    torch.cuda.reset_peak_memory_stats()
    for _ in range(3):
        hm.run(pix[0], ["dog", "car", "person", "cup"], negs_all, use_cache=False)
    torch.cuda.synchronize()
    mem2 = sysfs_mem()
    res["memory"] = {
        "sysfs_before_load": mem0,
        "sysfs_after_load": mem1,
        "sysfs_after_4phrase": mem2,
        "gtt_delta_load_mb": (mem1["gtt"] - mem0["gtt"]) / 2**20,
        "gtt_delta_total_mb": (mem2["gtt"] - mem0["gtt"]) / 2**20,
        "vram_delta_total_mb": (mem2["vram"] - mem0["vram"]) / 2**20,
        "torch_alloc_mb": torch.cuda.memory_allocated() / 2**20,
        "torch_peak_4phrase_mb": torch.cuda.max_memory_allocated() / 2**20,
        "torch_reserved_mb": torch.cuda.memory_reserved() / 2**20,
    }
    res["device"] = torch.cuda.get_device_name(0)
    res["torch"] = torch.__version__
    print("memory", res["memory"], flush=True)
    Path(args.out).write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
