# Screenshots in the README

All images are dark theme, taken with Playwright's Chromium by `frontend/e2e/readme-shots.spec.ts`
(project `readme`, 1440 px wide, from the top of the page). Footage is real; no pixels were edited,
only cropped (the ask picture, the models picture) and compressed to WebP (quality 90). The other
pictures are what the spec wrote: the watch picture is the top of the page down to the end of the
first control of the stream settings (the spec measures that height, about 1150 px), the memory
picture the 1440 x 900 window at the top of the page, the system picture the top 1440 x 1260 px.

**Where the answers come from.** There are two ways the spec was run:

- **Test stack** (`./x e2e --project readme`): the backend is real, the footage is real, but the
  answers on the stack come from the stack's *truth server*, not from a model. It has no perception
  service and no deep model, so there are no boxes and no notes.
- **Stack with model servers** (`./x e2e-stack --project readme`, with `OPENSPAN03_E2E_FAST_URL`,
  `OPENSPAN03_E2E_DEEP_URL`, `OPENSPAN03_E2E_PERCEPTION_URL`, `OPENSPAN03_E2E_EMBED_URL` and
  `OPENSPAN03_E2E_INFERENCE_KEY_FILE` pointing at running model servers): the production images with
  real models answering (fast reader Decision-4B, deep Qwen3.5-9B, the perception service, embeddings
  Qwen3-Embedding-0.6B). Without the embedding server Memory shows a banner that it is not answering.
  The answers are a model's and can be wrong; they are shown as they came.

