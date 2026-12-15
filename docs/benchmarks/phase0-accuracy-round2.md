# Phase 0 accuracy bake-off, round 2

Round 2 measures the researched fast-model candidates on the same 746 non-click
labels as [round 1](phase0-accuracy.md) (374 yes/no, 261 choice, 111 count),
with the same harness, metrics and gate. Every number is from one run per
setting on a small eval set: a 95 % interval on 160 security yes/no labels at
70 % is about +/-7 points, so the paired tests below decide what is a real
difference.

Measured: 17 model files (13 not in round 1), 32 runs of 746 labels per
condition, 5 prompt-lever runs and a label audit. All files were checked against
the Hub (size and sha256) before use.

Raw tables (one CSV per table, `docs/benchmarks/data/`):
`accuracy2-ranking.csv`, `accuracy2-gate.csv` (with 95 % Wilson intervals),
`accuracy2-cells.csv` (run x scenario x kind: accuracy, macro-F1, abstain
rate, ECE), `accuracy2-calibration.csv`, `accuracy2-position.csv`,
`accuracy2-subsets.csv`, `accuracy2-paired.csv` (exact McNemar tests),
`accuracy2-models.csv` (every model file with repo, revision, size, sha256,
licence), `accuracy2-levers.csv`, `accuracy2-audit.csv` (labels that the three
best models all answer wrongly with confidence >= 0.8),
`accuracy2-label-audit.csv` (verdict per audited label; the `label wrong` rows
are the ids excluded from the adjusted figures), `accuracy2-gate-adjusted.csv`.

## Summary

- **Gate G0 still fails.** No model, image-token setting or lever reaches
  80 % on both yes/no cells. Species (>= 60 %) is passed by many models.
- **Update, event level ([phase0-events](phase0-events.md), the debounce round).** The bars above
  are single-frame numbers. Measured the way the product reports (the debounced state, whole
  real clips, report half, 95 % clip-bootstrap intervals), with the shipped defaults:
  security yes/no 83.0 % (69.3-92.3) at the frame level with Decision-4B @256, 85.1 %
  (77.2-91.6) @512, 74-77 % of incidents found, 0-2 false alarms per hour; around the 80 % bar,
  the lower ends of the intervals are under it. Robot yes/no 67.5 % (62.6-72.2) @256, 69.5 %
  (65.3-73.6) @512: still below the bar, and no debounce setting helps
  (best swept 71.7 %): the readings are wrong for whole stretches (gripper closed 64 %,
  object in the container 83 % but 70 false alarms per hour). Larger frames or a crop on
  the gripper are the levers left; none was measured.
- **Best per gate cell, any licence (all labels):** security yes/no
  ZoomGain-4B @512 tokens 75.6 % (95 % CI 68.4-81.6); robot yes/no
  Decision-4B Q4_K_M @256 77.0 % (66.3-85.1); species Clef-Flash @512 76.2 %
  (67.2-83.3). On audited labels (7 label errors removed): 78.1 %, 78.1 %,
  76.2 %.
- **Default fast model: Decision-4B (Q4_K_M, the file round 1 measured) at
  512 image tokens.** Best mean over the scenario x ask-kind cells (82.4 %), best calibrated
  yes/no answers, no model is significantly better overall. Q8_0 buys nothing
  (identical overall accuracy). 512 vs 256 tokens is +1.6 points overall, not
  significant (p = 0.13); cost +274 prompt tokens on the first ask of each
  frame (633 vs 359), later asks on the same frame cost about 122 tokens
  either way.
- **The decision endpoint buys no accuracy** over Decision-4B on the chat
  route: d3-mini is 3.2 points lower overall (p = 0.001), h2o-lightning's
  decision file equals its `stock-` file on the chat route (p = 0.60).
  Clef-Flash is the best species reader (+7.6 points vs Decision-4B, p = 0.06)
  but the worst on security yes/no (55.6 %).
- **Levers:** asking yes/no in both letter orders, a task-specific system line
  and a frame pair do not help Decision-4B (all eval-half effects <= 0). On
  ZwZ2-4B the frame pair helps security (+8.1 points on the eval half,
  p = 0.09) and task line + frame pair reaches 82.6 % on the eval half
  (+14.0, p = 0.008), see the caveat in [prompt levers](#prompt-levers).
- **Deep models do not do better** on these labels: Qwen4-35B-A3B and
  Gemma-4-26B-A4B are 2.2 and 4.5 points below Decision-4B overall and
  significantly lower on security yes/no.

## What changed from round 1

- **Model licence no longer filters.** The owner allows any open-weights
  model; the licence is an information column only, the ranking is on measured
  accuracy and calibration.
- **Request layout.** Round 2 sends the product's layout (system, user[image],
  user[task]; [phase0-engine](phase0-engine.md) H2) for every causal model;
  round 1 sent image and task in one user message. Decision-4B Q4_K_M at 512
  image tokens was run in both rounds: 76.3 % (round 1) vs 76.5 % (round 2)
  overall, security 70.6 / 70.6, robot 70.3 / 71.6, species 67.6 / 68.6, so the
  layout does not move accuracy and the rounds are comparable.
- **Fixed image tokens.** Every run uses `--image-min-tokens = --image-max-tokens`
  (64, 256 or 512); round 1's default was 64-256.
- **Conditions.** Each model's main runs ask every label in the listed option
  order (`base`) and in a seeded swapped order (`shuffle`); some 512-token
  runs ask `base` only. The `abstain` condition of round 1 was not repeated.
