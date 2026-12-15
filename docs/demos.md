# Demo clips

Five ready-made scenarios in the **Demo clips** section of the Templates page, for trying the
app without a camera. Each is a set of hand-checked asks plus a public demo clip that is
downloaded (or, for the screen recording, recorded) on demand. Source of truth: `demos/manifest.json`, validated by
`openspan03.services.templates` (every spec through the domain `AskSpec`, every download
https with a size and a sha256, the total under 300 MB). No media is in the repository.

**A note on names.** Before 1.1.0 these were called templates, and their routes keep that name:
`GET /api/v1/templates`, `POST /api/v1/templates/{id}/fetch` and `/run` work as they always did, and
so does `demos/fetch`. "Templates" in the app now means the *camera templates*, sets of asks for a
kind of camera that you use with your own stream link ([templates.md](templates.md), routes under
`/api/v1/camera-templates`). The two are separate lists: a demo clip is bound to a clip on the
server, a camera template has no clip at all.

## The five demo clips

Expected accuracy comes only from measured benchmark cells
([phase0-accuracy](benchmarks/phase0-accuracy.md), round 1, and
[phase0-accuracy-round2](benchmarks/phase0-accuracy-round2.md), round 2; the numbers are
read from `docs/benchmarks/data/*.csv`). Three runs are quoted:

- **Decision-4B at 256 image tokens** (`decision-4b@it256`): the default fast model of the
  `default` profile ([models.md](models.md#profiles)). Round 2.
- **Decision-4B at 512 image tokens** (`decision-4b@it512`): the `quality` profile. Round 2.
  The list (`GET /templates`, `expect.accuracy`) quotes all three runs by name.
- **Qwen3.5-2B** (`qwen3.5-2b`): round 1, an earlier upload of the file than the one the
  `speed` profile pins, at 64 to 256 image tokens.

`tests/unit/test_templates_manifest.py` checks every number of the three runs, the 256-token
default included, against `accuracy-cells.csv`, `accuracy2-cells.csv` and the subset files, and
fails when the `default` profile's image-token count no longer matches the run the list quotes.
A cell is a scenario x answer kind over the whole eval set, not this one question on
this clip. "Not measured" means no benchmark cell covers the ask: nothing is promised.

| Demo clip | Clip | Asks (kind) | Expected accuracy (qwen3.5-2b / decision-4b@it512 / **decision-4b@it256, the default**; n) |
|---|---|---|---|
| **wildlife** Wildlife camera trap | 27 camera-trap photos (9 sequences, mostly daylight), each held 1.5 s (40.6 s) | Which animal is in view? (choice, target animal, small) | wildlife choice 61.0 / 68.6 / **63.8 %** (105); night photos 42.9 / 53.1 / **49.0 %** (49); small animals 21.7 % at 512 and **21.7 %** at 256 (23) |
| | | How many animals are visible? (count, target animal) | wildlife count 69.5 / 79.0 / **75.2 %** (105) |
| | | Is a person visible? (bool, target person) | wildlife yes/no 100 / 100 / **100 %** (105; only 12 yes labels, one person) |
| | | Has a deer visited? (latched bool) | not measured as yes/no; the species cell is the closest |
| **security** Entrance camera | MEVA school entrance, 90 s: empty hall, then one person comes in and goes up the stairs | Is anyone in the entrance hall? (bool, target person, **alert** on yes after 1 s, 60 s cooldown) | general yes/no 94.3 / 97.1 / **97.1 %** (35); measured on stock clips and camera-trap photos, not on ceiling cameras |
| | | How many people are in view? (count) | general count 100 / 100 / **100 %** (only 6 labels, 0-2 people) |
| | | Has someone come in through the doors? (latched bool) | not measured |
| **robot** Robot arm | DROID "put the marker in the cup", 24.1 s | Where is the marker? (choice: in the cup, in the gripper, elsewhere) | robot choice 62.5 / 79.2 / **64.6 %** (48) |
| | | Is the robot's gripper closed? (bool) | robot yes/no 66.2 / 71.6 / **77.0 %** (74) |
| | | Has the marker been put in the cup? (latched bool) | robot yes/no 66.2 / 71.6 / **77.0 %** (74); the latch itself not measured |
| | | Is the robot arm moving? (**window**, 4 s strip, 0.5 Hz) | not measured: the eval set has no window asks |
| **traffic** Street traffic | Slovenska street, Ljubljana: buses, cyclists, people at a bus stop, 54.2 s | Which vehicle is passing? (choice) | general choice 70.0 / 100 / **100 %** (10 labels: treat as rough) |
| | | Is a bus in view? (bool) | general yes/no 94.3 / 97.1 / **97.1 %** (35) |
| | | How many people are in view? (count) | general count 100 / 100 / **100 %** (6 labels, 0-2 people) |
| **screen** Screen recording | TaskBoard (this repository's small web app), scripted session, 31.6 s | Which page is open? (choice) / Is the new-task dialog open? (bool) / Has dark mode been turned on? (latched) / How many tasks are in the list? (count) | not measured: there is no labelled screen recording set |

Kinds across the set: bool, choice, count, latched "has X happened", a window ask,
target phrases for localization on 17 of 18 asks, and one alert rule. Cadences are per
ask (0.5-2 Hz); the demo clip's `cadence_preset` (`balanced` or `responsive`) is stored
on the stream as a label, the engine runs each ask at its own `cadence_hz`.

### What the live run showed

Run on 2026-12-09 on the real fast endpoint **as it was then: Qwen3.5-2B Q4_K_M, 64-256
image tokens**, not the Decision-4B default of today (it was not repeated with the new
default: that run is still owed). GPU shared with other work, so no timing is claimed.
`./x test-live` once per demo clip;
answers at 25, 50 and 75 % of each clip compared with those frames by eye. One run
each: an indication, not a measurement. "state" is the debounced answer the UI shows.

| Demo clip | Right | Wrong or missed |
|---|---|---|
| wildlife | two deer (deer, 2); a person walking past turned on and off at the right photos; "has a deer visited" latched at the first deer (5 s); counts right at all three checks | a small black dog: species abstained, state still "deer"; two coyotes at night (infrared): called deer |
| security | empty hall: no / 0 at 22 and 45 s; the person at the doors: yes / 1 from 64 s; **the alert fired once at 64 s** | "has someone come in through the doors" never latched (abstained, one yes at 80 s) |
| robot | gripper open at 6 and 12 s; "marker in the cup" no while it was not | marker called "in the cup" while on the table; at 18 s the closed gripper holding the marker over the cup read as open, marker abstained; the final drop into the cup was not seen; the window ask said "not moving" throughout while the arm moved |
| traffic | a bus passing close at 40 s: bus, yes; bus in view at 13 and 27 s (distant buses) | "which vehicle is passing" said bus for two cyclists in the foreground at 27 s; people counted 2 where about 5 were visible |
| screen | settings + dialog + dark mode at 16 s; inbox, no dialog, dark at 24 s; dark mode latched at 14 s; page state right at 8 s | at 8 s the answer (not the state) said inbox and "no dialog" while the dialog was open on Projects; task count abstained almost always (4 rows shown) |

In short: presence, people, page and dark-mode asks worked on these clips; fine detail
(gripper state, a marker in a cup, a dog vs a deer, night species, task rows) did not,
which matches the benchmark's weak cells. The alert rule fires end to end live.

## Public webcams

The starter list of public webcams is a separate list, `demos/webcams.json` (51 feeds, each
with a `terms_status`: `permits`, `unclear` or `restricts`), served by `GET /webcams`. It is
described in [webcams.md](webcams.md). Demo clips use recorded clips; webcams are live feeds
and are not part of this list.

## Clips and licences

| Demo clip | Source | Licence | Download | Built how |
|---|---|---|---|---|
| wildlife | Seattle(ish) Camera Traps (LILA BC), the same photos as eval clips wl026, wl006, wl013, wl018, wl031, wl030, wl028, wl012, wl027 | CDLA-Permissive-1.0 | 27 JPEGs, 62.7 MB | each photo scaled to 1280x720, then held 1.5 s and encoded with the native `mpeg4` encoder (`-q:v 3`, 5 fps): re-encoded |
| security | MEVA KF1 camera G420 (Kitware, IARPA; actors) | CC BY 4.0 | first 30,000,000 bytes of a 5-minute AVI (HTTP range) | 20-110 s stream-copied into MP4 (H.264 1920x1072, no re-encode) |
| robot | DROID 1.0.1 raw, one episode | CC BY 4.0 | one MP4, 13.4 MB | timestamps x4 (`-itsscale 4`), stream copy into MP4 (no re-encode) |
| traffic | "Traffic on Slovenska street", Sounds of Changes, Wikimedia Commons | CC BY 3.0 | one WebM, 37.3 MB | none (VP9 WebM as downloaded) |
| screen | TaskBoard session recorded by `demos/record-screen` (Playwright, Chromium) | Apache-2.0 (this project) | nothing: recorded locally | none (Playwright's VP8 WebM) |

Downloads total 143.5 MB; the built clips take about 83 MB. Licence lines as read on each
source page, attribution and the candidates that were rejected (security-camera clips
whose public-domain claim is doubtful, UCF-Crime, clips that are too short or pan) are
in [demos/ATTRIBUTIONS.md](../demos/ATTRIBUTIONS.md). The Demo clips section shows each clip's
source, author, licence and changes from `GET /templates` (`clip.sources`).

## Getting the clips

Clips live in `<OPENSPAN03_DATA_DIR>/demos/` (`OPENSPAN03_DEMO_CLIPS_DIR` overrides).

- From the Demo clips section: `POST /api/v1/templates/{id}/fetch` downloads in the background
  (202); poll `GET /api/v1/templates/{id}/fetch` for `state` (`idle`, `queued`,
  `downloading`, `building`, `done`, `failed`) and `bytes_done` / `bytes_total`.
- From a shell: `demos/fetch` (all) or `demos/fetch fetch wildlife robot`;
  `demos/fetch list` shows what is present. In Docker:
  `docker compose exec api python -m openspan03.services.templates fetch`.
- The screen clip: `demos/record-screen <clips dir>` (needs Docker; pulls the official
  Playwright image and installs the playwright package inside that container only).

How a fetch behaves:

- Only the URLs in the manifest are requested; a request names a demo clip's id, never a
  URL. Redirects are not followed.
- Every request is a byte-range request (Wikimedia answers plain GETs of large media
  with 429). HTTP 429/503 are retried up to 4 times after `Retry-After` (at most 30 s).
- Each part goes to `<clips dir>/.parts/<id>/` and must match its size and sha256; a
  part that does not is deleted. A broken download resumes from the bytes on disk; a
  server that ignores ranges is restarted from zero (refused for a range part). A body
  larger than the manifest's size stops at the first extra byte.
- Then ffmpeg (the app's LGPL build: native encoders, file protocol only) builds the
  clip into a temporary file that is renamed into place, and the parts are removed.
- At most two fetches run at once; writes, hashing and linking run in the upload thread
  pool, ffmpeg as an async subprocess, so the API stays responsive.

## Running a demo clip

`POST /api/v1/templates/{id}/run` with `{"mode": "batch" | "live", "new_stream": false}`:

- No clip: 409 `template.clip_missing`, naming the fetch (or record) command.
- First run: a `file` stream named "<template name> (demo)" is made from the clip (hard
  linked into the uploads dir, probed like an upload), the demo clip's asks are added
  with their specs, and a run starts. Deleting the stream deletes the link, not the clip.
- Later runs **reuse** that stream (found by name) and its asks as they are now, edits
  included, and start a new run; latched asks keep their latch as for any stream. If
  every ask was deleted or disabled, the demo clip's asks are added again. Choice made:
  reuse keeps one stream per demo in the stream list and keeps the user's edits; a
  clean copy is one flag away (`new_stream: true` makes "<name> (demo 2)", ...).
- A stream that is still running is not restarted: the response says
  `already_running` and carries its run.

Response: `{template_id, stream_id, run_id, mode, reused_stream, already_running, status}`.

## What the Demo clips section needs

- `GET /api/v1/templates`: name, description, category, asks (question, spec, `expect`
  with the measured cell or "not measured"), `clip` (codec, size, length, download
  size, `origin`, `generate`, `sources` with licence line and changes),
  `clip_available`, `fetch` (state and bytes).
- A fetch button for `origin: download` (POST, then poll GET .../fetch about once a
  second), the record command for `origin: generated`, a Run button (batch by default,
  a live toggle), then open the Watch view on `stream_id` / `run_id`.
- An attributions panel per clip from `clip.sources` (licence, author, page link,
  changes), as the licences ask for attribution (CC BY) or notice (CDLA).

## Adding a demo clip

1. Find a clip of 20-90 s whose licence allows redistribution and that the app's
   ffmpeg decodes (H.264, VP8/VP9, MPEG-4 part 2, MJPEG; AVI, MP4/MOV, Matroska/WebM;
   no Ogg). Read the licence on the source page itself and quote the line in
   `demos/ATTRIBUTIONS.md` with the date. Doubtful licences (for example a
   public-domain claim for security-camera footage) are left out: ship the demo clip
   without a clip (`"clip": null`) rather than use one.
2. Add an entry to `demos/manifest.json`: `id`, `name`, `category`, `description`,
   `cadence_preset`, 3-5 asks, and `clip` with `file` (versioned name, e.g.
   `parking-v1.mp4`), `video` (codec, width, height, duration), `parts` (url, size,
   sha256, optional `range_start`), `build` (`copy`, `remux` + `itsscale`, `trim` +
   `start_s`/`duration_s`, or `stills` + `hold_s`/`width`/`height`) and `sources`.
3. Write each ask's spec by hand: start from `POST /api/v1/asks/compile`, then check
   the option list (a presence choice needs a "none" option, every choice an
   "abstain"), the probe, the target and the cadence. Give `expect` only from a
   measured benchmark cell, else `{"measured": false, "note": "Not measured."}`.
4. `./x test tests/unit/test_templates_manifest.py`, then `demos/fetch fetch <id>` and
   run it once on the real fast endpoint (`./x test-live` with `OPENSPAN03_LIVE_CLIP`
   set to the built clip); look at a few frames to judge the answers.
5. Changing a clip: bump the `file` version so old copies are not mistaken for the new.

## Not covered

- The demo clips were last run live on the 2B model, before the default changed to
  Decision-4B at 256 image tokens (see the live run above).
- Accuracy per question on these clips was not measured; the cells above are the
  nearest measurements. The screen asks, window asks and latches have no cell at all.
- A re-recorded screen clip differs a little in length and timing from the one checked.
