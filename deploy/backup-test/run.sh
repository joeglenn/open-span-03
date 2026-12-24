#!/usr/bin/env bash
# The backup/restore proof on a running production stack (called by `./x backup-test`,
# which starts the stack and the truth-computing fake inference server).
#
#   deploy/backup-test/run.sh <env file> <project> <port> <clip>
#
# Seeds the stack with a real clip run to the end, backs it up (with writes happening
# during the backup), checks verify/retention/encryption/refusals, destroys the stack's
# volumes and data dir, brings up a fresh install, restores into it and compares what the
# API answers, the database row counts and the checksums of the frame files.
set -euo pipefail

ENV_FILE="${1:?env file}"; PROJECT="${2:?project}"; PORT="${3:?port}"; CLIP="${4:?clip}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
TOOL="$ROOT/tools/openspan03-backup"
COMPOSE=(docker compose -f "$ROOT/deploy/compose.yaml" -p "$PROJECT" --env-file "$ENV_FILE")
export OPENSPAN03_ENV_FILE="$ENV_FILE"
BASE="http://127.0.0.1:$PORT"
DATA="$(sed -n 's/^OPENSPAN03_DATA_DIR=//p' "$ENV_FILE")"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/openspan03-backup-test.XXXXXX")"
BACKUPS="$WORK/backups"
STATE="$WORK/state.json"
trap 'rm -rf "$WORK"' EXIT
bak=("$TOOL")
common=(--env-file "$ENV_FILE" --compose-file "$ROOT/deploy/compose.yaml" --project "$PROJECT")
failed=0
ok() { echo "backup-test: ok    $*"; }
bad() { echo "backup-test: FAIL  $*" >&2; failed=1; }
expect() { local what="$1"; shift; if "$@"; then ok "$what"; else bad "$what"; fi; }
sql() { "${COMPOSE[@]}" exec -T db psql -U openspan03 -d openspan03 -tA -c "$1"; }
now() { date +%s.%N; }
elapsed() { awk -v a="$1" -v b="$(now)" 'BEGIN { printf "%.1f", b - a }'; }
tables=(users streams uploads asks runs decisions events frames localizations memory_notes api_tokens webhooks webhook_outbox settings camera_templates run_trims)
counts() { for t in "${tables[@]}"; do echo "$t $(sql "select count(*) from $t")"; done; }
filesums() { (cd "$DATA/app" && find frames uploads -type f | sort | xargs -r sha256sum); }

echo "backup-test: seeding with the real clip $(basename "$CLIP") ($(stat -c %s "$CLIP") bytes)"
python3 "$HERE/drive.py" seed "$BASE" "$DATA/app/setup-code" "$CLIP" "$STATE"
RUN="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['run_id'])" "$STATE")"
cat >> "$ENV_FILE" <<'EOF'
OPENSPAN03_TEST_SECRET=hunter2-should-not-travel
OPENSPAN03_TEST_URL=http://user:pw-should-not-travel@example.invalid/x
EOF