- **Readout routes per model** (see [request profiles](#request-profiles)):
  first-token `logprobs` (round 1's route), the product's `logit_bias` route
  (option letters are the only candidates), or llama.cpp's `/v1/systemone`
  decision endpoint for native decision models.

## Gate G0 (accuracy part)

Bars: yes/no >= 80 % on security and on robot, species >= 60 % on
wildlife, all three for one model and setting.

| | security yes/no | robot yes/no | wildlife species |
|---|---|---|---|
| best, all labels | 75.6 % ZoomGain-4B @512 (none stated) | 77.0 % Decision-4B Q4 @256 (Apache-2.0) | 76.2 % Clef-Flash @512 (Apache-2.0) |
| best, audited labels (adjusted) | 78.1 % ZoomGain-4B @512 | 78.1 % Decision-4B Q4 @256 | 76.2 % Clef-Flash @512 |
| best with a lever (eval half only, n 86 / 51 / 56) | 82.6 % ZwZ2-4B @512 + task line + frame pair | no lever helps; 70.6 % (ZwZ2-4B @512, eval half) | no lever helps |
| recommended default Decision-4B Q4 @512, all labels | 70.6 % | 71.6 % | 68.6 % |
| same, audited labels | 72.9 % | 72.6 % | 68.6 % |

**G0: no.** Per model, the best combination is Decision-4B Q4 @256 (68.8 /
77.0 / 63.8) or @512 (70.6 / 71.6 / 68.6); no model clears both yes/no bars
even on the audited labels, and the per-cell bests come from three different
models. The only setting at or above 80 % on a yes/no cell is ZwZ2-4B with task
line + frame pair on half of the security labels; its robot yes/no is 71.6 %.

All labels, `base` condition, no levers (95 % Wilson intervals):

<!-- T:gate -->
| run | licence | security y/n (95% CI, n) | robot y/n | wildlife species | G0 |
|---|---|---|---|---|---|
| decision-4b-q8@it256 | Apache-2.0 | 71.3 (63.8-77.7, n 160) | 75.7 (64.8-84.0, n 74) | 61.9 (52.4-70.6, n 105) | no |
| decision-4b@it256 | Apache-2.0 | 68.8 (61.2-75.4, n 160) | 77.0 (66.3-85.1, n 74) | 63.8 (54.3-72.4, n 105) | no |
| decision-4b-q8@it512 | Apache-2.0 | 73.1 (65.8-79.4, n 160) | 70.3 (59.1-79.5, n 74) | 67.6 (58.2-75.8, n 105) | no |
| decision-4b@it512 | Apache-2.0 | 70.6 (63.2-77.1, n 160) | 71.6 (60.5-80.6, n 74) | 68.6 (59.2-76.7, n 105) | no |
| zwz2-4b@it512 | Apache-2.0 (GGUF card) | 68.1 (60.6-74.8, n 160) | 71.6 (60.5-80.6, n 74) | 70.5 (61.2-78.4, n 105) | no |
| zoomgain-4b@it512 | none stated | 75.6 (68.4-81.6, n 160) | 62.2 (50.8-72.4, n 74) | 69.5 (60.2-77.5, n 105) | no |
| zwz2-4b@it256 | Apache-2.0 (GGUF card) | 66.2 (58.6-73.1, n 160) | 71.6 (60.5-80.6, n 74) | 66.7 (57.2-75.0, n 105) | no |
| zoomgain-4b@it256 | none stated | 75.0 (67.8-81.1, n 160) | 62.2 (50.8-72.4, n 74) | 64.8 (55.3-73.2, n 105) | no |
| d3-mini@it512 | Apache-2.0 | 61.3 (53.5-68.5, n 160) | 71.6 (60.5-80.6, n 74) | 68.6 (59.2-76.7, n 105) | no |
| d3-mini@it256 | Apache-2.0 | 59.4 (51.6-66.7, n 160) | 73.0 (61.9-81.8, n 74) | 63.8 (54.3-72.4, n 105) | no |
| qwen3.5-2b-pinned@it512 | Apache-2.0 | 71.3 (63.8-77.7, n 160) | 60.8 (49.4-71.1, n 74) | 59.0 (49.5-68.0, n 105) | no |
| zwz-2b@it256 | Apache-2.0 (GGUF card) | 71.9 (64.5-78.3, n 160) | 59.5 (48.1-69.9, n 74) | 52.4 (42.9-61.7, n 105) | no |
| zwz-2b@it512 | Apache-2.0 (GGUF card) | 68.8 (61.2-75.4, n 160) | 62.2 (50.8-72.4, n 74) | 61.9 (52.4-70.6, n 105) | no |
| h2o-native@it256 | Apache-2.0 | 58.1 (50.4-65.5, n 160) | 71.6 (60.5-80.6, n 74) | 64.8 (55.3-73.2, n 105) | no |
| h2o-native@it512 | Apache-2.0 | 58.8 (51.0-66.1, n 160) | 70.3 (59.1-79.5, n 74) | 68.6 (59.2-76.7, n 105) | no |
| minicpm-v-4.7-1b@it512 | Apache-2.0 | 63.7 (56.1-70.8, n 160) | 64.9 (53.5-74.8, n 74) | 56.2 (46.6-65.3, n 105) | no |
| qwen3.5-2b-pinned@it256 | Apache-2.0 | 71.3 (63.8-77.7, n 160) | 56.8 (45.4-67.4, n 74) | 53.3 (43.8-62.6, n 105) | no |
| gemma-4-26b-a4b@it512 | Apache-2.0 | 61.9 (54.2-69.0, n 160) | 64.9 (53.5-74.8, n 74) | 59.0 (49.5-68.0, n 105) | no |
| minicpm-v-4.7-1b@it256 | Apache-2.0 | 61.9 (54.2-69.0, n 160) | 64.9 (53.5-74.8, n 74) | 56.2 (46.6-65.3, n 105) | no |
| qwen3.5-4b-pinned@it512 | Apache-2.0 | 58.8 (51.0-66.1, n 160) | 67.6 (56.3-77.1, n 74) | 62.9 (53.3-71.5, n 105) | no |
| clef-flash@it512 | Apache-2.0 | 55.6 (47.9-63.1, n 160) | 70.3 (59.1-79.5, n 74) | 76.2 (67.2-83.3, n 105) | no |
| clef-flash@it256 | Apache-2.0 | 55.0 (47.3-62.5, n 160) | 68.9 (57.7-78.3, n 74) | 74.3 (65.2-81.7, n 105) | no |
| qwen3.5-2b@it64 | Apache-2.0 | 63.1 (55.4-70.2, n 160) | 60.8 (49.4-71.1, n 74) | 36.2 (27.6-45.7, n 105) | no |
| h2o-lightning-4b@it512 | Apache-2.0 | 58.8 (51.0-66.1, n 160) | 64.9 (53.5-74.8, n 74) | 69.5 (60.2-77.5, n 105) | no |
| h2o-lightning-4b@it256 | Apache-2.0 | 59.4 (51.6-66.7, n 160) | 62.2 (50.8-72.4, n 74) | 61.0 (51.4-69.7, n 105) | no |
| lfm3-vl-2b@it256 | LFM Open License v1.0 | 66.9 (59.3-73.7, n 160) | 54.1 (42.8-64.9, n 74) | 36.2 (27.6-45.7, n 105) | no |
| lfm3-vl-2b@it512 | LFM Open License v1.0 | 68.1 (60.6-74.8, n 160) | 52.7 (41.5-63.7, n 74) | 37.1 (28.5-46.7, n 105) | no |
| qwen4-35b-a3b@it512 | Apache-2.0 | 61.3 (53.5-68.5, n 160) | 59.5 (48.1-69.9, n 74) | 67.6 (58.2-75.8, n 105) | no |
| qwen3.5-4b-pinned@it256 | Apache-2.0 | 58.1 (50.4-65.5, n 160) | 62.2 (50.8-72.4, n 74) | 59.0 (49.5-68.0, n 105) | no |
| qwen3.5-2b-pinned@it64 | Apache-2.0 | 60.0 (52.3-67.3, n 160) | 56.8 (45.4-67.4, n 74) | 35.2 (26.8-44.7, n 105) | no |
| qwen3.5-4b-pinned@it64 | Apache-2.0 | 55.0 (47.3-62.5, n 160) | 58.1 (46.7-68.7, n 74) | 40.0 (31.1-49.6, n 105) | no |
| qwen3.5-4b@it64 | Apache-2.0 | 51.9 (44.2-59.5, n 160) | 56.8 (45.4-67.4, n 74) | 39.0 (30.3-48.6, n 105) | no |
<!-- /T -->

## Ranking (round 1 + round 2)

Sorted by the mean of the scenario x ask-kind cell accuracies (base
condition). Accuracies in %. Round 1 rows are copied from
`accuracy-ranking.csv` (layout `one`, image tokens as in their run name; a
run name without a setting = 64-256). Lever runs (`+` in the name) are not
ranked. `answers/s` is the client's rate over the whole run (8 parallel
requests, 4 for the deep models); 'GPU shared' means another subagent's
benchmark used the same GPU at the time, so it is a rough number, not a
timing. Rows marked shared (or busy before) were taken under load and are upper
bounds; the idle-GPU beat latency is in [latency-idle.md](latency-idle.md).

<!-- T:ranking -->
| run | round | licence | acc all | cell mean | security y/n | robot y/n | wildlife species | answers/s |
|---|---|---|---|---|---|---|---|---|
| decision-4b@it512 | 2 | Apache-2.0 | 76.5 | 82.4 | 70.6 | 71.6 | 68.6 | 2.53 (GPU shared) |
| clef-flash@it512 | 2 | Apache-2.0 | 74.9 | 82.0 | 55.6 | 70.3 | 76.2 | 2.48 (GPU busy 6% before) |
| decision-4b@it512 | 1 | Apache-2.0 | 76.3 | 81.9 | 70.6 | 70.3 | 67.6 | - |
| decision-4b-q8@it512 | 2 | Apache-2.0 | 76.5 | 81.7 | 73.1 | 70.3 | 67.6 | 3.18 (GPU shared) |
| decision-4b@it1024 | 1 | Apache-2.0 | 75.6 | 81.7 | 65.6 | 75.7 | 67.6 | - |
| zwz2-4b@it512 | 2 | Apache-2.0 (GGUF card) | 76.3 | 81.6 | 68.1 | 71.6 | 70.5 | 3.06 (GPU busy 41% before) |
| clef-flash@it256 | 2 | Apache-2.0 | 73.3 | 80.9 | 55.0 | 68.9 | 74.3 | 3.64 (GPU shared) |
| decision-4b@it256 | 2 | Apache-2.0 | 74.9 | 80.8 | 68.8 | 77.0 | 63.8 | 3.12 (GPU shared) |
| decision-4b-q8@it256 | 2 | Apache-2.0 | 74.9 | 80.5 | 71.3 | 75.7 | 61.9 | 3.46 (GPU shared) |
| qwen4-35b-a3b@it512 | 2 | Apache-2.0 | 74.3 | 80.4 | 61.3 | 59.5 | 67.6 | 1.63 (GPU not shared (busy 2% before)) |
| decision-4b@it256 | 1 | Apache-2.0 | 74.4 | 80.3 | 67.5 | 75.7 | 63.8 | - |
| zoomgain-4b@it512 | 2 | none stated | 76.0 | 80.1 | 75.6 | 62.2 | 69.5 | 3.11 (GPU not shared (busy 1% before)) |
| zwz2-4b@it256 | 2 | Apache-2.0 (GGUF card) | 74.1 | 80.0 | 66.2 | 71.6 | 66.7 | 3.56 (GPU shared) |
| h2o-native@it512 | 2 | Apache-2.0 | 73.2 | 79.9 | 58.8 | 70.3 | 68.6 | 3.53 (GPU not shared (busy 5% before)) |
| d3-mini@it512 | 2 | Apache-2.0 | 73.3 | 79.9 | 61.3 | 71.6 | 68.6 | 2.00 (GPU not shared (busy 3% before)) |
| decision-4b | 1 | Apache-2.0 | 73.6 | 79.9 | 64.4 | 75.7 | 63.8 | - |
| h2o-lightning-4b@it512 | 2 | Apache-2.0 | 72.7 | 79.8 | 58.8 | 64.9 | 69.5 | 2.83 (GPU busy 6% before) |
| h2o-native@it256 | 2 | Apache-2.0 | 72.4 | 79.4 | 58.1 | 71.6 | 64.8 | 6.26 (GPU shared) |
| h2o-lightning-4b@it256 | 2 | Apache-2.0 | 71.2 | 78.6 | 59.4 | 62.2 | 61.0 | 3.61 (GPU shared) |
| gemma-4-26b-a4b@it512 | 2 | Apache-2.0 | 72.0 | 78.4 | 61.9 | 64.9 | 59.0 | 0.96 (GPU not shared (busy 2% before)) |
| zoomgain-4b@it256 | 2 | none stated | 73.9 | 78.4 | 75.0 | 62.2 | 64.8 | 3.57 (GPU shared) |
| d3-mini@it256 | 2 | Apache-2.0 | 71.2 | 78.0 | 59.4 | 73.0 | 63.8 | 3.97 (GPU shared) |
| qwen3.5-4b-pinned@it512 | 2 | Apache-2.0 | 71.6 | 77.9 | 58.8 | 67.6 | 62.9 | 2.07 (GPU shared) |
| qwen3.5-4b-heretic | 1 | Apache-2.0 | 70.0 | 77.6 | 55.0 | 67.6 | 54.3 | - |
| qwen3.5-4b-pinned@it256 | 2 | Apache-2.0 | 70.4 | 76.9 | 58.1 | 62.2 | 59.0 | 3.00 (GPU shared) |
| qwen3.5-2b-pinned@it512 | 2 | Apache-2.0 | 70.6 | 75.3 | 71.3 | 60.8 | 59.0 | 1.98 (GPU shared) |
| decision-4b@it64 | 1 | Apache-2.0 | 67.8 | 75.1 | 67.5 | 73.0 | 45.7 | - |
| zwz-2b@it512 | 2 | Apache-2.0 (GGUF card) | 71.6 | 74.9 | 68.8 | 62.2 | 61.9 | 5.14 (GPU not shared (busy 2% before)) |
| minicpm-v-4.7-1b@it512 | 2 | Apache-2.0 | 67.8 | 74.9 | 63.7 | 64.9 | 56.2 | 1.29 (GPU busy 98% before) |
| decision-4b@it128 | 1 | Apache-2.0 | 70.4 | 74.9 | 68.1 | 64.9 | 56.2 | - |
| qwen3.5-4b@it256 | 1 | Apache-2.0 | 68.6 | 74.6 | 55.6 | 56.8 | 58.1 | - |
| minicpm-v-4.7-1b@it256 | 2 | Apache-2.0 | 67.3 | 74.5 | 61.9 | 64.9 | 56.2 | 3.34 (GPU shared) |
| qwen3.5-4b | 1 | Apache-2.0 | 67.7 | 74.2 | 51.9 | 56.8 | 57.1 | - |
| zwz-2b@it256 | 2 | Apache-2.0 (GGUF card) | 70.2 | 73.6 | 71.9 | 59.5 | 52.4 | 4.55 (GPU shared) |
| qwen3.5-2b | 1 | Apache-2.0 | 69.7 | 73.6 | 69.4 | 66.2 | 61.0 | - |
| qwen3.5-4b-pinned@it64 | 2 | Apache-2.0 | 64.5 | 72.3 | 55.0 | 58.1 | 40.0 | 1.27 (GPU shared) |
| qwen3.5-4b@it64 | 2 | Apache-2.0 | 63.5 | 72.2 | 51.9 | 56.8 | 39.0 | 1.91 (GPU shared) |
| qwen3.5-4b@it64 | 1 | Apache-2.0 | 63.7 | 71.4 | 53.1 | 56.8 | 41.0 | - |
| qwen3.5-2b-pinned@it256 | 2 | Apache-2.0 | 68.1 | 71.2 | 71.3 | 56.8 | 53.3 | 2.53 (GPU shared) |
| qwen3.5-4b@it128 | 1 | Apache-2.0 | 66.6 | 70.8 | 53.7 | 56.8 | 52.4 | - |
| gemma-4-e4b | 1 | Apache-2.0 | 62.5 | 70.5 | 61.9 | 59.5 | 40.0 | - |
| decision-0.8b | 1 | Apache-2.0 | 60.5 | 69.3 | 51.9 | 50.0 | 42.9 | - |
| gemma-4-e2b | 1 | Apache-2.0 | 57.6 | 68.3 | 40.0 | 55.4 | 41.0 | - |
| lfm3-vl-2b@it256 | 2 | LFM Open License v1.0 | 61.3 | 66.9 | 66.9 | 54.1 | 36.2 | 4.81 (GPU shared) |
| qwen3.5-2b@it64 | 2 | Apache-2.0 | 60.5 | 64.8 | 63.1 | 60.8 | 36.2 | 2.62 (GPU shared) |
| qwen3.5-2b-pinned@it64 | 2 | Apache-2.0 | 59.1 | 63.6 | 60.0 | 56.8 | 35.2 | 0.99 (GPU shared) |
| qwen3.5-0.8b | 1 | Apache-2.0 | 51.7 | 62.6 | 40.6 | 51.4 | 41.9 | - |
| lfm3-vl-2b@it512 | 2 | LFM Open License v1.0 | 61.1 | 62.4 | 68.1 | 52.7 | 37.1 | 7.33 (GPU not shared (busy 2% before)) |
| lfm3-vl-2b | 1 | LFM Open License (not Apache-2.0) | 48.5 | 57.6 | 52.5 | 58.1 | 37.1 | - |
<!-- /T -->

## Pinned vs round-1 Qwen3.5 files

Round 1 measured `qwen3.5-2b` / `qwen3.5-4b` files that are a different upload
from the revision the repo pins (their size and sha256 do not match the pinned
revision on the Hub; see `accuracy2-models.csv`). Round 2 ran the pinned files
at 64 image tokens with the same layout, paired label by label (exact McNemar;
the table also holds the other paired tests of this report):

<!-- T:paired -->
| A | B | cell | n | acc A | acc B | B-A (pts) | only A right | only B right | p (exact McNemar) |
|---|---|---|---|---|---|---|---|---|---|
| qwen3.5-2b@it64 | qwen3.5-2b-pinned@it64 | all | 746 | 60.5 | 59.1 | -1.3 | 24 | 14 | 0.143 |
| qwen3.5-2b@it64 | qwen3.5-2b-pinned@it64 | security_bool | 160 | 63.1 | 60.0 | -3.1 | 5 | 0 | 0.062 |
| qwen3.5-2b@it64 | qwen3.5-2b-pinned@it64 | robot_bool | 74 | 60.8 | 56.8 | -4.1 | 10 | 7 | 0.629 |
| qwen3.5-2b@it64 | qwen3.5-2b-pinned@it64 | wildlife_choice | 105 | 36.2 | 35.2 | -1.0 | 1 | 0 | 1.000 |
| qwen3.5-4b@it64 | qwen3.5-4b-pinned@it64 | all | 746 | 63.5 | 64.5 | +0.9 | 8 | 15 | 0.210 |
| qwen3.5-4b@it64 | qwen3.5-4b-pinned@it64 | security_bool | 160 | 51.9 | 55.0 | +3.1 | 1 | 6 | 0.125 |
| qwen3.5-4b@it64 | qwen3.5-4b-pinned@it64 | robot_bool | 74 | 56.8 | 58.1 | +1.4 | 0 | 1 | 1.000 |
| qwen3.5-4b@it64 | qwen3.5-4b-pinned@it64 | wildlife_choice | 105 | 39.0 | 40.0 | +1.0 | 0 | 1 | 1.000 |
| decision-4b@it256 | decision-4b-q8@it256 | all | 746 | 74.9 | 74.9 | +0.0 | 11 | 11 | 1.000 |
| decision-4b@it256 | decision-4b-q8@it256 | security_bool | 160 | 68.8 | 71.3 | +2.5 | 1 | 5 | 0.219 |
| decision-4b@it256 | decision-4b-q8@it256 | robot_bool | 74 | 77.0 | 75.7 | -1.4 | 2 | 1 | 1.000 |
| decision-4b@it256 | decision-4b-q8@it256 | wildlife_choice | 105 | 63.8 | 61.9 | -1.9 | 4 | 2 | 0.688 |
| decision-4b@it512 | decision-4b-q8@it512 | all | 746 | 76.5 | 76.5 | +0.0 | 9 | 9 | 1.000 |
| decision-4b@it512 | decision-4b-q8@it512 | security_bool | 160 | 70.6 | 73.1 | +2.5 | 2 | 6 | 0.289 |
| decision-4b@it512 | decision-4b-q8@it512 | robot_bool | 74 | 71.6 | 70.3 | -1.4 | 1 | 0 | 1.000 |
| decision-4b@it512 | decision-4b-q8@it512 | wildlife_choice | 105 | 68.6 | 67.6 | -1.0 | 2 | 1 | 1.000 |
| decision-4b-q8@it256 | decision-4b-q8@it512 | all | 746 | 74.9 | 76.5 | +1.6 | 20 | 32 | 0.126 |
| decision-4b-q8@it256 | decision-4b-q8@it512 | security_bool | 160 | 71.3 | 73.1 | +1.9 | 4 | 7 | 0.549 |
| decision-4b-q8@it256 | decision-4b-q8@it512 | robot_bool | 74 | 75.7 | 70.3 | -5.4 | 6 | 2 | 0.289 |
| decision-4b-q8@it256 | decision-4b-q8@it512 | wildlife_choice | 105 | 61.9 | 67.6 | +5.7 | 2 | 8 | 0.109 |
| qwen3.5-2b-pinned@it256 | qwen3.5-2b-pinned@it512 | all | 746 | 68.1 | 70.6 | +2.5 | 17 | 36 | 0.013 |
| qwen3.5-2b-pinned@it256 | qwen3.5-2b-pinned@it512 | security_bool | 160 | 71.3 | 71.3 | +0.0 | 6 | 6 | 1.000 |
| qwen3.5-2b-pinned@it256 | qwen3.5-2b-pinned@it512 | robot_bool | 74 | 56.8 | 60.8 | +4.1 | 0 | 3 | 0.250 |
| qwen3.5-2b-pinned@it256 | qwen3.5-2b-pinned@it512 | wildlife_choice | 105 | 53.3 | 59.0 | +5.7 | 3 | 9 | 0.146 |
| qwen3.5-4b-pinned@it256 | qwen3.5-4b-pinned@it512 | all | 746 | 70.4 | 71.6 | +1.2 | 19 | 28 | 0.243 |
| qwen3.5-4b-pinned@it256 | qwen3.5-4b-pinned@it512 | security_bool | 160 | 58.1 | 58.8 | +0.6 | 3 | 4 | 1.000 |
| qwen3.5-4b-pinned@it256 | qwen3.5-4b-pinned@it512 | robot_bool | 74 | 62.2 | 67.6 | +5.4 | 0 | 4 | 0.125 |
| qwen3.5-4b-pinned@it256 | qwen3.5-4b-pinned@it512 | wildlife_choice | 105 | 59.0 | 62.9 | +3.8 | 3 | 7 | 0.344 |
| decision-4b@it512 | zwz2-4b@it512 | all | 746 | 76.5 | 76.3 | -0.3 | 43 | 41 | 0.913 |
| decision-4b@it512 | zwz2-4b@it512 | security_bool | 160 | 70.6 | 68.1 | -2.5 | 12 | 8 | 0.503 |
| decision-4b@it512 | zwz2-4b@it512 | robot_bool | 74 | 71.6 | 71.6 | +0.0 | 4 | 4 | 1.000 |
| decision-4b@it512 | zwz2-4b@it512 | wildlife_choice | 105 | 68.6 | 70.5 | +1.9 | 3 | 5 | 0.727 |
| decision-4b@it512 | zoomgain-4b@it512 | all | 746 | 76.5 | 76.0 | -0.5 | 46 | 42 | 0.749 |
| decision-4b@it512 | zoomgain-4b@it512 | security_bool | 160 | 70.6 | 75.6 | +5.0 | 8 | 16 | 0.152 |
| decision-4b@it512 | zoomgain-4b@it512 | robot_bool | 74 | 71.6 | 62.2 | -9.5 | 16 | 9 | 0.230 |
| decision-4b@it512 | zoomgain-4b@it512 | wildlife_choice | 105 | 68.6 | 69.5 | +1.0 | 2 | 3 | 1.000 |
| decision-4b@it512 | clef-flash@it512 | all | 746 | 76.5 | 74.9 | -1.6 | 40 | 28 | 0.182 |
| decision-4b@it512 | clef-flash@it512 | security_bool | 160 | 70.6 | 55.6 | -15.0 | 25 | 1 | 0.000 |
| decision-4b@it512 | clef-flash@it512 | robot_bool | 74 | 71.6 | 70.3 | -1.4 | 4 | 3 | 1.000 |
| decision-4b@it512 | clef-flash@it512 | wildlife_choice | 105 | 68.6 | 76.2 | +7.6 | 3 | 11 | 0.057 |
| decision-4b@it512 | d3-mini@it512 | all | 746 | 76.5 | 73.3 | -3.2 | 37 | 13 | 0.001 |
| decision-4b@it512 | d3-mini@it512 | security_bool | 160 | 70.6 | 61.3 | -9.4 | 18 | 3 | 0.001 |
| decision-4b@it512 | d3-mini@it512 | robot_bool | 74 | 71.6 | 71.6 | +0.0 | 2 | 2 | 1.000 |
| decision-4b@it512 | d3-mini@it512 | wildlife_choice | 105 | 68.6 | 68.6 | +0.0 | 3 | 3 | 1.000 |
| h2o-lightning-4b@it512 | h2o-native@it512 | all | 746 | 72.7 | 73.2 | +0.5 | 14 | 18 | 0.597 |
| h2o-lightning-4b@it512 | h2o-native@it512 | security_bool | 160 | 58.8 | 58.8 | +0.0 | 3 | 3 | 1.000 |
| h2o-lightning-4b@it512 | h2o-native@it512 | robot_bool | 74 | 64.9 | 70.3 | +5.4 | 4 | 8 | 0.388 |
| h2o-lightning-4b@it512 | h2o-native@it512 | wildlife_choice | 105 | 69.5 | 68.6 | -1.0 | 1 | 0 | 1.000 |
| decision-4b@it512 | qwen4-35b-a3b@it512 | all | 746 | 76.5 | 74.3 | -2.3 | 57 | 40 | 0.104 |
| decision-4b@it512 | qwen4-35b-a3b@it512 | security_bool | 160 | 70.6 | 61.3 | -9.4 | 20 | 5 | 0.004 |
| decision-4b@it512 | qwen4-35b-a3b@it512 | robot_bool | 74 | 71.6 | 59.5 | -12.2 | 19 | 10 | 0.136 |
| decision-4b@it512 | qwen4-35b-a3b@it512 | wildlife_choice | 105 | 68.6 | 67.6 | -1.0 | 5 | 4 | 1.000 |
| decision-4b@it512 | gemma-4-26b-a4b@it512 | all | 746 | 76.5 | 72.0 | -4.6 | 57 | 23 | 0.000 |
| decision-4b@it512 | gemma-4-26b-a4b@it512 | security_bool | 160 | 70.6 | 61.9 | -8.7 | 18 | 4 | 0.004 |
| decision-4b@it512 | gemma-4-26b-a4b@it512 | robot_bool | 74 | 71.6 | 64.9 | -6.8 | 9 | 4 | 0.267 |
| decision-4b@it512 | gemma-4-26b-a4b@it512 | wildlife_choice | 105 | 68.6 | 59.0 | -9.5 | 12 | 2 | 0.013 |
| lfm3-vl-2b@it256 | lfm3-vl-2b@it512 | all | 746 | 61.3 | 61.1 | -0.1 | 30 | 29 | 1.000 |
| lfm3-vl-2b@it256 | lfm3-vl-2b@it512 | security_bool | 160 | 66.9 | 68.1 | +1.3 | 6 | 8 | 0.791 |
| lfm3-vl-2b@it256 | lfm3-vl-2b@it512 | robot_bool | 74 | 54.1 | 52.7 | -1.4 | 1 | 0 | 1.000 |
| lfm3-vl-2b@it256 | lfm3-vl-2b@it512 | wildlife_choice | 105 | 36.2 | 37.1 | +1.0 | 6 | 7 | 1.000 |
<!-- /T -->

The pinned 2B is 1.3 points lower overall (24 labels only right with the old
file, 14 only with the pinned one, p = 0.14) and the pinned 4B 0.9 points
higher (p = 0.21). No gate cell differs significantly (all p >= 0.06). **The
difference between the files is within noise**; the pinned files can be used.
The same table holds the Q4_K_M vs Q8_0 test of Decision-4B (no difference:
0.0 points overall at both 256 and 512 tokens, every cell p >= 0.2) and the
256 vs 512 token tests.

## Request profiles

Every server was started with `--jinja`; the template was read back through
`/props` and rendered through `/apply-template` with the request layout
(system, user[image], user[task]) and `chat_template_kwargs.enable_thinking =
false`.

| model | template family | no-thinking switch (checked in the rendered prompt) | route |
|---|---|---|---|
| Qwen3.5 2B/4B (pinned and round-1 files), Decision-4B Q4/Q8, ZoomGain-4B, ZwZ2-4B | Qwen3.5 ChatML | `enable_thinking=false` renders an empty `<think>\n\n</think>` block | logprobs |
| ZwZ-2B | ChatML without a think block | none needed (the template has no thinking part) | logprobs |
| MiniCPM-V-4.7-1B (root GGUF) | Qwen3.5 ChatML | thinking is off in the embedded template (card: root files cannot think); same kwarg sent, renders an empty think block | logprobs |
| LFM3-VL-2B | LFM ChatML (`<\|startoftext\|>`) | `enable_thinking=false` renders `<think></think>`; without it the template opens `<think>` | logit_bias |
| h2o-lightning-4b `stock-` file | Qwen3.5 ChatML | `enable_thinking=false` | logit_bias |
| h2o-lightning-4b decision file, vllm-d3-mini, Clef-Flash | native decision models | no chat; the server builds the prompt from the GGUF's decision metadata | `/v1/systemone` |

Notes per model:

- **LFM3-VL-2B.** Round 1 read it on the logprobs route and it started its
  answer with `{"` more than half the time. Round 2 uses the logit-bias route
  (logit bias +100 on the option letters, `top_k` = option count,
  `post_sampling_probs`), so every answer is a letter by construction, and
  thinking is switched off as above. It is still the least stable model on
  letter order (31 % of yes/no answers flip when the letters swap).
- **h2o-lightning-4b.** Its card says the `stock-` file in plain
  `llama-server` "gives ordinary chat" and that decisions need its launcher
  (a shim that serves a decision API) or the decision file. Round 2 measured
  both ways the pinned llama.cpp build allows: the `stock-` file with our
  prompt on the logit-bias route, and the decision file
  (`h2o-lightning-4b-Q8_0.gguf`, decision type `h2o-lightning`, temperatures
  in the file) on `/v1/systemone`, which is the prompt format the card
  documents for decisions. The card's launcher and shim were not run (they
  are extra code outside the pinned build).
- **ZwZ-2B / ZwZ2-4B / ZoomGain-4B** are Qwen3.5 fine-tunes for small-detail
  questions (causal GGUFs, stock architecture `qwen35`), served exactly like
  Qwen3.5.

## The decision endpoint (`/v1/systemone`)

Read from the pinned llama.cpp source (`tools/server/server-decision.cpp`,
`server-context.cpp`, README) and checked against a live d3-mini server:

- **Request:** `{"state": ..., "images": [data URLs], "questions": {id:
  {"type": "choice", "instructions": text, "criteria": {key: description}}}}`.
  Types: `choice`, `score` (2-10 levels), `noul` (probability of true). All
  images are placed before the state. Our runner sends every label of one
  frame in one request, state = the round-1 state line, criteria = the same
  option keys and descriptions as the chat route.
- **Response:** per question `choice` (top key), `probabilities` (per key, sum
  1, scaled by the temperatures stored in the GGUF; "not guaranteed to be
  calibrated for your data"), `confidence` (d3 and decision2: 1 - normalised
  entropy, so 0.26 for p = 0.79 on yes/no); `usage.input_tokens`. No text, no
  logprobs.
- **Limits:** up to 255 options per choice question for d3, h2o-lightning and
  clef; no limit on the number of questions in the code (40 questions in one
  d3 request worked). Count questions are asked as 12-option choices like on
  the chat route (`score` could carry them but its expected-index answer is
  not a count readout). For d3 and clef the whole prompt of a question must
  fit in `--ubatch-size` (servers ran with `-b 4096 -ub 4096`).
- **Cost:** d3-mini (non-causal) builds the full prompt with the image for
  every question: `input_tokens` is about 400 per question at 256 image
  tokens and 641 per question at 512, so a frame with N asks costs N image
  encodes and N full passes. h2o-lightning's decision file is also asked one
  question per pass. Clef-Flash reads all questions of a request in one prompt
  and answers them jointly.
- **Option order:** d3 and h2o-lightning see the order we send (their
  probabilities change between the listed and the swapped order on 650 and
  696 of 746 labels), but their answers rarely flip (2 % and 1 % of yes/no).
  Clef-Flash returned identical probabilities for both orders on all 746
  labels, so its "swapped" run is not an independent measurement.

**What it buys (paired with Decision-4B Q4 @512 on the same labels):**

| decision model | overall | security y/n | robot y/n | species | answers/s |
|---|---|---|---|---|---|
| Decision-4B Q4 @512, chat route (reference) | 76.5 | 70.6 | 71.6 | 68.6 | 2.53 (GPU shared) |
| d3-mini @512 | 73.3 (p 0.001) | 61.3 (p 0.001) | 71.6 | 68.6 | 2.00 |
| h2o-lightning decision file @512 | 73.2 | 58.8 | 70.3 | 68.6 | 3.53 |
| Clef-Flash @512 | 74.9 (p 0.18) | 55.6 (p < 0.001) | 70.3 | 76.2 (p 0.06) | 2.48 |

(p = exact McNemar vs the reference, given where it is below 0.2.)
The endpoint gives a clean probability per option with no letter readout and
no position effect, but no accuracy gain; d3-mini also costs one full image
pass per question. Calibration of the endpoint's probabilities is not better
than Decision-4B's either (yes/no ECE 0.107 for d3-mini and 0.189 for
Clef-Flash before fitting vs 0.056 for Decision-4B; see the calibration
table). Clef-Flash is the one decision model worth keeping in mind, as a
species/category reader.

