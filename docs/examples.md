# Using Open-Span-03 without the web app: four short examples

Everything here talks to the [HTTP API and WebSockets](api.md) directly. Agents that speak MCP
can use [openspan03-mcp](mcp.md) instead. The scripts are in [`examples/`](../examples/), and
`./x mcp int` runs every one of them against a real backend, so they cannot go stale.

**How the outputs below were made.** Each script was run by `./x mcp int` against a throwaway
Open-Span-03 stack (Postgres, the API, a fake model that answers from the pixels) with a real
camera clip, a 720p city street at dusk from the bench set, looped as an RTSP feed. The model
is fake, so the *answers* mean nothing; what the outputs show is the shape of the data and the
flow. Ids are real ones from that run. Your address, token and link will differ.

You need an API token for the last three examples. The first example makes one with `curl`;
you can also make one in the web app (Settings, API tokens). A token is shown once and can do
everything except manage tokens and the password (docs/threat-model.md).

```bash
export OPENSPAN03_URL=http://localhost:8600      # your Open-Span-03
export OPENSPAN03_TOKEN=osp_...                  # an API token
```

## 1. curl: token, stream from a link, a question, answers, events

[`examples/curl_quickstart.sh`](../examples/curl_quickstart.sh) (curl and jq). It
signs in with the admin password, creates a token, adds a stream from a link, adds a question,
starts watching, waits 15 seconds and reads the status, the current answers (one call:
`GET /streams/{id}/answers`) and the events.

```bash
OPENSPAN03_URL=http://localhost:8600 OPENSPAN03_PASSWORD='...' \
  examples/curl_quickstart.sh rtsp://viewer:...@cam.example:8554/cam
```

```
token: osp_Sy3l... (kept in $TOKEN)
stream: 01a25e83340e77c4b441b9fbd8696343
{
  "id": "01a25e83344c760e911157907e059e51",
  "kind": "bool",
  "preview": "Yes/No · checks 2x/s · locates 'person'"
}
{
  "enabled": true,
  "health": "starting"
}
{
  "state": "degraded",
  "reason_code": "reduced",
  "healthy": true,
  "limited_by": "scene",
  "answers_hz": 1.2,
  "head_ms": 14950
}
{"question":"Is there a person in the frame?","value":"no","confidence":0.9661016949152541,"status":"current","age_ms":868,"since":null}
```

No event was printed: the answer never changed in 15 seconds, so there was nothing to list.
`degraded` with `reason_code: reduced` means only that this stack has no deep model or
perception service; the stream works (`healthy: true`). `limited_by: scene` says the picture
hardly changes, so most readings are carried from earlier ones; `since` is null because the
answer has not changed since the run began.

Things to know:

- **Links.** `rtsp://` and `rtsps://` links are kind `rtsp`. `http(s)://` links (an HLS
  playlist, an MJPEG feed, and on newer versions a YouTube Live page) are kind `http`
  ([webcams.md](webcams.md) when your version has it; `POST /streams/resolve-check` tells you
  first whether a link will work).
- **Cameras run through their monitor.** `PATCH /streams/{id}/monitor {"enabled": true}` starts
  the stream and keeps it running (reconnecting). `POST /streams/{id}/start` also works.
- **`value`** of `/answers` is the current answer in one vocabulary (`yes`/`no`, a count as
  text, an option key; null when unknown); `status` says whether it can be read as "now"
  (`current`, `stale`, `run_not_active`, `no_readings`) and `age_ms` how old the reading is.
  The stored `state` (`on`/`off`/`unknown` for yes/no) and the model's reading of one frame
  (`answer`) are still there ([api.md](api.md), "One vocabulary for states").
- **Older servers** have no `/answers`: read `decisions/rows?order=desc&limit=1` (newer) or the
  newest rows from a recent `from_ms` (older) and the `state` of each.

## 2. Python: follow a run's live answers

[`examples/follow_run.py`](../examples/follow_run.py) (`httpx` and `websockets`).
It looks up the stream's run, opens `/ws/runs/{run_id}` with the token in the
`Authorization` header and prints every change of every question's state. The socket sends a
`status` message first, then (with `?snapshot=1`, which the example uses) one `snapshot` with every
question's current value, then one `beat` per processed frame. The example prints the snapshot as
`now: ...` lines and counts changes from it; without the snapshot a client has to wait for the
first beat of every question to know where it stands. On a server before the snapshot (an
unknown query value is ignored there) there are no `now:` lines.

```bash
python examples/follow_run.py <stream_id> 15      # follow for 15 seconds (default: for ever)
```

```
status: degraded reduced
now: 'How many people are visible?' = 0 (current, 1194 ms old)
stopped after 15 s
```

(`now:` is the snapshot: where every question stands when you connect. The count did not change
in these 15 seconds, so no change line was printed; where something moves you see one line per
change.) Add `?since_ms=N` to the URL to be
sent the stored beats after `N` first, with no gap, when you reconnect. A client that reads too
slowly is closed with code 4429.

