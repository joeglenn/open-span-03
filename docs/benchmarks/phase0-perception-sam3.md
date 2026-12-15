# SAM 3 round (Phase 3): timing, input sizes, routing, video mode, SAM 3.1

Measured 2026-12-09 on the inference node (AMD Radeon 8060S, gfx1151, unified memory;
PyTorch 2.14.1+rocm7.2, transformers 5.11, from the existing ROCm environment with
nothing installed into it). Model: `facebook/sam3` @ `3c879f39826c` through
transformers' own `Sam3Model`, run by the perception service's adapter
(`perception/src/openspan03_perception/detectors/sam3.py`), so the numbers describe the
shipped code path. Scripts: `bench/scripts/h10_perception/p3_sam3.py` (timing, accuracy
by size), `p3_track.py` (video mode vs our tracker), `p3_report.py` (tables, CSVs
`docs/benchmarks/data/sam3-*.csv`). Round 2's sets and rules
(`phase0-perception-round2.md`) are reused unchanged.

**Every latency here is an upper bound.** Each timed block held the shared GPU lock, but
other jobs on the GPU do not take it: the GPU was 81-100 % busy before every timed block
(column "busy"). The maintainer reruns them on an idle GPU.

## 1. Where the time goes (image mode)

The image encoder (a 32-layer ViT at 1008 px) runs once per frame; each phrase then
costs a text embedding (cached per phrase) and one pass of the small DETR
encoder/decoder. The adapter runs the encoder once and all phrases of a frame through
the DETR part as one batch; the mask decoder runs only when masks are asked for.
Checked on a tiny random-weight model: this split path gives the same logits, boxes,
presence and masks as `Sam3Model.forward` (`perception/tests/test_sam3.py`).

p50 / p95 ms, 30 COCO frames, 3 warm-ups:

| input px | dtype | encoder | heads 1 | heads 1 + masks | heads 2 | heads 4 | heads 4 + masks | detect 1 | detect 2 | detect 4 | detect 4 + masks | torch peak MB | busy % |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1008 | bf16 | 685 / 962 | 100 / 315 | 120 / 292 | 139 / 367 | 241 / 465 | 418 / 661 | 1065 / 1275 | 1060 / 1288 | 1166 / 1390 | 1190 / 1561 | 4854 | 87 |
| 1008 | fp16 | 837 / 966 | 52 / 240 | 91 / 315 | 147 / 343 | 242 / 431 | 481 / 658 | 1058 / 1273 | 1002 / 1186 | 1150 / 1367 | 1188 / 1556 | 4854 | 90 |
| 672 | bf16 | 350 / 562 | 65 / 302 | 70 / 254 | 55 / 278 | 134 / 365 | 196 / 357 | 544 / 739 | 652 / 699 | 565 / 712 | 751 / 769 | 4427 | 97 |
| 672 | fp16 | 423 / 552 | 21 / 77 | 84 / 318 | 37 / 312 | 140 / 318 | 206 / 429 | 546 / 726 | 632 / 691 | 624 / 743 | 637 / 886 | 4427 | 90 |
| 336 | bf16 | 193 / 341 | 47 / 296 | 58 / 291 | 14 / 32 | 74 / 302 | 40 / 304 | 217 / 541 | 227 / 437 | 269 / 469 | 261 / 495 | 4204 | 92 |

- "heads N" = the DETR stage for N phrases on a cached image embedding; "+ masks" adds
  the mask decoder. "detect N" = the whole adapter call as the service runs it: JPEG
  decode and preprocessing on the CPU, image encoder, heads, candidates to the CPU.
- The JPEG decode and the SAM 3 preprocessing (resize, normalise) cost about 280 ms
  at 1008 px and 130 ms at 672 px (detect 1 minus encoder minus heads 1, p50; at 336 px
  the difference is within the noise). In the service this runs on the CPU pool, not on
  the model thread, so it adds latency but does not occupy the GPU.
- fp16 runs without errors and is not faster here (encoder 837 against 685 ms at 1008
  px); its accuracy was not scored. bf16 stays the default.
- Masks add 20 ms (1 phrase) to 180 ms (4 phrases) at 1008 px.
- Text encoding of a new phrase: 21-56 ms p50, once per phrase (LRU cache).

