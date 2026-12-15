#!/usr/bin/env bash
# Host-side part of fault-test scenario 6 (called by `./x fault-test`, stack still up):
# the backup tool must exit non-zero, say why, and leave no partial archive when it cannot write.
#
#   host-checks.sh <env file> <project> <results.jsonl>
#
# A real full file system needs root (mount) and the API's full volume is not on the host,
# so the failing write is made with a file size limit (RLIMIT_FSIZE, `ulimit -f`): every write
# past 64 KB fails, the tool's output files included. That is a write error, not ENOSPC;
# the tool does not tell the two apart (docs/operations.md, "What happens when things break").
set -uo pipefail

ENV_FILE="${1:?env file}"; PROJECT="${2:?project}"; RESULTS="${3:?results file}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
TOOL="$ROOT/tools/openspan03-backup"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/openspan03-fault-backup.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
common=(--env-file "$ENV_FILE" --compose-file "$ROOT/deploy/compose.yaml" --project "$PROJECT")

record() { # case expected observed verdict
  python3 - "$RESULTS" "$@" <<'PY'
import json, sys
path, case, expected, observed, verdict = sys.argv[1:6]
with open(path, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"scenario": "6 disk", "case": case, "expected": expected, "observed": observed,
                         "verdict": verdict, "recovery_s": None}) + "\n")
PY
}

rc=0; "$TOOL" backup "${common[@]}" --out "$WORK/ok" --keep 0 > "$WORK/ok.out" 2> "$WORK/ok.err" || rc=$?
echo "host-checks: backup on the healthy stack: exit $rc"
if [ "$rc" != 0 ]; then
  record "backup tool, healthy" "exit 0" "exit $rc: $(tail -n 3 "$WORK/ok.err" | tr '\n' ' ')" defect
  exit 0
fi

rc=0
( ulimit -f 64; "$TOOL" backup "${common[@]}" --out "$WORK/full" --keep 0 > "$WORK/full.out" 2> "$WORK/full.err" ) || rc=$?
left="$(find "$WORK/full" -mindepth 1 2>/dev/null | wc -l)"
msg="$(tr '\n' ' ' < "$WORK/full.err" | cut -c1-300)"
echo "host-checks: backup with writes limited to 64 KB: exit $rc, files left $left, stderr: $msg"
verdict=holds
[ "$rc" != 0 ] || verdict=defect
[ "$left" = 0 ] || verdict=defect
printf '%s' "$msg" | grep -Eqi 'fail|error|space|limit|cannot|write' || verdict=defect
record "backup tool, failing write" "non-zero exit, a clear message, no partial archive left" \
  "exit $rc, entries left in the output dir $left, message: ${msg:-<none>} (writes limited by ulimit -f; not a real ENOSPC)" "$verdict"
exit 0