## Calibration

ECE (10 bins) on the evaluation half of the clips before and after a
temperature fitted on the other half (per run and ask kind, base condition).

<!-- T:calibration -->
| run | yes/no ECE before / after (T) | choice | count |
|---|---|---|---|
| clef-flash@it256 | 0.180 / 0.068 (T 2.75) | 0.106 / 0.089 (T 0.78) | 0.193 / 0.153 (T 1.02) |
| clef-flash@it512 | 0.189 / 0.113 (T 2.51) | 0.165 / 0.097 (T 0.71) | 0.172 / 0.160 (T 1.02) |
| d3-mini@it256 | 0.104 / 0.093 (T 2.34) | 0.155 / 0.100 (T 1.41) | 0.166 / 0.162 (T 1.09) |
| d3-mini@it512 | 0.107 / 0.114 (T 2.40) | 0.122 / 0.111 (T 1.38) | 0.213 / 0.203 (T 1.12) |
| decision-4b-q8@it256 | 0.046 / 0.092 (T 1.44) | 0.157 / 0.058 (T 1.74) | 0.201 / 0.155 (T 1.41) |
| decision-4b-q8@it512 | 0.067 / 0.076 (T 1.38) | 0.147 / 0.063 (T 1.66) | 0.172 / 0.149 (T 1.38) |
| decision-4b-q8@it512+pair | 0.158 / 0.161 (T 2.57) | - | - |
| decision-4b-q8@it512+sys | 0.088 / 0.118 (T 1.86) | 0.193 / 0.085 (T 1.82) | 0.162 / 0.124 (T 1.35) |
| decision-4b@it256 | 0.081 / 0.060 (T 1.51) | 0.171 / 0.073 (T 1.82) | 0.200 / 0.145 (T 1.41) |
| decision-4b@it512 | 0.056 / 0.064 (T 1.48) | 0.172 / 0.064 (T 1.74) | 0.162 / 0.137 (T 1.41) |
| gemma-4-26b-a4b@it512 | 0.196 / 0.068 (T 8.51) | 0.321 / 0.113 (T 6.30) | 0.199 / 0.171 (T 3.09) |
| h2o-lightning-4b@it256 | 0.145 / 0.144 (T 1.38) | 0.087 / 0.097 (T 1.17) | 0.122 / 0.144 (T 0.98) |
| h2o-lightning-4b@it512 | 0.140 / 0.109 (T 1.32) | 0.079 / 0.085 (T 1.15) | 0.070 / 0.095 (T 0.93) |
| h2o-native@it256 | 0.143 / 0.121 (T 1.48) | 0.154 / 0.119 (T 1.29) | 0.162 / 0.186 (T 1.12) |
| h2o-native@it512 | 0.117 / 0.129 (T 1.44) | 0.115 / 0.077 (T 1.26) | 0.118 / 0.116 (T 1.05) |
| lfm3-vl-2b@it256 | 0.131 / 0.071 (T 2.04) | 0.493 / 0.212 (T 4.89) | 0.260 / 0.206 (T 2.63) |
| lfm3-vl-2b@it512 | 0.170 / 0.113 (T 2.51) | 0.483 / 0.270 (T 4.78) | 0.204 / 0.207 (T 1.82) |
| minicpm-v-4.7-1b@it256 | 0.178 / 0.043 (T 8.51) | 0.376 / 0.111 (T 4.57) | 0.365 / 0.268 (T 2.69) |
| minicpm-v-4.7-1b@it512 | 0.181 / 0.048 (T 8.51) | 0.368 / 0.129 (T 4.57) | 0.392 / 0.289 (T 2.75) |
| qwen3.5-2b-pinned@it256 | 0.112 / 0.050 (T 2.45) | 0.222 / 0.090 (T 2.19) | 0.308 / 0.204 (T 1.82) |
| qwen3.5-2b-pinned@it512 | 0.111 / 0.044 (T 2.19) | 0.207 / 0.138 (T 1.95) | 0.245 / 0.196 (T 1.58) |
| qwen3.5-2b-pinned@it64 | 0.173 / 0.095 (T 2.81) | 0.322 / 0.066 (T 2.95) | 0.287 / 0.169 (T 2.09) |
| qwen3.5-2b@it64 | 0.130 / 0.059 (T 3.02) | 0.291 / 0.045 (T 2.88) | 0.313 / 0.219 (T 2.45) |
| qwen3.5-4b-pinned@it256 | 0.158 / 0.070 (T 2.57) | 0.156 / 0.074 (T 1.48) | 0.104 / 0.165 (T 0.72) |
| qwen3.5-4b-pinned@it512 | 0.133 / 0.090 (T 2.29) | 0.147 / 0.096 (T 1.44) | 0.091 / 0.110 (T 0.66) |
| qwen3.5-4b-pinned@it64 | 0.132 / 0.080 (T 2.75) | 0.155 / 0.088 (T 1.74) | 0.132 / 0.098 (T 0.81) |
| qwen3.5-4b@it64 | 0.194 / 0.094 (T 3.16) | 0.134 / 0.081 (T 1.86) | 0.176 / 0.160 (T 0.93) |
| qwen4-35b-a3b@it512 | 0.230 / 0.095 (T 5.12) | 0.252 / 0.102 (T 3.16) | 0.170 / 0.128 (T 1.58) |
| zoomgain-4b@it256 | 0.085 / 0.064 (T 2.24) | 0.258 / 0.258 (T 6.75) | 0.175 / 0.175 (T 1.51) |
| zoomgain-4b@it512 | 0.094 / 0.091 (T 2.19) | 0.254 / 0.170 (T 4.57) | 0.138 / 0.086 (T 1.48) |
| zwz-2b@it256 | 0.166 / 0.043 (T 5.37) | 0.355 / 0.131 (T 5.24) | 0.265 / 0.182 (T 4.46) |
| zwz-2b@it512 | 0.203 / 0.064 (T 4.78) | 0.301 / 0.062 (T 5.24) | 0.271 / 0.162 (T 3.89) |
| zwz2-4b@it256 | 0.132 / 0.075 (T 3.31) | 0.157 / 0.229 (T 3.46) | 0.124 / 0.131 (T 1.26) |
| zwz2-4b@it512 | 0.141 / 0.097 (T 3.02) | 0.151 / 0.172 (T 2.75) | 0.119 / 0.122 (T 1.02) |
| zwz2-4b@it512+pair | 0.082 / 0.121 (T 2.13) | - | - |
| zwz2-4b@it512+sys | 0.123 / 0.088 (T 2.51) | 0.151 / 0.199 (T 3.02) | 0.097 / 0.110 (T 1.09) |
| zwz2-4b@it512+sys+pair | 0.080 / 0.082 (T 1.62) | - | - |
<!-- /T -->