# Frames with rows: A stays, B is removed by "retention" during the backup. C is written
# during the backup (after the dump): a file without a row in the archive.
ring=("$DATA/app/frames/$RUN/ring/"*.jpg)
pinned="$DATA/app/frames/$RUN/pinned"; mkdir -p "$pinned"
ID_A=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa; ID_B=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb; ID_C=cccccccccccccccccccccccccccccccc
cp "${ring[0]}" "$pinned/000900000001.jpg"; cp "${ring[1]}" "$pinned/000900000002.jpg"
insert_frame() { sql "insert into frames (id, run_id, t_media_ms, wall_time, path) values ('$1', '$RUN', $2, now(), '$RUN/$(printf %012d "$2").jpg')" >/dev/null; }
insert_frame "$ID_A" 900000001; insert_frame "$ID_B" 900000002
# Bulk: a dump larger than a pipe buffer. Every other dump of this test is a few hundred KB and
# `verify` passed on all of them, but it failed a real 5.6 MB archive: pg_restore --list stops
# reading after the table of contents, and tar, feeding it through a pipe, died of SIGPIPE under
# pipefail. 40 000 frame rows with long hex paths here (a few MB of dump), so the same pipe pattern anywhere in the tool fails this test.
sql "insert into frames (id, run_id, t_media_ms, wall_time, path) select md5('pad' || g), '$RUN', 1000000 + g, now(), '$RUN/' || md5(g::text) || md5((g * 7)::text) || md5((g * 13)::text) || md5((g * 17)::text) || md5((g * 19)::text) || '.jpg' from generate_series(1, 40000) g" > /dev/null
# A template of the user's own (migration 0013): the dump is of the whole database, and this row
# must come back with its asks.
TEMPLATE_ASKS='[{"question": "Is the shed door open?", "spec": {"kind": "bool"}}]'
sql "insert into camera_templates (id, name, name_key, description, asks, created_at, updated_at) values ('dddddddddddddddddddddddddddddddd', 'Back garden', 'back garden', 'The lawn and the shed.', '$TEMPLATE_ASKS'::jsonb, now(), now())" >/dev/null
# Retention (migration 0014): a run's mark and a stream's cooling-off after its setting was
# shortened; both must come back.
sql "insert into run_trims (run_id, trimmed_to_ms, trimmed_to_at, updated_at) values ('$RUN', 1000, now() - interval '3 days', now())" >/dev/null
sql "update streams set retention_days = 2, retention_held_days = 30, retention_hold_until = timestamptz '2030-01-02 03:04:05+00' where id = (select stream_id from runs where id = '$RUN')" >/dev/null
python3 "$HERE/drive.py" resnap "$BASE" "$STATE"  # the API's answers now include the mark and the wait
counts > "$WORK/counts.before"
filesums > "$WORK/files.before"
echo "backup-test: before: $(wc -l < "$WORK/files.before") frame/upload files, $(du -sh "$DATA/app" | cut -f1) app data, db $(sql "select pg_size_pretty(pg_database_size('openspan03'))")"
cat > "$WORK/hook.sh" <<EOF
set -e
rm -f "$pinned/000900000002.jpg"
cp "${ring[2]}" "$pinned/000900000003.jpg"
docker compose -f "$ROOT/deploy/compose.yaml" -p "$PROJECT" --env-file "$ENV_FILE" exec -T db psql -U openspan03 -d openspan03 -tA -c "insert into frames (id, run_id, t_media_ms, wall_time, path) values ('$ID_C', '$RUN', 900000003, now(), '$RUN/000900000003.jpg')" >/dev/null
EOF

# ---- backup (timed) with writes during it
t0="$(now)"
OPENSPAN03_BACKUP_AFTER_DUMP_CMD="bash $WORK/hook.sh" "${bak[@]}" backup "${common[@]}" --out "$BACKUPS" --keep 0 > "$WORK/archive.path"
BACKUP_S="$(elapsed "$t0")"
ARCHIVE="$(tail -n 1 "$WORK/archive.path")"
SIZE="$(stat -c %s "$ARCHIVE")"
echo "backup-test: backup took ${BACKUP_S}s, archive $(basename "$ARCHIVE") = $SIZE bytes"
expect "the dump is larger than a pipe buffer by far (over 1 MB)" test "$(tar -tvf "$ARCHIVE" db.dump | awk '{print $3}')" -gt 1000000
tar -tvf "$ARCHIVE" | sed 's/^/backup-test:   /'
tar -xOf "$ARCHIVE" manifest.json | python3 -c "import json,sys; m=json.load(sys.stdin); print('backup-test: manifest', {k: v for k, v in m.items() if k != 'parts'}); [print('backup-test:   part', p) for p in m['parts']]"

# ---- secrets stay out
DBPW="$(cat "$(sed -n 's/^OPENSPAN03_SECRETS_DIR=//p' "$ENV_FILE")/db_password")"
expect "the archive has no db_password or inference key" bash -c "! tar -xOf '$ARCHIVE' | grep -aqF -e '$DBPW' -e e2e-stack-dummy-key"
expect "the default env copy has no secret or URL password" bash -c "! tar -xOf '$ARCHIVE' env | grep -q -e hunter2 -e pw-should-not-travel && tar -xOf '$ARCHIVE' env | grep -q 'OPENSPAN03_TEST_SECRET=\*\*\*'"
expect "secret.key travels by default (mode 0600 in the archive)" bash -c "tar -tvf '$ARCHIVE' secret.key | grep -q '^-rw-------'"

