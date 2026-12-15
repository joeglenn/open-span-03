# Phase 0, perception round 2: instance models, heatmap resolution, counts, trackers, retrieval

Measured 2026-12-09 on the inference node (AMD Radeon 8060S, gfx1151, unified memory; PyTorch 2.14.1+rocm7.2, transformers 5.11, triton 3.8; llama.cpp v1.1.1 Vulkan build). Scripts: `bench/scripts/h10_perception/` (one-command latency rerun: `run_latency.sh`; tables: `p2_report.py`). One CSV per table in `docs/benchmarks/data/perception2-*.csv`.

**Read the latencies as upper bounds.** Another accuracy run used the GPU during the whole round (GPU busy 20-100 % before most timed blocks). Every timed block held the shared GPU lock, but the other job does not take it. The maintainer reruns `run_latency.sh` on an idle GPU. Quality numbers do not depend on load.

## Setup

| Item | Value |
|---|---|
| Pointing set | H7 set reused (`h7_heatmap/h7_data.py`): 300 COCO val2017 (image, category) pairs with exactly one instance, 100 per size class (small < 32² px, medium < 96², large), plus 100 negatives (category absent: 50 calibration, 50 test) |
| Count set | new, `p2_counts.py`: 176 (image, category) pairs, 15 per true count 0-9, 11 for count 10 (all that exist), 15 for 11+; same licence filter as H7; no crowd boxes; every instance ≥ 8×8 px; "dining table" excluded; no image shared with H7 |
| Point hit | predicted point inside the GT box: heatmap argmax / centre of the top-scoring box / first box / first point |
| IoU ≥ 0.3 / 0.5 | top (or first) box vs GT; for heatmaps the connected component around the argmax (H7 rule) |
| Negatives | "own rule" = the model's own rejection (no box; detectors: no box above its usual threshold). Presence score = grid max / top box score / WeVisOne 1 - P(`none`) after `<box>` / Molmo point confidence. Threshold = max over 50 calibration negatives, false positives counted on 50 test negatives |
| Counts | exact and within-1 after capping at 11. Detectors pick a score threshold on the even half (A) and are scored on the odd half (B, n = 88); every model is shown on B, models without a threshold also on all 176 |
| Latency | 30 calls after 2-3 warm-ups, one at a time, GPU lock held per block; per call = one image, one phrase (detectors: 80-class vocabulary set once), JPEG decode included |
| Python env | the existing ROCm env, nothing installed into it: `pip freeze \| sha256sum` = `a30f3e18…c0273c` before and after (see "Incidents" for the one auto-install that had to be undone) |

## 1. Pointing and boxes by size class

Prompt per model: TIPSv2 = value features + 9-template ensemble + 12 stuff negatives (H7 best); WeVisOne = its own templates (`Locate all the instances that match the following description: X.` / `point to: X`); OWLv2 = `a photo of a X`; YOLOE / YOLO-World / WeDetect = 80 COCO names as a fixed vocabulary (WeDetect in Chinese, as shipped), box of the queried class; Molmo3 = `Point to the X.`

