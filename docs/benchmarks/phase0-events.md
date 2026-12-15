# Phase 0: event-level accuracy (what the product reports)

Rounds 1 and 2 ([round 2](phase0-accuracy-round2.md)) measured single frames. The
product never reports a single frame: each yes/no ask is evaluated on the beats its
cadence makes due on a 5 fps stream, unchanged frames carry the last answer, and the
state shown (and alerted on) is the hysteresis state of `domain/aggregation.py`. This
round measures that state on whole real clips with interval labels. All footage is
real (UCF-Crime, DROID); drawn frames appear only in the unit tests of the scoring code.

## After the fix: the product defaults (the debounce round)

The first round found that the state machine lost most incidents because a reading that
could not tell reset the enter streak. The fix ([docs/asks.md](../asks.md)): the per-ask
tracker is now public in `domain/tracker.py` (the bench replays it, no private imports); a
reading is p(yes) against p(no); a reading with no information neither advances nor resets a
streak; one confident reading enters; the exit is a duration (4.5 s) so it holds at any
cadence; a stretch without information longer than 10 s shows `unknown`; all of it is
per-ask settings with these defaults, and stored asks with the old defaults read as the new
ones. Count and choice asks are unchanged (their abstentions take a window slot but reset
nothing; the benchmark covered yes/no asks only, so there is no evidence to change them).

**Default model.** The owner's default fast model is now Decision-4B at 256 image tokens
(the run `d4b256`); the 512-token run (`d4b512`) is kept beside it. Report half, whole real
clips, every number from replaying the saved answers (no GPU) through the product's own
tracker with the shipped defaults (95 % intervals: bootstrap over clips):

| model | cell | state | frame acc % | balanced % | incidents found % | false alarms / h | delay median s |
|---|---|---|---|---|---|---|---|
| Decision-4B @256 (default) | security | single frame (raw answer) | 81.7 (74.9-87.1) | 75.9 (64.5-82.9) | 77.4 (61.1-92.6) | 101.1 (50.7-163.9) | 1.3 |
| Decision-4B @256 (default) | security | **product defaults after the fix** | 83.0 (69.3-92.3) | 83.4 (71.5-91.3) | 77.4 (64.0-90.0) | 0.0 (0.0-0.0) | 0.6 |
| Decision-4B @256 (default) | security | `sensitivity: strict` | 83.4 (76.1-88.8) | 76.8 (60.4-85.7) | 33.9 (19.6-50.0) | 0.0 (0.0-0.0) | 2.3 |
| Decision-4B @256 (default) | robot | single frame (raw answer) | 66.8 (62.6-70.9) | 59.1 (55.5-63.1) | 58.6 (45.4-72.3) | 145.5 (86.8-215.6) | 0.3 |
| Decision-4B @256 (default) | robot | **product defaults after the fix** | 67.5 (62.6-72.2) | 62.9 (57.7-67.9) | 49.4 (36.8-62.3) | 28.0 (5.8-54.0) | 0.1 |
| Decision-4B @256 (default) | robot | `sensitivity: strict` | 61.1 (57.4-64.9) | 50.7 (48.5-53.0) | 8.1 (2.4-15.4) | 16.8 (0.0-38.1) | 0.2 |
| Decision-4B @512 | security | single frame (raw answer) | 83.0 (76.5-88.3) | 77.7 (66.5-84.7) | 79.0 (64.5-92.9) | 94.9 (37.0-175.3) | 1.0 |
| Decision-4B @512 | security | defaults before the fix (old tracker) | 75.0 (67.7-82.9) | 64.3 (54.3-69.2) | 17.7 (7.6-30.8) | 0.0 (0.0-0.0) | 2.0 |
| Decision-4B @512 | security | first round's choice (old tracker) | 85.1 (77.2-91.6) | 84.5 (74.6-90.7) | 74.2 (59.4-87.9) | 2.1 (0.0-6.4) | 0.6 |
| Decision-4B @512 | security | **product defaults after the fix** | 85.1 (77.2-91.6) | 84.5 (74.7-90.7) | 74.2 (59.4-87.9) | 2.1 (0.0-6.4) | 0.6 |
| Decision-4B @512 | security | `sensitivity: strict` | 84.1 (77.6-89.2) | 77.9 (61.2-86.5) | 40.3 (25.0-56.0) | 0.0 (0.0-0.0) | 2.0 |
| Decision-4B @512 | security | swept choice, tune half (not adopted) | 84.7 (76.7-91.4) | 85.8 (78.6-91.3) | 80.7 (66.7-93.1) | 4.1 (0.0-10.4) | 0.6 |
| Decision-4B @512 | robot | single frame (raw answer) | 66.3 (61.7-70.9) | 58.7 (54.4-63.1) | 57.5 (43.6-72.0) | 145.5 (79.9-228.8) | 0.3 |
| Decision-4B @512 | robot | defaults before the fix (old tracker) | 61.3 (57.5-64.9) | 51.2 (48.8-53.5) | 12.6 (5.4-21.5) | 11.2 (0.0-30.2) | 0.2 |
| Decision-4B @512 | robot | first round's choice (old tracker) | 69.5 (65.3-73.6) | 65.9 (60.2-71.0) | 59.8 (45.9-73.3) | 33.6 (6.0-68.0) | 0.1 |
| Decision-4B @512 | robot | **product defaults after the fix** | 69.5 (65.3-73.6) | 65.9 (60.2-71.0) | 59.8 (45.9-73.3) | 33.6 (6.0-68.0) | 0.1 |
| Decision-4B @512 | robot | `sensitivity: strict` | 61.2 (57.6-64.8) | 51.1 (48.9-53.4) | 12.6 (5.4-21.5) | 11.2 (0.0-30.2) | 0.2 |
| Decision-4B @512 | robot | swept choice, tune half (not adopted) | 71.7 (66.7-76.6) | 70.0 (64.2-75.6) | 70.1 (55.5-84.0) | 28.0 (5.8-54.0) | 0.1 |

- **The new defaults are the first round's choice.** Replayed through the new tracker, the
  first round's setting (enter at p >= 0.5 on one reading, off after 10 readings = 4.5 s at
  p <= 0.1) reproduces its 512 numbers to the digit (security 85.1 %, 74.2 % found, 2.1 false
  alarms/h; robot 69.5 %); only the flips per hour change (security 74.7 against 79.0, robot
  123 against 125), because a reading with no information no longer resets the streaks.
- **Security, default model (@256): 83.0 % (69.3-92.3)** at the frame level with the shipped
  defaults, balanced 83.4 %, 77 % of incidents found, no false alarm in 0.48 h; single
  frames: 81.7 % with 101 false alarms per hour. @512: 85.1 % (77.2-91.6), 74 % found, 2.1
  false alarms per hour; before the fix 75.0 % and 18 % found. The 256 interval is wide and
  its lower end is far under 80 %: probably around the bar, not proven, for either size.
- **Robot stays below the bar** (@256 67.5 % (62.6-72.2), @512 69.5 % (65.3-73.6)): the
  readings are wrong for whole stretches (gripper closed: 64 %), which no debounce repairs.
- **`strict`** (enter at p >= 0.7 on 3 readings in a row) is measured here too: it keeps the
  frame accuracy and trades the recall for fewer false alarms (@256 security 83.4 %, 34 % found,
  no false alarm; robot 61.1 %, 8 % found).
- **The default was not tuned on `d4b256`.** The 256 rows exist for the report half only
  (only the report half was run at 256), so there is no tune half to choose a setting on
  for this model without new GPU work: the defaults are the ones chosen on the `d4b512` tune
  half and scored on the 256 report half. Request for the maintainer: run
  `python -m spanbench.events_runner run --run d4b256 ...` against a Decision-4B @256 server
  for the tune-half clips (about 8,900 requests, GPU) and repeat the sweep with
  `events_report --sweep --sweep-run d4b256`.

### Lower reading rates

