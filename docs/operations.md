# Operations

How to run Open-Span-03: the stack, its settings, deploying, rolling back, what runs by itself
and what happens when something breaks. Installing for the first time is
[install.md](install.md); backup and restore are in [backup.md](backup.md); development is
in [CONTRIBUTING.md](../CONTRIBUTING.md) and [development.md](development.md).

| I want to ... | Go to |
|---|---|
| see what runs and on which port | [The stack](#the-stack) |
| open the app for the first time | [First run](#first-run) |
| change a setting | [Settings, secrets and data](#settings-secrets-and-data), [settings.md](settings.md) |
| update to a new version, or go back | [Deploying](#deploying), [Rolling back](#rolling-back), [upgrade.md](upgrade.md) |
| check that it is healthy | [Day to day](#day-to-day) |
| back up or restore | [backup.md](backup.md) |
| put it behind HTTPS, or understand the plain-HTTP limits | [HTTPS](#https-recommended-and-plain-http-lan-mode) |
| know why it logs a user in or out, or locks an address | [Sign-in limits](#sign-in-limits) |
| keep a camera watched around the clock | [Monitors](#monitors) |
| send some streams to a sharper model | [High detail](#high-detail) |
| know what happens when the database, the disk or a model fails | [Database limits](#database-limits), [Disk space](#disk-space), [What happens when things break](#what-happens-when-things-break) |

## The stack

`deploy/compose.yaml` runs three containers under the compose project `openspan03`:

| Service | Image | What it does | Limits |
|---|---|---|---|
| `web` | `openspan03-web:<sha>` (`frontend/Dockerfile`) | Caddy: serves the app, proxies `/api`, `/ws`, `/healthz`, `/readyz`, `/metrics` to `api`; security headers, CSP, gzip/zstd | 1 CPU, 256 MB |
| `api` | `openspan03-api:<sha>` (`backend/Dockerfile`) | runs the migrations, then uvicorn (FastAPI) | 6 CPUs, 6 GB (settable) |
| `db` | `pgvector/pgvector:1.0.0-pg17` | PostgreSQL with pgvector | 2 CPUs, 2 GB (settable) |

Only `web` publishes a port: `OPENSPAN03_HTTP_PORT` (default 8600), plain HTTP. All three
restart unless stopped, have health checks, drop all Linux capabilities and run as
`OPENSPAN03_UID:OPENSPAN03_GID`; `web` and `api` have read-only root file systems.

The models are not in this stack: the API calls the providers' addresses, saved under
Settings > Models or taken from the env file ([providers.md](providers.md)).

## Settings, secrets and data

Every host-specific value lives in one env file outside the repo, mode 0600.
`deploy/env.example` documents each variable; copy it, fill it in, `chmod 600` it.
`tools/deploy` expects it at `<remote dir>/openspan03.env` (`OPENSPAN03_ENV_FILE` changes
that). **[settings.md](settings.md) lists every setting with its default**: the app's
(checked against the code by `./x docs`), the compose file's, the inference node's and the
tools'. A change to the env file reaches the running app only through a deploy: run
`tools/deploy` again with the release that is already deployed.

### Secrets

Files in `OPENSPAN03_SECRETS_DIR`, each mode 0600 and owned by `OPENSPAN03_UID`, mounted
read-only at `/run/secrets/` in the containers:

| File | Content | Created by |
|---|---|---|
| `db_password` | database password | `tools/deploy`, when missing |
| `inference_key` | preset bearer key for the model servers (an empty file means no key) | you |

`tools/deploy` refuses to run when the env file or a secret file is readable by others.

### Data

| Path under `OPENSPAN03_DATA_DIR` | Content |
|---|---|
| `app/` | the API's data dir (`/data` in the container): `secret.key` (encrypts stream URLs at rest), the one-time `setup-code` (mode 0600, removed after setup) |
| `app/frames/<run>/ring`, `.../pinned` | recent frames of each run (a bounded ring) and kept keyframes |
| `app/uploads/` | uploaded videos |
| `app/demos/` | fetched demo clips (can be fetched again) |
| `postgres/` | database files |
| `backups/` | the archives of `tools/openspan03-backup`, among them the one `tools/deploy` takes before a migration (older `pg_dump` files of earlier versions stay until you delete them) |

`secret.key` is not in the database dumps; `tools/deploy` copies it to
`backups/secret.key` (mode 0600) at each backup, and `tools/openspan03-backup` puts it in
every archive. A database restored without it cannot decrypt the stored stream URLs and
webhook secrets. The API warns at start when the file is readable by others.

## First run

After the first deploy, open `http://<host>:<port>/`. The app opens the setup page by
itself while no admin exists. The setup code is in `<data dir>/app/setup-code` (and in
the API log); enter it with the admin password.

## Deploying and rolling back

### Deploying

```sh
OPENSPAN03_REMOTE_HOST=<ssh destination> tools/deploy <git-ref>
```

Run it from a checkout; the target needs Docker with Compose and curl, nothing else.

1. `git archive` exports the ref to `${OPENSPAN03_REMOTE_DIR:-~/apps/open-span-03}/releases/<sha>`.
2. The images `openspan03-api:<sha>` and `openspan03-web:<sha>` are built there.
3. The database is started. If it holds a schema older than this release's migration head,
   `tools/openspan03-backup backup` writes a full archive (database, frames, uploads, `secret.key`)
   to `backups/` and `tools/openspan03-backup verify` checks it; if either fails the deploy stops
   before migrating and says so (`--no-backup` migrates anyway). Archives beyond
   `OPENSPAN03_KEEP_BACKUPS` (default 10) are removed. A deploy with nothing to migrate takes no backup.
4. Migrations run (`openspan03-api-start migrate`) before anything is switched.
5. The stack comes up with the new images (`docker compose -p openspan03 up --wait`).
6. `/readyz` is polled, then `deploy/smoke.sh` checks `/healthz`, `/readyz`, the app's
   HTML and headers, that a protected route answers 401 with a problem body, that a
   2 MiB body gets 413, and that a WebSocket without credentials is closed with 4401.
7. The release is recorded in `releases/HISTORY` and `releases/current`; the last
   three releases are kept (`OPENSPAN03_KEEP_RELEASES`), older release dirs and their
   images are removed.
8. The commands to roll back are printed.

A failure in any step stops the deploy. Before step 5 the running stack is untouched;
after it, roll back as below. Take a full backup first (`tools/openspan03-backup backup`):
[upgrade.md](upgrade.md) has the whole procedure.

### Rolling back

Code only (the schema stays migrated, which works while migrations are additive):

```sh
cd <remote dir>/releases/<old sha>
OPENSPAN03_ENV_FILE=<env file> OPENSPAN03_RELEASE=<old sha> \
  docker compose -f deploy/compose.yaml -p openspan03 --env-file <env file> up -d --wait
ln -sfn <old sha> ../current
```

With the database: stop `api` and `web`, restore the dump taken before the bad deploy,
then start the old release as above:

```sh
docker compose ... stop api web
docker compose ... exec -T db pg_restore -U openspan03 -d openspan03 --clean --if-exists < <dump>
```

`tools/deploy` prints both with the paths filled in. To go back to a full archive
(database and files, for example after a migration that cannot be run backwards) see
[upgrade.md](upgrade.md).

### Day to day

Run compose with the same arguments as `tools/deploy` (from the current release dir):

```sh
cd <remote dir>/releases/current
export OPENSPAN03_ENV_FILE=<env file> OPENSPAN03_RELEASE=$(basename "$(readlink -f .)")
docker compose -f deploy/compose.yaml -p openspan03 --env-file "$OPENSPAN03_ENV_FILE" ps
docker compose -f deploy/compose.yaml -p openspan03 --env-file "$OPENSPAN03_ENV_FILE" logs -f api
```

| Endpoint | Auth | Meaning |
|---|---|---|
| `/healthz` | none | the API process is up |
| `/readyz` | none | the API reaches the database |
| `/metrics` | session or token | Prometheus metrics |
| `/api/v1/auth/status` | none | `{"setup_required": true}` until the admin exists |
| `/ws/ping` | session or token | diagnostic WebSocket: answers each text message with `pong` (closed with 4401 without credentials, or when the session or token ends) |

Metric labels do not pile up over the life of an install. The labels that come from your own data are `stream`
(`openspan03_effective_hz`, `openspan03_dropped_beats`, `openspan03_source_reconnects`) and, for
`openspan03_queue_depth`, `persist:<run id>`. A stream's series are removed when the stream is deleted, and a run's
`persist:` series when the run ends (so a stream that is stopped but kept still shows its series until it is deleted).
Every other label is a fixed short list: the stage, the endpoint name and its state, the queue name `inference:<endpoint>`.

## Backup and restore

[backup.md](backup.md) has the whole procedure: `tools/openspan03-backup backup`, `verify` and
`restore`, what an archive holds, a schedule, and disaster recovery for two machines.
`tools/deploy` takes and verifies one of these archives before it runs a migration (see
[deploying](#deploying)); `tools/deploy --local` does it on the machine it runs on, with no ssh.

## The web front and sign-in

### Client addresses

The login rate limit and the audit log need the real client address. Caddy sets
`X-Forwarded-For` to the address the client connected from (it drops any header the
client sent), and uvicorn trusts that header only from the networks the `api`
container is attached to (the compose network; `deploy/api-start.sh` reads them from
the routing table at start). Set `OPENSPAN03_FORWARDED_ALLOW_IPS` only when another
proxy sits in front of the API.

### HTTPS (recommended) and plain-HTTP LAN mode

The stack speaks HTTP. The recommended setup is a dedicated host name with TLS: put a
TLS proxy in front of the web port and set `OPENSPAN03_COOKIE_SECURE=true`. The session
cookie is then called `__Host-openspan03_session`, is sent only over HTTPS and only to
that exact host.

Plain HTTP on the LAN works, with two limits you accept by running it that way (the API
logs a warning at every start while `OPENSPAN03_COOKIE_SECURE` is off):

- Anyone who can watch the network traffic can read the session cookie and the password
  at sign-in.
- Browsers do not separate cookies by port. Every other web service on the same host
  (another app on another port) receives the Open-Span-03 session cookie from the browser,
  and a page served by such a service counts as the same site. The API refuses
  state-changing requests and WebSockets that carry the cookie but come from another
  origin (it checks `Sec-Fetch-Site`, else `Origin`), but a compromised or hostile
  service on the same host can still read the cookie and replay it. With TLS and a
  dedicated host name this does not apply.

If a proxy in front rewrites the `Host` header, list the public origin in
`OPENSPAN03_TRUSTED_ORIGINS` (for example `https://openspan03.example`); requests with a
bearer token are never checked. See [threat-model.md](threat-model.md).

### Request size

Caddy and the API both refuse request bodies over 1 MiB with 413 and the problem code
`upload.too_large` (`OPENSPAN03_MAX_BODY_BYTES` sets the API's cap). The one exception is
`POST /api/v1/uploads` (video files): it streams to disk and may be as large as
`OPENSPAN03_MAX_UPLOAD_BYTES` (default 2 GiB); Caddy allows 2100 MiB on that route to leave
room for the multipart framing. Raise both together if you need more.

### Logs

The API writes one JSON object per line (`ts`, `level`, `logger`, `msg`, ...), uvicorn's
access log included (`deploy/log-config.json`, passed by `deploy/api-start.sh`). Every
line passes a filter that replaces passwords in URLs, `Bearer` tokens, Open-Span-03 tokens
(`osp_...`), and values of keys such as `password`, `token`, `secret`, `PGPASSWORD`
(`key=value`, `key: value` and JSON forms) with `***`. `./x e2e-stack` checks this on the
production images. The migration step before uvicorn starts logs plain text.

### Sign-in limits

Every login or setup attempt is counted before the password is checked. Per client
address: the fifth failure within a minute locks the address out for a minute, doubling
per lockout up to 15 minutes. Per account: ten failures within five minutes lock the
account out for one minute, doubling up to five minutes. A lockout writes one
`auth.rate_limited` audit entry when it starts. Password hashing (Argon2id) runs in a
two-thread pool, so a burst of logins does not stall other requests.

### Headers

| Header | Value |
|---|---|
| `Content-Security-Policy` | `default-src 'self'`; scripts, styles, fonts and connections from the app's own origin only; `object-src 'none'`, `base-uri 'none'`, `frame-ancestors 'none'` |
| `X-Content-Type-Options` | `nosniff` |
| `X-Frame-Options` | `DENY` |
| `Referrer-Policy` | `no-referrer` |
| `Permissions-Policy` | camera and screen capture (`display-capture`) for the app's own origin only (webcam and screen sources); microphone, geolocation, payment and USB off |
| `Cross-Origin-Opener-Policy`, `Cross-Origin-Resource-Policy` | `same-origin` |

Built assets under `/assets/` are cached for a year (their names change with their
content); everything else is revalidated. The e2e suite fails on any CSP violation when
it runs against this stack (`./x e2e-stack`).

## What runs by itself

### Housekeeping

The API runs these steps at start and every six hours, each on its own (a failing step
does not skip the others) and retried every 30 s while it fails; `/readyz` reports
`"maintenance": "down"` until they pass: monthly partitions of `decisions` for this and
the next month (serialised across processes with an advisory lock), removal of expired
sessions, removal of audit log entries older than 90 days, the first-run setup code, and
pruning of the login rate-limit records.

### Monitors

A monitor is a camera stream (`rtsp`, `http`) switched on with `PATCH
/streams/{id}/monitor` (docs/api.md). `services/monitors.py` keeps it running:

| Situation | What the monitor does |
|---|---|
| app start (also after a crash or a host reboot) | resumes the latest unfinished live run of each enabled monitor (a crash leaves it unfinished: the run goes on, its history kept; a clean shutdown, such as a deploy, leaves a live run unfinished in the same way, so a camera's history is not split at every deploy; before this, a clean shutdown ended the run and every deploy started a new one). A stop by the user, or a monitor switched off, does end the run. At start, any open run that will not be resumed (a stream started by hand without its monitor, a batch run, a live run that is not the monitor's newest) is ended and its status says `restart_not_watching`: "The app restarted and this stream is not set to keep watching, so its run ended." |
| inside the schedule, not running | starts it (checked every `OPENSPAN03_MONITOR_TICK_S`) |
| the run failed or ended by itself | restarts it after 5 s, doubling to 5 minutes, jittered; the health shows `waiting` and `retry_in_s` |
| the camera drops | nothing: the camera source reconnects by itself; the stream and the health show `degraded` with the reason, `source_outages` counts it |
| the schedule closes | stops the stream (reason "outside the monitor's schedule"), starts a new run when the next window opens |
| the user stops the stream | leaves it stopped until the next window opens, the monitor is switched off and on, or the app restarts |
| switched off | stops the stream |

Schedules: `always`, or daily windows (days, `HH:MM` start and end, in an IANA time
zone; an end at or before the start ends the next day; daylight saving follows the zone).

Health per monitor: state, `reason` (a stable code), `detail` (a sentence), `raw` (scrubbed
error text, 500 characters at most), `notes` (endpoint facts), `last_frame_age_s` (newest analysis frame),
`reconnects` (source restarts by the runtime), `source_outages` (times the source went
degraded in this run), `restarts` (runs the monitor started or resumed),
`effective_hz` and `demand_hz`.

`cadence_preset` and `retention_days` are stored with the monitor. Retention (what a stream
keeps and for how long) is described under [Retention](#retention) below. The cadence
preset is stored only: the engine does not apply it. Each ask runs at its own `cadence_hz`
(0.2 to 5 Hz). The API says so: `cadence_preset_applied: false` and a
`cadence_preset_note` on the stream and the monitor. Why it is not applied: the preset is a
free label (`balanced`, `responsive`, `eco`, ...) with no defined effect and no measured
factors; inventing multipliers would change what the system watches without a basis.
Applying it would be one function over the ask schedule (`StreamRuntime`, where
`AskSchedule.set` is called) once the presets and their factors are defined and measured.

### High detail

A per-stream switch (`detail`: `standard` or `high`) for sending a stream's decisions to a
second fast server with more image tokens ([models.md](models.md), "High detail (per
stream)"). To enable it: serve the 512-token copy of the fast model
([providers.md](providers.md)) and set its address under Settings > Models (or
`OPENSPAN03_FAST_HD_URL` in the env file). Without that setting nothing changes: streams set to `high` run on
the fast endpoint and say `detail_in_effect: standard`. System info lists the server under
`high_detail`; a sleeping or unconfigured one is not a problem. A `high` stream shows
`degraded` with `high_detail_unavailable` while the server does not answer (it keeps running
on the standard one and retries after 1, 2, 4 ... 30 s). Two streams on different servers
share one GPU: a busy high-detail stream slows the others by an amount not yet measured.

### Cameras sharing the model

The fast model has one slot (`-np 1`): its requests are served one at a time. Each camera has
one beat out at a time and the cameras take turns, one whole beat (all the asks due on it, one
request after the other) per turn. Within a beat the first ask pays for the picture and the
others reuse it from the server's prompt cache; another camera's turn replaces the cached
picture, so the first ask of every turn pays again. The numbers to expect, per turn:
about one picture plus a short task for the first ask and a short task for each further one
(`stats.prompt_tokens_first`, `prompt_tokens_later` and `later_asks` of the stream's status
show how many tokens the server evaluated: a later ask that evaluates about as many tokens
as a first one has lost the cache).

What this means for the rates:

- A camera waits for the other cameras' turns, so with N cameras each gets about 1/N of the
  slot, whatever its asks. `answers_hz` of each stream adds up to the endpoint's `capacity_hz`.
- `capacity_hz` in one stream's status is the endpoint's total over the last 10 s, **not** this
  stream's ceiling (the same number is in every stream's status).
- A beat that waits longer than `live_deadline_s` (3 s) for its turn, scaled by the number of
  cameras waiting (up to 6), is skipped: it costs the model nothing. A beat that has its turn
  is never cut off by that deadline (it may take up to twice `live_deadline_s`), because the
  model has spent its time by then. Before this rule a beat that waited behind two cameras and
  then ran past 3 s was thrown away after the model had answered it, and most of the slot's
  time went on such beats.
- The deep model, perception and the embedder run on the same GPU. While the deep model
  writes a note or confirms a change, the fast model's asks take noticeably longer (measured on
  a shared GPU; the size of the effect depends on the machine, see the benchmarks).

`limited_by: model` on a stream means this sharing or a model that is too slow for what the
cameras ask: the System page says how many cameras share it.

### Background model work beside cameras

File analyses, notes, ask compiles and answers from memory use the same model as the live cameras, and a
camera's beat always goes first. So that this work cannot wait for ever, after every
`OPENSPAN03_INFERENCE_BATCH_EVERY` camera turns in a row (default 4) one waiting background
call goes first: background work gets about one model turn in five while it has something
waiting, and cameras keep four in five. Each call also keeps its own deadline while it
waits: a call that never got a turn fails at its deadline instead of waiting on.

What you see: with several busy cameras a file analysis and the notes are slower.
Stopping or pausing a camera frees the model. The speed cost to the cameras (one beat in
five delayed while background work is saturated) is by construction, not measured.

A note whose deep call could not reach the endpoint is sent again once, 3 seconds later; a
timeout or an answer that is not a note is not repeated (it would only load the GPU again).

`GET /system/status` shows what the deep model did over the last minute under
`capacity.background`: `deep_busy_share` (the share of the minute a deep call was running),
`confirmations_per_min`, `notes_per_min` and `other_per_min` (answers from memory and ask
compiles). While a camera is limited by the model and the deep model was busy for a quarter
of the minute or more, `note` holds one sentence that names it and the System page shows it.
It says what the deep model did, not that it is the cause: the cameras' own readings also wait
for the network (each ask sends the picture again) and for the shared GPU. Before blaming the
background work, compare a camera's model time per ask with the round trip to the model host
(`ping`): on a Wi-Fi link the round trips alone can cost more than the model does.

### Retention

`retention_days` (on the stream, set in the camera form, on the Watch view's stream settings or
with `PATCH /streams/{id}`) is how many days of history a stream keeps. **Empty (the default)
keeps everything.** With a number N, everything the stream produced that is older than N days is
removed, **also while its run is still live** (a camera that runs 24/7 never ends its run):

| Kind | Removed when older than N days | Never removed |
|---|---|---|
| decisions (the answers per beat) | yes, per row; whole monthly partitions when every stream lets go of them | anything younger than N days |
| events (changes, alerts) with their pictures | yes, when the event *ended* more than N days ago; **an alert nobody has acknowledged 30 days later** (N + 30, below) | an event still going on (no end); the newest standing change of each ask and state (it holds the ask's current state, and a latch); an unacknowledged alert younger than N + 30 days, with its picture; anything younger than N days |
| localizations (boxes and heatmaps) | yes | anything younger than N days |
| kept frames (the pictures of events and notes; rows and files) | yes, once nothing that stays points to them | a frame an event or a note that stays points to |
| scene notes | after `note_days` (30) once rolled up, as before; earlier when N is smaller; by when the note *ended* | the rollups (kept forever) |
| the frame ring (last 10 minutes) | by its own bounds | |

**Unacknowledged alerts are kept 30 more days, then removed.** An alert nobody has acknowledged
stays, with its event row and its picture, until it is 30 days older than the stream's cutoff
(`OPENSPAN03_RETENTION_UNACKED_EXTRA_DAYS`, 30; 0: no extra time), then goes like the rest; an
acknowledged alert follows N. The alert cutoff is the stream's cutoff in use moved back by the
extra days, never a cutoff of its own: N is the setting removal works with (the previous one during
a waiting period, so 30 lowered to 7 keeps such alerts until 60 days; nothing during a wait after
empty -> N), and the newest-data rule, the 24-hour floor, the grace, the dry-run setting and a
clock pause apply to it as to everything else. A stream that keeps everything keeps every alert. Each
statement that may remove such an alert checks in itself that the stream's row allows the alert
cutoff plus the extra days. The alert's age must be proven: its run ended before the alert cutoff,
or the run's first kept picture at or after the alert (normally its own) is older than it; an alert
without a picture on a run that is still going stays until the run ends. Its picture goes with it,
unless an event that stays (a change still going on) uses the same picture. Heatmaps and boxes are
not part of an alert: they follow N. Acknowledging an alert does not keep it; to keep alerts longer,
raise the stream's setting or `OPENSPAN03_RETENTION_UNACKED_EXTRA_DAYS`, or set
`OPENSPAN03_RETENTION_DRY_RUN=true`. While unacknowledged alerts exist they count in the stream's
disk use.

**The first time this rule runs on a database (1.2.1) it only counts**, for
`OPENSPAN03_RETENTION_GRACE_HOURS` hours (24 by default): 1.2.0 said unacknowledged alerts were kept.
With `OPENSPAN03_RETENTION_GRACE_HOURS=0` there is no counting period: unacknowledged alerts older
than N + 30 days are removed on the first pass, within about 5 minutes of the upgrade (set the grace
hours back, set `OPENSPAN03_RETENTION_DRY_RUN=true` or raise `OPENSPAN03_RETENTION_UNACKED_EXTRA_DAYS`
before upgrading to avoid that). The settings row `retention.unacked_since` records when it started
(once per database; a restart does not start it again, `alembic downgrade 0013` removes the row).
Meanwhile the rest of retention runs as before, the log says `retention: stream S: would remove N
unacknowledged alerts older than T (kept until U: the first day of this rule on this database)`,
and the System page (`storage.retention.unacked_grace_until`, `unacked_would_remove`) says until when
and how many; the number can read low while a pass is running. On a database that 1.2.0 never ran
on, this day is the same as the upgrade grace below: retention removes nothing, the separate count stays 0
and that log line does not appear; those alerts are counted inside the events figure of what would
be removed.

**N days are counted back from the stream's own newest data, not only from the clock.** The cutoff
is never later than the newest data the stream has (over all of its runs) minus N days, nor later
than now minus 24 hours. A stream with no data at all has nothing to remove. So a clock that runs
ahead, even one that jumped while the app was off, never leaves less than N days of the data the
stream actually recorded; and a camera that was off for a long time (or a switched-off monitor)
keeps its last N days of data until new data arrives, then loses them as the new data pushes the
cutoff forward. The disk-use panel's "oldest data kept" shows that honestly: for such a stream it is
older than N days. N is at least 1 day (the API refuses less; a stored value under 1 is read as 1,
one over 36500 as 36500), so the last 24 hours, the window of every ask and the low-disk pass's
keep-recent floor are always inside what is kept.

**Every statement checks the stream itself.** Each delete (and each write of a run's mark) names
the stream and a cutoff, and checks in the same statement that the stream's own row still has a
retention that allows that cutoff now (`adapters/persistence/retention_sql.py`): a setting
cleared while a pass runs stops the next statement, and a statement called for a stream that keeps
everything removes nothing. The cutoffs of the maintenance pass and of the hourly frame age pass
come from one planner (`services/retention_plan.py`), through one cutoff function
(`domain/retention.py`).

**A shortened setting waits (cooling-off).** When `retention_days` is lowered, or set where it was
empty, removal keeps using the previous setting (none, if it kept everything) for
`OPENSPAN03_RETENTION_HOLD_HOURS` (24 h), in every term of the cutoff: N days back from now and N
days back from the stream's newest data are both counted with the previous N, so a stopped camera
loses nothing more during the wait. What the new one would remove is only counted and logged
(`retention: stream S: would remove ...`). The stream holds `retention_hold_until` and
`retention_held_days`, so a restart does not cut it short. Changing the setting back (to the old
value or more) or clearing it before then cancels it; lowering it again starts it again, and raising
it while still under the held value (7, then 14, while 30 is held) keeps the wait's end. With
`OPENSPAN03_RETENTION_HOLD_HOURS=0` there is no wait and no undo window, and the hint and the
confirmation then say removal starts within minutes. The camera
form and the Watch view ask for a second step before such a save, and show "Removal starts
⟨time⟩; change the setting back before then to keep it"; the disk-use panel shows it too. Raising
or clearing a setting takes effect at once (it removes nothing).

**A clock that jumps.** If the wall clock moved more than three maintenance intervals plus an hour
further than the time that really passed between two passes (bad NTP, a restored VM, a reset
real-time clock), removal pauses: retention removes nothing (and the scene-note rule waits) for 24
hours of steady clock, while the low-disk safety net still runs; a WARNING is
logged (`the clock moved ... further than the time that passed`), and `storage.retention.paused_until`
says until when. The pause is stored (settings), so a restart does not lift it; across a restart
the newest-data rule above still holds. After the pause, a clock that is still wrong is taken as
right: everything older than N days on that clock goes, and the WARNING was the only notice. With a
long `OPENSPAN03_MEMORY_MAINTENANCE_INTERVAL_S` the check is loose (see
[known-issues.md](known-issues.md)).

**How it runs, and the true limits.** The memory maintenance pass (every 5 minutes) does it,
stream by stream. Per stream and pass each kind (events, localizations, kept frames, scene notes)
has one budget, shared by all of the stream's runs: at most 20 statements of at most 1000 rows, so
at most 20000 rows of each kind per stream and pass (decisions as before: up to 50 statements of
200 rows, 10000 per stream and pass, plus whole monthly partitions). Only runs that still have
something to remove get delete statements: one statement per stream finds them (two index probes
per run past the cutoff, every pass, cheap: see the measurement below). A short pause
(50 ms) follows each statement that removed something. Each pass logs what it removed at INFO
(`retention: stream S: removed 20000 events, ... older than T`). A year of a 24/7 camera at the
soak's rates (about 3.6 million events, 11 million heatmap rows and 3 million kept frames) takes
about 550 passes for the heatmaps, close to two days at one pass every 5 minutes; five such cameras
are trimmed side by side in the same passes, so the same two days, with up to 5 × 60000 rows per
pass. Its 33 million decisions go with their monthly partitions when every stream's retention lets
go of a month; while one stream keeps everything they go row by row at 10000 per stream and pass,
about 11 days for that year. The order within a
stream: scene notes, then per run its events, then its localizations, then the kept frames nothing
points to any more, rows first and files last. Rows of a live run are removed up to the run's
*mark* (table `run_trims`): the media time of the newest decision (or kept frame) found older than
the cutoff, moved in the same transaction that deletes those decisions; media time and wall time
grow together in a run, so everything at or before the mark is older than the cutoff too.

**When a pass fails.** One stream's failure does not stop the others, and a month partition drop
that fails is followed by the row-by-row deletes of that month; each is logged at ERROR and counted.
The System page says what failed in the last *finished* pass ("Retention failed once in the last
pass (the rest of the pass went on): stream S: ..."); a pass under way does not clear it. When the
pass cannot work out its cutoffs at all (the plan failed), no stream's retention runs, and the page
says so in its own words: "Retention did not run on the last pass: ⟨error⟩; nothing was removed by
retention." (the scene-note rule of the memory runs as before). A failed hourly frame age pass is
shown too ("The hourly frame pass failed ..."), until a pass runs clean.

**A pass cut short.** Rows go before their files, so a crash between the two leaves files without
a row, never a row without its file. The hourly frame age pass removes those files (a kept file at
or before its run's mark whose row is gone) for streams whose retention removes now; a file whose
row exists, or after the mark, is left alone. Every step deletes by condition, so the next pass
simply carries on.

**Counting only.** Three things make retention count instead of remove. What each does:

| | `OPENSPAN03_RETENTION_DRY_RUN=true` | The upgrade grace (the first 24 h of 1.2.0 on a database) | A stream's waiting period (a day after a shorter setting) |
| --- | --- | --- | --- |
| Decisions, events, heatmaps, frames, the stream's scene notes | nothing removed | nothing removed (decisions included) | removed only as far as the previous setting allows; nothing if it was empty |
| Unacknowledged alerts (N + 30 days) | nothing removed (counted with the events) | nothing removed | removed only past the previous setting plus 30 days; nothing if it was empty |
| Scene notes older than 30 days, once summarised, with their keyframes (the memory rule, every stream, as before 1.2.0) | kept | removed as before | removed as before |
| The low-disk safety net | runs | runs | runs |
| Where a run's kept history starts (the Watch view) | does not move | does not move | moves only as far as the previous setting removes |
| Logged and on the System page | `would remove ...` | `would remove ...`, and when the grace ends | `would remove ...` for the new value, and when removal starts |
| Ends | when the setting is removed | at `grace_until` (`OPENSPAN03_RETENTION_GRACE_HOURS`) | at `retention_hold_until` (`OPENSPAN03_RETENTION_HOLD_HOURS`); setting it back ends it at once |

During a clock pause (above) nothing of retention is removed either, and the memory rule waits too.
`GET /system/status` shows it under `storage.retention` (`dry_run`, `dry_run_setting`,
`grace_until`, `paused_until`, `would_remove`), and the System page says it. The upgrade grace
happens once per database: see [upgrade.md](upgrade.md).

**Readers of a trimmed run.** The run's status (REST and WebSocket) and `GET /runs/{id}` give
`kept_from_ms` and `kept_from` (where its kept history starts); the Watch view does not seek before
it, opens a link to a removed moment where the kept history starts, and says "History before ...
was removed by retention". An earlier run uses its own mark. Notes and alerts that cite a removed
event keep their text; the link to the event (and acknowledging it) answers 404. A run's counters
(`stats`: frames, answers, events) count the work done since the run began, including history
since removed; the Overview says so when a stream keeps a limited history.

**With the low-disk pass.** Both remove only frames nothing points to; the emergency pass never
touches the last 24 hours and retention never the last N days (at least one), and a file the other
one removed first is simply skipped. They do not wait for each other.

### Disk use per stream

`GET /system/status` has `storage.usage` (and the System page a "Disk use per stream" panel): per
stream the bytes of its frames on disk, its share of the database (*about*: rows per table times
the table's measured average row size, from the table sizes PostgreSQL keeps), the growth per day
over the last 24 hours of that stream (less for a stream younger than a day, from one hour on;
`null` before), the oldest data kept and its retention; and the totals with the free space of the
frame volume. The figures are worked out in the background one minute after the start and then
every 30 minutes (`OPENSPAN03_STORAGE_USAGE_INTERVAL_S`; `as_of`); a request never walks the frame
directory or counts a table. A stream created after a refresh is not in the figures until the next
one ([known-issues.md](known-issues.md#storage-and-retention)).

What a refresh costs: one walk of the frame directory (a stat per file, in a thread of its own so
frame writes never wait for it), and per run an index count of the rows added since the last
refresh plus of its last 24 hours (the growth figure). Each run's rows are counted in full once in
the life of the install (the first refresh after this version first runs counts everything once:
on a large install that is a long, read-only first refresh); the counts are kept in the settings
table (`storage.row_counts`), so a restart does not count again. What retention removes is
subtracted per run right after each pass, so a trimmed run, live or ended, is never counted again;
a dropped monthly decision partition makes the decisions be counted once more. A table PostgreSQL
has not analysed yet (a new install, or just after a restore) is counted up to 100,000 rows, never
in full, until autovacuum has analysed it: the per-row size is then the table size over at most
100,000 rows, so the database share is *high* (overstated) for that while. Kept frames removed with
expired scene notes, and frames the frame age or low-disk passes remove, are not subtracted: their
share stays overstated, since a counted run is not counted again (it is small; see
[known-issues.md](known-issues.md)).

Measured (a check with synthetic rows at the soak's rates and real 448 px JPEG frames of a
security clip: per stream and hour about 3760 decisions, 1250 heatmap rows, 415 events and 343 kept
frames of 16.5 kB; three cameras with four days each on one live run; PostgreSQL 17):

| Stream (retention) | Frames on disk | Database (figure; the tables' own size) | Growth a day (figure) |
|---|---|---|---|
| before, each of the three | 545 MB (32,915 files) | about 268 MB (299 MB) | about 203 MB (136 MB frames, 67 MB database) |
| A (3 days), after | 409 MB | about 201 MB | about 203 MB |
| B (1 day), after | 136 MB | about 67 MB | about 203 MB |
| C (keeps everything), after | 545 MB, the same files | about 268 MB, the same rows | about 203 MB |

The database figure is about 10 % under the tables' size on disk while they have no free space,
and 2 to 9 % under their size rewritten without it (`VACUUM FULL`); after retention it does not
grow with the free space the removed rows left, so a stream that loses nothing keeps its figure
when another stream's rows go. The soak's database grew
about 8.5 MB an hour per stream, more than the rows above (its notes, vectors and write-ahead log
are not in this check). A refresh took 0.6 s, the next one 0.2 s (only new rows are counted).

The first passes on that install (passes back to back, without the 5 minutes between them):
events, heatmaps and kept frames older than the retention were gone after three passes (9969 +
29882 events, 30037 + 90037 heatmap rows, 8238 + 24695 kept frames with their files); the decisions
(340,852 rows) took 27 passes, 76 s in all, the longest pass 13 s. A query of another stream's
newest decisions every 0.2 s meanwhile answered in 1.1 ms (median), 14 ms at most. The frame
directory went from 1.63 GB to 1.09 GB; the database stayed at 908 MB (its free space is reused by
new rows, [known-issues.md](known-issues.md#storage-and-retention)). Stream C's rows and the
listing of its frame directory (names, sizes, times) had the same checksums before and after.

A second check after the review fixes, on the same kind of data: five live cameras of four days
(A keeps 3 days, B 1 day, C everything, D was just set to 1 day from "keep everything" and is in
its cooling-off, F keeps 1 day and is cleared in the middle of the first pass) and a scheduled
camera E with 365 ended one-hour runs (one a day) that keeps 7 days; 2 CPUs for PostgreSQL, 2 for
the job. Catching up took 44 passes back to back (21 minutes); a pass sent at most 704 statements
(384 deletes, 250 of them the decisions' 200-row batches) and took at most 58 s, of which about 18 s
was the cooling-off count of D (since fixed: 0.1 s). A caught-up pass then took 0.4 to 0.9 s (29 to
36 statements), however many old runs E has. Removed: A 10112 events, 30466 heatmap rows, 8355
kept frames; B 29869, 89999, 24685; E 148725 events, 447966 heatmap rows, 122922 frame rows and
447974 decisions of its old runs; F 20000 events and 1000 heatmap rows, then nothing (its setting
was cleared mid-pass). C and D: rows and frame listing with the same checksums before and after. A's
alert nobody acknowledged (four days old) stayed with its picture; the acknowledged one went. A
query of another stream's newest decisions every 0.2 s answered in 1.4 ms (median), 12.7 ms at most.

Pass length at a larger size (synthetic rows only, no frame files): five streams, each with 365
ended one-hour runs (one a day) and a live run of two days, at the soak's rates: 2.58 million
decisions, 2.58 million heatmap rows, 857,000 events and 708,000 kept frame rows in 1830 runs. Four
streams keep 7 days, one keeps everything, so decisions went row by row. The backlog (5.3 million
rows) took 46 passes and 33 minutes back to back; a pass while catching up took up to 111 s (the
first ones, with 20000 rows of each kind per stream), falling to 10 to 30 s once only decisions were
left. A caught-up pass then took 0.26 to 0.28 s (27 to 31 statements); its longest statement was a
decisions batch that found nothing (about 50 ms, four per pass), then the newest-data lookup over
all 1830 runs (55 ms, index probes only). The hourly frame age pass took 0.09 s and a disk-use
refresh 2.9 s the first time, 0.16 s after.
The frame directory went from 2.72 GB to 2.18 GB, the database from 1.82 GB to 1.74 GB after
`VACUUM` (mostly the decisions' partitions). The disk-use figures, counted afresh: A about 199 MB
of database and 406 MB of frames, B 67 MB and 136 MB, C 267 MB and 545 MB (1.2 s for the first
count, 0.4 s for the next refresh). C's database figure was 208 MB before: its rows did not change,
the column statistics did (`VACUUM ANALYZE`), which is the size of the "about".

## Storage and database limits

### Database limits

An API request must not wait out a database that is frozen or overloaded. The API has its own
connection pool with limits; the engine's own writes (decisions, events, alerts, note writers),
the housekeeping (partitions, rollups, retention, sessions) and everything that runs outside
the app use a pool **without** limits, because they must wait, not give up.

| Limit | Default | What happens at the limit |
|---|---|---|
| waiting for a free connection (`OPENSPAN03_DB_ACQUIRE_TIMEOUT_S`) | 5 s | 503 `database.unavailable` with `Retry-After: 5` |
| opening a connection (`_CONNECT_TIMEOUT_S`) | 3 s | the same |
| one statement, client side (`_COMMAND_TIMEOUT_S`) | 8 s | the same (this one also covers a database that is frozen and cannot answer) |
| one statement, server side (`_STATEMENT_TIMEOUT_S`) | 6 s | the server cancels it, then the same |
| waiting for a lock (`_LOCK_TIMEOUT_S`) | 4 s | the same |

A connection that dies in the middle of a request (reset, closed, server shutting down or
restarting, refused at the next statement, commit or rollback) is the same case: 503
`database.unavailable` with `Retry-After`, also on the sign-in check every route passes first.
A constraint violation or bad SQL is a bug and stays a logged 500.

`/readyz` has its own 2 s limit and never waits longer for the database: it answers `database: down` at most 2.5 s after it is asked, so a monitor that polls every 0.5 s sees the freeze within 3 s (the fault test allows 5 s). The ping it started keeps running to its own end (at most the 8 s statement limit); until then further probes answer `down` at once, so `/readyz` can stay down for up to about 10 s after the database returns.
Where the limits do **not** apply, and why that is safe (each checked in the code, not by a
long run): schema migrations (Alembic builds an engine without limits), backups (`pg_dump` and
the file copy run outside the app), the periodic maintenance, the memory rollup and retention
passes, the frame retention passes and the vector backfill (the unlimited pool), the engine's
writes (a stream buffers rows while the database is away and writes them when it is back), the
note writers, alert delivery and monitors. The timeline export
(`GET /runs/{id}/decisions`) pages by keyset: one short statement per page of at most 1000 rows, so
the 8 s limit applies to a page, never to the whole export. Search and the other memory routes
use the API pool; a search that needs more than 6 s on a very large history answers 503 and can
be asked again (not measured on a large table).

### Disk space

Frames (the analysis ring, event and note pictures) are written to
`<data dir>/app/frames` on the host (`/data/frames` in the container). Uploads and backups are in other directories and are never touched by the
passes below.

How much a frame takes depends on the stream's picture size ([models.md](models.md#picture-size-per-camera)):
on the bench clips a frame is about 16 kB at 448 px, 42 kB at 896 px and 66 kB at 1280 px (robot clips; the
table there has the others), so a full 10-minute ring of one stream is about 49, 125 and 199 MB. A
stream set to a larger size writes larger frames from its next start; frames already stored keep their
size, and the passes below count real bytes.

| Mark (free space of the volume) | Default | What happens |
|---|---|---|
| warning (`OPENSPAN03_DISK_WARN_FREE_PERCENT`) | 10 %, at most 50 GB | `GET /system/status` shows `storage.level: low` with the free space: act before it is full |
| low-water (`..._LOW_WATER_PERCENT`) | 5 %, at most 20 GB | the emergency pass starts |
| high-water (`..._HIGH_WATER_PERCENT`) | 8 %, at most 30 GB | the emergency pass stops when this much is free |
| full | writes fail | `storage.level: full`; every running stream is `degraded` with the note `disk_full` within a beat, and it goes about 3 s after a write works again (this note is true whoever filled the disk, and does not depend on the rules below) |

Each mark is `min(percent of the volume, ceiling)`; `storage` in the status shows the effective
bytes (`low_water_bytes`, ...). Why: the percentages alone suit disks up to a few hundred GB,
but 5 % of a 2 TB disk is 100 GB, far more than needed to keep writing, and the pass would start
(and the warning show) long before anything is wrong; the ceilings stop that and change nothing on small disks. There
is no absolute *floor* on small disks: a mark of "at least 2 GB" would be above the whole
free space of a small volume, and the percentage is already the safe side there.
The gap between 5 % and 8 % keeps the pass from running again at once; the warning sits above 8 %
so you see it before anything is deleted.

**By age.** A run that ended more than the stream's `retention_days` ago loses its frames,
except the ones an event (an alert is an event) or a note's keyframe points to: those stay so
an event keeps its picture (until retention removes the event itself: [Retention](#retention)).
A stream without `retention_days` keeps its frames, like its decisions. The pass runs 5 s after
start and then every hour. The kept frames of a run that is still live are removed by retention
([Retention](#retention)); this pass also removes the kept files a retention pass cut short left
without their row.

**Emergency pass.** Every 30 s the app looks at the free space. Under the low-water mark it
decides, in this order:

1. **Measure first.** It adds up the bytes it *could* delete: frames not in use (see below), of runs
   that are not writing now. If even all of them together would not bring free space to the
   high-water mark, **the disk is being filled by something else** (a media library, models, the
   database) and deleting Open-Span-03's history would lose data without helping: **nothing is
   deleted**. The status says so in `storage.note` with the code `disk_full_other_data` ("The disk
   is 96 % full, but the frames Open-Span-03 could free are only 1.2 GB of it: freeing them would not
   help. Free space on this disk or move the data directory."). This is logged once when it starts
   (and when it ends), not at every check, and the disk is not scanned again for 5 minutes unless free space has moved by more than 0.5 % of the volume meanwhile.
   `OPENSPAN03_DISK_DELETE_ANYWAY=true` opts out of this rule (default off).
2. **Keep-recent floor.** Frames younger than `OPENSPAN03_DISK_KEEP_RECENT_HOURS` (24; 0 switches the
   floor off) are never deleted by this pass, so a live incident's last day survives. If the
   frames older than the floor would not reach the target by themselves, nothing is deleted and
   `storage.note` is `disk_recent_floor`, with the numbers: history is only given up when that
   cures the shortage. Free space, or lower the floor.
3. **Oldest first, stopping at the mark.** It deletes in batches of 500 files, oldest first, and
   reads the volume's free space again after each batch (other writers change the picture), and
   stops as soon as the high-water mark is free. Every new plan after a batch must pass rule 1 and 2
   again (history goes only while what may still be deleted reaches the target), and once the pass
   has deleted as much as it set out to free, it stops with `disk_full_other_data` when free space
   rose by less than half of that: another writer takes the space as fast as it is freed, and more
   deleting would not cure anything. It looks again only after the 5 minutes above.
4. **Capped.** One pass deletes at most 20000 frames or 10 GB; if that is not enough the next check
   (30 s later) goes on until the high-water mark, even if free space is already above the low-water
   mark. A pass therefore never runs for minutes.

It never takes:

- the frames of a run that is writing now,
- frames that an event, an alert's event or a note points to, unless `OPENSPAN03_DISK_LAST_RESORT=true`: then, and only when nothing else is
  left, those go too, oldest first, and are counted apart (`last_resort_frames`),
- uploads, backups, the database (they are not in the frame directory).

Everything blocking (listing the directory, deleting files, reading the volume) runs in worker
threads; the event loop only asks the database which files of a chunk are in use. Each pass is
logged as a warning with the numbers, and `GET /system/status` shows `storage.emergency`
(passes, frames deleted, bytes freed, `last_result` in one sentence), `storage.note` and `storage.age`.
`OPENSPAN03_DISK_EMERGENCY_SWEEP=false` switches the emergency pass off; the age pass stays.
Why these defaults: frames older than their ring are the cheapest thing to lose (an event keeps its
picture, a note its keyframe), and an analysis that cannot write frames is worse than one that
lost old frames. If the disk is full of something else (uploads, backups), the pass frees what it
can and says in `last_result` that the target was not reached.

## What happens when things break

`./x fault-test [scenario...]` applies each failure below to the production images, on a real
clip played as a looped test camera (a live monitor) plus one batch run, then removes it and
checks the recovery without any manual step. The inference nodes are a fake behind a fault
proxy (refuse, hang, slow, HTTP 500, cut mid-response); the database, the API and the data
volume are stopped, paused, killed or filled by name. The full suite takes about 69 minutes on the test machine (one run; no file in
`docs/benchmarks/` records it), runs only on a Docker host (set `OPENSPAN03_BENCH_DIR` to a folder with
`security/clips/*.mp4`), and removes its stack. `./x fault-test --smoke` (a 60 s camera cut and a
30 s database freeze) is a step of `./x gate`; the full suite is not. Each case ends in a result line: expected, observed, verdict
(holds or defect) and the seconds to recover. A known defect is a test marked
`xfail(strict=True)` with its reason, so the run goes red the day it is fixed. Times and bounds
below are test bounds on a shared machine, not measurements.

| Failure | What you see | Recovery |
|---|---|---|
| fast model refused, 5xx or cut mid-response | stream `paused`, "fast endpoint unavailable / down: waiting for it to come back"; beats are dropped, not queued; no rows are invented | by itself, a few seconds after it is back |
| fast model hangs or answers slower than the 3 s deadline | after 2 missed beats in a row (a beat that never gets its turn within 3 s, or runs past 6 s, once it has it) the stream is `degraded` with `fast_endpoint_slow` (the detail names the deadline waited); beats are skipped, not queued (the 6 s limit is for the whole answer, however slowly it trickles in); the breaker later turns it into `paused` | by itself; the note clears at the first answer in time |
| deep model down | stream `degraded`, "deep endpoint down: state changes are not confirmed"; events carry `confirmed: null`, then `true`; ask compiling falls back to the heuristic with a warning | by itself |
| fast model's server refuses every request (HTTP 400 and the like: `llama-server` restarted without `--mmproj`, a provider switched to a text-only model or a model name the server rejects) | after 2 refused beats in a row the stream is `degraded` with `fast_endpoint_refused` (instead of staying at `starting` or `running` with nothing shown): the detail says what to check, `raw` carries the server's own message (cleaned, at most 500 characters), `limited_by` is `none` (the server answers at once: not overload); nothing is read meanwhile | the note clears at the first answer; fix it under Settings > Models (the test call there names the same problem) |
| deep model hangs or is slow | the stream is `degraded` with the cause `deep_endpoint_slow` ("The deep model answered too slowly"; a note when something worse is also wrong; not failed). One missed confirmation is enough: it is the only sign that a change went out unconfirmed, and `stats.unconfirmed` counts them. When the deep model also writes memory notes, a miss now and then at the busiest moments of a shared GPU is expected: a less busy GPU or fewer notes is the cure; a change stands as unconfirmed after 6 s at most (one deadline counted from the change), so its event, alert and webhook come at most 6 s plus a beat late; a memory question waits up to 75 s | by itself; the note clears at the next answer, or 60 s after the last miss |
| embed or perception down (System > Perception shows the last reading of a perception service that stopped answering, greyed, with its age) | notes are saved without vectors; search runs on words only and says so (`method: text`, [memory.md](memory.md#search)); boxes disappear; beats go on | by itself; the vector backfill embeds the notes written meanwhile ([memory.md](memory.md#notes-without-a-vector-the-backfill)); keyframe image vectors are not backfilled |
| camera cut 5 s, 60 s, 10 min, flapping, wrong password | stream `degraded` with the source reason, one outage is one gap, one incident, no alert storm | reconnects by itself |
| database restarted | requests answer 503 `database.unavailable`, `/readyz` is not ready, decisions are buffered and written afterwards, no duplicate or lost row, sessions stay valid | by itself |
| database stopped 60 s | as above; an alert whose incident starts meanwhile is held in memory (cap 200 alerts and 2000 changes, then the newest are dropped and counted) and written when the database is back, once, with the incident's true start and `"delayed": true`; the stream's `database_down` detail says how many are held | by itself; held alerts are lost if the app process dies first |
| database frozen (`pause`) 30 s | API requests answer 503 `database.unavailable` within the [limits](#database-limits) instead of waiting for the freeze; `/readyz` answers within 2.5 s (not ready); the engine's own writes wait | by itself |
| data disk full | uploads refused with a coded problem, no partial file; a frame that cannot be written is skipped and the analysis goes on; every running stream is `degraded` with the note `disk_full` within a beat; the database on its own volume works; old frames are freed by the [emergency pass](#disk-space) when that cures the shortage | the app writes again as soon as there is space (the note goes about 3 s later) |
| API process killed (SIGKILL, out of memory) | the container comes back by itself after a crash or an out-of-memory kill (`docker kill` is not restarted by the restart policy: start it with `docker compose ... up -d`), the same run resumes once without stage restarts (dropped-beat counts continue from the stored total), the outbox delivers each alert at least once (see below); alerts and changes held for a database that was away at the time are lost | by itself once the container is running again |
| webhook receiver slow or answering 500 for 2 minutes | deliveries are retried with backoff (10 s doubling) and the breaker opens; each alert arrives after the receiver is back, at least once (a database failure between a delivery and its bookkeeping sends it again after the 60 s lease: a receiver ignores an `X-OpenSpan03-Delivery` id it has seen); a 400 goes to the dead letters and can be requeued | by itself |

The backup tool exits non-zero with a message when it cannot write (checked by
`deploy/fault-test/host-checks.sh` on the host).