| Model / setting | point all | point small | point medium | point large | IoU≥0.3 all | IoU≥0.3 small | IoU≥0.3 medium | IoU≥0.3 large | IoU≥0.5 all | IoU≥0.5 small | IoU≥0.5 medium | IoU≥0.5 large |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| TIPSv2-B/14 448 px (baseline) | 0.61 | 0.32 | 0.65 | 0.85 | 0.47 | 0.18 | 0.50 | 0.74 | 0.32 | 0.06 | 0.28 | 0.62 |
| TIPSv2-B/14 672 px | 0.66 | 0.39 | 0.68 | 0.91 | 0.49 | 0.21 | 0.48 | 0.78 | 0.35 | 0.12 | 0.25 | 0.69 |
| TIPSv2-B/14 896 px | 0.64 | 0.33 | 0.71 | 0.89 | 0.50 | 0.25 | 0.48 | 0.78 | 0.37 | 0.14 | 0.32 | 0.65 |
| TIPSv2-B/14 448 + crop-zoom ×2 | 0.69 | 0.44 | 0.72 | 0.91 | 0.44 | 0.32 | 0.59 | 0.41 | 0.29 | 0.17 | 0.43 | 0.26 |
| TIPSv2-B/14 448 + crop-zoom ×3 | 0.67 | 0.40 | 0.70 | 0.90 | 0.38 | 0.35 | 0.54 | 0.25 | 0.23 | 0.19 | 0.37 | 0.12 |
| TIPSv2-L/14 448 px | 0.65 | 0.34 | 0.70 | 0.92 | 0.51 | 0.21 | 0.49 | 0.83 | 0.37 | 0.07 | 0.35 | 0.68 |
| TIPSv2-L/14 672 px | 0.72 | 0.43 | 0.79 | 0.95 | 0.54 | 0.27 | 0.52 | 0.82 | 0.37 | 0.13 | 0.32 | 0.67 |
| TIPSv2-L/14 896 px | 0.72 | 0.45 | 0.80 | 0.92 | 0.53 | 0.29 | 0.46 | 0.84 | 0.38 | 0.16 | 0.32 | 0.67 |
| TIPSv2-L/14 448 + crop-zoom ×2 | 0.75 | 0.48 | 0.83 | 0.93 | 0.52 | 0.26 | 0.63 | 0.67 | 0.31 | 0.16 | 0.43 | 0.35 |
| TIPSv2-L/14 448 + crop-zoom ×3 | 0.76 | 0.54 | 0.80 | 0.93 | 0.43 | 0.33 | 0.64 | 0.33 | 0.24 | 0.18 | 0.39 | 0.15 |
| WeVisOne-VL-2B, 1024 img tokens, first box | 0.86 | 0.75 | 0.87 | 0.96 | 0.84 | 0.74 | 0.85 | 0.92 | 0.80 | 0.67 | 0.83 | 0.90 |
| WeVisOne-VL-2B, 256 img tokens, first box | 0.84 | 0.67 | 0.89 | 0.95 | 0.83 | 0.67 | 0.90 | 0.93 | 0.78 | 0.59 | 0.83 | 0.92 |
| WeVisOne-VL-2B, 1024 tokens, point prompt | **0.91** | **0.83** | **0.93** | **0.98** | | | | | | | | |
| OWLv2-B/16 ensemble 960 px fp32 | 0.86 | 0.74 | 0.90 | 0.95 | **0.86** | **0.75** | 0.90 | 0.92 | **0.82** | **0.70** | 0.87 | 0.89 |
| OWLv2-B/16 ensemble 960 px bf16 | 0.87 | 0.73 | 0.91 | 0.96 | 0.85 | 0.74 | 0.89 | 0.93 | 0.82 | 0.69 | 0.87 | 0.90 |
| WeDetect-Base 640 | 0.84 | 0.67 | 0.91 | 0.95 | 0.82 | 0.67 | 0.88 | 0.90 | 0.78 | 0.59 | 0.86 | 0.89 |
| WeDetect-Large 1280 | 0.88 | 0.76 | 0.92 | 0.95 | 0.85 | 0.75 | 0.89 | 0.92 | 0.81 | 0.69 | 0.85 | 0.89 |
| YOLOE-26s-seg 640 | 0.68 | 0.48 | 0.74 | 0.81 | 0.65 | 0.49 | 0.70 | 0.76 | 0.61 | 0.43 | 0.66 | 0.74 |
| YOLOE-26l-seg 640 | 0.75 | 0.62 | 0.76 | 0.88 | 0.73 | 0.63 | 0.73 | 0.83 | 0.68 | 0.53 | 0.72 | 0.79 |
| YOLOE-26l-seg 1280 | 0.75 | 0.65 | 0.77 | 0.83 | 0.73 | 0.67 | 0.75 | 0.77 | 0.64 | 0.61 | 0.73 | 0.59 |
| YOLOE-26x-seg 640 | 0.76 | 0.62 | 0.80 | 0.85 | 0.75 | 0.63 | 0.80 | 0.81 | 0.72 | 0.59 | 0.78 | 0.79 |
| YOLOE-26l-seg prompt-free 640 | 0.58 | 0.50 | 0.58 | 0.65 | 0.55 | 0.49 | 0.56 | 0.60 | 0.51 | 0.41 | 0.54 | 0.59 |
| YOLO-World v2 (yolov8x-worldv2) 640 | 0.77 | 0.64 | 0.81 | 0.86 | 0.76 | 0.65 | 0.80 | 0.83 | 0.71 | 0.58 | 0.77 | 0.79 |
| Molmo3-4B, 8 crops, first point | 0.85 | 0.77 | 0.85 | 0.93 | | | | | | | | |
| LLMDet-large (partial, 161 of 400, see §8) | 0.25 | 0.07 | 0.56 | – | 0.11 | 0.04 | 0.23 | – | 0.02 | 0.00 | 0.07 | – |

