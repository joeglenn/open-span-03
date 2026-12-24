# Backup and restore

`tools/openspan03-backup` makes one archive of a running install, checks it, and restores
it. Day-to-day operation is in [operations.md](operations.md); the order of steps for an
upgrade is in [upgrade.md](upgrade.md). It needs bash, Docker with Compose, curl and coreutils on the host. `pg_dump`,
`pg_restore`, `psql` and `tar` run in containers of the stack's own database image, so
nothing else is installed. Run it from a release dir (or any checkout) of the machine that
runs the stack; `--env-file` defaults to `$OPENSPAN03_ENV_FILE`, else `~/apps/open-span-03/openspan03.env`.

```sh
tools/openspan03-backup backup                      # -> <data dir>/backups/openspan03-backup-<time>-r<revision>.tar
tools/openspan03-backup verify  <archive>           # checks the archive without restoring it
tools/openspan03-backup restore <archive>           # into an empty install
tools/openspan03-backup list
```

## What is in an archive

One plain `tar` (mode 0600, with a `.sha256` file beside it):

| Part | Content |
|---|---|
| `manifest.json` | format, creation time (UTC), app release and image, alembic revision, PostgreSQL version, entry count, flags used, and size and sha256 of every part |
| `db.dump` | `pg_dump --format=custom` of the whole database, made inside the `db` container |
| `data.tar` | the API's data dir `<data dir>/app`: frames (rings and pinned), uploads. Sparse files are stored sparse, hard links as links, numeric owners recorded |
| `secret.key` | the key that encrypts stream URLs and webhook secrets (leave out with `--no-secret-key`) |
| `env` | the env file with secret-looking values (`*KEY*`, `*SECRET*`, `*PASSWORD*`, `*TOKEN*`) and URL passwords replaced by `***`; `--include-env` keeps it as it is and warns |

Not in an archive: the secret files in `OPENSPAN03_SECRETS_DIR` (`db_password` is made again
by a restore; `inference_key` is yours to supply), the `postgres/` directory
(the dump replaces it), the one-time `setup-code`, unfinished temp files, and fetched demo
clips unless `--with-demos` (they can be fetched again). `--no-ring` also leaves out the
recent-frame rings and keeps the pinned keyframes that events and notes point to.

**An archive holds the stream credentials' key, the password hashes and every frame. Treat
it as a secret**: keep it mode 0600, copy it only to places you trust, and encrypt it
before it leaves the host.

## Consistency

The database is dumped first (one PostgreSQL snapshot: all tables agree with each other),
the files after. The API keeps running, so the two parts differ by what happened between:

| Between dump and tar | In the archive | What the app does after a restore |
|---|---|---|
| a frame or upload is written | a file without a row | the file is never read; nothing refers to it |
| retention or a deleted stream removes a file | a row without a file (or the file is simply missing) | a missing frame is a 404 (`GET /frames/<id>.jpg`, thumbnails fall back to the nearest kept frame); events and notes still show |
| tar finds a file changed or gone while reading it | the file as tar read it, or none | counted in the manifest (`files_changed_during_backup`) and logged as a warning; the backup still succeeds |

The test `./x backup-test` proves the first two rows: a hook runs between dump and tar,
deletes a kept frame whose row is in the dump and writes a new frame file that has no row,
then restores and checks that the first frame is served, the removed one answers 404, the
new file is on disk without a row, and every other file's checksum is unchanged.

## Options

| Option | Meaning |
|---|---|
| `--out <dir>` | where archives go (default `<data dir>/backups`) |
| `--keep <n>` | after a backup that verifies keep the newest `n` archives (default 7, `0` keeps all) |
| `--with-demos`, `--no-ring`, `--no-secret-key`, `--include-env` | see above |
| `--age-recipient <r>`, `--age-recipients-file <f>` | encrypt with `age`, if `age` is on the host |
| `--gpg-recipient <id>` | encrypt with `gpg`, if `gpg` is on the host |
| `--env-file`, `--compose-file`, `--project` | which install (project default `openspan03`) |

Encryption is used only when asked for and only when the program exists; a request without
it fails with exit 2 instead of writing a plain archive. Without `age` or `gpg` on the host,
encrypt by piping, after the backup, from any machine that has them:

```sh
age -r <recipient> < openspan03-backup-<time>.tar > openspan03-backup-<time>.tar.age
```

`verify` and `restore` open `.age` archives with `--identity <file>` and `.gpg` archives
with the gpg keyring.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | done |
| 1 | failed (database down, `pg_dump`, `tar` or `pg_restore` error, disk full) |
| 2 | bad usage or configuration (missing env file, missing `age`, missing archive) |
| 3 | the archive failed verification (checksum or size mismatch, unreadable part) |
| 4 | refused: the install is not empty, or the archive is newer than this code |

A timer alerts on any non-zero code. The last line a successful `backup` prints on
stdout is the archive path.

## Schedule

A systemd user timer, from the release dir that is `current` (adjust the paths; the
unit runs as the user that owns the Docker access):

```ini
# ~/.config/systemd/user/openspan03-backup.service
[Unit]
Description=Open-Span-03 backup
OnFailure=openspan03-backup-failed.service

[Service]
Type=oneshot
Environment=OPENSPAN03_ENV_FILE=%h/apps/open-span-03/openspan03.env
ExecStart=%h/apps/open-span-03/releases/current/tools/openspan03-backup backup --keep 14

# ~/.config/systemd/user/openspan03-backup.timer
[Timer]
OnCalendar=*-*-* 03:30:00
Persistent=true

[Install]
WantedBy=timers.target
```