# ---- verify
expect "verify passes" "${bak[@]}" verify "$ARCHIVE" "${common[@]}"
expect "verify needs no install" "${bak[@]}" verify "$ARCHIVE" --env-file "$WORK/no-such.env"
rc=0; "${bak[@]}" restore "$ARCHIVE" --env-file "$WORK/no-such.env" >/dev/null 2>&1 || rc=$?
expect "restore does (exit 2, got $rc)" test "$rc" = 2
cp "$ARCHIVE" "$WORK/broken.tar"
printf '\xff' | dd of="$WORK/broken.tar" bs=1 seek=$((SIZE / 2)) conv=notrunc status=none
rc=0; "${bak[@]}" verify "$WORK/broken.tar" "${common[@]}" >/dev/null 2>&1 || rc=$?
expect "verify rejects a damaged archive (exit 3, got $rc)" test "$rc" = 3

# ---- more archives: retention, optional demos, encryption
sleep 1; "${bak[@]}" backup "${common[@]}" --out "$BACKUPS" --keep 0 --no-ring --no-secret-key --include-env > "$WORK/archive2.path" 2>"$WORK/warn2"
A2="$(tail -n 1 "$WORK/archive2.path")"
expect "--include-env warns and keeps the env as it is" bash -c "grep -q 'env file is in the archive as it is' '$WORK/warn2' && tar -xOf '$A2' env | grep -q hunter2"
expect "--no-secret-key leaves secret.key out" bash -c "! tar -tf '$A2' | grep -qx secret.key"
expect "--no-ring makes a smaller data part" test "$(tar -xOf "$A2" data.tar | wc -c)" -lt "$(tar -xOf "$ARCHIVE" data.tar | wc -c)"
mkdir -p "$DATA/app/demos"; upload="$(find "$DATA/app/uploads" -type f | head -n 1)"
ln "$upload" "$DATA/app/demos/backup-test.mp4"  # as running a demo does (services/templates.py)
rc=0; "${bak[@]}" backup "${common[@]}" --out "$WORK/demos" --keep 0 --no-ring --with-demos >/dev/null 2>"$WORK/warn3" || rc=$?
expect "--with-demos works once a demo was run (its upload is a hard link; exit $rc)" test "$rc" = 0
rm "$DATA/app/demos/backup-test.mp4"
for d in dead slow new; do mkdir -p "$WORK/keep/.partial-$d"; echo x > "$WORK/keep/.partial-$d/db.dump"; done
touch -d '2 days ago' "$WORK/keep/.partial-dead/db.dump" "$WORK/keep/.partial-dead" "$WORK/keep/.partial-slow"
# and one of another user, as a killed backup under sudo or cron leaves: this user cannot remove it
as_root() { docker run --rm --network none --user 0 -v "$WORK/keep:/keep" --entrypoint sh pgvector/pgvector:1.0.0-pg17 -c "$1"; }
as_root "mkdir -m 700 /keep/.partial-root && echo x > /keep/.partial-root/db.dump && touch -d '2 days ago' /keep/.partial-root/db.dump /keep/.partial-root"
rc=0; for _ in 1 2 3; do sleep 1; "${bak[@]}" backup "${common[@]}" --out "$WORK/keep" --keep 2 --no-ring >/dev/null 2>"$WORK/keep.log" || rc=$?; done
expect "a partial backup of another user does not stop a backup (exit $rc)" test "$rc" = 0
expect "it is a warning" grep -q 'warning: cannot remove .*/.partial-root' "$WORK/keep.log"
as_root "rm -r /keep/.partial-root"
expect "--keep 2 leaves the two newest of three archives" test "$("${bak[@]}" list "${common[@]}" --out "$WORK/keep" | wc -l)" = 2
expect "a partial backup untouched for a day is removed; a new one, and an old one still written to, stay" \
  test "$(cd "$WORK/keep" && echo .partial-*)" = ".partial-new .partial-slow"
if command -v gpg >/dev/null; then
  export GNUPGHOME="$WORK/gnupg"; mkdir -m 700 "$GNUPGHOME"
  gpg --batch --quiet --passphrase '' --quick-generate-key backup-test@example.invalid default default never 2>/dev/null
  sleep 1; "${bak[@]}" backup "${common[@]}" --out "$WORK/enc" --keep 0 --gpg-recipient backup-test@example.invalid > "$WORK/enc.path" 2>/dev/null
  ENC="$(tail -n 1 "$WORK/enc.path")"
  expect "a gpg archive is opaque ($(basename "$ENC"))" bash -c "! tar -tf '$ENC' >/dev/null 2>&1"
  expect "verify opens the gpg archive" "${bak[@]}" verify "$ENC" "${common[@]}"
  unset GNUPGHOME