## Letter-position bias (yes/no)

Same labels asked with the letters in the listed order and in a seeded
swapped order (systemone models: the swapped criteria order).

<!-- T:position -->
| run | kind | acc listed order | acc swapped | acc both orders averaged | answers that flip |
|---|---|---|---|---|---|
| clef-flash@it256 | bool | 74.1 | 74.1 | 74.1 | 0.0 |
| d3-mini@it256 | bool | 76.7 | 76.5 | 76.5 | 1.9 |
| decision-4b-q8@it256 | bool | 82.4 | 78.9 | 79.7 | 6.7 |
| decision-4b-q8@it512 | bool | 82.1 | 79.9 | 80.7 | 5.3 |
| h2o-lightning-4b@it256 | bool | 75.1 | 74.9 | 74.6 | 0.8 |
| h2o-native@it256 | bool | 76.2 | 75.4 | 75.7 | 0.8 |
| lfm3-vl-2b@it256 | bool | 76.2 | 65.0 | 78.3 | 31.0 |
| minicpm-v-4.7-1b@it256 | bool | 76.2 | 77.8 | 78.3 | 8.0 |
| qwen3.5-2b-pinned@it256 | bool | 79.1 | 75.4 | 75.4 | 14.4 |
| qwen3.5-2b-pinned@it512 | bool | 79.9 | 77.3 | 79.9 | 16.0 |
| qwen3.5-2b-pinned@it64 | bool | 73.3 | 71.4 | 71.9 | 12.6 |
| qwen3.5-4b-pinned@it256 | bool | 74.6 | 85.0 | 82.1 | 25.4 |
| qwen3.5-4b-pinned@it512 | bool | 75.7 | 85.0 | 80.2 | 23.3 |
| qwen3.5-4b-pinned@it64 | bool | 72.2 | 75.7 | 76.7 | 31.3 |
| zoomgain-4b@it256 | bool | 80.5 | 83.2 | 83.4 | 12.8 |
| zwz-2b@it256 | bool | 77.5 | 69.0 | 77.3 | 39.0 |
| zwz2-4b@it256 | bool | 79.1 | 82.4 | 82.1 | 8.6 |
| zwz2-4b@it512 | bool | 80.2 | 85.3 | 82.1 | 8.3 |
<!-- /T -->

