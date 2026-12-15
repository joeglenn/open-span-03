# Latency of the fast model on an idle GPU

The first measurement (the sections up to "Older latency figures", taken 2026-12-09 in a window of
its own); two later windows follow it: High detail (2026-12-10) and picture size (2026-12-11).
Hardware as in
[phase0-engine.md](phase0-engine.md): an AMD Strix Halo iGPU (unified memory) with a
Vulkan llama.cpp build.

## Conditions

- Only the fast server was loaded on the inference GPU. The deep, embedding and
  perception services were stopped. GPU busy was 0 % before the run; no GPU resets.
- 80 real frames of one security clip, 448 px wide.
- One stream, closed loop (the next beat starts when the previous one is answered).
- 60 beats per row after 3 warm-up beats.
- `bench/scripts/h3_latency.py`, split layout (system, image, task), on the `logprobs`
  route. This is not the product's `logit_bias` route; an end-to-end run through the app
  is still owed.
- p95 was within 2 % of p50 in every row.

## Result

Beat time p50 in ms and beats per second, for 1, 2, 4 and 8 asks per beat. A beat is one
new frame and N asks about it.

| Model and image tokens (measured) | 1 ask | 2 asks | 4 asks | 8 asks |
|---|---|---|---|---|
| Decision-4B Q4_K_M, 512 (542 tokens) | 656 ms / 1.52 | 775 ms / 1.29 | 1012 ms / 0.99 | 1450 ms / 0.69 |
| Decision-4B Q4_K_M, 256 (268 tokens) | 379 ms / 2.63 | 498 ms / 2.01 | 733 ms / 1.36 | 1160 ms / 0.86 |
| Qwen3.5-2B Q4_K_M, 256 (268 tokens) | 227 ms / 4.41 | 281 ms / 3.56 | 384 ms / 2.62 | 559 ms / 1.79 |

## What follows

- No setting reaches 5 readings per second on one stream. The fastest row, Qwen3.5-2B
  at 256 tokens with one ask, gives 4.41.
- The default (Decision-4B at 256 tokens) gives about 2.6 readings per second with one
  ask and 2 with two asks. With four asks it gives 1.36 beats per second.
- The quality setting (512 tokens) gives 1.52 beats per second with one ask and 0.99
  with four.

## Picture size (measured 2026-12-11)

The maintainer's second idle-GPU window. Hardware: AMD Strix Halo integrated GPU, llama.cpp
(Vulkan), model Decision-4B Q4_K_M; both fast servers loaded (standard, 256 image tokens;
High detail, 512), nothing else on the GPU. One stream, one ask per beat, closed loop, 30 s per
cell; a 1920 x 1080 traffic clip cut at each size with the product's own filter
(`bench/scripts/frame_rates.py`). Data: [frame-rates-2026-12-11.csv](data/frame-rates-2026-12-11.csv).

| Server | Picture size | Beats per second | p50 ms | Prompt tokens, first ask | Mean JPEG bytes |
|---|---|---|---|---|---|
| standard (256) | 448 | 2.64 | 380 | 384 | 17,504 |
| standard (256) | 672 | 2.51 | 399 | 360 | 34,641 |
| standard (256) | 896 | 2.69 | 372 | 326 | 54,291 |
| standard (256) | 1280 | 2.64 | 378 | 326 | 88,800 |
| standard (256) | 1920 | 2.55 | 392 | 326 | 148,042 |
| High detail (512) | 448 | 1.54 | 647 | 647 | 17,504 |
| High detail (512) | 672 | 1.53 | 653 | 601 | 34,641 |
| High detail (512) | 896 | 1.52 | 658 | 601 | 54,291 |
| High detail (512) | 1280 | 1.82 | 552 | 554 | 88,800 |
| High detail (512) | 1920 | 1.77 | 564 | 554 | 148,042 |

- The picture size does not slow the model: the rate stays between 2.51 and 2.69 at 256
  tokens and between 1.52 and 1.82 at 512. The image-token count is what costs, and it does
  not grow with the picture.
- The bytes per frame do grow: 2.0, 3.1, 5.1 and 8.5 times the 448 px frame.
- Not measured: the CPU of the machine that runs the app (decode, scale, encode) at the larger
  sizes, and the bandwidth from the camera. One clip, one ask per beat.

## High detail (measured 2026-12-10)

The maintainer's idle-GPU window; same hardware and model as above. 60 s per phase, closed
loop, real frames (`bench/scripts/hd_rates.py`). Data:
[hd-rates-2026-12-10.csv](data/hd-rates-2026-12-10.csv).

| Phase | Stream | 1 ask: beats per s (p50 ms) | 2 asks: beats per s (p50 ms) |
|---|---|---|---|
| standard alone | standard | 2.61 (384) | 2.03 (492) |
| High detail alone | High detail | 1.54 (648) | 1.30 (768) |
| both together | standard | 1.30 (851) | 1.07 (954) |
| both together | High detail | 1.09 (921) | 0.95 (1,044) |

- High detail alone gives 41 % (1 ask) and 36 % (2 asks) fewer readings than standard alone.
- With one stream of each, the two share the GPU: 1.30 + 1.09 readings per second at one ask,
  1.07 + 0.95 at two. One High detail camera costs about 1.7 standard ones.
- GPU memory with both fast servers loaded: 9.85 GB (measured 2026-12-11).

## Older latency figures

Latency figures in earlier benchmark documents were taken on a GPU shared with other
work (see "Shared GPU caveat" in [phase0-engine.md](phase0-engine.md)). Each is an upper
bound taken under load, not an idle-GPU number. They are labelled as such where they
appear: [phase0-engine.md](phase0-engine.md) (H3, H5, native against Docker, summary),
[phase0-deep.md](phase0-deep.md), [phase0-heatmap.md](phase0-heatmap.md) and
[phase0-accuracy-round2.md](phase0-accuracy-round2.md) (answers per second). The
perception documents already call theirs upper bounds.