- The B/14 448 row reproduces the H7 result (0.61 / 0.32), so the harness matches phase0-heatmap.
- Resolution helps the heatmap a little: L/14 672 px gives +0.07 pointing, +0.09 on small targets. 896 px gives no more than 672 px.
- Crop-and-zoom (a second 448 px pass on a square crop of side min(W,H)/2 around the first peak) gives B/14 small pointing 0.32 → 0.44 and L/14 0.34 → 0.48. Its box gets worse on large objects, because the crop cuts them, so use the zoomed box only when the first-pass component is small.
- Every instance model except YOLOE-26s and the prompt-free YOLOE beats every heatmap setting on small targets: point hit 0.62-0.83 against 0.32-0.54, and box IoU ≥ 0.5 0.53-0.70 against 0.06-0.19.
- WeVisOne's coordinate tokens survive the GGUF conversion and the chat template. `<0>`..`<1000>`, `<ref>`, `<box>`, `<point>` and `<OBJ>` are single tokens in the server's vocabulary, and the parsed boxes land on the objects. The plain-text fallback was not needed.

## 2. Frames without the target (100 negatives)

| Model / setting | own rule: negatives with a box | own rule: positives with a box | AUC (presence score) | FP on 50 test negatives at max-of-calibration threshold | positives kept at that threshold |
|---|---|---|---|---|---|
| TIPSv2-B/14 448 / 672 / 896 | – | – | 0.86 / 0.87 / 0.88 | 0.04 / 0.08 / 0.08 | 0.50 / 0.63 / 0.60 |
| TIPSv2-L/14 448 / 672 / 896 | – | – | 0.95 / 0.95 / 0.95 | 0.02 / 0.02 / 0.02 | 0.78 / 0.75 / 0.76 |
| WeVisOne-VL-2B 1024 tok | 0.03 | 0.95 | 0.98 | 0.06 | 0.95 |
| WeVisOne-VL-2B 256 tok | 0.05 | 0.93 | 0.97 | 0.04 | 0.91 |
| OWLv2 fp32 (score ≥ 0.1) | 0.04 | 0.96 | 0.98 | 0.02 | 0.91 |
| OWLv2 bf16 (score ≥ 0.1) | 0.04 | 0.95 | 0.98 | 0.04 | 0.91 |
| WeDetect-Base (≥ 0.3) | 0.00 | 0.80 | 0.96 | 0.00 | 0.88 |
| WeDetect-Large (≥ 0.3) | 0.00 | 0.84 | 0.97 | 0.02 | 0.87 |
| YOLOE-26s / 26l / 26x 640 (≥ 0.25) | 0.01 / 0.01 / 0.01 | 0.67 / 0.77 / 0.79 | 0.88 / 0.92 / 0.92 | 0.04 / 0.02 / 0.04 | 0.77 / 0.82 / 0.83 |
| YOLOE-26l 1280 (≥ 0.25) | 0.02 | 0.74 | 0.92 | 0.00 | 0.67 |
| YOLOE-26l prompt-free | 0.01 | 0.56 | 0.81 | 0.02 | 0.63 |
| YOLO-World v2 (≥ 0.25) | 0.02 | 0.76 | 0.92 | 0.04 | 0.82 |
| Molmo3-4B | 0.01 | 0.93 | 0.96 | 0.02 | 0.93 |

WeVisOne answers `<box>none</box>` on 97 % of negatives with the detection prompt, and that rejection is usable as is. The YOLO family rarely fires on negatives, but at its default threshold it also misses 21-33 % of positives. All rates are on 50-100 COCO frames with random absent categories, not hard negatives.

## 3. Counts (176 pairs)