A stream does not always get the 2 readings per second the asks are due at. Idle GPU, one
stream (measured by the maintainer, not here): Decision-4B @256 gets about 2.6 readings/s with
one ask per beat, 2.0 with two, 1.4 with four, 0.9 with eight; @512 1.5 / 1.3 / 1.0 / 0.7. The
saved rows are at 2 Hz, so lower rates are made by keeping a share of the due beats (same
rows, same tracker, same defaults; every setting in seconds, so nothing is retuned): 2.00
(all), 1.33 (two of every three due beats: gaps of 0.4 s and 1.1 s alternate, an average rate),
1.00 (every second), 0.67 (every third). A stream that has 1 or 2 asks at @256 reads at the 2.00
row (the asks' own cadence caps it at 2 Hz), 4 asks at 1.33, 8 asks at about 1.00; at @512: 1 and
2 asks at 1.33, 4 asks at 1.00, 8 asks at 0.67. Report half, all asks of a cell:

| model | cell | state | frame acc % | balanced % | incidents found % | false alarms / h | delay median s |
|---|---|---|---|---|---|---|---|
| Decision-4B @256 | security | 2.00 readings/s | 83.0 (69.3-92.3) | 83.4 (71.5-91.3) | 77.4 (64.0-90.0) | 0.0 (0.0-0.0) | 0.6 |
| Decision-4B @256 | security | 1.33 readings/s | 88.0 (83.1-92.3) | 86.8 (78.6-91.1) | 74.2 (57.7-89.1) | 2.1 (0.0-6.1) | 0.8 |
| Decision-4B @256 | security | 1.00 readings/s | 82.9 (69.2-92.3) | 82.8 (70.2-91.1) | 74.2 (60.7-87.5) | 0.0 (0.0-0.0) | 0.8 |
| Decision-4B @256 | security | 0.67 readings/s | 85.2 (78.7-90.9) | 83.2 (73.2-89.2) | 66.1 (51.7-80.8) | 2.1 (0.0-6.1) | 1.1 |
| Decision-4B @256 | robot | 2.00 readings/s | 67.5 (62.6-72.2) | 62.9 (57.7-67.9) | 49.4 (36.8-62.3) | 28.0 (5.8-54.0) | 0.1 |
| Decision-4B @256 | robot | 1.33 readings/s | 67.4 (62.6-72.0) | 62.5 (57.5-67.5) | 47.1 (34.8-60.2) | 33.6 (10.9-61.4) | 0.1 |
| Decision-4B @256 | robot | 1.00 readings/s | 66.3 (61.7-71.0) | 61.2 (56.2-66.2) | 47.1 (34.8-60.8) | 33.6 (10.9-61.4) | 0.1 |
| Decision-4B @256 | robot | 0.67 readings/s | 65.6 (60.9-70.2) | 59.5 (54.8-64.4) | 40.2 (28.0-53.4) | 33.6 (10.9-61.4) | 0.1 |
| Decision-4B @512 | security | 2.00 readings/s | 85.1 (77.2-91.6) | 84.5 (74.7-90.7) | 74.2 (59.4-87.9) | 2.1 (0.0-6.4) | 0.6 |
| Decision-4B @512 | security | 1.33 readings/s | 86.3 (78.4-92.3) | 86.1 (77.4-91.4) | 74.2 (59.7-87.9) | 2.1 (0.0-6.4) | 1.0 |
| Decision-4B @512 | security | 1.00 readings/s | 85.7 (78.1-91.8) | 84.6 (74.9-90.6) | 72.6 (58.3-86.5) | 0.0 (0.0-0.0) | 1.0 |
| Decision-4B @512 | security | 0.67 readings/s | 86.5 (78.4-92.3) | 85.4 (75.5-91.1) | 71.0 (57.6-85.2) | 0.0 (0.0-0.0) | 1.0 |
| Decision-4B @512 | robot | 2.00 readings/s | 69.5 (65.3-73.6) | 65.9 (60.2-71.0) | 59.8 (45.9-73.3) | 33.6 (6.0-68.0) | 0.1 |
| Decision-4B @512 | robot | 1.33 readings/s | 68.8 (64.6-73.0) | 64.8 (59.3-69.9) | 57.5 (44.2-71.0) | 33.6 (11.0-61.2) | 0.1 |
| Decision-4B @512 | robot | 1.00 readings/s | 66.8 (62.3-71.0) | 61.7 (56.6-66.8) | 50.6 (36.6-65.1) | 22.4 (5.3-46.4) | 0.1 |
| Decision-4B @512 | robot | 0.67 readings/s | 64.4 (59.7-68.9) | 58.7 (53.8-63.6) | 42.5 (29.8-56.6) | 33.6 (11.0-61.2) | 0.1 |

- **Security keeps its frame accuracy down to 0.67 readings per second** (all intervals overlap
  the 2 Hz row; @256: 83.0 -> 85.2 %, @512 85.1 -> 86.5 %): the state is mostly decided by a
  long stretch of readings, and the exit and the stale display are durations. What degrades
  is the share of incidents found (@256 77 -> 66 %, @512 74 -> 71 %) and the delay (median
  0.6 -> 1.1 s @256, 0.6 -> 1.0 s @512; p90 up to 4.6 s).
- **Robot degrades with the rate** (@512 frame accuracy 69.5 -> 64.4 %, incidents found 60 -> 42
  %; @256 67.5 -> 65.6 %, 49 -> 40 %), from a weak start.
- The `unknown` display after 10 s without information is in seconds and did not trigger at
  any rate on these clips.

### Sweep beyond the first grid (tune half only)

The grid ([`events_report.GRID`](../../bench/spanbench/events_report.py), 2,880 settings,
scored on the tune half with the product's tracker): enter p 0.5-0.8, a confidence floor on
the yes/no pair 0.5-0.65, exit p 0.02-0.3 (first round: down to 0.1), exit duration 1-20 s
(first round: up to 4.5 s), enter count 1-3, with and without a 3-beat moving average. Choice
rule, fixed before the report half was scored: the highest balanced frame accuracy of the
state, the mean over the two cells so each weighs the same; settings within 0.005 of the best
are tied and the one with fewer false alarms per hour wins, then fewer flips. An adopted
setting had to beat the documented one on the report half: higher balanced accuracy, and
security frame accuracy not lower.

| scope (tune half) | best setting | balanced acc | false alarms / h | documented setting ranks |
|---|---|---|---|---|
| both cells | enter p >= 0.5 x1, exit p <= 0.2 for 12 s, floor 0.5 | 0.747 | 25.5 | 49th of 2,880 (0.719) |
| security | enter p >= 0.5 x1, exit p <= 0.05 for 8 s, floor 0.5 | 0.830 | 6.0 | 43rd (0.807) |
| robot | enter p >= 0.5 x1, exit p <= 0.3 for 20 s, floor 0.5 | 0.676 | 42.9 | 57th (0.630) |

The swept choice (row "not adopted" above) moved the exit to 12 s, the exit p to 0.2 and
the floor to 0.5. On the report half it is **not better in the sense of the rule**: balanced
accuracy is higher (security 85.8 against 84.5, robot 70.0 against 65.9) and so is the share
of incidents found (80.7 against 74.2 %), but security frame accuracy is 0.4 points lower
(84.7 against 85.1) and false alarms double (4.1 against 2.1 per hour, one more alarm in
0.48 h), and every interval overlaps the documented setting's. The documented setting stays
the default. Two of its values still sit on edges of the old grid (enter p 0.5, the lowest
useful: below it no beats p(yes) < p(no)), but the wider grid found nothing that is clearly
better on clips it had not seen. The exit duration of the swept choice (12 s) would also
keep a finished incident "on" for 12 s.

### Per ask family

Each family's own best setting on the tune half, scored on the report half (both asks of a
cell replayed in one stream, as in the product):

<!-- T:families -->
| family | state: setting | frame acc | balanced | incidents found | false alarms / h |
|---|---|---|---|---|---|
| security incident | product default (after fix): in>=0.5x1 out<=0.1 4.5s floor0.55 ma1 2.00Hz | 84.1 (71.0-93.1) | 83.5 (71.1-91.5) | 74.2 (59.4-88.6) % | 3.0 (0.0-9.8) |
| security incident | swept choice (both cells): in>=0.5x1 out<=0.2 12s floor0.5 ma1 2.00Hz | 84.9 (72.1-93.4) | 86.4 (75.4-92.7) | 80.6 (66.7-93.1) % | 6.0 (0.0-15.4) |
| security incident | tuned on this family alone: in>=0.5x1 out<=0.02 4.5s floor0.55 ma1 2.00Hz | 85.5 (72.4-93.9) | 86.3 (75.0-92.9) | 77.4 (63.6-90.6) % | 3.0 (0.0-9.8) |
| security class | product default (after fix): in>=0.5x1 out<=0.1 4.5s floor0.55 ma1 2.00Hz | 86.8 (81.5-91.6) | 86.5 (78.9-91.0) | 74.2 (57.1-89.7) % | 0.0 (0.0-0.0) |
| security class | swept choice (both cells): in>=0.5x1 out<=0.2 12s floor0.5 ma1 2.00Hz | 84.3 (73.8-92.0) | 84.6 (74.6-91.4) | 80.6 (67.6-93.3) % | 0.0 (0.0-0.0) |
| security class | tuned on this family alone: in>=0.5x1 out<=0.02 1s floor0.5 ma1 2.00Hz | 82.5 (71.9-90.3) | 82.7 (72.2-89.7) | 80.6 (67.6-93.3) % | 0.0 (0.0-0.0) |
| robot gripper | product default (after fix): in>=0.5x1 out<=0.1 4.5s floor0.55 ma1 2.00Hz | 64.4 (60.1-68.3) | 64.1 (59.3-68.4) | 56.5 (39.7-74.0) % | 9.4 (0.0-30.6) |
| robot gripper | swept choice (both cells): in>=0.5x1 out<=0.2 12s floor0.5 ma1 2.00Hz | 68.0 (63.2-72.8) | 67.9 (63.0-72.8) | 69.6 (51.5-87.1) % | 0.0 (0.0-0.0) |
| robot gripper | tuned on this family alone: in>=0.5x1 out<=0.02 8s floor0.5 ma1 2.00Hz | 67.3 (62.4-72.0) | 67.2 (62.1-72.0) | 68.1 (50.6-85.5) % | 0.0 (0.0-0.0) |
| robot object in container | product default (after fix): in>=0.5x1 out<=0.1 4.5s floor0.55 ma1 2.00Hz | 82.7 (71.6-93.1) | 69.1 (52.8-91.4) | 72.2 (50.0-92.3) % | 69.6 (14.6-132.2) |
| robot object in container | swept choice (both cells): in>=0.5x1 out<=0.2 12s floor0.5 ma1 2.00Hz | 81.2 (69.0-92.6) | 68.2 (51.6-90.7) | 72.2 (50.0-92.3) % | 69.6 (14.6-132.2) |
| robot object in container | tuned on this family alone: in>=0.5x2 out<=0.02 1s floor0.55 ma1 2.00Hz | 84.0 (73.5-93.6) | 69.1 (53.3-91.0) | 66.7 (42.3-88.2) % | 69.6 (14.6-132.2) |
<!-- /T -->

Does one default serve all? Within what these clips can tell, yes. Tuned alone, a family
gains +2.8 balanced points (security incident), +3.1 (robot gripper), 0.0 (object in a
container) and loses 3.7 (security class: its best tune setting does not carry over), all
far inside the intervals. What every best setting has in common: enter at p >= 0.5 on one
reading, a low exit p (0.02-0.3) and a slow exit; what differs is the exit duration (1-12 s)
and, for the object-in-container ask, two readings to enter. The object-in-container ask has
69.6 false alarms per hour at any setting: the model says "in the container" for objects that
are only next to it.

### What ran on real footage

Two real clips ran end to end through the runtime with the model's saved answers served by a
replay backend (`bench/spanbench/events_e2e.py`: the product's file source decodes the clip,
the compiled asks, the beat loop with change gate and carry, the tracker, persistence, the
events written and the alert rule all run; only the model is replaced by the answer it gave
to that frame). The events and the state of every decision stored by the runtime were then
compared with the replay the report scores:

| clip | asks | beats | decisions (carried) | model answers served | state-change events stored | events and states vs the report's replay | alerts written |
|---|---|---|---|---|---|---|---|
| sece030 (UCF-Crime, Fighting) | incident + class | 356 | 286 (18) | 268 | 3 + 3 | all equal (0 state mismatches) | 2 (one per ask: the second `on`, at 27 s, came 8 s after the first incident ended, inside the 60 s cooldown) |
| rbe017 (DROID) | gripper + in | 140 | 112 (18) | 94 | 1 + 1 | all equal (0 state mismatches) | 2 |

Repeat with `python -m spanbench.events_e2e --rows RUN.jsonl --frames FRAMES --clips
sece030,rbe017 --bench-root DIR --events-root DIR` (exit code 0 when everything matches). It
needs the clips and the saved rows, not the GPU. The two clips were picked from the report
half for having events on every ask; the unit tests of the harness use drawn frames, the
run above used the real ones.

## Summary of the first round (measured before the fix)


Measured on real clips, report half (whole clips never used for any choice), Decision-4B
Q4_K_M at 512 image tokens, the product's request and runtime replayed (95 % intervals:
bootstrap over clips). "Frame acc" = the state on every 5 fps beat inside a labelled
span, the direct counterpart of the 80 % bar; "balanced" = mean of the yes and no
recalls (the beats are about two thirds "no").

| cell | what is read | frame acc | balanced | incidents found (any beat) | false alarms / h |
|---|---|---|---|---|---|
| security | single frame (raw answer) | 83.0 (76.5-88.3) | 77.7 (66.5-84.7) | 79.0 (64.5-92.9) % | 94.9 (37.0-175.3) |
| security | product state, current defaults | 75.0 (67.7-82.9) | 64.3 (54.3-69.2) | 17.7 (7.6-30.8) % | 0.0 (0.0-0.0) |
| security | state, setting chosen on the tune half | 85.1 (77.2-91.6) | 84.5 (74.6-90.7) | 74.2 (59.4-87.9) % | 2.1 (0.0-6.4) |
| robot | single frame (raw answer) | 66.3 (61.7-70.9) | 58.7 (54.4-63.1) | 57.5 (43.6-72.0) % | 145.5 (79.9-228.8) |
| robot | product state, current defaults | 61.3 (57.5-64.9) | 51.2 (48.8-53.5) | 12.6 (5.4-21.5) % | 11.2 (0.0-30.2) |
| robot | state, setting chosen on the tune half | 69.5 (65.3-73.6) | 65.9 (60.2-71.0) | 59.8 (45.9-73.3) % | 33.6 (6.0-68.0) |

- **The product's current defaults make the state worse than a single frame**, on both
  cells: the state almost never turns on (security: 18 % of incidents found, robot:
  13 %). The cause is the "cannot tell" option the compiler adds to every bool ask:
  45 % (security; class questions 74 %) and 62 % (robot; gripper question 89 %) of
  the readings have "cannot tell" on top or a
  confidence under 0.55, the runtime feeds them as no reading, and each one resets the
  enter streak, so two positive readings in a row are rare.
- **With a debounce tuned on the tune half the security cell clears 80 % at the
  frame level on the report half**: 85.1 % (77.2-91.6), balanced 84.5 % (74.6-90.7),
  with 2 false alarms per hour of negative footage and 74 % of incidents found
  (median delay 0.6 s after the official window start). The lower ends of the
  intervals are under 80 %, so this is "probably above the bar", not proven. The
  chosen setting reads yes vs no only (the "cannot tell" probability left out), turns
  on at the first fresh p(yes) >= 0.5 and off after 10 fresh readings p(yes) <= 0.1 in
  a row (5 s at 2 Hz). Two of its values sit at the edge of the swept grid.
- **The robot cell stays far below 80 %** with any setting (69.5 %, balanced 65.9 %):
  the single readings are near chance on "is the gripper closed?" (59.7 %) at the
  product's 448 px frames, and debouncing cannot fix readings that are wrong for whole
  stretches.
- **ZwZ2-4B with task line + frame pair is not confirmed** on new labels: on 4,538
  beats of 34 new security clips it is 5.7 points *below* Decision-4B @512 per frame
  (79.6 vs 85.3 %; clip-bootstrap interval of the difference -11.1 to -0.1). It says
  "yes" far more (incidents found 94 % single frame, but 351 false alarms per hour);
  as the product would run it (current defaults) it finds 71 % of incidents with 26
  false alarms per hour, against 67 % and 2.4 per hour for Decision-4B with the chosen
  setting on the same clips. Its frame pair costs 1,206 prompt tokens on the first ask
  of a beat (Decision-4B single frame: 637); the second ask of a beat reuses the pair
  (107 tokens), but nothing carries over between beats.
- **256 image tokens** (report half only, scored with the setting chosen for 512):
  security 83.0 % frame / 83.4 % balanced with the chosen setting, robot 67.5 %; per
  frame on the same new clips 1.3 points below 512 on security (interval -2.4 to
  -0.3) and equal on robot. 512 stays the default.

## Set: interval labels on real clips

Files: `bench/labels/events-security.jsonl`, `bench/labels/events-robot.jsonl` (one
line per clip and ask: positive, negative and ignored intervals, split, provenance),
built by `bench/spanbench/datasets/fetch_events.py` from the frame set's clips plus new
clips pinned in `bench/spanbench/datasets/manifests/events-{security,robot}.json`.
No interval was drawn by hand; see the provenance column of each line.

