# Wildlife counts and species through the product loop

Until now wildlife was measured on single frames, species only, with a fixed option list and
frames of up to 1920 px ([round 2](phase0-accuracy-round2.md)). This page measures what the
product would show: the **count ask** and a **species ask** compiled by the rule compiler,
asked on the beats of a clip at the ask's own cadence, through the change gate, the carry rule
and the median / majority trackers, on the frame size the sources really deliver (448 px).
Counts were never measured before. Decision-4B Q4_K_M at 256 and at 512 image tokens, the
product's request (three messages, logit-bias readout). Nothing was tuned for this page.

## Protocol

| | |
|---|---|
| Set | `bench/labels/wildlife.jsonl`: 33 camera-trap bursts of 3-5 stills (105 frames), Seattle(ish) Camera Traps. **Report half**: the 18 clips of the evaluation half of the hash split the earlier rounds used (56 frames: 40 with one animal, 10 with two, 6 empty). All 33 clips are in the CSV (`scope` column). |
| Clips | The set has no video, so each burst is played as a **slideshow**: every still is held for 6 s (a benchmark assumption, not a property of the footage; 3 s and 1 s are in the sensitivity table), encoded with the LGPL `mpeg4` encoder and decoded again by the product's own file source (5 fps, long side at most 448 px, MJPEG). The timestamps printed on the stills show that a real burst runs about one still a second. |
| Asks | Count: "How many animals are visible? People do not count." Species: "Is it a coyote, deer, dog, raccoon, rabbit, squirrel, bobcat, cat, bird or none?" Both compiled by `ask_rules.heuristic_spec` (count: options 0-10, 11+, cannot tell, median of the last 5 readings; species: ten options, something else, cannot tell, 3 votes of the last 5). Cadence 1 reading a second, the compiler's own. |
| Loop | `bench/spanbench/loop.py`: every beat the ask is due on is asked, the replay then runs the runtime's beat loop (`plan_beat`, change gate, carry, `AskTracker`) over the stored answers. |
| Scored | The state the product shows at every 5 fps beat of a still's hold, and at the last beat of the hold (the settled state). "Waiting" (no state yet) is wrong. |
| Intervals | 95 %, resampling whole clips (frames of one clip are not independent), 2,000 resamples. |
| Truth, species | The dataset's own image tag. |
| Truth, counts | See below. |

### How the count truth was obtained

The set has no human counts: the existing labels count the animal boxes of MegaDetector
v1000-redwood at confidence 0.5 or more, kept only where the detector agrees with the dataset
tag ([bench/README.md](../../bench/README.md)). The detector is not a model under test here, and
no model of this project labelled anything for this page. Counts are 0, 1 or 2 only.

A second, independent pass: the 56 report-half frames were looked at by the author, blind to
the detector's counts (four frames to a sheet at about 1000 px each), and counted by eye
([wildlife-count-audit.csv](data/wildlife-count-audit.csv), `blind_sure` says how sure that
count was).

| | frames | agree with the detector |
|---|---|---|
| counted with confidence | 40 | 40 (100 %) |
| counted but unsure (small animals, night infrared, eye-shine only) | 16 | 9 |
| all | 56 | 49 (88 %) |

The seven disagreements are all frames where an animal is a few pixels or only eye-shine
(`wl010` frames 0-2 are an eye-shine glint the detector boxed and the blind pass did not see;
`wl029` frame 0 and `wl032` frames 0-2 have a second animal the detector found and the blind
pass could not confirm). A zoom on the detector's boxes shows a glint or a dark shape in every
one of them, so they are probably right, but the second animals were **not independently
confirmed**. Counts of the unsure frames therefore rest on the detector alone. This is one
reader on one pass, not an inter-annotator agreement.

## Counting (report half, 18 clips, 56 frames)

Exact match and within one, % (95 % interval):

