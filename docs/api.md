# HTTP API and WebSocket

Everything the web app uses, under `/api/v1`, JSON unless noted. The OpenAPI schema is
`docs/openapi.json` (served at `/openapi.json`); the TypeScript types are generated from
it (`./x openapi`). The Watch view's client contract is
`docs/design/watch-api-contract.md`; this page describes what the server does. Examples
below were produced by the server (ids shortened).

To use the API without writing a client, see [examples.md](examples.md) (curl, Python and
WebSocket, webhook and frame-push scripts, each run against a real backend by `./x mcp int`)
and [mcp.md](mcp.md) (an MCP server for AI agents, a thin client of this API).

## Conventions

| Topic | Rule |
|---|---|
| Auth | Every route except `/healthz`, `/readyz`, `/auth/status`, `/auth/setup`, `/auth/login` needs the session cookie (state-changing requests must come from the app's origin) or `Authorization: Bearer <token>` (an API token, made in the web app under Settings or with `POST /tokens`). Missing: 401 `auth.required`; other origin: 403 `auth.forbidden`. API tokens may do everything except manage tokens (`/tokens*`), change the password (`/auth/password`) and save, reset or test a model provider (`PUT`, `DELETE`, `POST .../test` of `/providers/{role}`): 403 `auth.forbidden`, sign in instead. A token made with `scope: read` may only read (see "Tokens and their scope"). |
| Errors | RFC 9457 `application/problem+json` with a stable `code` (below). Validation errors add `errors: [{loc, msg, type}]`. |
| Ids | 32 hex characters, time ordered. |
| Times | `t_ms`, `from_ms`, `to_ms`, `start_ms`, `head_ms` are media time in ms since the start of the run's video (query parameters up to 2^53, else 422). Wall-clock times are ISO 8601 with a zone. |
| Body size | 1 MiB (`OPENSPAN03_MAX_BODY_BYTES`), except `POST /uploads` (`OPENSPAN03_MAX_UPLOAD_BYTES`, 2 GiB, enforced while streaming). The reverse proxy (`deploy/Caddyfile`) has the same exemption. |
| Paging | Lists that can grow without bound page with a keyset cursor: pass the response's `next_cursor` as `cursor`; `null` on the last page. (`GET /streams` keeps its array body and sends the next cursor in the `X-Next-Cursor` header.) |
| Server time | `GET /streams/{id}/status`, `POST .../start|stop`, `GET /system/status`, `GET /streams/{id}/answers`, the decision-row pages and the WebSocket `snapshot` carry `server_time` (the server's clock). Ages (`age_ms`) are counted against it: use it, not your own clock, to judge how fresh something is. |
| States and values | One vocabulary for what an ask says, with a `value` field where the old fields differ: see "One vocabulary for states". |

Problem codes used by these routes: `request.invalid` (422), `auth.required` (401),
`auth.forbidden` (403), `resource.not_found` (404), `resource.conflict` (409),
`stream.kind_unsupported` (422), `upload.too_large` (413), `upload.malformed` (422),
`upload.unsupported_type` (415), `upload.busy` (429), `upload.stalled` (408), `upload.no_space` (507),
`media.malformed_range` (400), `media.range_not_satisfiable` (416),
`memory.no_evidence` (404), `inference.unavailable` (503), `database.unavailable` (503, with
`Retry-After`: the database did not answer within the limits of
[operations.md](operations.md#database-limits)), `stream.running` (409),
`stream.not_running` (409), `stream.frame_size_invalid` (422: `frame_max_side` is not one of the steps), `stream.no_asks` (422), `stream.no_frame` (404), `frame.rate_limited` (429, with
`Retry-After`), `token.read_only` (403).

```json
{"type": "urn:openspan03:problem:resource.not_found", "title": "Not found", "status": 404,
 "code": "resource.not_found", "detail": "run nope", "instance": "/api/v1/runs/nope"}
```

## Sign-in, setup and tokens

| Route | Body | Answer |
|---|---|---|
| `GET /auth/status` | none; public | `{"setup_required": true}` until the admin exists |
| `POST /auth/setup` | `{"code", "password", "username"?}`; public. `code` is the one-time code in `<data dir>/setup-code`; `username` defaults to `admin`; `password` 12 to 1024 characters | 201 `{id, username, via: "session"}` and the session cookie; 409 once an admin exists; 429 when the sign-in limits are hit |
| `POST /auth/login` | `{"password", "username"?}`; public | 200 the same body and a new session cookie (a session the browser still had is ended); 401 `auth.invalid_credentials`; 429 with `Retry-After` |
| `GET /auth/me` | none | `{id, username, via: "session" or "token", scope: "read" or "write"}` (`scope` is "write" for a session and for servers before tokens had a scope): who the credential is (an API client can use it to check a token) |
| `POST /auth/logout` | none | 204; the session ends everywhere |
| `POST /tokens` | `{"name", "expires_in_days"?, "scope"?}`; session only | 201 `{id, name, prefix, scope, created_at, expires_at, last_used_at, token}`; the `token` is in this response only. `name` 1 to 200 characters, `expires_in_days` 1 to 3650 (default: never), `scope` `write` (default) or `read` |
| `GET /tokens`, `GET`, `PATCH {name}`, `DELETE /tokens/{id}` | session only | the same record without `token`, with `scope` |

A session is a cookie (`openspan03_session`, `__Host-openspan03_session` with TLS) that browsers send
by themselves, so a request that changes something must come from the app's own origin (403
`auth.forbidden` otherwise). A bearer token is not sent by browsers and has no such check. An API
client signs in once with `POST /auth/login` (or is given a token) and then sends
`Authorization: Bearer <token>`.

## Tokens and their scope

`scope` is chosen when a token is made and cannot be changed (make another token). Existing tokens
and tokens made without `scope` are `write`: they behave as before.

| Scope | May |
|---|---|
| `write` | everything an API token may do (all routes except managing tokens, the password and changing or testing model providers) |
| `read` | every `GET` (including the WebSockets `/ws/runs` and `/ws/preview`, `GET /streams/{id}/frame` and `GET /streams/{id}/answers`) and the two safe `POST`s below. Any other request answers 403 `token.read_only`; opening `/ws/push/{stream_id}` (it sends frames in) closes with 4403. |

The safe `POST`s change nothing that is stored: `POST /asks/compile` (shows what a question would
compile to) and `POST /memory/ask` (answers a question from the notes; the answer is not kept). They
do use the deep model, so a read token is not free to use: the existing limit applies (`memory.busy`).
`POST /streams/resolve-check` is not one of them: it makes the server fetch an address the caller
names, so it needs a write token or a session (a read token could probe the LAN with it).
The check is one gate in front of the routes (`AuthGate`, `READ_TOKEN_SAFE_POSTS` in
`api/deps.py`), so a route added later is write-only until it is listed there; a test walks every
operation of the OpenAPI schema and fails if a non-`GET` route accepts a read token. The token
list shows each token's `scope`.

## Password change

`POST /api/v1/auth/password` with `{"current_password", "new_password"}` → 204. Browser session
only (API token: 403). The new password follows the setup rules (12 to 1024 characters: 422).
A wrong current password gives 401 `auth.invalid_credentials` and counts against the sign-in
limits (429 with `Retry-After` once locked). On success every other session of the admin ends;
the calling session and all API tokens stay valid.

## Uploads

`POST /uploads`, `multipart/form-data` with one part `file`. The body is streamed to a
file under the data directory (never under a web root) with a random name; the client's
file name is kept only as metadata (`filename`, path parts and control characters
removed). The type is decided by probing the file with ffprobe, not by its extension or
the declared content type; ffprobe reads local files only, a whitelist of containers
(no playlists or images), at most 5 MB / 5 s of media to find the streams, with a 30 s
timeout and CPU and memory limits. Cover art (`attached_pic`) is not a video stream.

| Case | Answer |
|---|---|
| File over the cap; `Content-Length` over the cap plus 64 KiB (refused before reading); any body over the cap plus 64 KiB of multipart framing (preamble, padding, headers) | 413 `upload.too_large`, the partial file deleted |
| Not multipart, bad boundary, padding after a boundary over 1 KiB, headers over 16 KiB, more than 8 parts, a second `file` part, a field other than `file` | 422 `upload.malformed` |
| Not a video, ffprobe exits with an error, or the video is larger than 8192 px on a side (a few KB of H.264 can declare a frame of billions of pixels) | 415 `upload.unsupported_type` |
| Two uploads already running | 429 `upload.busy`, `Retry-After: 5` |
| No new bytes for 60 s while the upload is unfinished (the client stopped sending) | 408 `upload.stalled`, the partial file deleted, the slot free again |
| Disk full | 507 `upload.no_space` |

Uploads (writes, the final fsync, ffprobe) run in their own two-thread pool, not in the
pool that writes the streams' frames. Partial files a crash left are deleted at the next
start. A finished upload that no stream uses is deleted by the maintenance pass
once it is `OPENSPAN03_UNATTACHED_UPLOAD_HOURS` old (default 6), or at once with
`DELETE /uploads/{id}` (204; 404 for an unknown one; 409 `upload.attached` when a stream
uses it: delete the stream instead).

```json
{"id": "01a258e2...", "filename": "lobby.mp4", "size": 7172, "content_type": "video/mp4",
 "stream_id": null, "format_name": "mov,mp4,m4a,3gp,3g2,mj2", "video_codec": "mpeg4",
 "browser_playable": false, "width": 320, "height": 240, "duration_ms": 4000,
 "created_at": "2026-12-09T03:38:56Z"}
```

`browser_playable` is told from `video_codec` when the file is probed: `true` for h264, vp8, vp9
and av1, `false` for MPEG-4 part 2 (`mpeg4`, what this project's own test clips use) and other
legacy or editing codecs, `null` when it is not known or depends on the browser (hevc).
Open-Span-03 analyses such a file normally; only the video element of a browser cannot show it
(`GET /streams/{id}/media`). The container is not looked at.

**Transcoding is not done.** What it would cost: the shipped ffmpeg is an LGPL build with only its
native encoders (`mpeg4`, `mjpeg`; docs/licenses.md), so a browser-playable H.264, VP8 or VP9
encoder (libopenh264 or libvpx, both permissively licensed) would have to be added to the build
and the licence notes updated. Every upload would then cost a software encode on the app host's
CPU (no hardware encoding there; how long it takes is not measured here), a second copy on disk,
and a wait before the first play. Until that is wanted, the client decides from `browser_playable`:
offer a download or a still frame instead of the player.

## Streams

`kind` is `file` (from an upload), `rtsp`, `http` or `push`; all four can be watched
(cameras and push: docs/sources.md); `demo` answers 422 `stream.kind_unsupported`. A
stream's URI is stored encrypted and never returned; responses say only `has_uri`.

- `GET /streams`: newest first. The body is always a JSON array. Query parameters, all optional:
  `limit` (1 to 200) pages the list by keyset: the next page's cursor is in the `X-Next-Cursor`
  response header (absent on the last page), pass it as `cursor`; without `limit` and `cursor` the
  whole list comes, as before. `state` (repeat or comma-separate: `idle starting running paused
  degraded stopped failed`) and `kind` (`file rtsp http push demo`) filter. `include=status,asks`
  embeds, per stream, `status` (the object of `GET /streams/{id}/status`) and `asks` (each
  non-archived ask with its current answer, the objects of `GET /streams/{id}/answers`). A page
  with everything embedded costs a fixed number of queries (the stream list, the newest run of each
  stream, the asks, the latest readings, the latest state changes, the uploads), not one per
  stream or ask. An unknown `state`, `kind` or `include` value is 422. The cursor holds the
  `(created_at, id)` of the last stream, so streams added while someone pages do not move the walk.
- `GET /streams/{id}/answers` and `GET /streams/{id}/frame`: see "Current answers" and "The
  current frame" below.
- Stream names are unique: `POST /streams` and `PATCH /streams/{id}` with a name another stream
  has answer 409 `resource.conflict` (`a stream named '...' exists`). Names are compared exactly
  (case and spaces count).
- `POST /streams` `{name, kind, upload_id?, uri?, cadence_preset?, retention_days?, schedule?, detail?, frame_max_side?}`: 201.
  `file` needs `upload_id` (409 if the upload already has a stream); the others need `uri`
  (`rtsp://`, `rtsps://`, `http(s)://`). The camera URL policy (docs/sources.md) refuses
  (422) link-local (cloud metadata), unspecified, multicast and reserved hosts, and
  loopback unless `OPENSPAN03_ALLOW_LOOPBACK_SOURCES`, in every spelling (one number,
  hex, octal, trailing dot, IPv4-mapped IPv6, the metadata names). Names are not resolved
  when the stream is saved; the same policy checks what they resolve to at connect time.
  An `http` stream's `uri` may also be a **page link** (a YouTube Live link, a webcam page
  of a site the resolver knows; docs/webcams.md): it is stored as pasted, looked up when the
  stream connects and looked up again when its video address expires.
- `POST /streams/resolve-check` `{uri}`: what a link is, without storing anything (needs
  sign-in; at most `OPENSPAN03_RESOLVER_PREVIEW_PER_MINUTE` a minute, 429 `link.rate_limited`
  with `Retry-After`). 200 for any link that passes the stream rules (422 `request.invalid`
  otherwise, as for `POST /streams`): `{ok, link_kind: direct|resolved|null, title, live,
  width, height, extractor, resolved_at, problem: {code, detail, raw, retry_after_s} | null}`.
  `problem.code` is one of the link reasons in docs/sources.md (`resolver_missing`,
  `feed_ended`, `unsupported_link`, ...). The video address a page resolves to is never in
  the response. A server older than this route answers `POST /streams/resolve-check` with 405,
  because the path matches `/streams/{id}`, which has no POST. A client that sees 405 there should
  treat the check as unavailable on that server. Nothing to fix on the server side.
- `GET /streams/{id}`, `PATCH /streams/{id}` `{name?, uri?, cadence_preset?, retention_days?, schedule?, detail?, frame_max_side?}`.
- **`detail`** (`standard`, the default, or `high`): image detail, see
  [models.md](models.md) "High detail (per stream)". `high` sends the stream's fast-model
  decisions to the optional High detail server. It is accepted on every install; the
  response says what it means here: `detail_in_effect` is `high` only when a High detail
  server is configured (`OPENSPAN03_FAST_HD_URL`), else `standard`: show `detail: high` with
  `detail_in_effect: standard` as "High detail (not available: using standard)". A `PATCH`
  of `detail` on a running stream applies within a few beats: same run, nothing restarts or
  resets. `null` and any other value are 422 `request.invalid`. The live state is in the
  stream's status: `image_detail` (the setting) and `image_detail_in_effect` (`high` only
  while the beats really go to the High detail server); when the server is configured but
  not answering, the status is `degraded` with `reason_code: high_detail_unavailable` and
  the error text in `raw`, the stream keeps running on the standard server, and the code
  clears when the High detail server answers again. Without a configured server the code is
  `high_detail_not_configured`. (The status's `detail` is the one-sentence cause, as before.) The server always sends these fields; the OpenAPI schema lists them as optional so
  clients generated from it keep working for objects built without them.
  The run's counters (`stats`) say where its requests went: `high_detail_requests` (answered
  by the High detail server) and `high_detail_fallbacks` (requests of a high-detail stream
  answered by the standard one). There is no per-decision model field.
- **`frame_max_side`** (one of 448, 672, 896, 1280, 1920, or `null`: the install default,
  `OPENSPAN03_FRAME_MAX_SIDE`): the picture size, the longest side in pixels of the frames the
  stream's source hands to the models; see [models.md](models.md#picture-size-per-camera).
  Any other number is 422 `stream.frame_size_invalid` (the detail lists the steps), a
  non-number 422 `request.invalid`; `PATCH` with `null` goes back to the default. It is
  independent of `detail`: the image-token count sets how much of the picture the model reads,
  this sets how many pixels it is handed. A source is never enlarged. The stream says what a
  start would use now: `frame_side_in_effect` (the choice or the default, held to the
  operator's `OPENSPAN03_FRAME_MAX_SIDE_LIMIT`) and `frame_side_notes` (`capped_by_operator`;
  `beyond_model_input`: at the image tokens of the stream's detail setting, more than half of a
  16:9 frame of that size is scaled away by the model server, so turn on High detail with it or
  choose less). **A change applies from the stream's next start**, unlike `detail`: a running
  stream keeps its size, and its status says which (`frame_side_in_effect`, which is the
  camera's own size when that is smaller, with the note `source_smaller`). File, demo and camera
  sources scale to it; for browser push the client chooses what it sends and the setting is the
  largest it can be (bigger frames are scaled down, smaller ones are kept).
- `DELETE /streams/{id}`: 204; deletes its runs, decisions, events, frames and upload
  file (409 `stream.running` while it runs: stop it first). It waits for any start, stop
  or ask change of that stream in progress.

```json
{"id": "01a258e2...", "name": "Lobby", "kind": "file", "has_uri": true,
 "cadence_preset": "balanced", "retention_days": null, "schedule": null,
 "detail": "standard", "detail_in_effect": "standard",
 "created_at": "2026-12-09T03:38:56Z", "upload": {"id": "01a258e2...", "filename": "lobby.mp4", "...": "..."}}
```

`rtsp` and `http` streams also carry `link_kind` (`direct` | `resolved`; `null` until the
stream has connected, for a link whose path does not say what it is), `link_title` (the page's
title, for a resolved link) and `link_resolved_at` (when it was last looked up). They are the
same on `GET /monitors` and `GET /streams/{id}/monitor`. They are not stored: after a restart of
the app they are `null` again until the stream connects. The link itself and the video address
behind it are never returned.

`GET /streams/{id}/media`: the uploaded video (`file` streams), with `Range` support
(206 and `Content-Range`; a malformed range is 400 `media.malformed_range`, an
unsatisfiable one 416 `media.range_not_satisfiable` with `Content-Range: bytes */size`,
both problem+json), `Content-Type` from the probe
(`video/mp4`, `video/webm`, ...), `ETag`, `Cache-Control: private, max-age=3600`. The
path comes from the database, never from the request; the file is read off the event
loop.

### Watching

A `file` stream gets a run when it is created; the run waits (`idle`, "waiting for an
enabled ask") until the stream has an enabled ask, then starts in `batch` mode.

- `POST /streams/{id}/start` `{"mode": "batch" | "live"}`: a new run; returns the status.
  Without `mode`, cameras and push streams run `live`, files `batch`; a push stream in
  `batch` is 422.
- `POST /streams/{id}/stop`: stops it (decisions flushed); returns the status.
- **`POST /start` or `PATCH /monitor`?** `start` and `stop` are one-off: they begin or end a run
  now, and the app does not look after the run afterwards (a camera source restarts itself for a
  while when it drops; a run that fails stays failed). `PATCH /streams/{id}/monitor` (camera
  streams only) sets the standing wish: `enabled` on means "keep this stream running": inside its
  `schedule` the app starts it, reconnects after failures with a backoff, resumes after an app
  restart and stops it outside the windows; `enabled` off stops it and keeps it stopped. Use
  `start`/`stop` for a file, a push stream or a quick test; use the monitor for a camera that should
  run unattended. Stopping a monitored stream with `stop` is a stop by the user (`health.state`
  `stopped`): the monitor leaves it stopped until the next schedule window opens or the monitor
  is switched on again.
- `GET /streams/{id}/status`:

```json
{"stream_id": "01a258e2...", "run_id": "01a258e2...", "mode": "batch", "state": "stopped",
 "reason": "end of media", "stats": {"frames": 20, "beats": 20, "answers": 6, "...": 0},
 "demand_hz": 3.0, "effective_hz": 15.2, "answers_hz": 30.4, "capacity_hz": 34.2,
 "dropped_rows": 0, "head_ms": 3800, "source_kind": "file", "followable": false,
 "reason_code": "ended", "detail": "The video ended.", "raw": null, "notes": [],
 "limited_by": "none", "source_hz": 0.0, "carried_hz": 0.0, "healthy": false,
 "server_time": "2026-12-09T03:39:01Z"}
```

Added fields (the older ones are unchanged):

| Field | Meaning |
|---|---|
| `source_kind` | the stream's kind: `file`, `rtsp`, `http`, `push`, `demo` |
| `followable` | true for a live run that has not ended (there is a live head to follow); false for batch runs and finished runs |
| `reason_code` | `reason` as a short stable code, null while running: from a camera `auth_failed`, `unreachable`, `dns_timeout` (looking up the camera's name took longer than `OPENSPAN03_DNS_TIMEOUT_S`; retried with the normal backoff), `stalled`, `bad_stream`, `ended`, `blocked`, `ffmpeg_missing`; from a page link `link_expired` and the resolver and feed codes of docs/sources.md (`resolver_missing`, `unsupported_link`, `feed_ended`, `feed_scheduled`, ...); from the engine `fast_endpoint_down`, `database_down`, `<stage>_restarting` (or the stage's own code), `high_detail_unavailable` (a stream set to High detail whose server does not answer; it runs on the standard server) or `high_detail_not_configured`, `fast_endpoint_slow` (the fast model missed its deadline for a few beats in a row; beats are skipped until it answers in time), `fast_endpoint_refused` (the fast model's server answered a few beats in a row with an HTTP 4xx, e.g. a server without its image projector or a model name it rejects; `health.raw` / `cause.raw` carry its cleaned message; it clears at the first answer; see Settings > Models), `deep_endpoint_slow` (the deep model missed its deadline on a confirmation: that change stands unconfirmed, the fast model's answers continue; it clears at the next answered confirmation or 60 s after the last miss), `disk_full` (the data disk is full, frames are skipped; the text says how much is free), `reduced` (an optional part is not set up or is down: a deep model, perception; answers continue), `failed`, `stopped`, `opening_source`, `waiting_first_frame`, `waiting_for_ask`, `interrupted` (an older run row the restart left open), `restart_not_watching` (the app restarted and the stream was not set to keep watching: its run was ended at start) |
| `detail` | one short sentence for people; no credentials, no ffmpeg dump |
| `raw` | the trimmed, scrubbed text of the underlying error (at most 500 characters), for a "Details" disclosure |
| `notes` | `[{code, text, raw?}]`: facts beside the cause, such as `deep_not_configured`, `deep_down`, `perception_not_configured`, `perception_down`, `perception_unavailable`, `heatmaps_unavailable`, `perception_no_detector`, `high_detail_not_configured`, `high_detail_unavailable`, `deep_endpoint_slow` (confirmations of state changes are not answered in time; changes stand unconfirmed), and `disk_full` (the data disk is full: frames are skipped, `text` says how much is free, `raw` is the technical detail; the stream is `degraded` while it lasts). `deep_endpoint_slow` and `disk_full` are the `reason_code` themselves when nothing worse is wrong (a source, stage or database trouble comes first, then `disk_full`, then High detail, then `deep_endpoint_slow`; the others are then notes), and notes beside another cause. A client that meets a `reason_code` it does not know shows the `detail` sentence, or a generic one. `raw` is only set on `disk_full` so far. |
| `image_detail` | the stream's `detail` setting, `standard` or `high` (the stream's `detail` of `GET /streams/{id}`; here `detail` is the sentence above) |
| `image_detail_in_effect` | `high` only while the beats really go to the High detail server (see Streams, `detail`) |
| `frame_side_in_effect` | the longest side, in pixels, of the frames this run's models get: the stream's picture size held to the operator's cap, or the camera's own size when that is smaller; null for a stream that is not running (see Streams, `frame_max_side`) |
| `frame_side_notes` | why that differs from or does not fully reach the setting: `capped_by_operator`, `source_smaller`, `beyond_model_input` |
| `healthy` | `true` when the stream is `running`, or `degraded` only because an optional service was never set up: `reason_code` `reduced` or `high_detail_not_configured`, and every note one of `deep_not_configured`, `perception_not_configured`, `perception_no_detector`, `high_detail_not_configured`. `false` otherwise: a service that is set up and not answering (`deep_down`, `perception_down`, `perception_unavailable`, `deep_endpoint_slow`, `high_detail_unavailable`), a source, stage, database or disk problem (`disk_full`), and every other state (`idle`, `starting`, `paused`, `stopped`, `failed`: read `state`). The state machine is unchanged: `degraded` with `reduced` is still `degraded`; `healthy` says whether anything is wrong. |
| `limited_by`, `source_hz`, `carried_hz` | what holds the reading rate down; see "System status: capacity" |
| `capacity_hz` | the fast endpoint's measured answers per second over the last 10 s, **all streams together**: every stream's status shows the same figure, and the `answers_hz` of the running streams add up to it. It is not what this stream could get: with N cameras on the one model slot each gets about 1/N of it |
| `server_time` | the server's clock when the status was answered (REST only; null in WebSocket messages) |

`reason_code: asks_changed` is the stop of a run that resumes at once with changed asks (`reason` is
"restarting with the changed asks", `state` `stopped`): match the code, not the text. The next
status is the resumed run's (the same `run_id`).

`reason` keeps its old one-line text, which can mix the camera's cause with the notes.

### Current answers

`GET /streams/{id}/answers[?include_archived=true]`: the current answer of every ask of the stream
in one call, for the active run, else the newest one. Two queries after the stream and its asks
are read, however many asks there are. For a run still being written the newest rows can be up to
about half a second behind (the persistence writer's flush interval).

```json
{"stream_id": "01a2...", "run_id": "01a2...", "run_state": "running", "server_time": "2026-12-10T12:00:03Z",
 "answers": [{"ask_id": "01a2...", "question": "Is there a person at the door?", "kind": "bool",
   "enabled": true, "archived": false, "value": "yes", "state": "on", "answer": "yes",
   "confidence": 0.93, "no_clear_reading": false, "carried": false, "t_ms": 91400,
   "read_at": "2026-12-10T12:00:02.4Z", "age_ms": 600, "since_ms": 88200,
   "since": "2026-12-10T11:59:59.2Z", "status": "current"}]}
```

| Field | Meaning |
|---|---|
| `value` | the ask's state in one vocabulary: `yes` / `no`, a count as text (`"3"`), an option key, or `null` when unknown |
| `state`, `answer`, `confidence` | the stored (debounced) state, and the latest reading and its confidence |
| `no_clear_reading` | the latest reading abstained (the model could not tell); `value` then still holds the debounced state of the earlier readings |
| `carried` | the latest row repeats an earlier reading (the picture did not change) |
| `t_ms`, `read_at`, `age_ms` | media time and wall time of the latest reading; `age_ms` is `server_time` minus `read_at` |
| `since_ms`, `since` | when the current state began, from the newest stored state change that led to it; `null` when none is stored (the first state of a run is no event) or the shown state is `unknown`. `since` is `read_at` minus the media time between, so it is as exact as the source's clock |
| `stale_after_ms` | the age after which an active run's reading of this ask is `stale`: max(5000, 3 periods of its cadence) |
| `status` | `current`: the run is active and the reading is not older than max(5 s, 3 periods of the ask's cadence); `stale`: the run is active but the reading is older (the ask is switched off, or the model is behind); `run_not_active`: the run ended or is not running, the last reading is shown; `no_readings`: the ask has no reading in the run yet |

A stream that never ran answers 200 with `run_id: null`, `run_state: "idle"` and every ask
`run_not_active` with null values. Archived asks are left out unless `include_archived=true`. The
same objects are in `GET /streams?include=asks` and in the WebSocket `snapshot`.

### The current frame

`GET /streams/{id}/frame[?max_px=N]`: the newest frame the engine analysed for a running stream, as
`image/jpeg`: no preview socket and no kept event frame needed. It is the JPEG the pipeline already
holds, so without `max_px` nothing is decoded or re-encoded. Headers: `X-Frame-T-Ms` (its media
time), `X-Frame-Age-Ms`, `X-Frame-Run-Id`, `Cache-Control: no-store`. `max_px` (32 to 2048) bounds
the long side: the size is the largest of 32, 64, 96, 128, 160, 240, 320, 480, 640, 800, 1024,
1280, 1600, 2048 that is not above it (300 gets 240); the copy is made once in the image thread
pool and kept in a bounded cache, and a frame already within the size is sent unchanged. Errors:
404 `stream.no_frame` while the stream is not running or has not analysed a frame yet (404
`resource.not_found` for an unknown stream), 429 `frame.rate_limited` with `Retry-After` above 5
requests a second per credential (burst 10; each token and the browser session have their own
allowance). A read token may fetch it.

`state` is one of `idle starting running paused degraded stopped failed`; `head_ms` is the
media time of the newest beat; `run_id` and `mode` are null for a stream that never ran.

## Asks

- `GET /streams/{id}/asks[?include_archived=true]`: sorted by `position`; archived asks only with
  `include_archived=true`.
- `POST /streams/{id}/asks` `{question, spec?, enabled?, position?, alert?}`: 201. Without `spec` it
  is compiled from the question (heuristic). The spec is validated by the domain model and
  clamped (cadence, thresholds) before it is stored. **`alert`** `{on, min_duration_s?,
  cooldown_s?}` (docs/alerts.md) puts an alert rule on the ask in the same call: it is
  `spec.alert`, and replaces the spec's own when both are sent. `on` must be an option key of the
  ask (422 `request.invalid` otherwise). The old way (compile, edit `spec.alert`, post the spec)
  still works.
- `GET`, `PATCH /streams/{id}/asks/{ask_id}` `{question?, spec?, enabled?, position?, alert?,
  archived?}`. `alert` sets the rule on the ask's spec (after `spec`, when both are sent); an
  explicit `null` removes it; leaving it out keeps it.
- **Archive or delete.** `PATCH ... {"archived": true}` is the soft remove: the ask is switched off
  (`enabled` false), hidden from `GET /asks`, from the embedded asks and from the answers, and
  everything it read stays (readings, events, alerts, the memory notes written from them). An ask
  has `archived` and `archived_at`. `{"archived": false}` brings it back, still off until
  `enabled` is set; enabling an archived ask without that is 422. `DELETE
  /streams/{id}/asks/{ask_id}` (204) is the **hard delete: it erases the ask's readings and
  events for good**, from every run of the stream, and nothing brings them back. Archive to retire
  an ask, delete to wipe it.

**Changing asks on a running stream** (add, enable/disable, edit the spec, delete)
applies from the next beat; it never answers 409. The runtime is stopped (decisions
flushed) and the same run resumes with the new list: new asks start where the run is,
nothing is recomputed. The socket of the run shows `{"type": "status", "state":
"stopped", "reason": "restarting with the changed asks"}` and then the run continues.

```json
{"id": "01a258e2...", "stream_id": "01a258e2...", "question": "Is there a red square in the frame?",
 "spec": {"kind": "bool", "probe": "Is there a red square in the frame?", "options": ["..."],
          "target": "red square", "cadence_hz": 2.0, "...": "..."},
 "preview": "Yes/No · checks 2x/s · locates 'red square'", "enabled": true, "position": 0,
 "created_at": "2026-12-09T03:38:56Z"}
```

`POST /asks/compile` `{question, stream_id?}`: a spec for a question, without saving it.
With `stream_id` a sample frame of the stream is given to the deep model (when one is
configured). `source` is `deep` or `heuristic`; `warnings` is a list of strings.

```json
{"spec": {"kind": "bool", "...": "..."}, "preview": "Yes/No · checks 2x/s · locates 'red square'",
 "source": "heuristic", "warnings": ["no deep model configured; the spec comes from the wording alone"]}
```

## Runs and timeline

- `GET /streams/{id}/runs`: newest first. `GET /runs/{id}`:

```json
{"id": "01a258e2...", "stream_id": "01a258e2...", "mode": "batch", "models": {},
 "started_at": "2026-12-09T03:38:56Z", "ended_at": "2026-12-09T03:38:56Z",
 "stats": {"frames": 20, "beats": 20, "...": 0}, "active": false,
 "followable": false, "source_kind": "file"}
```

A run's `models` names the model each endpoint reported when the run started, including
`fast_hd` where a High detail server is configured; where each request went is in the run's
`stats` (`high_detail_requests`, `high_detail_fallbacks`).

`followable` is true only for an active live run; `source_kind` is the stream's kind. Use
them instead of deriving them from `mode` and `active`.

`GET /runs/{id}/decisions?ask_id=&from_ms=0&to_ms=&max_points=` (both ends included):
columnar series per ask. When the range holds at most `max_points` beats per ask
(default: no limit up to 20 000) every row comes back and `step_ms` is 0; otherwise the
range is cut into time buckets of `step_ms` (a multiple of the beat) and each bucket has
the majority answer, the mean confidence, any-carried, any-abstained, the last state and
the row count (`count`).

```json
{"run_id": "01a258e2...", "from_ms": 0, "to_ms": 3600, "step_ms": 1000,
 "series": [{"ask_id": "01a258e2...", "t_ms": [0, 1000, 2000, 3000],
             "answer": ["no", "no", "yes", "yes"], "confidence": [0.95, 0.95, 0.95, 0.95],
             "carried": [true, true, true, true], "abstained": [false, false, false, false],
             "state": ["unknown", "off", "off", "on"], "count": [2, 2, 2, 2]}]}
```

`GET /runs/{id}/decisions/rows?ask_id=&from_ms=&to_ms=&limit=1000&cursor=&order=asc`: the exact
rows with probabilities and latency, keyset paged (`[from_ms, to_ms)`). `order=desc` lists the newest
first, so `limit=1&order=desc` is the latest row of an ask (pass the same `order` with a `cursor`).
Each row has `value` (its `state` in one vocabulary) and `age_ms` (the page's `server_time` minus
the row's `wall_time`).

```json
{"run_id": "01a258e2...", "server_time": "2026-12-09T03:39:01Z",
 "items": [{"ask_id": "01a258e2...", "t_ms": 0, "wall_time": "2026-12-09T03:38:56Z",
  "answer": "no", "confidence": 0.95, "probs": {"yes": 0.05, "no": 0.95, "abstain": 0.0},
  "state": "unknown", "value": null, "age_ms": 5000, "carried": false, "latency_ms": 53.6}],
 "next_cursor": "WzAsIjAxYTI1..."}
```

`GET /runs/{id}/events?ask_id=&from_ms=&to_ms=` (up to 10 000, oldest first):

```json
[{"id": "7f69aafb...", "run_id": "01a258e2...", "ask_id": "01a258e2...", "kind": "state_change",
  "from_state": "off", "to_state": "on", "from_value": "no", "to_value": "yes",
  "start_ms": 2000, "end_ms": null, "confirmed": null,
  "frame_id": "a93db444...", "frame_url": "/api/v1/frames/a93db444....jpg", "acknowledged": false}]
```

`GET /runs/{id}/localizations?ask_id=&from_ms=&to_ms=&limit=100&cursor=`: boxes and heat
grids per ask and beat (`{items: [{id, run_id, ask_id, t_ms, w, h, grid, boxes}], next_cursor}`);
empty until localization runs (plan 2.6). **Localization rows come later than the beat.** The
heatmap, box and count work runs beside the beats (latest frame wins; a slow perception call
never slows the readings), so a run's rows for a beat are written a few seconds after it (the
perception call plus the writer), and some beats get none. The WebSocket's `loc` carries what was
known when the beat was sent. A client that reads the stored rows of "now" should look a few
seconds behind the head (`head_ms` minus about 5000), or follow the socket.

## Frames

- `GET /frames/{frame_id}.jpg`: a kept frame (event thumbnails, note keyframes).
  `Cache-Control: private, max-age=86400, immutable`.
- `GET /runs/{id}/frame?t_ms=`: the kept frame nearest `t_ms` (hover thumbnails), with
  `X-Frame-T-Ms` naming its time and `Cache-Control: private, max-age=60`. 404 when the
  run has no kept frame. Files are read in the I/O thread pool.

## Demo clips (`/templates`)

Five demo scenarios from `demos/manifest.json` (docs/demos.md). They are the **Demo clips** of the
Templates page. The routes keep the name `/templates` from before 1.1.0 so nothing that uses them
breaks; the camera templates below are a separate list under `/camera-templates`.

- `GET /templates`, `GET /templates/{id}`: `{id, name, category, description,
  cadence_preset, asks: [{question, spec, expect}], clip: {file, origin, codec, width,
  height, duration_s, download_bytes, generate, sources: [{title, page_url, author,
  license, license_url, license_quote, checked, changes}]} | null, clip_available,
  fetch}`. `expect` is `{measured, cell, accuracy: {run: %}, n, note}` from the benchmark.
- `POST /templates/{id}/fetch` (202): download the clip in the background from the
  manifest's URLs only (sha256-checked, resumable). Idempotent. `GET
  /templates/{id}/fetch`: `{template_id, state, bytes_done, bytes_total, error}`, state
  `idle | queued | downloading | building | done | failed`. A recorded clip (screen):
  409 `template.clip_not_downloadable`.
- `POST /templates/{id}/run` `{mode?: batch|live, new_stream?: false}`: `{template_id,
  stream_id, run_id, mode, reused_stream, already_running, status}`. Reuses the
  template's stream unless `new_stream`; no clip: 409 `template.clip_missing` naming the
  fetch. Unknown id: 404 `template.not_found`.

## Camera templates

Sets of asks for a kind of camera view, with no clip and no link (docs/templates.md). Four are built
in; the user's own live in the database, per install (every user of the install sees them).

- `GET /camera-templates`: a list, the four built-in ones first (`builtin: true`, ids `front-door`,
  `driveway`, `yard`, `shop-office`), then the user's own by name. Each is `{id, name, description,
  builtin, asks: [{question, spec, preview, suggests_alert}], created_at, updated_at}`; the dates are
  null for a built-in one. At most `OPENSPAN03_MAX_CAMERA_TEMPLATES` (default 100) own ones exist, so
  the list is one page. A stored row that this release can no longer read is skipped and logged (it can still be
  deleted), so the list always answers. `GET /camera-templates/{id}`: one; unknown id: 404 `resource.not_found`.
- `POST /camera-templates` `{name, description?, asks: [{question, spec?}]}` (201): make one. `name`
  1 to 80 characters, `description` at most 500, 1 to 12 asks, each question 1 to 500 characters and
  each `spec` a full ask spec (as `POST /asks/compile` returns it, with `localize` and `alert` if
  wanted); a question without a `spec` is compiled now (after the name and the cap are checked). Names are unique per
  install, ignoring case, spacing, look-alike forms of a character (Unicode NFKC) and invisible characters, and may
  not be a built-in name: 409 `resource.conflict`. More than the cap: 409
  `limit.camera_templates`. Invalid: 422 `request.invalid`.
- `PATCH /camera-templates/{id}` `{name?, description?, asks?}`: `asks` replaces the whole list. A
  built-in template: 403 `camera_template.builtin`. `DELETE /camera-templates/{id}` (204): same
  403 for a built-in one. Streams made from a template keep their asks.
- `POST /camera-templates/{id}/apply` (201): use a template. Either `{uri, name, asks?, if_updated_at?}` makes a new
  stream (kind from the link: `rtsp` for rtsp:// and rtsps://, `http` for http(s)://, YouTube Live
  and webcam pages included; the same link checks and URL policy as `POST /streams`; **not
  started**), or `{stream_id, asks?}` adds the asks to that stream, skipping any whose wording (case,
  spacing and a closing question mark aside) it already asks. `asks` picks which to use:
  `[{index, alert?}]`, default all; a suggested alert rule is kept only for an ask listed with
  `alert: true`. `name` is stored as typed (1 to 200 characters, as `POST /streams`); the stream is made by the same
  code as `POST /streams`. `if_updated_at` is the template's `updated_at` as the caller saw it: if the template was
  changed since, nothing is made (409 `resource.conflict`); a built-in template has none and is not checked.
  Answer: `{stream, created_stream, added: [ask], skipped: [question]}`.
  All in one transaction: a refused link, a name in use (409 `resource.conflict`), the stream
  limit (409 `limit.streams`) or too many asks for the stream (409 `limit.asks`, naming how many
  it has and how many the template adds) leaves nothing behind.

Reading needs a read token; making, changing, deleting and applying need a write token (or a
session). Creating, changing and deleting a template are written to the audit log
(`camera_template.create`, `.update`, `.delete`).

## Webcams

The webcam list (docs/webcams.md): the shipped list `demos/webcams.json` plus this install's own
lists in `<data dir>/webcams.d/*.json`. Pointers to feeds, not footage.

- `GET /webcams`, `GET /webcams/{id}`: `{id, title, place, category, shows, link,
  link_kind: direct|resolved, source_page, owner, terms: {statement, url, gist, note} | null,
  terms_status: permits|unclear|restricts, checked_on, asks: [{question, spec}], caveat,
  timezone, source: shipped|local, note}`. Paste `link` as the `uri` of an `http` stream
  (`POST /streams`); `asks` are compiled with the heuristic compiler. `terms_status` says what
  the owner's terms say about watching it this way (`permits`: stated; `unclear`: no statement
  found or it does not cover this use; `restricts`: the terms limit automated access, software use,
  embedding, redistribution or commercial use). `terms.statement` quotes the owner's (or, for
  YouTube feeds with no owner terms found, the platform's) sentence as written, `terms.note` says
  what to know (e.g. personal use only), `terms.gist` is an English gist of a quote in another
  language. The list grants no right to use a feed: the owner's terms apply. `source: local` marks an entry added on
  this install (the UI says "added on this install"); `note` says when it replaced a shipped
  entry of the same id. Unknown id: 404 `webcam.not_found`. No list on the server (or an
  invalid one): `[]`.
- `GET /webcams/problems`: what is wrong in the install's own lists, one item per bad file or
  entry: `[{file, entry, id, error}]` (`entry` is the zero-based position in the file, null for
  the whole file). The good entries are listed by `GET /webcams` anyway. Local files are read
  again when they change; no restart.

## Model providers

Settings > Models ([providers.md](providers.md)): where each role's model is. `role` is `fast`,
`deep`, `embed`, `fast_hd` or `perception`. Reading is open to every credential; the other three
calls are a browser session's only (a token of either scope: 403, see Conventions).

| Route | Body | Answer |
|---|---|---|
| `GET /providers` | none; any session or token | `{providers: [{role, required, source: saved\|environment\|none, configured, url, has_key, model, reported_model, state, detail, environment_url}]}`, one per role; the url has no user, query or fragment; a key is never returned |
| `PUT /providers/{role}` | `{url, key?, model?}`; session only. `url: null` switches an optional role off (the fast model cannot be). `key` omitted keeps the saved key for the same address; `""` removes it. | 200 the role as above plus `address_warning` (a host name that did not resolve: saved anyway). 422 `url.rejected` for an address the policy refuses (a link-local or metadata address, also one a name points at; credentials, a query or a fragment in the address); 422 `request.invalid` for a bad model name or key, and for an `embed` server whose vectors are not the size `OPENSPAN03_EMBED_DIM` pins. Applied at once, without a restart |
| `DELETE /providers/{role}` | none; session only | 200 the role again, back to what the environment names |
| `POST /providers/{role}/test` | `{url?, key?, model?}`; session only. Nothing sent: the provider in force | 200 `{ok, code, advice, server_kind, models, model_used, readout_route, embed_dim, detectors, heatmaps, checks: [{id, status, text}], embedder_change}`: a failure is `ok: false` with a `code` (`unreachable`, `key_needed`, `embed_size_pinned`, ...) and one sentence of `advice`, never an HTTP error. 422 `url.rejected` for a refused address; at most two tests run at once |

## Memory

`GET /memory/search?q=&stream_id=&since=&until=&level=&limit=10&cursor=` (`stream_id` and `level`
repeat; levels 0 note, 1 ten-minute, 2 hourly, 3 daily): notes ranked by full text, text
vectors and keyframe images, fused (docs/memory.md). `limit` is the page size (at most 50). When
more hits follow, the answer has `next_cursor`: pass it as `cursor` with the same query and
filters for the next page (best first across pages; no hit twice). The cursor is the sort key of
the last hit, so it does not break when notes are added, and paging looks at the best 100
candidates of each source (a few hundred hits at most). Every search now fuses that deeper pool
(it was 20 per source), so the first page can differ slightly from before.

```json
{"query": "red van loading dock", "items": [{"note": {"id": "01a2...", "stream_id": "01a2...",
  "run_id": "01a2...", "level": 0, "text": "The red van leaves the loading dock.", "entities": [],
  "start_ms": 0, "end_ms": 0, "wall_start": "2026-01-01T08:01:00Z", "wall_end": "2026-01-01T08:01:00Z",
  "keyframe_url": null, "trigger": null, "sources": 0, "created_at": "2026-01-01T08:01:00Z"},
  "score": 0.033, "ranks": {"text": 1, "vector": 1}, "evidence": true,
  "text_coverage": 0.75, "vector_distance": 0.21, "image_distance": null}],
 "method": "semantic", "note": null, "skipped": [], "next_cursor": null}
```

`method` says what answered. `semantic`: the notes' text vectors took part (a hit's `ranks` has
`vector`). `text`: they did not, so the answer matches the query's words and not their meaning;
`note` is then a plain sentence saying why (for example "Matching on words only: the embedding
service is not answering, so notes are not matched by meaning."), and `skipped` lists each
missing source as `{source: "vector"|"image", code: "not_configured"|"unavailable"|"timeout"|"failed",
detail}`. `image` (keyframe pictures, the perception service) may be skipped in a `semantic` answer;
it is listed in `skipped` and says nothing in `note`. Older answers had none of the three fields: a
client that ignores them keeps working, and a missing `method` means `semantic`. Notes that were written
while the embedding service was away have no vector yet; `GET /system/status` counts them
(`memory_vectors.waiting`) while a background job embeds them (docs/memory.md).

`POST /memory/ask` `{question, stream_ids?, since?, until?, levels?}`: an answer bound to
the evidence, streamed as **server-sent events** (`text/event-stream`, read it with
`fetch`; `EventSource` cannot POST). Nothing in memory answers it: 404
`memory.no_evidence` before anything streams.

```
event: citations
data: {"mode": "model", "citations": [{"n": 1, "note_id": "01a2...", "stream_id": "01a2...", "run_id": "01a2...", "level": 0, "wall_start": "...", "wall_end": "...", "start_ms": 0, "end_ms": 0, "keyframe_url": "/api/v1/frames/....jpg", "text": "A red van parks at the loading dock.", "keyframe_sent": true}]}

event: chunk
data: {"text": "The red van left "}

event: chunk
data: {"text": "at 08:01 [2]."}

event: done
data: {"chars": 30}
```

`mode` is `extractive` when no deep model is configured (the chunks quote the evidence).
A deep model that fails mid-answer ends the text with a note and still sends `done`.

## WebSocket `/ws/runs/{run_id}`

Auth as for HTTP (the session cookie and the app's origin, or a bearer token). The
credential is watched while the socket is open: logout, a new sign-in that replaces the
session, or deleting the token closes it at once with 4401; expiry within 30 s. Close
codes: 4401 not signed in or the credential ended (do not retry; sign in again), 4403
another origin, 4404 unknown run, 4400 bad query, 4429 too slow (reconnect with
`since_ms`), 1011 server error.
The server sends WebSocket pings (every 20 s); the JSON messages are `status`, `beat` and, only with
`?snapshot=1`, one `snapshot`:

1. `status`, first and on every change of the stream's state:

```json
{"type": "status", "stream_id": "01a258e2...", "run_id": "01a258e2...", "mode": "batch",
 "state": "idle", "reason": "waiting for an enabled ask", "stats": {}, "demand_hz": 0.0,
 "effective_hz": 0.0, "answers_hz": 0.0, "capacity_hz": null, "dropped_rows": 0, "head_ms": 0,
 "source_kind": "file", "followable": false, "reason_code": "waiting_for_ask",
 "detail": "Waiting for an enabled ask.", "raw": null, "notes": [],
 "image_detail": "standard", "image_detail_in_effect": "standard"}
```

The fields from `source_kind` on are the same as on `GET /streams/{id}/status`.

2. `beat`, one per processed frame, `t_ms` strictly increasing (plan 2.10):

```json
{"type": "beat", "t_ms": 2600, "effective_hz": 14.2,
 "asks": [{"ask_id": "01a258e2...", "answer": "yes", "confidence": 0.95, "state": "on", "carried": true,
           "probs": {"yes": 0.95, "no": 0.05, "abstain": 0.0}}],
 "loc": [],
 "events": [{"id": "7f69aafb...", "ask_id": "01a258e2...", "kind": "state_change", "to": "on", "t_ms": 2000}]}
```

`loc` items are `{ask_id, w, h, grid, boxes}` once localization runs. Count asks use the
option keys `0`..`10`, `11_plus`, `abstain`; window asks send `state: "waiting"` until
their window is full.

`?snapshot=1` (optional; `0`, `false` or no parameter: off): one `snapshot` message right after the
first `status`, before any stored or live beat, so a client knows every ask's current answer
without reading the beats first:

```json
{"type": "snapshot", "run_id": "01a2...", "server_time": "2026-12-10T12:00:03Z",
 "answers": [{"ask_id": "01a2...", "value": "yes", "state": "on", "answer": "yes", "confidence": 0.93,
              "status": "current", "age_ms": 600, "...": "..."}]}
```

`answers` has the objects of `GET /streams/{id}/answers` (archived asks left out). Any other value
of `snapshot` closes the socket with 4400. Without it the messages are exactly what they were.

A client never sees the same `t_ms` twice, nor a smaller one, on one connection. A run that is
stopped and resumed with changed asks while it processes its last frame publishes that frame's
beat a second time (at the same `t_ms`); the connection keeps the first and drops the second, and
the changed ask shows from the next beat on (or in a new `snapshot` after reconnecting). Events
are in `GET /runs/{id}/events` either way.

Each ask in a beat also has `value`: its `state` in one vocabulary (below).

`?since_ms=N` first sends the stored beats with `t_ms > N` (rebuilt from the decision
rows, `effective_hz` 0), then the live ones, with no gap and no duplicate. Without it the
socket starts live. The socket stays open when a run stops (the final status says why;
a run restarted with changed asks continues on it). Each connection has a small outbox:
a beat not yet sent is replaced by the next one (latest wins) and hands its events on,
so events are never dropped; a client that falls further behind is closed with 4429.

### Retention

`retention_days` on `PATCH /streams/{id}` and `PATCH /streams/{id}/monitor` (absent: unchanged;
`null`: keep everything; 1 to 36500) is how many days of history the stream keeps: decisions,
events with their pictures, boxes and heatmaps, kept frames and scene notes older than that are
removed, also while the run is live ([operations.md](operations.md#retention)). Events still going
on and the newest standing change of each ask and state are kept, and never less than N days counted
back from the stream's own newest data. Unacknowledged alerts are kept 30 more days (with their
event and picture; `OPENSPAN03_RETENTION_UNACKED_EXTRA_DAYS`, in the status as
`storage.retention.unacked_extra_days`), then removed; an acknowledged alert follows N.

The API has no confirmation dialog (the app asks for a second step; an API client does not get
one; the MCP tools cannot change the setting). Instead a save that would remove existing history (a smaller number, or a number where it
was `null`) starts a **cooling-off**: the stream (and its monitor) then carry
`retention_hold_until` (when removal by the new setting starts; `OPENSPAN03_RETENTION_HOLD_HOURS`,
24 h, after the save; with `0` there is no wait) and `retention_held_days` (the setting removal keeps using until then; `null`:
retention removes nothing of the stream). Until `retention_hold_until` removal uses `retention_held_days` in every term
(also counted back from the stream's newest data), and the new setting is only counted and logged.
Changing the value back to `retention_held_days` or more, or to `null`, before then cancels it
(both fields go back to `null`); a smaller value than the current one starts it again; a larger one
that is still under `retention_held_days` keeps its end. Raising or clearing a
setting needs no cooling-off. The same value again, or a PATCH without `retention_days`, changes
nothing. A `retention_hold_until` in the past means the cooling-off is over.

## Monitors

A monitor is a camera stream (`rtsp`, `http`) that runs by itself (docs/operations.md).

- `GET /monitors`: every camera stream with its monitor, by name.
- `GET /streams/{id}/monitor`; `PATCH /streams/{id}/monitor` `{enabled?, schedule?,
  cadence_preset?, retention_days?, frame_max_side?}` applies at once (on: starts inside the schedule;
  off: stops the stream, also a run started by hand while the monitor was off); `frame_max_side` (the picture size, as on the stream) applies from the
  stream's next start. `MonitorOut` carries `frame_max_side` and `frame_side_in_effect`. Other kinds: 422 `stream.kind_unsupported`.

```json
{"stream_id": "01a2...", "name": "Gate", "kind": "rtsp", "enabled": true,
 "schedule": {"mode": "windows", "timezone": "Europe/Berlin",
              "windows": [{"days": ["mon", "tue", "wed", "thu", "fri"], "start": "07:00", "end": "19:00"}]},
 "cadence_preset": "balanced", "cadence_preset_applied": false,
 "cadence_preset_note": "The preset is stored but the engine does not apply it: each ask runs at its own cadence_hz.",
 "retention_days": 30,
 "health": {"state": "degraded", "reason": "unreachable",
            "detail": "The camera cannot be reached.",
            "raw": "[tcp @ 0x...] Connection to tcp://cam.example:554 failed: Connection refused",
            "notes": [{"code": "perception_not_configured", "text": "The perception service is not configured: no heatmaps or boxes."}],
            "in_schedule": true, "next_change": "2026-12-09T18:00:00Z", "run_id": "01a2...",
            "last_frame_age_s": 12.4, "reconnects": 0, "source_outages": 1, "restarts": 1,
            "effective_hz": 0.0, "demand_hz": 2.0, "retry_in_s": null}}
```

`health.reason` is a short stable code (null when there is no cause): from the camera
`auth_failed`, `unreachable`, `stalled`, `bad_stream`, `ended`, `blocked`, `ffmpeg_missing`; from a
page link the codes in docs/sources.md (`feed_ended`, `resolver_missing`, ...); from the
engine `fast_endpoint_down`, `database_down`, `fast_endpoint_slow`, `fast_endpoint_refused`, `<stage>_restarting` (`prepare_restarting`, `beat_restarting`, `source_restarting`; it clears once the restarted stage has run 10 s and handled work, the restart count stays in the run's stats), `deep_endpoint_slow`, `disk_full`, `reduced`, `failed`, `stopped`; from
the monitor `outside_schedule`, `stopped_by_user`, `no_asks`, `restarting`, `starting`.
`health.detail` is one sentence for people, `health.raw` the scrubbed, trimmed (500 characters)
text of the underlying error for a "Details" disclosure, and `health.notes` lists endpoint facts
that are not the cause (same codes as the stream status). The earlier free-text `reason` is
now `detail`.

`cadence_preset_applied` is `false` and `cadence_preset_note` says why: the preset is stored
but the engine does not apply it (see docs/operations.md). The same two fields are on
`GET /streams/{id}`.

`health.state`: `off`, `scheduled` (outside its windows), `waiting` (starting, backing
off after a failure, or no enabled asks; `reason` says which), `stopped` (by the user,
until the next window or until switched on again), or the stream's state (`starting`,
`running`, `degraded`, `paused`, ...). `schedule.mode` `always` has no windows; a window's
`end` at or before its `start` ends the next day.

## Webhooks and dead letters

- `GET /webhooks`, `GET /webhooks/{id}`: `{id, name, url, events, enabled, created_at,
  breaker}`; `url` without user, password, query or fragment; never the secret.
- `POST /webhooks` `{name, url, events?: ["alert"], enabled?}`: 201 with `secret`, shown
  only here. The URL passes the webhook URL policy (422 otherwise).
- `PATCH /webhooks/{id}` `{name?, url?, events?, enabled?, rotate_secret?}`: with
  `rotate_secret` the response has the new `secret`. `DELETE /webhooks/{id}`: 204.
- `POST /webhooks/{id}/test`: one signed `test` request now:
  `{ok, status, error, latency_ms, permanent}`.
- Delivery is **at least once**: a database failure between a delivery and its bookkeeping sends
  it again after the 60 s lease. Every request carries the header `X-OpenSpan03-Delivery` (the outbox
  item's id, the same on every retry and re-send): a receiver de-duplicates on it ([alerts.md](alerts.md)).
- `GET /webhooks/{id}/deliveries?status=&limit=50&cursor=`: the delivery log, newest first.
- `GET /dead-letters?webhook_id=&limit=&cursor=`: `failed` deliveries of every webhook.
- `POST /dead-letters/{id}/requeue` (409 if not failed); `POST /webhooks/{id}/requeue-failed`:
  `{requeued: n}`.

```json
{"items": [{"id": "01a2...", "webhook_id": "01a2...", "status": "failed", "attempts": 8,
  "next_attempt_at": "...", "last_error": "HTTP 503", "created_at": "...", "delivered_at": null,
  "event": "alert", "alert_id": "7f69...", "payload": {"type": "alert", "...": "..."}}],
 "next_cursor": null}
```

Signatures, retries and the payload: docs/alerts.md.

## Events feed

`GET /events?stream_id=&kind=&ask_id=&acknowledged=&since=&until=&limit=50&cursor=`
(`stream_id` and `kind` repeat): events of every stream, newest first by `at` (the run's
start plus the event's media time: wall clock for live runs), keyset paged. `since` and
`until` need a time zone. Alerts are `kind=alert`; the other kind is `state_change` (an answer changed).

```json
{"items": [{"id": "7f69...", "run_id": "01a2...", "ask_id": "01a2...", "kind": "alert",
  "from_state": null, "to_state": "yes", "start_ms": 81200, "end_ms": null, "confirmed": null,
  "frame_id": "a93d...", "frame_url": "/api/v1/frames/a93d....jpg", "acknowledged": false,
  "stream_id": "01a2...", "stream_name": "Gate", "question": "Is the gate open?",
  "at": "2026-12-09T08:01:21Z"}], "next_cursor": "WyIyMDI2..."}
```

`POST /events/{id}/ack`: marks it seen; returns the event. On a stream with a history setting an
acknowledged alert goes after N days, an unacknowledged one after N + 30 ([Retention](#retention)). An acknowledgement is permanent: the
run rewrites a state-change event when it sets the end time or the confirmation, and neither
that nor a replayed write clears `acknowledged` (both stores keep it; contract test).

### How the feed is ordered and what a page costs

`limit` is 1 to 200 (default 50; 422 outside), the cursor is the `(at, id)` of the last item,
and a page is `(at, id) < cursor` ordered `at DESC, id DESC`: events that tie on `at` (the same
run start and media time, in one run or several) keep a fixed order, and a walk of any page
size sees each event once (contract test on both stores; a 200 000-event walk on PostgreSQL in
`tests/integration/test_events_feed_scale.py`).

`at` is computed (`runs.started_at + start_ms`), so no index serves the order. Measured on
PostgreSQL with 200 000 events in 2 000 runs of 20 streams (warm cache, one page of 51 rows,
`EXPLAIN (ANALYZE, BUFFERS)`):

| Page | Time | Plan |
|---|---|---|
| newest, no filter | 44 ms | parallel seq scan of `events`, hash join `runs`, top-N heapsort; 2 351 buffers |
| newest, one stream | 14 ms | `runs` by `stream_id` index, but still a seq scan of `events` (2 307 buffers) |
| deep page, cursor in the past | 17 ms | `runs` pruned by `started_at <= cursor`, seq scan of `events` |
| one-day window | 21 ms | `runs` pruned by `started_at < until`, seq scan of `events` |
| unacknowledged alerts | 22 ms | seq scan, filters applied while scanning |

So every page reads the whole `events` table: the cost is proportional to the number of events
(40 ms at 200 000) and does not depend on the page. The existing indexes (`events(run_id,
start_ms)`, `runs(stream_id, started_at)`) cannot serve an order over a value computed from two
tables. A later migration should add (not done here; there is no migration in this change):

```sql
ALTER TABLE events ADD COLUMN at timestamptz;          -- runs.started_at + start_ms, set on write
ALTER TABLE events ADD COLUMN stream_id text REFERENCES streams (id) ON DELETE CASCADE;
UPDATE events e SET at = r.started_at + e.start_ms * interval '1 millisecond',
                    stream_id = r.stream_id FROM runs r WHERE r.id = e.run_id;
ALTER TABLE events ALTER COLUMN at SET NOT NULL, ALTER COLUMN stream_id SET NOT NULL;
CREATE INDEX ix_events_at_id ON events (at DESC, id DESC);
CREATE INDEX ix_events_stream_at_id ON events (stream_id, at DESC, id DESC);
```

With them the feed is an index range scan that stops after `limit + 1` rows, with or without
a stream filter. The same migration should add `events.acknowledged_at timestamptz NULL` if
the app should show when an event was acknowledged (today only the flag exists).

## One vocabulary for states

What an ask says appeared in three dialects: the debounced **state** of a yes/no ask is `on` /
`off` / `unknown`, a **reading** (answer) is an option key such as `yes` / `no`, and an alert names
the option key that raises it. The old fields keep their values. Where they differ there is a
`value` beside them, the same word for every kind of ask:

| Ask kind | stored `state` (decisions, beats, events) | reading `answer` | `value` |
|---|---|---|---|
| yes/no | `on`, `off`, `unknown` (`unknown`: no reading with information for a while, or none yet) | `yes`, `no`, or null when the beat abstained | `yes`, `no`, null (`unknown`) |
| count | the count as text: `"0"` to `"10"`, `"11_plus"` | the same keys, null when abstained | the same text |
| choice | the option key | the option key, null when abstained | the option key |
| window (`window_s`) | as its kind, but `waiting` until the window is full | | `waiting` |

| Where | Fields | Notes |
|---|---|---|
| `GET /streams/{id}/answers`, the `asks` of `GET /streams?include=asks`, the WebSocket `snapshot` | `value`, `state`, `answer` | `value` is from `state` |
| `GET /runs/{id}/decisions/rows` | `value`, `state`, `answer` | `value` is from the row's `state` |
| WebSocket `beat` | `value`, `state`, `answer` per ask | |
| `GET /runs/{id}/events`, `GET /events` | `from_value`, `to_value`, `from_state`, `to_state` | for a state change `to_state` is `on`/`off`; for an `alert` event it is the rule's option key (`yes`), which is already a value |
| alert rule `spec.alert.on` | an option key (`yes`, `3`, ...) | a value, not a state: `yes`, never `on` |
| webhook body | `state` is the alert rule's `on` (`yes`) | a value; no change |

`null` as a `value` means "not known": `unknown` state, or no reading yet. A reading that abstained
(`answer` null) is not a state: the debounced state, and with it `value`, stays what the earlier
readings made it; `no_clear_reading` on `/answers` marks the case. Use `value` in new code; the old
fields are not going away.

## System status: perception

`GET /system/status` has `perception`: what the optional perception service reports about itself
([perception.md](perception.md#seeing-it-in-the-app)). It is read from the same periodic probe as
`endpoints`: a request for the status asks the service for nothing, and the service's `/health`
loads no model. Everything from the service is treated as untrusted: types are checked, strings
are cut (200 characters for a problem), lists are capped (8 models, 8 problems, 16
capabilities), and file paths and addresses in its words become `<path>` and `<address>`. A model
is shown by name and revision, never by directory.

```json
{"configured": true, "state": "ready", "reported": true, "stale": false, "age_s": 3.2,
 "status": "idle-unloaded", "version": null, "runtime": "PyTorch 2.99.0+test",
 "idle_unload_seconds": 300.0, "gpu_memory_mb": 32.0, "queue": 0,
 "models": [
   {"id": "tips", "role": "heatmaps", "name": "google/tipsv2-b14", "revision": "ed1e4dc6b74b...",
    "state": "not_loaded", "device": "cuda (Test GPU 9000)", "dtype": "bfloat16", "default": false},
   {"id": "owlv2", "role": "boxes", "name": "google/owlv2-base-patch16-ensemble",
    "revision": "cfd3195ba4ea...", "state": "not_loaded", "default": true, "licence": "Apache-2.0 (weights and code)"},
   {"id": "sam3", "role": "masks", "name": "facebook/sam3", "state": "not_loaded", "default": false}],
 "problems": [], "capabilities": ["heatmap", "zoom", "detect", "detector:owlv2", "detector:sam3"],
 "not_installed": ["yoloe"]}
```

- `configured: false`: no perception address; everything else is empty. The app works without it.
- `state` is the endpoint's (`ready`, `warming`, `down`, `unknown`), with the same busy-versus-down
  rule as the other endpoints. When it is `down`, `models` and the rest stay as last read, with
  `stale: true` and `age_s` counting from that reading; before any reading `age_s` is null.
- `reported: false`: the service answered with its status word only (it gives the details to its
  key, and an older service has fewer fields). Fields it does not send are null or empty: the
  panel says "not reported" and nothing is guessed. `version` is null because the service does not
  report a version today.
- `models[].state`: `loaded`, `not_loaded` (it loads on the first request that needs it),
  `loading`, `failed` or `unknown`. `role`: `heatmaps`, `boxes` or `masks` (boxes, counts and
  masks). `default`: the detector asks use unless they pick another. `revision` is the whole
  value; the app shows its first 12 characters.
- The perception row of `endpoints` says `Not loaded (loads when a stream needs it)` in `detail`
  while the models are unloaded, in the same words as the panel.

## System status: capacity

`GET /system/status` lists the inference `endpoints` (the header's status reads these)
and, apart from them, `high_detail`: the optional High detail server, `{configured,
state, reachable, sleeping, model, image_tokens, detail}`. Not configured, or asleep (the
server unloads its model when idle), is normal and not a problem; `reachable: false` with
`configured: true` is. `image_tokens` is null unless the server reports its count (the
pinned llama.cpp does not). It never changes `/readyz` and is never a row of `endpoints`.
The status also has `frame_size`: `{default, limit, steps}`, the install's picture size default
(`OPENSPAN03_FRAME_MAX_SIDE`), its cap (`OPENSPAN03_FRAME_MAX_SIDE_LIMIT`) and the sizes a stream may
choose.

`GET /system/status` has `capacity`: what the running streams ask of the fast endpoint
against what it measurably answers, and each stream's share. Streams on the High detail
server are counted in the `fast_hd` row, which has its own measured rate and demand; the
top-level `demand_hz`, `capacity_hz` and the `fast` row are the standard server's.

```json
{"capacity": {"demand_hz": 9.0, "capacity_hz": 6.6, "overloaded": true,
  "endpoints": [{"name": "fast", "capacity_hz": 6.6, "demand_hz": 9.0}],
  "streams": [{"stream_id": "01a2...", "name": "cam 0", "state": "running", "demand_hz": 3.0,
               "answers_hz": 2.2, "effective_hz": 1.1, "limited_by": "model", "source_hz": 5.0,
               "carried_hz": 0.0, "overloaded": true, "share": 0.334}]}}
```

**`capacity_hz` is not a ceiling.** It is the readings per second the endpoint delivered over
the last 10 s: what it did, not what it could do. A slow source, a cadence limit or a still
picture lowers it too, so `demand_hz > capacity_hz` does not mean overload (the first
version of this status, and clients that copied the comparison, called such streams
overloaded). Use `overloaded` (system and per stream) and `limited_by` (per stream, also in
`GET /streams/{id}/status`):

| `limited_by` | meaning | what to do |
| --- | --- | --- |
| `model` | the model was busy for most of the last 10 s (this stream's requests were out at least half the time, waiting in the shared queue included) and due asks waited for it: a beat failed or was replaced, or an ask fell due on a frame that was replaced while a request was out (the only overload; `overloaded: true`). A model that idles between beats is never `model`, and neither is a frame replaced with no ask due on it (`dropped_beats` counts those frames; it is not a loss count) | fewer asks or streams, lower cadence, a faster model |
| `source` | the source delivers fewer frames a second (`source_hz`) than the fastest ask needs | nothing in Open-Span-03; the camera or link is slow |
| `cadence` | the stream gets the readings its asks ask for (`answers_hz` is about `demand_hz`) | raise a cadence if you want more |
| `scene` | fewer fresh readings than asked because the picture did not change, and the last readings were carried (up to 2 s, `carried_hz`) instead of asking the model again; the model idles in between on purpose | nothing: a still picture needs no new reading |
| `none` | not a live run, under 5 s old, or no shortfall is explained | |

**Pacing of a live stream.** A live source is read at 5 frames a second at most; each ask has
its own cadence (0.2 to 5 a second) and is due on the beats that cadence makes. A beat that
has asks due goes to the model once (one image, every due ask) and one beat is out per stream
at a time; frames that arrive meanwhile replace each other (latest wins), and an ask that fell
due on a replaced frame is asked on the next one. Nothing is paced from the measured rate:
`capacity_hz` is only displayed. On an unchanged picture a due ask is not sent again while its
last reading is younger than 2 s (`max_carry_s`), so a still scene is read about once every 2 s
per ask however high the cadence, and the model idles between those beats. The change gate
compares every frame with the last one the model saw: when the picture changes, each ask is
read at its next due beat (within one period of its cadence), not after the 2 s. With a 1 and
a 0.5 a second ask this makes 0.5 model beats a second on a still picture and about 1 on a
moving one; five asks a second on a 5 frames a second camera keep the model busy.

The order of the test is model, source, cadence, scene. `beats_per_second` (`effective_hz`)
counts only beats that went to the model, so on a still picture it is lower than the frame
rate even though every frame was seen. The heatmap/detector call for an ask that locates a
target and the deep confirmation of a change run beside the beat and never lower any of
these rates. Older servers have none of these fields: do not compute an overload from
`demand_hz` and `capacity_hz`.

`GET /system/status` has `egress`: what the two egress proxies of ffmpeg's HTTP(S) connections
(`cameras`, and `pages` for addresses a page link was resolved to) did since the app started:
`connections`, `refused`, `refused_by_policy` (the URL policy said no: a redirect or a playlist
entry on a refused address), `last_refusal` and `last_refused_host`. A camera stopped by such a
refusal shows reason `blocked` on its stream, not `unreachable`.

`GET /system/status` also has two blocks for the data disk and the memory index (both null
when the app has no disk frame store or no memory service, as in some tests):

```json
{"storage": {"level": "ok", "path": "/data/frames", "total_bytes": 500000000000, "free_bytes": 120000000000,
  "free_percent": 24.0, "warn_free_percent": 10.0, "low_water_percent": 5.0, "high_water_percent": 8.0,
  "writes_failing": false, "frames_skipped": 0,
  "emergency": {"enabled": true, "last_resort": false, "passes": 0, "frames_deleted": 0, "bytes_freed": 0,
                "last_resort_frames": 0, "last_at": null, "last_result": null},
  "age": {"passes": 1, "runs": 0, "frames_deleted": 0, "bytes_freed": 0, "last_at": "2026-12-10T08:00:05Z"},
  "usage": {"as_of": "2026-12-10T08:00:00Z", "took_s": 1.4, "frames_bytes": 21400000000,
            "unattributed_frames_bytes": 0, "database_bytes": 19800000000,
            "streams": [{"stream_id": "s-gate", "name": "Gate", "retention_days": null,
                         "frames_bytes": 15900000000, "frame_files": 530000, "database_bytes": 15200000000,
                         "total_bytes": 31100000000, "per_day_bytes": 410000000, "measured_hours": 24.0,
                         "oldest_at": "2026-09-14T06:12:00Z"}]},
  "retention": {"passes": 96, "dry_run": false, "grace_until": null,
                "removed": {"events": 61000, "localizations": 690000, "frames": 48000, "files": 48000},
                "would_remove": {}, "backlog": false, "last_at": "2026-12-10T07:55:00Z",
                "last": ["stream s-yard: removed 5200 events, 41000 localizations older than 2026-11-10T07:55:00+00:00"]}},
 "memory_vectors": {"state": "idle", "embedder": "qwen3-embedding#1024", "waiting": 0,
  "waiting_after_model_change": 0, "embedded": 12, "last_error": null, "last_at": "2026-12-10T07:58:01Z"}}
```

`storage.note` is null or `{code, text, since}`: `disk_full_other_data` (Open-Span-03's frames are too few to
reach the high-water mark, something else fills the disk: nothing is deleted) or `disk_recent_floor` (the keep-recent
floor stops the pass short of its target); `warn_free_bytes`, `low_water_bytes`, `high_water_bytes` are the effective
marks, `keep_recent_hours` and `delete_anyway` the settings. `storage.level`: `ok`; `low` (free space under `warn_free_percent`, the time to act is before
the disk is full); `full` (frames are being skipped: every running stream then carries the note
`disk_full`); `unknown` before the first reading. The frame retention passes (by age, and the
emergency pass) are explained in [operations.md](operations.md#disk-space).
`storage.usage` is the disk use per stream ([operations.md](operations.md#disk-use-per-stream)): worked out
in the background a minute after the start and then every 30 minutes (`OPENSPAN03_STORAGE_USAGE_INTERVAL_S`), so the figures are as of `as_of`
(null before the first refresh); `database_bytes` per stream is an estimate (rows times the table's
average row size); `per_day_bytes` is what the stream added over the last 24 hours (from an hour of
history on, scaled to a day; null before); streams are listed largest first, at most 1000.
`storage.retention` is what retention ([operations.md](operations.md#retention)) did since the app
started: while `dry_run` is true (until `grace_until` after an upgrade, or with
`OPENSPAN03_RETENTION_DRY_RUN`) retention removes nothing, decisions included, and only counts what it would
remove (`would_remove`); `failures` counts what failed in the last finished pass: streams whose
retention failed (the other streams went on) and month partition drops that failed (the pass went on
and removed those decisions row by row); 0 after a clean pass. It is published when a pass ends, so
while a pass runs it shows the previous pass. `plan_failure` is set (the error) when the last finished
pass could not work out its cutoffs at all: then no stream's retention ran and retention removed
nothing (`failures` does not count it); null when the plan ran. `last_failure` names the newest failure
since the start and `last_failure_at` says when. `storage.age.last_failure` (with `last_failure_at`)
is the error of the hourly frame age pass when its last pass failed (null after a clean one).
`unacked_extra_days` is how many days unacknowledged alerts are kept past a stream's setting;
`unacked_grace_until` is set during the first day of that rule on the database (such alerts are
then only counted: `unacked_would_remove`, which reads low while a pass runs and stays 0 when 1.2.0's
upgrade grace runs at the same time, the alerts then being counted in `would_remove.events`), null
after and never set when `OPENSPAN03_RETENTION_GRACE_HOURS` is 0.
`dry_run_setting` is true when that is the dry-run setting (it has no end);
`paused_until` is set while removal pauses after the clock jumped forward; `cooling_off_hours` is how
long a lowered setting only counts (`OPENSPAN03_RETENTION_HOLD_HOURS`, [Retention](#retention)); `backlog` is true while passes stop at
their limits. Each entry of `storage.usage.streams` carries the stream's `retention_days` and
`retention_hold_until` as they are now (not as of the refresh). `memory_vectors.state`:
`idle`, `working`, `waiting_for_embedder` (the embedding service is away; `waiting` still counts
the notes written meanwhile), `backing_off` (the last batch failed, `last_error` says why), `blocked` (a setting of the
embedding server needs changing: its model identity is refused; `last_error` says what to set,
and the backfill only checks again every 30 s) or `off`. `memory_vectors.reason` is a code
while it is not working: `embedder_unavailable`, `embedder_error`, `database_error`,
`unexpected_error` or `embedder_identity_refused`; null otherwise. `waiting` is null until it is first known; `waiting_after_model_change` is the part of
`waiting` that has vectors of an earlier embedding model.

## WebSocket `/ws/push/{stream_id}`

The browser sends webcam or screen frames into a `push` stream: one binary message per
frame, one JPEG each (limits in docs/sources.md). Auth and origin as for `/ws/runs`.
The server sends JSON:

1. `{"type": "ready", "stream_id": "...", "watching": false, "limits": {"max_bytes":
   2097152, "max_fps": 10.0, "burst": 5, "max_width": 3840, "max_height": 2160,
   "idle_timeout_s": 30.0}}` first. `watching` false: start the stream first (frames
   are refused `not_watching` until then).
2. Per frame, in order of checking: `{"type": "ack", "seq": 3}` or `{"type":
   "rejected", "seq": 4, "reason": "too_fast", "detail": "more than 10 frames per
   second"}`. `seq` counts binary messages on this connection from 0. Reasons:
   `not_watching`, `closed`, `too_large`, `too_fast`, `not_jpeg`, `bad_dimensions`,
   `superseded` (a newer frame arrived while it waited; latest wins), `not_binary`
   (a text message; `seq` null).
3. The stream's `status` messages (as on `/ws/runs`).

Close codes: 4401, 4403 as `/ws/runs`; 4404 unknown stream; 4400 not a push stream;
4409 another producer is connected to this stream (one per stream); 4408 nothing sent
for `OPENSPAN03_PUSH_WS_IDLE_S` (60 s); 4429 the client does not read its acks; 1011.

## WebSocket `/ws/preview/{run_id}`

The frames the model analyses, for the live stage. For each beat of the run the server
sends that beat's frame (the 448 px JPEG the model saw) as one binary message:

| Bytes | Content |
|---|---|
| 0-3 | `OSPF` |
| 4-11 | `t_ms`, unsigned 64-bit big-endian: the beat's media time (equals the `t_ms` of the beat on `/ws/runs`) |
| 12-19 | `wall_ms`, unsigned 64-bit big-endian: Unix ms when the frame entered analysis (latency badge: now minus this) |
| 20- | JPEG |

```js
const v = new DataView(buf); const tMs = Number(v.getBigUint64(4)); const wallMs = Number(v.getBigUint64(12));
const jpeg = new Blob([buf.slice(20)], {type: "image/jpeg"});
```

Latest wins per connection: a frame not yet sent is replaced by the next, so a slow
client sees fewer frames, never old ones. A frame is sent when its beat is published, so
preview and answers stay together. Close codes as `/ws/runs` (4401 also on logout, 4404,
4429, 1011). The server keeps the last 32 frames (`OPENSPAN03_PREVIEW_FRAMES`) of a run only
while a preview socket watches it.
