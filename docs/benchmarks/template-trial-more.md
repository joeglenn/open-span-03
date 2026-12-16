# Camera template trial, part 2: Driveway / parking and Shop or office interior

*Draft. The answers are added after the ground truth below was written down.*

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

## Ground truth by eye (written before the runs)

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
