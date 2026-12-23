#!/usr/bin/env bash
# Open-Span-03 from the shell: sign in, make an API token, add a stream from a link, add a
# question, read the answers and the events. Needs curl and jq.
#   OPENSPAN03_URL=http://localhost:8600 OPENSPAN03_PASSWORD=... ./curl_quickstart.sh rtsp://cam.example/live
set -euo pipefail
URL="${OPENSPAN03_URL:-http://127.0.0.1:8600}"; API="$URL/api/v1"; LINK="${1:?usage: curl_quickstart.sh <rtsp:// or https:// link>}"
JSON=(-H 'content-type: application/json')

# 1. Sign in (a browser-style session), then make an API token. The token is shown once.
jar="$(mktemp)"; trap 'rm -f "$jar"' EXIT
# The password goes from the environment through jq to curl's stdin: never into a command line.
: "${OPENSPAN03_PASSWORD:?set OPENSPAN03_PASSWORD}"
jq -n '{password: env.OPENSPAN03_PASSWORD}' | curl -sS --fail-with-body -c "$jar" "${JSON[@]}" -d @- "$API/auth/login" -o /dev/null
TOKEN="$(curl -sS --fail-with-body -b "$jar" "${JSON[@]}" -d '{"name": "curl example"}' "$API/tokens" | jq -r .token)"
echo "token: ${TOKEN:0:8}... (kept in \$TOKEN)"
AUTH=(-H "Authorization: Bearer $TOKEN" "${JSON[@]}")

# 2. Add a stream from the link. rtsp(s):// links are kind rtsp; http(s):// links (HLS, MJPEG, YouTube Live) kind http.
case "$LINK" in rtsp*) KIND=rtsp ;; *) KIND=http ;; esac
STREAM="$(jq -n --arg name "curl example $RANDOM" --arg kind "$KIND" --arg uri "$LINK" '{name: $name, kind: $kind, uri: $uri}' \
  | curl -sS --fail-with-body "${AUTH[@]}" -d @- "$API/streams" | jq -r .id)"
echo "stream: $STREAM"

# 3. Add a plain-English question; the response says how it was understood.
curl -sS --fail-with-body "${AUTH[@]}" -d '{"question": "Is there a person in the frame?"}' "$API/streams/$STREAM/asks" | jq '{id, kind: .spec.kind, preview}'

# 4. Start watching (a camera's monitor keeps it running), then read the answers a few seconds later.
curl -sS --fail-with-body -X PATCH "${AUTH[@]}" -d '{"enabled": true}' "$API/streams/$STREAM/monitor" | jq '{enabled, health: .health.state}'
sleep 15
STATUS="$(curl -sS --fail-with-body "${AUTH[@]}" "$API/streams/$STREAM/status")"
echo "$STATUS" | jq '{state, reason_code, healthy, limited_by, answers_hz, head_ms}'
# The current answer of every question in one call: value (yes/no, a number or an option), how old the
# reading is, since when it has had that value, and whether it can be trusted as "now" (status: current).
curl -sS --fail-with-body "${AUTH[@]}" "$API/streams/$STREAM/answers" | jq -c '.answers[] | {question, value, confidence, status, age_ms, since}'

# 5. Events: when an answer changed (newest first).
curl -sS --fail-with-body "${AUTH[@]}" "$API/events?stream_id=$STREAM&limit=3" | jq '.items[] | {at, question, from_state, to_state, frame_url}'