- **Security** (UCF-Crime test videos): the 21 clips of the frame set plus 64 new test
  videos (34 anomaly videos: smallest files first, at most 3 per class, up to 40 MB;
  30 normal videos ordered by a hash of the name until about 25 min). Intervals come
  from the official temporal annotation: inside a window = incident; before the first
  window (up to 1 s before it) = no incident; 1 s before the first window, between
  windows and after the last window = not scored (the windows are coarse and the
  aftermath is often still in view); normal videos = no incident throughout. Asks: the
  generic incident question of the frame set on every clip, the class question on
  anomaly clips.
- **Robot** (DROID 1.0.1 success episodes, exterior camera 1): the 16 episodes of the
  frame set plus 80 new "put/place the X in/into the Y" episodes (hash order, at most 14
  candidates per lab, 8-40 s). "Is the robot's gripper closed?" comes from the gripper
  sensor in `trajectory.h5` (> 0.15 closed, < 0.05 open, 250 ms around each change not
  scored). "Is the X in the Y?": no before the gripper first closes (minus 0.5 s), yes
  from 1.5 s after the gripper opens for the last time to the end, the rest not scored.
  A first version took the release of the last long grasp and labelled the carry
  "no"; the gripper traces showed episodes that grasp again after placing and episodes
  that end with the object still held in the container, so the grasp-to-release
  stretch is now not scored.
- **Split:** whole clips, by a hash of the source id: tune half for every choice made
  here, report half scored once.

Frames: the product's own file source (`adapters/sources/ffmpeg.py`, 5 fps, long side
at most 448 px, MJPEG quality 5). UCF-Crime videos are 320x240, so they reach the model
at their own size; DROID frames are 448x252.

<!-- T:labels -->
| cell | half | ask | clips | new_clips | positive_intervals | positive_min | negative_min | beats |
|---|---|---|---|---|---|---|---|---|
| security | tune | all | 43 | 30 | 46 | 11.107 | 29.840 | 14252 |
| security | tune | incident | 43 | 30 | 23 | 5.553 | 23.443 | 9683 |
| security | tune | class | 22 | 14 | 23 | 5.553 | 6.397 | 4569 |
| security | report | all | 42 | 34 | 62 | 15.673 | 29.073 | 16628 |
| security | report | incident | 42 | 34 | 31 | 7.837 | 19.973 | 9945 |
| security | report | class | 27 | 20 | 31 | 7.837 | 9.100 | 6683 |
| security | all | all | 85 | 64 | 108 | 26.780 | 58.913 | 30880 |
| security | all | incident | 85 | 64 | 54 | 13.390 | 43.417 | 19628 |
| security | all | class | 49 | 34 | 54 | 13.390 | 15.497 | 11252 |
| robot | tune | all | 49 | 40 | 77 | 6.183 | 11.180 | 7804 |
| robot | tune | gripper | 49 | 40 | 56 | 5.823 | 6.160 | 3902 |
| robot | tune | in | 49 | 40 | 21 | 0.360 | 5.020 | 3902 |
| robot | report | all | 47 | 40 | 88 | 6.800 | 10.723 | 8326 |
| robot | report | gripper | 47 | 40 | 69 | 6.207 | 6.410 | 4163 |
| robot | report | in | 47 | 40 | 19 | 0.593 | 4.313 | 4163 |
| robot | all | all | 96 | 80 | 165 | 12.983 | 21.903 | 16130 |
| robot | all | gripper | 96 | 80 | 125 | 12.030 | 12.570 | 8065 |
| robot | all | in | 96 | 80 | 40 | 0.953 | 9.333 | 8065 |
<!-- /T -->

## Method

- **Requests:** the product's code end to end (`bench/spanbench/events_runner.py`,
  mode `product`): the question is compiled by the rule compiler
  (`ask_rules.heuristic_spec`), the request is built by
  `adapters/inference/{prompts,llama_chat}.py` (three messages, logit-bias route, the
  server model's profile: for Decision-4B the generic profile, temperature 1.0,
  covered-mass floor 0.5), options yes / no / cannot tell.
- **Beats and state machine** (the replay now runs the product's `AskTracker` from `domain/tracker.py`; the first round replayed the runtime's private `_AskState`, same logic): the runtime's beat loop is replayed per clip with the
  runtime's own pieces (`bench/spanbench/events.py`, `replay_clip`): the asks of a
  clip share one stream; an ask is due by its cadence (`domain/scheduling.Cadence`,
  2 Hz for bool asks from the compiler); a due beat is carried when the frame is
  unchanged against the last evaluated one (`domain/change.ChangeGate`), the answer is
  younger than `RuntimeConfig.max_carry_s` and the ask is settled
  (`_AskState.unsettled`), otherwise every due ask is evaluated (`plan_beat`); carried
  beats do not feed the aggregator; every fresh answer goes through the runtime's
  abstain rule (confidence under 0.55, or "cannot tell" on top = no reading) into the
  ask's own `_AskState` (`BoolAggregator` / `HysteresisConfig`). Because which due
  beats are evaluated depends on the answers, the runner asks every beat due at 2 Hz
  and the replay picks. The raw single-frame answer of a beat is the model's answer on
  the latest asked beat (at most 400 ms earlier).
- **Backend version:** measured on the backend of the first events round
  (the engine fix batch: carried beats no longer feed the streaks, an unsettled ask is
  asked again). No number in this document comes from the earlier state machine: the
  first replay (before the first events round was merged, carried beats fed) was discarded before any table was
  written.
- **Scores** (`bench/spanbench/events.py`, unit tests in
  `bench/spanbench/tests/test_events.py`): event recall (state on for any beat of an
  incident; and for at least half of its beats), detection delay (first on-beat minus
  interval start, found incidents), false alarms per hour of negative footage (runs
  of "on" that touch a negative span and no positive), state flips per hour, and
  frame-level accuracy of the debounced state and of the raw answer on the same beats.
  `unknown` counts as not on. 95 % intervals: bootstrap over clips (2000 resamples).

## Results: security yes/no

