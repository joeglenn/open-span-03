# Changelog

All notable changes to this project are listed here, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- **All-in-one image** (`deploy/aio.Dockerfile`, `./x aio [test]`, [docs/aio.md](docs/aio.md)): web, API and PostgreSQL with pgvector in one container for a one-machine install with a single `docker run`; built from the API and web images, data in one `/data` volume. The three-container stack stays the production setup.
- `OPENSPAN03_API_HOST` for `deploy/api-start.sh` (default `0.0.0.0`).

### Fixed

- Deleting a question on a running stream no longer stops every write of that run, and an alert of a deleted question no longer holds every later alert of the install.
- Adding, changing or removing a question's alert on a running stream takes effect at once, not at the end of the run.
- Resuming a run takes the question's open state change, never an alert of the same moment, and a question whose stored state read "unknown" resumes from its events.
- Monitors page: a camera started by hand shows its switch on, and one switch-off stops it (it showed "Running" with the switch off and took two clicks).
- The Live page notices the stream's next run instead of showing "Live" over a frozen picture; a failed question change undoes only that question; an Events filter change no longer mixes in the old filter's older page.
- `GET /runs/{id}/localizations` reads only the requested page; requests for unknown stream ids no longer leave a lock behind; `/ws/ping` closes with 4401 when its session or token ends; `OPENSPAN03_LOG_LEVEL` is read in any case; compile previews decode at most two sample frames at once.
- Memory growth: the scheduler's record of finished calls and the link service's preview lookups are trimmed.
- The hourly frame age pass opens only the runs it checks; a new `secret.key` is synced to disk.
- Perception: a frame that fails alone fails only its own job; `requirements.txt` is a hashed lock.
- Restore keeps the install's `secret.key` when the archive has none; a backup is verified before `--keep` removes older ones; `OPENSPAN03_KEEP_RELEASES` must be 2 or more; the dev stack's database and API listen on 127.0.0.1 only.
- **Alerts** survive a restart: a pending wait goes on, and an incident that has alerted does not alert again. Editing a question during an incident keeps its alert, disabling the question stops it, and alerts carry the question as it reads now. Alerts of all cameras go on while a question is deleted; a state that went off during a database outage does not alert, nor does a camera whose restart with changed questions failed. One alert that cannot be stored no longer blocks those of every camera; a file that ends with the state still on alerts if it lasted long enough; an alert no longer waits for the next frame of a camera that was cut off, nor for another webhook's delivery.
- A database outage of about an hour no longer stops a running camera from being stored for good (the retry delay overflowed; camera, monitor, memory, High detail and login lockout delays had the same fault).
- Monitors: switching a camera on after it was started and stopped by hand starts it; Stop holds after a question was disabled and enabled again; a window that starts in the hour skipped in spring opens on time; a schedule set on a camera started by hand is followed. Editing a camera no longer stops a run started by hand or resets High detail, and the switch no longer sticks to an old click.
- Cameras with weeks of history: the camera list and the current answers no longer read the whole history (they ended in a 503), a resume at app start neither, and cameras and questions can be deleted. A full disk is freed much sooner.
- Perception: a model load that failed once is tried again without a restart, and a heatmap model that cannot run no longer takes the boxes away (note `heatmaps_unavailable`); heatmaps come back on a still scene too. OWLv2 no longer needs 10 GB for a very long or very large picture.
- Security: a sign-in with the old password during a password change leaves no session behind. A malformed `Origin` or `Host` header gives 403, not 500.
- A question with an infinite or NaN number is refused with 422, and one stored before can be read and deleted again.
- Acknowledging an event no longer erases its end time or confirmation. Webhooks and HTTP cameras work when the first address of a host is dead. A link check has one overall time limit.
- MCP server: tools keep working after a client of the HTTP transport disconnects; `--insecure` also applies to `wait_for` and live frames.
- Pages keep their data when a refresh fails and say that it may be out of date, answers slower than the refresh interval arrive, and one that takes over a minute is given up and asked for again. The Live page keeps an open question and typed text when the run restarts; the decision trace loads on a live run; selecting text no longer closes a dialog; the link check no longer sticks on "Checking"; the Library asks before it deletes a stream.
- Events page: no gaps after a long sleep, "Try again" when older events cannot be loaded, readable on a phone, Acknowledge off for a read-only sign-in.
- All-in-one image: the documented backup works for the hardened run too (it made an empty archive) and is private; the container starts after a power loss; a second container on the same `/data` is refused.
- Stopping the API waits at most 5 s for open requests, so buffered decisions are stored.
- `tools/deploy` never prunes the release that ran before, and the rollback it prints fits the database, also on a first deploy and after a release that migrated and then failed. `tools/openspan03-backup`: a restore checks the free space, `verify` needs no install, `releases/current` works, `--with-demos` works after a demo was run, the remains of killed backups are removed (or, if they belong to another user, named in a warning), and a frame that vanishes during a restore's space check does not stop it. The rollback steps in docs/operations.md, wrong after a migration, are gone: see docs/upgrade.md.