| Model | half | n | exact | within 1 | MAE | exact @0 | @1-3 | @4-6 | @7-10 | @11+ |
|---|---|---|---|---|---|---|---|---|---|---|
| Baseline: fast VLM (Qwen3.5-2B Q4_K_M, count ask, logit-bias readout, 64-256 img tokens) | B | 88 | 0.33 | 0.52 | 2.41 | 0.88 | 0.59 | 0.13 | 0.00 | 0.86 |
| Baseline, all | all | 176 | 0.31 | 0.48 | 2.55 | 0.87 | 0.58 | 0.07 | 0.00 | 0.80 |
| WeVisOne-VL-2B 1024 tok, detection prompt, count = boxes | B | 88 | **0.57** | **0.80** | **0.98** | 1.00 | 0.77 | 0.57 | 0.29 | 0.57 |
| same, all | all | 176 | 0.54 | 0.82 | 0.99 | 1.00 | 0.67 | 0.47 | 0.34 | 0.67 |
| WeVisOne-VL-2B 1024 tok, `count_box` prompt | B | 88 | 0.48 | 0.78 | 1.02 | 0.25 | 0.82 | 0.57 | 0.21 | 0.43 |
| WeVisOne-VL-2B 256 tok, `count_box` prompt | B | 88 | 0.42 | 0.74 | 1.22 | 0.50 | 0.73 | 0.43 | 0.18 | 0.29 |
| Molmo3-4B, `Point to all the Xs.` | B | 88 | 0.53 | 0.73 | 1.22 | 1.00 | 0.73 | 0.39 | 0.39 | 0.43 |
| WeDetect-Base (score ≥ 0.25 from half A) | B | 88 | 0.49 | 0.69 | 1.24 | 1.00 | 0.64 | 0.39 | 0.29 | 0.57 |
| WeDetect-Large (≥ 0.35) | B | 88 | 0.49 | 0.72 | 1.50 | 1.00 | 0.68 | 0.52 | 0.18 | 0.43 |
| YOLOE-26l 640 (≥ 0.1) | B | 88 | 0.40 | 0.67 | 1.61 | 1.00 | 0.45 | 0.35 | 0.21 | 0.43 |
| YOLOE-26x 640 (≥ 0.1) | B | 88 | 0.39 | 0.66 | 1.58 | 1.00 | 0.64 | 0.26 | 0.11 | 0.43 |
| YOLO-World v2 (≥ 0.1) | B | 88 | 0.34 | 0.72 | 1.68 | 1.00 | 0.41 | 0.26 | 0.14 | 0.43 |
| OWLv2 fp32 (≥ 0.35) | B | 88 | 0.32 | 0.49 | 3.36 | 1.00 | 0.59 | 0.17 | 0.07 | 0.14 |

- No model reaches the project's 80 % exact-count bar. The best, WeVisOne with its detection prompt, has 0.57 exact and 0.80 within 1, against 0.33 / 0.52 for today's fast-VLM count readout. The baseline never got a count of 7-10 right.
- WeVisOne's own `count_box` prompt hallucinates boxes for absent categories (boxes on 13 of 15 zero-count pairs). Count with the detection prompt, which says `none` on all 15.
- The count set is hard on purpose: crowded COCO scenes with many small instances. The exact numbers compare models; they are not an expected camera accuracy.

## 4. Latency (upper bounds, GPU shared)

Per call: one image and one phrase. Locked blocks of 30 calls (Molmo3: 10). "Busy before" = the GPU's busy % sampled just before the lock, i.e. other users' load (my own previous run also shows up in it when blocks follow each other).

| Model / setting | p50 ms | p95 ms | torch peak MB | GPU busy % before |
|---|---|---|---|---|
| TIPSv2-B/14 448 | 18.9 | 24.4 | 982 | 65 |
| TIPSv2-B/14 672 / 896 | 39.9 / 79.6 | 58.3 / 126.9 | 1019 / 1066 | 74 / 87 |
| TIPSv2-B/14 448 + crop-zoom ×2 | 35.9 | 76.5 | 982 | 94 |
| TIPSv2-L/14 448 | 59.6 | 62.0 | 2509 | 93 |
| TIPSv2-L/14 672 / 896 | 122.6 / 405.6 | 192.5 / 456.6 | 2570 / 2623 | 94 / 97 |
| TIPSv2-L/14 448 + crop-zoom ×2 | 148.3 | 229.4 | 2509 | 100 |
| WeVisOne-VL-2B Q8_0, 256 img tokens (284 prompt tokens) | 360.6 | 443.3 | (llama.cpp) | 24 |
| WeVisOne 576 / 1024 / 1960 tokens | 640 / 1200 / 2593 | 811 / 1315 / 2757 | | 25 / 20 / 83 |
| OWLv2 fp32 960 px | 601.8 | 678.8 | 803 | 11 |
| OWLv2 bf16 960 px | **81.8** | 136.7 | 943 | 12 |
| YOLOE-26s / 26l / 26x 640 | **16.4 / 38.3 / 62.2** | 56.9 / 60.3 / 158.1 | 183 / 283 / 493 | 6 / 71 / 79 |
| YOLOE-26l 1280 | 116.1 | 234.4 | 616 | 80 |
| YOLOE-26l prompt-free 640 | 27.5 | 56.9 | 497 | 20 |
| YOLO-World v2 640 | 26.1 | 37.6 | 429 | 6 |
| WeDetect-Base 640 / Large 1280 (fp32) | 160.9 / 1287.7 | 198.7 / 1377.6 | 573 / 1710 | 8 / 43 |
| Molmo3-4B bf16, 8 crops | 1774.6 | 2423.6 | 10282 | 79 |
| SAM 2.1-tiny propagation, per frame, 1 / 8 objects | 106 / 421 | 137 / 758 | 700 | 59 / 85 |
| ByteTrack update (CPU), 1-23 boxes | 0.2-3.4 | 0.3-4.5 | – | – |