<!-- T:security -->
| run | ask | half | state | frame acc (95% CI) | balanced acc | events found, any (95% CI) | found, >= 50 % | delay median / p90 s | false alarms / h (95% CI) | flips / h | events | negative h | abstained % |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| d4b512 | all | tune | before fix: product default | 78.0 (68.4-86.9) | 59.4 (50.4-68.7) | 17.4 (4.0-35.0) | 10.9 (2.0-22.5) | 3.3 / 19.6 | 0.0 (0.0-0.0) | 20 | 46 | 0.50 | 30.6 |
| d4b512 | all | tune | before fix: chosen | 87.1 (81.6-91.8) | 80.8 (70.9-87.3) | 56.5 (37.0-73.8) | 52.2 (32.5-70.6) | 1.0 / 4.3 | 10.1 (2.2-20.2) | 59 | 46 | 0.50 | 3.4 |
| d4b512 | incident | tune | before fix: product default | 85.1 (75.5-92.2) | 61.2 (50.3-72.6) | 17.4 (4.0-35.0) | 13.0 (0.0-29.2) | 3.3 / 11.5 | 0.0 (0.0-0.0) | 17 | 23 | 0.39 | 17.2 |
| d4b512 | incident | tune | before fix: chosen | 92.0 (86.6-95.6) | 86.7 (78.0-92.0) | 60.9 (38.9-80.0) | 60.9 (38.9-80.0) | 0.1 / 3.0 | 7.7 (0.0-15.4) | 48 | 23 | 0.39 | 2.7 |
| d4b512 | class | tune | before fix: product default | 60.6 (49.5-70.5) | 57.6 (50.5-64.3) | 17.4 (4.2-31.8) | 8.7 (0.0-22.7) | 9.0 / 25.8 | 0.0 (0.0-0.0) | 28 | 23 | 0.11 | 59.0 |
| d4b512 | class | tune | before fix: chosen | 75.4 (62.3-84.5) | 74.1 (60.1-84.2) | 52.2 (30.4-72.7) | 43.5 (22.7-65.2) | 1.3 / 4.5 | 18.8 (0.0-43.2) | 83 | 23 | 0.11 | 5.1 |
| d4b512 | all | report | before fix: product default | 75.0 (67.7-82.9) | 64.3 (54.3-69.2) | 17.7 (7.6-30.8) | 11.3 (3.2-21.7) | 2.0 / 6.0 | 0.0 (0.0-0.0) | 23 | 62 | 0.48 | 45.5 |
| d4b512 | all | report | before fix: chosen | 85.1 (77.2-91.6) | 84.5 (74.6-90.7) | 74.2 (59.4-87.9) | 67.7 (52.1-82.8) | 0.6 / 2.5 | 2.1 (0.0-6.4) | 79 | 62 | 0.48 | 4.8 |
| d4b512 | incident | report | before fix: product default | 86.0 (78.3-91.4) | 75.1 (56.3-85.4) | 22.6 (8.3-40.0) | 16.1 (3.9-30.8) | 2.0 / 4.8 | 0.0 (0.0-0.0) | 20 | 31 | 0.33 | 26.6 |
| d4b512 | incident | report | before fix: chosen | 85.1 (72.3-93.6) | 85.7 (74.2-92.3) | 77.4 (63.6-90.6) | 74.2 (59.5-87.9) | 0.3 / 2.6 | 3.0 (0.0-9.8) | 72 | 31 | 0.33 | 3.1 |
| d4b512 | class | report | before fix: product default | 56.9 (42.1-70.8) | 53.5 (50.1-59.2) | 12.9 (3.0-26.7) | 6.5 (0.0-16.7) | 1.8 / 5.2 | 0.0 (0.0-0.0) | 27 | 31 | 0.15 | 73.6 |
| d4b512 | class | report | before fix: chosen | 86.8 (81.5-91.6) | 86.5 (78.8-91.0) | 74.2 (57.1-89.7) | 64.5 (46.9-80.7) | 0.6 / 2.6 | 0.0 (0.0-0.0) | 83 | 31 | 0.15 | 7.3 |
| zwz2 | all | report | before fix: product default | 83.4 (75.7-90.4) | 80.7 (70.5-88.3) | 70.8 (53.1-87.5) | 54.2 (35.7-71.7) | 1.0 / 2.9 | 26.3 (4.8-52.5) | 133 | 48 | 0.42 | 5.8 |
| zwz2 | all | report | before fix: chosen | 64.3 (50.3-78.1) | 72.1 (64.9-81.2) | 93.8 (86.5-100.0) | 87.5 (76.5-96.9) | 0.0 / 1.4 | 16.7 (6.5-30.2) | 65 | 48 | 0.42 | 5.8 |
| zwz2 | incident | report | before fix: product default | 91.7 (87.3-95.3) | 89.6 (81.3-92.9) | 70.8 (51.8-89.5) | 58.3 (38.5-79.0) | 1.0 / 2.5 | 20.2 (3.4-41.3) | 108 | 24 | 0.30 | 5.2 |
| zwz2 | incident | report | before fix: chosen | 63.5 (49.4-78.7) | 74.3 (66.3-83.4) | 95.8 (86.4-100.0) | 87.5 (75.0-100.0) | 0.0 / 0.9 | 20.2 (7.6-35.8) | 64 | 24 | 0.30 | 5.2 |
| zwz2 | class | report | before fix: product default | 69.8 (55.1-82.9) | 69.2 (52.2-82.5) | 70.8 (50.0-87.5) | 50.0 (29.2-69.6) | 0.6 / 2.9 | 41.4 (0.0-90.0) | 173 | 24 | 0.12 | 6.7 |
| zwz2 | class | report | before fix: chosen | 66.8 (47.6-83.6) | 68.5 (57.6-82.8) | 91.7 (78.3-100.0) | 87.5 (71.4-100.0) | 0.0 / 1.5 | 8.3 (0.0-29.0) | 68 | 24 | 0.12 | 6.7 |
| d4b256 | all | report | before fix: product default | 75.2 (67.9-83.4) | 64.9 (55.5-69.5) | 21.0 (10.3-33.9) | 16.1 (6.2-28.3) | 2.0 / 6.0 | 0.0 (0.0-0.0) | 26 | 62 | 0.48 | 44.7 |
| d4b256 | all | report | before fix: chosen | 83.0 (69.3-92.3) | 83.4 (71.5-91.3) | 77.4 (64.0-90.0) | 69.3 (55.4-83.3) | 0.6 / 3.7 | 0.0 (0.0-0.0) | 75 | 62 | 0.48 | 4.6 |
| d4b256 | incident | report | before fix: product default | 86.3 (79.1-91.4) | 76.2 (58.8-85.4) | 29.0 (13.6-46.7) | 25.8 (11.1-42.9) | 2.0 / 4.3 | 0.0 (0.0-0.0) | 25 | 31 | 0.33 | 26.9 |
| d4b256 | incident | report | before fix: chosen | 85.1 (72.1-94.0) | 85.2 (73.7-92.2) | 77.4 (63.6-90.6) | 71.0 (56.2-84.9) | 0.6 / 3.0 | 0.0 (0.0-0.0) | 63 | 31 | 0.33 | 2.9 |
| d4b256 | class | report | before fix: product default | 57.1 (42.2-70.9) | 53.7 (50.1-59.9) | 12.9 (3.0-26.7) | 6.5 (0.0-16.7) | 1.8 / 5.2 | 0.0 (0.0-0.0) | 27 | 31 | 0.15 | 71.1 |
| d4b256 | class | report | before fix: chosen | 79.4 (63.6-90.5) | 79.8 (65.3-90.1) | 77.4 (63.9-90.0) | 67.7 (51.8-82.8) | 0.6 / 4.0 | 0.0 (0.0-0.0) | 92 | 31 | 0.15 | 7.3 |
| d4b512 | all | tune | single-frame | 82.7 (74.3-90.1) | 68.7 (59.2-77.5) | 69.6 (50.0-86.1) | 26.1 (9.6-44.7) | 1.6 / 4.0 | 30.2 (11.8-54.0) | 431 | 46 | 0.50 | 3.4 |
| d4b512 | all | tune | product default (after fix) | 87.0 (81.6-91.8) | 80.7 (70.8-87.3) | 56.5 (37.0-73.8) | 52.2 (32.5-70.6) | 1.0 / 4.3 | 10.1 (2.2-20.2) | 59 | 46 | 0.50 | 3.4 |
| d4b512 | all | tune | strict | 82.3 (73.2-90.1) | 67.4 (54.7-78.4) | 30.4 (12.0-50.0) | 15.2 (2.5-30.8) | 3.8 / 14.0 | 0.0 (0.0-0.0) | 23 | 46 | 0.50 | 3.4 |
| d4b512 | all | tune | swept choice | 86.7 (80.8-91.6) | 81.9 (71.6-88.9) | 63.0 (44.0-79.5) | 56.5 (36.8-75.0) | 1.0 / 4.1 | 8.0 (0.0-17.0) | 52 | 46 | 0.50 | 0.0 |
| d4b512 | incident | tune | single-frame | 87.5 (79.5-93.4) | 68.6 (59.5-76.5) | 65.2 (43.5-83.3) | 30.4 (11.8-52.0) | 1.6 / 3.6 | 28.2 (8.4-60.7) | 342 | 23 | 0.39 | 2.7 |
| d4b512 | incident | tune | product default (after fix) | 91.9 (86.6-95.6) | 86.7 (78.0-92.0) | 60.9 (38.9-80.0) | 60.9 (38.9-80.0) | 0.1 / 3.0 | 7.7 (0.0-15.4) | 48 | 23 | 0.39 | 2.7 |
| d4b512 | incident | tune | strict | 87.5 (79.0-93.7) | 67.4 (54.6-78.5) | 30.4 (12.0-50.0) | 13.0 (0.0-28.6) | 4.0 / 11.1 | 0.0 (0.0-0.0) | 17 | 23 | 0.39 | 2.7 |
| d4b512 | incident | tune | swept choice | 90.4 (84.7-94.3) | 84.9 (75.0-91.0) | 60.9 (38.9-80.0) | 56.5 (33.3-76.2) | 0.1 / 3.0 | 7.7 (0.0-15.4) | 43 | 23 | 0.39 | 0.0 |
| d4b512 | class | tune | single-frame | 71.0 (58.6-80.8) | 68.9 (58.2-79.5) | 73.9 (54.5-91.3) | 21.7 (4.5-40.9) | 1.6 / 4.2 | 37.5 (10.1-67.3) | 619 | 23 | 0.11 | 5.1 |
| d4b512 | class | tune | product default (after fix) | 75.2 (62.1-84.3) | 73.9 (59.9-84.1) | 52.2 (30.4-72.7) | 43.5 (22.7-65.2) | 1.3 / 4.5 | 18.8 (0.0-43.2) | 83 | 23 | 0.11 | 5.1 |
| d4b512 | class | tune | strict | 69.6 (55.2-79.8) | 67.3 (54.1-78.8) | 30.4 (12.5-50.0) | 17.4 (4.2-34.8) | 3.0 / 12.7 | 0.0 (0.0-0.0) | 35 | 23 | 0.11 | 5.1 |
| d4b512 | class | tune | swept choice | 77.5 (66.1-85.3) | 76.7 (64.2-85.3) | 60.9 (39.1-80.0) | 56.5 (36.4-73.9) | 1.0 / 4.4 | 9.4 (0.0-27.1) | 67 | 23 | 0.11 | 0.0 |
| d4b512 | all | report | single-frame | 83.0 (76.5-88.3) | 77.7 (66.5-84.7) | 79.0 (64.5-92.9) | 38.7 (23.5-56.5) | 1.0 / 3.0 | 94.9 (37.0-175.3) | 483 | 62 | 0.48 | 4.8 |
| d4b512 | all | report | product default (after fix) | 85.1 (77.2-91.6) | 84.5 (74.7-90.7) | 74.2 (59.4-87.9) | 67.7 (52.1-82.8) | 0.6 / 2.5 | 2.1 (0.0-6.4) | 75 | 62 | 0.48 | 4.8 |
| d4b512 | all | report | strict | 84.1 (77.6-89.2) | 77.9 (61.2-86.5) | 40.3 (25.0-56.0) | 25.8 (12.1-40.0) | 2.0 / 7.6 | 0.0 (0.0-0.0) | 34 | 62 | 0.48 | 4.8 |
| d4b512 | all | report | swept choice | 84.7 (76.7-91.4) | 85.8 (78.6-91.3) | 80.6 (66.7-93.1) | 75.8 (62.9-89.1) | 0.6 / 2.6 | 4.1 (0.0-10.4) | 58 | 62 | 0.48 | 0.0 |
| d4b512 | incident | report | single-frame | 86.7 (80.5-91.6) | 79.3 (66.0-86.8) | 77.4 (61.1-92.6) | 41.9 (24.1-62.5) | 1.0 / 2.9 | 81.1 (29.9-153.5) | 357 | 31 | 0.33 | 3.1 |
| d4b512 | incident | report | product default (after fix) | 85.1 (72.2-93.6) | 85.7 (74.3-92.3) | 77.4 (63.6-90.6) | 74.2 (59.5-87.9) | 0.3 / 2.6 | 3.0 (0.0-9.8) | 71 | 31 | 0.33 | 3.1 |
| d4b512 | incident | report | strict | 87.1 (80.7-92.2) | 78.5 (61.8-87.3) | 45.2 (25.8-65.6) | 29.0 (12.1-48.4) | 2.0 / 7.0 | 0.0 (0.0-0.0) | 33 | 31 | 0.33 | 3.1 |
| d4b512 | incident | report | swept choice | 84.9 (72.0-93.4) | 86.4 (75.5-92.6) | 80.6 (66.7-93.1) | 77.4 (63.3-90.9) | 0.5 / 2.6 | 6.0 (0.0-15.4) | 54 | 31 | 0.33 | 0.0 |
| d4b512 | class | report | single-frame | 77.0 (68.1-84.0) | 75.7 (65.7-82.8) | 80.6 (67.6-93.3) | 35.5 (18.8-53.3) | 1.3 / 2.8 | 125.3 (33.6-277.4) | 671 | 31 | 0.15 | 7.3 |
| d4b512 | class | report | product default (after fix) | 86.8 (81.5-91.7) | 86.6 (78.9-91.1) | 74.2 (57.1-89.7) | 64.5 (46.9-80.6) | 0.6 / 2.6 | 0.0 (0.0-0.0) | 75 | 31 | 0.15 | 7.3 |
| d4b512 | class | report | strict | 80.4 (70.8-87.8) | 78.9 (60.5-88.4) | 35.5 (18.8-51.7) | 22.6 (9.4-37.1) | 2.1 / 7.6 | 0.0 (0.0-0.0) | 30 | 31 | 0.15 | 7.3 |
| d4b512 | class | report | swept choice | 84.1 (73.6-91.9) | 84.5 (74.5-91.3) | 80.6 (67.6-93.3) | 71.0 (55.9-85.7) | 0.6 / 2.4 | 0.0 (0.0-0.0) | 59 | 31 | 0.15 | 0.0 |
| zwz2 | all | report | single-frame | 79.8 (73.0-86.1) | 78.4 (70.5-85.6) | 93.8 (83.3-100.0) | 70.8 (52.0-88.5) | 0.1 / 2.6 | 351.2 (232.0-465.7) | 794 | 48 | 0.42 | 5.8 |
| zwz2 | all | report | product default (after fix) | 63.7 (50.1-77.2) | 71.6 (64.6-80.4) | 93.8 (86.5-100.0) | 87.5 (76.5-96.9) | 0.0 / 1.4 | 19.1 (8.2-33.4) | 67 | 48 | 0.42 | 5.8 |
| zwz2 | all | report | strict | 84.1 (75.6-92.2) | 82.6 (71.4-90.9) | 64.6 (50.0-79.3) | 52.1 (34.1-70.0) | 0.6 / 2.6 | 2.4 (0.0-8.9) | 43 | 48 | 0.42 | 5.8 |
| zwz2 | all | report | swept choice | 59.2 (44.2-73.6) | 68.6 (61.8-77.2) | 95.8 (89.1-100.0) | 89.6 (78.9-97.9) | 0.0 / 1.0 | 21.5 (10.2-36.9) | 57 | 48 | 0.42 | 0.0 |
| zwz2 | incident | report | single-frame | 86.2 (81.2-90.4) | 86.1 (78.3-90.3) | 91.7 (80.0-100.0) | 79.2 (59.3-95.8) | 0.1 / 1.6 | 298.9 (196.3-406.0) | 679 | 24 | 0.30 | 5.2 |
| zwz2 | incident | report | product default (after fix) | 62.6 (48.8-77.4) | 73.7 (65.9-82.6) | 95.8 (86.4-100.0) | 87.5 (75.0-100.0) | 0.0 / 0.9 | 23.5 (10.4-39.5) | 66 | 24 | 0.30 | 5.2 |
| zwz2 | incident | report | strict | 92.4 (87.8-96.1) | 90.2 (81.0-93.7) | 62.5 (41.9-83.3) | 50.0 (29.2-70.0) | 1.6 / 2.6 | 3.4 (0.0-11.8) | 38 | 24 | 0.30 | 5.2 |
| zwz2 | incident | report | swept choice | 55.7 (40.6-71.8) | 69.1 (61.5-78.5) | 100.0 (100.0-100.0) | 91.7 (80.0-100.0) | 0.0 / 0.9 | 26.9 (12.9-43.6) | 57 | 24 | 0.30 | 0.0 |
| zwz2 | class | report | single-frame | 68.3 (55.8-79.4) | 67.9 (54.8-79.2) | 95.8 (86.3-100.0) | 62.5 (41.6-81.8) | 0.1 / 3.0 | 479.8 (228.0-709.3) | 977 | 24 | 0.12 | 6.7 |
| zwz2 | class | report | product default (after fix) | 66.8 (47.6-83.6) | 68.5 (57.6-82.8) | 91.7 (78.3-100.0) | 87.5 (71.4-100.0) | 0.0 / 1.5 | 8.3 (0.0-29.0) | 68 | 24 | 0.12 | 6.7 |
| zwz2 | class | report | strict | 69.3 (50.5-87.2) | 69.4 (50.3-86.8) | 66.7 (45.8-83.3) | 54.2 (33.3-72.0) | 0.0 / 2.3 | 0.0 (0.0-0.0) | 51 | 24 | 0.12 | 6.7 |
| zwz2 | class | report | swept choice | 66.3 (46.5-83.2) | 68.3 (57.8-82.0) | 91.7 (78.3-100.0) | 87.5 (71.4-100.0) | 0.0 / 1.0 | 8.3 (0.0-29.0) | 58 | 24 | 0.12 | 0.0 |
| d4b256 | all | report | single-frame | 81.7 (74.9-87.1) | 75.9 (64.5-82.9) | 77.4 (61.1-92.6) | 37.1 (22.4-54.8) | 1.3 / 5.9 | 101.1 (50.7-163.9) | 496 | 62 | 0.48 | 4.6 |
| d4b256 | all | report | product default (after fix) | 83.0 (69.3-92.3) | 83.4 (71.5-91.3) | 77.4 (64.0-90.0) | 69.4 (55.4-83.3) | 0.6 / 3.7 | 0.0 (0.0-0.0) | 74 | 62 | 0.48 | 4.6 |
| d4b256 | all | report | strict | 83.4 (76.1-88.8) | 76.8 (60.4-85.7) | 33.9 (19.6-50.0) | 24.2 (12.5-37.5) | 2.3 / 7.6 | 0.0 (0.0-0.0) | 26 | 62 | 0.48 | 4.6 |
| d4b256 | all | report | swept choice | 82.0 (68.5-91.2) | 83.2 (71.6-90.7) | 79.0 (65.5-91.2) | 72.6 (59.7-85.3) | 0.1 / 3.4 | 6.2 (0.0-14.9) | 60 | 62 | 0.48 | 0.0 |
| d4b256 | incident | report | single-frame | 85.6 (79.3-90.7) | 78.0 (64.3-85.3) | 77.4 (61.1-92.6) | 35.5 (18.8-55.6) | 1.5 / 4.9 | 93.1 (41.1-164.0) | 367 | 31 | 0.33 | 2.9 |
| d4b256 | incident | report | product default (after fix) | 85.1 (72.1-94.0) | 85.2 (73.7-92.2) | 77.4 (63.6-90.6) | 71.0 (56.2-84.9) | 0.6 / 3.0 | 0.0 (0.0-0.0) | 63 | 31 | 0.33 | 2.9 |
| d4b256 | incident | report | strict | 87.8 (81.0-92.8) | 79.7 (63.0-88.0) | 38.7 (21.4-58.6) | 29.0 (13.2-46.7) | 2.2 / 4.1 | 0.0 (0.0-0.0) | 27 | 31 | 0.33 | 2.9 |
| d4b256 | incident | report | swept choice | 84.2 (71.2-93.0) | 85.3 (73.7-92.1) | 77.4 (63.6-90.6) | 74.2 (59.5-87.9) | 0.1 / 3.0 | 6.0 (0.0-15.1) | 52 | 31 | 0.33 | 0.0 |
| d4b256 | class | report | single-frame | 75.1 (65.9-82.2) | 73.6 (64.1-81.0) | 77.4 (60.6-93.1) | 38.7 (21.9-56.7) | 1.1 / 6.2 | 118.7 (44.5-245.9) | 687 | 31 | 0.15 | 7.3 |
| d4b256 | class | report | product default (after fix) | 79.4 (63.6-90.5) | 79.8 (65.3-90.1) | 77.4 (63.9-90.0) | 67.7 (51.9-82.8) | 0.6 / 4.0 | 0.0 (0.0-0.0) | 86 | 31 | 0.15 | 7.3 |
| d4b256 | class | report | strict | 76.2 (64.4-84.7) | 74.3 (56.4-85.2) | 29.0 (14.3-44.8) | 19.4 (6.7-33.3) | 2.6 / 12.1 | 0.0 (0.0-0.0) | 24 | 31 | 0.15 | 7.3 |
| d4b256 | class | report | swept choice | 78.5 (63.3-89.5) | 79.1 (65.8-89.1) | 80.6 (67.6-93.3) | 71.0 (56.2-85.7) | 0.6 / 3.2 | 6.6 (0.0-20.4) | 70 | 31 | 0.15 | 0.0 |
| d4b512 | all | report | product default (after fix) @2.00 Hz | 85.1 (77.2-91.6) | 84.5 (74.7-90.7) | 74.2 (59.4-87.9) | 67.7 (52.1-82.8) | 0.6 / 2.5 | 2.1 (0.0-6.4) | 75 | 62 | 0.48 | 4.8 |
| d4b512 | all | report | product default (after fix) @1.33 Hz | 86.3 (78.4-92.4) | 86.1 (77.4-91.4) | 74.2 (59.7-87.9) | 71.0 (57.1-84.9) | 1.0 / 2.6 | 2.1 (0.0-6.4) | 68 | 62 | 0.48 | 4.8 |
| d4b512 | all | report | product default (after fix) @1.00 Hz | 85.6 (78.1-91.9) | 84.6 (74.9-90.6) | 72.6 (58.3-86.5) | 66.1 (51.7-80.4) | 1.0 / 2.6 | 0.0 (0.0-0.0) | 68 | 62 | 0.48 | 4.8 |
| d4b512 | all | report | product default (after fix) @0.67 Hz | 86.5 (78.4-92.3) | 85.4 (75.5-91.1) | 71.0 (57.6-85.2) | 61.3 (48.3-76.7) | 1.0 / 2.7 | 0.0 (0.0-0.0) | 65 | 62 | 0.48 | 4.8 |
| d4b256 | all | report | product default (after fix) @2.00 Hz | 83.0 (69.3-92.3) | 83.4 (71.5-91.3) | 77.4 (64.0-90.0) | 69.4 (55.4-83.3) | 0.6 / 3.7 | 0.0 (0.0-0.0) | 74 | 62 | 0.48 | 4.6 |
| d4b256 | all | report | product default (after fix) @1.33 Hz | 88.0 (83.1-92.3) | 86.8 (78.6-91.1) | 74.2 (57.7-89.1) | 66.1 (50.0-82.6) | 0.8 / 5.3 | 2.1 (0.0-6.1) | 67 | 62 | 0.48 | 4.6 |
| d4b256 | all | report | product default (after fix) @1.00 Hz | 82.9 (69.2-92.3) | 82.8 (70.2-91.1) | 74.2 (60.7-87.5) | 69.4 (55.4-83.3) | 0.8 / 2.2 | 0.0 (0.0-0.0) | 78 | 62 | 0.48 | 4.6 |
| d4b256 | all | report | product default (after fix) @0.67 Hz | 85.2 (78.7-90.9) | 83.2 (73.3-89.2) | 66.1 (51.7-80.8) | 56.5 (42.2-71.7) | 1.1 / 4.6 | 2.1 (0.0-6.1) | 67 | 62 | 0.48 | 4.6 |
| d4b512 | all, new clips | report | single-frame | 85.3 (78.5-90.7) | 80.4 (66.8-87.5) | 72.9 (56.5-90.5) | 39.6 (22.7-60.9) | 1.0 / 1.9 | 95.6 (31.2-188.1) | 450 | 48 | 0.42 | 4.8 |
| d4b512 | all, new clips | report | product default (after fix) | 84.1 (75.8-91.6) | 83.6 (71.2-90.7) | 66.7 (51.5-83.3) | 62.5 (46.3-79.2) | 0.1 / 1.7 | 2.4 (0.0-7.4) | 68 | 48 | 0.42 | 4.8 |
| zwz2 | all, new clips | report | single-frame | 79.8 (73.0-86.1) | 78.4 (70.5-85.6) | 93.8 (83.3-100.0) | 70.8 (52.0-88.5) | 0.1 / 2.6 | 351.2 (232.0-465.7) | 794 | 48 | 0.42 | 5.8 |
| zwz2 | all, new clips | report | product default (after fix) | 63.7 (50.1-77.2) | 71.6 (64.6-80.4) | 93.8 (86.5-100.0) | 87.5 (76.5-96.9) | 0.0 / 1.4 | 19.1 (8.2-33.4) | 67 | 48 | 0.42 | 5.8 |
| d4b512 | all, new clips | report | single-frame | 85.3 (78.5-90.7) | 80.4 (66.8-87.5) | 72.9 (56.5-90.5) | 39.6 (22.7-60.9) | 1.0 / 1.9 | 95.6 (31.2-188.1) | 450 | 48 | 0.42 | 4.8 |
| d4b512 | all, new clips | report | product default (after fix) | 84.1 (75.8-91.6) | 83.6 (71.2-90.7) | 66.7 (51.5-83.3) | 62.5 (46.3-79.2) | 0.1 / 1.7 | 2.4 (0.0-7.4) | 68 | 48 | 0.42 | 4.8 |
| d4b256 | all, new clips | report | single-frame | 83.9 (77.1-89.6) | 78.7 (65.6-85.6) | 70.8 (52.2-90.0) | 35.4 (19.0-54.5) | 0.6 / 1.9 | 105.1 (51.4-172.1) | 471 | 48 | 0.42 | 5.0 |
| d4b256 | all, new clips | report | product default (after fix) | 82.3 (67.1-93.1) | 83.6 (70.2-92.1) | 70.8 (56.2-86.4) | 68.8 (54.5-84.0) | 0.1 / 1.6 | 0.0 (0.0-0.0) | 63 | 48 | 0.42 | 5.0 |
<!-- /T -->

