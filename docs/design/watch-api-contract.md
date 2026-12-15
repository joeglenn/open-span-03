# Watch view: API contract

The Watch view and the Library are built against a typed client interface,
`frontend/src/features/watch/api/WatchApi.ts`, served by the HTTP implementation
(`api/httpWatchApi.ts`) on the routes below. A hand-written mock (`api/mock/`) answers
instead when the page address has `?mock=<scenario>`, but only in builds that contain
it: the dev server, unit tests, Storybook and the e2e build (`pnpm build:mock`, used by
`./x e2e`). Production builds (`pnpm build`, the web image) leave the mock out, and the
build fails if any of it is left in the bundle (`scripts/check-bundle.ts`). Shapes are
in `api/types.ts`.

Taken from the backend as it is (not assumed): `AskSpec` (with `latch`, `window_s`,
`notes`), `Stream`, `Ask`, `Run`, `Event`, the beat message (domain `Beat`, `AskBeat`,
`BeatLocalization`, `BeatEvent`), `StreamStatus` (`services/stream_runtime.py`), the
compile result (`services/ask_compiler.CompileResult`) and the preview line format
(`domain/ask_rules.preview_line`, mirrored in `spec.ts` for specs edited in the
drawer). Count asks use option keys `0`..`10`, `11_plus`, `abstain`; window asks send
`state: "waiting"` until their window is full.

All REST paths are under `/api/v1`, JSON, errors as problem+json.

## REST

| Method and path | Body / query | Returns |
|---|---|---|
| `GET /streams` | | `Stream[]`, newest first |
| `GET /streams/{id}` | | `Stream` |
| `POST /streams` | `{name, kind, upload_id?, uri?}` | `Stream` (201) |
| `DELETE /streams/{id}` | | 204 |
| `POST /uploads` | multipart, field `file` | `{id, filename, size, content_type}` |
| `GET /streams/{id}/media` | | the uploaded file of a file stream, with Range requests |
| `GET /streams/{id}/runs` | | `Run[]` |
| `GET /streams/{id}/status` | | `StreamStatus` + `head_ms` |
| `GET /streams/{id}/asks` | | `Ask[]` sorted by `position` |
| `POST /streams/{id}/asks` | `{question, spec, enabled?}` | `Ask` (201) |
| `PATCH /streams/{id}/asks/{ask_id}` | any of `{question, spec, enabled, position}` | `Ask` |
| `DELETE /streams/{id}/asks/{ask_id}` | | 204 |
| `POST /asks/compile` | `{question, stream_id?}` | `{spec, source: "heuristic" \| "deep", warnings: string[], preview: string}` |
| `GET /runs/{id}/decisions` | `from_ms`, `to_ms`, `max_points?` | `DecisionPage` |
| `GET /runs/{id}/events` | `from_ms`, `to_ms` | `Event[]` (domain Event) |
| `GET /runs/{id}/frame` | `t_ms` | JPEG of the kept frame nearest to `t_ms` |

```ts
DecisionPage = { run_id, from_ms, to_ms, step_ms,  // step_ms 0: every beat; > 0: downsampled
                 series: [{ ask_id, t_ms: number[], answer: (string|null)[],
                            confidence: number[], carried: boolean[] }] }
```

`max_points`: when the range holds more beats than this, return at most this many
points per ask (the ribbon asks for about two per pixel when zoomed out past the
in-memory window). Columnar arrays keep the payload small.

## WebSocket `/ws/runs/{id}?since_ms=<t>`

- On connect the server first sends every beat with `t_ms > since_ms` it still has,
  then live beats. Without `since_ms` it starts live.
- The client reconnects after a drop with backoff steps of 0.5, 1, 2, 5 and 10 s (the
  last repeats), each multiplied by a random 0.5-1.5 and capped at 15 s, and resumes
  from the newest `t_ms` it holds; duplicate and out-of-order beats are fine
  (deduplicated by `t_ms` per ask, events by `id`). The backoff starts over only once a
  socket has delivered a message: a server that accepts and closes at once does not
  reset it.