Share of yes/no answers that change with the letter order: Clef-Flash 0 %
(order-invariant), h2o-lightning 1 %, d3-mini 2 %, Decision-4B Q8 5-7 %,
MiniCPM-V 8 %, ZwZ2-4B 8-9 %, ZoomGain-4B 13 %, pinned Qwen3.5-2B 13-16 %,
pinned Qwen3.5-4B 23-31 %, LFM3-VL-2B 31 %, ZwZ-2B 39 %. The fine-tunes for
decisions or small detail are far more stable than the stock Qwen3.5 files.

## Prompt levers

Run on the two best causal models at 512 tokens, Decision-4B Q8_0 and
ZwZ2-4B (Decision-4B Q4 and Q8 answer the same, so Q8 stands in for both):

- **both orders:** every yes/no asked with the letters in the listed and in
  the swapped order, probabilities averaged (from the `base` + `shuffle`
  runs, no extra requests for the measurement; doubles the asks in use);
- **task system line:** one sentence naming the camera kind (security,
  robot table, camera trap) appended to the generic system prompt;
- **frame pair:** for security yes/no only, the frame 1000 ms earlier is sent
  as a first image with a state line saying which image is which.

No cherry-picking: labels are split by clip into a fit half and an eval half
(the same hash split as the calibration). A lever is kept for a cell only if
it does not lower accuracy on the fit half; the eval-half numbers are the
result. p = exact McNemar on the eval half.