## Results: robot yes/no

<!-- T:robot -->
| run | ask | half | state | frame acc (95% CI) | balanced acc | events found, any (95% CI) | found, >= 50 % | delay median / p90 s | false alarms / h (95% CI) | flips / h | events | negative h | abstained % |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| d4b512 | all | tune | before fix: product default | 64.4 (59.6-68.7) | 50.6 (49.4-51.9) | 13.3 (5.5-21.3) | 10.7 (3.8-18.5) | 0.1 / 3.6 | 10.7 (0.0-28.2) | 76 | 75 | 0.19 | 62.3 |
| d4b512 | all | tune | before fix: chosen | 70.2 (65.7-74.7) | 63.0 (56.7-69.8) | 49.3 (36.8-61.3) | 44.0 (32.0-55.6) | 0.1 / 3.2 | 42.9 (15.5-76.0) | 125 | 75 | 0.19 | 10.5 |
| d4b512 | gripper | tune | before fix: product default | 51.7 (46.9-56.1) | 50.4 (50.0-50.8) | 3.6 (0.0-8.9) | 1.8 (0.0-5.7) | 11.4 / 19.2 | 0.0 (0.0-0.0) | 9 | 56 | 0.10 | 88.0 |
| d4b512 | gripper | tune | before fix: chosen | 62.3 (56.9-68.0) | 61.6 (55.7-68.2) | 39.3 (26.4-53.8) | 32.1 (20.7-45.5) | 0.4 / 5.3 | 9.7 (0.0-32.0) | 101 | 56 | 0.10 | 15.1 |
| d4b512 | in | tune | before fix: product default | 92.6 (88.0-96.3) | 62.9 (52.3-77.5) | 42.1 (20.0-65.0) | 36.8 (14.3-60.0) | 0.1 / 0.2 | 23.9 (0.0-62.7) | 143 | 19 | 0.08 | 36.6 |
| d4b512 | in | tune | before fix: chosen | 87.9 (80.6-94.1) | 87.1 (76.3-94.3) | 79.0 (58.8-95.2) | 79.0 (58.8-95.2) | 0.1 / 0.2 | 83.7 (24.7-152.1) | 148 | 19 | 0.08 | 5.9 |
| d4b512 | all | report | before fix: product default | 61.3 (57.5-64.9) | 51.2 (48.8-53.5) | 12.6 (5.4-21.5) | 11.5 (4.4-20.5) | 0.2 / 3.7 | 11.2 (0.0-30.2) | 63 | 87 | 0.18 | 62.4 |
| d4b512 | all | report | before fix: chosen | 69.5 (65.3-73.6) | 65.9 (60.2-71.0) | 59.8 (45.9-73.3) | 48.3 (34.5-61.6) | 0.1 / 4.1 | 33.6 (6.0-68.0) | 125 | 87 | 0.18 | 9.9 |
| d4b512 | gripper | report | before fix: product default | 51.3 (47.7-55.2) | 50.5 (50.0-51.5) | 4.3 (0.0-10.3) | 2.9 (0.0-8.0) | 3.7 / 9.7 | 0.0 (0.0-0.0) | 13 | 69 | 0.11 | 89.1 |
| d4b512 | gripper | report | before fix: chosen | 64.4 (60.1-68.3) | 64.1 (59.3-68.5) | 56.5 (39.7-74.0) | 42.0 (26.5-58.2) | 0.1 / 4.6 | 9.4 (0.0-30.6) | 121 | 69 | 0.11 | 15.2 |
| d4b512 | in | report | before fix: product default | 86.9 (76.8-95.3) | 64.9 (52.2-87.1) | 44.4 (21.1-69.2) | 44.4 (21.1-69.2) | 0.1 / 0.2 | 27.8 (0.0-75.0) | 112 | 18 | 0.07 | 35.8 |
| d4b512 | in | report | before fix: chosen | 82.7 (71.5-93.0) | 68.8 (52.8-90.9) | 72.2 (50.0-92.3) | 72.2 (50.0-92.3) | 0.1 / 0.2 | 69.6 (14.6-132.2) | 130 | 18 | 0.07 | 4.6 |
| d4b256 | all | report | before fix: product default | 61.3 (57.5-65.2) | 51.1 (48.6-53.7) | 9.2 (3.3-16.7) | 8.1 (2.3-15.2) | 0.2 / 4.3 | 16.8 (0.0-38.1) | 56 | 87 | 0.18 | 61.8 |
| d4b256 | all | report | before fix: chosen | 67.5 (62.6-72.2) | 62.8 (57.7-67.9) | 49.4 (36.8-62.3) | 42.5 (30.0-55.6) | 0.1 / 4.2 | 28.0 (5.8-54.0) | 117 | 87 | 0.18 | 11.3 |
| d4b256 | gripper | report | before fix: product default | 51.6 (47.9-55.6) | 50.8 (50.0-52.3) | 2.9 (0.0-7.9) | 1.5 (0.0-5.1) | 6.0 / 9.4 | 0.0 (0.0-0.0) | 9 | 69 | 0.11 | 89.1 |
| d4b256 | gripper | report | before fix: chosen | 61.3 (56.4-66.1) | 61.0 (56.5-65.4) | 46.4 (31.9-63.2) | 37.7 (23.7-53.4) | 0.1 / 4.5 | 0.0 (0.0-0.0) | 112 | 69 | 0.11 | 18.0 |
| d4b256 | in | report | before fix: product default | 86.2 (76.5-94.8) | 62.1 (50.2-82.8) | 33.3 (11.1-57.9) | 33.3 (11.1-57.9) | 0.2 / 0.6 | 41.7 (0.0-94.2) | 104 | 18 | 0.07 | 34.4 |
| d4b256 | in | report | before fix: chosen | 83.3 (72.4-93.4) | 68.5 (52.4-90.6) | 61.1 (36.4-84.2) | 61.1 (36.4-84.2) | 0.1 / 0.2 | 69.6 (14.6-132.2) | 121 | 18 | 0.07 | 4.7 |
| d4b512 | all | tune | single-frame | 67.8 (63.7-71.6) | 57.3 (53.1-62.0) | 53.3 (41.2-66.7) | 21.3 (12.0-31.1) | 0.2 / 4.9 | 193.2 (130.2-265.2) | 639 | 75 | 0.19 | 10.5 |
| d4b512 | all | tune | product default (after fix) | 70.2 (65.7-74.7) | 63.0 (56.7-69.8) | 49.3 (36.8-61.3) | 44.0 (32.1-55.6) | 0.1 / 3.2 | 42.9 (15.5-76.0) | 122 | 75 | 0.19 | 10.5 |
| d4b512 | all | tune | strict | 64.7 (60.0-68.9) | 50.8 (49.8-52.0) | 13.3 (5.6-21.2) | 10.7 (4.2-17.1) | 0.1 / 4.1 | 10.7 (0.0-28.2) | 55 | 75 | 0.19 | 10.5 |
| d4b512 | all | tune | swept choice | 72.0 (66.6-77.0) | 67.6 (61.0-74.1) | 62.7 (50.7-75.4) | 53.3 (41.5-65.0) | 0.1 / 4.7 | 42.9 (15.9-74.9) | 145 | 75 | 0.19 | 0.0 |
| d4b512 | gripper | tune | single-frame | 59.6 (55.8-63.5) | 58.6 (54.7-63.1) | 53.6 (39.7-68.5) | 14.3 (5.6-24.1) | 0.7 / 5.2 | 146.1 (77.3-225.4) | 609 | 56 | 0.10 | 15.1 |
| d4b512 | gripper | tune | product default (after fix) | 62.3 (56.9-68.0) | 61.6 (55.7-68.2) | 39.3 (26.4-53.8) | 32.1 (20.7-45.5) | 0.4 / 5.3 | 9.7 (0.0-32.0) | 101 | 56 | 0.10 | 15.1 |
| d4b512 | gripper | tune | strict | 51.7 (46.9-55.9) | 50.3 (50.0-50.7) | 3.6 (0.0-8.9) | 0.0 (0.0-0.0) | 11.7 / 19.3 | 0.0 (0.0-0.0) | 9 | 56 | 0.10 | 15.1 |
| d4b512 | gripper | tune | swept choice | 66.7 (61.3-72.2) | 66.2 (60.4-72.2) | 55.4 (42.3-69.8) | 41.1 (29.1-54.7) | 0.1 / 5.5 | 0.0 (0.0-0.0) | 143 | 56 | 0.10 | 0.0 |
| d4b512 | in | tune | single-frame | 85.9 (79.4-91.6) | 58.1 (50.5-67.4) | 52.6 (29.4-75.0) | 42.1 (20.0-64.7) | 0.1 / 0.2 | 251.0 (131.7-389.1) | 669 | 19 | 0.08 | 5.9 |
| d4b512 | in | tune | product default (after fix) | 87.9 (80.6-94.1) | 87.1 (76.3-94.3) | 78.9 (58.8-95.2) | 78.9 (58.8-95.2) | 0.1 / 0.2 | 83.7 (24.7-152.1) | 143 | 19 | 0.08 | 5.9 |
| d4b512 | in | tune | strict | 93.6 (89.6-97.0) | 65.6 (53.6-80.9) | 42.1 (20.0-64.7) | 42.1 (20.0-64.7) | 0.1 / 0.2 | 23.9 (0.0-62.7) | 101 | 19 | 0.08 | 5.9 |
| d4b512 | in | tune | swept choice | 82.6 (73.4-90.9) | 84.2 (73.5-91.8) | 78.9 (58.8-95.2) | 78.9 (58.8-95.2) | 0.1 / 0.2 | 95.6 (35.7-166.7) | 148 | 19 | 0.08 | 0.0 |
| d4b512 | all | report | single-frame | 66.3 (61.7-70.8) | 58.7 (54.4-63.1) | 57.5 (43.6-72.0) | 26.4 (14.8-38.6) | 0.3 / 4.0 | 145.5 (79.9-228.8) | 551 | 87 | 0.18 | 9.9 |
| d4b512 | all | report | product default (after fix) | 69.5 (65.3-73.6) | 65.9 (60.2-71.0) | 59.8 (45.9-73.3) | 48.3 (34.5-61.6) | 0.1 / 4.1 | 33.6 (6.0-68.0) | 123 | 87 | 0.18 | 9.9 |
| d4b512 | all | report | strict | 61.2 (57.6-64.8) | 51.1 (48.9-53.4) | 12.6 (5.4-21.5) | 10.3 (4.1-17.8) | 0.2 / 4.3 | 11.2 (0.0-30.2) | 48 | 87 | 0.18 | 9.9 |
| d4b512 | all | report | swept choice | 71.7 (66.7-76.6) | 70.0 (64.2-75.6) | 70.1 (55.5-84.0) | 59.8 (45.8-73.6) | 0.1 / 3.9 | 28.0 (5.8-54.0) | 132 | 87 | 0.18 | 0.0 |
| d4b512 | gripper | report | single-frame | 59.7 (54.7-64.4) | 59.1 (55.6-62.8) | 56.5 (40.6-74.1) | 17.4 (7.9-28.6) | 1.0 / 4.6 | 121.7 (63.3-187.0) | 601 | 69 | 0.11 | 15.2 |
| d4b512 | gripper | report | product default (after fix) | 64.4 (60.1-68.3) | 64.1 (59.3-68.4) | 56.5 (39.7-74.0) | 42.0 (26.5-58.2) | 0.1 / 4.6 | 9.4 (0.0-30.6) | 121 | 69 | 0.11 | 15.2 |
| d4b512 | gripper | report | strict | 51.2 (47.6-55.1) | 50.4 (49.8-51.3) | 4.3 (0.0-10.3) | 1.4 (0.0-5.1) | 4.3 / 10.3 | 0.0 (0.0-0.0) | 13 | 69 | 0.11 | 15.2 |
| d4b512 | gripper | report | swept choice | 67.3 (62.4-72.0) | 67.2 (62.1-72.0) | 68.1 (50.6-85.5) | 55.1 (38.2-72.4) | 0.1 / 4.2 | 0.0 (0.0-0.0) | 147 | 69 | 0.11 | 0.0 |
| d4b512 | in | report | single-frame | 83.6 (73.5-92.8) | 62.5 (50.6-82.9) | 61.1 (36.8-83.3) | 61.1 (36.8-83.3) | 0.1 / 0.4 | 180.8 (54.2-341.9) | 502 | 18 | 0.07 | 4.6 |
| d4b512 | in | report | product default (after fix) | 82.7 (71.6-93.1) | 69.1 (52.8-91.4) | 72.2 (50.0-92.3) | 72.2 (50.0-92.3) | 0.1 / 0.2 | 69.6 (14.6-132.2) | 125 | 18 | 0.07 | 4.6 |
| d4b512 | in | report | strict | 87.1 (77.3-95.3) | 64.8 (52.2-86.8) | 44.4 (21.1-69.2) | 44.4 (21.1-69.2) | 0.1 / 0.2 | 27.8 (0.0-75.0) | 82 | 18 | 0.07 | 4.6 |
| d4b512 | in | report | swept choice | 81.2 (69.0-92.6) | 68.2 (51.6-90.7) | 72.2 (50.0-92.3) | 72.2 (50.0-92.3) | 0.1 / 0.2 | 69.6 (14.6-132.2) | 112 | 18 | 0.07 | 0.0 |
| d4b256 | all | report | single-frame | 66.7 (62.6-70.9) | 59.1 (55.4-63.1) | 58.6 (45.3-72.3) | 24.1 (12.8-36.0) | 0.3 / 3.8 | 145.5 (86.8-215.6) | 588 | 87 | 0.18 | 11.3 |
| d4b256 | all | report | product default (after fix) | 67.5 (62.6-72.2) | 62.9 (57.7-67.9) | 49.4 (36.8-62.3) | 42.5 (30.0-55.6) | 0.1 / 4.2 | 28.0 (5.8-54.0) | 115 | 87 | 0.18 | 11.3 |
| d4b256 | all | report | strict | 61.1 (57.4-64.9) | 50.7 (48.5-53.0) | 8.0 (2.4-15.4) | 6.9 (1.3-13.4) | 0.2 / 1.4 | 16.8 (0.0-38.1) | 41 | 87 | 0.18 | 11.3 |
| d4b256 | all | report | swept choice | 72.9 (67.7-77.8) | 71.4 (65.4-77.2) | 70.1 (55.4-84.1) | 62.1 (47.8-75.9) | 0.1 / 3.0 | 33.6 (10.9-62.6) | 138 | 87 | 0.18 | 0.0 |
| d4b256 | gripper | report | single-frame | 59.6 (55.1-64.1) | 59.0 (56.1-62.4) | 60.9 (45.1-77.4) | 17.4 (7.9-28.6) | 0.8 / 3.9 | 159.1 (89.2-236.4) | 675 | 69 | 0.11 | 18.0 |
| d4b256 | gripper | report | product default (after fix) | 61.3 (56.4-66.1) | 61.0 (56.5-65.4) | 46.4 (31.9-63.2) | 37.7 (23.7-53.5) | 0.1 / 4.5 | 0.0 (0.0-0.0) | 112 | 69 | 0.11 | 18.0 |
| d4b256 | gripper | report | strict | 51.0 (47.3-54.9) | 50.2 (50.0-50.8) | 1.4 (0.0-5.1) | 1.4 (0.0-5.1) | 2.1 / 2.1 | 0.0 (0.0-0.0) | 4 | 69 | 0.11 | 18.0 |
| d4b256 | gripper | report | swept choice | 67.7 (62.4-72.6) | 67.6 (62.1-72.5) | 68.1 (50.6-85.5) | 58.0 (40.8-75.0) | 0.1 / 3.5 | 9.4 (0.0-31.0) | 151 | 69 | 0.11 | 0.0 |
| d4b256 | in | report | single-frame | 85.3 (75.1-93.7) | 61.6 (50.8-80.2) | 50.0 (25.0-75.0) | 50.0 (25.0-75.0) | 0.2 / 0.4 | 125.2 (41.3-234.5) | 502 | 18 | 0.07 | 4.7 |
| d4b256 | in | report | product default (after fix) | 83.4 (72.4-93.4) | 68.7 (52.4-91.2) | 61.1 (36.4-84.2) | 61.1 (36.4-84.2) | 0.1 / 0.2 | 69.6 (14.6-132.2) | 117 | 18 | 0.07 | 4.7 |
| d4b256 | in | report | strict | 87.1 (77.6-95.5) | 64.3 (50.6-83.8) | 33.3 (12.5-57.1) | 27.8 (7.1-50.0) | 0.2 / 0.6 | 41.7 (0.0-94.2) | 78 | 18 | 0.07 | 4.7 |
| d4b256 | in | report | swept choice | 83.7 (72.6-93.8) | 70.1 (53.5-93.0) | 72.2 (50.0-92.3) | 72.2 (50.0-92.3) | 0.1 / 0.2 | 69.6 (14.6-132.2) | 121 | 18 | 0.07 | 0.0 |
| d4b512 | all | report | product default (after fix) @2.00 Hz | 69.5 (65.3-73.6) | 65.9 (60.2-71.0) | 59.8 (45.9-73.3) | 48.3 (34.5-61.6) | 0.1 / 4.1 | 33.6 (6.0-68.0) | 123 | 87 | 0.18 | 9.9 |
| d4b512 | all | report | product default (after fix) @1.33 Hz | 68.8 (64.6-73.0) | 64.8 (59.3-69.9) | 57.5 (44.2-71.1) | 47.1 (34.2-60.2) | 0.1 / 4.2 | 33.6 (11.0-61.2) | 112 | 87 | 0.18 | 9.9 |
| d4b512 | all | report | product default (after fix) @1.00 Hz | 66.7 (62.3-71.0) | 61.7 (56.6-66.8) | 50.6 (36.6-65.1) | 41.4 (27.8-55.2) | 0.1 / 4.1 | 22.4 (5.3-46.4) | 108 | 87 | 0.18 | 9.9 |
| d4b512 | all | report | product default (after fix) @0.67 Hz | 64.4 (59.7-68.9) | 58.7 (53.8-63.7) | 42.5 (29.8-56.6) | 34.5 (22.8-47.0) | 0.1 / 4.4 | 33.6 (11.0-61.2) | 93 | 87 | 0.18 | 9.9 |
| d4b256 | all | report | product default (after fix) @2.00 Hz | 67.5 (62.6-72.2) | 62.9 (57.7-67.9) | 49.4 (36.8-62.3) | 42.5 (30.0-55.6) | 0.1 / 4.2 | 28.0 (5.8-54.0) | 115 | 87 | 0.18 | 11.3 |
| d4b256 | all | report | product default (after fix) @1.33 Hz | 67.4 (62.6-72.0) | 62.5 (57.5-67.5) | 47.1 (34.8-60.2) | 41.4 (28.9-54.4) | 0.1 / 4.2 | 33.6 (10.9-61.4) | 112 | 87 | 0.18 | 11.3 |
| d4b256 | all | report | product default (after fix) @1.00 Hz | 66.3 (61.7-71.0) | 61.2 (56.2-66.2) | 47.1 (34.8-60.8) | 41.4 (29.1-54.4) | 0.1 / 4.2 | 33.6 (10.9-61.4) | 117 | 87 | 0.18 | 11.3 |
| d4b256 | all | report | product default (after fix) @0.67 Hz | 65.6 (60.9-70.2) | 59.5 (54.8-64.4) | 40.2 (28.0-53.4) | 34.5 (22.7-47.6) | 0.1 / 4.3 | 33.6 (10.9-61.4) | 99 | 87 | 0.18 | 11.3 |
| d4b512 | all, new clips | report | single-frame | 65.8 (60.7-71.0) | 58.8 (54.1-63.8) | 57.9 (42.9-74.0) | 26.3 (14.5-40.5) | 0.2 / 4.0 | 146.6 (74.0-236.3) | 549 | 76 | 0.15 | 10.3 |
| d4b512 | all, new clips | report | product default (after fix) | 69.9 (65.1-74.5) | 67.1 (61.4-72.5) | 60.5 (45.3-76.5) | 50.0 (35.6-65.4) | 0.1 / 4.0 | 40.0 (7.0-79.7) | 127 | 76 | 0.15 | 10.3 |
| d4b256 | all, new clips | report | single-frame | 65.9 (61.3-70.8) | 59.0 (54.9-63.6) | 60.5 (45.8-75.6) | 25.0 (13.3-39.1) | 0.2 / 3.3 | 153.3 (85.9-236.3) | 595 | 76 | 0.15 | 11.9 |
| d4b256 | all, new clips | report | product default (after fix) | 67.0 (61.3-72.4) | 63.0 (56.9-68.9) | 48.7 (35.2-64.2) | 43.4 (30.0-58.7) | 0.1 / 3.5 | 33.3 (6.8-63.4) | 114 | 76 | 0.15 | 11.9 |
<!-- /T -->

