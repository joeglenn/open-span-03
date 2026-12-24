# Upgrading

How to move a running install to a newer release and back. The commands for each tool are
in [operations.md](operations.md) and [backup.md](backup.md); this page is the order to run them in.

## Before: back up

```sh
tools/openspan03-backup backup          # on the app host, from the current release
tools/openspan03-backup verify <archive>
```

`tools/deploy` takes this archive itself when the release it deploys has migrations that have not
run yet (`<data dir>/backups/openspan03-backup-<time>-r<revision>.tar`, verified before it migrates;
`--no-backup` skips it). The archive holds the database, the frames, the uploads and `secret.key`,
and it is the one a rollback past a migration needs. Copy it off the host when the release is a big one.

## Upgrade

```sh
OPENSPAN03_REMOTE_HOST=<ssh destination> tools/deploy <git-ref>
```

What `tools/deploy` does, in order:

1. exports the ref with `git archive` to `<remote dir>/releases/<sha>`;
2. builds `openspan03-api:<sha>` and `openspan03-web:<sha>`;
3. starts the database and, when the release has migrations that have not run yet, takes a full
   backup with `tools/openspan03-backup backup`, verifies it and stops if that fails (`--no-backup`
   skips it);
4. runs the migrations with the new image (`openspan03-api-start migrate`);
5. brings the stack up on the new images and waits for `/readyz`;
6. runs `deploy/smoke.sh`;
7. records the release and prunes all but the last three (and their images), never the one that ran
   before;
8. prints the rollback commands.

Migrations run forward only. They are tested against data: for each revision of the chain
(`backend/tests/integration/test_migration_chain.py`) the schema is built at that revision,
filled with streams, asks, runs, decisions, events, notes, tokens, webhooks, outbox items
and tracks, upgraded to head, and read back through the app's repositories. A revision added
later is upgraded through by the same test without an edit; give it a seed when it changes
the shape of stored data.

## Unacknowledged alerts now go after N + 30 days (1.2.1): read this first

1.2.0 kept every alert nobody had acknowledged, with its event and picture, for ever. 1.2.1 keeps
such an alert 30 days past its stream's "Keep history for (days)" setting (`OPENSPAN03_RETENTION_UNACKED_EXTRA_DAYS`),
then removes it with its picture. Only streams with that setting and unacknowledged alerts older than
N + 30 days are affected; streams that keep everything keep every alert.

**The first day only counts, once per database, unless the grace hours are 0.** The first time
1.2.1 runs against the database (the settings row `retention.unacked_since` records when) such
alerts are only counted for `OPENSPAN03_RETENTION_GRACE_HOURS` hours (24 by default). **If your env
file sets `OPENSPAN03_RETENTION_GRACE_HOURS=0`, there is no counting period: unacknowledged alerts
older than N + 30 days are removed on the first retention pass, within about 5 minutes of the
upgrade** (a small value gives a correspondingly short period). In that case, before upgrading,
remove that line or set it back to 24, or set `OPENSPAN03_RETENTION_DRY_RUN=true`, or raise
`OPENSPAN03_RETENTION_UNACKED_EXTRA_DAYS`.

During the counting period the System page says until when (`storage.retention.unacked_grace_until`).
On a database that ran 1.2.0 the log also says `would remove N unacknowledged alerts older than ...`
and the page says how many (`unacked_would_remove`); that number can read low while a pass is
running. On a database that goes straight from 1.1.x to 1.2.1 this period and 1.2.0's upgrade grace
below run together: retention removes nothing that day, the separate count stays 0 and that log line
does not appear; those alerts are counted inside the events figure of what would be removed.
Restarts do not start the period again; `alembic downgrade 0013` removes the row.
To see the alerts: the Events page filtered to "Not acknowledged", or
`GET /events?stream_id=<id>&kind=alert&acknowledged=false&until=<now minus N + 30 days>`.