- Close codes where a retry cannot help stop the client, and the stage says why:
  4400 (bad query), 4401 (the session ended: "Sign in"), 4403 (another origin), 4404
  (the run does not exist: "This run is gone"). The user can still press "Try again".
  4429 (too slow) and anything else are retried with the backoff.
- Messages: the domain `Beat` (`{"type": "beat", ...}`) and
  `{"type": "status", ...StreamStatus, "head_ms"}`.

## Localization in beats (`loc[]`)

See docs/perception.md. The client reads every field after `grid` as optional, whatever
the generated schema says (`count`, `source`, `t_ms` are marked required there): servers
leave unset fields out and older ones never send them.

- `t_ms` is the frame the result was computed on (else the beat's time). The stage
  draws it on that frame; on a later frame (one analysis frame, 200 ms, or more) it is
  drawn dashed with its age, and after 2 s not at all.
- `tracks[].id`: one number and colour per tracked object, stable across beats.
- `boxes` without `tracks`: plain boxes (heatmap components) labelled with the target.
- `w x h = 1 x 1`: no heatmap.
- `count` (count asks with a detector): shown on the ask card next to the model's
  answer, with which of the two drives the state.
- `source` (`detector` | `heatmap`): named in the overlay legend.

What the client cannot know from the API today (requests for the API owner):

1. Which count drove a count ask's state on a beat. The client applies the backend's
   rule itself (the ask's `localize.count_source`, server default detector; a detector
   count older than 2 s falls back to the model), but the stream's default
   (`RuntimeConfig.localization.count_source`) is not exposed, and the beat's `asks[]`
   item does not say which source it used. Proposed: `count_source: "detector" | "vlm"`
   on `AskBeat` for count asks, or the stream default in `StreamStatus`.
2. Whether the stream has a detector at all. The card shows the two counts once a
   detector count has arrived for the ask; a stream status field (`localizer:
   {detector: bool, heatmap: bool}`) would let the legend and the cards say so up front.
3. The analysis frame rate of a run (the stale rule assumes 5 fps).

## Differences from the backend on main (requests for the API task)

1. `POST /asks/compile` adds `preview` (the `preview_line` of the spec) and sends
   `warnings` as a list. The client falls back to its own copy of `preview_line`.
2. `StreamStatus` gains `head_ms` (media time of the newest beat): the client loads
   the recent window up to it, then resumes the socket from it. `run_id` and `mode`
   are null for a stream that never ran (`state: "idle"`).
3. The run socket sends `status` messages (on connect and on every change), so the
   paused / degraded / failed banners need no polling.
4. The run id comes from `GET /streams/{id}/status`, not from `Stream` (domain Stream
   has none). The video is `GET /streams/{id}/media`, not a `Stream` field.
5. `Stream.uri` is not sent to the browser (camera URLs can hold passwords).
6. Decisions are read columnar and downsampled (`DecisionPage`), not as a list of
   domain `Decision` rows (about 10x larger for a 2-hour ribbon).
7. `GET /runs/{id}/frame?t_ms=` (nearest kept frame) instead of `GET /frames/{id}.jpg`
   for hover thumbnails and the image-sequence stage; the client has no frame ids.
8. `GET /streams/{id}/runs` is an addition to the first contract.

## What the client keeps

- In memory per run: up to 36,000 decisions per ask (2 hours at 5 beats a second),
  the last 64 localizations per ask, the newest 5,000 events of the run (older ones
  drop out; the events list is virtualised, so all 5,000 can be scrolled).
- On opening a run: `GET /decisions` for the last 10 minutes, `GET /events` for the
  whole run, then the socket from the newest `t_ms`.
- Older data: `GET /decisions` with `max_points` when the ribbon is scrolled or zoomed
  before the in-memory window.
