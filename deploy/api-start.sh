#!/bin/sh
# Start command of the API image: run the database migrations, then uvicorn.
# `openspan03-api-start migrate` runs the migrations only. Both first refuse (exit 78) a database
# whose migration revision this release does not know: see docs/upgrade.md.
#
#   OPENSPAN03_DATABASE_PASSWORD_FILE  file holding the database password (a mounted
#                                    secret); the API and the migrations read it and
#                                    hand it to asyncpg, so it is never in the environment
#                                    of the API or of the programs it starts
#   OPENSPAN03_FORWARDED_ALLOW_IPS     addresses or networks whose X-Forwarded-For is
#                                    trusted (default: the networks this container
#                                    is attached to, i.e. the compose network where
#                                    the web proxy lives)
#   OPENSPAN03_API_HOST                address to listen on (default 0.0.0.0; the all-in-one
#                                    image uses 127.0.0.1)
#   OPENSPAN03_API_PORT                port to listen on (default 8000)
#   OPENSPAN03_LOG_CONFIG              uvicorn log config (default: /app/log-config.json:
#                                    JSON lines through the credential-redacting filter)
set -eu

if [ "${1:-}" != migrate ] && [ -z "${OPENSPAN03_FORWARDED_ALLOW_IPS:-}" ]; then
  # The directly attached IPv4 networks, from the kernel routing table. The API port
  # is not published, so only containers on these networks can reach it.
  OPENSPAN03_FORWARDED_ALLOW_IPS="$(python - <<'EOF'
import ipaddress
import socket
import struct

nets = []
with open("/proc/net/route", encoding="ascii") as fh:
    for line in fh.read().splitlines()[1:]:
        fields = line.split()
        dest, gateway, mask = (int(fields[i], 16) for i in (1, 2, 7))
        if dest == 0 or gateway != 0:
            continue
        addr = socket.inet_ntoa(struct.pack("<L", dest))
        netmask = socket.inet_ntoa(struct.pack("<L", mask))
        nets.append(str(ipaddress.ip_network(f"{addr}/{netmask}")))
print(",".join(nets) or "127.0.0.1")
EOF
)"
fi

# An older release must not run on a database a newer one migrated (exit 78, one message).
python -m openspan03.adapters.persistence.revision_guard
alembic upgrade head
[ "${1:-}" != migrate ] || exit 0
echo "openspan03-api-start: trusting X-Forwarded-For from $OPENSPAN03_FORWARDED_ALLOW_IPS" >&2
# An open request may hold a stop for 5 s: Docker kills at 10 s, and the shutdown that writes the
# buffered decisions comes after the requests.
exec uvicorn openspan03.api.app:create_app --factory \
  --host "${OPENSPAN03_API_HOST:-0.0.0.0}" --port "${OPENSPAN03_API_PORT:-8000}" \
  --proxy-headers --forwarded-allow-ips "$OPENSPAN03_FORWARDED_ALLOW_IPS" \
  --log-config "${OPENSPAN03_LOG_CONFIG:-/app/log-config.json}" \
  --timeout-graceful-shutdown 5 \
  --no-server-header