| reading | n | @256 exact | @256 within one | @512 exact | @512 within one |
|---|---|---|---|---|---|
| single frame, still up to 1920 px, no loop | 56 | 75.0 (54.8-94.4) | 98.2 (95.0-100.0) | 78.6 (56.9-96.3) | 98.2 (95.0-100.0) |
| **loop, frames 448 px (the product today), state shown, every beat of the hold** | 1680 | 53.6 (31.7-76.2) | 86.3 (72.2-98.1) | 53.9 (34.2-74.7) | 79.2 (64.9-92.6) |
| loop, 448 px, state at the last beat of the hold | 56 | 53.6 (32.1-75.9) | 87.5 (73.2-100.0) | 55.4 (35.5-75.0) | 80.4 (66.7-92.9) |
| loop, 448 px, latest single answer, every beat | 1680 | 58.9 (36.4-80.9) | 92.9 (81.7-100.0) | 61.3 (40.7-80.2) | 92.9 (81.7-100.0) |
| loop, **896 px frames**, state shown, every beat | 1680 | 69.6 (48.9-88.9) | 92.9 (83.3-100.0) | 74.4 (53.6-92.6) | 97.0 (92.5-100.0) |
| loop, 896 px, state at the last beat | 56 | 69.6 (50.0-88.9) | 92.9 (83.3-100.0) | 73.2 (53.2-92.6) | 96.4 (91.1-100.0) |

All 33 clips (n = 105 frames, 3,150 beats): single frame 74.3 / 80.0 % exact (@256 / @512),
the loop at 448 px 60.3 / 63.8 %, at 896 px 71.7 / 75.1 % ([data/wildlife-loop.csv](data/wildlife-loop.csv)).

What this says:

- **Within one animal the count is mostly right** (87-98 %), but only about half of the states
  the product shows at 448 px are exactly right (54-55 %, interval 32-76 %). The same model on
  the stills of up to 1920 px is right 75-79 % of the time. Of the roughly 21 points lost
  at 256 tokens, 16 are the frame size (the loop's latest single answer: 58.9 %) and 5 the
  loop (the median carrying the last still's readings over a change).
- **With 896 px frames the loop reaches 70 % (@256) and 73-74 % (@512)**, inside the interval
  of the single-frame result. The intervals are wide (18 clips): 54 against 70 is a 16-point
  difference on the same clips, but the sets are small. Same clips, same model, same asks;
  only `OPENSPAN03_FRAME_MAX_SIDE` changed (see below).
- The count is 80 % exact in no reading of the report half; at 512 tokens and a full-size
  still it comes closest (78.6 %, 95 % 56.9-96.3).

## Species (report half)

Exact match, % (95 % interval):

| reading | n | @256 | @512 |
|---|---|---|---|
| single frame, still up to 1920 px, no loop | 56 | 62.5 (42.2-81.5) | 66.1 (44.8-85.7) |
| **loop, 448 px (the product today), state shown, every beat of the hold** | 1680 | 36.9 (19.5-56.0) | 45.2 (26.2-66.0) |
| loop, 448 px, state at the last beat of the hold | 56 | 42.9 (23.2-64.3) | 51.8 (30.4-75.9) |
| loop, 448 px, latest single answer, every beat | 1680 | 52.4 (31.9-72.5) | 58.3 (36.1-80.9) |
| loop, 896 px, state shown, every beat | 1680 | 51.8 (32.1-70.4) | 52.4 (32.2-74.1) |
| loop, 896 px, state at the last beat | 56 | 57.1 (35.0-77.8) | 58.9 (36.2-83.3) |

All 33 clips: single frame 62.9 / 65.7 %, the loop at 448 px 37.3 / 44.1 % (state, every beat;
42.9 / 49.5 % at the last beat), at 896 px 48.6 / 51.4 % (54.3 / 58.1 %).

- **The product's species state is clearly below the single-frame figure**: 37-52 % against
  62-66 %. Two causes, both visible in the answers. (1) At 448 px, 32 % (@256) and 26 %
  (@512) of the readings of the report half carry no information (the model's top answer is
  "cannot tell", or its confidence is under 0.55); when the ask does answer it is right 63 %
  (@256) and 66 % (@512) of the time. (2) The majority tracker needs 3 votes of 5 readings,
  at 1 reading a second: until a still has three readings the state says "waiting"
  (counted wrong), and a settled state lags one change of still.
- The wording of the ask differs from round 2, which listed nine species plus "other" and
  "none", without a "cannot tell" option. The 63.8 % / 68.6 % of round 2 (105 frames) and
  the 62.9 % / 65.7 % here (the same 105 frames, the product's ask) agree.
- Frames of 896 px lift the species state by 7-15 points, less than they lift the count.

### Sensitivity to the time base (report half, 448 px, state at the last beat of the hold)

| ask | hold | @256 exact | @512 exact |
|---|---|---|---|
| count | 1 s (a real burst's rate) | 51.8 (30.0-74.1) | 53.6 (32.1-75.9) |
| count | 3 s | 55.4 (33.9-76.8) | 53.6 (33.9-74.1) |
| count | 6 s | 53.6 (32.1-75.9) | 55.4 (35.5-75.0) |
| species | 1 s | 8.9 (3.4-16.1) | 16.1 (8.9-24.1) |
| species | 3 s | 35.7 (16.1-57.1) | 48.2 (27.4-71.4) |
| species | 6 s | 42.9 (23.2-64.3) | 51.8 (30.4-75.9) |

The count does not depend on the time base. **The species state does**: a burst played at its
real rate (one still a second) gives each still one reading, and a 3-of-5 majority is
reached only on the third still, so the state is mostly "waiting". A species ask on a short
burst needs a lower vote count; a camera-trap burst is not a stream, and these asks are meant
for footage that stays in view for several seconds. This page does not claim the loop
numbers for any real animal video: none was measured.

## Next to Span-03's published figures

| | Span-03 (self-reported) | Open-Span-03, this page |
|---|---|---|
| species, watching at 2 frames/s | 29 of 45 (64 %) | 43-52 % of the states at the last beat of a 6 s hold (448 px, 56 frames, 18 clips); 57-59 % with 896 px frames |
| species, frame by frame | 33 of 45 (73 %) | 62.5-66.1 % (56 frames, stills of up to 1920 px) |
| counts, watching | 31 of 45 (69 %) | 54-55 % exact (448 px), 70-73 % exact (896 px), at the last beat of a 6 s hold |
| counts, frame by frame | 38 of 45 (84 %) | 75.0-78.6 % exact (full-size stills), 98 % within one |

What is and is not comparable: Span-03's numbers come from nine short demo clips (45 checks)
chosen by Respan, with their own questions and an unpublished scoring rule; ours are 56 frames
of 18 camera-trap bursts of a different dataset, with counts taken from a detector and
checked by one reader. Whether Span-03's "watching" means a state debounced over frames as
here is not stated. The intervals of both are wide enough that a 10-point gap is not a
difference either way. Read the table as "similar order of magnitude, with our counts and
species clearly below Span-03's frame-by-frame figures on the frame size the product sends
today, and closer on larger frames".

## What was not measured

- Latency and rate at 896 px frames (more bytes to the node, and on the 512-token server
  more image tokens): none. Rates are the maintainer's to measure (the runs here shared the
  GPU with a live stream).
- Real video of animals: the slideshow is static between changes, so the change gate carries
  answers; a moving animal changes the frame every beat and feeds more readings.
- One run per setting; the answers are read at temperature 0.
- Only Decision-4B at 256 and 512 tokens; no crop or detector for counting (the detector path
  of [perception](../perception.md) is a separate ask path, not measured here).

## Repeat

```
python -m spanbench.loop prepare --bench-root B --work W [--hold-s 6] [--max-side 448]
python -m spanbench.loop run --work W --url FAST_URL --key-file K --run NAME --out ROWS
python -m spanbench.loop stills --work W --bench-root B --url FAST_URL --key-file K --run NAME --out STILLS
python -m spanbench.loop report --work W --run NAME --rows ROWS --stills STILLS --out-dir DIR
```

`prepare` and `report` need the backend package, no GPU. Files: [data/wildlife-loop.csv](data/wildlife-loop.csv)
(one row per run, ask, reading and scope, with the intervals), [data/wildlife-loop-clips.csv](data/wildlife-loop-clips.csv)
(per frame of the report half: truth, the state at the end of the hold, the full-size
single-frame answer; `run` is `<model>-px<frame size>-hold<seconds>`),
[data/wildlife-count-audit.csv](data/wildlife-count-audit.csv).
