# Robot clips and the object-in-container ask: failure analysis, what was tried

Two results were under the 80 % bar ([phase0-events.md](phase0-events.md)): the robot cell
(Decision-4B @256: frame accuracy 67.5 %, balanced 62.9 %, 49 % of events found, 28 false alarms
an hour) and, inside it, the "is the object in the container" ask (about 70 false alarms an
hour at any debounce setting). This page looks at why, tries what needs no training, and says
what is left. Training is not touched: the models are the ones on disk, the changes are prompt
wording, image size, the debounce and the deep model's check.

## Protocol

- **Set.** The robot half of the event benchmark: 96 DROID clips (10-30 s) with two asks each, split into a
  **tune half** (49 clips) and a **report half** (47 clips) by the clip's source
  ([phase0-events.md](phase0-events.md#set-interval-labels-on-real-clips)). Asks: "Is the robot's gripper
  closed?" (gripper) and "Is the X in the Y?" (object in container; 96 clips, 40 with a positive
  interval). All footage is real.
- **Everything below was chosen on the tune half.** The report half was run **once**, at the end,
  for the one configuration the rule below picked (one run of 3,350 requests: robot, both asks). No setting, wording or
  model was looked at on the report half before that.
- **What is scored** (as in phase0-events): the state the product shows on every 5 fps beat inside
  a labelled span (frame accuracy; balanced accuracy = mean of the yes and no recalls), events
  found (a positive interval counts if the state is on for any beat of it), false alarms per hour
  of negative footage, 95 % intervals from resampling whole clips. The tune half holds 75
  positive events and **0.19 h of negative footage** (7 false alarms in the baseline): false
  alarms per hour have wide intervals. The "robot cell" rows replay both asks of a clip in one
  stream; the per-ask columns replay each ask alone.
- **Requests** are the product's own (`events_runner` product mode: rule-compiled ask, system
  prompt and task, three messages, logit-bias readout), Decision-4B Q4_K_M, every beat the
  ask's 2 Hz cadence makes due; replay through the product's `AskTracker` with its defaults.
  The saved rows of the earlier rounds were used where they exist (512 tokens at 448 px).
  The baseline at 256 tokens was run on the tune half for this page.
- **Paired differences** are against the baseline, with the same clips, resampling whole clips.

## Failure analysis (tune half, 256 tokens unless said)

**Gripper closed** (49 clips, 1,448 scored beats: 697 closed, 751 open)
1. Steady wrong answers, not flicker: the ask says "not closed" on 77 % of the closed beats (540
   of 697 at 256 tokens, 553 at 512) and is right on 96 % of the open ones. In 20 of 49 clips
   every closed beat is under 50 % p(yes).
2. The probabilities do not separate the classes: median p(yes) 0.42 on closed beats against
   0.37 on open ones, ranking AUC 0.68 (0.70 at 896 px). Lowering the enter threshold (0.2-0.3)
   turns the ask on for the whole clip (balanced 50 %); no debounce setting reaches more than
   64.7 %.