**Acknowledging does not keep an alert**: an acknowledged one follows N days. To keep them, raise the
stream's setting or `OPENSPAN03_RETENTION_UNACKED_EXTRA_DAYS` before upgrading, or set
`OPENSPAN03_RETENTION_DRY_RUN=true`. The rules are in [operations.md](operations.md#retention).
1.2.1 has no migration; going back to 1.2.0 keeps what 1.2.1 has removed removed.

## Retention now covers live runs (1.2.0): read this first

**If any stream has "Keep history for (days)" (`retention_days`) set, this release starts removing
its old events, heatmaps and boxes (localizations), kept event and note pictures, and (when the
number is under 30) scene notes**, also on cameras whose run never ends. Before, such a stream only
lost old decisions, and the frames of runs that had ended; a camera running 24/7 kept the rest for
ever. Streams with the setting empty (the default) keep everything, as before.

To keep what you have: before upgrading, clear the setting (or raise it) on each camera, in the
camera form or with `PATCH /streams/{id}` `{"retention_days": null}`. To see first what would go:
for 24 hours after the upgrade (`OPENSPAN03_RETENTION_GRACE_HOURS`, `0` for none) retention removes
nothing (decisions included; the 30-day scene-note rule and the low-disk safety net run as before) and only counts: the log says `retention: stream S: would remove ...` at INFO every 5 minutes,
and the System page (and `storage.retention` of `GET /system/status`) shows the numbers and
when removal starts. `OPENSPAN03_RETENTION_DRY_RUN=true` keeps it counting only, for as long as it is
set: retention and the scene-note rule delete nothing, decisions and old scene notes included (older
versions trimmed decisions; with this setting they stay too); the low-disk safety net still runs. The table of the three counting modes is in
[operations.md](operations.md#retention).

**The grace happens once per database.** It starts the first time 1.2.0 runs against the database
(the settings row `retention.live_since` records when) and ends 24 hours later; restarts do not
start it again. The System page (and `storage.retention.grace_until` of `GET /system/status`) says
when it ends. If a test build of 1.2.0 ever ran against this database, the grace may already be
over: before upgrading, `select value from settings where key = 'retention.live_since'` must return
no row (delete the row to get the 24 hours again). Going back with `alembic downgrade 0013` removes
the row; restoring the backup taken before the upgrade does too (the row is not in it).

**The old version keeps working until it is replaced.** `tools/deploy` takes its backup and runs the
migration while the old version is still running, and the old version goes on trimming decisions under
the existing setting until the new one replaces it. In a rehearsal with a stream keeping 7 days and
maintenance every 30 s, 1.1.3 removed 10,000 of its old decisions while `tools/deploy` was building
the new images, two seconds before the backup started; 1.2.0 removed none in its grace (its marks
table stayed empty). On an install with
months of history the backlog is removed in small batches over many passes (at most 20000 rows of
each kind per stream every 5 minutes, shared by all of the stream's runs; a year of a 24/7 camera
takes about two days), never in one go; the log and the System page show progress.

After the upgrade, lowering a stream's setting (or setting one where it was empty) also waits: for
24 hours (`OPENSPAN03_RETENTION_HOLD_HOURS`, a setting of its own; `0`: no wait and no undo window)
removal goes on at the previous setting (counted back from the stream's newest data too; nothing at
all if it was empty) and only counts what the new one would remove; setting it back cancels it. The app asks for a second step before such a save; an API client gets no dialog, only
this wait ([api.md](api.md#retention)). The MCP tools cannot change the setting.

Migration `0014` adds one table, `run_trims` (where each run's kept history starts), two columns
on `streams` (`retention_held_days`, `retention_hold_until`: the cooling-off), and one partial index
on `events` (`ix_events_standing`: the newest standing change of each ask and state is found by it
instead of by sorting the stream's events). It changes nothing that exists. In a rehearsal on a copy with 1.79 million events (2.0 GB database) the backup before the migration took 82 s, the migration and the start about 18 s, and the index build held its lock on `events` (writes wait, reads go on) for about 2 s. `alembic downgrade 0013`
drops them; what retention has removed by then stays
removed, so going back with everything means restoring the archive `tools/deploy` takes before the
migration. The backup tool takes the new table and columns with the rest (the backup test checks
both, and that an older archive comes back with neither).

## The camera templates migration (1.1.0)

Migration `0013` adds one table, `camera_templates`, for the templates users make themselves. It
changes nothing that exists and copies nothing: an upgraded install has no templates of its own
until someone makes one (the four built-in ones are part of the code), and the demo clips keep their
routes, files and streams. `tools/deploy` takes its usual backup first; the archive carries the new
table (the backup tool takes the table list from the schema, so a restore loads it with the rest).
`alembic downgrade 0012` drops the table with whatever templates it holds, so, as always, going back
means restoring the archive taken before the upgrade (below). A new setting,
`OPENSPAN03_MAX_CAMERA_TEMPLATES` (default 100), caps the templates of your own.

## Upgrading from builds before 1.0.0

Version 1.0.0 is the first published release. The 0.1.0 builds that came before it were never
published, and upgrading one needs nothing special: take the backup above, run `tools/deploy`, and
the migrations bring the database forward.

One thing only concerns those builds. They had a screen-recording guide feature, which is not part of
the project any more. Migration `0012` deletes every guide with its steps and settings, and at its next
start the app removes the step pictures the guides kept in the frame directory (`guide-*` runs and
`guide-spool/`) and logs how many directories went. The recordings the guides had uploaded stay as
uploads no stream uses, and the maintenance pass deletes unused uploads by their age: every one older than
`OPENSPAN03_UNATTACHED_UPLOAD_HOURS` (default 6) goes at the first pass, which runs once when the upgraded
app starts. With the setting at `0` the sweep is off and they stay under `<data>/uploads/`. The backup
taken before the migration is the only copy of the guides. The `OPENSPAN03_GUIDE_*` settings are no
longer read; remove them from your env file. A new install has none of this.

## Roll back

Migrations are **not** guaranteed to work with older code, so an older release is never started on
a database that a newer one has migrated. What you can do depends on whether a migration ran
since that release; `tools/deploy` compares the database with the migrations the previous release knows
(so a release that migrated and then failed its smoke test counts too) and prints the right commands at its end (after the first deploy over an
install started from a checkout, [install.md](install.md), they go back to that checkout and its images).

**No migration ran** (the deploy said "still fits the previous release"): the database still fits the
previous release, so a code-only switch is safe. Start that release's images and move the link:

```sh
OPENSPAN03_ENV_FILE=<env file> OPENSPAN03_RELEASE=<old sha> docker compose -f <base>/releases/<old sha>/deploy/compose.yaml -p openspan03 --env-file <env file> up --detach --wait
ln -sfn <old sha> <base>/releases/current
```

**A migration ran** (the deploy that ran it took a backup first): going back means restoring the archive
taken before the upgrade, with the **old** release. Everything saved after the upgrade (frames,
notes, decisions, setting changes) is lost; it is the price of an older schema.

```sh
OPENSPAN03_RELEASE=<old sha> <base>/releases/<old sha>/tools/openspan03-backup restore --force <archive> --env-file <env file> --project openspan03
ln -sfn <old sha> <base>/releases/current
```

`restore` rebuilds the schema with the old release's own migrations, loads the rows, restores the
files, starts the old release's stack and runs the smoke test. (Without `--force` it refuses, as
the install is not empty.) The deploy prints these two lines with the real paths.

**What refuses, and how.** Deploying an older ref over a migrated database is refused before
anything changes: `tools/deploy` compares the database's revision with the revisions of the ref it
is deploying, prints `REFUSED: the database is at migration revision ..., which release ... does
not know`, lists the archives in `backups/` that fit (newest first) with the restore command for
each, and exits with code 3. The running app, its containers and the database are not touched, and
no backup is taken. The same check is in the API image's start script: started by hand on such a
database it prints one message and exits with code 78; it neither migrates nor serves. Both say
the same thing: restore an archive taken before the upgrade, or deploy the newer release again.

All of this is run by `./x deploy-test` (a gate step, `deploy/deploy-test/run.sh`, stages 6 and 7b): an
upgrade with a migration, the refusal with the app left untouched, the printed restore command,
then `/readyz` and the pre-upgrade data on the older release.

Restoring an archive into a release **older** than the archive is refused by the restore tool too
(exit 4): it compares the archive's revision with the migrations of the checkout it runs from.
Restoring an archive **older** than the release works and migrates it forward, which is also how a
backup from last month is brought into today's release.

## Not covered

- Downgrading the schema with `alembic downgrade` is not part of the procedure; restore instead.
- Model servers are upgraded on their own; the app host does not care. Saved addresses live in the database ([providers.md](providers.md#upgrading-an-existing-install)).