else
  echo "backup-test: skip  gpg is not installed"
fi

# ---- refusals before anything is destroyed
rc=0; "${bak[@]}" restore "$ARCHIVE" "${common[@]}" --no-smoke >/dev/null 2>&1 || rc=$?
expect "restore refuses a non-empty install (exit 4, got $rc)" test "$rc" = 4
expect "the refused restore left the stack serving" curl -fsS "$BASE/readyz" -o /dev/null
mkdir "$WORK/newer"; tar -xf "$ARCHIVE" -C "$WORK/newer"
sed -i 's/"alembic_revision": "[^"]*"/"alembic_revision": "9999"/' "$WORK/newer/manifest.json"
(cd "$WORK/newer" && tar -cf "$WORK/newer.tar" manifest.json db.dump data.tar secret.key env)
rc=0; "${bak[@]}" restore "$WORK/newer.tar" "${common[@]}" --force --no-smoke >"$WORK/newer.out" 2>&1 || rc=$?
expect "restore refuses an archive newer than the code (exit 4, got $rc)" test "$rc" = 4
grep -h 'newer than' "$WORK/newer.out" | sed 's/^/backup-test:   /' || true
rm -rf "$WORK/newer" "$WORK/newer.tar"

# ---- hostile archives: whoever makes an archive also makes its checksums
host_arc() { python3 "$HERE/hostile.py" "$ARCHIVE" "$WORK/hostile-$1.tar" "$@"; }
for case in copy-program symlink traversal part-name; do
  host_arc "$case"
  rc=0; "${bak[@]}" restore "$WORK/hostile-$case.tar" "${common[@]}" --force --no-smoke >"$WORK/hostile-$case.out" 2>&1 || rc=$?
  expect "restore refuses a hostile archive: $case (exit 3, got $rc)" test "$rc" = 3
  grep -h -A2 'hold\|will not\|unexpected\|not one an archive' "$WORK/hostile-$case.out" | head -n 3 | sed 's/^/backup-test:   /' || true
done
mkdir "$WORK/scratch"; host_arc sparse "$WORK/scratch"
rc=0; "${bak[@]}" restore "$WORK/hostile-sparse.tar" "${common[@]}" --force --no-smoke >"$WORK/hostile-sparse.out" 2>&1 || rc=$?
expect "restore refuses a 100 GiB sparse member (exit 3, got $rc)" test "$rc" = 3
host_arc many "$WORK/scratch"
rc=0; "${bak[@]}" restore "$WORK/hostile-many.tar" "${common[@]}" --force --no-smoke >"$WORK/hostile-many.out" 2>&1 || rc=$?
expect "restore refuses files that together do not fit the disk, each under 8 GiB (exit 3, got $rc)" \
  bash -c "[ $rc = 3 ] && grep -q 'add up to' '$WORK/hostile-many.out'"
expect "verify does not judge this machine's disk" "${bak[@]}" verify "$WORK/hostile-many.tar" "${common[@]}"
expect "the refused restores left the stack serving" curl -fsS "$BASE/readyz" -o /dev/null
expect "the refused restores left the data in place (users: $(sql 'select count(*) from users'))" test "$(sql 'select count(*) from users')" != 0
rm -rf "$WORK/scratch"
# A nearly full disk (a stand-in df: 1000 bytes free): a backup is not refused for the size of the
# data it already holds, nor a restore that replaces as much as it brings.
mkdir "$WORK/bin"; printf '#!/bin/sh\nprintf " Avail\\n1000\\n"\n' > "$WORK/bin/df"; chmod +x "$WORK/bin/df"
expect "a backup of more data than the free space works" \
  env PATH="$WORK/bin:$PATH" "${bak[@]}" backup "${common[@]}" --out "$WORK/nearly-full" --keep 0