3. Frames viewed (6 closed moments the model missed): the gripper is a few tens of pixels in a
   448 px frame, often far from the camera; in one clip the arm is half out of view at a moment
   the label (from the arm's joint log) calls closed. Some labels cannot be answered from the
   frame.
4. 512 tokens (62.3 %) and 896 px frames (64.4 % balanced) change it by +/- 2 points.
5. The question is not ambiguous (closed against open), so wording moves it by +1 point.

**Object in container** (49 clips; only 44 scored beats in 15 clips are positive)
1. Steady wrong answers: 13 % of the "not yet in" beats say yes (80 of 614), in 13 of 49 clips,
   and the six false alarms of the default debounce last 6-19 s each: whole stretches, not
   flickers the debounce could absorb. Of the 15 clips with a positive moment, 9 have no
   positive beat over 50 %.
2. The false alarms are objects next to, on or above the container, or too small to see (a marker
   that is not visible in a table scene scored p(yes) 0.96; "the white object in the bowl";
   "the spatula in the holder").
3. The misses are objects already inside an opaque container (cabinet, drawer, pot): at that
   moment the object is not visible, so the label is not answerable from the frame.
4. At 448 px many objects are 5-15 px; 896 px frames move balanced accuracy by +2 (not significant).
5. Some questions are vague ("the black ... in the sink", "the white object", "the brown object"): the
   user's own wording leaves the model nothing to find.

## What was tried (tune half, in the order of cost)

Robot cell = both asks in one stream. Balanced accuracy with the paired difference to the first
row; the last two columns are per ask (balanced / events found % / false alarms per hour).

| tried | frame acc % | balanced % (95 % CI) | vs baseline | events found % | false alarms / h | object in container | gripper |
|---|---|---|---|---|---|---|---|
| 256 tokens, 448 px frames (the default) | 70.2 | 62.9 (56.2-70.0) |  | 46.7 | 37.6 | 80.4 / 68.4 / 71.7 | 62.8 / 39.3 / 9.7 |
| ask wording: the compiled text says what counts (below), 256 tokens, 448 px | 71.6 | 65.6 (59.3-72.4) | +2.7 (0.3 to 5.6) | 62.7 | 26.8 | 86.5 / 78.9 / 59.8 | 63.8 / 57.1 / 0.0 |
| debounce swept on tune (best of 2,880, per row) | 72.0 | 65.0 (57.7-72.0) | | 48.0 | 32.2 | 83.7 / 63.2 / 35.9 | 64.7 / 39.3 / 9.7 |
| `sensitivity: strict` | 65.3 | 52.0 (49.5-55.1) | | 13.3 | 10.7 | 65.1 / 36.8 / 23.9 | 51.7 / 5.4 / 0.0 |
| 512 tokens (High detail), 448 px | 70.2 | 63.0 (56.1-69.8) | +0.1 (-4.6 to 4.3) | 49.3 | 42.9 | 87.1 / 78.9 / 83.7 | 61.6 / 39.3 / 9.7 |
| 896 px frames, 256 tokens, wording | 71.4 | 66.1 (60.0-72.4) | +3.2 (0.4 to 6.4) | 61.3 | 32.2 | 86.3 / 78.9 / 47.8 | 63.9 / 55.4 / 19.5 |
| **896 px frames, 512 tokens** | 72.1 | 66.2 (58.7-73.0) | +3.3 (-0.9 to 8.5) | 56.0 | 37.6 | 82.7 / 73.7 / 71.7 | 64.4 / 50.0 / 9.7 |
| 896 px frames, 512 tokens, wording | 71.5 | 66.7 (59.8-73.1) | +3.8 (-0.2 to 8.0) | 62.7 | 42.9 | 84.2 / 78.9 / 95.6 | 65.5 / 57.1 / 0.0 |
| deep model checks every change to `on` (the product's own check), on the default | 70.2 | 62.9 (56.2-70.0) | 0.0 | 46.7 | 37.6 | 80.4 / 68.4 / 71.7 | 62.8 / 39.3 / 9.7 |
| the same check on 896 px, 512 tokens, wording | 71.5 | 66.7 (59.8-73.1) | +3.8 | 62.7 | 42.9 | 84.2 / 78.9 / 95.6 | 65.5 / 57.1 / 0.0 |
| Qwen3.5-2B (pinned file), 256 tokens, 448 px | 68.4 | 56.4 (51.1-63.3) | -6.5 (-11.5 to -1.6) | 17.3 | 5.4 | 63.9 / 26.3 / 12.0 | 55.6 / 14.3 / 0.0 |

Per ask, against the baseline (paired, balanced points): object in container: 512 tokens +6.7
(-0.9 to 17.0), wording +6.1 (-1.7 to 17.8); gripper: 512 tokens -1.2 (-5.3 to 2.3), 896 px +1.6
(-1.9 to 5.7), wording +1.0 (-0.9 to 3.4). Every one of these intervals is wide: the tune half
has 15 clips with a positive "in" moment.

What each lever did:

- **Wording** (`bench/spanbench/variants.py`). For "Is the X in the Y?" the probe became "Is the X inside the Y, not just next to it, on it or
  held above it?" and the options "Yes: the X is clearly inside the Y, not just next to it, on it or
  held above it." / "No: the X is outside the Y, not just next to it, on it or held above it (next to
  it, on it, above it or held in the gripper), or it cannot be seen." (the probe's tail leaked into
  the option text in `containment_both`; that clumsy text is what was measured, and
  `containment_options` has the clean one); for the gripper only the options: "Yes: the gripper's
  two fingers are pressed together or clamped on an object." / "No: the fingers are open and
  apart." / "The gripper is out of view or too small to see."
  For the container ask, options alone (+3.0 balanced
  points, -1.1 to 7.7) and probe plus options (+6.1, -1.7 to 17.8) were run; probe alone and a
  "holding an object" wording of the gripper question were dropped to save GPU time. The gain is
  real in the sample (events found 47 -> 63 %, false alarms 37.6 -> 26.8 an hour, the paired
  interval of the balanced difference just excludes 0) but small, and from one half of 49 clips.
- **Thresholds and the debounce.** Lowering p(yes) thresholds does not help: the readings do not
  separate. The best of the 2,880 settings of the earlier grid, picked on this half (enter 0.5 on 2
  readings, exit under 0.1 for 8 s, confidence floor 0.5), scores 65.0 % in the sample, which is
  optimistic by construction; the default ranks 143rd. `strict` loses most of the events (13 %
  found) and halves the balanced accuracy.
- **512 tokens.** No change for the cell (+0.1); the object-in-container ask gains in the sample
  and the gripper loses, neither significant.
- **Frame size.** The product sends 448 px frames to the model whatever the image-token setting:
  at 512 tokens a 448 x 336 frame is upscaled. Frames of 896 px (`OPENSPAN03_FRAME_MAX_SIDE`)
  give +3.3 balanced points at 512 tokens (-0.9 to 8.5) and +3.2 at 256 tokens with the wording.
  On wildlife the same change is much larger ([wildlife-loop.md](wildlife-loop.md)).
- **Crop or zoom to a region of interest.** Not available: an ask has no region. The `small`
  flag only adds a crop-and-zoom pass to the heatmap/localization, not to the decision frame
  (`AskSpec.small`, [perception.md](../perception.md)). Not built.
- **The deep model as a filter for false alarms.** The product already asks the deep model
  (Qwen3.5-9B, `services/escalation.py`) to confirm every change; the earlier replays ignored it. On
  all 464 beats where the default configuration reads "yes" in the tune half the deep model
  answered "A" (correct): **it rejected nothing**, including the 75 beats whose truth is "no"
  (601 of 601 on the 896 px run). Its P(A) is above 0.74 on every beat and ranks the true
  positives only barely above the false ones (AUC 0.66 gripper, 0.62 object in container).
  The replay of the confirmation therefore equals the replay without it, in false alarms and in
  delay. Rejecting below a P(A) threshold (0.90 / 0.95 / 0.98, not the product's rule) removes true events as fast as
  false ones: at 0.95, 36 % of events found, 26.8 false alarms an hour, balanced 58.1 %.
  A confirmation that agrees with a proposed answer is no check on a weak model's repeated
  mistakes.
- **Qwen3.5-2B** (pinned file, `os-serve eval`, stopped afterwards): clearly worse (-6.5), as in
  round 2; it finds 17 % of the events.

## One confirmation on the report half

Rule fixed before the last two tune runs were looked at: the candidate is the configuration with
the highest tune balanced accuracy of the robot cell; configurations within 0.5 points of it
tie, and among ties the one with fewer false alarms per hour wins (the rule of the sweep in
phase0-events). 896 px / 512 tokens / wording scores 66.67 %; 896 px / 512 tokens 66.22 %
(inside the band, 37.6 false alarms an hour against 42.9: it wins); 896 px / 256 tokens /
wording 66.11 % (0.56 points short of the band). The candidate is therefore **896 px frames, 512
tokens, the compiled text as it is (no wording change)**. It was run once on the report half; the baselines are the
saved report-half rows of the earlier rounds.

Report half (47 clips, 87 positive events, 0.18 h of negative footage), robot cell, both asks
in one stream, the product's defaults; paired differences against the baseline:

| configuration | frame acc % | balanced % | vs baseline | events found % | false alarms / h | object in container (bal / found / FA/h) | gripper |
|---|---|---|---|---|---|---|---|
| 256 tokens, 448 px (the default; saved rows) | 67.5 (62.6-72.5) | 62.9 (57.7-68.6) |  | 49.4 (36.4-63.1) | 28.0 (5.8-53.2) | 68.7 / 61.1 / 69.6 | 61.0 / 46.4 / 0.0 |
| 512 tokens, 448 px (saved rows) | 69.5 (65.2-73.9) | 65.9 (60.5-71.0) | +3.0 (-1.5 to 9.1) | 59.8 (45.8-73.6) | 33.6 (5.9-64.3) | 69.1 / 72.2 / 69.6 | 64.1 / 56.5 / 9.4 |
| **896 px, 512 tokens (the candidate, run once)** | 68.4 (64.4-72.7) | 65.5 (60.6-70.5) | +2.6 (-1.8 to 8.3) | 57.5 (43.9-70.2) | 28.0 (5.6-54.7) | 70.3 / 72.2 / 69.6 | 61.8 / 53.6 / 0.0 |

The candidate's gain on the report half (+2.6 balanced points, +0.9 frame accuracy) points
the same way as on the tune half (+3.3) but the interval includes 0, and it is **no better than
512 tokens at 448 px** (-0.4). The object-in-container ask keeps its 69.6 false alarms an hour
(5 alarms in 0.07 h of negative footage), the gripper ask is still wrong for whole stretches.
Taken alone this is not a gain; the setting is kept as an option because of the wildlife
result next to it.

## What changed in the product

- `OPENSPAN03_FRAME_MAX_SIDE` (backend setting, default 448 = unchanged): the long side of the frames
  every source hands to the models. Documented in [settings.md](../settings.md). Tested
  (`tests/unit/test_frame_size.py`: the default, the environment, the range 224-1920, the lifespan
  wiring of the file, camera and push sources, the file source's options).
- Nothing else. Wording, a swept debounce and 512 tokens are not made defaults: none cleared
  its interval on the tune half or was confirmed (on the report half the one configuration that was confirmed gained 2.6 points, not significant). They are recommendations per use in
  [asks.md](../asks.md#asks-that-stay-below-the-bar).
- The security and wildlife sets were not re-run for the product change: the default size is
  unchanged, so their requests are the same bytes as before. Their numbers at 896 px: wildlife
  [measured](wildlife-loop.md); security **not measured**.

## What still misses the bar, and why

| result | now | bar | verdict |
|---|---|---|---|
| Robot cell yes/no, frame accuracy | 67.5 % (62.6-72.5) default; 68.4 % (64.4-72.7) with 896 px frames and 512 tokens, report half | 80 % | **Misses**, with the whole interval under the bar. |
| Gripper closed | 61.3 % frame accuracy, balanced 61.0 (default); 62.0 / 61.8 at 896 px / 512 | 80 % | **Misses by about 18 points.** |
| Object in container | 83.4 % frame accuracy (passes), balanced 68.7 %, 69.6 false alarms an hour; 84.9 / 70.3 / 69.6 at 896 px / 512 | 80 % | The frame accuracy is above the bar only because nine beats in ten are "no"; as an alert it is not usable (70 false alarms an hour). **Misses in the sense that matters.** |
| Wildlife counts through the loop | 53.6 % exact at the default, 69.6-73.2 % with 896 px frames; within one 87-97 % | 80 % exact (the project's exact-count bar) | **Misses**; the frame size is the one lever found, and it recovers most of the gap to the single-frame figure (75-79 %). |
| Wildlife species through the loop | 42.9 % (256) / 51.8 % (512) at the last beat of a 6 s hold; 57.1 / 58.9 % with 896 px | 60 % (species bar of the gate) | **Misses by 1-17 points** and depends on how long the animal stays in view. |

My judgement, from the failure analysis and not tested further:

- **Gripper closed: only a better or a fine-tuned model would fix it.** The readings carry
  little information at the sizes tried (ranking AUC 0.68-0.70 at 256 tokens, 512 tokens and
  896 px alike, no wording or threshold moves it past 65 % balanced), the gripper is a few
  tens of pixels, and some "closed" moments are not visible in the frame at all. A crop on
  the gripper would put more pixels on it but the product has no region on an ask; that and a
  frame pair are the untested levers that need no training. Training is the likelier route.
- **Object in container: half a model problem, half not.** The false alarms (objects next to,
  on or above the container, or too small to see) are a visual-relation problem a better or
  fine-tuned model could reduce. The misses are different: when the object is already inside
  an opaque container (cabinet, drawer, pot) no frame shows it, and no frame-level model can
  answer. Only a state that remembers "the object went in" (a latched ask or an event rule) can,
  which is product logic and was not built or measured here.
- **Wildlife counts**: frame size is a setting and recovers most of the loss; the last 5-10
  points to 80 % are inside the noise of 56 frames and, past that, a detector (the counting
  path of [perception.md](../perception.md), not measured here) rather than a bigger fast model.
- **Species through the loop**: the single-frame figure passes (62.5-66.1 %), the loop does not,
  because a 3-of-5 majority needs a still to stay in view for several seconds. Lowering the
  vote count is a product setting that was not measured.
- Nothing tried on the robot asks (wording, thresholds, `strict`, 512 tokens, 896 px frames,
  the deep model's check, Qwen3.5-2B) moved them by more than about 3 balanced points; the wording was the only
  one whose tune interval excluded 0, and it was not run on the report half. The decision to train or not is the owner's.

## Not measured

- Latency and rate with 896 px frames: more bytes to the node (and more image tokens on the
  512 server). The runs here shared the GPU with a live stream; rates are the maintainer's.
- Security at 896 px; the wording on any ask other than these two.
- A crop to the gripper or the container (no region on an ask), a frame pair, fine-tuning.
- The deep model asked the question itself instead of confirming an answer.

Files: [data/robot-accuracy-tune.csv](data/robot-accuracy-tune.csv) (every row above, with
intervals), [data/robot-accuracy-report.csv](data/robot-accuracy-report.csv). Code:
`bench/spanbench/robot_tune.py` (scorer, sweep, paired differences),
`bench/spanbench/variants.py` (wording), `bench/spanbench/confirm.py` (deep checks),
`events.replay_clip(confirm=...)` (tested in `tests/test_events.py`).
