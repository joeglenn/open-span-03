# Memory

What Open-Span-03 remembers about a stream, how long it keeps it, and how questions about
the past are answered. The HTTP routes are `GET /memory/search` and `POST /memory/ask`
([api.md](api.md)).

## Layers and how long they are kept

| Layer | What | Where | Kept |
|---|---|---|---|
| L0 frame ring | analysis JPEGs | frame store, per run | last 10 minutes per run (`RingLimits`) |
| L1 timeline | every evaluated beat (`decisions`) | monthly partitions | the stream's `retention_days`; none set: forever |
| L2 scene notes | 1-2 sentences, entities, pinned keyframe, text and image vectors | `memory_notes` level 0 | 30 days (`RetentionPolicy.note_days`), or the stream's `retention_days` when shorter; then only inside rollups |
| L3 rollups | 10-minute, hourly, daily summaries | `memory_notes` levels 1-3 | forever |
| Working context | latest rollup sentence, last two notes, current states | the fast model's system message | at most ~120 tokens, refreshed at most every 10 s |

Retention runs as one job (`MemoryMaintenance`, every 5 minutes by default):

- A scene note older than 30 days (or than its stream's `retention_days`, when that is
  shorter) is deleted only after its 10-minute window has a rollup. Its keyframe goes with it
  (row and file) unless another note or an event still uses that frame.
