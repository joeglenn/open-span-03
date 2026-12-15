# Phase 0, H7: text-conditioned heatmaps with TIPSv2 on a ROCm GPU

Measured 2026-12-08. Scripts: `bench/scripts/h7_heatmap/`. Throwaway code, not the product service.

## Setup

| Item | Value |
|---|---|
| GPU | AMD Radeon 8060S (Strix Halo iGPU, unified memory), PyTorch 2.14.1+rocm7.2, transformers 5.11 |
| Models | `google/tipsv2-b14` and `google/tipsv2-l14` (Apache-2.0), loaded from a local snapshot with `trust_remote_code`, `HF_HUB_OFFLINE=1`, `XFORMERS_DISABLED=1` |
| Input | 448x448 (32x32 patch grid), bilinear resize of the JPEG, values in [0, 1] |
| GPU path | bfloat16 autocast; cuDNN/MIOpen disabled; patch embedding = reshape + matrix product (no Conv2d); vision attention via `scaled_dot_product_attention` |
| Heatmap | per target: softmax over {target, negatives} of patch-text cosine / model temperature (0.005), taken at the target; no negatives: raw cosine |
| Patch features | "value": last block's attention replaced by its value path (as in the TIPSv2 zero-shot segmentation demo); "plain": the model's normal patch tokens |
| Prompts | "plain" = the phrase; "photo" = "a photo of a {}."; "tcl" = 9-template ensemble from the TIPSv2 demo (embeddings averaged). Text embeddings are cached per phrase |
| Negative sets | none; `background`; "stuff" = background, wall, floor, ground, sky, ceiling, road, grass, tree, building, table, water (negatives sharing a word with the target are dropped) |
| Python env | the existing ROCm env, nothing installed: `pip freeze | sha256sum` identical before and after (`a30f3e18…c0273c`) |

Data: COCO val2017 (annotations CC BY 4.0), only images whose own licence is CC BY 2.0, CC BY-SA 2.0 or "no known copyright restrictions" (1,279 of 5,000). 400 images fetched; data stays on the inference node, not in git. `h7_data.py` builds the subset (seed 7).

## 1. GPU is used, memory

| Model | Device | GTT used after load | GTT used after 4-phrase requests | VRAM carve-out change | torch peak (4 phrases) |
|---|---|---|---|---|---|
| B/14 | cuda (Radeon 8060S) | +978 MB | +1,752 MB | +0.7 MB | 1,236 MB |
| L/14 | cuda (Radeon 8060S) | +2,016 MB | +3,026 MB | +2.4 MB | 2,561 MB |

GTT is from `/sys/class/drm/card*/device/mem_info_gtt_used` (unified memory, so the model lives in GTT). `/health` of the service also reports `device: cuda`.

## 2. Idle CPU (busy-spin check)

B/14 service, 50 requests, then 60 s idle, then `top -H -b -n 3 -p <pid>` (third sample) and process CPU ticks over 10 s from `/proc/<pid>/stat`.

| Variant | Hottest thread CPU % | Process CPU ticks in 10 s |
|---|---|---|
| no `LD_PRELOAD`, `HSA_OVERRIDE_GFX_VERSION` unset | 0.0 | 0 |
| `LD_PRELOAD` = triton's `libhsa-runtime64.so`, override unset | 0.0 | 0 |
| no `LD_PRELOAD`, `HSA_OVERRIDE_GFX_VERSION=11.0.0` | 0.0 | 0 |

The busy-spin did not reproduce with this workload in any variant (also 0.0 % after a single request). Keeping `LD_PRELOAD` costs nothing; it is still the recommended setting, but this test cannot show that it is needed.

## 3. Patch embedding: matrix product vs convolution (CPU, float32)

4 COCO images + 1 random image, real weights.

| Model | Max abs diff, layer output | Max abs value of layer output | Max abs diff, final patch tokens |
|---|---|---|---|
| B/14 | 1.4e-5 | 7.7 | 3.7e-5 |
| L/14 | 1.9e-5 | 20.3 | 1.5e-5 |

Equal up to float32 rounding.

## 4. bfloat16 GPU vs float32 CPU reference

24 COCO images, target = the image's labelled category, stuff negatives, value features, tcl prompts. GPU: bf16 autocast + matrix-product patch embed + SDPA. Reference: the model's original code (Conv2d, its own attention) in float32 on CPU.