# A stand-in docker: `du` ends with 1, as when a frame vanishes while it reads (the API still runs);
# with DU_LOST it gives no number either. The restore below runs with it.
cat > "$WORK/bin/docker" <<EOF
#!/bin/sh
case " \$* " in *" --entrypoint du "*) [ -n "\${DU_LOST:-}" ] || "$(command -v docker)" "\$@"; exit 1 ;; esac
exec "$(command -v docker)" "\$@"
EOF
chmod +x "$WORK/bin/docker"
rc=0; DU_LOST=1 PATH="$WORK/bin:$PATH" "${bak[@]}" restore "$ARCHIVE" "${common[@]}" --force --no-smoke >"$WORK/du-lost.out" 2>&1 || rc=$?
expect "a restore that cannot measure the present files says so and stops (exit 1, got $rc)" \
  bash -c "[ $rc = 1 ] && grep -q 'cannot measure' '$WORK/du-lost.out'"
expect "it left the stack serving" curl -fsS "$BASE/readyz" -o /dev/null
# SQL in an entry that is not table rows is never run: the archive restores, the marker is not made
host_arc comment-sql
PATH="$WORK/bin:$PATH" "${bak[@]}" restore "$WORK/hostile-comment-sql.tar" "${common[@]}" --force --no-smoke >"$WORK/hostile-comment-sql.out" 2>&1 \
  || { cat "$WORK/hostile-comment-sql.out" >&2; bad "restore of the archive with SQL in a comment entry"; }
expect "SQL hidden in a non-row entry did not run (no marker file in the database container)" \
  bash -c "! \"${COMPOSE[*]}\" exec -T db ls /tmp/openspan03-pwned >/dev/null 2>&1"
expect "the user restored from it can still sign in data-wise (users: $(sql 'select count(*) from users'))" test "$(sql 'select count(*) from users')" != 0
rm -f "$WORK"/hostile-*.tar

# ---- an archive without secret.key keeps the install's key (A2 is --no-secret-key)
KEY_SUM="$(sha256sum < "$DATA/app/secret.key")"
"${bak[@]}" restore "$A2" "${common[@]}" --force --no-smoke >"$WORK/nokey.out" 2>&1 \
  || { cat "$WORK/nokey.out" >&2; bad "restore of the archive without secret.key"; }
expect "a restore from an archive without secret.key keeps the install's secret.key" test "$(sha256sum < "$DATA/app/secret.key")" = "$KEY_SUM"

# ---- destroy everything, bring up a fresh install, restore
echo "backup-test: destroying the stack's containers, volumes and data dir"
"${COMPOSE[@]}" down --volumes --remove-orphans >/dev/null 2>&1
rm -rf "$DATA/app" "$DATA/postgres"
mkdir -p "$DATA/app" "$DATA/postgres"; chmod 700 "$DATA/postgres"
"${COMPOSE[@]}" up --detach --wait >/dev/null
expect "the fresh install is empty" test "$(sql 'select count(*) from users')" = 0
t0="$(now)"
"${bak[@]}" restore "$ARCHIVE" "${common[@]}"
RESTORE_S="$(elapsed "$t0")"
echo "backup-test: restore took ${RESTORE_S}s"

# ---- what came back
python3 "$HERE/drive.py" check "$BASE" "$STATE" || failed=1
counts > "$WORK/counts.after"
expect "row counts match ($(tr '\n' ' ' < "$WORK/counts.after"))" diff "$WORK/counts.before" "$WORK/counts.after"
expect "the run's retention mark came back" test "$(sql "select trimmed_to_ms from run_trims where run_id = '$RUN'")" = 1000
expect "the stream's cooling-off came back" test "$(sql "select retention_days || '|' || retention_held_days || '|' || to_char(retention_hold_until at time zone 'UTC', 'YYYY-MM-DD HH24:MI:SS') from streams where id = (select stream_id from runs where id = '$RUN')")" = '2|30|2030-01-02 03:04:05'
expect "the user's template came back with its name, description and ask" test "$(sql "select name || '|' || description || '|' || (asks->0->>'question') from camera_templates where id = 'dddddddddddddddddddddddddddddddd'")" = 'Back garden|The lawn and the shed.|Is the shed door open?'
filesums > "$WORK/files.after"
SUM_A="$(awk '/000900000001.jpg/ {print $1}' "$WORK/files.before")"
expect "frame file checksums match, except frame B (removed) and C (written during the backup)" bash -c \
  "diff <(grep -v -e 000900000002.jpg '$WORK/files.before') <(grep -v -e 000900000003.jpg '$WORK/files.after')"