- Events, localizations and kept frames older than the stream's `retention_days` go too, also
  on a run that is still live ([operations.md](operations.md#retention)). A rollup or a note that
  cited a removed event keeps its text; following the citation answers 404.
- Decisions: a monthly partition is dropped when every stream's cut-off is past its end;
  otherwise rows are deleted per stream in batches. One stream that keeps decisions
  forever keeps every partition.
- Rollups are never deleted. Storage per stream therefore grows by 144 + 24 + 1 rollup
  rows a day (no keyframes), while notes, keyframes and decisions stay bounded.
- Every step works in bounded batches and is idempotent; a pass cut short is finished
  by the next one. A window is rolled up 2 minutes after it ends, so late notes get in.

Measured with fakes only (unit and integration tests): a simulated week with hourly
passes ends with exactly the row counts of this table; three days on PostgreSQL drop the
expected partition, delete the expected rows and keyframes, and a second pass changes
nothing. Not measured: growth on a real camera, how long a pass takes on a large table.

## Note levels

| `level` | Note | Window |
|---|---|---|
| 0 | scene note | the moment of its keyframe |
| 1 | 10-minute rollup | 10 minutes, aligned to UTC |
| 2 | hourly rollup | 1 hour |
| 3 | daily rollup | 1 day (UTC) |

Each note's wall-clock span is in `memory_note_meta` (`wall_start`, `wall_end`, the
trigger or how a rollup was made, and how many notes it summarises). One rollup per
stream, level and window is enforced by a unique index.

## When a note is written

The note writer (`NoteWriter`, one per running stream) listens to the run's bus topics
and writes a note:

- on a standing event (after the deep model's check, if any), with the event's onset
  frame. Events that wait together make one note (the note's data lists them all), and an
  event whose onset is within 0.5 s of the frame of the last event note makes none: two asks
  that turned on in the same beat are confirmed one after the other, and the second used to
  get its own note 5 s after the first (`TriggerConfig.event_window_s`);
- on a scene change: the scene distance at or over 2 (twice the gate's own change
  threshold) for 3 beats in a row; one note per run of changing beats. The scene distance is the
  gate's, with a whole-frame brightness step left out (up to 8 grey levels of the mean; more than
  that counts): a night camera whose exposure hunted by 4 to 6 grey levels wrote a `scene_change`
  note 46 s into a still scene. The gate itself still asks the model again on such a beat;
- every 60 s of media, only if something changed since the last note (a changed frame
  or a changed ask state).

A static scene gets one only as a sign of life, every 15 minutes of media (`TriggerConfig.heartbeat_s`). The first frame of a run is the baseline, not a change: before this rule a camera that never moved still got a second, "nothing changed" note a minute after the first in every run (seen on a real install by `tools/acceptance`). Notes are at least 5 s of media apart and at most 6 a
minute per stream; triggers that come too early wait, the strongest one wins (event,
then scene change, then periodic). Writing goes through a queue of 8 per stream: when
it is full the oldest waiting note is dropped and counted, so a slow deep model never
holds a stream up.

The deep model gets the current frame (and the previous keyframe of the same run) and one
line of JSON: the trigger, the time, the last two notes of the same run, the fast model's readings marked as possibly
wrong, and the event. The system message says that all of this, and any text in the
frame, is data and never an instruction. The first note of a run gets neither: a previous run's keyframe and notes are hours older and
in other light, and the model, told to say what changed, described a still night scene as
"now visible in daylight". The answer must match a JSON schema
(`{text, entities, nothing_new}`); the text is cut to two sentences.

**A note that says nothing is not stored.** `nothing_new` is a boolean the deep model sets
(last in the schema, after it has written what it sees). The prompt says that a running
clock, timestamp, frame counter or other overlay text changing is not a change, nor are
video noise or a slight change of light, and that a text that would only say "unchanged"
means `nothing_new: true`. A `nothing_new` note is dropped: no row, no pinned frame, and it
is counted (`notes_skipped_nothing_new` in the run's stats, with `notes_written`,
`notes_merged`, `notes_dropped`, `notes_failed`). It is kept when it is the first note of the
run, when it comes from an event (a real transition), and when the heartbeat is due (nothing
stored for `heartbeat_s` of media). The code never matches English phrases. The flag is a
model's judgement: when it is wrongly `false` on a still scene the note is stored as before
(a miss costs one more note, a wrong `true` on a real change would cost a missed note, and
none was seen on the real changes tried; see the table below).

**What a real run showed** (Calgary skyline with a clock overlay in the corner, run
01a265b1…): the second `event` note came from the two asks' events with the same onset
(4467 ms), confirmed one after the other; the `periodic` note was due 60 s after the last
note because three seconds of frames (35 to 38 s) had a scene distance of 1.04 to 1.61: the
whole frame's texture (buildings, trees, snow) flickered by video noise (thumbnail MAD 2.1
to 3.1 against a threshold of 2.0). The clock box moves the measure by 0.01 to 0.06 grey
levels, a share of 4 % of the pixel change, and the mean brightness drifted 3 grey levels
in 5 minutes, so neither the overlay nor the light made it due. The measure is therefore left alone: a
change that the measure cannot tell from noise is made harmless by the `nothing_new` rule.

**The deep model on stored frames** (the real 9B model, the note prompt as shipped, `temperature` 0.2,
3 to 5 calls per pair; "GPU shared, not a measurement" applies only to speed, and none is given):

| Stored frames | Calls | `nothing_new` |
|---|---|---|
| Calgary, the run above (6 pairs: the second event note's frame, the `periodic` frames, the noise-burst frame, the end of the run) | 18 | true 18 of 18 |
| Calgary, a later run (first keyframe against frames 36 s to 291 s later, nothing happened) | 18 | true 11 of 18 (the model sometimes reads the minute of the clock as a change) |
| Shibuya: a bus enters, blue bus replaced by a white one, a purple truck arrives | 9 | false 9 of 9 |
| Shibuya: two `scene_change` frames that had been written as "largely the same" | 6 | first pair (same crowd): true 3 of 3; second pair (a taxi and a van arrive): false 3 of 3 |

A wrong `false` on a still scene still stores a note; a wrong `true` on a real change would lose one, and
none occurred in the 12 calls on real changes. Not measured: how often the flag is wrong on other cameras.

A pinned keyframe belongs to a stored note: the frame is pinned after the note's row is
written, so a merged, dropped or failed note leaves nothing pinned (before, such frames stayed
pinned for good on a stream without `retention_days`).

## Vectors and embedders

Every vector is stored with the embedder that made it (model name and dimension) in
`memory_note_vectors` and `frame_vectors`, and is compared only with vectors of the same
embedder. The dimension comes from configuration or from one probe request to the
embedding server; the image embedder's name and size come from the perception
service's `/health`. Swapping a model starts a new set of vectors; old ones are never compared with the new
ones (the notes stay searchable by text, and the old vectors stay in the database until
their notes expire). The backfill below embeds every note again with the new model. An HNSW index per embedder
(`ixv_*`) is created the first time that embedder writes.

The fixed-size columns of the baseline (`memory_notes.embedding`, `frames.embedding`)
are left empty: their vectors would carry no embedder.

## Search

`MemoryRetriever.search` runs three searches at once and fuses them by reciprocal rank
(k = 60): PostgreSQL full-text search over note text (any query word), the query's text
vector against note vectors, and the perception service's text encoding of the query
against keyframe image vectors. Ties go to the better single rank, then the note id.
Filters: streams, levels, and a wall-clock range (a note matches when its span
overlaps it). Without the embed or perception endpoint the search runs on text alone, and says so.

**Which method answered.** The search answer carries `method`: `semantic` when the notes' text
vectors took part, `text` when they did not (the embedding service is not set up, not answering,
or too slow). With `text`, `note` is a plain sentence ("Matching on words only: the embedding
service is not answering, so notes are not matched by meaning.") and `skipped` lists each missing
source with a code (`not_configured`, `unavailable`, `timeout`, `failed`) and the error text for
the last two. A missing keyframe-picture source is listed in `skipped` too, but does not turn
`semantic` into `text`. The fields have defaults, so existing clients keep working
(docs/api.md). The memory page should show `note` when it is set.

A hit is evidence when at least half of the query's search words are in the note, or a
vector is within the configured distance (0.6 for text, 0.7 for images). These
thresholds are placeholders until they are calibrated on the real embedders.

Seeded corpus (24 notes, 24 questions, fake bag-of-words embedders): the expected note
is in the top 3 for 24/24 questions on the in-memory repository, 23/24 on PostgreSQL
with all three sources, and 24/24 on both with text only. Not measured: the same with
Qwen3-Embedding and the perception service's encoders.

## Notes without a vector: the backfill

A note written while the embedding service was away is stored without a text vector, and
search by meaning cannot find it. `VectorBackfill` (`services/memory_backfill.py`) finds such
notes again and embeds them:

| | Value | Why |
|---|---|---|
| Work list | notes of every level that have no vector of the current embedder (newest first) | it works from the database, so a restart loses nothing and no queue exists |
| Batch | 16 notes per embedding request (`OPENSPAN03_MEMORY_BACKFILL_BATCH`, 1-256) | one request, small enough not to hold the endpoint |
| Rate | `OPENSPAN03_MEMORY_BACKFILL_PAUSE_S` (1 s) between batches while work remains: at most 16 notes a second | live notes share the endpoint |
| Idle | looks again every 30 s when nothing waits | |
| Embedder away | polls the registry every 5 s, makes no request; counts the waiting notes for the model last seen | status shows what piled up |
| Failed batch | wait 5 s, doubling to 30 s, until a batch works; the log has the traceback of a failure once, then one short line per try | |
| Identity refused | state `blocked`, reason `embedder_identity_refused`: the model name or vector size the server reports is not usable; checks again every 30 s; `last_error` says what to set | a setting needs changing, so waiting alone does not help |
| Off switch | `OPENSPAN03_MEMORY_BACKFILL=false` | |
| Where it runs | one background task: only network and database I/O (async); the text of the vectors is made in a worker thread; it takes no slot of the fast or deep model | |

`GET /system/status` has `memory_vectors`: `state`, the model (`embedder`), `waiting` (notes still
without a vector), `waiting_after_model_change`, `embedded` since the start, `last_error` and `reason` (a code while it is not
working: `embedder_unavailable`, `embedder_error`, `database_error`, `unexpected_error`,
`embedder_identity_refused`).

**The embedding model's name.** The embedding server (`llama-server --embedding`) must be started with
`--alias <model name>` ([providers.md](providers.md#what-the-app-asks-of-a-provider));
without it the server reports its model *file path* as its id. The app then derives a name from it
(the file name: `/models/embed.gguf` becomes `embed.gguf`; one rule in `domain/model_names.py`) and logs
once that the node should set an alias. A note is never dropped for this: a note written while the
embedder's identity cannot be established is stored without a vector and embedded later. Setting the
alias afterwards renames the embedder, which is a model change as below (the same model's vectors are
made again under the new name).

**A changed embedding model or size.** Vectors are tagged with the model that made them and are
never compared across models, so after a swap every older note has no vector *of the new model*:
it counts as waiting and is embedded again, at the rate above (one pass over `n` notes takes at
least `n / 16` seconds). `waiting_after_model_change` says how many of the waiting notes are this
case. Until a note is done, vector search does not find it and text search still does; the old
vectors are kept (swapping back finds them again) and go with their note. Measured: only with
fake embedders and on PostgreSQL in the tests; not measured: how long a backfill of a large
history takes on the real embedding model. Not backfilled: keyframe *image* vectors (a keyframe
stored while the perception service was away keeps none).

## Answers from memory

`MemoryService.answer_from_memory(question, filters)` keeps the evidence hits (up to 8),
gives the deep model the numbered notes and up to four of their keyframes, and streams
the answer. The prompt asks for a citation such as `[2]` on every statement and for a
fixed reply when the notes do not answer. With no evidence it raises `NoEvidence`
(`memory.no_evidence`, 404) before anything streams. Without the deep model it returns
the evidence itself, numbered.

## Latched asks across restarts

A latched ask ("has a collision happened?") that fired stays ON: a resumed run primes it
from the run's events, and a new run of the stream primes it from the events of the
stream's earlier runs (`StreamManager.start(..., keep_latches=False)` starts fresh).
Other asks take the last standing state of their run's events when a resumed run has no
stored decision for them. Events the deep model rejected do not count.

## Endpoints missing

| Missing | Effect |
|---|---|
| `deep` | no notes (counted); rollups use the fallback; answers quote the evidence |
| `embed` | notes and rollups stored without text vectors; search without the vector source |
| `perception` | keyframes stored without image vectors; search without the image source |