<!-- T:levers -->
| base run | lever | cell | fit n | fit delta | kept | eval n | eval without | eval with | eval delta | only without / only with | p |
|---|---|---|---|---|---|---|---|---|---|---|---|
| decision-4b-q8@it512 | both_orders | security_bool | 74 | -1.4 | no | 86 | 76.7 | 70.9 | -5.8 | 5/0 | 0.062 |
| decision-4b-q8@it512 | both_orders | robot_bool | 23 | +4.3 | yes | 51 | 66.7 | 66.7 | +0.0 | 1/1 | 1.000 |
| decision-4b-q8@it512 | both_orders | wildlife_choice | 49 | +0.0 | yes | 56 | 69.6 | 69.6 | +0.0 | 0/0 | 1.000 |
| decision-4b-q8@it512 | task_system | security_bool | 74 | -10.8 | no | 86 | 76.7 | 67.4 | -9.3 | 10/2 | 0.039 |
| decision-4b-q8@it512 | task_system | robot_bool | 23 | +4.3 | yes | 51 | 66.7 | 66.7 | +0.0 | 1/1 | 1.000 |
| decision-4b-q8@it512 | task_system | wildlife_choice | 49 | -4.1 | no | 56 | 69.6 | 67.9 | -1.8 | 1/0 | 1.000 |
| decision-4b-q8@it512 | frame_pair | security_bool | 74 | -2.7 | no | 86 | 76.7 | 69.8 | -7.0 | 7/1 | 0.070 |
| zwz2-4b@it512 | both_orders | security_bool | 74 | -2.7 | no | 86 | 68.6 | 79.1 | +10.5 | 1/10 | 0.012 |
| zwz2-4b@it512 | both_orders | robot_bool | 23 | +4.3 | yes | 51 | 70.6 | 70.6 | +0.0 | 0/0 | 1.000 |
| zwz2-4b@it512 | both_orders | wildlife_choice | 49 | +4.1 | yes | 56 | 73.2 | 73.2 | +0.0 | 2/2 | 1.000 |
| zwz2-4b@it512 | task_system | security_bool | 74 | +1.4 | yes | 86 | 68.6 | 69.8 | +1.2 | 2/3 | 1.000 |
| zwz2-4b@it512 | task_system | robot_bool | 23 | +4.3 | yes | 51 | 70.6 | 70.6 | +0.0 | 0/0 | 1.000 |
| zwz2-4b@it512 | task_system | wildlife_choice | 49 | -2.0 | no | 56 | 73.2 | 75.0 | +1.8 | 1/2 | 1.000 |
| zwz2-4b@it512 | frame_pair | security_bool | 74 | +5.4 | yes | 86 | 68.6 | 76.7 | +8.1 | 3/10 | 0.092 |
| zwz2-4b@it512 | system+pair | security_bool | 74 | +2.7 | yes | 86 | 68.6 | 82.6 | +14.0 | 3/15 | 0.008 |
<!-- /T -->

Findings:

- **Decision-4B:** no lever helps on any gate cell; all are rejected on the
  fit half or neutral. The task line costs 10 points on security (all labels,
  p = 0.001). Its letter-position effect is already small (5 % of yes/no
  answers flip), so both orders has nothing to fix.
- **ZwZ2-4B:** the frame pair is kept on the fit half and adds 8.1 points on
  the eval half (68.6 -> 76.7 %, p = 0.09; all labels +6.9, p = 0.03). Both
  orders adds 10.5 points on the eval half (p = 0.01) but lost 2.7 points on
  the fit half, so by the rule it is not kept. Task line + frame pair reaches
  82.6 % on the eval half (+14.0, p = 0.008), **but this combination was
  added after the single-lever results (both halves) had been seen, so it is
  not a clean held-out number**; it needs a confirmation run on new labels
  before it counts. Robot and species do not move with any lever.
- The frame pair halves the answer rate (two images per request).

## Label audit

`label_audit` lists the security and robot labels that all three best models
(Decision-4B Q8 @512, ZwZ2-4B @512, Clef-Flash @512) answer wrongly with
confidence >= 0.8: 14 labels (9 security, 5 robot; `accuracy2-audit.csv`). I looked at every one of the 14 frames (and zoomed
where small): 7 label wrong, 6 ambiguous, 1 model wrong
(`accuracy2-label-audit.csv` has the reason for each).

- **Label wrong (excluded from the adjusted figures):** `sec004-t22250-class`,
  `sec004-t22250-incident` (quiet street, no assault visible),
  `sec009-t8250-class`, `sec009-t8250-incident` (station square before the
  explosion), `sec011-t20750-class` (the person walks away), `rb000-end-in`
  (the pen is still in the gripper above the mug), `rb004-middle-where` (the
  lemon is already in the bowl, the gripper is empty).
- **Ambiguous (kept):** `sec011-t12250-class`, `sec011-t16500-class`,
  `sec013-t21250-incident`, `sec013-t23500-incident`, `rb009-end-in`,
  `rb009-end-where`.
- **Model wrong (kept):** `rb015-end-in`.

The pattern of round 1 holds: UCF-Crime "yes" labels are placed anywhere in
the official anomaly window, and single frames inside it often do not show
the incident; robot labels taken at "end" or "middle" times can miss the
moment of release or grasp. With only 7 exclusions the adjusted gate figures
move by 1-3 points; the audit used a strict bar (all three models, >= 0.8),
so more label errors are likely among the frames where the models disagree.
The label files were not changed.

Adjusted gate table (all runs, 7 ids removed: 5 security, 2 robot):

