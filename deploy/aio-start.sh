#!/bin/bash
# Start command of the all-in-one image (deploy/aio.Dockerfile): PostgreSQL, the API and
# Caddy in one container, with everything persistent under /data:
#
#   /data/postgres   database files (created on first start)
#   /data/app        frames, keys, the setup code (the API's data dir)
#   /data/secrets    db_password (generated on first start), inference_key (preset bearer
#                    key for the model servers; empty = none, keys can be saved in Settings)
#
# The database listens on 127.0.0.1 only and the API on 127.0.0.1:8000; only Caddy's :8080
# is meant to be published. Any OPENSPAN03_* setting of docs/settings.md can be passed
# with `docker run -e` or `--env-file`, except the paths and the database address below.
# When any of the three stops, the others are stopped and the container exits.
set -euo pipefail

umask 077
mkdir -p /data/app /data/postgres /data/secrets
[ -s /data/secrets/db_password ] \
  || head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n' > /data/secrets/db_password
[ -e /data/secrets/inference_key ] || : > /data/secrets/inference_key

# One container per /data. PostgreSQL's own check compares PIDs, which mean nothing in another
# container: two would write the same files. The kernel drops this lock with the last process.
exec 9> /data/.lock
flock -n 9 || { echo "openspan03-aio-start: /data is in use by another container (or cannot be locked)" >&2; exit 1; }
# So these are left from a crash, and their PID may now be another process: PostgreSQL would not start.
rm -f /data/postgres/pgdata/postmaster.pid /var/run/postgresql/.s.PGSQL.5432.lock

# The pgvector image's own entrypoint: initdb, the role and the database on first start,
# then postgres. It works as any non-root user.
POSTGRES_USER=openspan03 POSTGRES_DB=openspan03 \
  POSTGRES_PASSWORD_FILE=/data/secrets/db_password PGDATA=/data/postgres/pgdata \
  docker-entrypoint.sh postgres -c listen_addresses=127.0.0.1 &
db=$!

stop() {
  trap - TERM INT
  # The API first (it flushes its writes to the database), then the proxy, then the database,
  # all inside Docker's default 10 s: uvicorn closes open responses after 5 s
  # (deploy/api-start.sh) and is killed at 7 s if its shutdown hangs.
  [ -z "${api:-}" ] || kill -TERM "$api" 2>/dev/null || :
  [ -z "${web:-}" ] || kill -TERM "$web" 2>/dev/null || :
  if [ -n "${api:-}" ]; then
    (sleep 7; kill -KILL "$api") 2>/dev/null &
    local guard=$!
    wait "$api" 2>/dev/null || :
    kill "$guard" 2>/dev/null || :
  fi
  [ -z "${web:-}" ] || wait "$web" 2>/dev/null || :
  # TERM, not INT: during the first start the entrypoint is still a bash script, and a
  # background job of a non-interactive bash ignores INT. For postgres TERM is a smart shutdown.
  kill -TERM "$db" 2>/dev/null || :
  wait "$db" 2>/dev/null || :
}
trap 'stop; exit 0' TERM INT

# First start: initdb runs a temporary server on the socket only, so wait for TCP.
until pg_isready -q -h 127.0.0.1 -U openspan03 -d openspan03; do
  kill -0 "$db" 2>/dev/null || { echo "openspan03-aio-start: PostgreSQL did not start" >&2; exit 1; }
  sleep 1
done

OPENSPAN03_DATA_DIR=/data/app \
  OPENSPAN03_DATABASE_URL=postgresql+asyncpg://openspan03@127.0.0.1:5432/openspan03 \
  OPENSPAN03_DATABASE_PASSWORD_FILE=/data/secrets/db_password \
  OPENSPAN03_INFERENCE_KEY_FILE=/data/secrets/inference_key \
  OPENSPAN03_FORWARDED_ALLOW_IPS=127.0.0.1 OPENSPAN03_API_HOST=127.0.0.1 OPENSPAN03_API_PORT=8000 \
  openspan03-api-start &
api=$!

OPENSPAN03_API_UPSTREAM=127.0.0.1:8000 \
  caddy run --config /etc/caddy/Caddyfile --adapter caddyfile &
web=$!

# `wait -n` also returns on a trapped signal; whichever way, stop everything.
set +e
wait -n "$db" "$api" "$web"
code=$?
stop
exit "$code"