`openspan03-backup-failed.service` is yours: mail, a webhook, anything. With cron:
`30 3 * * * OPENSPAN03_ENV_FILE=... /path/tools/openspan03-backup backup --keep 14 || notify`.
Archives are written next to the data by default: copy them to another machine or disk
(the backup of a disk on the same disk is no backup) and keep at least one copy off the host.
A backup needs room for the archive twice while it is built (the parts, then the tar), in a hidden
`.partial-*` directory beside the archives. One that a killed backup left there is removed by the
next backup once nothing in it has changed for a day; one that belongs to another user (a backup run
with `sudo`, say) is only a warning, remove it yourself.

## Verify

```sh
tools/openspan03-backup verify <archive>
```

Checks the `.sha256` file, reads the manifest, recomputes the sha256 and size of every
part, lets `pg_restore --list` read the dump and `tar -t` the data part. It also refuses what a
restore will not take (below). Nothing is restored and the stack is not touched. Run it on the copy that is off the host, after
every copy: it needs Docker and a checkout of this repository there, not the install or its env file. It proves the archive is intact, not that the app starts from it: do a
restore into a scratch install now and then (`./x backup-test` does it on throwaway
volumes).

## Restore

```sh
tools/openspan03-backup restore <archive>            # --force to overwrite a non-empty install
```

1. Verifies the archive as above, and checks that it holds nothing a restore will not take. A
   checksum inside the archive only says it was not damaged (whoever makes an archive also makes
   its checksums), so the content itself is checked, before anything is written: exit 3 for
   a part name other than `db.dump`, `data.tar`, `secret.key` and `env`; for a `data.tar` with a
   link, device or other special file, a path that is absolute or has `..`, a file over 8 GiB, or
   files that add up to more than the data disk has room for (its free space plus the present files,
   which the restore replaces; a sparse file counts its full size; `verify` and `backup` do not check this);
   for a `db.dump` with an entry type this schema does not have (functions, triggers, rules,
   roles, ...), or SQL other than table rows (a COPY that is not a plain `COPY public.<table>
   (...) FROM stdin`). Only restore archives you made or got from someone you trust: the rows
   are yours to check (a restored user list is a restored user list).
2. Reads the migrations of this release. An archive at a database revision this release
   does not know is **newer than the code**: refused with exit 4 and the message to deploy
   the release that made it (or a newer one) first. An older one is restored and migrated
   forward (`openspan03-api-start migrate`) before the stack starts.
3. Starts the database and checks that the install is empty: no users, streams or runs, and
   no files in the data dir except the first-run `setup-code` and the `secret.key` the API
   made. Otherwise exit 4; `--force` overwrites.
4. Stops `api` and `web`, drops the `public` schema and builds the schema again with this
   release's own migrations at the archive's revision (`alembic upgrade <revision>`): the
   schema is never read from the archive, so SQL a dump carries (`COPY ... PROGRAM`, functions,
   triggers, defaults that read files) does not run. Only the table rows of `db.dump` are
   loaded, parents before children, by a temporary database role that cannot do more than
   insert into the tables (not a superuser), in one transaction (if it fails the database has
   the schema and no rows: fix the cause and run the restore again), then `ANALYZE`. What was
   changed in the database by hand outside the migrations (an extra index, a column) is not
   restored.
5. Empties the data dir (an archive without `secret.key` keeps the install's own) and unpacks `data.tar` and `secret.key` in a container, then sets
   the owner to `OPENSPAN03_UID:OPENSPAN03_GID` of the env file (10001 by default) and
   `secret.key` to mode 0600. The ids of the machine the archive came from do not matter.
6. Starts the stack and runs `deploy/smoke.sh` (the existing smoke check).

The restore needs the images of this release (`tools/deploy` builds them), the env file
and the two secret files (`db_password` is created when missing).

## Disaster recovery (two machines)

The model servers keep no state of the app's, so only the app host needs backups.

*The app host is lost.*
1. On a new host install Docker. Check out the release named in the archive's manifest
   (`release`; `tar -xOf <archive> manifest.json`) or a newer one.
2. Write `openspan03.env` (`deploy/env.example`; the archive's `env` part is a starting
   point, secrets removed) and put `inference_key` into the secrets dir (empty is fine when your
   providers need no key; keys saved in Settings > Models are in the database and the archive).
3. `OPENSPAN03_REMOTE_HOST=<new host> tools/deploy <release>`: builds, migrates an empty
   database, starts the stack.
4. `tools/openspan03-backup restore <archive>` on the new host: it is an empty install, so no
   `--force` is needed. Open the app and sign in with the old password.

*A model server is lost.* Nothing to restore in the app: start the server again the way you started it
(its own notes; this repository does not install it). If its key changed, change it under
Settings > Models (or in `<secrets dir>/inference_key` and restart the API). Streams, asks,
memory and history are untouched.

*Both are lost.* Restore the app host from the archive; bring the model servers back; check
the addresses under Settings > Models.

*Only the database is damaged* (the data dir is fine): `restore <archive> --force` also
puts the files back as they were in the archive. Files newer than the archive have no row in its
database, so the app would not show them; copy `<data dir>/app` first if you want to keep them.