expect "frame C is on disk without a row" bash -c "grep -q 000900000003.jpg '$WORK/files.after' && [ \"\$(cd /; docker compose -f '$ROOT/deploy/compose.yaml' -p '$PROJECT' --env-file '$ENV_FILE' exec -T db psql -U openspan03 -d openspan03 -tA -c \"select count(*) from frames where id = '$ID_C'\")\" = 0 ]"
read -r st sum < <(python3 "$HERE/drive.py" frame "$BASE" "$STATE" "$ID_A")
expect "kept frame A is served, bytes identical" test "$st $sum" = "200 $SUM_A"
read -r st _ < <(python3 "$HERE/drive.py" frame "$BASE" "$STATE" "$ID_B")
expect "frame B (row without file) is a clean 404" test "$st" = 404
expect "the app serves normally after both" curl -fsS "$BASE/readyz" -o /dev/null
bad_owner="$(find "$DATA/app" ! -user "$(id -u)" | head -n 1)"
expect "every restored file belongs to the install user" test -z "$bad_owner"
expect "secret.key is mode 0600" test "$(stat -c %a "$DATA/app/secret.key")" = 600

# ---- an archive from before an upgrade, restored with --force over the upgraded install
# (the rollback-by-restore and migrate-forward paths): step the schema back to revision 0011,
# archive that, bring the schema forward again, restore the old archive over it. The old schema is
# revision 0011 by name, the last one with guide mode, so a later migration cannot move it.
HEAD_REV="$(sql 'select version_num from alembic_version')"
"${COMPOSE[@]}" stop api web >/dev/null 2>&1
"${COMPOSE[@]}" run --rm --no-deps api alembic downgrade 0011 >/dev/null 2>&1
OLD_REV="$(sql 'select version_num from alembic_version')"
expect "the schema is back at revision 0011 (head $HEAD_REV)" test "$OLD_REV" = 0011
# Revision 0011 still has the guide tables: put a guide with a step in
# them and its pictures and spool on disk, as a release before the removal would have had them. The
# archive made now is such a release's archive; restoring it must migrate it (the guide goes) and the
# app must remove the guide's files when it starts.
GUIDE_FILES=""
if [ "$(sql "select to_regclass('guides') is not null and to_regclass('guide_steps') is not null")" = t ]; then
  sql "insert into guides (id, title, state, created_at, updated_at) values ('ffffffffffffffffffffffffffffffff', 'Before the removal', 'ready', now(), now())" >/dev/null
  sql "insert into guide_steps (guide_id, index, t_ms, title, body) values ('ffffffffffffffffffffffffffffffff', 0, 1000, 'Open it', 'Click it.')" >/dev/null
  GUIDE_FILES="$DATA/app/frames/guide-ffffffffffffffffffffffffffffffff $DATA/app/guide-spool"
  mkdir -p "$DATA/app/frames/guide-ffffffffffffffffffffffffffffffff/pinned" "$DATA/app/guide-spool/guide-x"
  cp "${ring[0]}" "$DATA/app/frames/guide-ffffffffffffffffffffffffffffffff/pinned/000000001000.jpg"
  cp "${ring[1]}" "$DATA/app/guide-spool/guide-x/a.jpg"
  expect "the old install holds a guide, its step and its files" test "$(sql 'select count(*) from guide_steps')" = 1
else
  bad "revision 0011 has no guides and guide_steps tables: the old-archive guide case cannot run"
fi
OLD="$("${bak[@]}" backup "${common[@]}" --out "$WORK/old" --keep 0 2>/dev/null | tail -n 1)"
"${COMPOSE[@]}" run --rm --no-deps api openspan03-api-start migrate >/dev/null 2>&1
rc=0; "${bak[@]}" restore "$OLD" "${common[@]}" --no-smoke >"$WORK/old.refuse.log" 2>&1 || rc=$?
[ "$rc" = 4 ] || sed 's/^/backup-test:   /' "$WORK/old.refuse.log" | tail -n 8
expect "an install at a newer revision is not empty: restore refuses (exit 4, got $rc)" test "$rc" = 4
"${bak[@]}" restore "$OLD" "${common[@]}" --force 2> "$WORK/old.log" || failed=1
grep -h 'migrating\|archive revision' "$WORK/old.log" | sed 's/^/backup-test:   /'
expect "the old archive was migrated forward to head" test "$(sql 'select version_num from alembic_version')" = "$HEAD_REV"
if [ -n "$GUIDE_FILES" ]; then
  expect "the migration dropped the guide tables with the restored guide" test "$(sql "select to_regclass('guides') is null and to_regclass('guide_steps') is null")" = t
  # shellcheck disable=SC2086  # the two paths hold no spaces
  expect "the app removed the guide's files when it started" bash -c "! ls -d $GUIDE_FILES >/dev/null 2>&1"
  api_log="$("${COMPOSE[@]}" logs api 2>&1 || true)"
  expect "the app logged the clean-up with its count" grep -q 'guide leftovers: removed 2 directories' <<<"$api_log"