## 3. A webhook receiver and the alert rule that calls it

[`examples/webhook_receiver.py`](../examples/webhook_receiver.py) (standard library, 18 lines)
checks the signature (HMAC-SHA256 over `t.` plus the body, a 5-minute replay window) and prints
the alert. [`examples/alert_rule.sh`](../examples/alert_rule.sh) makes the webhook and a
question with an alert rule. Order matters: make the webhook (its secret is shown once), start
the receiver with that secret, then add the question.

```bash
examples/alert_rule.sh webhook http://192.0.2.10:9000/      # prints id, url and the secret
python examples/webhook_receiver.py whsec_... 9000 &         # the receiver, from that secret
examples/alert_rule.sh ask <stream_id> "Is anyone at the gate?" yes
```

The receiver must be reachable from the Open-Span-03 server and pass its webhook URL policy
(loopback addresses are refused unless `OPENSPAN03_ALLOW_LOOPBACK_WEBHOOKS` is on). What the test
run printed (the test uses the question "How many people are visible?" and the option `1`,
because the fake model never answers `yes` on this clip; the alert is raised the same way):

```
webhook: {"id": "01a25e83bd5275d5b438cf69e04fcca4", "url": "http://192.0.2.7:9099/", "secret": "whsec_..."}
rule: {"id": "01a25e83bd6e7092b1e7d883bcfa0707", "question": "How many people are visible?",
       "alert": {"on": "1", "min_duration_s": 0.0, "cooldown_s": 60.0}}
receiver printed:
alert {"alert_id": "9eeca5e18fb3134a392fcf1dea349110", "ask": {"id": "01a25e83bd6e7092b1e7d883bcfa0707",
 "question": "How many people are visible?"}, "at": "2026-12-10T05:54:09.278660+00:00", "confirmed": null,
 "frame_id": "174ead8187683dec305fe8787edb50cd", "run_id": "01a25e83bd7674a0b027c4206c15fc02", "state": "1",
 "stream": {"id": "01a25e83bd587365b0575497d9390ff9", "name": "example-6610ce"}, "t_media_ms": 26510, "type": "alert"}
```

(Line breaks added for this page, and the receiver's address replaced by a documentation address; the receiver prints one line.) `frame_id` is the picture that
raised the alert: `GET /api/v1/frames/<frame_id>.jpg`. Delivery is at least once, so a receiver
should ignore a delivery id (`X-OpenSpan03-Delivery`) it has seen. Retries, the circuit breaker and
the dead-letter list: [alerts.md](alerts.md).

The rule is part of the question's spec: `alert_rule.sh ask` sends the question and
`"alert": {"on": <option key>, "min_duration_s": 0, "cooldown_s": 60}` in one `POST
/streams/{id}/asks`; the server compiles the question and puts the rule into its spec. (A server
before the `alert` field wants the older way: `POST /asks/compile`, put the `alert` into the
returned spec, save the question with that spec; that still works on every version.)

## 4. Push your own frames

A `push` stream takes frames from your program: one JPEG per binary message over
`/ws/push/{stream_id}`. [`examples/push_frames.py`](../examples/push_frames.py) (36 lines) makes
the stream, adds a question, starts it, then sends the `*.jpg` files of a directory at 5 frames
a second and counts the acknowledgements.

```bash
mkdir frames && ffmpeg -i clip.mp4 -vf fps=5,scale=640:-2 -frames:v 25 frames/f%03d.jpg
python examples/push_frames.py frames 5
```

```
stream: 01a25e8430ed73c1a08e8203731a4cdb
ready: {'max_bytes': 2097152, 'max_fps': 10.0, 'burst': 5, 'max_width': 3840, 'max_height': 2160, 'idle_timeout_s': 30.0}
sent 25 frames, 25 acknowledged
answers: 10 readings so far
```

(The 25 frames were cut from the same real clip with the repository's ffmpeg.) A frame the
server refuses gets `{"type": "rejected", "reason": ...}` (`too_fast`, `too_large`, `not_jpeg`,
`not_watching`, ...; all reasons in api.md). Start the stream before you send: frames are
refused with `not_watching` until it runs. Only one producer can be connected to a stream, and
the connection closes after 60 seconds without a frame.

## What was and was not run

| Example | Run against | Footage |
|---|---|---|
| curl | the throwaway stack, RTSP feed of a real clip | real |
| follow_run.py | same | real |
| webhook receiver and rule | same; the alert came from the fake model's count of 1 | real clip, fake answers |
| push_frames.py | same; 25 frames cut from a real clip | real |

Not run: the examples against a deployed install behind TLS or a reverse proxy (use
`wss://` and `https://`; `follow_run.py` and `push_frames.py` derive the socket address from
`OPENSPAN03_URL`, so `https://` gives `wss://`), a link that needs the resolver, a deep or
perception service answering.
