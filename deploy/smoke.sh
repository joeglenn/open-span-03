#!/bin/sh
# Smoke test of a running Open-Span-03 stack, used by tools/deploy and `./x e2e-stack`.
#
#   deploy/smoke.sh <base url>        e.g. deploy/smoke.sh http://127.0.0.1:8600
#
# Checks: /healthz answers {"status":"ok"}, /readyz is ready, the app's HTML (with its
# security headers) is served for a client-side route, a protected route answers 401
# with an auth.required problem, a request body over 1 MiB gets 413 upload.too_large,
# the two upload routes pass 2 MiB bodies on (401, not the 1 MiB cap), and a WebSocket without credentials is closed with 4401 (which needs WebSocket support
# in the API server). With OPENSPAN03_SMOKE_TOKEN set (an API token, read scope is enough) it also
# reads /api/v1/system/status and fails when `memory_vectors` is not healthy: notes that cannot
# get a vector (the embedding server's model name or size refused, a failing batch) show up
# here and nowhere else. Without the token that check is skipped. Needs curl; the WebSocket and
# memory checks need python3 and are skipped without.
set -eu

base="${1:?usage: smoke.sh <base url>}"
base="${base%/}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
failed=0

ok() { echo "smoke: ok    $*"; }
bad() { echo "smoke: FAIL  $*" >&2; failed=1; }

# fetch <path> -> $tmp/body, $tmp/headers (lower-cased), prints the status code
fetch() {
  curl -sS --max-time 10 -o "$tmp/body" -D "$tmp/raw" -w '%{http_code}' "$base$1" || echo 000
  tr 'A-Z' 'a-z' < "$tmp/raw" | tr -d '\r' > "$tmp/headers" 2>/dev/null || :
}

status="$(fetch /healthz)"
if [ "$status" = 200 ] && [ "$(tr -d ' \n' < "$tmp/body")" = '{"status":"ok"}' ]; then
  ok "/healthz"
else
  bad "/healthz: HTTP $status $(head -c 200 "$tmp/body")"
fi

status="$(fetch /readyz)"
if [ "$status" = 200 ] && grep -q '"ready"' "$tmp/body"; then ok "/readyz"; else bad "/readyz: HTTP $status"; fi

status="$(fetch /login)"
if [ "$status" = 200 ] && grep -q '<div id="root">' "$tmp/body" && grep -q '<title>Open-Span-03</title>' "$tmp/body"; then
  ok "/login serves the app"
else
  bad "/login: HTTP $status"
fi
for header in content-security-policy x-content-type-options x-frame-options referrer-policy; do
  grep -q "^$header:" "$tmp/headers" || bad "/login: no $header header"
done
grep -q '^permissions-policy:.*camera=(self).*display-capture=(self)' "$tmp/headers" \
  || bad "/login: permissions-policy must allow camera and display-capture for the app"

status="$(fetch /api/v1/auth/me)"
if [ "$status" = 401 ] && grep -q '^content-type: application/problem+json' "$tmp/headers" \
  && grep -q '"code":"auth.required"' "$tmp/body"; then
  ok "/api/v1/auth/me needs auth (401 problem)"
else
  bad "/api/v1/auth/me: HTTP $status $(head -c 200 "$tmp/body")"
fi

head -c 2097152 /dev/zero | tr '\0' x > "$tmp/big"
status="$(curl -sS --max-time 20 -o "$tmp/body" -w '%{http_code}' -H 'Content-Type: application/json' \
  --data-binary @"$tmp/big" "$base/api/v1/auth/setup" || echo 000)"
if [ "$status" = 413 ] && grep -q '"code":"upload.too_large"' "$tmp/body"; then
  ok "2 MiB request body refused (413 upload.too_large)"
else
  bad "2 MiB request body: HTTP $status $(head -c 200 "$tmp/body")"
fi

# The upload route takes bodies far over 1 MiB: the web proxy must pass them on (the API
# then answers 401 without credentials). A cap meant for JSON would cut a video at 1 MiB.
path=/api/v1/uploads
status="$(curl -sS --max-time 20 -o "$tmp/body" -w '%{http_code}' -H 'Content-Type: multipart/form-data; boundary=x' \
  --data-binary @"$tmp/big" "$base$path" || echo 000)"
if [ "$status" = 401 ] && grep -q '"code":"auth.required"' "$tmp/body"; then
  ok "$path passes a 2 MiB body on to the API (401)"
else
  bad "$path with a 2 MiB body: HTTP $status $(head -c 200 "$tmp/body") (want 401 from the API, not the proxy's 1 MiB cap)"
fi

# A video declared larger than the proxy's upload cap (2100 MiB: only the header is sent,
# the proxy answers at once) gets the upload's own 413 with that figure, not the JSON routes'
# 1 MiB one.
if command -v python3 >/dev/null 2>&1; then
  path=/api/v1/uploads
  result="$(python3 - "$base" "$path" <<'PY' 2>&1 || true
import http.client, sys, urllib.parse
u = urllib.parse.urlparse(sys.argv[1])
c = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=10)
c.putrequest("POST", sys.argv[2])
c.putheader("Content-Type", "multipart/form-data; boundary=x")
c.putheader("Content-Length", str(2100 * 2**20 + 1))
c.endheaders()
r = c.getresponse()
print(r.status, r.read().decode("utf-8", "replace"))
PY
)"
  case "$result" in
    413\ *upload.too_large*2202009600*)
      case "$result" in
        *1048576*) bad "$path over the upload cap: the 413 names the 1 MiB figure: $result" ;;
        *) ok "$path over the upload cap gets the upload 413 (2202009600 bytes)" ;;
      esac ;;
    *) bad "$path declared over the upload cap: $result (want 413 upload.too_large with 2202009600)" ;;
  esac
fi

if command -v python3 >/dev/null 2>&1; then
  result="$(python3 "$(dirname "$0")/ws-check.py" "$base" /ws/ping 2>&1 || true)"
  if [ "$result" = "close 4401" ]; then
    ok "/ws/ping without auth is closed with 4401"
  else
    bad "/ws/ping without auth: $result (want: close 4401)"
  fi
else
  echo "smoke: skip  WebSocket check (no python3)"
fi

# Memory vectors: every note gets a vector (or waits for one while the embedding server is away).
if [ -n "${OPENSPAN03_SMOKE_TOKEN:-}" ]; then
  if command -v python3 >/dev/null 2>&1; then
    if verdict="$(python3 "$(dirname "$0")/check-memory-vectors.py" "$base" 2>&1)"; then
      ok "$verdict"
    else
      bad "$verdict"
    fi
  else
    echo "smoke: skip  memory_vectors check (no python3)"
  fi
fi

if [ "$failed" = 0 ]; then echo "smoke: passed ($base)"; else echo "smoke: FAILED ($base)" >&2; fi
exit "$failed"