GPU memory: the whole GPU's GTT was 21.7-32.4 GB in use during these runs. Most of it belongs to other servers, so the "torch peak" column is the per-model figure.

Load times after the first run (files cached): YOLO models 0.1 s, OWLv2 1.5 s, Molmo3 2.9 s, WeDetect 4.5-6.7 s.

## 5. Tracker (3 clips, 5 fps, 12 s each)

Clips from the bench set: pedestrians crossing (720×1280, about 23 detections per frame), road accident CCTV (320×240, about 1.4), cars passing (1280×720, about 0.9). The detector is YOLOE-26l with a 7-class vocabulary on every frame, which also serves as the re-detection reference. There is no ground-truth track data, so "ID kept" = share of tracks alive at one detection that keep their ID at the next.

| Clip | ByteTrack 5 Hz: IoU pred vs re-det (≥ 0.7) / ID kept | ByteTrack 1 Hz (Kalman coasts 1 s): IoU (≥ 0.7) / ID kept | SAM 2.1-tiny, box prompt, +1 s: IoU vs re-det (≥ 0.7) |
|---|---|---|---|
| pedestrians | 0.92 (98 %) / 0.95 | 0.80 (80 %) / 0.82 | 0.92 (95 %) [rerun 6 s: 0.93] |
| CCTV | 0.90 (100 %) / 0.92 | too few tracks (2 pairs) | 0.81 (88 %) [rerun: 0.71] |
| cars | 0.99 (100 %) / 0.87 | 0.99 (100 %, 5 pairs) / 0.60 | 0.00 (the cars leave the frame within 1 s) |

- ByteTrack (the ultralytics implementation) costs 0.2-3.4 ms per update on the CPU, so the tracker's time does not matter.
- With detections at 1 Hz, Kalman coasting keeps the IoU ≥ 0.7 rule (0.80 mean) on walking people, but IDs survive only 82 % of hand-overs.
- YOLOE-26l at about 20-40 ms is cheap enough to detect on every frame at 5 fps. That keeps IoU 0.90-0.99 and IDs at 87-95 %.
- SAM 2.1-tiny follows objects well (0.92-0.93 on people) but costs about 106 ms per frame for one object and 421 ms for eight (measured with the GPU 59-85 % busy). That fails the ≤ 30 ms track-step target.

## 6. Keyframe retrieval (text → image)

576 images (H7 + count set), queries = the first COCO caption of each image, R@k over the whole gallery. Per-image embedding time is unlocked, with the GPU 83-100 % busy.

| Embedder | R@1 | R@5 | R@10 | ms per image (unlocked) | Route |
|---|---|---|---|---|---|
| TIPSv2-L/14 global, 448 | **0.809** | 0.958 | 0.984 | 269 | PyTorch (already in the perception service) |
| TIPSv2-B/14 global, 448 | 0.781 | 0.962 | 0.986 | 124 | PyTorch |
| EmbeddingGemma 2 Q8_0 + mmproj (llama.cpp `/v1/embeddings`, image parts) | 0.774 | 0.958 | 0.986 | 94 | llama.cpp |
| Mistral-Multimodal-Embed-1B (bf16) | 0.757 | 0.950 | 0.981 | 350 | PyTorch, `trust_remote_code` |

- EmbeddingGemma 2's image path works end to end through llama.cpp v1.1.1 (`{"content":[{"type":"image_url",...}]}` inputs; queries with `task: search result | query: `).
- No embedder beats the TIPSv2 global embedding, which comes for free with the heatmap, so the adopt rule set beforehand (+10 R@1) fails for both candidates. On this small, easy gallery R@5 is about 0.95-0.96 for all of them. Camera keyframes, which are near-duplicates, were not tested.

