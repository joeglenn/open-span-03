#!/usr/bin/env python3
"""Read `memory_vectors` from the system status and fail unless it is healthy (deploy/smoke.sh).

    OPENSPAN03_SMOKE_TOKEN=<api token> deploy/check-memory-vectors.py <base url>

Prints one line; exit 0 when the notes get their vectors (`idle`, `working`, `off`), 1 when
they do not (the embedding server does not answer, a batch fails, or its model identity is
refused: `blocked`, with the reason code and what to set), 2 when the status cannot be read.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request


def verdict(status: dict[str, object]) -> tuple[int, str]:
    v = status.get("memory_vectors")
    if not isinstance(v, dict):
        return 0, "memory_vectors: not reported (memory is off)"
    state, waiting = v.get("state"), v.get("waiting")
    if state in ("idle", "working", "off"):
        return 0, f"memory_vectors {state}, {waiting} note(s) waiting"
    if state == "waiting_for_embedder":
        return 1, f"memory_vectors: the embedding server does not answer ({waiting} note(s) wait)"
    return 1, f"memory_vectors {state} ({v.get('reason')}): {v.get('last_error')}"


def main(argv: list[str]) -> int:
    if len(argv) != 2 or not os.environ.get("OPENSPAN03_SMOKE_TOKEN"):
        print("usage: OPENSPAN03_SMOKE_TOKEN=<token> check-memory-vectors.py <base url>", file=sys.stderr)
        return 2
    request = urllib.request.Request(  # noqa: S310 - the base url is the operator's
        argv[1].rstrip("/") + "/api/v1/system/status",
        headers={"Authorization": f"Bearer {os.environ['OPENSPAN03_SMOKE_TOKEN']}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
            status = json.load(response)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"memory_vectors: could not read /api/v1/system/status: {exc}")
        return 2
    code, line = verdict(status)
    print(line)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv))
