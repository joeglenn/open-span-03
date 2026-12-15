# Acceptance run for a real install

`tools/acceptance` is a script that proves a **real** install works end to end: the real
models, real footage, the whole chain a user depends on. Run it after an install and after
every upgrade. It is a stand-alone Python 3.11+ file (standard library only) that runs from
any machine that can reach the app, and it leaves nothing behind.

## Why it exists

The test suite replaces the model servers with tidy fakes (list at the end of this page), so a
green gate says the app is right *given a well-behaved server*. Three serious defects were
found by looking at a real install, never by the tests:

| Defect | What the real thing did that the fake did not |
|---|---|
| the "overloaded" label was wrong on a still camera | the picture never changed, so the model idled; the fakes always delivered new pictures and answered at once |
| memory notes were never written | a real llama-server reports its model file's **path** as its model id; the fake reported a tidy name |
| `openspan03-backup verify` failed a good 5.6 MB dump | `pg_restore --list` stops reading after the table of contents; the test dumps were a few hundred KB, below the size of a pipe buffer, so the early close never mattered |

The acceptance run is the thing that would have found all three before a user did.

## Run it

```bash
tools/acceptance --url http://app.example:8600 --token-file ~/.openspan03-token
```

The token must have `write` scope (the script creates streams, asks and a webhook; all are
named `accept-...` and removed again, on every exit path including Ctrl-C and `kill`).

**Reading the end of the output.** Exit status 0 means every check ran and no check failed.
A check that did not run at all (it needed something that was not there) is printed as
`NOT COMPLETE: these checks did not run at all: ...` and the exit status is 1, so a partial run
cannot be read as a pass; `--allow-skips` accepts it (and the summary says so). Items inside a
check that could not be checked are `SKIP` lines and are counted at the end (`--strict` makes
each one a failure). `--only` prints `PARTIAL RUN`.