fi
counts > "$WORK/counts.old"
# The archive is from before camera templates existed (revision 0011): the table is rebuilt empty.
expect "the old archive has no camera templates table rows: the migrated table is empty" test "$(sql 'select count(*) from camera_templates')" = 0
expect "the old archive has no retention marks: the migrated table is empty" test "$(sql 'select count(*) from run_trims')" = 0
expect "the old archive's streams have no cooling-off" test "$(sql 'select count(*) from streams where retention_hold_until is not null or retention_held_days is not null')" = 0
expect "row counts after the forced restore of the old archive match, camera templates and retention marks aside" diff <(grep -v -e '^camera_templates ' -e '^run_trims ' "$WORK/counts.before") <(grep -v -e '^camera_templates ' -e '^run_trims ' "$WORK/counts.old")

# ---- an archive of release 1.0.3 (revision 0012, the revision just before camera templates), restored
# over an install that has a template of its own: it is migrated 0012 -> 0013, the table is empty
# afterwards (that release had none), and the app serves.
sql "insert into camera_templates (id, name, name_key, description, asks, created_at, updated_at) values ('eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee', 'Added after', 'added after', '', '$TEMPLATE_ASKS'::jsonb, now(), now())" >/dev/null
expect "an install at the head holds a template" test "$(sql 'select count(*) from camera_templates')" = 1
"${COMPOSE[@]}" stop api web >/dev/null 2>&1
"${COMPOSE[@]}" run --rm --no-deps api alembic downgrade 0012 >/dev/null 2>&1
expect "the schema is back at revision 0012" test "$(sql 'select version_num from alembic_version')" = 0012
expect "revision 0012 has no camera_templates table" test "$(sql "select to_regclass('camera_templates') is null")" = t
OLD12="$("${bak[@]}" backup "${common[@]}" --out "$WORK/old12" --keep 0 2>/dev/null | tail -n 1)"
expect "the archive says revision 0012" test "$(tar -xOf "$OLD12" manifest.json | sed -n 's/^ *"alembic_revision": "\([^"]*\)".*/\1/p')" = 0012
"${COMPOSE[@]}" run --rm --no-deps api openspan03-api-start migrate >/dev/null 2>&1
sql "insert into camera_templates (id, name, name_key, description, asks, created_at, updated_at) values ('ffffffffffffffffffffffffffffffee', 'Made after the backup', 'made after the backup', '', '$TEMPLATE_ASKS'::jsonb, now(), now())" >/dev/null
"${bak[@]}" restore "$OLD12" "${common[@]}" --force 2> "$WORK/old12.log" || failed=1
grep -h 'migrating\|archive revision' "$WORK/old12.log" | sed 's/^/backup-test:   /'
expect "the 0012 archive was migrated forward to head ($HEAD_REV)" test "$(sql 'select version_num from alembic_version')" = "$HEAD_REV"
expect "the migrated install has the camera_templates table, empty" test "$(sql 'select count(*) from camera_templates')" = 0
expect "the migrated install has the run_trims table, empty" test "$(sql 'select count(*) from run_trims')" = 0
expect "the app serves after the 0012 restore" curl -fsS "$BASE/readyz" -o /dev/null
python3 "$HERE/drive.py" check "$BASE" "$STATE" >/dev/null 2>&1 || true
expect "login works after it" curl -fsS -o /dev/null -X POST "$BASE/api/v1/auth/login" -H 'Content-Type: application/json' -d '{"password": "correct horse battery"}'
echo "backup-test: RESULT archive_bytes=$SIZE backup_s=$BACKUP_S restore_s=$RESTORE_S"
[ "$failed" = 0 ] && echo "backup-test: passed" || { echo "backup-test: FAILED" >&2; exit 1; }
