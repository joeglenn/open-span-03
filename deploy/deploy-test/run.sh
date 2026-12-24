#!/usr/bin/env bash
# `tools/deploy --local` against a sandbox stack with a real migration step (called by
# `./x deploy-test`, which names the compose project and the port).
#
#   deploy/deploy-test/run.sh <work dir> <project> <port>
#
# Everything lives under <work dir>: the releases, the data dir, the secrets, the env file.
# The compose project and the image prefix are the test's own, so the stack that runs
# under the name `openspan03` is never touched. What it proves:
#   1. a first deploy (no database yet) takes no backup;
#      and its API stops cleanly within Docker's 10 s while a request is still open;
#   2. a deploy with nothing to migrate takes no backup;
#   3. a deploy with a pending migration (the schema stepped one revision back) takes a
#      full archive, verifies it, then migrates;
#   4. when the backup fails the deploy stops BEFORE migrating (the schema is
#      unchanged) and says why; `--no-backup` migrates anyway;
#   5. only the newest OPENSPAN03_KEEP_BACKUPS archives are kept;
#   6. rollback after a migrating upgrade, with two releases (the second one has one more
#      migration): the upgrade prints the restore command, not a code-only switch; deploying
#      the older release on the migrated database is refused before anything changes (the
#      running app, its containers and the database are untouched); the printed restore
#      command brings the older release back, answering /readyz with the data of before the
#      upgrade;
#   7. the release that ran before a deploy is never pruned, also after two rollbacks to it, and
#      the printed code-only rollback works;
#   7b. after a release that migrated and then failed its smoke test, the next deploy (with and without
#      a migration of its own) prints the restore of an archive the release before both can take, and
#      so does deploying the same release again;
#   8. the first deploy over an install started from a checkout (docs/install.md) prints commands
#      that go back to that checkout, without and with a migration.
set -euo pipefail

WORK="${1:?work dir}"; PROJECT="${2:?project}"; PORT="${3:?port}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
PREFIX="$PROJECT-img"
BASE="$WORK/base"; DATA="$WORK/data"; SECRETS="$WORK/secrets"; ENVF="$WORK/openspan03.env"
failed=0
ok() { echo "deploy-test: ok    $*"; }
bad() { echo "deploy-test: FAIL  $*" >&2; failed=1; }
expect() { local what="$1"; shift; if "$@"; then ok "$what"; else bad "$what"; fi; }

mkdir -p "$BASE" "$DATA/app" "$DATA/postgres" "$DATA/backups" "$SECRETS"
chmod 700 "$DATA/postgres" "$DATA/backups" "$SECRETS"
(umask 077; head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$SECRETS/db_password"
  echo "deploy-test-dummy-key" > "$SECRETS/inference_key")
cat > "$ENVF" <<EOF
OPENSPAN03_HTTP_PORT=$PORT
OPENSPAN03_DATA_DIR=$DATA
OPENSPAN03_SECRETS_DIR=$SECRETS
OPENSPAN03_UID=$(id -u)
OPENSPAN03_GID=$(id -g)
OPENSPAN03_IMAGE_PREFIX=$PREFIX
OPENSPAN03_FAST_URL=http://fast:8000
OPENSPAN03_KEEP_BACKUPS=2
OPENSPAN03_API_CPUS=2
OPENSPAN03_DB_CPUS=1
EOF
chmod 600 "$ENVF"