What one stream can sustain (model-thread time per frame = encoder + heads for N
phrases; p50 on the loaded GPU, so lower bounds on the rate; single calls are noisy, p95
up to 300 ms on the heads):

| input px (bf16) | 1 phrase | 2 phrases | 4 phrases | 4 phrases + masks |
|---|---|---|---|---|
| 1008 | 785 ms = 1.3 Hz | 824 ms = 1.2 Hz | 926 ms = 1.1 Hz | 1104 ms = 0.9 Hz |
| 672 | 414 ms = 2.4 Hz | 404 ms = 2.5 Hz | 483 ms = 2.1 Hz | 546 ms = 1.8 Hz |
| 336 | 240 ms = 4.2 Hz | 207 ms = 4.8 Hz | 267 ms = 3.7 Hz | 233 ms = 4.3 Hz |

## 2. Input size vs accuracy

Round 2's sets: 300 single-instance COCO positives (100 per size class) and 100 absent
targets for pointing; the 176-pair count set (scored on half B, n 88). Rows in round 2's
format; CSVs `sam3-pointing.csv`, `sam3-negatives.csv`, `sam3-counts.csv`. The input
size is the SAM 3 image side; the same weights are used (the rotary tables are rebuilt
for the size). Sizes that are not multiples of 336 px pad the 24 x 24 attention windows
and gain nothing: 504 px took the same encoder time as 672 px, 840 px 570 ms against 350
(probe, loaded GPU).

| Input px (bf16) | point small / all | IoU >= 0.5 small / all | absent targets with a box (score >= 0.5) / positives with a box | presence AUC | counts exact / within 1 / MAE (score >= 0.6) | encoder p50 |
|---|---|---|---|---|---|---|
| 1008 (default) | **0.81** / **0.91** | **0.74** / **0.85** | 0.01 / 0.89 | 0.98 | **0.56** / **0.75** / **1.11** | 685 ms |
| 672 | 0.78 / 0.90 | 0.64 / 0.82 | 0.01 / 0.91 | 0.99 | 0.55 / 0.75 / 1.19 | 350 ms |
| 336 | 0.48 / 0.77 | 0.05 / 0.45 | 0.01 / 0.78 | 0.95 | 0.44 / 0.59 / 2.17 | 193 ms |
| round 2, 1008 (processor + post-processing path) | 0.80 / 0.90 | 0.74 / 0.84 | 0.01 / 0.89 | 0.98 | 0.58 / 0.74 / 1.05 (threshold chosen on half A) | |
| OWLv2 bf16 (round 2) | 0.73 / 0.87 | 0.69 / 0.82 | 0.04 at 0.1 / 0.95 | 0.98 | 0.32 / 0.47 / 3.31 | 82 ms (whole call) |

- The service adapter reproduces round 2's SAM 3 numbers at 1008 px (within 0.01 on
  pointing and absent targets; counts 0.56 at the service's fixed 0.6 threshold against
  round 2's 0.58 at a threshold chosen on half A).
- **672 px halves the encoder time and keeps the counts** (0.55 exact, 0.75 within 1)
  and absent-target rejection; it loses small-object boxes (IoU >= 0.5 small 0.74 ->
  0.64, point hit 0.81 -> 0.78). **336 px is not usable for small targets** (0.05).
- SAM 3's own presence head separates present from absent targets slightly better than
  the top box score (AUC 0.99-1.00 at 672-1008 px; 0 false positives on the 50 test
  negatives at the calibrated threshold, but it keeps fewer positives: 0.82-0.86). The
  confirmation route uses the box rule (score >= 0.5), which keeps 89-91 % of
  positives at 1 % false boxes on absent targets.
- Count bins (1008 px, service default): @0 1.00, @1-3 0.82, @4-6 0.57, @7-10 0.25,
  @11+ 0.43. Still no model reaches the project's 80 % exact-count bar.


## 3. Two detectors in one service: keep both loaded or swap

Measured on a service instance with both detectors configured (`--detector-residency
keep`, lazy loading, the GPU 94 % busy from other jobs), alternating OWLv2 and SAM 3
`/v1/detect` calls on real COCO frames (`timings_ms` from the service):