## Settings sweep (tune half, extended grid; top 5 per scope)

The extended sweep of the debounce round (2,880 settings, Decision-4B @512, the product's own
tracker; grid and rule at the top). Scopes: both cells pooled (what the default is chosen
on), each cell, each ask family. `rank` is the position among all settings under the tie
rule; "documented" and "product default" are the same setting. The first round's sweep (other
grid, the old state machine) is in the git history of this file.

<!-- T:sweep -->
| run | scope | rank | setting | bal_state | fa_per_h | flips_per_h | recall_any | acc_state |
|---|---|---|---|---|---|---|---|---|
| d4b512 | both cells | 1 | in>=0.5x1 out<=0.2 12s floor0.5 ma1 2.00Hz | 0.747 | 25.488 | 98.546 | 0.629 | 0.793 |
| d4b512 | both cells | 2 | in>=0.5x1 out<=0.3 12s floor0.5 ma1 2.00Hz | 0.747 | 26.494 | 98.656 | 0.629 | 0.794 |
| d4b512 | both cells | 3 | in>=0.5x1 out<=0.05 8s floor0.5 ma1 2.00Hz | 0.751 | 27.166 | 96.020 | 0.618 | 0.796 |
| d4b512 | both cells | 4 | in>=0.5x1 out<=0.05 12s floor0.5 ma1 2.00Hz | 0.749 | 27.166 | 96.020 | 0.618 | 0.793 |
| d4b512 | both cells | 5 | in>=0.5x1 out<=0.1 12s floor0.5 ma1 2.00Hz | 0.750 | 27.166 | 96.652 | 0.618 | 0.794 |
| d4b512 | both cells | 49 | documented: in>=0.5x1 out<=0.1 4.5s floor0.55 ma1 2.00Hz | 0.719 | 26.494 | 90.803 | nan | nan |
| d4b512 | both cells | 49 | product default: in>=0.5x1 out<=0.1 4.5s floor0.55 ma1 2.00Hz | 0.719 | 26.494 | 90.803 | nan | nan |
| d4b512 | security | 1 | in>=0.5x1 out<=0.05 8s floor0.5 ma1 2.00Hz | 0.830 | 6.032 | 46.730 | 0.609 | 0.875 |
| d4b512 | security | 2 | in>=0.5x1 out<=0.05 12s floor0.5 ma1 2.00Hz | 0.827 | 6.032 | 46.730 | 0.609 | 0.870 |
| d4b512 | security | 3 | in>=0.5x1 out<=0.1 12s floor0.5 ma1 2.00Hz | 0.827 | 6.032 | 47.993 | 0.609 | 0.870 |
| d4b512 | security | 4 | in>=0.5x1 out<=0.1 8s floor0.5 ma1 2.00Hz | 0.830 | 6.032 | 49.256 | 0.609 | 0.875 |
| d4b512 | security | 5 | in>=0.5x1 out<=0.05 6s floor0.5 ma1 2.00Hz | 0.827 | 6.032 | 53.045 | 0.609 | 0.875 |
| d4b512 | security | 43 | documented: in>=0.5x1 out<=0.1 4.5s floor0.55 ma1 2.00Hz | 0.807 | 10.054 | 59.360 | nan | nan |
| d4b512 | security | 43 | product default: in>=0.5x1 out<=0.1 4.5s floor0.55 ma1 2.00Hz | 0.807 | 10.054 | 59.360 | nan | nan |
| d4b512 | robot | 1 | in>=0.5x1 out<=0.3 20s floor0.5 ma1 2.00Hz | 0.676 | 42.934 | 143.004 | 0.627 | 0.720 |
| d4b512 | robot | 2 | in>=0.5x1 out<=0.3 12s floor0.5 ma1 2.00Hz | 0.674 | 42.934 | 143.004 | 0.627 | 0.719 |
| d4b512 | robot | 3 | in>=0.5x1 out<=0.3 8s floor0.5 ma1 2.00Hz | 0.674 | 42.934 | 143.004 | 0.627 | 0.718 |
| d4b512 | robot | 4 | in>=0.5x1 out<=0.2 12s floor0.5 ma1 2.00Hz | 0.676 | 42.934 | 145.310 | 0.627 | 0.720 |
| d4b512 | robot | 5 | in>=0.5x1 out<=0.2 20s floor0.5 ma1 2.00Hz | 0.676 | 42.934 | 145.310 | 0.627 | 0.720 |
| d4b512 | robot | 57 | documented: in>=0.5x1 out<=0.1 4.5s floor0.55 ma1 2.00Hz | 0.630 | 42.934 | 122.245 | nan | nan |
| d4b512 | robot | 57 | product default: in>=0.5x1 out<=0.1 4.5s floor0.55 ma1 2.00Hz | 0.630 | 42.934 | 122.245 | nan | nan |
| d4b512 | security incident | 1 | in>=0.5x1 out<=0.02 4.5s floor0.55 ma1 2.00Hz | 0.876 | 5.119 | 37.179 | 0.609 | 0.921 |
| d4b512 | security incident | 2 | in>=0.5x1 out<=0.02 4.5s floor0.5 ma1 2.00Hz | 0.873 | 5.119 | 37.179 | 0.609 | 0.918 |
| d4b512 | security incident | 3 | in>=0.5x1 out<=0.05 8s floor0.55 ma1 2.00Hz | 0.873 | 5.119 | 37.179 | 0.609 | 0.917 |
| d4b512 | security incident | 4 | in>=0.5x1 out<=0.02 3s floor0.55 ma1 2.00Hz | 0.877 | 5.119 | 39.037 | 0.609 | 0.923 |
| d4b512 | security incident | 5 | in>=0.5x1 out<=0.02 3s floor0.5 ma1 2.00Hz | 0.875 | 5.119 | 39.037 | 0.609 | 0.920 |
| d4b512 | security incident | 18 | documented: in>=0.5x1 out<=0.1 4.5s floor0.55 ma1 2.00Hz | 0.867 | 7.678 | 48.332 | nan | nan |
| d4b512 | security incident | 18 | product default: in>=0.5x1 out<=0.1 4.5s floor0.55 ma1 2.00Hz | 0.867 | 7.678 | 48.332 | nan | nan |
| d4b512 | security class | 1 | in>=0.5x1 out<=0.02 1s floor0.5 ma1 2.00Hz | 0.786 | 18.760 | 94.550 | 0.609 | 0.796 |
| d4b512 | security class | 2 | in>=0.5x1 out<=0.3 6s floor0.5 ma1 2.00Hz | 0.783 | 28.140 | 106.369 | 0.609 | 0.793 |
| d4b512 | security class | 3 | in>=0.5x1 out<=0.1 3s floor0.5 ma1 2.00Hz | 0.785 | 28.140 | 114.248 | 0.609 | 0.797 |
| d4b512 | security class | 4 | in>=0.5x1 out<=0.2 3s floor0.5 ma1 2.00Hz | 0.785 | 28.140 | 114.248 | 0.609 | 0.797 |
| d4b512 | security class | 5 | in>=0.5x1 out<=0.05 1s floor0.5 ma1 2.00Hz | 0.788 | 28.140 | 118.188 | 0.609 | 0.800 |
| d4b512 | security class | 266 | documented: in>=0.5x1 out<=0.1 4.5s floor0.55 ma1 2.00Hz | 0.739 | 18.760 | 82.731 | nan | nan |
| d4b512 | security class | 266 | product default: in>=0.5x1 out<=0.1 4.5s floor0.55 ma1 2.00Hz | 0.739 | 18.760 | 82.731 | nan | nan |
| d4b512 | robot gripper | 1 | in>=0.5x1 out<=0.02 8s floor0.5 ma1 2.00Hz | 0.670 | 0.000 | 143.004 | 0.554 | 0.675 |
| d4b512 | robot gripper | 2 | in>=0.5x1 out<=0.02 12s floor0.5 ma1 2.00Hz | 0.670 | 0.000 | 143.004 | 0.554 | 0.675 |
| d4b512 | robot gripper | 3 | in>=0.5x1 out<=0.02 20s floor0.5 ma1 2.00Hz | 0.670 | 0.000 | 143.004 | 0.554 | 0.675 |
| d4b512 | robot gripper | 4 | in>=0.5x1 out<=0.1 8s floor0.5 ma1 2.00Hz | 0.669 | 0.000 | 143.004 | 0.571 | 0.673 |
| d4b512 | robot gripper | 5 | in>=0.5x1 out<=0.1 12s floor0.5 ma1 2.00Hz | 0.669 | 0.000 | 143.004 | 0.571 | 0.673 |
| d4b512 | robot gripper | 60 | documented: in>=0.5x1 out<=0.1 4.5s floor0.55 ma1 2.00Hz | 0.616 | 9.740 | 101.486 | nan | nan |
| d4b512 | robot gripper | 60 | product default: in>=0.5x1 out<=0.1 4.5s floor0.55 ma1 2.00Hz | 0.616 | 9.740 | 101.486 | nan | nan |
| d4b512 | robot object in container | 1 | in>=0.5x2 out<=0.02 1s floor0.55 ma1 2.00Hz | 0.890 | 59.761 | 147.617 | 0.737 | 0.931 |
| d4b512 | robot object in container | 2 | in>=0.5x2 out<=0.02 2s floor0.55 ma1 2.00Hz | 0.890 | 59.761 | 147.617 | 0.737 | 0.931 |
| d4b512 | robot object in container | 3 | in>=0.5x2 out<=0.02 3s floor0.55 ma1 2.00Hz | 0.890 | 59.761 | 147.617 | 0.737 | 0.931 |
| d4b512 | robot object in container | 4 | in>=0.5x2 out<=0.02 4.5s floor0.55 ma1 2.00Hz | 0.890 | 59.761 | 147.617 | 0.737 | 0.931 |
| d4b512 | robot object in container | 5 | in>=0.5x2 out<=0.02 6s floor0.55 ma1 2.00Hz | 0.890 | 59.761 | 147.617 | 0.737 | 0.931 |
| d4b512 | robot object in container | 143 | documented: in>=0.5x1 out<=0.1 4.5s floor0.55 ma1 2.00Hz | 0.871 | 83.665 | 143.004 | nan | nan |
| d4b512 | robot object in container | 143 | product default: in>=0.5x1 out<=0.1 4.5s floor0.55 ma1 2.00Hz | 0.871 | 83.665 | 143.004 | nan | nan |
<!-- /T -->

