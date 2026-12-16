# Asks: kinds, the yes/no debounce, sensitivity

An ask is a plain-English question compiled into an `AskSpec` (`domain/asks.py`,
`domain/ask_rules.py`). The model answers it on the beats its cadence makes due; the
**state** the UI shows and alerts follow is a debounced version of those answers
(`domain/tracker.py`, one `AskTracker` per ask; `domain/aggregation.py` holds the
aggregators). This page says what the yes/no state does, why, and with what measured numbers.
A set of asks for a kind of camera view (a front door, a driveway) can be kept and used again as a
*template*: see [templates.md](templates.md).

| Kind | Compiled from | State | Debounce |
|---|---|---|---|
| bool | "Is/Are/Does/Can ...?" | `on`, `off`, `unknown` | hysteresis (below) |
| choice | "Which/What/Where ...?", "Is it A, B or C?" | an option key | majority of the last 5 beats, 3 votes |
| count | "How many ...?" | `0`..`10`, `11_plus` | median of the last 5 beats; each beat gives the detector's count when it has a fresh one, else the model's readout ([perception.md](perception.md#localization-in-the-app)) |
| window | trend and direction wording | as bool or choice | over a strip of recent frames |

## Yes/no asks: the state machine

A reading is the model's answer to one fresh beat: the probability of every option. For a
yes/no ask the tracker reads **p(yes) against p(no)**, `p = yes / (yes + no)`; the mass on
"cannot tell" is left out.

| | Before (first event round) | Now (`HysteresisAggregate` defaults) |
|---|---|---|
| a reading | p(yes) of yes / no / cannot tell; no reading when "cannot tell" is on top or confidence is under `abstain_below` | p(yes) against p(no); **no information** when the yes/no pair is no more confident than `abstain_below` (0.55), when yes and no have no mass, or when too little mass was read |
| no information | resets the enter and the exit streak | neither advances nor resets any streak |
| enter | p >= 0.70 on 2 fresh readings in a row | p >= 0.5 (`enter_p`) on 1 fresh reading (`enter_beats`) |
| exit | p <= 0.40 on 3 fresh readings in a row | p <= 0.1 (`exit_p`) for 4.5 s (`exit_s`): a duration from the first such reading, so it holds at any cadence |
| a reading between the thresholds | resets both streaks | resets both streaks (it is information that points nowhere) |
| a long gap | not handled | readings further apart than `stale_s` are not "in a row" (they break a streak) |
| shown after `stale_s` without information | the last state, for ever | `unknown` (see below) |

Rules that did not change: carried answers (an unchanged frame) feed no streak; an ask
whose last reading points away from its state is asked again instead of carried; a state
change is an event dated at the start of the run of readings that caused it; live changes
are published at once as pending and confirmed in the background; a rejected change is
rolled back and held (`docs/alerts.md` for the alert rule on top).

### What "no information" does to the display

Only a stretch of readings with information keeps the state fresh. If a bool ask has had
none for more than `stale_s` seconds (default 10, at least 4 of its own beat intervals, so
a 0.2 Hz ask waits 20 s), the state it shows (decision rows, status) is `unknown`. This is
a display rule: the debounced state underneath is untouched, no event is written, and the
state comes back at the next reading with information. A carried answer that had
information counts as information (the picture has not changed). A latched ask that has
fired stays fired. The 10 s is not tuned: in the saved answers of the event benchmark the
longest run without information was 5.5 s (326 ask-clips), so the display never showed
`unknown` there; the rule is covered by unit tests only.

### Settings (all per ask, in `aggregate`)

| Field | Default | Meaning |
|---|---|---|
| `enter_p` | 0.5 | p(yes) at or above this is a positive reading |
| `exit_p` | 0.1 | p(yes) at or below this is a negative reading |
| `enter_beats` | 1 | positive readings in a row to switch on |
| `exit_s` | 4.5 | seconds of negative readings to switch off; `null` uses `exit_beats` |
| `exit_beats` | 3 | readings to switch off when `exit_s` is `null` |
| `stale_s` | 10 | seconds without information before the shown state is `unknown`; `null` never |
| `sensitivity` | `responsive` | `strict` raises the enter to at least p >= 0.7 on 3 readings in a row |
| `latch` | false | latched asks ("has X happened?"): enter defaults are p >= 0.7 on 2 readings (unmeasured: a latch cannot be undone by the next frame) |

`abstain_below` (0.55, in the spec itself) is the confidence floor of the yes/no pair.
Values are validated (`exit_s` in (0, 300], `stale_s` in (0, 3600], `exit_p < enter_p`).

**Stored asks.** A hysteresis aggregate that spells out exactly the old defaults (0.7, 0.4,
2, 3) and has no `exit_s` is an unedited stored default and reads as the new defaults. Any
other numbers without `exit_s` are a user's choice: they keep their meaning, the exit is by
count (`exit_s` null), and the other new fields get their defaults. Asks written with
`exit_s` are read as written. The window asks of the compiler keep the old numbers (the
benchmark covered state asks only).

### Sensitivity

`responsive` is the default. `strict` is a thin preset: `enter_p` raised to at least 0.7
and `enter_beats` to at least 3 (a value of its own that is stricter stays); nothing else
moves. Measured by replaying the saved answers of the event benchmark (report half, whole
real clips, 95 % clip-bootstrap intervals; [phase0-events](benchmarks/phase0-events.md)),
Decision-4B at 256 image tokens (the default model) and at 512:

| cell | model | sensitivity | frame accuracy | incidents found | false alarms / h |
|---|---|---|---|---|---|
| security | @256 | responsive (default) | 83.0 (69.3-92.3) % | 77.4 (64.0-90.0) % | 0.0 (0.0-0.0) |
| security | @256 | strict | 83.4 (76.1-88.8) % | 33.9 (19.6-50.0) % | 0.0 (0.0-0.0) |
| security | @512 | responsive (default) | 85.1 (77.2-91.6) % | 74.2 (59.4-87.9) % | 2.1 (0.0-6.4) |
| security | @512 | strict | 84.1 (77.6-89.2) % | 40.3 (25.0-56.0) % | 0.0 (0.0-0.0) |
| robot | @256 | responsive (default) | 67.5 (62.6-72.2) % | 49.4 (36.8-62.3) % | 28.0 (5.8-54.0) |
| robot | @256 | strict | 61.1 (57.4-64.9) % | 8.1 (2.4-15.4) % | 16.8 (0.0-38.1) |
| robot | @512 | responsive (default) | 69.5 (65.3-73.6) % | 59.8 (45.9-73.3) % | 33.6 (6.0-68.0) |
| robot | @512 | strict | 61.2 (57.6-64.8) % | 12.6 (5.4-21.5) % | 11.2 (0.0-30.2) |

The defaults were chosen on the 512 tune half (no tune rows exist for 256). Lower reading
rates (a stream with many asks reads under 2 per second) cost incidents found and delay,
not frame accuracy: [phase0-events](benchmarks/phase0-events.md#lower-reading-rates). All time settings are in
seconds, so they hold at any rate.

`strict` trades most of the recall for fewer false alarms. The robot cell stays below
80 % with either: the readings themselves are wrong for long stretches.

### Alerts

An alert can now fire on one confident reading (`min_duration_s` 0, the default). The
safeguards are the same and are tested with the new defaults (`tests/unit/test_debounce_runtime.py`):
live changes are pending until the background check confirms them (at most 6 s: then the
change stands unconfirmed and alerts) and a rejected one never alerts; incidents are grouped by `cooldown_s` (three comings and goings within the cooldown
are one incident, with `cooldown_s` 0 they are three); `min_duration_s` counts the real
length of the incident (dated by the readings), not the exit lag; latched asks need two
confident readings and stay on; carried answers feed no streak. For fewer alerts on weak
evidence set `min_duration_s` (e.g. 2) or `sensitivity: strict`.

## Asks that stay below the bar

Measured on real clips ([robot-accuracy.md](benchmarks/robot-accuracy.md),
[wildlife-loop.md](benchmarks/wildlife-loop.md)); what to do per use, with what is and is not
proven.

| Use | What the measurements say | Do this |
|---|---|---|
| Small things in the frame (an animal at the edge of a camera-trap picture, an object on a table) | The model sees 448 px frames whatever the image-token setting. With 896 px frames the wildlife counts rose from 54 % to 70 % exact and species from 43 % to 57 % (256 tokens, whole clips, report half); the robot cell rose by about 3 points on the tune half. | Give that camera a **picture size** of 896 (the stream's settings, or `frame_max_side` in the API; `OPENSPAN03_FRAME_MAX_SIDE=896` for every camera): [models.md](models.md#picture-size-per-camera). It costs disk (about three times the bytes per frame) and some work for the machine that runs the app (not measured); it does not slow the model (measured: [models.md](models.md#picture-size-per-camera)), so only the cameras that need it. Above 896 px nothing more reaches the model at standard detail: turn on High detail with 1280 or 1920. High detail (512 tokens) on its own, at 448 px, did not help the robot cell. |
| "Is the X in the Y?" (object in a container) | 12 % of the "not yet in" beats say yes, as whole stretches of 6-19 s; objects next to or above the container, or too small, are the cause. About 70 false alarms an hour with the defaults (72 on the tune half, 70 on the report half in the earlier round); the best debounce found on the tune half halves that, on 5 minutes of footage. Objects already inside an opaque container are not visible, so no model can say yes. | Do not alert on it unattended. Name the object and the container exactly. On the tune half, asking "Is the X inside the Y, not just next to it, on it or held above it?" with options that say the same ("Yes: the X is clearly inside the Y ..." / "No: the X is outside the Y ... or it cannot be seen.") gained 2.7 balanced points over the cell (0.3 to 5.6): small and **not confirmed on the report half**, so it is not the compiler's default. |
| "Is the robot's gripper closed?" | The readings are wrong for whole stretches: 77 % of closed moments answered "not closed", ranking AUC 0.68. No threshold, wording, frame size or token setting moves the balanced accuracy beyond 65 %; lowering `enter_p` turns the ask on for the whole clip. | Do not use it for alerts. Ask a choice question about the object instead ("Where is the marker?": [demos.md](demos.md)). |
| Letting the deep model confirm (`escalate.on_transition`, on by default) | On the robot asks it answered "correct" to every one of 601 proposed changes, including the ones whose truth was "no": it filters nothing here. | Do not count on it to remove false alarms of these asks. Its accuracy as a filter was measured only here; [escalation-beats.md](benchmarks/escalation-beats.md) measured what it costs in beats. |
| `sensitivity: strict` | Fewer false alarms, most events lost (robot cell: 13 % found). | Only where a missed event costs less than a false alarm. |

## Compiling "or" in a yes/no question

`ask_rules._one_question_or`. A question that starts with an auxiliary verb is a **yes/no**
ask when its "or" joins parts of one thing asked about (is any of it so?):

- "X or other Y" (a list may come first): "Is a crime, fight, accident or other dangerous
  incident happening right now?"
- the predicate of an indefinite person (someone, anyone, a person ...): "Is someone breaking
  in or burgling this place?", "Is anyone fighting or arguing?", "Is there someone in the
  yard or the driveway?"
- a passive in progress: "Is the shop being robbed or looted?"
- examples of one class ("such as", "for example", "including"), "any X or Y", and names of
  an event that is happening ("Is a fight or brawl taking place?").

It is a **choice** when the alternatives name distinct categories: the subject itself
("Is a dog or a cat on the sofa?", with a "none" option), or the values of one definite thing
("Is the light red or green?", "Is the person sitting or standing?", "Is the man wearing a hat
or a helmet?"). The deep model may still switch the kind when the rules are unsure
(`KIND_OVERRIDE_BELOW`). Boundary, deliberately kept: alternatives that are the object of a
verb for a definite subject ("Is the man holding a knife or a gun?") stay a choice, as the
reviewed fixture (`tests/fixtures/ask_questions.json`) has them.

### Changing asks while a run is going

An added or edited ask joins a running stream from the next beat, without stopping the source. A file
run knows its last frame one frame ahead; an ask change that arrives once the last frame is being
processed cannot be applied to it, so the run is stopped and resumed with the new asks (the resumed
run evaluates the new ask on the last frame). A change is never accepted and then dropped at the end
of the media.