| Option | Meaning |
|---|---|
| `--only sanity,file,...` | run some checks: `sanity`, `file`, `live`, `alerts`, `memory`, `detail`, `mcp` |
| `--json result.json` | also write the result (every check, what was done, expected, seen; `complete` and `passed`) |
| `--keep` | leave the `accept-*` streams and webhook for inspection; `--clean` removes them later |
| `--clean` | only remove leftovers named `accept-*` and exit (every run does this first, too) |
| `--allow-skips` | a whole check that did not run does not make the run NOT COMPLETE |
| `--strict` | every item that was not checked counts as a failure |
| `--since 2026-12-11T06:00:00Z` | judge the notes of the install's camera runs that started after this time (default: when the script began, by the install's own clock) |
| `--node-url fast=http://node:8101` | ask a model server directly as well (`fast`, `deep`, `embed`, `perception`; repeatable) with `--node-key-file`; without it check 1 says so in a `SKIP` line |
| `--live-url rtsp://host:port/cam` | a looping **moving** scene the app can reach, for the rate judgement of check 3 (see below); without it check 3 runs on the script's own camera |
| `--cut-cmd`, `--restore-cmd` | shell commands that cut and restore the `--live-url` feed (check 3's recovery test); the script's own camera is cut by the script |
| `--receiver-host`, `--receiver-port` | the address the app uses to reach this machine, for the webhook receiver and the own camera (default: found from the route) |
| `--password-file` | the admin password, only for the read-scoped token test (tokens can be made only by a signed-in admin) |
| `--clip` | the known clip (default `backend/tests/fixtures/camera_trap_heron.webm` of the checkout) |

**The script's own camera.** With no `--live-url` the script serves the five heron photos as an
MJPEG camera on its own machine (the app must reach it, as it must reach the webhook receiver; a
private LAN address is allowed). The live run (check 3) and the MCP pass (check 6b) use it, so
neither needs a second program, and the feed is cut and restored by the script. It changes once
a second, so the **rate** of check 3 ("readings arrive at about the asked rate on a moving
scene") cannot be judged on it and is a `SKIP` line. To judge it, give a moving scene.

**A moving scene and the model servers, copy and paste.** On a machine with Docker (it can be the
install's own machine; the feeder starts two containers and a network named `accept-feed-*` and
touches nothing else), with the traffic demo clip that `POST /api/v1/templates/traffic/fetch`
downloads into the data directory:

```bash
# 1. a looping traffic clip as an RTSP camera on port 8631 (any image with ffmpeg and the mpeg4 encoder works)
FEED_CLIP_DIR=/srv/openspan03/data/demos FEED_FFMPEG_IMAGE=openspan03-api:latest FEED_PORT=8631 \
  tools/acceptance-fixtures/feeder up traffic-v1.webm

# 2. the run: the feed, its cut and restore, and the model servers asked directly
tools/acceptance --url http://app.example:8600 --token-file ~/.openspan03-token \
  --live-url rtsp://feeder-host.example:8631/cam \
  --cut-cmd 'docker stop accept-feed-ffmpeg' --restore-cmd 'docker start accept-feed-ffmpeg' \
  --node-url fast=http://node.example:8101 --node-url deep=http://node.example:8102 \
  --node-url embed=http://node.example:8104 --node-url perception=http://node.example:8103 \
  --node-key-file ~/.openspan03-inference-key \
  --json acceptance.json

# 3. remove the feed
tools/acceptance-fixtures/feeder down
```

(When the feeder is on another machine, run the three feeder commands there, and wrap the cut
and restore commands in `ssh`.) `--node-key-file` holds the inference node's key; never put it
on a command line. A public camera of `demos/webcams.json` with `terms_status: permits` can stand
in for the feeder, but its scene is not under your control and it may be still at night.

## What each check proves, and what a failure means

| Check | Proves | If it fails |
|---|---|---|
| **1. Install sanity** | `/readyz`; a version; every model endpoint ready with its breaker closed (a model id that is a file path is a **warning** with advice, not a failure: the app works with it, but a server started with `--alias NAME` shows a name); the perception service answering; `memory_vectors` healthy; frame storage ok; the High detail server reachable (asleep is normal). With `--node-url`: the model servers answer directly and their ids are names (a warning if not). The database revision is not exposed by the API: it is checked by the restore drill below | a model server is down or the app cannot reach it (a path as model id is only a WARN line: start the server with `--alias`): [providers.md](providers.md), [operations.md](operations.md) |
| **2. File run on real footage** | the 30 s clip (five real photos of a heron, six times round) uploaded, asked "Is there a bird in view?" (truth: yes in every photo) and "How many birds are in view?" (truth: 1), run to the end: the answers match, a decision row exists for every due beat, a state change to yes is raised in the first 2.5 s, the kept frame is served, boxes and heatmaps exist and fall inside the frame and on the heron (overlap with the truth box of that photo at least 0.3; every heatmap that shows something peaks on the heron; localization rows exist for at least 3 of the 5 photos (the localizer keeps only the newest frame while it works, so which photos get a row depends on timing); every photo that has rows and is not one of the photos known to read at or under the dark cutoff has a lit heatmap: the service shows an all-zero grid when its highest probability is under the model's dark threshold (0.99), which is the case for photo 1 and near it for photos 3 and 4, listed in `tools/acceptance-fixtures/heron-truth.json`) | wrong answers: the model or its readout; no rows: the persistence writer; boxes missing or off the object: the perception service (`docs/perception.md`) |
| **3. Live run** | a looping scene as a camera (the script's own MJPEG camera, or `--live-url`): it starts; readings arrive (on a `--live-url` moving scene: at about the asked rate, the fastest ask sets the beat rate, `docs/api.md`); `limited_by` does not contradict its own numbers; a cut feed shows `degraded` with a cause and recovers by itself; stop works. The script prints the model time per beat so a slow rate can be explained | beats far under the fastest ask with `limited_by` not `model` or `source`: the status lies; no recovery: the source reconnect (`docs/sources.md`) |
| **4. Alerts end to end** | a webhook to a receiver the script starts on its own machine (the app must reach it: a private LAN address is allowed, loopback is refused unless `OPENSPAN03_ALLOW_LOOPBACK_WEBHOOKS`); the test button works; an ask with an alert rule fires once at the known event; the signature verifies with the documented header; `delivered` in the outbox means the receiver got it; nothing is flagged `delayed` | refused URL: the URL policy; no request: network or firewall between the app and this machine; a bad signature: the secret or header |
| **5. Memory** | after a file run a note exists, its text mentions what the clip shows, it has a text vector, `search_memory` finds it by a paraphrase (`method: semantic`) and by a word. Then **a still scene**: 100 s of one unchanging photo as a file run with two asks must give no `periodic` note (the heartbeat is 15 minutes), at most two notes, and no two notes with the same text. Finally the notes of the install's cameras: only runs that started after the script began (`--since`) are judged; older pairs are printed as information, so the history of an install cannot fail it forever | no note: the deep model, the embedder, or a model id the app refuses; `method: text` only: the embedding service; a `periodic` note on the still scene: the note trigger counts something as a change that is not one (`domain/memory.py`, `services/memory.py`) |
| **6a. High detail** | a stream set to `high` reports `detail_in_effect: high`, its run's `high_detail_requests` counter rises, and it can be set back | `detail_in_effect: standard`: no High detail server configured; no requests counted: it fell back |
| **6b. MCP path** | the installed `openspan03-mcp`, driven over stdio as an agent would, on the script's own camera (it does not depend on `--live-url`): list cams, add a stream, ask, start, `wait_for`, `get_frame` with the overlay, `search_memory`, stop; `--read-only` offers no writing tool; with `--password-file`, a read-scoped token is refused writes (403) | the MCP package and the app disagree about a route or a field |

What it does **not** prove: speed (the GPU is shared, no timing is measured), accuracy on any
data beyond one clip, behaviour across a restart of the app (the restore drill and the tests
cover that).

## The restore drill (not part of the script)

`tools/openspan03-backup backup` is online and read-only for the app: it takes one snapshot with
`pg_dump` and reads the data directory, and stops and locks nothing. After an install or an
upgrade, restore the newest archive into a scratch stack and look at it:

1. `tools/openspan03-backup backup --keep 0` and `tools/openspan03-backup verify <archive>` (use
   `--keep 0` so the retention of the real backups directory is not touched).
2. A scratch env file with another port, data directory, secrets directory and compose
   project, with the model URLs pointing at nothing, then `tools/openspan03-backup restore
   <archive> --no-smoke --env-file <scratch env> --project <scratch project>`.
3. Switch the monitors of the scratch database off (`streams.schedule`, `enabled`) before the
   scratch app sees the model servers: a restored database still has them on, and the copy
   would start watching your cameras.
4. Run `tools/acceptance --only sanity` against the scratch port with the same token, and
   compare the streams, asks, runs, events and notes read through the API with the real
   install's. A live run grows after the backup, so compare finished runs.
5. `docker compose ... down --volumes`, and remove the scratch directories (the files are owned
   by the database user: use a throwaway container).

## What the test stack fakes, and how it differs from the real thing

| Fake | Where | How it differs from the real thing |
|---|---|---|
| `FakeLlama` / `Node` | `backend/tests/contract/fake_llama.py`, `tests/fault/fake_node.py` | replays recorded answers or hands out truth-free ones, answers in milliseconds, has no GPU queue and no image-prefix cache (`prompt_n` is canned); it now reports a model **file path** as its id, like a real llama-server without `--alias` |
| `IdleClosingServer` | `backend/tests/idle_closing_server.py` | a real socket in front of `FakeLlama` that closes a connection that sat idle without answering the request that arrives on it (what llama-server does after 5 s), and `FakeLlama.busy_health_delay_s` makes `/health` slow while a completion runs; the tests that need this fail on a client that takes a closed connection for a dead server |
| truth server | `backend/tests/truth_server.py` | answers from the pixels of a drawn test scene (a red square, white boxes), never from a real model; used by the e2e and backup stacks |
| `TruthBackend`, `ListSource`, `scene_frames` | `backend/tests/runtime_support.py` | a drawn 320x240 scene with computable truth, frames always arrive on time and always change as scripted, the model never has to wait for a slot |
| fake inference, perception | `adapters/inference/fake.py`, `adapters/perception/fake.py` | scripted logprobs, hash-derived heatmaps, boxes and vectors: no detector ever misses, undercounts a crowd or runs out of memory |
| fake frame source | `adapters/sources/fake.py` | plays a list of 1x1 or tiny JPEGs: no codec, no network, no reconnect |
| in-memory store and memory repository | `adapters/persistence/fake.py`, `memory_fake.py` | the same contract as PostgreSQL but each unit of work reads a private snapshot: read-committed races, lock waits and real query plans do not exist (the integration tests run on a real PostgreSQL for that) |
| in-memory frame store | `adapters/storage/fake.py` | no disk, so no `ENOSPC`, no fsync, no slow file system |
| fault rig | `backend/tests/fault/rig.py` | TCP proxies that refuse, hang, slow, cut or reset a connection on command; a real network breaks in more ways and for longer |
| RTSP feeder of the fault and e2e stacks | `deploy/fault-test/compose.yml` | MediaMTX and `ffmpeg -c copy` of a real clip: a real camera, but a perfect, local one |
| `FakeClock` | `backend/src/openspan03/clock.py` | time moves only when the test says so |
| empty test-media directory | `deploy/test-media` | without the real clips (CI) the camera tests fall back to a small generated picture |

Where a fake hid a defect it was made to behave like the real thing in that respect: the fake
llama server's model id, the truth server's model id, and the dump size of the backup test (40
thousand rows of frames: a dump of several MB, far above a pipe buffer; the same test fails on
the old `verify`).