## ZwZ2-4B lever on new labels (paired, single frame)

<!-- T:paired -->
| b | a | cell | half | clips_new_only | clips | beats | acc_a | acc_b | diff_b_minus_a | diff_lo | diff_hi | only_a | only_b | mcnemar_p_beats |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| zwz2 | d4b512 | security | report | True | 34 | 4538 | 0.853 | 0.796 | -0.057 | -0.111 | -0.001 | 521 | 264 | 0.000 |
| d4b256 | d4b512 | security | report | True | 34 | 4538 | 0.853 | 0.840 | -0.013 | -0.024 | -0.003 | 122 | 63 | 0.000 |
| d4b256 | d4b512 | robot | report | True | 40 | 1796 | 0.661 | 0.661 | -0.001 | -0.014 | 0.013 | 48 | 47 | 1.000 |
<!-- /T -->

## Prompt tokens per request

<!-- T:tokens -->
| run | ask_in_beat | n | prompt_n_median | prompt_n_p90 | cache_n_median |
|---|---|---|---|---|---|
| d4b512 | first | 11128 | 637.000 | 637.000 | 66.000 |
| d4b512 | later | 7768 | 82.000 | 85.000 | 613.000 |
| zwz2 | first | 3406 | 1206.000 | 1206.000 | 87.000 |
| zwz2 | later | 2130 | 107.000 | 112.000 | 1176.000 |
| d4b256 | first | 5667 | 363 | 363.000 | 66 |
| d4b256 | later | 4359 | 82 | 86.000 | 339 |
<!-- /T -->