| Model | Mode | Pearson r of prob grid: mean / min | Images with r >= 0.99 | r of raw similarity grid: min | Same argmax patch | Global embedding cosine: min |
|---|---|---|---|---|---|---|
| B/14 | GPU bf16 | 0.99952 / 0.99710 | 24/24 | 0.99945 | 24/24 | 0.99997 |
| B/14 | GPU fp32 | 1.00000 / 1.00000 | 24/24 | 1.00000 | 24/24 | 1.00000 |
| L/14 | GPU bf16 | 0.99988 / 0.99971 | 24/24 | 0.99969 | 23/24 | 0.99997 |
| L/14 | GPU fp32 | 1.00000 / 1.00000 | 24/24 | 1.00000 | 24/24 | 1.00000 |

Target (>= 0.99) met.

## 5. Latency

`POST /v1/heatmap`, 100 requests after 5 warm-up, keep-alive connection, COCO JPEGs (mean 171 KB, 640 px), 12 stuff negatives, cached text embeddings, `format=u8`. "compute" = text + image + similarity inside the service; "recv+decode" = reading the multipart body and decoding the JPEG.

Image-tower micro-benchmark (30 runs, p50), showing the attention change:

| Model | Model's own attention | SDPA | Max abs diff of outputs |
|---|---|---|---|
| B/14 | 34.7 ms | 14.5 ms | 0.006 |
| L/14 | 107.3 ms | 55.3 ms | 0.004 |

All latencies in this section are upper bounds taken on a GPU shared with other work, not idle-GPU numbers.

End to end with SDPA (local client = on the inference node; app host = over the LAN, the app host is on Wi-Fi):

| Model | Client | Phrases | p50 | p95 | Server compute p50 | Recv+decode p50 |
|---|---|---|---|---|---|---|
| B/14 | local | 1 | 21.9 ms | 24.3 ms | 16.2 ms | 4.7 ms |
| B/14 | local | 4 | 22.2 ms | 25.1 ms | 16.2 ms | 4.5 ms |
| B/14 | local, text not cached | 4 | 170 ms | 176 ms | 163 ms | 4.5 ms |
| B/14 | app host | 1 | 90.2 ms | 123 ms | 17.5 ms | 67.4 ms |
| B/14 | app host | 4 | 90.0 ms | 122 ms | 17.6 ms | 66.5 ms |
| L/14 | local | 1 | 62.8 ms | 129 ms * | 56.8 ms | 4.4 ms |
| L/14 | local | 4 | 63.0 ms | 98 ms * | 56.5 ms | 4.8 ms |
| L/14 | local, text not cached | 4 | 359 ms | 400 ms | 353 ms | 4.9 ms |
| L/14 | app host | 4 | 171 ms | 240 ms * | 57.9 ms | 78.0 ms |

\* Other Phase 0 jobs were using the GPU outside the lock during the L/14 runs (GPU busy 70-100 % before our locked runs); the L/14 p95 values are inflated by that. A repeat L/14 run under the same load gave p50 64.8 ms (1 phrase) and 90.8 ms (4 phrases).

Without SDPA (same day, quieter GPU): B/14 local p50 41.9 ms (1 phrase) / 42.7 ms (4 phrases); L/14 local 115 ms / 115 ms; from the app host 202 ms (B/14) and 282 ms (L/14).

Result: B/14 meets the 40 ms target on the node (22 ms p50, 25 ms p95). L/14 does not (about 63 ms p50). From the app host the time is dominated by uploading the JPEG over Wi-Fi (67-112 ms to receive 171 KB); a wired link or smaller frames are needed for 40 ms end to end. The text tower is the expensive part when phrases are new (9 templates x 16 phrases): the product should keep the text-embedding cache.

## 6. Contention with the fast decision model

Beat = one new frame + 4 yes/no asks to the fast VLM (`max_tokens=1`, `cache_prompt=true`, thinking off). "With" = one B/14 or L/14 heatmap request (1 phrase, 12 negatives) per beat, sent at the same time. 2 rounds x 40 beats per mode, alternating. `/health` and `/props` checked before and after every run: model `Qwen3.5-2B-Q4_K_M.gguf` throughout, never changed. ComfyUI queue empty before and after every run.