| File | What it shows | Spec and test | Backend | Footage | Taken |
| --- | --- | --- | --- | --- | --- |
| `watch.webp` | Watch page of a file stream "Highway at dusk", from the top bar down to the end of the first control of the stream settings (1440 x 1150 px): video with the see-through heatmap (a faint warm tint over the road and the cars, a fill with no outline) and five tracked boxes of the "cars" ask (#11, #3, #1, #10 and one whose tag is hidden behind #10's); the four asks at the top of the right-hand column (cars in the frame: yes 100 %; how many: 11+ 97 %, detector 12; truck and street lights: "No clear reading for 12 s") with the box for a new ask under them; the decision ribbon and three events on the left (street lights, truck and cars, each "yes": the events come from the run's first seconds, the cards from the moment shown); below the asks only the heading "Stream settings" and its first control (High detail, not set up on this install, with its explanation) | `readme-shots.spec.ts` "watch view" | real model servers (stack with model servers) | Pexels clip `gen007` ([credit](../../demos/ATTRIBUTIONS.md)), uploaded as a file; the video is paused 1.6 s in | 2026-12-16, retaken for 1.2.1 (cut at the stream settings' first control: the settings column had made the full page 2039 px tall) |
| `ask-preview.webp` | Adding an ask in plain English: the four asks, the box with "Is a white van in the left lane?", the compiled preview ("Yes/No, checks 2x/s, locates 'white van'", refined by the deep model) with Save, Advanced and Cancel; a crop of the right-hand column | "adding an ask" | real model servers | same | 2026-12-14 |
| `memory.webp` | Memory (top bar and the first 900 px): a search for "headlights", six keyframes, the first notes, and the question "Were the car headlights on?" with its answer ("Yes, the car headlights were on.") and the numbered notes it rests on. No error banner | "memory" | real model servers (the deep model wrote the notes and the answer, the embedding server answered) | same | 2026-12-14 |
| `system.webp` | System (top bar and the first 1260 px): version 1.2.1, the fast, deep, perception and embed servers, all "Ready", with the model each reports (decision-4b, qwen3.5-9b, google/tipsv2-b14, qwen3-embedding-0.6b), slots and breaker state; then the Perception panel: the heatmap model, the default detector (OWLv2) and SAM 3, all three "Loaded", each with its name, 12-character revision, device and dtype, the runtime, idle unload time and the GPU memory in use (4819 MB), what the service offers (YOLOE not installed), no problems, "Last read just now". The high-detail server, answers per second and the disk use per stream are below the picture | "system" | real model servers; the watch picture had just used the perception service, so its three models show "Loaded" | none | 2026-12-16, retaken for 1.2.1 (1440 x 1260 px, the same frame) |
| `templates.webp` | Templates (top bar and the first 884 px, cropped from a 1200 px shot): the heading, the intro line, the Camera templates section with its \"New template\" button and the first two of the four built-in cards (Front door / entrance with its three questions, Driveway / parking with its four, its description saying that the questions count every vehicle in view, and the last one "Is a vehicle driving?") with their questions, the answer kind, what each locates, the suggested alert (off unless ticked when the template is used), and Use this template, Add to a stream and Duplicate to edit. No note about a missing perception service, because the stack has the service. A template of your own, \"Back garden\", sits below the four built-in cards, outside the picture | \"templates page\" | real model servers (perception service included); the two questions of \"Back garden\" were compiled by the real deep model | none; no link was typed | 2026-12-16, retaken for 1.1.3 (1440 x 884 px) |
| `models.webp` | Settings > Models, the full page to 1218 px: the fast model card (address `http://e2e-fast:8000`, test, save) and the first two suggested models with measured numbers | "models" | test stack (truth server): the address is the stack's own container name, not a real machine; the suggestions are the shipped list | none | 2026-12-14, retaken for 1.0.0 |

Notes for readers of these pictures:

- The ask in `ask-preview.webp` is typed and previewed, not saved; the stack is throwaway.
- No picture shows an address of a real machine: the System page lists model names, not addresses,
  and the Models picture was taken on the test stack. The model servers' addresses are on the
  Models page of a stack that points at real ones, so run the "models" test on the test stack only.
- Rates and times on screen (answers per second, "No clear reading for 12 s") are from a shared GPU
  and are not measurements.
- Memory needs a deep model and an embedding server; on the test stack alone Memory shows no notes, so
  the spec skips that test there.
- To take the real-model pictures without the "models" test, add `-g "first run|real footage|watch view|adding an ask|memory|system"`
  to the command below (the first-run test signs the admin in); `./x e2e --project=readme -g models`
  with `OPENSPAN03_REVIEW_DIR` takes the Models picture.

Make them again:

```
OPENSPAN03_BENCH_DIR=<bench dir> OPENSPAN03_REAL_CLIPS=<bench dir> OPENSPAN03_E2E_GENERAL_CLIP=gen007.mp4 \
OPENSPAN03_REVIEW_DIR=<dir> ./x e2e-stack --project=readme --no-deps e2e/smoke.spec.ts e2e/readme-shots.spec.ts
```

(add the five `OPENSPAN03_E2E_*` model variables for the real-model run; `./x e2e --project readme`
with `OPENSPAN03_REVIEW_DIR` makes the truth-server versions). The files in `OPENSPAN03_REVIEW_DIR` are
`readme-*.png`; convert them with any tool to WebP.

## The three sample pictures (people, animals, an object in a state)

`sample-people.webp`, `sample-animals.webp` and `sample-state.webp` are live views of one real clip each, with
asks taken from the matching demo clip (the demo clip's own question and spec, from `GET /templates`), real model
answers (fast reader Decision-4B, deep Qwen3.5-9B, the perception service; stack with model servers, 2026-12-14),
cut from the page by Playwright (1440 x 612 px, the same for all three) and compressed to WebP (quality 90, no
other change to the pixels). The test hides two things on the page so the asks sit next to the video: the
stream settings panel and the box for a new ask. Each picture is one moment of one run, **taken while the run
goes**: the test waits until the run is 3 s past the moment, parks the video at it (paused) and takes the
picture, the way the hero picture is made. **The moment, the clip and which of the demo clip's questions to show
were chosen by us after looking at several** (below). The answers are shown as they came; nothing was
retouched, stubbed or repeated to get a different answer. Right and wrong are our own reading of the frame.

| File | Clip (demo clip, file in the bench directory) | Source, licence | Moment | Asks and answers shown | Our reading | Overlay drawn by the app |
| --- | --- | --- | --- | --- | --- | --- |
| `sample-people.webp` | Entrance camera, `demos/security-v1.mp4` (H.264, 90 s, stream copy of 20-110 s of the original) | MEVA KF1, camera G420 (school entrance), Kitware and IARPA, staged by actors; CC BY 4.0 ([manifest](../../demos/manifest.json), [attributions](../../demos/ATTRIBUTIONS.md)) | 68 s into the clip: one person with a backpack at the doors, just inside | Is anyone in the entrance hall? yes 98 %. Has someone come in through the doors? yes 93 % | both right | none (see below: the perception service finds no person on this clip) |
| `sample-animals.webp` | Wildlife camera trap, `demos/wildlife-v1.mp4` (27 photos held 1.5 s each); played from a H.264 copy, see below | Seattle(ish) Camera Traps, Dan Morris (LILA BC), photo `DSCF0207` of the deer folder (the sixth photo of the clip); CDLA-Permissive-1.0 | 8.5 s: one deer walking towards the camera | Has a deer visited? yes 99 %. Which animal is in view? deer 100 %. How many animals are visible? 1 (99 %), detector 1, model 1 | all three right | a tracked box `#1 deer` on the deer; the heatmap of ask 1 ("deer") is on, but without its outline (removed in 1.0.2) the heat is too faint to see in this picture; nothing covers the animal. Retaken 2026-12-15 for 1.0.2 (same clip, moment and questions; one run, answers 99 %, 100 %, 1 as before) |
| `sample-state.webp` | Robot arm, `demos/robot-v1.mp4` (24.1 s, H.264) | DROID 1.0.1 raw, episode `IRIS+7dfa2da3+2023-04-13-15h-10m-13s`, exterior camera 1, Khazatsky et al.; CC BY 4.0 | 10 s: the marker lies on the table next to the cup, the arm is above it | Where is the marker? elsewhere 87 %. Has the marker been put in the cup? no 96 %. Is the robot arm moving? "No clear reading for 16 s" | the first two right; the third gave no answer | a tracked box `#1 marker` exactly on the marker (ask 1, "marker") |

The questions are the demo clip's own. We chose which three to show, and put the question that locates a thing the
detector finds first: **the page draws overlays only for the first ask that has a target** ("calm by default"), and
nothing was switched on by hand. The people picture shows two of the three demo clip asks (the third, "How many
people are in view?", would show "Detector 0" next to the model's 1 on this clip, see below).

How many moments were looked at, and why this one (all runs 2026-12-14, with the real models):

- **People**: 5 moments in this round (70 and 73 s in a first run, which had ended when 73 s was taken and stopped
  at 76 s, so they are not shown; 62, 65 and 68 s in a second run), after 9 moments in two runs of the first version
  of the pictures (none had an overlay either). In the run that gave the picture: 62 s "come in through the doors" no 58 %
  (wrong, the person is not at the doors yet), 65 s yes 89 %, 68 s yes 93 %. 68 s was kept: both answers are
  right and the person is larger than at the doors later. No moment of any of the runs drew a box or a visible heatmap.
- **Animals**: 8.5, 10, 21, 22.5 and 24 s in one run (plus 5.5 and 21 s in an earlier run of the same test). The
  deer ask has its box and heatmap at one-deer moments. At 21 and 22.5 s (two deer) the heatmap shows on both deer and all
  answers were right, but the count card read "Detector 0" next to the model's 2, so those are not shown. At 24 s the
  photo is of two chickens: "deer: no 97 %" right, "which animal: none 86 %" wrong, "how many: 2 82 %" right, no overlay.
  At 5.5 s (the earlier run) the first ask still said "No clear reading" and no overlay was drawn yet: too early in the run.
  8.5 s was kept: all three right, a box on the deer, detector and model both 1.
- **Object in a state**: 6 moments in the final run (6, 8, 10, 12, 14, 16 s) and 5 in the one before it with another
  order of asks (6, 10, 13, 16, 19 s). The "gripper closed" ask said "No clear reading" at all 5 moments of that run,
  so it is not shown. In the final run, 10 s: where elsewhere 87 % (right), cup no 96 % (right), box on the marker.
  The marker lies on the table at 6 to 14 s with a box on it each time (at 12 s the tag says "0.2 s old"). "Where"
  said "in gripper" 56 % at 8 s and 67 % at 12 s (both wrong), "elsewhere" 58 % at 14 s (right), and at 16 s
  "in gripper" 98 % (right: the marker is held) with no box (the detector's best score on the marker was 0.24). The
  arm-moving ask said "unsure" 49 to 52 % or "No clear reading" at every moment. The robot clip
  is the weak case of the benchmark ([known issues](../known-issues.md)); the caption says so.

**Why the first version of these pictures showed no overlay** (found by reading the page, the run's socket
messages and calling the perception service by hand; not a product bug): the test waited until the run had ended
and then parked the video at the moment. The page keeps only the last 64 results of each ask and draws a result only
if it was computed at or before the media time shown and is not older than a few seconds, so after the run
nothing earlier than the end of the clip could be drawn. Same clip, same moment, 21 s: parked after the run, no overlay
(first version); parked while the run went, the heatmap on both deer (a run of this round). The picture is now taken
while the run goes. The second cause is the subject: where the perception service finds nothing, nothing is drawn however
the picture is taken (next table).

**What the perception service finds on these clips** (the `/v1/detect` and `/v1/heatmap` routes called by hand on frames of the clips at 960 px, then the same through the app on 448 px frames):

| Subject | Clip | Result |
| --- | --- | --- |
| `person` | security-v1 (MEVA G420), 4 moments 70 to 84 s by hand, 28 frames 2 to 80 s | by hand: no box before 56 s; from 59 s one box with score 0.21 to 0.31 (count threshold 0.35, so the detector count is 0); heatmap peak 0.52 to 0.65 before 56 s, 0.96 to 0.996 after (shown only when it reaches 0.99: lit on 3 of 8 frames). Through the app, 82 s run, three asks on `person`: 445, 145 and 130 results, 0 with a box, detector count 0 in all of them |
| `person` | wildlife-v1 | by hand: no box, peak 0.36 to 0.64 on the deer frames (right: no person) |
| `person` | Pexels `gen006`, `gen008`, `gen012` (stock clips, 3 frames each) | 0 to 24 boxes with scores 0.13 to 0.38 (best: 0.38 on `gen008`, count 1); heatmap peaks 0.60 to 0.97, never lit |
| `deer` | wildlife-v1 at 5.5, 7, 8.5 s (one deer) and 21 s (two) | boxes with score 0.68 to 0.82 on the deer, count 1, 1, 1, 2; heatmap peak 0.997 to 0.999 (lit) |
| `animal` | wildlife-v1 | boxes with score 0.25 to 0.33, count 0 by hand (below 0.35); heatmap peak 0.77 to 0.90 (dark). Through the app the count ask on `animal` read detector 1 at the one-deer moments and 2 or 0 at the two-deer ones |
| `marker` | robot-v1 | by hand: a top box with score 0.43 to 0.53 on 12 of the first 14 frames (count 1; 0.29 and 0.33 on frames 1 and 11); on the marker at 8, 10, 12 and 14 s, checked by eye in the app pictures, 0.17 to 0.24 after 15 s (count 0; the marker is held in the gripper); heatmap peak 0.51 to 0.97, never lit. Through the app (one run): 55 results with boxes by 10 s and none added up to 16 s |
| `pen` | robot-v1 | 0 to 3 boxes, score 0.10 to 0.33, count 0; heatmap peak 0.40 to 0.95, never lit |
| `robot gripper` / `gripper` | robot-v1 | by hand: 10 to 18 boxes for `robot gripper`, scores at most 0.33 (count 0); its heatmap lit on 22 of 23 frames, peak 0.996 to 0.9998. In the first run with the gripper ask first, the ask answered "No clear reading" at 5 of 5 moments and the page drew no overlay for it (which asks got localization items was not recorded) |

So the default word for people (`person`) and the generic word `animal` do not reach the detector's count
threshold on these clips, while a named species (`deer`) and a named small object (`marker`) do. These are
limits of the perception service on these subjects, not of the test; nothing was changed to get around them.

The wildlife clip is MPEG-4 part 2, which no browser plays (the page then shows the analysis frames and a banner). The
picture was taken from a H.264 copy of the same file, made once on a workstation and put next to the others as
`demos/wildlife-v1-h264.mp4` (not in git):

```
ffmpeg -i wildlife-v1.mp4 -c:v libx264 -crf 12 -preset medium -pix_fmt yuv420p -an -movflags +faststart wildlife-v1-h264.mp4
```

The e2e media step (`./x e2e-stack`) copies `demos/<name>-v1.mp4` (security, wildlife, robot; the H.264 copy for wildlife
if present) as `sample-people.mp4`, `sample-animals.mp4`, `sample-state.mp4`; the three `sample:` tests skip without
the model variable (`OPENSPAN03_E2E_FAST_URL`), the clips or the H.264 copy. Make them again (all three, or one with
`-g "first run|sample: people"`; `OPENSPAN03_SAMPLE_AT="people=68;animals=8.5;state=10"` picks the moments, several
per clip with commas give one picture each from the same run, named `readme-sample-<kind>-<s>s.png`):

```
OPENSPAN03_BENCH_DIR=<bench dir> OPENSPAN03_REAL_CLIPS=<bench dir> OPENSPAN03_REVIEW_DIR=<dir> \
<the five OPENSPAN03_E2E_* model variables> \
./x e2e-stack --project=readme --no-deps e2e/smoke.spec.ts e2e/readme-shots.spec.ts -g "first run|sample:"
```

Moments are in seconds into the clip; each must be at least about 5 s before the clip's end (the test stops with an error
if the run has already ended, because then no overlay is drawn). The test file is the one that made these pictures,
except that the runs also recorded the page's socket messages (read-only, not in the file now) to count the results
with boxes and heat. A second run of the same moment can read differently: the models are sampled, the GPU is shared, and the run is new.