| Call | Load ms | Model ms | Total ms | Torch GPU memory after |
|---|---|---|---|---|
| OWLv2, first | 615 | 1017 (first call, kernel warm-up) | 1738 | 0.6 GB |
| SAM 3, first | 3604 | 940 | 4565 | 4.0 GB (both loaded) |
| OWLv2 | 0 | 70 | 83 | 4.0 GB |
| SAM 3 | 0 | 569 | 582 | 4.0 GB |
| OWLv2 | 0 | 67 | 78 | 4.0 GB |
| SAM 3 | 0 | 976 | 989 | 4.0 GB |

- Both resident cost 4.0 GB of torch memory between calls (SAM 3 3.4 GB of bf16
  weights, OWLv2 0.6 GB); SAM 3's torch peak during a call is 4.9 GB at 1008 px (section 1).
- A swap is a reload: about 3.6 s for SAM 3 and 0.6 s for OWLv2 from the page cache,
  plus a first-call warm-up (about 1 s for OWLv2). With SAM 3 counts every 2 s and
  OWLv2 boxes every beat, `swap` would reload SAM 3 on every count call: 3.6 s of load
  for a 0.6-1 s call, and OWLv2 would stall for its reload after each one.
- **Decision: `keep` (default).** The node has unified memory with room for both (next to
  the service's TIPSv2 heatmap model); `swap` stays as a config choice
  for a smaller GPU, where the app should then set `count_hz` to 0.1 or lower. Idle
  unload (`--idle-unload-seconds`) still frees both when no stream asks.


## 4. Routing in the app (defaults and why)

`LocalizationConfig` in `services/localization.py` (docs/perception.md, "Second
detector"). Defaults and the measurement each rests on:

| Use | Default | Why |
|---|---|---|
| Per-beat boxes and tracks | OWLv2 (`box_detector=None`) | 82 ms per frame against 0.8-1.1 s for SAM 3 (loaded GPU); OWLv2 boxes small targets at 0.69 IoU >= 0.5, enough for drawing and tracking at 2 Hz |
| Count asks | SAM 3 at 0.5 Hz of media time (`count_detector="sam3"`, `count_hz=0.5`), OWLv2 between and as fallback | SAM 3 counts 0.56 exact / 0.75 within 1 against OWLv2's 0.32 / 0.47 (COCO count set); one SAM 3 call (about 0.8-1.2 s at 1008 px, loaded GPU) every 2 s per count ask keeps the model thread under half busy for one stream |
| A SAM 3 count drives the state | while at most 6 s old (`count_max_age_second_s`) | three missed SAM 3 calls before OWLv2 takes over again |
| Alert confirmation | SAM 3 (`confirm_detector="sam3"`, `confirm_timeout_s=4`) | 1 % of absent targets get a SAM 3 box at its 0.5 threshold against 4 % for OWLv2 at 0.1; 89 % of present targets are kept |
| SAM 3 as the only detector | off (`box_detector="sam3"` turns it on) | at 1-2.4 Hz (1008/672 px) it cannot box every beat; for users who want accuracy over box rate |
| SAM 3 input size | 1008 px (`--sam3-size`) | 672 px halves the time with equal counts but loses 0.10 small-object IoU >= 0.5; at 0.5 Hz the time is affordable |
| Residency | keep both loaded | see section 3 |

None of this blocks a beat: SAM 3 counts run in their own worker with a one-slot
latest-wins hand-over, results for older frames than the stored one are dropped, a
failing SAM 3 pauses only the SAM 3 path for `retry_after_s`, and `confirm()` is bounded
by `confirm_timeout_s` and answers "unknown" (None) when it cannot check. Unit tests
with the fake client cover each case (`backend/tests/unit/test_localization_sam3.py`),
including a 0.4 s SAM 3 that ten frames of localization never wait for, and a
confirmation that keeps the event loop free.


## 5. Video mode as a tracker

Transformers' `Sam3VideoModel` in streaming mode (one frame at a time, a text prompt,
bf16, `p3_track.py --stage video`) on three real clips from the bench set, decoded at 5
fps, first 12 s (60 frames): `gen012` (a pedestrian crossing, portrait, 60-80 people in
frame), `sec007` (a traffic camera: about 7 cars, a cut to a close view of a van, a
motorcycle crash at the end; prompt "car"), `gen000` (one person on a sofa, portrait).
Our tracker (`domain/tracks.py`, defaults) runs on OWLv2 and on SAM 3 image-mode boxes of
the same frames, with detections every frame (5 Hz) or every second frame (2 Hz,
predict-only between). Reference boxes: YOLOE-26l, as in round 2's tracker table.

**The reference is weak on these clips**: YOLOE finds 12-52 of the 60-80 people in
`gen012` (it varies frame to frame) and 0-2 of the cars in `sec007` (the cars are small
and far away); so box IoU against it says little for those two. ID kept (share of
reported tracks that keep their id to the next frame), ids created and jumps (an id's
box moving to IoU < 0.3 between frames) do not depend on it. CSV `sam3-track.csv`.

| Clip, prompt | Tracker | Tracks per frame | ID kept | Ids created | Jumps | Box IoU vs ref (mean) | Model ms per frame p50 | Busy % |
|---|---|---|---|---|---|---|---|---|
| gen000, person | ours on OWLv2, 5 Hz | **0** | - | 0 | 0 | - | 162 | 97 |
| | ours on SAM 3 image, 5 Hz | 1.0 | 1.00 | 1 | 0 | 0.92 | 1026 | 84 |
| | ours on SAM 3 image, 2 Hz | 1.0 | 1.00 | 1 | 0 | 0.89 | 1026 | |
| | SAM 3 video | 1.0 | 1.00 | 1 | 0 | 0.98 | 1037 | 71 |
| gen012, person | ours on OWLv2, 5 Hz | **0** | - | 0 | 0 | - | 196 | 98 |
| | ours on SAM 3 image, 5 Hz | 67.9 | 0.98 | 111 | 18 | (0.31) | 516 | 99 |
| | ours on SAM 3 image, 2 Hz | 64.6 | 0.98 | 113 | 19 | (0.31) | 516 | |
| | SAM 3 video, cap 1 object | 1.0 | 1.00 | 1 | 9 | 0.82 | 1121 | 92 |
| | SAM 3 video, cap 8 objects | 7.2 | 0.995 | 8 | 38 | 0.74 | 2232 | 91 |
| | SAM 3 video, no cap (10 000) | - | - | - | - | - | > 9 600 (60 frames did not finish in 580 s) | 80 |
| sec007, car | ours on OWLv2, 5 Hz | 2.4 | 0.95 | 7 | 0 | (0.20) | 122 | 98 |
| | ours on SAM 3 image, 5 Hz | 4.0 | 0.95 | 11 | 0 | (0.13) | 506 | 99 |
| | SAM 3 video | 4.4 | 0.97 | 10 | 12 | (0.12) | 2465 | 93 |

Memory (torch peak): SAM 3 video 2.4 GB with no object, 4.2 GB with up to 10 cars,
6.2 GB at 1 object and 6.8 GB at 8 objects on the 60-person clip (the detector's
candidates are kept per frame).

- **OWLv2 makes no track for a clearly visible person on the two portrait clips**: its
  best "person" score is 0.17-0.21 on every frame of `gen000` and `gen012` (box in the
  right place), under the tracker's 0.35 new-track score and the 0.35 count threshold,
  so the app would show no box and count 0. On the landscape traffic clip it reaches
  0.38-0.43. SAM 3 scores the same person 0.98. This is the strongest real-footage case
  for SAM 3 counts and for "SAM 3 only" on such streams; the OWLv2 thresholds on
  portrait video need a look (request below).
- **Streaming SAM 3 video cannot run at 5 fps here**: 1.04 s per frame with one object
  on a calm clip, 1.1 s with one object kept out of a crowd, 2.2-2.5 s with 4-8 objects
  (loaded GPU; on an idle GPU perhaps 2x faster, still 2-5x short of 5 fps). Each
  streamed frame runs the full detector (encoder at 1008 px) plus the tracker for every
  kept object; in a crowd it keeps adding objects up to `max_num_objects` (default
  10 000), so an uncapped crowd took > 9.6 s per frame.
- Identity: on these clips, SAM 3 video keeps ids as well as our tracker (0.97-1.00 id
  kept against 0.95-1.00), with more box jumps in the crowd (38 against 18 at roughly 8
  vs 68 objects) and on the traffic camera's cut (12 against 0). With the weak
  reference, these clips show no identity advantage that would pay for 5-20x the cost.
- Our tracker on SAM 3 image boxes at 2 Hz is as stable as at 5 Hz (0.98 id kept,
  similar ids created), so SAM 3 as sole detector at 1-2 Hz with our tracker
  predicting between is workable.

**Recommendation: keep our tracker.** Do not offer SAM 3 video as a live tracker on
this node. It could be offered later for offline review of a short recorded clip with a
small object cap, where 1-2 s per frame is acceptable.


## 6. SAM 3.1 through Meta's official code

`facebook/sam3.1` ships only `sam3.1_multiplex.pt` (3.5 GB) for Meta's own code; the
transformers port cannot load it. Probe (stop rule 60 minutes, reached): Meta's
repository `facebookresearch/sam3` at commit `931158e`, cloned into a scratch dir
outside this repo, run from a separate virtualenv layered on the node's ROCm PyTorch
2.14.1 (no torch reinstall). Licence: the repository's LICENSE file is the "SAM
License" (Meta, 2025-11-19; custom terms, not an OSI licence) although its pyproject
says MIT; the weights are gated under the same terms. Information only: nothing from it
is in this repo.

What it took to run on the AMD GPU:

| Item | Result |
|---|---|
| Install | `pip install --no-deps` of the repo plus `pycocotools`; `timm` 1.0.32, `ftfy`, `iopath` were present or small. Its pin `numpy<2` is not met (numpy 2.4.4 in the ROCm env) and did not matter for inference |
| FlashAttention 3 (`flash_attn_interface`, Hopper-only CUDA extension) | off with the builder's flag `use_fa3=False`; nothing else needed |
| Triton kernels (`perflib/triton/nms.py`, `connected_components.py`, `model/edt.py`) | ran through the ROCm build of Triton; no error; the first prompted frame took 41 s in the first run and the first propagated frame 26.5 s in the second (probably Triton compiling; not checked) |
| `torch.autocast(device_type="cuda")` | works as is (ROCm PyTorch maps the "cuda" device) |
| Build and load (`build_sam3_multiplex_video_predictor`) | 8.7-17 s, 3.7 GB; the load logs missing `freqs_cis_*` keys (rotary tables, computed at build) |
| Session start through the request API | **fails** with `TypeError: init_state() got an unexpected keyword argument 'offload_state_to_cpu'`: a Python mismatch between the repo's base predictor and its multiplex model at this commit, not a CUDA issue. The probe opened the session through `model.init_state(...)` directly, as `start_session` does without that argument |
| Text prompt + forward propagation on `gen012` (60-person clip, 59 frames at 5 fps, "person", default cap 16 objects) | runs. Prompt on frame 0: 1.9 s (warm). Then 48 frames in 44 s (the tqdm rate settled at 4-5.5 frames/s with 16 objects), and then **the propagation stalled** |
| GPU stability | **first run**: the propagation stalled for about 6.5 minutes on early frames, and the kernel logged a compute ring timeout and reset ("device wedged, but recovered through reset", 18:40:08 UTC) during that run. I stopped all GPU work for 10+ minutes. **Second run**: 48 frames done, then no progress for 3.5 minutes; I killed it before a reset (none was logged) |

Per-frame cost cannot be read from the propagation loop: it yields frames in bursts
(the first after 26.5 s, then many within milliseconds), so only the totals above are
real. No image-mode or video tables like section 1 and 5: the stop rule was reached and
the run stalls the shared GPU.

**Verdict: SAM 3.1 loads and starts tracking on this GPU with one config flag, and its
multiplexed tracker looks several times faster than transformers' SAM 3 video per
object (16 objects at about 4-5 frames/s in the steady part, against 8 objects at 0.45
frames/s), but it stalled the GPU in both runs, once with a compute-ring reset.** Not
usable here as is; worth a retry on an idle GPU with the Triton kernels warmed up, and
only after the repo's session API mismatch is fixed upstream. It is not a candidate for
the product while its code needs the request-API workaround and its licence is custom.


## 7. Real clips end to end

The app's real beat loop (`backend/tests/live/test_localization_sam3_live.py`, run with
`./x test-live` in a sandbox on the app host) against a perception instance with both
detectors and the fast VLM, on three real clips from the bench set, first 12 s each,
batch mode: one bool ask ("a person?") and two count asks ("How many persons / cars?"),
run once with OWLv2 alone and once with the default routing (SAM 3 counts at 0.5 Hz),
then `Localizer.confirm()` at 1 s steps for "person", "car" and "elephant". The GPU lock
was held for the whole run; the GPU was shared with the other standing services. My own
counts come from looking at 5 frames per clip (t = 0, 3, 6, 9, 11.6 s).