| Run | Model | Client | GPU busy before (other jobs) | Alone beats/s | With heatmap beats/s | Loss | Heatmap p50 during run |
|---|---|---|---|---|---|---|---|
| 1 | B/14 | local | not sampled | 2.42 | 2.52 | -4 % (none) | 33 ms |
| 1 | B/14 | app host | not sampled | 1.27 | 1.10 | 13 % | 180-275 ms |
| 1 | L/14 | local | not sampled | 0.90 | 1.03 | -14 % (none) | 118-141 ms |
| 2 | B/14 | local | 77-100 % | 1.12 | 1.05 | 5.9 % | 31-44 ms |
| 2 | B/14 | app host | 76-98 % | 0.35 | 0.26 | 24 % | 400-510 ms |
| 2 | L/14 | local | 82-100 % | 1.09 | 1.03 | 6.1 % | 127 ms |
| 2 | L/14 | app host | 69-97 % | 0.41 | 0.52 | -28 % (none) | 410 ms |

Round-to-round spread inside one run is up to 25 %, larger than the effect. In the cleanest run (B/14, local, run 1: ask p50 97 ms) no loss was measurable. Locally, both models stay under the 15 % target in every run (at most 6.1 % loss). Runs from the app host are dominated by Wi-Fi upload time and other GPU users. This needs a repeat on an otherwise idle GPU (see "Not measured").

## 7. Pointing game and boxes

300 (image, category) pairs, one instance of the category in the image, 100 per COCO size class (small < 32^2 px, medium < 96^2, large), all 80 categories. Pointing hit = centre of the argmax patch inside the box. Box hit = IoU >= 0.3 between the ground-truth box and the bounding box of the 8-connected component holding the argmax after min-max normalising and thresholding at 0.5 (on the 32x32 grid / on a 4x bilinear upsample).

Pointing accuracy (all / small / medium / large):

| Model | Features | Prompts | Negatives | All | Small | Medium | Large |
|---|---|---|---|---|---|---|---|
| B/14 | plain | plain | none | 0.43 | 0.20 | 0.48 | 0.62 |
| B/14 | plain | tcl | none | 0.51 | 0.26 | 0.58 | 0.68 |
| B/14 | plain | tcl | stuff | 0.52 | 0.23 | 0.55 | 0.79 |
| B/14 | value | tcl | none | 0.52 | 0.19 | 0.58 | 0.79 |
| B/14 | value | tcl | background | 0.55 | 0.23 | 0.62 | 0.81 |
| B/14 | value | photo | stuff | 0.60 | 0.32 | 0.60 | 0.87 |
| B/14 | value | tcl | stuff | **0.61** | 0.32 | 0.65 | 0.85 |
| L/14 | plain | plain | none | 0.34 | 0.11 | 0.30 | 0.61 |
| L/14 | plain | tcl | none | 0.50 | 0.22 | 0.52 | 0.76 |
| L/14 | plain | tcl | stuff | 0.60 | 0.32 | 0.63 | 0.85 |
| L/14 | value | tcl | none | 0.45 | 0.16 | 0.52 | 0.67 |
| L/14 | value | tcl | background | 0.67 | 0.39 | 0.74 | 0.89 |
| L/14 | value | photo | stuff | **0.69** | 0.39 | 0.78 | 0.91 |
| L/14 | value | tcl | stuff | 0.65 | 0.34 | 0.70 | 0.92 |

Connected-component box, IoU >= 0.3 rate (32x32 grid / 128x128 upsample):

| Model | Features / prompts | Negatives | All | Small | Medium | Large |
|---|---|---|---|---|---|---|
| B/14 | value / tcl | none | 0.29 / 0.30 | 0.03 / 0.01 | 0.17 / 0.18 | 0.67 / 0.72 |
| B/14 | value / tcl | background | 0.41 / 0.39 | 0.10 / 0.07 | 0.36 / 0.33 | 0.77 / 0.76 |
| B/14 | value / tcl | stuff | 0.47 / 0.49 | 0.18 / 0.22 | 0.50 / 0.49 | 0.74 / 0.75 |
| L/14 | value / tcl | none | 0.24 / 0.24 | 0.01 / 0.00 | 0.12 / 0.13 | 0.58 / 0.60 |
| L/14 | value / tcl | background | 0.41 / 0.43 | 0.11 / 0.11 | 0.36 / 0.41 | 0.77 / 0.76 |
| L/14 | value / tcl | stuff | **0.51 / 0.54** | 0.21 / 0.21 | 0.49 / 0.55 | 0.83 / 0.86 |
| L/14 | value / photo | stuff | 0.47 / 0.50 | 0.17 / 0.17 | 0.46 / 0.51 | 0.79 / 0.81 |

