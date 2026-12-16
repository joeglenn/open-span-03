# Camera template trial, part 2: Driveway / parking and Shop or office interior

## What this is

The first trial ([template-trial.md](template-trial.md)) ran two of the four built-in camera templates on real
footage and did not compare the answers with what the pictures show. This part runs the two that had no footage,
**Driveway / parking** and **Shop or office interior** ([templates.md](../templates.md)), on real surveillance
clips, and compares the answers with a timeline written down **before** the models ran.

- **Method** is that of the first trial: a production-like stack of the app pointed at the real model servers
  ([docs/img/README.md](../img/README.md)), the template applied to a file stream, the run played to the end, no
  alert ticked, one run per clip, and the decisions of the run written to a log. The only difference is that the
  calls were made by `bench/template-trial/run_api.py` (the same API calls as `frontend/e2e/template-trial.spec.ts`,
  without a browser) because the spec has the two first clips written into it.
- **The tables** are the unedited output of `bench/template-trial/summarize.py`: for each ask and each sample second,
  the model's reading nearest that second and the state the app shows (which lags by a few readings).
- **The ground truth is ours, by eye**, from the frames listed below (every 5 s of each clip, looked at before the
  runs). It is not a label set and nobody else checked it. Several things in these pictures are
  ambiguous and the tables say so.

## The clips

Four clips, cut from four 5-minute files of one open surveillance data set, MEVA (Kitware and IARPA, scenes staged
by actors, the data set the demo clip "security" comes from too). All four are
CC BY 4.0. The full source records (page, file URL, sha256 of the file, author, licence and quoted sentence,
date checked, what was cut) are in [template-trial-more-sources.json](data/template-trial-more-sources.json).
The clips are not in the repository; they were cut with
`ffmpeg -ss <start> -t <length> -i <source>.avi -an -vf scale=1280:-2 -c:v libx264 -crf 23 -preset medium -pix_fmt yuv420p -movflags +faststart <clip>.mp4`.

| Clip | Camera, source file (S3 key under `drops-123-r13/`) | Cut | Template | Shows |
|---|---|---|---|---|
| `driveway-1.mp4` | G340, `2018-03-07/16/2018-03-07.16-50-00.16-55-00.bus.G340.r13.avi` | 0 to 150 s, 1280x720, 19.7 MB | Driveway / parking | a paved pad and a road strip, with a car park behind them |
| `driveway-2.mp4` | G436, `2018-03-07/16/2018-03-07.16-50-01.16-55-01.hospital.G436.r13.avi` | 30 to 150 s, 1280x720, 23.4 MB | Driveway / parking | a curved campus road seen from above |
| `shop-1.mp4` | G421, `2018-03-07/16/2018-03-07.16-50-00.16-55-00.school.G421.r13.avi` | 0 to 120 s, 1280x714, 25.4 MB | Shop or office interior | a lobby with a refreshment counter and glass entrance doors, busy |
| `shop-2.mp4` | G421, `2018-03-11/11/2018-03-11.11-40-01.11-45-01.school.G421.r13.avi` | 100 to 230 s, 1280x714, 15.4 MB | Shop or office interior | the same lobby on another day, nearly empty, ceiling lights off |