### Removed

- Unused code: the frame store's `sweep`, the `Grounder` port and the chat client's `locate`, and unused frontend exports.

## [1.2.1]

### Upgrade notes (read first)

**Unacknowledged alerts are no longer kept for ever.** 1.2.0 kept every alert nobody had acknowledged, with its event and its picture, however old. From this release such an alert is kept 30 days longer than its stream's "Keep history for (days)" setting (N + 30 days), and then removed with its picture like the rest of the stream's old history.

Who is affected: only streams that have "Keep history for (days)" set **and** have unacknowledged alerts older than that number of days plus 30. Streams with the setting empty (the default) keep every alert, as before. Nothing else that retention keeps changes: an event still going on and each question's latest change stay.

For `OPENSPAN03_RETENTION_GRACE_HOURS` hours (24 by default) after 1.2.1 first runs against a database, once per database, these alerts are only counted, not removed. **If your env file sets `OPENSPAN03_RETENTION_GRACE_HOURS=0`, there is no counting period: unacknowledged alerts older than N + 30 days are removed on the first retention pass, within about 5 minutes of the upgrade** (a small value gives a correspondingly short period). In that case, before upgrading, remove that line or set it back to 24, or set `OPENSPAN03_RETENTION_DRY_RUN=true`, or raise `OPENSPAN03_RETENTION_UNACKED_EXTRA_DAYS`.

During the counting period the System page says until when (`storage.retention.unacked_grace_until` of `GET /system/status`). On a database that ran 1.2.0 the log also says `retention: stream S: would remove N unacknowledged alerts older than ...` and the page says how many (`unacked_would_remove`); that number can read low while a pass is running. On a database that goes straight from 1.1.x to 1.2.1, this period and 1.2.0's upgrade grace run together: retention removes nothing that day, the separate count stays 0 and that log line does not appear; those alerts are counted inside the events figure of what would be removed.

To see which ones would go, before or after upgrading: the Events page filtered to "Not acknowledged" and the stream, or `GET /events?stream_id=<id>&kind=alert&acknowledged=false&until=<now minus N + 30 days>`.

**Acknowledging an alert does not keep it**: an acknowledged alert follows the stream's N days and goes sooner. To keep these alerts, raise the stream's setting, or raise `OPENSPAN03_RETENTION_UNACKED_EXTRA_DAYS` (the days past the setting, 30 by default), or set `OPENSPAN03_RETENTION_DRY_RUN=true` (retention then removes nothing for as long as it is set).