# The tree under test, as a commit of a private repository (the sandbox copy has no .git).
export GIT_DIR="$WORK/git" GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.invalid GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.invalid
git init -q "$GIT_DIR"
git --work-tree="$ROOT" add -A >/dev/null
git --work-tree="$ROOT" commit -q -m "tree under test"
SHA="$(git rev-parse HEAD)"
# The two releases of stage 6: the tree under test is the "older release", and the "newer
# release" is the same tree with one more migration (an empty table nothing reads). Built this
# way round, the older release is exactly the tree under test: its code matches its own schema
# (a tree with its newest migration removed would still query that migration's columns).
NEWEST="$(cd "$ROOT" && ls backend/src/openspan03/adapters/persistence/migrations/versions/[0-9]*.py | sort | tail -n 1)"
OLD_TOP="$(basename "$NEWEST" | cut -d_ -f1)"
NEXT_REV=9999
MIGRATION="$(dirname "$NEWEST")/${NEXT_REV}_deploy_test_probe.py"
BLOB="$(printf '%s\n' '"""deploy-test only: one more migration for the newer release of stage 6."""' \
  'import sqlalchemy as sa' 'from alembic import op' '' "revision = \"$NEXT_REV\"" "down_revision = \"$OLD_TOP\"" \
  'branch_labels = None' 'depends_on = None' '' '' 'def upgrade() -> None:' \
  '    op.create_table("deploy_test_probe", sa.Column("id", sa.Integer, primary_key=True))' '' '' \
  'def downgrade() -> None:' '    op.drop_table("deploy_test_probe")' | git hash-object -w --stdin)"
export GIT_WORK_TREE="$ROOT"
NEW_TREE="$(GIT_INDEX_FILE="$WORK/new.index" bash -c "git read-tree $SHA && git update-index --add --cacheinfo 100644,$BLOB,$MIGRATION && git write-tree")"
OLD="$SHA"
NEW="$(git commit-tree "$NEW_TREE" -p "$SHA" -m "newer release")"
# Three more releases without a migration: the same tree, other commits.
B="$(git commit-tree "$SHA^{tree}" -p "$SHA" -m B)"
C="$(git commit-tree "$SHA^{tree}" -p "$SHA" -m C)"
D="$(git commit-tree "$SHA^{tree}" -p "$SHA" -m D)"
# Stage 7b: the newer release with a smoke test that fails, and one with a second migration on top.
FAIL_BLOB="$(printf '#!/bin/sh\nexit 1\n' | git hash-object -w --stdin)"
BLOB2="$(git cat-file blob "$BLOB" | sed "s/deploy_test_probe/deploy_test_probe2/; s/^revision = .*/revision = \"9999b\"/; s/^down_revision = .*/down_revision = \"$NEXT_REV\"/" | git hash-object -w --stdin)"
tree_with() { GIT_INDEX_FILE="$WORK/new.index" bash -c "git read-tree $NEW_TREE && git update-index --add --cacheinfo $1 && git write-tree"; }
BROKEN="$(git commit-tree "$(tree_with "100755,$FAIL_BLOB,deploy/smoke.sh")" -p "$SHA" -m broken)"
NEWER="$(git commit-tree "$(tree_with "100644,$BLOB2,$(dirname "$NEWEST")/9999b_deploy_test_probe2.py")" -p "$SHA" -m newer)"
unset GIT_WORK_TREE
rm -f "$WORK/new.index"

export OPENSPAN03_RELEASE="$SHA"
export OPENSPAN03_REMOTE_DIR="$BASE" OPENSPAN03_ENV_FILE="$ENVF" OPENSPAN03_PROJECT="$PROJECT"
unset OPENSPAN03_REMOTE_HOST
deploy() { "$ROOT/tools/deploy" "$@" 2>&1 | sed 's/^/deploy-test:   | /'; return "${PIPESTATUS[0]}"; }
dc() { docker compose -f "$ROOT/deploy/compose.yaml" -p "$PROJECT" --env-file "$ENVF" "$@"; }
revision() { dc exec -T db psql -U openspan03 -d openspan03 -tA -c "select version_num from alembic_version"; }
ready() { curl -fsS --max-time 5 "http://127.0.0.1:$PORT/readyz" >/dev/null 2>&1; }
api_state() { docker inspect -f '{{.Id}} {{.Config.Image}} {{.State.StartedAt}}' "$(dc ps -q api)"; }
probe() { dc exec -T db psql -U openspan03 -d openspan03 -tA -c "select count(*) from settings where key = '$1'"; }
archives() { find "$DATA/backups" -maxdepth 1 -name 'openspan03-backup-*.tar' | wc -l; }
api_image() { docker inspect -f '{{.Config.Image}}' "$(dc ps -q api)"; }
# Run the rollback commands a deploy printed (its two-space lines).
run_printed() { sed -n 's/^deploy-test:   |   \(OPENSPAN03_\|ln \|rm \)/\1/p' <<<"$1" > "$WORK/printed.sh"; bash -e "$WORK/printed.sh" >/dev/null 2>&1; }
step_back() { dc stop api web >/dev/null 2>&1; dc run --rm --no-deps api alembic downgrade -1 >/dev/null 2>&1; }

cleanup() {
  dc down --volumes --remove-orphans >/dev/null 2>&1 || true
  for tag in "$SHA" "$NEW" "$B" "$C" "$D" "$BROKEN" "$NEWER" local current; do docker image rm "$PREFIX-api:$tag" "$PREFIX-web:$tag" >/dev/null 2>&1 || true; done
  rm -rf "$WORK/git"
}
trap cleanup EXIT

echo "deploy-test: 1. first deploy, no database yet"
out="$(deploy --local "$SHA")" || { echo "$out"; bad "the first deploy failed"; exit 1; }
grep -q "no database yet" <<<"$out" && ok "no backup before the first migration" || bad "first deploy: expected 'no database yet'"
if grep -q "<sha>" <<<"$out"; then bad "the first deploy prints a rollback with a literal <sha>"; else ok "no rollback command where there is nothing to go back to"; fi
expect "no archive after the first deploy" test "$(archives)" = 0
HEAD_REV="$(revision)"

echo "deploy-test: 1b. the API stops cleanly while a request is still open"
api="$(dc ps -q api)"
exec 9<>"/dev/tcp/127.0.0.1/$PORT"
printf 'POST /api/v1/auth/login HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n{"pass' >&9
sleep 2
t0=$SECONDS; docker stop "$api" >/dev/null; took=$((SECONDS - t0))
exec 9>&-
expect "a half-sent POST does not hold the API until Docker kills it (exit $(docker inspect -f '{{.State.ExitCode}}' "$api"), ${took}s)" \
  test "$(docker inspect -f '{{.State.ExitCode}}' "$api") $((took < 10))" = "0 1"

echo "deploy-test: 2. deploy again, nothing to migrate"
out="$(deploy --local "$SHA")" || { echo "$out"; bad "the second deploy failed"; exit 1; }
grep -q "no migrations to run: no backup taken" <<<"$out" && ok "said so" || bad "second deploy: expected 'no backup taken'"
expect "no archive when there is nothing to migrate" test "$(archives)" = 0

echo "deploy-test: 3. a pending migration: backup, verify, migrate"
step_back
OLD_REV="$(revision)"
expect "the schema is one revision back ($OLD_REV, head $HEAD_REV)" test "$OLD_REV" != "$HEAD_REV"
out="$(deploy --local "$SHA")" || { echo "$out"; bad "the deploy with a pending migration failed"; exit 1; }
grep -q "backup verified:" <<<"$out" && ok "the backup was verified" || bad "expected 'backup verified'"
expect "one archive, mode 0600" bash -c "[ \"\$(find '$DATA/backups' -name 'openspan03-backup-*.tar' -perm 600 | wc -l)\" = 1 ]"
expect "the schema is at head again" test "$(revision)" = "$HEAD_REV"
ARCH="$(find "$DATA/backups" -name 'openspan03-backup-*.tar' | head -n 1)"
expect "the archive holds the OLD revision (taken before migrating)" bash -c "tar -xOf '$ARCH' manifest.json | grep -q '\"alembic_revision\": \"$OLD_REV\"'"

echo "deploy-test: 4. the backup fails: refuse to migrate"
step_back
# the backup tool's own test hook makes it fail after the database dump
rc=0; out="$(OPENSPAN03_BACKUP_AFTER_DUMP_CMD=false deploy --local "$SHA")" || rc=$?
echo "$out" | tail -n 4
expect "the deploy failed (exit $rc)" test "$rc" != 0
grep -q "NOT migrating" <<<"$out" && ok "it said it did not migrate" || bad "expected 'NOT migrating'"
expect "the schema is unchanged ($OLD_REV)" test "$(revision)" = "$OLD_REV"
expect "the failed backup left no archive behind" test "$(archives)" = 1
out="$(OPENSPAN03_BACKUP_AFTER_DUMP_CMD=false deploy --local --no-backup "$SHA")" || { echo "$out"; bad "--no-backup deploy failed"; exit 1; }
grep -q "WARNING: --no-backup" <<<"$out" && ok "--no-backup warned" || bad "expected the --no-backup warning"
expect "--no-backup migrated" test "$(revision)" = "$HEAD_REV"
expect "--no-backup took no archive" test "$(archives)" = 1

echo "deploy-test: 5. only the newest 2 archives are kept"
for _ in 1 2; do
  step_back
  sleep 1  # archive names carry the second
  deploy --local "$SHA" >/dev/null || bad "a deploy with a backup failed"
done
expect "2 archives after 3 backups" test "$(archives)" = 2

echo "deploy-test: 6. rollback after a migrating upgrade"
OLD_HEAD="$(revision)"  # the older release (the tree under test) is at its own head
out="$(deploy --local "$OLD")" || { echo "$out"; bad "deploying the older release failed"; exit 1; }
grep -q "no migrations to run: no backup taken" <<<"$out" && ok "the older release runs on its own revision, no backup" || bad "older release: expected 'no migrations to run'"
grep -q "none to roll back to" <<<"$out" && ok "the only release, deployed again, has none to roll back to" || bad "expected 'none to roll back to'"
dc exec -T db psql -U openspan03 -d openspan03 -c "insert into settings (key, value) values ('rollback_probe', '\"before\"')" >/dev/null
touch "$DATA/app/probe-before"
before_archives="$(archives)"

out="$(deploy --local "$NEW")" || { echo "$out"; bad "the migrating upgrade failed"; exit 1; }
expect "the upgrade migrated ($OLD_HEAD -> $NEXT_REV)" test "$(revision)" = "$NEXT_REV"
grep -q "A migration ran since release $OLD" <<<"$out" && ok "the upgrade says a migration ran" || bad "expected 'A migration ran since release'"
grep -q "Do NOT switch back with docker compose alone" <<<"$out" && ok "no code-only switch is offered after a migration" || bad "expected the warning against a code-only switch"
if grep -q "To roll back to it" <<<"$out"; then bad "a code-only rollback was offered after a migration"; else ok "no code-only rollback line"; fi
restore_cmd="$(sed -n 's/^deploy-test:   | //p' <<<"$out" | { grep '^  OPENSPAN03_RELEASE=' || true; } | sed 's/^  //')"
link_cmd="$(sed -n 's/^deploy-test:   | //p' <<<"$out" | { grep '^  ln -sfn' || true; } | sed 's/^  //')"
grep -q "openspan03-backup restore --force .*openspan03-backup-.*\.tar --env-file .* --project $PROJECT" <<<"$restore_cmd" \
  && ok "the restore command is printed" || bad "expected the restore command, got: $restore_cmd"
expect "the upgrade took one more archive" test "$(archives)" = "$(( before_archives < 2 ? before_archives + 1 : 2 ))"
dc exec -T db psql -U openspan03 -d openspan03 -c "insert into settings (key, value) values ('rollback_probe_after', '\"after\"')" >/dev/null
touch "$DATA/app/probe-after"
expect "the upgraded app answers /readyz" ready

echo "deploy-test: 6b. the older release on the migrated database: refused, nothing changes"
state_before="$(api_state)"; archives_before="$(archives)"; current_before="$(readlink "$BASE/releases/current")"
rc=0; out="$(deploy --local "$OLD")" || rc=$?
echo "$out" | tail -n 8
expect "the deploy was refused (exit $rc, expected 3)" test "$rc" = 3
grep -q "REFUSED: the database is at migration revision $NEXT_REV" <<<"$out" && ok "it names the revision it does not know" || bad "expected 'REFUSED: ... $NEXT_REV'"
grep -q "openspan03-backup restore --force" <<<"$out" && ok "it prints the restore command" || bad "expected the restore command"
grep -q "Can't locate revision" <<<"$out" && bad "alembic's own error leaked" || ok "no 'Can't locate revision'"
expect "the database revision is unchanged" test "$(revision)" = "$NEXT_REV"
expect "the running app is the same container, never restarted" test "$(api_state)" = "$state_before"
expect "the running app still answers /readyz" ready
expect "the current release link did not move" test "$(readlink "$BASE/releases/current")" = "$current_before"
expect "no archive was taken by the refused deploy" test "$(archives)" = "$archives_before"
expect "the data written after the upgrade is still there" test "$(probe rollback_probe_after)" = 1

echo "deploy-test: 6c. the restore command that the upgrade printed"
rc=0; out="$(bash -c "$restore_cmd" 2>&1)" || rc=$?
echo "$out" | tail -n 6 | sed 's/^/deploy-test:   | /'
expect "the restore succeeded (exit $rc)" test "$rc" = 0
bash -c "$link_cmd" || bad "the ln command failed"
for _ in $(seq 1 30); do ready && break; sleep 2; done
expect "the older release answers /readyz" ready
expect "it runs on the older release's images" bash -c "[ \"\$(docker inspect -f '{{.Config.Image}}' \"\$(docker compose -f '$BASE/releases/$OLD/deploy/compose.yaml' -p '$PROJECT' --env-file '$ENVF' ps -q api)\")\" = '$PREFIX-api:$OLD' ]"
expect "the database is back at the older revision ($OLD_HEAD)" test "$(dc exec -T db psql -U openspan03 -d openspan03 -tA -c 'select version_num from alembic_version')" = "$OLD_HEAD"
expect "the old data is there" test "$(probe rollback_probe)" = 1
expect "what was saved after the upgrade is gone" test "$(probe rollback_probe_after)" = 0
expect "the files are back as well" bash -c "[ -f '$DATA/app/probe-before' ] && [ ! -e '$DATA/app/probe-after' ]"
out="$(deploy --local "$OLD")" || { echo "$out"; bad "deploying the older release after the restore failed"; exit 1; }
grep -q "no migrations to run: no backup taken" <<<"$out" && ok "redeploying the older release works and takes no backup" || bad "redeploy: expected 'no backup taken'"

echo "deploy-test: 6d. the backup tool started through releases/current"
# What a tool that takes the link's name for the release leaves behind: an image tagged `current`.
docker tag "$(docker inspect -f '{{.Config.Image}}' "$(dc ps -q db)")" "$PREFIX-api:current"
linked=(env -u OPENSPAN03_RELEASE "$BASE/releases/current/tools/openspan03-backup")
arch="$("${linked[@]}" backup --env-file "$ENVF" --project "$PROJECT" --out "$WORK/linked" 2>/dev/null | tail -n 1)"
rc=0; "${linked[@]}" restore --force "$arch" --env-file "$ENVF" --project "$PROJECT" >"$WORK/linked.log" 2>&1 || rc=$?
[ "$rc" = 0 ] || tail -n 3 "$WORK/linked.log"
expect "it restores with the release's image, not a stale one tagged current (exit $rc)" test "$rc $(api_image)" = "0 $PREFIX-api:$OLD"

echo "deploy-test: 7. two bad releases in a row, each rolled back, then a third"
for bad_sha in "$B" "$C"; do
  out="$(deploy --local "$bad_sha")" || { echo "$out"; bad "deploying a release without a migration failed"; exit 1; }
  expect "the printed code-only rollback runs" run_printed "$out"
  expect "the older release runs again" test "$(api_image) $(readlink "$BASE/releases/current")" = "$PREFIX-api:$OLD $OLD"
done
out="$(deploy --local "$D")" || { echo "$out"; bad "the third deploy failed"; exit 1; }
expect "the release that was running is kept" test -d "$BASE/releases/$OLD"
expect "so are its images" docker image inspect "$PREFIX-api:$OLD" "$PREFIX-web:$OLD" -f ' '
expect "three releases are kept" test "$(wc -l < "$BASE/releases/HISTORY")" = 3
expect "the printed rollback to it runs" run_printed "$out"
expect "it answers /readyz" ready
expect "on its own images" test "$(api_image)" = "$PREFIX-api:$OLD"

echo "deploy-test: 7b. a release migrates and fails its smoke test, then the next one is deployed"
for next in "$NEW" "$NEWER"; do
  rc=0; out="$(deploy --local "$BROKEN")" || rc=$?
  expect "the broken release migrated and failed (exit $rc)" test "$((rc != 0)) $(revision) $(readlink "$BASE/releases/current")" = "1 $NEXT_REV $OLD"
  sleep 1  # archive names carry the second
  for again in "" " again"; do
    out="$(deploy --local "$next")" || { echo "$out"; bad "the deploy after the broken one failed"; exit 1; }
    if grep -q "To roll back to it" <<<"$out"; then bad "a code-only rollback to a release that refuses this schema (deployed$again)"; else ok "no code-only rollback (deployed$again)"; fi
    expect "it names the release before both" grep -q "OPENSPAN03_RELEASE=$OLD .*restore --force" <<<"$out"
  done
  expect "the printed rollback runs" run_printed "$out"
  expect "the older release runs again" test "$(api_image) $(readlink "$BASE/releases/current")" = "$PREFIX-api:$OLD $OLD"
  expect "and answers /readyz" ready
  expect "the database is back at its revision ($OLD_HEAD)" test "$(revision)" = "$OLD_HEAD"
done

echo "deploy-test: 8. the first deploy over an install started from a checkout"
mkdir "$WORK/checkout"; git archive "$OLD" | tar -x -C "$WORK/checkout"
rm "$BASE/releases/current"
OPENSPAN03_RELEASE=local docker compose -f "$WORK/checkout/deploy/compose.yaml" -p "$PROJECT" --env-file "$ENVF" up -d --build --wait >/dev/null 2>&1 \
  || { bad "the install from a checkout did not start"; exit 1; }
for next in "$B" "$NEW"; do
  out="$(deploy --local "$next")" || { echo "$out"; bad "the deploy over the checkout failed"; exit 1; }
  if grep -q "<sha>" <<<"$out"; then bad "it prints a rollback with a literal <sha>"; else ok "no literal <sha>"; fi
  expect "the printed rollback runs" run_printed "$out"
  expect "the checkout's images run again" test "$(api_image)" = "$PREFIX-api:local"
  expect "and answer /readyz" ready
  expect "no release is current" test ! -L "$BASE/releases/current"
  expect "the database is at the checkout's revision ($OLD_HEAD)" test "$(revision)" = "$OLD_HEAD"
done

[ "$failed" = 0 ] && echo "deploy-test: passed" || { echo "deploy-test: FAILED" >&2; exit 1; }