| Clip | t (s) | What I see | VLM count (person / car) | Detector count, OWLv2 only (person / car) | Detector count, SAM 3 routing (person / car) |
|---|---|---|---|---|---|
| gen000 (one woman on a sofa, portrait) | 0, 3, 6, 9, 11.6 | 1 person, 0 cars in each | 1 / 0 throughout | **0** / 0 throughout | **1** / 0 throughout |
| gen012 (pedestrian crossing, portrait) | 0, 3, 6, 9, 11.6 | 60-80 people each (dense, not exactly countable), 0 cars | "20 or more" (top option) / 0 | **0** / 0 throughout | 56, 55, 54, 48, 50 / 0 |
| sec007 (traffic camera, 320 x 240) | 0, 3 | about 7 cars (a red one, two dark ones, about 4 far away), no person I can make out | 0 / 2 | 0 / 3 | 0 / **6** |
| | 6, 9 | after a cut: one white van close up | 0 / 1 | 0 / **0** | 0 / **1** |
| | 11.6 | the van, a crashed motorcycle with sparks, two riders on motorcycles (3 people) | 2 / 0 | 0 / 0 | 0, then 4 / 0-1 (the last SAM 3 call landed on the crash) |

Confirmations (`confirm()`, 12 frames per clip and target, 0.52-0.62 s per call p50):