<!-- T:gate-adjusted -->
| run | licence | security y/n (95% CI, n) | robot y/n | wildlife species | G0 |
|---|---|---|---|---|---|
| decision-4b-q8@it256 | Apache-2.0 | 73.5 (66.1-79.9, n 155) | 76.7 (65.8-84.9, n 73) | 61.9 (52.4-70.6, n 105) | no |
| decision-4b@it256 | Apache-2.0 | 71.0 (63.4-77.5, n 155) | 78.1 (67.3-86.0, n 73) | 63.8 (54.3-72.4, n 105) | no |
| decision-4b-q8@it512 | Apache-2.0 | 75.5 (68.1-81.6, n 155) | 71.2 (60.0-80.3, n 73) | 67.6 (58.2-75.8, n 105) | no |
| decision-4b@it512 | Apache-2.0 | 72.9 (65.4-79.3, n 155) | 72.6 (61.4-81.5, n 73) | 68.6 (59.2-76.7, n 105) | no |
| zwz2-4b@it512 | Apache-2.0 (GGUF card) | 70.3 (62.7-77.0, n 155) | 72.6 (61.4-81.5, n 73) | 70.5 (61.2-78.4, n 105) | no |
| zoomgain-4b@it512 | none stated | 78.1 (70.9-83.9, n 155) | 63.0 (51.5-73.2, n 73) | 69.5 (60.2-77.5, n 105) | no |
| zwz2-4b@it256 | Apache-2.0 (GGUF card) | 68.4 (60.7-75.2, n 155) | 72.6 (61.4-81.5, n 73) | 66.7 (57.2-75.0, n 105) | no |
| zoomgain-4b@it256 | none stated | 76.8 (69.5-82.7, n 155) | 63.0 (51.5-73.2, n 73) | 64.8 (55.3-73.2, n 105) | no |
| d3-mini@it512 | Apache-2.0 | 63.2 (55.4-70.4, n 155) | 72.6 (61.4-81.5, n 73) | 68.6 (59.2-76.7, n 105) | no |
| d3-mini@it256 | Apache-2.0 | 61.3 (53.4-68.6, n 155) | 74.0 (62.9-82.7, n 73) | 63.8 (54.3-72.4, n 105) | no |
| qwen3.5-2b-pinned@it512 | Apache-2.0 | 73.5 (66.1-79.9, n 155) | 61.6 (50.2-71.9, n 73) | 59.0 (49.5-68.0, n 105) | no |
| zwz-2b@it512 | Apache-2.0 (GGUF card) | 71.0 (63.4-77.5, n 155) | 63.0 (51.5-73.2, n 73) | 61.9 (52.4-70.6, n 105) | no |
| zwz-2b@it256 | Apache-2.0 (GGUF card) | 73.5 (66.1-79.9, n 155) | 60.3 (48.8-70.7, n 73) | 52.4 (42.9-61.7, n 105) | no |
| h2o-native@it256 | Apache-2.0 | 60.0 (52.1-67.4, n 155) | 72.6 (61.4-81.5, n 73) | 64.8 (55.3-73.2, n 105) | no |
| h2o-native@it512 | Apache-2.0 | 60.6 (52.8-68.0, n 155) | 71.2 (60.0-80.3, n 73) | 68.6 (59.2-76.7, n 105) | no |
| minicpm-v-4.7-1b@it512 | Apache-2.0 | 65.8 (58.0-72.8, n 155) | 65.8 (54.3-75.6, n 73) | 56.2 (46.6-65.3, n 105) | no |
| qwen3.5-2b-pinned@it256 | Apache-2.0 | 72.9 (65.4-79.3, n 155) | 57.5 (46.1-68.2, n 73) | 53.3 (43.8-62.6, n 105) | no |
| gemma-4-26b-a4b@it512 | Apache-2.0 | 63.9 (56.1-71.0, n 155) | 65.8 (54.3-75.6, n 73) | 59.0 (49.5-68.0, n 105) | no |
| minicpm-v-4.7-1b@it256 | Apache-2.0 | 63.9 (56.1-71.0, n 155) | 65.8 (54.3-75.6, n 73) | 56.2 (46.6-65.3, n 105) | no |
| qwen3.5-4b-pinned@it512 | Apache-2.0 | 60.6 (52.8-68.0, n 155) | 68.5 (57.1-78.0, n 73) | 62.9 (53.3-71.5, n 105) | no |
| clef-flash@it512 | Apache-2.0 | 57.4 (49.5-64.9, n 155) | 71.2 (60.0-80.3, n 73) | 76.2 (67.2-83.3, n 105) | no |
| clef-flash@it256 | Apache-2.0 | 56.8 (48.9-64.3, n 155) | 69.9 (58.6-79.2, n 73) | 74.3 (65.2-81.7, n 105) | no |
| h2o-lightning-4b@it512 | Apache-2.0 | 60.6 (52.8-68.0, n 155) | 65.8 (54.3-75.6, n 73) | 69.5 (60.2-77.5, n 105) | no |
| qwen3.5-2b@it64 | Apache-2.0 | 64.5 (56.7-71.6, n 155) | 61.6 (50.2-71.9, n 73) | 36.2 (27.6-45.7, n 105) | no |
| h2o-lightning-4b@it256 | Apache-2.0 | 61.3 (53.4-68.6, n 155) | 63.0 (51.5-73.2, n 73) | 61.0 (51.4-69.7, n 105) | no |
| qwen3.5-4b-pinned@it256 | Apache-2.0 | 60.0 (52.1-67.4, n 155) | 63.0 (51.5-73.2, n 73) | 59.0 (49.5-68.0, n 105) | no |
| qwen4-35b-a3b@it512 | Apache-2.0 | 62.6 (54.7-69.8, n 155) | 60.3 (48.8-70.7, n 73) | 67.6 (58.2-75.8, n 105) | no |
| lfm3-vl-2b@it256 | LFM Open License v1.0 | 69.0 (61.4-75.8, n 155) | 53.4 (42.1-64.4, n 73) | 36.2 (27.6-45.7, n 105) | no |
| lfm3-vl-2b@it512 | LFM Open License v1.0 | 70.3 (62.7-77.0, n 155) | 52.1 (40.8-63.1, n 73) | 37.1 (28.5-46.7, n 105) | no |
| qwen3.5-2b-pinned@it64 | Apache-2.0 | 61.3 (53.4-68.6, n 155) | 57.5 (46.1-68.2, n 73) | 35.2 (26.8-44.7, n 105) | no |
| qwen3.5-4b-pinned@it64 | Apache-2.0 | 56.8 (48.9-64.3, n 155) | 58.9 (47.4-69.5, n 73) | 40.0 (31.1-49.6, n 105) | no |
| qwen3.5-4b@it64 | Apache-2.0 | 53.5 (45.7-61.2, n 155) | 57.5 (46.1-68.2, n 73) | 39.0 (30.3-48.6, n 105) | no |
<!-- /T -->

## Model files

Every file was checked against the Hugging Face API at the pinned revision:
size and LFS sha256 both match, except the round-1 Qwen3.5 2B/4B files
(different upload, as known from round 1). Decision-4B uses the Qwen3.5-4B
projector (same sha256 as the pinned `mmproj-F16.gguf`).