Findings: negatives help (L/14 value/tcl: 0.45 -> 0.65 pointing, 0.24 -> 0.51 boxes); "background" alone hurts with plain features but helps with value features; value features + prompt ensemble + stuff negatives is the best or near-best setting for both models. Small objects (under 32x32 px in a 640 px frame, under one patch at 448) are mostly missed by both. Whole run time on the GPU (300 + 100 frames, 18 settings): B/14 12 s, L/14 30 s.

## 8. Keeping frames without the target dark

Per frame, scores were collected on the 300 positives and on 100 negatives (an image plus a COCO category absent from it; random category). The threshold is set on 50 calibration negatives (their maximum, or their 90th percentile) and the false-heat rate is measured on the other 50 negatives. Value features, tcl prompts.

| Model | Score | AUC (300 pos vs 100 neg) | Threshold = max of calib. | False heat on 50 test negatives | Positives lit | Threshold = p90 of calib. | False heat | Positives lit |
|---|---|---|---|---|---|---|---|---|
| B/14 | max patch cosine | 0.82 | 0.110 | 0 % | 14 % | 0.085 | 6 % | 52 % |
| B/14 | global-embedding cosine | 0.88 | 0.103 | 2 % | 49 % | 0.093 | 8 % | 60 % |
| B/14 | max prob, stuff negatives | 0.86 | 0.992 | 4 % | 50 % | 0.884 | 20 % | 76 % |
| L/14 | max patch cosine | 0.89 | 0.092 | 0 % | 52 % | 0.084 | 8 % | 69 % |
| L/14 | global-embedding cosine | 0.89 | 0.094 | 0 % | 39 % | 0.065 | 8 % | 72 % |
| L/14 | max prob, background | 0.95 | 1.000 | 0 % | 49 % | 0.958 | 10 % | 89 % |
| L/14 | max prob, stuff negatives | **0.95** | 0.941 | **2 %** | **78 %** | 0.808 | 10 % | 87 % |

Plain min-max normalisation lights every frame (100 % false heat by construction), and a range floor on the similarity spread separates poorly (AUC 0.65-0.70).

Proposed rule: compute the target's probability grid against the stuff negatives; if its maximum is below a calibrated threshold (L/14: 0.94, B/14: 0.99, i.e. the maximum seen on frames without the target) send an all-zero grid; otherwise send the probability grid as is (it is already in [0, 1]), quantised to uint8. Measured: 2 % false heat on 50 negatives with 78 % of positives lit (L/14); 4 % / 50 % (B/14). The thresholds come from 50 COCO frames and should be re-checked on camera footage.

## Recommendation

- **Encoder: L/14 for quality, B/14 to meet 40 ms.** L/14 is better on every quality measure here (pointing 0.65-0.69 vs 0.61, boxes 0.54 vs 0.49, dark-frame AUC 0.95 vs 0.86 and 78 % vs 50 % of positives lit at about 2-4 % false heat) but takes about 57 ms of GPU time per frame against the 40 ms target; B/14 takes 16 ms (22 ms end to end on the node). Heatmaps run only for asks with a target and a positive state, so I recommend L/14 by default if the gate accepts about 65 ms per heatmap, and B/14 otherwise (and as the setting for smaller GPUs).
- **Negative prompts:** the 12-word "stuff" set (background, wall, floor, ground, sky, ceiling, road, grass, tree, building, table, water), dropping any that share a word with the target.
- **Also adopt:** value-attention patch features, the 9-template prompt ensemble with a text-embedding cache, SDPA attention, the matrix-product patch embedding with MIOpen disabled, bfloat16 autocast.

## Not measured / caveats

- Contention on an idle GPU: other Phase 0 jobs used the GPU outside the lock during most runs, so the beats/s numbers are noisy (round-to-round spread up to 25 %). Locally the measured loss is at most 6 %; repeat with nothing else running before Gate G0.
- The busy-spin was not reproduced, so the benefit of `LD_PRELOAD` is unproven here (it causes no harm).
- Only 448 px input. The TIPSv2 demo uses larger inputs for segmentation; small objects would likely benefit but cost more time.
- The JPEG upload from the app host goes over Wi-Fi; wired-network latency was not measured.
- The dark-frame thresholds were calibrated on 50 COCO frames with random absent categories, not on camera footage or hard negatives (similar-looking objects).
- Idle memory unloading was not implemented or measured.