This release has no database migration ([docs/upgrade.md](docs/upgrade.md#unacknowledged-alerts-now-go-after-n--30-days-121-read-this-first)).

### Changed

- An alert nobody has acknowledged is kept 30 days past its stream's retention, with its event and picture, then removed like the rest (`OPENSPAN03_RETENTION_UNACKED_EXTRA_DAYS`; 0: no extra time). The 30 days are counted from the cutoff retention works with, so the waiting period after a shorter setting, the newest-data rule, the dry-run setting and a clock pause apply to it too. The hint under the setting and the confirmation before a shorter one say so.
- How often the disk-use figures refresh is a setting, `OPENSPAN03_STORAGE_USAGE_INTERVAL_S` (30 minutes, as before).

### Fixed

- The System page shows retention failures truthfully: a failure is counted for the whole pass and shown until a pass runs clean (before, a stream that failed every pass showed no failure while the next pass ran), a month partition drop that fails is counted (it was only logged), and a failed hourly frame pass is shown.
- A failed retention plan is said as such: "Retention did not run on the last pass: ...; nothing was removed by retention", not "Retention failed for 1 stream ... (the others went on)".

## [1.2.0]

### Upgrade notes (read first)

An install where no stream has "Keep history for (days)" set loses nothing it did not lose before: nothing changes for it.

**Read this before upgrading if any stream has "Keep history for (days)" set.** Such streams will, 24 hours after the upgrade, start losing the old events, pictures, boxes, heatmaps and frames they have kept until now (before, only their old decisions and the frames of ended runs went). For those 24 hours retention removes nothing (decisions included), while the 30-day scene-note rule and the low-disk safety net run as before: the log says what would go (`retention: stream S: would remove ...`) and the System page shows it under disk use. To keep everything, clear or raise the setting on each such camera before upgrading, or set `OPENSPAN03_RETENTION_DRY_RUN=true`: then retention and the scene-note rule delete nothing, decisions and old scene notes included, and only report, while the low-disk safety net still runs. The 24 hours happen once per database, from the first time 1.2.0 runs against it ([docs/upgrade.md](docs/upgrade.md#retention-now-covers-live-runs-120-read-this-first) says how to check). What each counting mode does:

| | `OPENSPAN03_RETENTION_DRY_RUN=true` | The upgrade grace (the first 24 h of 1.2.0 on a database) | A stream's waiting period (a day after a shorter setting) |
| --- | --- | --- | --- |
| Decisions, events, heatmaps, frames, the stream's scene notes | nothing removed | nothing removed (decisions included) | removed only as far as the previous setting allows; nothing if it was empty |
| Scene notes older than 30 days, once summarised, with their keyframes (the memory rule, every stream, as before 1.2.0) | kept | removed as before | removed as before |
| The low-disk safety net | runs | runs | runs |
| Where a run's kept history starts (the Watch view) | does not move | does not move | moves only as far as the previous setting removes |
| Logged and on the System page | `would remove ...` | `would remove ...`, and when the grace ends | `would remove ...` for the new value, and when removal starts |
| Ends | when the setting is removed | at `grace_until` (`OPENSPAN03_RETENTION_GRACE_HOURS`) | at `retention_hold_until` (`OPENSPAN03_RETENTION_HOLD_HOURS`); setting it back ends it at once |

This release has a database migration (`0014`: one new table, two columns on `streams`, one index on `events`); `tools/deploy` takes its usual backup first. See [docs/upgrade.md](docs/upgrade.md#retention-now-covers-live-runs-120-read-this-first).

### Added

- "Keep history for N days" now also removes old events with their pictures, boxes and heatmaps, scene notes, and frames, also on streams that never stop. Always kept: the last N days (counted back from the stream's newest data, so a camera that was off keeps its last N days), events still going on, each question's latest change, and alerts nobody has acknowledged. Old history goes in small batches every few minutes, never in one go.
- Before a shorter setting removes anything, the app asks for a second step that names the date before which history goes; after saving there is a one-day wait (`OPENSPAN03_RETENTION_HOLD_HOURS`) in which removal goes on at the previous setting only, and setting it back in that day cancels it.
- Disk use per stream on the System page: frames on disk, an estimate of the database share, growth per day over the last 24 hours, oldest data kept, the retention setting, and the totals with free disk. A camera that keeps everything says about how much it adds a day.
- The setting is on the camera form and on the live page's stream settings.

### Changed

- With `OPENSPAN03_RETENTION_DRY_RUN=true` retention and the scene-note rule delete nothing, not even old decisions or scene notes older than 30 days; the low-disk safety net still runs.
- Every database connection uses UTC.

### Fixed

- The Watch view no longer offers moments of a run that retention has removed; it opens a link to such a moment where the kept history starts and says so.

## [1.1.3]

### Changed

- The built-in Driveway / parking template asks "Is a vehicle driving?" in place of "Is a vehicle moving?". Streams already made from a template keep their asks.

### Removed

- "Are the lights on?" and "Is the entrance door open?" (Shop or office interior) and "Is the door open?" (Front door / entrance) are no longer in the built-in templates: they did not answer reliably on real footage. You can still write such questions yourself.

### Added

- A note on the Driveway / parking template that its questions count every vehicle in view, including a street or car park in the background.
- The Use and Add to a stream dialogs of a template show the template's description.

### Docs

- A trial of the Driveway / parking and Shop or office interior templates on real footage ([docs/benchmarks/template-trial-more.md](docs/benchmarks/template-trial-more.md)).

## [1.1.2]

### Fixed

- A count question's shown count could stay at an old value on a still scene. When the picture changed too little for the app to notice (a person walking up to a door covers only a few pixels), the detectors' last count was reused for every later frame without ever going stale, so "How many people are in view?" stayed at 0 while the model saw a person; in a shop it rose 12 s late and stayed at 1 for half a minute after the room was empty. The detectors now look again every two seconds or so for count questions even when the picture seems unchanged.
- Counts from the slower detector (SAM 3) that arrived after such reused frames were thrown away as out of date; they are now used.

## [1.1.1]

### Fixed

- A stream slowed by the deep model, or with a full data disk, now says so (`deep_endpoint_slow`, `disk_full`) instead of "running with fewer features than the asks want".
- The app no longer keeps skipped events in memory for the whole run, and it forgets a deleted stream's runtime, locks and metric series.
- A start request that was queued behind a delete no longer starts a run for the deleted stream.

## [1.1.0]

This release has a database migration (`0013`, one new table). `tools/deploy` takes its usual backup first; see [docs/upgrade.md](docs/upgrade.md#the-camera-templates-migration-110).

### Added

- Camera templates: four built-in sets of questions for a kind of camera (front door / entrance, driveway / parking, yard / wildlife feeder, shop or office interior). Paste your own camera's link, name the stream, leave out any question, and the stream is made with its questions in one step; or add a template's questions to a stream you already have. They are suggestions and have not been measured. See [docs/templates.md](docs/templates.md).
- Templates of your own: make one, edit it, duplicate any template (a built-in one too), delete it, or save the questions of a stream as a template from the menu beside the Asks heading. The API has `/api/v1/camera-templates`; a new setting, `OPENSPAN03_MAX_CAMERA_TEMPLATES`, caps them.
- A "Demo clips" section on the Templates page, below the templates, holds the five ready-made demo scenarios that used to be the templates.

### Changed

- The Templates page is about camera types and your own link; the five demo clips moved to their own section. Their API (`/api/v1/templates`) is unchanged.
- Public cam cards no longer show an empty picture area: none of the cams has a preview picture.

## [1.0.3]

### Added

- The System page has a Perception panel: the models of the perception service (heatmaps, boxes and counts, masks), their pinned revisions, which are loaded now, the default detector, problems the service reports, and when it was last read. The system status in the API and the MCP `system_status` tool carry the same details.

### Fixed

- A perception service that answered its health check with a status that is not a word (a list, for example) made the app's probe fail with an error instead of marking the service down.

## [1.0.2]

### Changed

- On the live page, a small "Stream settings: N notes" link under the Asks heading jumps to the stream settings when they hold a note or a problem.
- The heatmap on the video is drawn as a fill only, without a line round the hot regions.

## [1.0.1]

### Changed

- On the live page the Asks come above the stream settings.

## [1.0.0]

First public release.