<!-- T:models -->
| dir | repo | revision | file | bytes | sha256 (full in CSV) | size+sha256 = Hub | licence |
|---|---|---|---|---|---|---|---|
| clef-flash | ggml-org/Clef-Flash-GGUF | c3d925454595 | Clef-Flash-Q4_K_M.gguf | 6732781824 | eef2968c238a80d4... | ok | Apache-2.0 |
| clef-flash | ggml-org/Clef-Flash-GGUF | c3d925454595 | mmproj-Clef-Flash-Q8_0.gguf | 624229728 | 9dd8bc279f57d33b... | ok | Apache-2.0 |
| d3-mini | ggml-org/vllm-d3-mini-GGUF | 8b29fd3b8737 | mmproj-vllm-d3-mini-Q8_0.gguf | 366894720 | bb79ba9f091df890... | ok | Apache-2.0 |
| d3-mini | ggml-org/vllm-d3-mini-GGUF | 8b29fd3b8737 | vllm-d3-mini-Q8_0.gguf | 5157835264 | a4639297e407dd58... | ok | Apache-2.0 |
| decision-4b | evalengine/decision-4b-gguf | 76b147cb5da4 | decision-4b-Q4_K_M.gguf | 2708804032 | d67a3c72a3665f8a... | ok | Apache-2.0 |
| decision-4b | evalengine/decision-4b-gguf | 76b147cb5da4 | mmproj-F16.gguf | 672423616 | cd88edcf8d031894... | mmproj from the Qwen3.5-4B pinned repo (same sha256) | Apache-2.0 |
| decision-4b-q8 | evalengine/decision-4b-gguf | 76b147cb5da4 | decision-4b-Q8_0.gguf | 4482402752 | f2519bcdc9452919... | ok | Apache-2.0 |
| decision-4b-q8 | evalengine/decision-4b-gguf | 76b147cb5da4 | mmproj-F16.gguf | 672423616 | cd88edcf8d031894... | mmproj from the Qwen3.5-4B pinned repo (same sha256) | Apache-2.0 |
| gemma-4-26b-a4b | ggml-org/gemma-4-26B-A4B-it-GGUF | 1ca99aae748b | gemma-4-26B-A4B-it-Q4_0.gguf | 14618145824 | d208665ab1cd3a69... | ok | Apache-2.0 |
| gemma-4-26b-a4b | ggml-org/gemma-4-26B-A4B-it-GGUF | 1ca99aae748b | mmproj-gemma-4-26B-A4B-it-Q8_0.gguf | 806408320 | cc4e855736da450b... | ok | Apache-2.0 |
| h2o-lightning-4b | h2oai/h2o-lightning-4b-gguf | 7b02f9d44f34 | h2o-lightning-4b-stock-Q8_0.gguf | 4482403392 | 55786a5e610a7c7e... | ok | Apache-2.0 |
| h2o-lightning-4b | h2oai/h2o-lightning-4b-gguf | 7b02f9d44f34 | mmproj-lightning-f16.gguf | 672423424 | ff1270df723c5b4d... | ok | Apache-2.0 |
| h2o-lightning-4b-native | h2oai/h2o-lightning-4b-gguf | 7b02f9d44f34 | h2o-lightning-4b-Q8_0.gguf | 4482407744 | 0bca1f27fd7efd3b... | ok | Apache-2.0 |
| h2o-lightning-4b-native | h2oai/h2o-lightning-4b-gguf | 7b02f9d44f34 | mmproj-lightning-f16.gguf | 672423424 | ff1270df723c5b4d... | ok | Apache-2.0 |
| lfm3-vl-2b | LiquidAI/LFM3-VL-2B-GGUF | 1add221a5ea6 | LFM3-VL-2B-Q4_K_M.gguf | 1099627808 | 56dac2e192ff0d9a... | ok | LFM Open License v1.0 |
| lfm3-vl-2b | LiquidAI/LFM3-VL-2B-GGUF | 1add221a5ea6 | mmproj-LFM3-VL-2B-F16.gguf | 378996032 | 1d8e6e58eefc093e... | ok | LFM Open License v1.0 |
| minicpm-v-4.7-1b | openbmb/MiniCPM-V-4.7-1B-gguf | e81247fa2eac | MiniCPM-V-4_7-1B-Q8_0.gguf | 1081517920 | 32322779352e9c6e... | ok | Apache-2.0 |
| minicpm-v-4.7-1b | openbmb/MiniCPM-V-4.7-1B-gguf | e81247fa2eac | mmproj-model-f16.gguf | 1110117984 | fb9cc047a3cdad53... | ok | Apache-2.0 |
| qwen3.5-2b | unsloth/Qwen3.5-2B-GGUF | f6d5376be1ed | Qwen3.5-2B-Q4_K_M.gguf | 1396198496 | 57a1085840f497d7... | no: a different upload than the pinned revision (round 1 file) | Apache-2.0 |
| qwen3.5-2b | unsloth/Qwen3.5-2B-GGUF | f6d5376be1ed | mmproj-F16.gguf | 668227264 | 7035e9cb8d7c6a96... | ok | Apache-2.0 |
| qwen3.5-2b-pinned | unsloth/Qwen3.5-2B-GGUF | f6d5376be1ed | Qwen3.5-2B-Q4_K_M.gguf | 1280835840 | aaf42c8b7c3cab2b... | ok | Apache-2.0 |
| qwen3.5-2b-pinned | unsloth/Qwen3.5-2B-GGUF | f6d5376be1ed | mmproj-F16.gguf | 668227264 | 7035e9cb8d7c6a96... | ok | Apache-2.0 |
| qwen3.5-4b | unsloth/Qwen3.5-4B-GGUF | e87f176479d0 | Qwen3.5-4B-Q4_K_M.gguf | 3013027808 | 13c16f426047e2de... | no: a different upload than the pinned revision (round 1 file) | Apache-2.0 |
| qwen3.5-4b | unsloth/Qwen3.5-4B-GGUF | e87f176479d0 | mmproj-F16.gguf | 672423616 | cd88edcf8d031894... | ok | Apache-2.0 |
| qwen3.5-4b-pinned | unsloth/Qwen3.5-4B-GGUF | e87f176479d0 | Qwen3.5-4B-Q4_K_M.gguf | 2740937888 | 00fe7986ff5f6b46... | ok | Apache-2.0 |
| qwen3.5-4b-pinned | unsloth/Qwen3.5-4B-GGUF | e87f176479d0 | mmproj-F16.gguf | 672423616 | cd88edcf8d031894... | ok | Apache-2.0 |
| qwen4-35b-a3b | ggml-org/Qwen4-35B-A3B-GGUF | a13293c9b6e0 | Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf | 10948032 | 3541f3a49fa53203... | ok | Apache-2.0 |
| qwen4-35b-a3b | ggml-org/Qwen4-35B-A3B-GGUF | a13293c9b6e0 | Qwen4-35B-A3B-Q4_K_M-00002-of-00003.gguf | 27989660224 | 5adee87dac6970b6... | ok | Apache-2.0 |
| qwen4-35b-a3b | ggml-org/Qwen4-35B-A3B-GGUF | a13293c9b6e0 | Qwen4-35B-A3B-Q4_K_M-00003-of-00003.gguf | 4897230240 | 70d8ede707bb6c36... | ok | Apache-2.0 |
| qwen4-35b-a3b | ggml-org/Qwen4-35B-A3B-GGUF | a13293c9b6e0 | mmproj-Qwen4-35B-A3B-Q8_0.gguf | 614194208 | a9a7a9f782a7865b... | ok | Apache-2.0 |
| zoomgain-4b | inclusionAI/ZoomGain-4B-GGUF | 851a0074adb9 | ZoomGain-4B-Q8_0.gguf | 4482402880 | bd0d87590e760b93... | ok | none stated |
| zoomgain-4b | inclusionAI/ZoomGain-4B-GGUF | 851a0074adb9 | mmproj-ZoomGain-4B-F16.gguf | 672423040 | 275abeceac4a4346... | ok | none stated |
| zwz-2b | inclusionAI/ZwZ-2B-GGUF | 438a15ae0a77 | ZwZ-2B-Q8_0.gguf | 2165040064 | 335b075e96966003... | ok | Apache-2.0 |
| zwz-2b | inclusionAI/ZwZ-2B-GGUF | 438a15ae0a77 | mmproj-ZwZ-2B-F16.gguf | 819394688 | aac8c055e7c641c5... | ok | Apache-2.0 |
| zwz2-4b | inclusionAI/ZwZ2-4B-GGUF | 2998cc8c43b4 | ZwZ2-4B-Q8_0.gguf | 4482403264 | 1855a987e83c40cd... | ok | Apache-2.0 |
| zwz2-4b | inclusionAI/ZwZ2-4B-GGUF | 2998cc8c43b4 | mmproj-ZwZ2-4B-F16.gguf | 672423008 | 675adfcd8abd1bf8... | ok | Apache-2.0 |
<!-- /T -->

## Runs affected by the GPU resets

Two GPU resets hit the inference host during round 2. The first killed the
eval server during the first attempt of `qwen3.5-2b-pinned@it64`; the run was
restarted on an identical server and resumed (the runner skips answered
(label, condition) pairs and only writes answered rows). The second reset did
not stop the eval server (its unit log shows no exit then); in-flight requests
are retried by the runner. Every run file was then checked: each has exactly
746 labels per condition, no duplicate (label, condition) pair and no row
without an option letter. No run needed a re-run.

One more server stop was ours: Gemma-4-26B-A4B at 512 image tokens aborted
twice with the llama.cpp assert "non-causal attention requires n_ubatch >=
n_tokens" (its image tokens are attended non-causally and did not fit the
default 512-token micro-batch). The 308 answers before the abort were kept;
the other 438 were asked on a server started with `-b 2048 -ub 2048` (same
model, same image tokens). The runner now stops at the first failed frame
instead of retrying every remaining frame against a dead server.

## Deep models (reference)

Gemma-4-26B-A4B (Q4_0) and Qwen4-35B-A3B (Q4_K_M), same labels, 512 image
tokens, `base` only, thinking off (Gemma: empty thought channel; Qwen4: the
template adds "Reasoning effort is set to off"):

| model | overall | cell mean | security y/n | robot y/n | species | answers/s |
|---|---|---|---|---|---|---|
| Decision-4B Q4 @512 | 76.5 | 82.4 | 70.6 | 71.6 | 68.6 | 2.53 (GPU shared) |
| Qwen4-35B-A3B @512 | 74.3 (p 0.10) | 80.4 | 61.3 (p 0.004) | 59.5 (p 0.14) | 67.6 | 1.63 |
| Gemma-4-26B-A4B @512 | 72.0 (p < 0.001) | 78.4 | 61.9 (p 0.004) | 64.9 | 59.0 (p 0.01) | 0.96 |

Both deep models are worse than the 4B decision model on the gate cells and
far less calibrated before fitting (yes/no ECE 0.23 and 0.20). A bigger
general model does not fix the security and robot cells on single frames;
the bottleneck is the frame + label, not model size.

## Recommendation

- **Default fast model: Decision-4B Q4_K_M (`evalengine/decision-4b-gguf`,
  the pinned Qwen3.5-4B projector), 512 image tokens, product chat layout,
  thinking off, letters read by logit bias or logprobs.** Use a fitted
  temperature of about 1.4-1.7 per ask kind (yes/no 1.48, choice 1.74, count
  1.41 at 512).
- Token cost per frame: about 633 prompt tokens for the first ask (512 image
  tokens + template + task) and about 122 for each further ask on the same
  frame (image prefix reused). At 256 tokens the first ask is about 359; take
  256 if the latency budget is tight: the paired difference is not
  significant (Q8: -1.6 points overall, p = 0.13; species -5.7, p = 0.11).
- Keep Q4_K_M: Q8_0 gives the same answers (9 vs 9 discordant labels).
- Not as default, but measured as better in one cell: ZoomGain-4B for
  security yes/no (+5.0 vs Decision-4B, p = 0.15, not significant; no licence
  stated for its weights) and Clef-Flash for species (+7.6, p = 0.06; needs a
  server that only serves `/v1/systemone`).
- The pinned Qwen3.5-2B is the cheapest acceptable fallback only at 512
  tokens (cell mean 75.3); at 64 tokens the Qwen3.5 2B/4B files name none of
  the 23 small-animal species labels.

## Not measured / limits

- One run per setting; no repeat runs, so run-to-run variance is not
  measured.
- The `abstain` option was not re-run in round 2.
- Image tokens 64 only for the pinned Qwen3.5 files; 1024 not re-run.
- LFM3-VL-2B with its proper profile (logit bias, thinking off) improved from
  48.5 % (round 1) to 61.3 % overall but stays last; its card's suggested
  sampling settings do not apply to a one-token readout.
- h2o-lightning's own launcher/shim and its `decision_index` mode were not
  run (not in the pinned llama.cpp build).
- Levers were measured on two models only, and the task line + frame pair
  combination on ZwZ2-4B needs a confirmation run on new labels.
- The audit looked only at labels all three best models get confidently
  wrong (14); the frames where models disagree with each other were not
  audited.
- No timings: answers/s are client rates with 8 (deep: 4) parallel requests;
  'GPU shared' runs overlapped another benchmark. Runs marked 'GPU not
  shared' had gpu_busy_percent <= 5 % just before the run; a short detector
  test under the GPU lock may still have overlapped.
- ZwZ2-4B, ZwZ-2B: Apache-2.0 per the GGUF repo card, the base repos state no
  licence; ZoomGain-4B states none.
- Valen and other models needing a custom or CPU-only runtime were not
  considered.