| Clip | person | car | elephant (absent everywhere) |
|---|---|---|---|
| gen000 | 12/12 present | 12/12 absent | 12/12 absent |
| gen012 | 12/12 present | 12/12 absent | **1/12 present** (t = 6 s, a false positive in the crowd) |
| sec007 | 3/12 present (11 s, and two earlier frames where I see no one) | 12/12 present | 12/12 absent |

- On all three clips the default routing gives the count asks a detector count close
  to what I see, where OWLv2 alone says 0 people on both portrait clips and 0 cars on
  the van. The VLM's own count stays the answer shown; the detector count drives the
  count ask's state when `count_source` is "detector" (as before).
- Localization never held up a beat: SAM 3 made 2-6 count calls per 12 s clip
  (`loc_second_calls`), none skipped, stale or failed; the localization lag stayed at
  200 ms (one frame) in both runs. Batch-mode beats per second were 4-10 % lower with
  SAM 3 (2.05-2.33 against 2.28-2.49), which is GPU contention on the shared node.
- The existing OWLv2 live test (`test_localization_live.py`, not changed here) fails
  on all three clips with "no tracked boxes in any beat": the same OWLv2 scoring
  problem as in section 5.
- The SAM 3 confirmation has a real false positive rate on busy scenes (1 of 36
  absent-target checks here; 1 % on COCO); the engine should treat it as one vote, not
  as ground truth (request below).


## 8. Not measured

- All latencies are upper bounds from a GPU 70-100 % busy with other jobs; the idle-GPU
  rerun is open.
- Count accuracy at 672 px was measured; at 504 and 840 px only the encoder time (probe).
- fp16 accuracy (timing only).
- Masks: timing only; mask quality was not scored.
- SAM 3 video: no ground-truth tracks; identity is judged by proxies against a weak
  reference. Uncapped video on the crowd clip did not finish.
- SAM 3.1: no per-frame timing, no image mode, no identity numbers (stop rule; GPU
  stalls).
- Real-clip end to end: 12 s per clip, batch mode, 3 clips; not a live stream in real
  time, and no alert-bearing change went through `confirm()` (the engine does not call
  it yet).