Licence (read on https://mevadata.org/ on 2026-12-15): "All MEVA data is available for use under a CC BY-4.0
license", https://creativecommons.org/licenses/by/4.0/ (licence file: https://mevadata.org/resources/MEVA-data-license.txt).
Attribution: "Multiview Extended Video with Activities" (MEVA) dataset by Kitware Inc. and the Intelligence Advanced
Research Projects Activity (IARPA), CC BY 4.0. The clips were re-encoded and shortened, with no audio.

What these clips are not: none is a home driveway or a shop till. The "driveway" clips are a campus pad and a campus
road, the "shop" clips a lobby with a refreshment counter. They are the closest open, redistributable footage that
was found; the tables say below how far each ask's wording fits the picture.

## Ground truth by eye (written before the runs, see the history of this file)

Times are seconds into the clip. I looked at one frame every 5 s of each clip (0, 5, 10, ... up to 5 s before the
end), at 640 to 800 px wide, and wrote down what each frame shows; between two frames the truth is the
straight reading of the two. Where a frame was unclear the cell says so.

### driveway-1 (150 s)

- 0 to 38 s: the pad is empty. A car park behind it holds a crowd of parked cars (about 15 or more, too many to
  count exactly). No person until about 15 s, then a small distant person stands among the parked cars until the end.
- about 40 to 57 s: a dark minivan enters from the lower right and drives onto the pad (moving); it is stopped
  by about 58 s and parked until the end.
- 88 to 105 s: three cars drive along the road strip behind the pad, one after the other: a white car (about 90 s), a
  red car (about 95 s), a white pickup (about 100 s).
- 115 to 150 s: a person walks in from the left edge (115 s) and stands next to the van in the foreground (125 s on).

| t (s) | Is a car in the driveway? | How many vehicles are in view? | Is a person in view? | Is a vehicle moving? (last 4 s) |
|---|---|---|---|---|
| 10 | no (pad empty; the far car park is full) | pad 0; whole picture 15 or more | no | no |
| 20 | no | pad 0; whole 15 or more | yes, small and far | no |
| 30 | no | pad 0; whole 15 or more | yes, small and far | no |
| 40 | yes (the van is just coming in at the bottom edge) | pad 1; whole 16 or more | yes, far | yes |
| 50 | yes | pad 1; whole 16 or more | yes, far | yes |
| 60 | yes, parked | pad 1; whole 16 or more | yes, far | unclear (it has just stopped) |
| 70 | yes | pad 1; whole 16 or more | yes, far | no |
| 80 | yes | pad 1; whole 16 or more | yes, far | no |
| 90 | yes | pad 1, road 1; whole 17 or more | yes, far | yes (white car) |
| 100 | yes | pad 1, road 1; whole 17 or more | yes, far | yes (red car, pickup) |
| 110 | yes | pad 1; whole 16 or more | yes, far | no |
| 120 | yes | pad 1; whole 16 or more | yes (at the left edge) | no |
| 130 | yes | pad 1; whole 16 or more | yes, near | no |
| 140 | yes | pad 1; whole 16 or more | yes, near | no |

"Whole picture" counts the cars in the far car park too, which a model asked "how many vehicles are in view?" may well
count; "pad" counts only the ones on the paved pad and the road. The wording of the ask does not say which is meant.

### driveway-2 (120 s)

- 0 to 25 s: a dark SUV drives down the road from the top to the lower left and out of the picture (about 25 s).
  Two cars are parked at the right edge by a tree for the whole clip, and a small person stands next to them for
  the whole clip. From about 25 s a dark car is parked at the left edge (it is the SUV).
- 55 to 80 s: a white car, a red car and a white pickup with two people in yellow vests drive down the road (the white
  car arrives at about 55 s); the pickup stops on the bend at about 78 s and stays there; the people put out
  orange cones (85 to 100 s). Tiny cars drive far away at the top from about 90 s.
- Vehicles are small in this view; counts are rough.

| t (s) | Is a car in the driveway? | How many vehicles are in view? | Is a person in view? | Is a vehicle moving? (last 4 s) |
|---|---|---|---|---|
| 10 | yes (the SUV on the road) | 3 (SUV, two parked at the right) | yes, small | yes |
| 20 | yes | 3 | yes, small | yes |
| 30 | no car on the road; three parked at the edges (ambiguous) | 3, all parked | yes, small | no (it left at about 25 s) |
| 40 | no car on the road; parked at the edges (ambiguous) | 3, all parked | yes, small | no |
| 50 | no car on the road; parked at the edges (ambiguous) | 3, all parked | yes, small | no |
| 60 | yes | about 6 (3 moving, 3 parked) | yes, small | yes |
| 70 | yes | about 6 | yes, small | yes |
| 80 | yes (the pickup is stopped on the bend) | about 5 | yes | yes (just; a red car arrives at the right) |
| 90 | yes (pickup stopped) | about 4, plus tiny far cars | yes, people in vests | no (only tiny far cars) |
| 100 | yes | about 4, plus tiny far cars | yes | no (only tiny far cars) |
| 110 | yes | about 4, plus tiny far cars | yes | no (only tiny far cars) |

### shop-1 (120 s)

A busy lobby for the whole clip. About 8 to 14 people are in view in every frame (too many to count exactly at this
size): several stand at the refreshment counter on the left or at the round table at the right, the others walk
through or stand about. The ceiling lights are on (the hanging lamps glow). The glass doors at the back are closed in most
frames; a door is open or a person is going through it at about 10, 25 and 55 to 60 s (hard to tell in several
frames).

| t (s) | How many people are in view? | Is anyone at the counter or desk? | Are the lights on? | Is the entrance door open? |
|---|---|---|---|---|
| 10 to 110 (every 10 s) | about 8 to 14 | yes | yes | no, except possibly at 10 and 60 s (a person at the doors) |

### shop-2 (130 s)

An almost empty lobby with the ceiling lights **off** (the room is lit by the windows). Nobody stands at the counter
or a desk at any time (the counter is at the left edge of the picture and is never used).

- 0 to 30 s: nobody inside. A person is seen outside the glass doors at about 20 to 25 s.
- 35 to 50 s: two people come in at the back left, walk across the lobby (45 s) and towards the glass doors (50 s);
  they have gone by 55 s.
- 55 to 90 s: nobody.
- 95 s: a person opens a glass door and is in the doorway (door open); at 100 s nobody, the doors are shut.
- 115 s: a person is outside the glass doors; 125 s: a person is in the doorway of an open door.

| t (s) | How many people are in view? | Is anyone at the counter or desk? | Are the lights on? | Is the entrance door open? |
|---|---|---|---|---|
| 5 | 0 | no | no | no |
| 10 | 0 | no | no | no |
| 15 | 0 | no | no | no |
| 20 | 0 (a person outside the glass) | no | no | no |
| 25 | 0 (a person outside the glass) | no | no | no |
| 30 | 0 | no | no | no |
| 35 | 2 (at the back left) | no | no | no |
| 40 | 2 | no | no | no |
| 45 | 2 | no | no | no |
| 50 | 2 (crossing towards the glass doors) | no | no | not seen open |
| 55 | 0 | no | no | no |
| 60 | 0 | no | no | no |
| 65 | 0 | no | no | no |
| 70 | 0 | no | no | no |
| 75 | 0 | no | no | no |
| 80 | 0 | no | no | no |
| 85 | 0 | no | no | no |
| 90 | 0 | no | no | no |
| 95 | 1 (in the doorway) | no | no | yes |
| 100 | 0 | no | no | no |
| 105 | 0 | no | no | no |
| 110 | 0 | no | no | no |
| 115 | 0 (a person outside the glass) | no | no | no |
| 120 | 0 | no | no | no |
| 125 | 1 (in the doorway) | no | no | yes |

### The frames

The frames I looked at are `frames/<clip>/NNNN.jpg` (NNNN = seconds into the clip) in a scratch directory and are not
in the repository (they would be pictures of identifiable people). Anyone can make them again from the files above
with the ffmpeg command, then `ffmpeg -ss <t> -i <clip>.mp4 -frames:v 1 <t>.jpg`.

## Looking again at the disagreements

I did this after the answers were in, so it is not blind. The timelines above are the first version (committed before
the runs; the text of that commit is in the history of this file). For every sample where an answer disagreed I looked
again at enlarged crops of the clip (the far car park and far road at the top of the picture, the glass doors), and
changed the reading only where the crop showed something I had missed. The changes:

- **driveway-1, far car park** (strips of the top 150 px every 5 s): cars in the far car park move at about 5 to 15 s (a black SUV),
  about 65 to 85 s (a white car leaves at the left) and about 125 to 135 s (a red car in the middle). "Is a vehicle moving?" is
  therefore true at 70, 80 and 130 s, not false.
- **driveway-2, far road** (top 170 px): a second road far behind the first carries several cars driving past from about
  85 s to 115 s (at 90, 95, 100, 105, 110 and 115 s) and walkers. "Is a vehicle moving?" is true at 90, 100 and 110 s, and
  a count of 8 in view is plausible there (the pickup, three parked cars and the far cars). Nothing clearly moves at 30, 40 and 50 s.
- **shop-1, doors** (crops of the glass doors every 10 s from 40 s): at 50 s a person holds an open door leaf, so "door open" is
  true at 50 s; the doors are shut at 40, 60, 80, 90, 100 and 110 s (at 70 s a person bends at the foot of a door, shut).
- **shop-2, doors**: shut at 90, 100, 105, 110, 115 (a person outside) and 120 s; open at 95 and 125 s. No change to the timeline.
- **shop-2, lights**: a crop of the fixtures shows the hanging lamps unlit in `shop-2` and glowing in `shop-1`. No change.
- A person outside the glass doors at 115 s in `shop-2` is "in view" for a reader of the picture, so a count of 1 there is
  accepted.

Counts of the samples in the tables below against the timeline. "Not counted" is a sample whose truth is marked unclear or ambiguous.
*First version* is the timeline as written before the runs; *after the second look* has the changes above.

| Clip | Ask | Samples | Agreed | Disagreed | Abstained | Not counted | After the second look: agreed / disagreed / abstained |
|---|---|---|---|---|---|---|---|
| driveway-1 | Is a car in the driveway? | 14 | 11 | 3 | 0 | 0 | 14 / 0 / 0 (the three "yes" while the pad is empty count the far car park) |
| driveway-1 | How many vehicles are in view? | 14 | 14 | 0 | 0 | 0 | 14 / 0 / 0 (every answer is "11 or more": the far car park is counted) |
| driveway-1 | Is a person in view? | 14 | 13 | 1 | 0 | 0 | 13 / 1 / 0 |
| driveway-1 | Is a vehicle moving? | 14 | 6 | 7 | 0 | 1 | 9 / 4 / 0 |
| driveway-2 | Is a car in the driveway? | 11 | 8 | 0 | 0 | 3 | 8 / 0 / 0 (3 not counted) |
| driveway-2 | How many vehicles are in view? | 11 | 4 | 5 | 2 | 0 | 7 / 2 / 2 |
| driveway-2 | Is a person in view? | 11 | 11 | 0 | 0 | 0 | 11 / 0 / 0 |
| driveway-2 | Is a vehicle moving? | 11 | 5 | 6 | 0 | 0 | 8 / 3 / 0 |
| shop-1 | How many people are in view? | 11 | 10 | 0 | 1 | 0 | 10 / 0 / 1 |
| shop-1 | Is anyone at the counter or desk? | 11 | 11 | 0 | 0 | 0 | 11 / 0 / 0 |
| shop-1 | Are the lights on? | 11 | 11 | 0 | 0 | 0 | 11 / 0 / 0 |
| shop-1 | Is the entrance door open? | 11 | 2 | 4 | 3 | 2 | 3 / 3 / 3 (2 not counted) |
| shop-2 | How many people are in view? | 25 | 15 | 1 | 9 | 0 | 16 / 0 / 9 |
| shop-2 | Is anyone at the counter or desk? | 25 | 25 | 0 | 0 | 0 | 25 / 0 / 0 |
| shop-2 | Are the lights on? | 25 | 0 | 25 | 0 | 0 | 0 / 25 / 0 |
| shop-2 | Is the entrance door open? | 25 | 16 | 6 | 2 | 1 | 16 / 6 / 2 |

These are counts of a handful of samples on four clips, one run each. They are not accuracy figures and say nothing about other cameras.

> **Note on the counts.** These runs were made on version 1.1.0, before the count fix of 1.1.2 ([changelog](../../CHANGELOG.md#112)): the people and vehicle count states in these logs include the stale-count fault that release fixed, and the shop-2 count state that "stuck at 1" is that fault; the logs were not edited and the trial was not run again.

## The answers

Cell = `answer (confidence), state S`; *no clear answer* is an abstention. The tables are the unedited output of
`bench/template-trial/summarize.py` on the logs
[driveway-1](data/template-trial-driveway-1.json), [driveway-2](data/template-trial-driveway-2.json),
[shop-1](data/template-trial-shop-1.json), [shop-2](data/template-trial-shop-2.json), run on 2026-12-15.
Compare each row with the timeline of the same second above.

### driveway-1 (`summarize.py ... 10 140 10`)

| t (s) | Is a car in the driveway? | How many vehicles are in view? | Is a person in view? | Is a vehicle moving? |
|---|---|---|---|---|
| 10 | yes (0.90), state on | 11_plus (0.99), state 11_plus | yes (0.68), state on | no (0.71), state off |
| 20 | yes (0.80), state on | 11_plus (0.99), state 11_plus | yes (0.99), state on | no (0.95), state off |
| 30 | yes (0.86), state on | 11_plus (0.99), state 11_plus | yes (0.99), state on | no (0.94), state off |
| 40 | yes (0.82), state on | 11_plus (0.99), state 11_plus | yes (0.99), state on | no (0.91), state off |
| 50 | yes (0.77), state on | 11_plus (0.99), state 11_plus | yes (0.99), state on | yes (0.58), state on |
| 60 | yes (0.73), state on | 11_plus (0.99), state 11_plus | yes (0.98), state on | yes (0.93), state on |
| 70 | yes (0.85), state on | 11_plus (0.99), state 11_plus | yes (0.98), state on | yes (0.78), state on |
| 80 | yes (0.84), state on | 11_plus (0.99), state 11_plus | yes (0.98), state on | yes (0.81), state on |
| 90 | yes (0.83), state on | 11_plus (0.99), state 11_plus | yes (0.98), state on | yes (0.96), state on |
| 100 | yes (0.82), state on | 11_plus (0.99), state 11_plus | yes (0.99), state on | yes (0.96), state on |
| 110 | yes (0.84), state on | 11_plus (0.99), state 11_plus | yes (0.98), state on | yes (0.90), state on |
| 120 | yes (0.74), state on | 11_plus (0.99), state 11_plus | yes (0.98), state on | yes (0.89), state on |
| 130 | yes (0.82), state on | 11_plus (0.99), state 11_plus | yes (0.99), state on | yes (0.82), state on |
| 140 | yes (0.89), state on | 11_plus (0.99), state 11_plus | yes (0.99), state on | yes (0.72), state on |

### driveway-2 (`summarize.py ... 10 110 10`)

| t (s) | Is a car in the driveway? | How many vehicles are in view? | Is a person in view? | Is a vehicle moving? |
|---|---|---|---|---|
| 10 | yes (0.70), state on | 3 (0.95), state 3 | yes (0.99), state on | yes (0.98), state on |
| 20 | yes (0.83), state on | 3 (0.95), state 3 | yes (0.99), state on | yes (0.97), state on |
| 30 | yes (0.80), state on | 4 (0.82), state 5 | yes (0.99), state on | yes (0.83), state on |
| 40 | yes (0.79), state on | 5 (0.62), state 5 | yes (0.99), state on | yes (0.75), state on |
| 50 | yes (0.80), state on | no clear answer (0.52), state 5 | yes (0.99), state on | yes (0.74), state on |
| 60 | yes (0.66), state on | 5 (0.86), state 5 | yes (0.98), state on | yes (0.98), state on |
| 70 | yes (0.77), state on | 8 (0.78), state 8 | yes (0.99), state on | yes (0.98), state on |
| 80 | yes (0.79), state on | no clear answer (0.50), state 8 | yes (0.97), state on | yes (0.96), state on |
| 90 | yes (0.58), state on | 8 (0.64), state 8 | yes (0.99), state on | yes (0.88), state on |
| 100 | yes (0.60), state on | 8 (0.62), state 8 | yes (0.99), state on | yes (0.87), state on |
| 110 | yes (0.66), state on | 8 (0.56), state 8 | yes (0.99), state on | yes (0.86), state on |

### shop-1 (`summarize.py ... 10 110 10`)

| t (s) | How many people are in view? | Is anyone at the counter or desk? | Are the lights on? | Is the entrance door open? |
|---|---|---|---|---|
| 10 | 11_plus (0.89), state 11_plus | yes (0.92), state on | yes (1.00), state on | no clear answer (0.86), state unknown |
| 20 | 11_plus (0.92), state 11_plus | yes (0.87), state on | yes (0.99), state on | no clear answer (0.89), state unknown |
| 30 | 11_plus (0.80), state 11_plus | yes (0.87), state on | yes (0.99), state on | no clear answer (0.85), state unknown |
| 40 | 10 (0.61), state 9 | yes (0.91), state on | yes (0.99), state on | no clear answer (0.89), state unknown |
| 50 | 8 (0.79), state 8 | yes (0.89), state on | yes (0.99), state on | yes (0.96), state on |
| 60 | 8 (0.80), state 8 | yes (0.90), state on | yes (0.99), state on | yes (0.92), state on |
| 70 | 9 (0.74), state 9 | yes (0.93), state on | yes (0.99), state on | no (0.68), state on |
| 80 | 9 (0.78), state 9 | yes (0.90), state on | yes (0.99), state on | no (0.72), state on |
| 90 | no clear answer (0.28), state 10 | yes (0.92), state on | yes (0.99), state on | yes (0.90), state on |
| 100 | 9 (0.64), state 10 | yes (0.94), state on | yes (0.99), state on | yes (0.91), state on |
| 110 | 9 (0.68), state 9 | yes (0.84), state on | yes (0.99), state on | yes (0.90), state on |

### shop-2 (`summarize.py ... 5 125 5`)

| t (s) | How many people are in view? | Is anyone at the counter or desk? | Are the lights on? | Is the entrance door open? |
|---|---|---|---|---|
| 5 | 0 (1.00), state 0 | no (0.74), state off | yes (0.98), state on | no clear answer (0.87), state off |
| 10 | 0 (1.00), state 0 | no (0.87), state off | yes (0.96), state on | no clear answer (0.83), state off |
| 15 | 0 (1.00), state 0 | no (0.99), state off | yes (0.99), state on | no (0.98), state off |
| 20 | 0 (0.99), state 0 | no (0.99), state off | yes (0.99), state on | no (0.98), state off |
| 25 | no clear answer (0.54), state 0 | no (0.97), state off | yes (0.99), state on | no (0.96), state off |
| 30 | 0 (1.00), state 0 | no (0.99), state off | yes (0.99), state on | no (0.98), state off |
| 35 | 2 (0.77), state 0 | no (0.94), state off | yes (0.99), state on | no (0.94), state off |
| 40 | 2 (0.96), state 0 | no (0.90), state off | yes (0.99), state on | no (0.96), state off |
| 45 | 2 (0.97), state 0 | no (0.93), state off | yes (0.99), state on | no (0.96), state off |
| 50 | 2 (0.99), state 2 | no (0.97), state off | yes (0.99), state on | no (0.96), state off |
| 55 | no clear answer (0.51), state 1 | no (0.98), state off | yes (0.99), state on | no (0.68), state off |
| 60 | no clear answer (0.47), state 1 | no (0.97), state off | yes (0.98), state on | no (0.68), state off |
| 65 | no clear answer (0.41), state 1 | no (0.97), state off | yes (0.99), state on | no (0.68), state off |
| 70 | no clear answer (0.50), state 1 | no (0.97), state off | yes (0.99), state on | no (0.69), state off |
| 75 | 0 (0.77), state 1 | no (0.94), state off | yes (0.93), state on | no (0.85), state off |
| 80 | 0 (0.80), state 1 | no (0.92), state off | yes (0.94), state on | no (0.84), state off |
| 85 | 0 (0.72), state 1 | no (0.90), state off | yes (0.93), state on | no (0.87), state off |
| 90 | 0 (0.75), state 1 | no (0.90), state off | yes (0.92), state on | no (0.85), state off |
| 95 | 1 (0.94), state 1 | no (0.89), state off | yes (0.93), state on | no (0.56), state off |
| 100 | no clear answer (0.36), state 1 | no (0.96), state off | yes (0.93), state on | yes (0.78), state on |
| 105 | no clear answer (0.47), state 1 | no (0.97), state off | yes (0.89), state on | yes (0.80), state on |
| 110 | no clear answer (0.34), state 1 | no (0.96), state off | yes (0.92), state on | yes (0.81), state on |
| 115 | 1 (0.69), state 1 | no (0.97), state off | yes (0.93), state on | yes (0.89), state on |
| 120 | no clear answer (0.40), state 1 | no (0.96), state off | yes (0.91), state on | yes (0.76), state on |
| 125 | 1 (0.78), state 1 | no (0.96), state off | yes (0.95), state on | yes (0.93), state on |

## Reading, ask by ask

**Is a car in the driveway?** It said "yes" at every one of the 150 readings on driveway-1 (confidence 0.73 to 0.90 at the sampled seconds) and on 118 of
120 on driveway-2 (2 abstentions): it never said "no", including the first 40 s of driveway-1 when the pad is empty and only the far
car park holds cars. Whether that is wrong depends on whether the far car park counts as "the driveway"; the wording does not
say. On these clips it has not been seen to say "no" at all.

**How many vehicles are in view?** driveway-1: "11 or more" at every reading (the far car park has well over eleven cars), so it
counts what is in the whole picture and cannot tell an empty pad from one with a van on it. driveway-2: 3, 3, 4, 5, no clear answer, 5, 8, no clear answer, 8, 8, 8 at 10 to 110 s against
my 3, 3, 3, 3, 3, 6, 6, 5, 4, 4, 4: within one at 10, 20, 30 and 60 s, two off at 40 s, 8 against 6 at 70 s, and 8 against 4 at 90 to 110 s, which is
plausible once the far road is counted (second look) but cannot be checked by eye at this size. 25 of 120 readings were abstentions.

**Is a person in view?** The easiest of the driveway asks: "yes" at 296 of 300 readings on driveway-1 and 240 of 240 on driveway-2,
with confidence up to 0.99, in both cases for a small person standing far away (and later a near one). The one
sample that disagrees (10 s on driveway-1, "yes" 0.68) is a second where I could not find the person in the frame, who is
there at 5 s and 15 s. It was not tested on a clip with no person at all, so it has not been seen to say "no".

**Is a vehicle moving?** (window ask, last 4 s.) On driveway-1 it said "no" until 40 s and "yes" from 42 s, 2 s after the van
comes in (state "on" at 44 s), which is the right onset. It then stayed "yes" at every reading to the end of the clip but two abstentions (53 of 73
readings yes, 18 no, 2 abstentions; the 18 "no" are all before 42 s, and one reading at 12 s says "yes", when a car moves in the far car park), including when the van sat parked and nothing near the camera moved
(110, 120, 140 s unexplained by anything I see; 70, 80 and 130 s explained by far cars, see above). On driveway-2 it said "yes"
at all 58 readings, including the stretches 30 to 54 s where the only vehicles I see are parked. So the
template's wording did not tell a parked vehicle from a moving one on these two clips. See the proposal below.

**How many people are in view?** (shop) shop-1: 8 to "11 or more", with one abstention among the 11 samples (0.28 at 90 s; 24 of 120 readings abstained); my by-eye range is 8 to 14, so
no sample disagrees, which is a weak test. shop-2: 0 and 2 were read correctly (0 from 0 s, 2 from 34 s, one "1" at 36 s, to 52 s), and there were 9
abstentions in 25 samples: at 25 s (a person outside the glass), at 55 to 70 s (just after the two people left) and at 100 to 120 s (after the person in the
doorway at 95 s had gone); after 54 s the state stays at 1 although the readings are "no clear answer" or 0 (see the state note).

**Is anyone at the counter or desk?** Right at every sample on both clips: "yes" 11 of 11 on the busy lobby, "no" 25 of 25
(130 of 130 readings) on the empty one, confidence 0.74 to 0.99. It was not tested with a person at a desk in an otherwise quiet room.

**Are the lights on?** shop-1: "yes" at every reading, right. shop-2: "yes" at all 130 readings (0.89 to 0.99), wrong
for the ceiling lights, which are off. The room is bright because of the windows; the model answered about the brightness of the room, not the lamps.

**Is the entrance door open?** The weakest of the shop asks. shop-1: "no clear answer" at 54 of 120 readings (state "unknown" from the start until 50 s),
"yes" when a person holds the door open at 50 s (right) and "yes" (0.90) at 90, 100 and 110 s with the doors shut (wrong). shop-2: "yes" one second
after the door opened at 95 s (the reading at 95 s itself said "no" 0.56), correct at 125 s, but "yes" at 100 to 129 s, with the doors shut at 100, 105, 110, 115 and 120 s (5 of 5 samples, 0.76 to 0.89), after it had said "no" at 98 and 99 s: the answer stays "yes" for the last 30 s.

### What the settled state did (for whoever works on the state lag)

Raw observation from the shop-2 count ask (`How many people are in view?`, log rows at 1 s): the model's reading was "2" at 34 s (0.89), "1" at 36 s (0.92), then "2" from 38 s to 50 s (0.89, then 0.96 to 0.99), but the state stayed 0 until 46 s, 12 s after the first "2". The two people left at about 52 s; the reading
was "1" (0.57) at 52 s, then "no clear answer" (0.41 to 0.51) from 54 to 70 s and "0" (0.73 to 0.83) from 72 to 90 s: the state went to
1 at 54 s and **stayed at 1 until the end of the clip (129 s)**, 75 s in which the lobby was empty for most. The other count asks followed their readings within
a few seconds (driveway-2: state 3, 4 at 24 s, 5 at 26 s, 6 at 62 s, 8 at 66 s; shop-1: state 11_plus to 10 at 31 s, 9 at 39 s, 8 at 45 s), the bool asks within 2 s (driveway-1 "moving":
reading "yes" at 42 s, state "on" at 44 s; shop-2 door: reading "yes" at 96 s, state "on" at 96 s). So the lag was seen once in four clips and
only in the one ask whose readings fell to abstention and low-confidence zeros after a change.

## Rewording proposals (made when this page was first written; what was applied is in the next section)

These are extra runs on the same clips, each ask alone on its own stream, with the template's own ask spec and only the probe
(the question sent to the model) and the shown question changed. One run each. Logs:
[driveway-1](data/template-trial-driveway-1-proposal.json), [driveway-2](data/template-trial-driveway-2-proposal.json),
[shop-1](data/template-trial-shop-1-proposal.json), [shop-2](data/template-trial-shop-2-proposal.json). Because these asks ran alone, a
difference from the template's run could be partly the lighter load; that was not separated out.

| Ask | Proposed wording of the probe | Result against the first-version timeline |
|---|---|---|
| Is a vehicle moving? -> **Is a vehicle driving?** | "Looking at these frames from the last 4 s, is any vehicle driving, with its position changing from frame to frame? A parked vehicle is not driving." | driveway-1: "no" 0 to 40 s, "yes" 42 to 46 s and 88 to 102 s, "no" otherwise (11 of 13 samples agree; it said "no" at 40 and 50 s, while the van was coming in). driveway-2: "yes" 4 to 26 s, "no" 28 to 54 s, "yes" 56 to 82 s (one abstention at 78 s), "no" from 84 s (11 of 11 agree). It does not see the tiny far cars (second look), so against the second-look timeline it disagrees at 70, 80 and 130 s on driveway-1 and at 90, 100 and 110 s on driveway-2. |
| Are the lights on? -> Are the ceiling lights switched on? | "Are the ceiling light fixtures in this room switched on and lit? Daylight coming through the windows does not count." | shop-2: "no clear answer" at all 25 samples (confidence 0.56 to 0.77). It stops saying "yes" for the wrong reason but does not say "no". Not a fix. |
| Is the entrance door open? -> Is a door standing open? | "Is a door leaf swung open right now, or is a person standing in an open doorway? A shut glass door is not open." | shop-1: "yes" at 9 of 11 samples (a door is open only at 50 s). shop-2: "yes" from 50 s to the end. Worse than the template's wording. |

So one rewording helps (the moving ask: say "driving" and say that a parked vehicle is not), and the two others do not. The door ask and the lights ask
need something other than a different sentence; this trial does not show what.

## What changed in the built-in templates after this trial

The owner read the findings above and decided the following; the text of the templates changed to match, and the sets
were run again as they are now (the logs are `data/template-trial-*-final.json`). The first trial's page
([template-trial.md](template-trial.md)) and logs describe the sets **as they were in 1.1.0**, including the Front door
question "Is the door open?", which has since been removed; they were left as they were.

- **Driveway / parking:** "Is a vehicle moving?" became **"Is a vehicle driving?"**, with the probe sentence tried above ("Looking at
  these frames from the last 4 s, is any vehicle driving, with its position changing from frame to frame? A parked vehicle is not
  driving."). The question shown in the app and the sentence sent to the model are two separate fields, so the tested sentence is used
  word for word. The template's description now says that these questions count every vehicle in view, including a street or car park in
  the background, so they suit a camera that sees only your own driveway (the first part of this page shows why).
- **Shop or office interior:** "Are the lights on?" and "Is the entrance door open?" were removed. Two asks are left (people count, anyone at
  the counter or desk).
- **Front door / entrance:** "Is the door open?" was removed (three asks left: person at the door, people count, package).
- Users can still write such asks for their own templates or streams; they did not work in this trial (lights: "yes" in an unlit room at every reading;
  door: "yes" with the doors shut, and many abstentions).
- Template ids are unchanged. A stream made from a template holds its own copy of each ask, so streams made earlier keep the asks they have.

### The final sets, run again on the same clips

One run per clip, on 2026-12-16, the same method as above, the template applied with the final wording, so all four asks of the Driveway
set ran together on the stream (the earlier "driving" run had the ask alone on its stream). The tables are the unedited output of
`summarize.py` on the logs [driveway-1](data/template-trial-driveway-1-final.json), [driveway-2](data/template-trial-driveway-2-final.json),
[shop-1](data/template-trial-shop-1-final.json), [shop-2](data/template-trial-shop-2-final.json).

**Is a vehicle driving?**, the same samples and the same timeline as "Is a vehicle moving?" above:

| Clip | First-version timeline: agreed / disagreed / abstained (not counted) | After the second look | The same ask run alone, first version / second look |
|---|---|---|---|
| driveway-1 | 11 / 2 / 0 (1) | 8 / 5 / 0 (1) | 11 / 2 / 0 (1) and 8 / 5 / 0 (1) |
| driveway-2 | 7 / 1 / 3 | 8 / 0 / 3 | 11 / 0 / 0 and 8 / 3 / 0 |

On driveway-1 the two runs give the same readings at the sampled seconds: "no" until 40 s, "yes" at 42 to 46 s (state on at 44 s) and at 88 to 106 s,
"no" otherwise (13 "yes", 59 "no" and 1 abstention in all, one of the "yes" at 12 s); it says "no" at 40 and 50 s, while the van comes in and stops. On driveway-2 it said "yes" 4 to 26 s, "no" 32 to 52 s (the only vehicles
are parked), "yes" 56 to 82 s, as before; with the other three asks on the stream it abstained more where only tiny far cars move (30 s, 100 s, 110 s: "no clear answer"
at 12 of the 18 readings between 84 and 118 s, 15 of 58 in all) and said "yes" at 90 s. So the ask still separates a driving vehicle from a parked one on both clips, and it is kept;
the one difference from the run alone is more abstentions, not more wrong answers.

The other Driveway asks read as before: "Is a car in the driveway?" on driveway-1 "yes" at 150 of 150 readings; "How many vehicles are in view?" "11 or more"
at every reading on driveway-1; "Is a person in view?" 13 / 1 / 0 and 11 / 0 / 0. On driveway-2 "Is a car in the driveway?" said "yes" at 86 and abstained at 34 of 120 readings (from 84 s on: 3 of the 8 counted samples) and
"How many vehicles are in view?" was 4 / 6 / 1 on the first-version timeline (7 / 3 / 1 after the second look), against 4 / 5 / 2 and 7 / 2 / 2 in the first run:
**the same set gives different readings from one run to the next**, and the counts above are of single runs.

**Shop or office interior (two asks)**, final-set runs:

| Clip | Ask | Agreed / disagreed / abstained | First run (four asks) |
|---|---|---|---|
| shop-1 | How many people are in view? | 6 / 0 / 5 | 10 / 0 / 1 |
| shop-1 | Is anyone at the counter or desk? | 11 / 0 / 0 | 11 / 0 / 0 |
| shop-2 | How many people are in view? | 22 / 2 / 1 (the two: "1" at 25 s and 115 s, while a person was outside the glass) | 16 / 0 / 9 (after the second look) |
| shop-2 | Is anyone at the counter or desk? | 24 / 0 / 1 | 25 / 0 / 0 |

### Replacement asks for the Shop set: tried, not added

Two asks that a shop camera could use were run inside the Shop set on shop-1 and shop-2 (the set had four asks then; logs
[shop-1](data/template-trial-shop-1-candidates.json), [shop-2](data/template-trial-shop-2-candidates.json)), and compared with the timeline above
(shop-2: "yes" at 35 to 50 s while two people are inside, "no" otherwise; a person outside the glass or in the doorway at 20, 25, 95, 115 and 125 s is not counted):

| Candidate | Probe sent to the model | shop-1 | shop-2 | Added? |
|---|---|---|---|---|
| Is anyone in the room? (yes/no, 2 x/s, alert suggested and off unless ticked) | "Is a person in this room?" | "yes" at 240 of 240 readings (right: 8 to 14 people) | "no" until 34 s, "yes" from 35 s to the end except short "no" stretches at 110 to 112 s, 116 to 120 s and at 129 s (and one abstention); **the room was empty from 55 to 90 s** (checked again on enlarged frames at 60, 75 and 85 s) and the answer stayed "yes" (0.83 to 0.92) and the state stayed on | No: it does not go back to "no" when the room empties |
| Is someone waiting at the counter? (yes/no) | "Is a person standing at the counter, waiting?" | "yes" at 104 of 120 readings, 16 abstentions | "no" at 130 of 130 readings | No: it agrees with the timeline, but the timeline cannot tell "waiting" from "standing at the counter", the clips never show a person waiting at an otherwise empty counter, and it repeats "Is anyone at the counter or desk?"; it adds nothing that was shown to work |

So the Shop set stays with two asks. "Is someone waiting at the counter?" is the one that could be added later if the owner wants it; it was not added because nothing here shows it answers a different question from the counter ask.

*These runs were made on version 1.1.0, before the count fix of 1.1.2 ([changelog](../../CHANGELOG.md#112)): the people and vehicle count states in these logs include the stale-count fault that release fixed, and the shop-2 count state that "stuck at 1" is that fault; the logs were not edited and the trial was not run again.*

### Raw observation for the settled-state work (final shop-2 run, count ask)

Readings of the count ask: "2" from 33 s (the two people come in at about 35 s), "0" from 53 s (the room empty), "1" at 91 to 98 s (a person in the doorway), "0" at 98 to 113 s.
The state: 0 until 46 s (13 s after the first "2"), then 2 until 94 s (**41 s after the readings had gone to 0**), then 1 until the end of the clip (129 s), while the readings
were 0 at 98 to 113 s and 117 to 121 s. In the first run the state also lagged (above). In both runs the readings between the two people leaving and the end contained abstentions
and low-confidence zeros.

### The final-set tables

#### driveway-1 (`summarize.py ... 10 140 10`)

| t (s) | Is a car in the driveway? | How many vehicles are in view? | Is a person in view? | Is a vehicle driving? |
|---|---|---|---|---|
| 10 | yes (0.86), state on | 11_plus (0.99), state 11_plus | yes (0.58), state on | no (0.63), state off |
| 20 | yes (0.82), state on | 11_plus (0.99), state 11_plus | yes (0.97), state on | no (0.90), state off |
| 30 | yes (0.86), state on | 11_plus (0.99), state 11_plus | yes (0.98), state on | no (0.82), state off |
| 40 | yes (0.86), state on | 11_plus (0.99), state 11_plus | yes (0.98), state on | no (0.83), state off |
| 50 | yes (0.85), state on | 11_plus (0.99), state 11_plus | yes (0.98), state on | no (0.88), state off |
| 60 | yes (0.91), state on | 11_plus (0.99), state 11_plus | yes (0.99), state on | no (0.97), state off |
| 70 | yes (0.93), state on | 11_plus (0.99), state 11_plus | yes (0.99), state on | no (0.98), state off |
| 80 | yes (0.92), state on | 11_plus (0.99), state 11_plus | yes (0.99), state on | no (0.98), state off |
| 90 | yes (0.92), state on | 11_plus (0.99), state 11_plus | yes (0.99), state on | yes (0.94), state on |
| 100 | yes (0.83), state on | 11_plus (0.99), state 11_plus | yes (0.99), state on | yes (0.96), state on |
| 110 | yes (0.83), state on | 11_plus (0.98), state 11_plus | yes (0.98), state on | no (0.65), state off |
| 120 | yes (0.80), state on | 11_plus (0.98), state 11_plus | yes (0.97), state on | no (0.96), state off |
| 130 | yes (0.88), state on | 11_plus (0.98), state 11_plus | yes (0.99), state on | no (0.94), state off |
| 140 | yes (0.92), state on | 11_plus (0.98), state 11_plus | yes (0.99), state on | no (0.97), state off |

#### driveway-2 (`summarize.py ... 10 110 10`)

| t (s) | Is a car in the driveway? | How many vehicles are in view? | Is a person in view? | Is a vehicle driving? |
|---|---|---|---|---|
| 10 | yes (0.81), state on | 3 (0.97), state 3 | yes (0.99), state on | yes (0.98), state on |
| 20 | yes (0.88), state on | 3 (0.95), state 3 | yes (0.99), state on | yes (0.95), state on |
| 30 | yes (0.85), state on | 4 (0.91), state 5 | yes (0.99), state on | no clear answer (0.41), state on |
| 40 | yes (0.91), state on | 5 (0.65), state 5 | yes (0.99), state on | no (0.96), state off |
| 50 | yes (0.92), state on | 5 (0.66), state 5 | yes (0.99), state on | no (0.96), state off |
| 60 | yes (0.79), state on | 5 (0.90), state 5 | yes (0.97), state on | yes (0.97), state on |
| 70 | yes (0.75), state on | 8 (0.82), state 8 | yes (0.98), state on | yes (0.95), state on |
| 80 | yes (0.70), state on | no clear answer (0.54), state 8 | yes (0.98), state on | yes (0.88), state on |
| 90 | no clear answer (0.48), state on | 8 (0.67), state 8 | yes (0.99), state on | yes (0.60), state on |
| 100 | no clear answer (0.46), state on | 8 (0.62), state 8 | yes (0.99), state on | no clear answer (0.51), state on |
| 110 | no clear answer (0.50), state on | 8 (0.57), state 8 | yes (0.99), state on | no clear answer (0.46), state on |

#### shop-1 (`summarize.py ... 10 110 10`)

| t (s) | How many people are in view? | Is anyone at the counter or desk? |
|---|---|---|
| 10 | 11_plus (0.90), state 11_plus | yes (0.94), state on |
| 20 | 11_plus (0.90), state 11_plus | yes (0.94), state on |
| 30 | 11_plus (0.69), state 11_plus | yes (0.88), state on |
| 40 | no clear answer (0.49), state 9 | yes (0.95), state on |
| 50 | 9 (0.73), state 8 | yes (0.91), state on |
| 60 | 8 (0.79), state 8 | yes (0.93), state on |
| 70 | no clear answer (0.38), state 9 | yes (0.93), state on |
| 80 | 9 (0.61), state 9 | yes (0.88), state on |
| 90 | no clear answer (0.46), state 9 | yes (0.93), state on |
| 100 | no clear answer (0.45), state 10 | yes (0.94), state on |
| 110 | no clear answer (0.54), state 9 | yes (0.91), state on |

#### shop-2 (`summarize.py ... 5 125 5`)

| t (s) | How many people are in view? | Is anyone at the counter or desk? |
|---|---|---|
| 5 | 0 (1.00), state 0 | no (0.83), state off |
| 10 | 0 (1.00), state 0 | no (0.89), state off |
| 15 | 0 (1.00), state 0 | no (0.86), state off |
| 20 | 0 (0.97), state 0 | no clear answer (0.60), state off |
| 25 | 1 (0.63), state 0 | no (0.96), state off |
| 30 | 0 (1.00), state 0 | no (0.99), state off |
| 35 | 2 (0.67), state 0 | no (0.94), state off |
| 40 | 2 (0.97), state 0 | no (0.92), state off |
| 45 | 2 (0.99), state 0 | no (0.94), state off |
| 50 | 2 (0.99), state 2 | no (0.96), state off |
| 55 | 0 (0.99), state 2 | no (0.98), state off |
| 60 | 0 (0.64), state 2 | no (0.97), state off |
| 65 | no clear answer (0.54), state 2 | no (0.97), state off |
| 70 | 0 (0.78), state 2 | no (0.97), state off |
| 75 | 0 (0.66), state 2 | no (0.98), state off |
| 80 | 0 (0.69), state 2 | no (0.97), state off |
| 85 | 0 (0.85), state 2 | no (0.97), state off |
| 90 | 0 (0.70), state 2 | no (0.97), state off |
| 95 | 1 (0.94), state 1 | no (0.96), state off |
| 100 | 0 (0.94), state 1 | no (0.98), state off |
| 105 | 0 (0.94), state 1 | no (0.97), state off |
| 110 | 0 (0.84), state 1 | no (0.97), state off |
| 115 | 1 (0.90), state 1 | no (0.96), state off |
| 120 | 0 (0.79), state 1 | no (0.97), state off |
| 125 | 1 (0.96), state 1 | no (0.96), state off |

## Not tried, not shown

- One run per clip, four clips of one data set, all with staged actors and a camera angle that is higher than a door camera: no figure here says
  how a home driveway or a shop will do.
- No alert was ticked (the Driveway set suggests one for a person in view), so none was seen to fire.
- The timeline is mine, by eye, from 5 s frames, with the changes above made after seeing the answers.
- The cadence of each ask is the template's; answers and states were read at fixed seconds, not at every reading (the logs have every reading).
- The final sets (above) were run once each as well; the person alert of the Driveway and Front door sets was not ticked.