## 7. Models: runs on this GPU, what it needed, licence

| Model @ revision | Runs here? | What it needed | Licence (weights / code), as verified in the research file and on the cards |
|---|---|---|---|
| google/tipsv2-b14, -l14 | yes | nothing new | Apache-2.0 / Apache-2.0 |
| tencent/WeVisOne-VL-2B via mradermacher GGUF @4e19f8d5 (Q8_0 + mmproj f16) | yes (llama-server, Vulkan) | nothing new; own prompt templates | Apache-2.0 (with Qwen3-VL Apache component) / Apache-2.0 |
| google/owlv2-base-patch16-ensemble @cfd3195b | yes | nothing new; bf16 is 7× faster at equal quality | Apache-2.0 / Apache-2.0 |
| iSEE-Laboratory/llmdet_large @bec37f29 | runs, results wrong | see §8 | Apache-2.0 / Apache-2.0 |
| omlab/omdet-turbo-swin-tiny-hf @0baefcd0 | not run | needs `timm`; with it installed, transformers 5.11 tried to fetch the backbone config from the Hub in offline mode | Apache-2.0 / Apache-2.0 |
| ultralytics YOLOE-26 s/l/x-seg, -26l-seg-pf, yolov8x-worldv2 (assets v8.4.0) | yes | `ultralytics` 8.4.231 + `ultralytics-thop`, `polars`, `lap`, `clip` (ultralytics fork), `ftfy`, `wcwidth` in a separate `--target` dir; `YOLO_AUTOINSTALL=False` is mandatory | AGPL-3.0 / AGPL-3.0 (YOLO-World upstream GPL-3.0) |
| fushh7/WeDetect @3b9d0670 (base, large) + XLM-R base/large configs | yes | WeChatCV/WeDetect code @42c34c67 (its mmdet-free `deploy/test_coco_pytorch.py`), imported from a separate checkout; the .pth pickles mmengine objects, so the adapter re-saves only the `state_dict` | GPL-3.0 (HF tag) / GitHub licence not detected by the API |
| allenai/Molmo3-4B @652d8f81 | yes | nothing new (bf16, SDPA, 8 crops) | Apache-2.0 tag; card: research/educational use, trained on non-commercial datasets |
| tiiuae/Falcon-Perception @54916b3d (RL) | ran, then dropped | `pycocotools` (separate dir) | Apache-2.0 / Apache-2.0 (anyup.py derived from CC-BY-4.0 code) |
| facebook/sam2.1-hiera-tiny @de431c40 | yes | nothing new (transformers `Sam2Video`, streaming) | Apache-2.0 / Apache-2.0 |
| mistralai/Mistral-Multimodal-Embed-1B @bfdaf7bd | yes | nothing new | Apache-2.0 / Apache-2.0 |
| ggml-org/embeddinggemma-2-GGUF @6ea3e3a3 | yes (llama-server `--embedding`) | nothing new | Apache-2.0 per card (Gemma 4 licence link) |
| facebook/sam3, facebook/sam3.1 | sam3: yes (§9); sam3.1: not run | first gated; access granted later. sam3: nothing new (transformers `Sam3Model`). sam3.1: only an official-repo `.pt` checkpoint, see §9 | SAM License |

## 8. Steps that failed, were dropped or were skipped

- **T0 FlexAttention probe: passed.** A trivial Triton kernel ran (0.7 s first call). `torch.compile(flex_attention)` with a causal block mask (B 1, H 16, S 4096, D 128, bf16) matched SDPA to 0.0039 max abs with the default kernel options (first call 4.0 s, then 7.0 ms against SDPA 3.1 ms) and with the safe options BLOCK 64 / num_stages 1 (1.7 s, 4.4 ms). No hang, no error.
- **T4 Falcon-Perception: ran, then dropped by the stop rule.**
  - It loads in 7 s. The first call took 150 s (compile), then 5.7-8.5 s per image at max dimension 768 with the GPU fully loaded by other jobs. The boxes were right on the 4 positives tried, and the 2 negatives returned nothing.
  - During its first call a GPU reset happened (see Incidents).
  - The rule (stop if p50 > 600 ms at 768 px) and the reset risk to other users' servers ended the step. No quality table, no locked latency.
