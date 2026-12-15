# Open-Span-03 evaluation set

A small labelled set to measure how well Open-Span-03 answers typed questions about
single frames (sampled at 1 Hz). Media is not in git: fetch scripts download it into a
local data root. Labels are derived from each source's own annotations, not
from guesses.

## Contents

| Path | What |
|---|---|
| `labels/schema.json` | JSON Schema for one label line |
| `labels/<scenario>.jsonl` | One label per line: clip, moment, question, true answer, optional boxes |
| `spanbench/datasets/fetch_<scenario>.py` | Fetch (or generate) the media, check checksums, rebuild labels with `--write-labels` |
| `spanbench/datasets/manifests/<scenario>.json` | Pinned file lists with sizes and md5/sha256/CRC32 |
| `spanbench/datasets/validate.py` | Validates every line against the schema and the media on disk |
| `spanbench/datasets/screen_app/` | Static TaskBoard app and its Playwright recorder (the screen demo clip of `demos/record-screen`) |

All scripts are stdlib Python 3.11+, except: `fetch_robot.py --write-labels`
needs `h5py` (reads the DROID trajectory), and `screen_app/record.py` needs
Playwright. Run them in throwaway containers if you like, e.g.
`docker run --rm -v $PWD/bench:/work/bench -v $DATA:/data python:3.12-slim python /work/bench/spanbench/datasets/fetch_wildlife.py --data-root /data`.

```
python bench/spanbench/datasets/fetch_wildlife.py --data-root $DATA
python bench/spanbench/datasets/fetch_security.py --data-root $DATA
python bench/spanbench/datasets/fetch_robot.py    --data-root $DATA
python bench/spanbench/datasets/validate.py       --data-root $DATA
```

Every fetch script skips files that are already present with the right
checksum and writes `<data-root>/<scenario>/SHA256SUMS`. Total size on disk of the five sets
(wildlife, security, robot, general, screen): 798 MB, measured with `du -sm` on the Docker host on 2026-12-14.

## Screen clips (generated, not downloaded)

The `screen/clips/rec00.mp4` ... clips are Playwright recordings of the bundled TaskBoard app
(1280 x 720, H.264, 25 fps). They are real recordings of a real web page, used by
`backend/tests/integration/test_frame_size_real.py` (`OPENSPAN03_REAL_CLIPS=$DATA`). The "Screen recording" demo is recorded from the same app. To make them, with `$BENCH` this repo's `bench/` directory
and `$DATA` the data root (needs Docker; ffmpeg any recent build):

```
docker run --rm -v $BENCH:/work/bench -v $DATA:/data mcr.microsoft.com/playwright/python:v1.49.1-noble \
  python /work/bench/spanbench/datasets/screen_app/record.py --data-root /data
cd $DATA/screen && mkdir -p clips
for f in raw/rec*.webm; do n=$(basename $f .webm); ffmpeg -y -i $f -c:v libx264 -pix_fmt yuv420p -crf 18 clips/$n.mp4; done
```

## Label line

```json
{"id": "wl004-f2-count", "scenario": "wildlife", "clip_id": "wl004", "source": "...", "source_id": "...",
 "license": "CDLA-Permissive-1.0", "media": "wildlife/clips/wl004", "media_kind": "frames", "frame": 2,
 "ask": {"kind": "count", "question": "How many animals are visible? People do not count.", "options": []},
 "truth": "1", "boxes": [[0.43, 0.48, 0.47, 0.51]], "notes": "..."}
```

- `media_kind` `video`: `t_ms` is ms from the first video frame. `frames`: `frame` indexes `media/frame_NNN.jpg`.
- `ask.kind`: `bool` (truth yes/no/abstain), `choice` (one of `options`), `count` (0-10, more, abstain).
- `boxes`: normalised [x0, y0, x1, y1] of the thing the question is about.

## Counts (validate.py on the data root, all files pass)

| Scenario | Source | Clips | Moments | Lines | Boxes | Asks |
|---|---|---|---|---|---|---|
| wildlife | Seattle(ish) Camera Traps | 33 | 105 | 315 | 110 | bool 105, choice 105, count 105 |
| security | UCF-Crime test videos | 21 | 98 | 258 | 0 | bool 160, choice 98 |
| robot | DROID 1.0.1 | 16 | 48 | 122 | 0 | bool 74, choice 48 |
| general | Pexels stock clips | 16 | 51 | 51 | 0 | bool 35, choice 10, count 6 |

All four files pass `validate.py` on the data root.

