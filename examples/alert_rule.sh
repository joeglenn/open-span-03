#!/usr/bin/env bash
# The alert side of the webhook example.
#   alert_rule.sh webhook <receiver-url>                      make a webhook; prints its secret (shown once)
#   alert_rule.sh ask <stream-id> "<question>" <option-key>   add a question that alerts when it becomes <option-key>
set -euo pipefail
API="${OPENSPAN03_URL:-http://127.0.0.1:8600}/api/v1"
AUTH=(-H "Authorization: Bearer $OPENSPAN03_TOKEN" -H 'content-type: application/json')
case "$1" in
  webhook)
    curl -sS --fail-with-body "${AUTH[@]}" -d "{\"name\": \"example receiver\", \"url\": \"$2\", \"events\": [\"alert\"]}" "$API/webhooks" | jq '{id, url, secret}' ;;
  ask)
    # One call: the question and its alert rule (it alerts when the state becomes <option-key>).
    curl -sS --fail-with-body "${AUTH[@]}" -d "{\"question\": \"$3\", \"alert\": {\"on\": \"$4\", \"min_duration_s\": 0, \"cooldown_s\": 60}}" "$API/streams/$2/asks" | jq '{id, question, alert: .spec.alert}' ;;
  *) echo "usage: alert_rule.sh webhook <url> | ask <stream-id> <question> <option-key>" >&2; exit 2 ;;
esac