- **LLMDet-large: dropped.** Through transformers 5.11 (MM-GroundingDINO, `disable_custom_kernels=True`) its top boxes are systematically shifted and too large. The same happens on the CPU in fp32, so it is not a ROCm problem. Pointing was 0.25 on the first 161 items, and it took about 5 s per image at 800 px (bf16 4 s; 1.4-1.9 s at 512 px). The run was stopped. The cause (checkpoint vs current transformers code) was not investigated.
- OmDet-Turbo: not run (see §7).
- LocateAnything-3B and Rex-Omni: not run (out of time).
- SAM 3 / 3.1: gated during the round; SAM 3 added afterwards (§9), SAM 3.1 not run.
- Molmo3 at 24 crops: not run.
- WeVisOne at 576 tokens: latency only.

## 9. SAM 3 (added 2026-12-09, after access was granted)

`facebook/sam3` @3c879f39826c through transformers 5.11's own `Sam3Model` /
`Sam3Processor` (image mode, the category name as the text prompt; adapter `sam3` in
`p2_detectors.py`, same pointing, negative and count rules as the other detectors; score
= detection x presence, boxes from `post_process_instance_segmentation`, masks computed
but not scored). Nothing installed: the conda env's `pip freeze` checksum is still
`a30f3e18…c0273c`. Quality runs in bf16 autocast; every run held the GPU lock and was
my only GPU job, but the other accuracy benchmark kept the GPU 82-100 % busy, so the
latencies are upper bounds (OWLv2's rows were timed at 11-12 % busy).

| Measure | SAM 3, bf16 | OWLv2 bf16 (same tables) |
|---|---|---|
| Point hit small / medium / large / all | **0.80** / 0.92 / 0.98 / 0.90 | 0.73 / 0.91 / 0.96 / 0.87 |
| IoU >= 0.3 small / all | **0.81** / 0.88 | 0.74 / 0.85 |
| IoU >= 0.5 small / all | **0.74** / 0.84 | 0.69 / 0.82 |
| Absent target: negatives with a box (own rule: score >= 0.5) | **0.01** (positives with a box 0.89) | 0.04 at its 0.1 (0.95) |
| Presence AUC / FP on 50 test negatives at the calibrated threshold | 0.98 / 0.02 | 0.98 / 0.04 |
| Counts, half B (n 88): exact / within 1 / MAE (threshold 0.6 chosen on half A) | **0.58 / 0.74 / 1.05** | 0.32 / 0.47 / 3.31 |
| Counts exact @0 / 1-3 / 4-6 / 7-10 / 11+ | 1.00 / 0.77 / 0.61 / 0.32 / 0.43 | 1.00 / 0.55 / 0.22 / 0.07 / 0.14 |
| Latency p50 / p95, one image + one phrase | 671 / 725 ms (bf16, GPU 90 % busy before); fp32 3235 / 3357 ms (n 10, 82 %) | 82 / 137 ms (12 %) |
| torch peak GPU memory | 5569 MB bf16, 4528 MB fp32 | 943 MB |
| Load | 3.4-6.7 s (3.4 GB safetensors) | about 1 s |

What it needed on this GPU: nothing new (transformers 5.11 has SAM 3; cuDNN/MIOpen off
as for the other detectors, no custom kernels, no compile). Licence: SAM License
(Meta; custom, not OSI), weights and code. Not run: `facebook/sam3.1` @daa63191845a
ships only `sam3.1_multiplex.pt` (the official repo's video "multiplex" checkpoint, no
safetensors); transformers 5.11 cannot load it, and its gain is in the video tracker,
which this round does not measure. SAM 3's video-tracking mode (`Sam3VideoModel`, the
`sam3` snapshot's own architecture) was not run either; the tables above are image mode.

Reading: SAM 3 is the most accurate instance model of the round on every measure here,
and the only one whose counts are usable beyond 3 instances; it is about 8x slower than
OWLv2 bf16 on a loaded GPU (an idle-GPU rerun is needed before a speed verdict) and
needs about 6x the memory. CSV rows: `det_sam3-bf16` in perception2-pointing,
-negatives and -counts; `sam3-bf16` and `sam3` in perception2-latency.

## Incidents

- **Two GPU resets while this round ran.** At 02:28:09 and 03:00:30 UTC, `radv/amdgpu: The CS has been cancelled because the context is lost. This context is innocent.` killed my WeVisOne llama-server **and the other job's eval llama-server** (both `vk::DeviceLostError`). The fast, deep and embed servers stayed up and answered afterwards.
  - Running on the GPU at 02:28: Falcon's first compiled call, LLMDet, YOLOE quality runs, the SAM 2.1 tracker run, retrieval and WeVisOne. At 03:00: Molmo3, WeDetect-base, the YOLO-World run ending, WeVisOne, plus the other job.
  - The guilty context cannot be identified without the kernel log (no sudo). After the second reset I ran at most two GPU jobs at a time and saw no further reset.
  - The maintainer should check `dmesg` for amdgpu ring timeouts at those times.
- **One auto-install into the conda env, undone.** On first use, ultralytics found `clip` missing and pip-installed `clip`, `ftfy` and `wcwidth` into the ROCm env (its default `YOLO_AUTOINSTALL`). I uninstalled exactly those three. The `pip freeze` checksum is back to `a30f3e18…c0273c` and was the same again at the end. They now live in the separate `--target` dir, and every run sets `YOLO_AUTOINSTALL=False`.

## Recommendation

Rank by measured quality and speed on this GPU. Licence is information only.

1. **The numbers support (c): heatmap + an instance model at 1-2 Hz (or every frame) + tracker.**
   - Heatmaps stay weak on small targets even with the best fix: crop-zoom gives 0.44-0.54 small pointing, 0.16-0.19 IoU ≥ 0.5.
   - The instance models (YOLOE-26l/x and larger) reach 0.62-0.83 small pointing and 0.53-0.70 small IoU ≥ 0.5, and reject 95-100 % of absent targets. All but OWLv2 count better than the fast VLM.
2. **Instance model, by speed tier** (pass rule: small IoU ≥ 0.3 at least 0.6, negatives FP ≤ 10 %, p50 ≤ 500-800 ms; all latencies are upper bounds):

   | Tier | Model | Small IoU ≥ 0.3 | Overall point | p50 | Notes |
   |---|---|---|---|---|---|
   | Best quality per ms | **OWLv2-B/16 bf16** | 0.74 | 0.87 | 82 ms | Weakest counter of the group (0.32 exact) |
   | Every frame | **YOLOE-26l @640** | 0.63 | 0.75 | 38 ms | Misses 23 % of positives at its default threshold |
   | Every frame | YOLO-World v2 | 0.65 | 0.77 | 26 ms | |
   | 1-2 Hz | **WeVisOne-VL-2B @256 tokens** (llama.cpp) | 0.67 | 0.84 | 361 ms | |
   | 1-2 Hz | WeVisOne-VL-2B @1024 tokens | 0.74 | 0.86 | 1.2 s | Best counter: 0.57 exact / 0.80 within 1 (detection prompt); explicit `none`; point prompt 0.83 small |
   | 1-2 Hz | WeDetect-Base | 0.67 | 0.84 | 161 ms | |

   - WeDetect-Large and Molmo3 equal the leaders on quality but cost 1.3-1.8 s.
   - My pick: OWLv2-bf16 or YOLOE-26l for boxes on every frame or at 2-5 Hz, plus WeVisOne-2B for counts and where-is-X confirmation. Choose the token budget after the idle-GPU latency rerun.
3. **Tracker:** ByteTrack (CPU, under 5 ms per step) on per-frame detections from a fast detector. SAM 2.1-tiny tracks well but costs 0.1-0.4 s per frame here, so it fails the 30 ms step.
4. **Heatmap:** keep TIPSv2-B/14 at 448 for the per-frame heatmap.
   - Crop-zoom ×2 meets its adopt rule on B/14: small pointing +0.12 at 1.9× the latency (36 ms).
   - L/14 at 672 px is the best plain heatmap (0.72 / 0.43) but costs 123 ms, upper bound.
5. **Retrieval:** keep the TIPSv2 global embedding. EmbeddingGemma 2 (llama.cpp) and Mistral-MM-Embed-1B did not beat it.

**Still unmeasured:**
- Every latency on an idle GPU (rerun `run_latency.sh`).
- Contention of each instance model with the fast decision VLM.
- SAM 3/3.1 (gated).
- Falcon-Perception's quality and its locked latency.
- LocateAnything, Rex-Omni, OmDet-Turbo; LLMDet with a working code path.
- YOLOE / WeDetect in fp16/bf16 and with a per-ask vocabulary instead of the 80 COCO names.
- WeVisOne quality at 576 tokens.
- Molmo3 at 24 crops.
- Tracking against ground-truth tracks (MOT data).
- Hard negatives and camera footage for the rejection rates.
- Retrieval on real keyframes.
- The cause of the two GPU resets.