Boxes: 110, all MegaDetector v1000-redwood detections (model
output published by LILA, not hand-drawn), kept only where they agree with the
dataset's species tags. UCF-Crime and DROID have no boxes.

## How labels are derived

**Wildlife.** 33 camera-trap sequences (3-5 frames each, 12 groups: coyote,
squirrel, deer, raccoon, rabbit, dog, bird, bobcat, person only, person with
dog, sequences mixing empty and animal frames, empty, and sequences with two or
more animals). Species = the dataset's image tag. The dataset has no counts, so
count = number of MegaDetector animal boxes with confidence >= 0.5; a frame is
used only if the detector agrees with the tag (empty tag = no detection >= 0.2;
animal tag = at least one animal box and no person box unless the tag says
person) and no detection sits between 0.2 and 0.5. "Is a person visible?" comes
from the tag `dan`, the only person in the dataset.

**Security.** 15 anomaly test videos (fighting, robbery, assault, shooting,
burglary, road accident, explosion, arrest, vandalism, stealing, shoplifting,
arson) and 6 normal test videos. Official windows are frame indices in
`Temporal_Anomaly_Annotation_for_Testing_Videos.txt`. Inside each window: 3
moments (1/4, 1/2, 3/4) labelled yes. Before the first window: 1 moment, at
least 3 s before it, labelled no. Normal videos: 6 moments labelled no. Three
asks per moment: generic incident yes/no, the kind of incident (choice), and a
class-specific yes/no. The videos are read out of the official zips with HTTP
range requests (about 160 MB instead of about 100 GB).

**Robot.** 16 successful DROID episodes whose instruction is "put/place the X
in/inside/into the Y". Exterior camera 1. At start (0.5 s): X is not in Y,
X is elsewhere. At end (0.5 s before the end): X is in Y (episode success).
Middle: middle of the last closed-gripper run in `trajectory.h5`: X is in the
gripper. "Is the gripper closed?" at each moment where `gripper_position`
stays above 0.15 (closed) or below 0.05 (open) for +/-0.5 s. The raw MP4s are
stamped at 60 fps but hold one frame per 15 Hz control step (camera timestamps
are 67 ms apart), so they play 4x fast; `fetch_robot.py` writes a copy with the
MP4 timescales divided by 4 (frames untouched) so video time is real time.

**General.** 16 everyday Pexels clips, one demo-wall question each (looking at
the camera, what is below, which vehicle, holding food, motorbike, person in a
drone shot, street lights, how many people, hands on keyboard, he is eating,
the dog is eating, crowded street, camera in view, how many animals). Labels
are by hand: frames at the label times were extracted and looked at, and only
moments with an unambiguous answer were kept (3-4 per clip). Where the answer
changes in the clip, moments sit on both sides (street lights off at 5 s and
15 s, on at 56 s and 66 s; car passing then empty road; no dog then dog
eating). Most clips have a constant answer: candidates whose answer was
ambiguous (a beach shot that is half forest, half sand, half water; a drone
filmed from the side; traffic seen from behind with several vehicle types)
were replaced. Fragmented MP4s are handled by `mp4_info` (durations checked
against ffprobe).

## Spot checks (frames extracted with ffmpeg and looked at)

| Scenario | Checked | Wrong | Action |
|---|---|---|---|
| wildlife | 10 frames (all 3 asks and the boxes each) | 0 | none. Note: several animals are small or in night IR frames (squirrels of ~20 px, raccoon eye-shine): hard but correct |
| security, round 1 | 10 moments | 1 | Fighting033 at 33.7 s, labelled "no" 5.7 s after the official window: the fight was still on screen. Rule changed: no "no" moments after or between windows; only before the first window and in normal videos |
| security, round 2 (after the change) | 10 moments | 0 | 1 unclear (Shooting026 at 2.0 s: a bright streak at the man's hand may be a shot before the window): dropped via `drop` in the manifest |
| robot | 10 moments (all asks each) | 0 | 1 gripper question unanswerable from the frame (rb004 start: arm out of view): dropped via `drop` in the manifest |
| general | all 51 moments (labels were made by looking) | - | 4 candidate clips replaced before labelling (ambiguous answers); `gen000` "looking at the camera" is always no and `gen015` always yes |

## Not covered

- Counts in wildlife rely on MegaDetector boxes, not human counts.
- UCF-Crime windows are coarse: "yes" moments are inside the official window
  but the incident may not be visible in every frame of it (e.g. a burglar off
  screen). Only 20 security moments were looked at.
- Robot frame-to-step mapping can be off by one step (67 ms): the MP4 has one
  frame fewer than the trajectory.
- No accuracy numbers here: this is the set, not a run against it.