## First round: the chosen setting against the old defaults (implemented, see the top)

This section is the first round's record, measured before the fix. Its recommendation is
implemented: the product defaults now are the chosen setting (read as in the top section).

| | product default (`HysteresisAggregate`, compiler) | chosen on the tune half (security and robot alike) |
|---|---|---|
| reading fed | p(yes) of yes / no / cannot tell; no reading when "cannot tell" is on top or confidence < 0.55 | p(yes) of yes vs no only (renormalised), confidence threshold 0.55 on that |
| enter | p(yes) >= 0.70 on 2 fresh readings in a row | p(yes) >= 0.5 on 1 fresh reading |
| exit | p(yes) <= 0.40 on 3 fresh readings in a row | p(yes) <= 0.1 on 10 fresh readings in a row |
| cadence | 2 Hz | 2 Hz (5 Hz not run, see below) |
| moving average | none | none (3 and 5 swept, never better) |

Selection rule (fixed before looking at the report half): highest balanced frame
accuracy of the state on the tune half, then fewer false alarms per hour, then fewer
flips. Grid: enter 0.5-0.9, exit 0.1-0.5, enter beats 1/2/3/5/8, exit beats
1/3/5/10, moving average 1/3/5, with and without the "cannot tell" option (2,880
settings); the product default ranks 1,304th (security) and 979th (robot). The chosen
values sit at two grid edges (lowest enter threshold, longest exit), so a wider grid
may move them; the top five settings of each cell all read yes vs no only, enter at
0.5 on one reading and exit after 5-10 readings (`events-sweep.csv`).

**Recommendation of the first round** (implemented in the debounce round): for
bool asks, do not let a top "cannot tell" or a low confidence reset the enter streak,
or read the state from yes vs no only; and make the exit much slower than the enter
(several seconds of confident "no"). Whether the compiler should still offer "cannot
tell" for bool asks is a product question; on these clips it is the single largest
cause of the low recall.

## False alarms and misses looked at

I looked at the frames (product frames, 448 px) of the false alarms below.

- **Debounced state, chosen setting, report half:** one security false alarm in 0.48 h
  of negative footage: `sece026` (Vandalism015) at 12.6 s, a person crouched at a shop's
  glass door at night, about 54 s before the official window: plausibly the lead-up,
  ambiguous. Robot (`in` asks): `rbe010` 0 s (a white-and-green cloth already lies in a
  bowl-shaped container in the foreground, not the silver bowl: a second container),
  `rbe016` 1.6 s (cloth next to the bowl, both small), `rbe040` 3.0 s (the plastic bag
  lies on the bed against the container's rim), `rbe041` 0 s (the stick is not
  visible), `rbe067` 0 s (the marker lies beside the mug: model wrong), and one gripper
  alarm `rbe016` 11.6 s (sensor open, the open fingers next to the bowl look closed at
  this size).
- **Single frames (what round 1/2 scored), report half, sample of 12 of 46 security
  alarms:** `sece004` (Burglary018) 6.6-14 s, a person crouching at a front door at night
  10-17 s before the official window: the burglary seems to have started, the window
  is late; `sece021` (Burglary033) 0 s, a hooded man at a door (doorbell camera), window
  starts at 2 s; `sece030` (Fighting047) 2.6 s, men moving in a workshop 4 s before the
  window; `sece033` (Stealing058) 8-9 s, a person by parked cars at night; `sece029`
  (Arrest024) 14-28 s, street traffic, one tile with a person or motorbike on the road;
  `sec005` (Shooting026) 1.4 s, a person at a gate at night (the clip round 1 already
  dropped one label of); `sece014` (Arson018) 0.6 s, a van in a car park, nothing
  visible (model wrong). Most single-frame alarms before a window show the lead-up of
  the labelled incident or something suspicious, not a quiet scene.
- **Spot checks of the intervals:** `sece010` (Shooting) 25-33 s: a hooded man at a
  door raises his arm inside the window, flash after it, matches; `sece020` (Burglary)
  0-8 s: a pickup reverses into a driveway inside the window, no break-in visible
  (coarse window, as found in round 2); `rbe021` and `rbe045`: gripper state and the
  object at the product's frame size could be judged in one full frame (marker held
  above the cup at 9 s) but not reliably in 320 px thumbnails.

## What this says about the 80 % bars

- The bars were written for single frames. Measured the way the product reports, the
  security cell is at 85 % on the report half with a tuned debounce (interval 77-91 %),
  and at 75 % with today's defaults. The bar is reachable for security by the state
  machine and its readout, not by a different model; with the current defaults it is
  missed by a wider margin than the single frames.
- The robot cell is not a debounce problem: 59-70 % whatever the setting. The
  readings themselves are wrong for long stretches (gripper closed or open at 448 px,
  objects next to vs in a container). Larger frames for this kind of ask, a crop on
  the gripper (the localization path) or a different question are the levers left;
  none was measured here.
- Frame accuracy hides the trade-off the product cares about: the chosen security
  setting finds 74 % of incidents (68 % with at least half the incident covered) with
  2 false alarms per hour; single frames find 79 % at 95 false alarms per hour.

## Labels: what we got

Security: 108 positive intervals (54 incidents, two asks each on anomaly clips; 46
tune / 62 report), 59 min of negative ask-footage (43 min on the generic question,
of which 25 min from normal videos), 85 clips. Robot: 165 positive intervals (125
gripper-closed runs, 40 object-in-container tails), 22 min of negative ask-footage (of
the 30 min aimed for: DROID episodes are short and the in-container ask only scores
before the first grasp), 96 episodes. All intervals come from dataset annotations or
sensors (provenance in each label line); none were drawn by hand.

## Runs, GPU sharing and redone rows

| run | model | image tokens | clips | requests | notes |
|---|---|---|---|---|---|
| d4b512 | Decision-4B Q4_K_M | 512 | all, both halves | 18,896 | rows from about 12:28 to 12:57 local redone (see below) |
| zwz2 | ZwZ2-4B Q8_0, task line + frame pair | 512 | new security clips, report half | 5,536 | under the GPU lock in chunks |
| d4b256 | Decision-4B Q4_K_M | 256 | all, report half | 10,026 | under the GPU lock in chunks |

- The inference host's GPU reset at 12:40 local (kernel: ring timeout, recovered
  through reset) while three subagents shared it; the eval server died and was
  restarted. All `d4b512` rows written from about 12:28 local onwards (rows 14,600 to
  16,839, before and after the restart) were dropped and asked again under the GPU
  lock; the final file has 18,896 rows, one per (ask, due beat), no duplicates, none
  without probabilities (476 rows of an earlier 5 Hz pass, on beats not due at 2 Hz,
  were removed). A first version of the runner stopped on one response
  without probabilities; it now retries twice and then leaves the beat out (none was
  left out in the final files).
- After the reset every request ran in chunks of at most 9 minutes holding
  `gpu.lock` on the inference host. Answers/s are rough client rates on a shared GPU:
  Decision-4B @512 1-2.8/s, @256 about 4.3/s, ZwZ2-4B with a frame pair 1.1-1.6/s
  (8 parallel slots). No latency is claimed.

## Change requests for the maintainer (first round; all three done in the debounce round)

1. **Public per-ask state** (done: `domain/tracker.py`, `AskTracker` and `Reading`). The bench imports `_AskState` and `_Answer` from
   `services/stream_runtime.py` (private names) to replay the runtime exactly. A
   public, I/O-free `AskTracker` (feed, unsettled, state) in `domain/` would let the
   bench and the runtime share it without private imports.
2. **Compiler** (checked on `origin/main` before the fix: both questions already compile to yes/no there, through the "X or other Y" widening and a lucky preposition read; the general rule is now `ask_rules._one_question_or`, [docs/asks.md](../asks.md)): "Is a crime, fight, accident or other dangerous incident happening
   right now?" and "Is someone breaking in or burgling this place?" compile as choice
   asks (`crime/fight/accident/other` and `in/burgling`), not yes/no. The runner used
   the compiler's own bool spec for them (same options, aggregate, cadence, threshold)
   with the question as the probe.
3. **Debounce defaults** (done, top section): the current defaults lower both cells below their
   single-frame accuracy.

## Not measured / limits

- **After the fix:** cadence 5 Hz is still not replayed; the stale display (`unknown` after 10 s
  without information) never showed on these clips (longest run without information: 5.5 s),
  so only the unit tests exercise it; `strict` is replayed but one run per setting, no
  run-to-run variance; the moving average is not a product setting (3 beats was in the
  sweep, never chosen); latched asks (enter p >= 0.7 on 2 readings) and window asks were not
  part of the benchmark; count and choice asks are unchanged and the benchmark covered yes/no
  asks only; the deep-model confirmation of a one-reading enter is not part of the replay
  (the unit tests cover pending, confirmation, rejection and the alert after it); the two
  real clips of the end-to-end run were picked for having events, not at random.

- Cadence 5 Hz: every beat due at 2 Hz was asked (the compiler's default), so 5 Hz
  states were not replayed; a 5 Hz first pass (before the first events round was merged runtime) was discarded.
- Decision-4B @256 ran on the report half only and is scored with the setting chosen
  for @512 (no tune of its own).
- ZwZ2-4B ran with the lever only (no plain ZwZ2-4B run on these clips), on the report
  half of the new security clips, scored with the product defaults and with
  Decision-4B's chosen setting; the "chosen" setting is not tuned for it.
- Beats at 5 fps are strongly correlated: the McNemar p-value on beats is far too
  small; the clip bootstrap of the difference is the interval to read.
- Labels: UCF-Crime windows are coarse (many single-frame "false alarms" are the
  lead-up of the labelled incident); the robot in-container ask scores only before the
  first grasp and after the last release. Only the frames listed above were looked at.
- Deep-model confirmation of transitions (escalation) is not part of the replay: in
  the product a rejected transition rolls the state back, which would lower recall and
  false alarms further.
- One run per setting; run-to-run variance not measured. Temperature 1.0 (the generic
  profile Decision-4B gets today); the fitted temperature of round 2 was not applied.
