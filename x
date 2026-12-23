#!/usr/bin/env bash
# Open-Span-03 task runner: a thin wrapper around Docker Compose.
# Needs only bash and Docker with the Compose plugin on the host.
#
# Environment:
#   COMPOSE_PROJECT_NAME  compose project (default: osp03-dev); one per sandbox
#   OPENSPAN03_PORT_BASE    first port of this sandbox's block of ten (default: 8690)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-osp03-dev}"
export OPENSPAN03_PORT_BASE="${OPENSPAN03_PORT_BASE:-8690}"
case "$OPENSPAN03_PORT_BASE" in
  '' | *[!0-9]*) echo "x: OPENSPAN03_PORT_BASE must be a number, got '$OPENSPAN03_PORT_BASE'" >&2; exit 2 ;;
esac
# Port block layout: base+0 API, base+1 web dev server, base+2 Postgres,
# base+3 production stack of `./x e2e-stack`, base+4 the all-in-one image of `./x aio test`.
export OPENSPAN03_PORT_API=$((OPENSPAN03_PORT_BASE + 0))
export OPENSPAN03_PORT_WEB=$((OPENSPAN03_PORT_BASE + 1))
export OPENSPAN03_PORT_DB=$((OPENSPAN03_PORT_BASE + 2))
export OPENSPAN03_PORT_STACK=$((OPENSPAN03_PORT_BASE + 3))
# Containers run as the calling user so files written into the bind mount stay ours.
OPENSPAN03_UID="$(id -u)"
OPENSPAN03_GID="$(id -g)"
export OPENSPAN03_UID OPENSPAN03_GID

DEV=(docker compose -f deploy/compose.dev.yml)
TEST=(docker compose -f deploy/compose.dev.yml -f deploy/compose.test.yml)

usage() {
  cat <<'EOF'
usage: ./x <command> [args]

  help                  show this list
  fmt                   format Python code (ruff format + ruff check --fix)
  lint                  ruff lint and format check
  typecheck             mypy --strict
  test [pytest args]    unit + contract tests, no network
  test-int              integration tests against a throwaway Postgres
  cov                   all tests with the coverage gates (90% domain/, 80% overall),
                        except the event-loop timing tests (see loop)
  loop                  event-loop timing tests (-m loop_timing), without coverage
  test-live             -m live: a few real requests to a model provider
  test-net [pytest args] opt-in: real public webcams end to end (needs the internet; never
                        part of the gate): OPENSPAN03_NET_REVIEW_DIR (a host directory, for the
                        saved frames and results.json), OPENSPAN03_NET_SECONDS (per cam, default 75),
                        OPENSPAN03_NET_LIST_DIR (check the *.json lists in that directory instead
                        of the shipped one), OPENSPAN03_NET_QUICK=1 (first frame and frame rate
                        only), OPENSPAN03_NET_SHARD=i/n (every n-th cam)
  perception [step]     perception service in a CPU container, no network:
                        lint, fmt, typecheck, test [pytest args], or all (default)
  perception-check      start the add-on from the blocks of docs/perception.md (builds the image;\
                        a stand-in model; /health must answer), by container name, no prune
  mcp [step]            the MCP server (clients/mcp) and the examples (examples/): lint,\
                        typecheck, test [pytest args], int (its integration tests and the\
                        examples against a real backend; OPENSPAN03_REAL_CLIPS for real\
                        footage), install (clean-container install), or all (default)
  tools-fmt             format the Python files of tools/ with their own ruff settings
  tools-test [args]     the tools in tools/: ruff, mypy, unit tests (no network)
  fe <script>           frontend script: lint, typecheck, test, build, storybook,
                        dev, storybook:dev, gen:api; `fe install` updates the lockfile
  e2e [playwright args] Playwright against a throwaway stack (db, api, built frontend);
                        OPENSPAN03_E2E_DEMOS_DIR (else $OPENSPAN03_BENCH_DIR/demos) mounts the
                        built demo clips read-only for the demo clips tests
  backup-test           backup and restore proof on the production images: a real clip is
                        run, backed up (writes during the backup), destroyed, restored
                        and compared (deploy/backup-test; OPENSPAN03_BENCH_DIR for the clip)
  e2e-stack [pw args]   build the production images, start deploy/compose.yaml on a
                        throwaway data dir (truth server as the fast endpoint), run
                        deploy/smoke.sh and the Playwright smoke and Watch tests
  deploy-test           tools/deploy --local on a sandbox stack with a real migration: backup
                        before it, refusal when the backup fails, --no-backup, archives kept
                        (builds the production images)
  fault-test [--smoke] [n...]  fault injection on the production images (inference endpoints,
                        camera, database, full disk, API kill, webhook receiver); about 69
                        minutes, `--smoke` a few (a gate step; the full run is not); prints one table and writes
                        fault-results.json; needs OPENSPAN03_BENCH_DIR (deploy/fault-test)
  docs                  documentation checks: relative links and anchors, commands in code
                        blocks, docs/settings.md against the code (in the dev container; without Docker, in a small venv)
  check-private         no private addresses, tailnet names or foreign service names
  audit                 pip-audit, pnpm audit (high), licence checks (no GPL/AGPL)
  openapi [--check]     export the OpenAPI schema and regenerate TypeScript types
  actions-pinned        every `uses:` in .github/ is pinned to a commit SHA
  aio [test]            build the all-in-one image openspan03-aio (deploy/aio.Dockerfile, from
                        the API and web images); `aio test` also starts it on a throwaway volume,
                        runs deploy/smoke.sh, restarts it (data kept), checks a clean stop, a
                        start after a power loss and that a second container is refused
  ffmpeg-check          the FFmpeg licence check on the dev and API images (deploy/ffmpeg/check-image.sh)
  gate                  the local gate: most of what CI runs (not the secret scan, gitleaks over the
                        full history, or `audit`: both need the network) plus the heavy checks CI
                        leaves out (perception, backup, deploy, all-in-one and fault tests)
  up | down | logs      dev stack
  bench <args>          spanbench
  lock                  regenerate backend/uv.lock inside a container

Environment: COMPOSE_PROJECT_NAME, OPENSPAN03_PORT_BASE (block of ten ports).
EOF
}

not_available() {
  echo "x: '$1' is not available yet ($2)" >&2
  exit 3
}

# Run a command in the dev container (image rebuilt only when inputs change).
dev() {
  "${DEV[@]}" build --quiet dev >/dev/null
  "${DEV[@]}" run --rm --no-deps dev "$@"
}

cmd_fmt() { dev sh -c 'ruff format . && ruff check --fix .'; }
cmd_lint() { dev sh -c 'ruff check . && ruff format --check .'; }
cmd_typecheck() { dev mypy; }
cmd_test() { dev pytest "$@"; }

# Wall-clock bounds on the event loop (a health request within 100 ms while heavy work
# runs), measured in their own process and without coverage: a coverage run's tracing and
# a whole test session's heap are not what these tests are about. The cov step skips them.
cmd_loop() { dev pytest -m loop_timing -q -p no:cacheprovider tests/unit "$@"; }

# Coverage gates: 90% on domain/, 80% overall. With backend/tests/integration present,
# unit, contract and integration tests run in one pass against the throwaway Postgres.
COV_SCRIPT='pytest --cov=openspan03 --cov-report= -q "$@" \
    && echo "coverage: domain/ (gate 90%)" \
    && coverage report --include="*/openspan03/domain/*" --fail-under=90 \
    && echo "coverage: overall (gate 80%)" \
    && coverage report --fail-under=80'

# Real footage for the integration suite: OPENSPAN03_REAL_CLIPS names a directory of
# bench clips (security/, general/, wildlife/ ...), mounted read-only; unset, those tests
# are skipped (the committed fixture clip still runs).
REAL=()
if [ -n "${OPENSPAN03_REAL_CLIPS:-}" ]; then
  [ -d "$OPENSPAN03_REAL_CLIPS" ] || { echo "x: OPENSPAN03_REAL_CLIPS is not a directory" >&2; exit 2; }
  REAL=(-v "$(cd "$OPENSPAN03_REAL_CLIPS" && pwd):/run/real-clips:ro" -e OPENSPAN03_REAL_CLIPS=/run/real-clips)
fi

cmd_cov() {
  if [ ! -d backend/tests/integration ]; then
    dev sh -c "$COV_SCRIPT" sh -m "not loop_timing" "$@"
    return
  fi
  "${TEST[@]}" build --quiet dev >/dev/null
  local rc=0
  "${TEST[@]}" run --rm ${REAL[@]+"${REAL[@]}"} dev sh -c "$COV_SCRIPT" sh tests/unit tests/contract tests/integration \
    -m "not loop_timing" "$@" || rc=$?
  "${TEST[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || true
  return "$rc"
}

cmd_test_int() {
  [ -d backend/tests/integration ] || not_available test-int "no backend/tests/integration yet"
  "${TEST[@]}" build --quiet dev >/dev/null
  local rc=0
  "${TEST[@]}" run --rm ${REAL[@]+"${REAL[@]}"} dev pytest tests/integration "$@" || rc=$?
  "${TEST[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || true
  return "$rc"
}

# Opt-in: the starter list's real public webcams through the whole app (docs/webcams.md). Not
# part of the gate: it needs the internet and its outcome depends on what is live today.
cmd_test_net() {
  [ -d backend/tests/public_feeds ] || not_available test-net "no backend/tests/public_feeds"
  local args=() review="${OPENSPAN03_NET_REVIEW_DIR:-}"
  if [ -n "$review" ]; then
    mkdir -p "$review"
    args+=(-v "$(cd "$review" && pwd):/review" -e OPENSPAN03_NET_REVIEW_DIR=/review)
  fi
  [ -n "${OPENSPAN03_NET_SECONDS:-}" ] && args+=(-e OPENSPAN03_NET_SECONDS)
  [ -n "${OPENSPAN03_NET_QUICK:-}" ] && args+=(-e OPENSPAN03_NET_QUICK)
  [ -n "${OPENSPAN03_NET_SHARD:-}" ] && args+=(-e OPENSPAN03_NET_SHARD)
  if [ -n "${OPENSPAN03_NET_LIST_DIR:-}" ]; then
    args+=(-v "$(cd "$OPENSPAN03_NET_LIST_DIR" && pwd):/list:ro" -e OPENSPAN03_NET_LIST_DIR=/list)
  fi
  "${DEV[@]}" build --quiet dev >/dev/null
  "${DEV[@]}" run --rm --no-deps -e OPENSPAN03_NET_TESTS=1 ${args[@]+"${args[@]}"} dev \
    pytest -p no:cacheprovider -s tests/public_feeds "$@"
}

# Live checks against a real inference node. URLs come from the caller's environment
# (OPENSPAN03_FAST_URL required, OPENSPAN03_DEEP_URL, OPENSPAN03_EMBED_URL,
# OPENSPAN03_PERCEPTION_URL, OPENSPAN03_LIVE_IMAGE, OPENSPAN03_LIVE_CLIP optional); the key file named by
# OPENSPAN03_INFERENCE_KEY_FILE is mounted read-only into the container.
cmd_test_live() {
  [ -d backend/tests/live ] || not_available test-live "no backend/tests/live yet"
  local args=() var key
  for var in OPENSPAN03_FAST_URL OPENSPAN03_FAST_HD_URL OPENSPAN03_DEEP_URL OPENSPAN03_EMBED_URL OPENSPAN03_PERCEPTION_URL; do
    [ -n "${!var:-}" ] && args+=(-e "$var")
  done
  if [ -n "${OPENSPAN03_LIVE_IMAGE:-}" ]; then
    args+=(-v "$(cd "$(dirname "$OPENSPAN03_LIVE_IMAGE")" && pwd)/$(basename "$OPENSPAN03_LIVE_IMAGE"):/run/live-image.jpg:ro"
      -e OPENSPAN03_LIVE_IMAGE=/run/live-image.jpg)
  fi
  if [ -n "${OPENSPAN03_LIVE_CLIP:-}" ]; then
    args+=(-v "$(cd "$(dirname "$OPENSPAN03_LIVE_CLIP")" && pwd)/$(basename "$OPENSPAN03_LIVE_CLIP"):/run/live-clip.mp4:ro"
      -e OPENSPAN03_LIVE_CLIP=/run/live-clip.mp4)
  fi
  if [ -n "${OPENSPAN03_LIVE_CLIP2:-}" ]; then
    args+=(-v "$(cd "$(dirname "$OPENSPAN03_LIVE_CLIP2")" && pwd)/$(basename "$OPENSPAN03_LIVE_CLIP2"):/run/live-clip2.mp4:ro"
      -e OPENSPAN03_LIVE_CLIP2=/run/live-clip2.mp4)
  fi
  if [ -n "${OPENSPAN03_LIVE_HD_OUTAGE:-}" ] || [ -n "${OPENSPAN03_LIVE_SECONDS:-}" ]; then
    args+=(-e OPENSPAN03_LIVE_HD_OUTAGE -e OPENSPAN03_LIVE_SECONDS)
  fi
  if [ -n "${OPENSPAN03_INFERENCE_KEY_FILE:-}" ]; then
    key="$(cd "$(dirname "$OPENSPAN03_INFERENCE_KEY_FILE")" && pwd)/$(basename "$OPENSPAN03_INFERENCE_KEY_FILE")"
    [ -r "$key" ] || { echo "x: cannot read OPENSPAN03_INFERENCE_KEY_FILE" >&2; exit 2; }
    args+=(-v "$key:/run/secrets/inference_key:ro" -e OPENSPAN03_INFERENCE_KEY_FILE=/run/secrets/inference_key)
  fi
  "${DEV[@]}" build --quiet dev >/dev/null
  "${DEV[@]}" run --rm --no-deps ${args[@]+"${args[@]}"} dev pytest -m live -p no:cacheprovider -s tests/live "$@"
}

cmd_fe() {
  [ -f frontend/package.json ] || not_available fe "no frontend/package.json yet"
  [ $# -ge 1 ] || { echo "usage: ./x fe <script> (install updates pnpm-lock.yaml)" >&2; exit 2; }
  if [ "$1" = install ]; then
    shift
    "${DEV[@]}" --profile fe run --rm --no-deps fe corepack pnpm install "$@"
    return
  fi
  # Servers publish the web port; one-shot scripts do not, so several can run at once.
  local ports=()
  case "$1" in dev | preview | storybook:dev) ports=(--service-ports) ;; esac
  "${DEV[@]}" --profile fe run --rm --no-deps "${ports[@]}" fe sh -c \
    'corepack pnpm install --frozen-lockfile --reporter=append-only >/dev/null && exec corepack pnpm run "$@"' sh "$@"
}

# The e2e stack is its own throwaway set of services (profile e2e): fresh database,
# migrated API with a new setup code, the built frontend behind `vite preview`.
# With OPENSPAN03_REVIEW_DIR set, review screenshots are written there as well.
# With the test RTSP server of compose.test.yml (`rtsp`, fed by `rtsp-feed` looping a
# real clip of OPENSPAN03_BENCH_DIR, else a generated picture) for the monitor e2e.
E2E=(docker compose -f deploy/compose.dev.yml -f deploy/compose.test.yml --profile e2e)

e2e_down() {
  "${E2E[@]}" rm --stop --force --volumes e2e e2e-web e2e-api e2e-fast e2e-db rtsp rtsp-feed >/dev/null 2>&1 || true
}

e2e_cleanup() {
  e2e_down
  [ -z "${E2E_DEMOS_OVERRIDE:-}" ] || rm -f "$E2E_DEMOS_OVERRIDE"
}

# The demo clips e2e (e2e/p7.spec.ts) runs on the five built demo clips and fetches
# nothing from the internet: a directory holding them (OPENSPAN03_E2E_DEMOS_DIR, else
# $OPENSPAN03_BENCH_DIR/demos; the files demos/fetch makes, e.g. security-v1.mp4) is mounted
# read-only into the e2e API and set as OPENSPAN03_DEMO_CLIPS_DIR through a compose override
# in a temporary file. Without such a directory the tests that need the clips skip.
E2E_DEMOS_OVERRIDE=""
e2e_demos() {
  local dir="${OPENSPAN03_E2E_DEMOS_DIR:-${OPENSPAN03_BENCH_DIR:+$OPENSPAN03_BENCH_DIR/demos}}"
  [ -n "$dir" ] && [ -f "$dir/security-v1.mp4" ] || return 0
  E2E_DEMOS_OVERRIDE="$(mktemp "${TMPDIR:-/tmp}/openspan03-e2e-demos.XXXXXX")"
  printf 'services:\n  e2e-api:\n    volumes:\n      - "%s:/demo-clips:ro"\n    environment:\n      OPENSPAN03_DEMO_CLIPS_DIR: /demo-clips\n' \
    "$(cd "$dir" && pwd)" >"$E2E_DEMOS_OVERRIDE"
  E2E+=(-f "$E2E_DEMOS_OVERRIDE")
}

# Test media for the Watch e2e, in frontend/e2e/.media (git-ignored, removed afterwards):
# the generated truth clip (red square 2-6 s, white boxes) and, with OPENSPAN03_REAL_CLIPS,
# one real security clip (OPENSPAN03_E2E_SECURITY_CLIP, a file name under security/clips/;
# default the first) and one real camera-trap sequence (OPENSPAN03_E2E_WILDLIFE_CLIP, a
# directory name under wildlife/clips/; default the first) packed at 5 fps into an
# MPEG-4 part 2 QuickTime file by the shipped ffmpeg. For the Phase 4-5 pages (e2e/p5.spec.ts)
# also one real general clip (OPENSPAN03_E2E_GENERAL_CLIP under general/clips/, default
# gen008.mp4) for the events and memory pages, and a second one (OPENSPAN03_E2E_WEBCAM_CLIP,
# default gen004.mp4) as MJPEG for Chromium's fake webcam (--use-file-for-fake-video-capture),
# so the push run sends real frames through the app's own capture code.
E2E_MEDIA='import os, shutil, subprocess
from pathlib import Path
from tests.runtime_support import make_truth_clip
out = Path("/src/frontend/e2e/.media")
out.mkdir(exist_ok=True)
make_truth_clip(out / "truth.mp4")
real = os.environ.get("OPENSPAN03_REAL_CLIPS")
if real:
    root = Path(real)
    name = os.environ.get("OPENSPAN03_E2E_SECURITY_CLIP") or ""
    sec = root / "security" / "clips" / name if name else sorted(root.glob("security/clips/*.mp4"))[0]
    shutil.copyfile(sec, out / "security.mp4")
    name = os.environ.get("OPENSPAN03_E2E_WILDLIFE_CLIP") or ""
    frames = root / "wildlife" / "clips" / name if name else sorted(root.glob("wildlife/clips/*/frame_000.jpg"))[0].parent
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-framerate", "0.5", "-i", str(frames / "frame_%03d.jpg"),
                    "-vf", "fps=5,scale=1280:-2", "-c:v", "mpeg4", "-q:v", "3", str(out / "wildlife.mov")],
                   check=True, timeout=180)
    general = root / "general" / "clips" / (os.environ.get("OPENSPAN03_E2E_GENERAL_CLIP") or "gen008.mp4")
    shutil.copyfile(general, out / "general.mp4")
    webcam = root / "general" / "clips" / (os.environ.get("OPENSPAN03_E2E_WEBCAM_CLIP") or "gen004.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-threads", "2", "-stream_loop", "3", "-i", str(webcam),
                    "-vf", "fps=10,scale=640:-2", "-t", "60", "-c:v", "mjpeg", "-q:v", "4", "-f", "image2pipe",
                    str(out / "webcam.mjpeg")], check=True, timeout=180)
    # The three demo clips (the files demos/fetch builds) for the README samples (e2e/readme-shots.spec.ts).
    for demo, target in (("security", "sample-people"), ("wildlife", "sample-animals"), ("robot", "sample-state")):
        built = root / "demos" / f"{demo}-v1.mp4"
        # The wildlife clip is MPEG-4 part 2, which no browser plays: a H.264 copy next to it (the command is in
        # docs/img/README.md) is used when it is there.
        if (root / "demos" / f"{demo}-v1-h264.mp4").is_file():
            built = root / "demos" / f"{demo}-v1-h264.mp4"
        if built.is_file():
            shutil.copyfile(built, out / f"{target}.mp4")
    (out / "clips.txt").write_text(
        f"security {sec.name}\nwildlife {frames.name}\ngeneral {general.name}\nwebcam {webcam.name}\n")
    print(f"e2e media: real security clip {sec.name}, camera-trap sequence {frames.name}, "
          f"general clip {general.name}, webcam clip {webcam.name}")
# A source for the public webcams e2e: the general clip (else the truth clip) cut into 2 s HLS
# segments, copied (no encoding), which the spec serves as a live playlist from a path without
# .m3u8 in it.
src = out / "general.mp4"
if not src.is_file():
    src = out / "truth.mp4"
hls = out / "hls"
hls.mkdir(exist_ok=True)
if src.name == "truth.mp4":
    # MPEG-4 part 2 (the generated clip) cannot be copied into HLS segments: the hls muxer
    # leaves out the VOL header, so a reader finds no picture size and decodes nothing. Cut
    # and encode each 2 s segment on its own (plain MPEG-TS keeps the header) and write the
    # playlist by hand. The real general clip (H.264) is copied, as before.
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:2", "#EXT-X-MEDIA-SEQUENCE:0"]
    for i in range(4):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(i * 2), "-t", "2", "-i", str(src), "-an",
                        "-c:v", "mpeg4", "-q:v", "3", "-output_ts_offset", str(i * 2), "-f", "mpegts",
                        str(hls / f"seg{i:03d}.ts")], check=True, timeout=120)
        lines += ["#EXTINF:2.000,", f"seg{i:03d}.ts"]
    (hls / "source.m3u8").write_text("\n".join(lines + ["#EXT-X-ENDLIST"]) + "\n")
else:
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-t", "12", "-an", "-c:v", "copy", "-f", "hls",
                    "-hls_time", "2", "-hls_list_size", "0", "-hls_segment_filename", str(hls / "seg%03d.ts"),
                    str(hls / "source.m3u8")], check=True, timeout=120)'

e2e_media() {
  rm -rf frontend/e2e/.media
  "${DEV[@]}" build --quiet dev >/dev/null
  "${DEV[@]}" run --rm --no-deps ${REAL[@]+"${REAL[@]}"} -e OPENSPAN03_E2E_SECURITY_CLIP -e OPENSPAN03_E2E_WILDLIFE_CLIP \
    -e OPENSPAN03_E2E_GENERAL_CLIP -e OPENSPAN03_E2E_WEBCAM_CLIP \
    dev python -c "$E2E_MEDIA"
}

# This install's own webcam list (docs/webcams.md, "Add your own"): a file in the e2e API's
# webcams.d. Its links point at the test runner (the service name `e2e` resolves on the stack's
# network), where e2e/webcams.spec.ts serves a live HLS playlist at /live (no .m3u8 in the path)
# and a plain web page. A second file is deliberately bad, for GET /webcams/problems.
e2e_webcams() {
  "${E2E[@]}" exec -T e2e-api sh -c 'mkdir -p /tmp/openspan03-data/webcams.d && cat > /tmp/openspan03-data/webcams.d/e2e-local.json' <<'JSON'
{"version": 1, "cams": [
  {"id": "e2e-local-hls", "title": "E2E local HLS cam", "place": "The test runner", "category": "street",
   "link": "http://e2e:18090/live", "timezone": "America/Edmonton",
   "shows": "A real clip served as a live HLS playlist by the e2e runner (no internet).",
   "asks": ["Is anything moving in the picture?", "Is it a person?"]},
  {"id": "e2e-local-page", "title": "E2E local web page", "place": "The test runner", "category": "bird",
   "link": "http://e2e:18090/about.html", "timezone": "Europe/London",
   "shows": "A plain web page with no video: the link check says so.",
   "asks": ["Is a bird in view?"]}
]}
JSON
  "${E2E[@]}" exec -T e2e-api sh -c 'cat > /tmp/openspan03-data/webcams.d/e2e-broken.json' <<'JSON'
{"version": 1, "cams": [{"id": "broken-one", "title": "No questions", "place": "Nowhere", "category": "street", "link": "http://e2e:18090/live", "asks": []}]}
JSON
}

# Playwright environment for the Watch tests: the media made by e2e_media.
e2e_media_env() {
  printf '%s\n' -e E2E_TRUTH_CLIP=e2e/.media/truth.mp4
  if [ -f frontend/e2e/.media/security.mp4 ]; then printf '%s\n' -e E2E_REAL_MEDIA=e2e/.media; fi
  if [ -f frontend/e2e/.media/hls/source.m3u8 ]; then printf '%s\n' -e E2E_HLS_DIR=e2e/.media/hls; fi
  if [ -f frontend/e2e/.media/webcam.mjpeg ]; then
    printf '%s\n' -e E2E_WEBCAM=/src/frontend/e2e/.media/webcam.mjpeg
  fi
}

cmd_e2e() {
  [ -d frontend/e2e ] || not_available e2e "no frontend/e2e yet"
  # The e2e build keeps the mock Watch API (`?mock=` states the backend cannot be put in
  # on demand); production builds (`fe build`, the web image) leave it out.
  cmd_fe build:mock
  "${DEV[@]}" build --quiet dev >/dev/null
  local rc=0 code review=()
  e2e_demos
  e2e_down
  trap e2e_cleanup EXIT
  "${E2E[@]}" up --detach --wait e2e-db
  "${E2E[@]}" run --rm --no-deps e2e-api alembic upgrade head
  "${E2E[@]}" up --detach --wait e2e-api e2e-web
  "${E2E[@]}" up --detach rtsp rtsp-feed
  code="$("${E2E[@]}" exec -T e2e-api cat /tmp/openspan03-data/setup-code)"
  e2e_webcams
  e2e_media
  local media=()
  mapfile -t media < <(e2e_media_env)
  if [ -n "${OPENSPAN03_REVIEW_DIR:-}" ]; then
    mkdir -p "$OPENSPAN03_REVIEW_DIR"
    review=(-v "$(cd "$OPENSPAN03_REVIEW_DIR" && pwd):/review" -e OPENSPAN03_REVIEW_DIR=/review)
  fi
  # E2E_RTSP: the camera the monitor e2e reaches through its own cut-able TCP proxy;
  # E2E_RTSP_REAL says whether rtsp-feed loops a real clip.
  local rtsp_real=0
  [ -f "${OPENSPAN03_BENCH_DIR:-./test-media}/general/clips/gen007.mp4" ] && rtsp_real=1
  "${E2E[@]}" run --rm --no-deps --use-aliases -e OPENSPAN03_SETUP_CODE="$code" -e E2E_MOCK=1 -e OPENSPAN03_PERF_STRICT -e E2E_REAL_CAMS \
    -e E2E_RTSP=rtsp:8554 -e E2E_RTSP_REAL="$rtsp_real" -e E2E_DEMO_CLIPS="${E2E_DEMOS_OVERRIDE:+1}" \
    "${media[@]}" ${review[@]+"${review[@]}"} e2e ./node_modules/.bin/playwright test "$@" || rc=$?
  rm -rf frontend/e2e/.media
  e2e_cleanup
  trap - EXIT
  return "$rc"
}

# The production stack (deploy/compose.yaml) on a throwaway data dir and secrets, with
# images named <project>-api and <project>-web. Playwright runs on the stack's network
# against Caddy, so the CSP and the proxy are exercised too.
#
# The fast endpoint is the truth server (backend/tests/truth_server.py, answers computed
# from the pixels) in a container on the stack's network, so the Watch tests run the real
# upload -> ask -> ribbon flow on the production images, the real camera-trap fixture
# included. With OPENSPAN03_E2E_FAST_URL (and OPENSPAN03_E2E_INFERENCE_KEY_FILE; optionally
# OPENSPAN03_E2E_DEEP_URL, OPENSPAN03_E2E_PERCEPTION_URL, OPENSPAN03_E2E_EMBED_URL) a real inference node answers
# instead. OPENSPAN03_REAL_CLIPS adds real bench clips and OPENSPAN03_REVIEW_DIR the review
# screenshots, as for `./x e2e`.
cmd_e2e_stack() {
  [ -f deploy/compose.yaml ] || not_available e2e-stack "no deploy/compose.yaml yet"
  local tmp project="${COMPOSE_PROJECT_NAME}-stack" rc=0 code pw_image cpus fast_url extra=""
  cpus="$(nproc)"
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/openspan03-stack.XXXXXX")"
  mkdir -p "$tmp/data/app" "$tmp/data/postgres" "$tmp/secrets"
  (umask 077 && head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$tmp/secrets/db_password" \
    && echo "e2e-stack-dummy-key" > "$tmp/secrets/inference_key")
  if [ -n "${OPENSPAN03_E2E_FAST_URL:-}" ]; then
    [ -r "${OPENSPAN03_E2E_INFERENCE_KEY_FILE:-}" ] \
      || { echo "x: OPENSPAN03_E2E_FAST_URL needs a readable OPENSPAN03_E2E_INFERENCE_KEY_FILE" >&2; exit 2; }
    (umask 077 && cp "$OPENSPAN03_E2E_INFERENCE_KEY_FILE" "$tmp/secrets/inference_key")
    fast_url="$OPENSPAN03_E2E_FAST_URL"
    if [ -n "${OPENSPAN03_E2E_DEEP_URL:-}" ]; then extra+="OPENSPAN03_DEEP_URL=$OPENSPAN03_E2E_DEEP_URL"$'\n'; fi
    if [ -n "${OPENSPAN03_E2E_PERCEPTION_URL:-}" ]; then extra+="OPENSPAN03_PERCEPTION_URL=$OPENSPAN03_E2E_PERCEPTION_URL"$'\n'; fi
    if [ -n "${OPENSPAN03_E2E_EMBED_URL:-}" ]; then extra+="OPENSPAN03_EMBED_URL=$OPENSPAN03_E2E_EMBED_URL"$'\n'; fi
  else
    fast_url="http://fast:8000"
    extra="OPENSPAN03_READOUT_ROUTE=openai-logprobs"$'\n'
  fi
  cat > "$tmp/stack.env" <<EOF
OPENSPAN03_HTTP_PORT=$OPENSPAN03_PORT_STACK
OPENSPAN03_DATA_DIR=$tmp/data
OPENSPAN03_SECRETS_DIR=$tmp/secrets
OPENSPAN03_UID=$OPENSPAN03_UID
OPENSPAN03_GID=$OPENSPAN03_GID
OPENSPAN03_IMAGE_PREFIX=$COMPOSE_PROJECT_NAME
OPENSPAN03_FAST_URL=$fast_url
${extra}OPENSPAN03_API_CPUS=$((cpus < 6 ? cpus : 6))
OPENSPAN03_DB_CPUS=$((cpus < 2 ? cpus : 2))
EOF
  local stack=(env OPENSPAN03_ENV_FILE="$tmp/stack.env" docker compose -f deploy/compose.yaml
    -p "$project" --env-file "$tmp/stack.env")
  stack_down() {
    docker rm --force "${project}-fast" >/dev/null 2>&1 || true
    "${stack[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || true
    rm -rf "$tmp" frontend/e2e/.media
  }
  trap stack_down EXIT
  "${stack[@]}" build --quiet
  "${stack[@]}" up --detach --wait || rc=$?
  if [ "$rc" = 0 ]; then
    deploy/smoke.sh "http://127.0.0.1:$OPENSPAN03_PORT_STACK" || rc=$?
  fi
  if [ "$rc" = 0 ]; then
    # The API must log JSON lines through the redacting filter: a secret sent in a query
    # string shows up as *** in the access log, and nowhere in clear.
    local secret
    secret="e2e-secret-$(head -c 12 /dev/urandom | od -An -tx1 | tr -d ' \n')"
    curl -sS -o /dev/null "http://127.0.0.1:$OPENSPAN03_PORT_STACK/api/v1/redaction-probe?token=$secret" || true
    sleep 1
    "${stack[@]}" logs --no-log-prefix api 2>&1 | python3 -c "$CHECK_LOGS" "$secret" || rc=$?
  fi
  local media=() review=()
  if [ "$rc" = 0 ]; then
    e2e_media || rc=$?
    mapfile -t media < <(e2e_media_env)
    # Real model servers answer: the README sample pictures (readme-shots.spec.ts) run only then.
    [ -z "${OPENSPAN03_E2E_FAST_URL:-}" ] || media+=(-e E2E_REAL_MODELS=1)
  fi
  if [ "$rc" = 0 ] && [ -z "${OPENSPAN03_E2E_FAST_URL:-}" ]; then
    docker run --detach --rm --name "${project}-fast" --network "${project}_default" --network-alias fast \
      --user "$OPENSPAN03_UID:$OPENSPAN03_GID" -v "$ROOT:/src:ro" -w /src/backend -e PYTHONDONTWRITEBYTECODE=1 \
      "${COMPOSE_PROJECT_NAME}-dev:latest" python -m tests.truth_server --host 0.0.0.0 --port 8000 >/dev/null || rc=$?
  fi
  if [ "$rc" = 0 ]; then
    "${DEV[@]}" --profile fe run --rm --no-deps fe sh -c \
      'corepack pnpm install --frozen-lockfile --reporter=append-only >/dev/null'
    code="$(cat "$tmp/data/app/setup-code")"
    pw_image="$(awk '$1 == "image:" && $2 ~ /playwright/ { print $2; exit }' deploy/compose.dev.yml)"
    if [ -n "${OPENSPAN03_REVIEW_DIR:-}" ]; then
      mkdir -p "$OPENSPAN03_REVIEW_DIR"
      review=(-v "$(cd "$OPENSPAN03_REVIEW_DIR" && pwd):/review" -e OPENSPAN03_REVIEW_DIR=/review)
    fi
    docker run --rm --network "${project}_default" --user "$OPENSPAN03_UID:$OPENSPAN03_GID" \
      --shm-size 1g -v "$ROOT:/src" -w /src/frontend \
      -e HOME=/tmp -e CI=1 -e E2E_BASE_URL=http://web:8080 -e OPENSPAN03_SETUP_CODE="$code" -e OPENSPAN03_SAMPLE_AT \
      "${media[@]}" ${review[@]+"${review[@]}"} \
      "$pw_image" ./node_modules/.bin/playwright test --project smoke "$@" || rc=$?
  fi
  [ "$rc" = 0 ] || "${stack[@]}" logs --tail 50 >&2 || true
  stack_down
  trap - EXIT
  return "$rc"
}

# The backup/restore proof (tools/openspan03-backup, deploy/backup-test/run.sh): the production
# stack on a throwaway data dir with the truth server as the fast endpoint, one real bench
# clip (OPENSPAN03_BACKUP_CLIP, default the first security clip of OPENSPAN03_BENCH_DIR) run to
# the end, backed up, destroyed and restored.
cmd_backup_test() {
  local clip="${OPENSPAN03_BACKUP_CLIP:-}" tmp project="${COMPOSE_PROJECT_NAME}-bk" rc=0 cpus
  if [ -z "$clip" ]; then
    clip="$(ls "${OPENSPAN03_BENCH_DIR:-./test-media}"/security/clips/*.mp4 2>/dev/null | head -n 1 || true)"
  fi
  [ -n "$clip" ] && [ -f "$clip" ] \
    || { echo "x: backup-test needs a real clip: set OPENSPAN03_BENCH_DIR (security/clips/*.mp4) or OPENSPAN03_BACKUP_CLIP" >&2; exit 2; }
  cpus="$(nproc)"
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/openspan03-backup.XXXXXX")"
  mkdir -p "$tmp/data/app" "$tmp/data/postgres" "$tmp/secrets"
  (umask 077 && head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$tmp/secrets/db_password" \
    && echo "e2e-stack-dummy-key" > "$tmp/secrets/inference_key")
  cat > "$tmp/stack.env" <<EOF
OPENSPAN03_HTTP_PORT=$OPENSPAN03_PORT_STACK
OPENSPAN03_DATA_DIR=$tmp/data
OPENSPAN03_SECRETS_DIR=$tmp/secrets
OPENSPAN03_UID=$OPENSPAN03_UID
OPENSPAN03_GID=$OPENSPAN03_GID
OPENSPAN03_IMAGE_PREFIX=$COMPOSE_PROJECT_NAME
OPENSPAN03_FAST_URL=http://fast:8000
OPENSPAN03_READOUT_ROUTE=openai-logprobs
OPENSPAN03_API_CPUS=$((cpus < 3 ? cpus : 3))
OPENSPAN03_DB_CPUS=$((cpus < 2 ? cpus : 2))
EOF
  chmod 600 "$tmp/stack.env"
  local stack=(env OPENSPAN03_ENV_FILE="$tmp/stack.env" docker compose -f deploy/compose.yaml
    -p "$project" --env-file "$tmp/stack.env")
  backup_down() {
    docker rm --force "${project}-fast" >/dev/null 2>&1 || true
    "${stack[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || true
    rm -rf "$tmp"
  }
  trap backup_down EXIT
  "${stack[@]}" build --quiet
  "${DEV[@]}" build --quiet dev >/dev/null
  "${stack[@]}" up --detach --no-start >/dev/null
  docker run --detach --rm --name "${project}-fast" --network "${project}_default" --network-alias fast \
    --user "$OPENSPAN03_UID:$OPENSPAN03_GID" -v "$ROOT:/src:ro" -w /src/backend -e PYTHONDONTWRITEBYTECODE=1 \
    "${COMPOSE_PROJECT_NAME}-dev:latest" python -m tests.truth_server --host 0.0.0.0 --port 8000 >/dev/null || rc=$?
  [ "$rc" != 0 ] || "${stack[@]}" up --detach --wait || rc=$?
  [ "$rc" != 0 ] || deploy/backup-test/run.sh "$tmp/stack.env" "$project" "$OPENSPAN03_PORT_STACK" "$clip" || rc=$?
  [ "$rc" = 0 ] || "${stack[@]}" logs --tail 40 >&2 || true
  backup_down
  trap - EXIT
  return "$rc"
}

# `tools/deploy --local` on a sandbox stack with a real migration (deploy/deploy-test/run.sh):
# the backup before a migration, the refusal when it fails, --no-backup, the archives kept.
# Own compose project and image prefix; builds the production images.
cmd_deploy_test() {
  local tmp rc=0
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/openspan03-deploy.XXXXXX")"
  deploy/deploy-test/run.sh "$tmp" "${COMPOSE_PROJECT_NAME}-dp" "$OPENSPAN03_PORT_STACK" || rc=$?
  docker run --rm -v "$tmp:/w" busybox:latest rm -rf /w/data /w/base /w/secrets >/dev/null 2>&1 || true
  rm -rf "$tmp"
  return "$rc"
}

# Fault injection on the production images (tests/fault, deploy/fault-test): the stack of
# deploy/compose.yaml plus a fake inference node behind fault proxies, a real clip looped as
# a live RTSP camera, a size-limited data volume and a webhook receiver, all in one throwaway
# compose project. The scenarios (1 fast endpoint, 2 deep, 3 embed and perception, 4 camera,
# 5 database, 6 full disk, 7 API kill, 8 webhook receiver) apply a fault mid-run, remove it and
# assert the behaviour and the recovery. Not part of `./x gate` (the full run takes about an
# hour). `./x fault-test 4 6` runs scenarios 4 and 6 only; `./x fault-test --smoke` runs the
# few-minute subset (the stack check, a 60 s camera cut, the 30 s database freeze; about 4.5 minutes,
# stable in 5 of 5 runs, so `./x gate` runs it).
# FAULT_LONG=1 uses the original long durations (see backend/tests/fault/support.py `span`),
# FAULT_SCALE=0.5 halves whichever are used, FAULT_K=<expr> selects tests (pytest -k).
# At the end one table is printed and written as JSON to $OPENSPAN03_FAULT_JSON (default
# fault-results.json in the repo directory). OPENSPAN03_BENCH_DIR (real clips) is
# required; OPENSPAN03_FAULT_CLIP (camera) and OPENSPAN03_FAULT_UPLOAD_CLIP (batch) are paths
# under it (defaults security/clips/sec000.mp4 and sec001.mp4).
cmd_fault_test() {
  if [ "${1:-}" = "--smoke" ]; then
    shift
    set -- 0 4 5
    export FAULT_CASES="${FAULT_CASES:-cut_60s,pause_30s}"
  fi
  local bench="${OPENSPAN03_BENCH_DIR:-}" tmp project="${COMPOSE_PROJECT_NAME}-fault" rc=0
  [ -d "$bench/security/clips" ] \
    || { echo "x: fault-test needs real clips: set OPENSPAN03_BENCH_DIR (security/clips/*.mp4)" >&2; exit 2; }
  local cam="${OPENSPAN03_FAULT_CLIP:-security/clips/sec000.mp4}" up="${OPENSPAN03_FAULT_UPLOAD_CLIP:-security/clips/sec001.mp4}"
  [ -f "$bench/$cam" ] && [ -f "$bench/$up" ] || { echo "x: fault-test: clip not found under $bench" >&2; exit 2; }
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/openspan03-fault.XXXXXX")"
  mkdir -p "$tmp/data/postgres" "$tmp/data/app" "$tmp/secrets" "$tmp/results"
  (umask 077 && head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$tmp/secrets/db_password" \
    && printf 'test-key' > "$tmp/secrets/inference_key")
  cat > "$tmp/stack.env" <<ENV
OPENSPAN03_HTTP_PORT=$OPENSPAN03_PORT_STACK
OPENSPAN03_DATA_DIR=$tmp/data
OPENSPAN03_SECRETS_DIR=$tmp/secrets
OPENSPAN03_UID=$OPENSPAN03_UID
OPENSPAN03_GID=$OPENSPAN03_GID
OPENSPAN03_IMAGE_PREFIX=$COMPOSE_PROJECT_NAME
OPENSPAN03_FAST_URL=http://rig:8101
OPENSPAN03_API_CPUS=3
OPENSPAN03_DB_CPUS=1.5
OPENSPAN03_FAULT_SRC=$ROOT
OPENSPAN03_BENCH_DIR=$bench
OPENSPAN03_FAULT_CLIP=$cam
OPENSPAN03_FAULT_DATA_SIZE=${OPENSPAN03_FAULT_DATA_SIZE:-160m}
ENV
  chmod 600 "$tmp/stack.env"
  local stack=(env OPENSPAN03_ENV_FILE="$tmp/stack.env" docker compose -f deploy/compose.yaml
    -f deploy/fault-test/compose.yml -p "$project" --env-file "$tmp/stack.env")
  fault_down() {
    docker rm --force "${project}-runner" >/dev/null 2>&1 || true
    "${stack[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || true
    rm -rf "$tmp"
  }
  trap fault_down EXIT
  "${stack[@]}" build --quiet
  "${DEV[@]}" build --quiet dev >/dev/null
  "${stack[@]}" up --detach --wait || rc=$?
  if [ "$rc" = 0 ]; then
    local sock_gid started
    sock_gid="$(stat -c %g /var/run/docker.sock)"
    started="$(date +%s)"
    # The runner has the Docker socket to stop, pause and kill this project's containers by
    # name; $tmp is mounted at the same path so the tests and the host agree on files.
    docker run --rm --name "${project}-runner" --network "${project}_default" --cpus 1 \
      --user "$OPENSPAN03_UID:$OPENSPAN03_GID" --group-add "$sock_gid" \
      -v /var/run/docker.sock:/var/run/docker.sock -v "$ROOT:/src:ro" -v "$tmp:$tmp" -v "$bench:/bench:ro" \
      -w /src/backend -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 \
      -e FAULT_PROJECT="$project" -e FAULT_BASE=http://web:8080 -e FAULT_RIG=http://rig:9100 \
      -e FAULT_NODE=http://node:9001 -e FAULT_TMP="$tmp" -e FAULT_RESULTS="$tmp/results/results.jsonl" \
      -e FAULT_SCENARIOS="$*" -e FAULT_CASES="${FAULT_CASES:-}" -e FAULT_UPLOAD_CLIP="/bench/$up" \
      -e FAULT_LONG="${FAULT_LONG:-}" -e FAULT_SCALE="${FAULT_SCALE:-1}" \
      "${COMPOSE_PROJECT_NAME}-dev:latest" pytest -p no:cacheprovider tests/fault -v -ra ${FAULT_K:+-k "$FAULT_K"} ${FAULT_PYTEST_ARGS:-} || rc=$?
    took=$(($(date +%s) - started))
    echo "fault-test: pytest took $took s"
    if [ -f deploy/fault-test/host-checks.sh ] && { [ $# -eq 0 ] || [[ " $* " == *" 6 "* ]]; }; then
      deploy/fault-test/host-checks.sh "$tmp/stack.env" "$project" "$tmp/results/results.jsonl" || rc=$?
    fi
    [ ! -f "$tmp/results/results.jsonl" ] || python3 deploy/fault-test/report.py "$tmp/results/results.jsonl" \
      --timings "$tmp/results/timings.json" --wall "$took" --json "${OPENSPAN03_FAULT_JSON:-$ROOT/fault-results.json}" \
      ${FAULT_LONG:+--long} ${FAULT_VERBOSE:+--verbose}
  fi
  [ "$rc" = 0 ] || "${stack[@]}" logs --tail 40 api >&2 || true
  fault_down
  trap - EXIT
  return "$rc"
}

# The perception service (perception/) has its own image: CPU PyTorch plus the dev tools.
# Tests run without network access and without real weights.
perception_run() {
  local image="${COMPOSE_PROJECT_NAME}-perception-dev:latest"
  docker build --quiet --target dev -f perception/Dockerfile -t "$image" perception >/dev/null
  docker run --rm --network none --user "$OPENSPAN03_UID:$OPENSPAN03_GID" -v "$ROOT/perception:/src" -w /src \
    -e HOME=/tmp -e RUFF_CACHE_DIR=/tmp/ruff-cache -e MYPY_CACHE_DIR=/tmp/mypy-cache "$image" "$@"
}

cmd_perception() {
  [ -f perception/pyproject.toml ] || not_available perception "no perception/pyproject.toml yet"
  local step="${1:-all}"
  [ $# -gt 0 ] && shift
  case "$step" in
    lint) perception_run sh -c 'ruff check . && ruff format --check .' ;;
    fmt) perception_run sh -c 'ruff format . && ruff check --fix .' ;;
    typecheck) perception_run mypy ;;
    test) perception_run pytest -p no:cacheprovider "$@" ;;
    all)
      perception_run sh -c 'echo "--> ruff" && ruff check . && ruff format --check . \
        && echo "--> mypy --strict" && mypy \
        && echo "--> pytest" && pytest -p no:cacheprovider -q' ;;
    *) echo "usage: ./x perception [lint|fmt|typecheck|test|all]" >&2; exit 2 ;;
  esac
}

# The MCP server (clients/mcp) and the examples (examples/). Its tools image is the dev image
# plus the package's locked dependencies and curl (clients/mcp/Dockerfile); the package source
# is mounted and put on PYTHONPATH, the backend source is not (the client must not import it).
MCP=(docker compose -f deploy/compose.dev.yml -f deploy/compose.test.yml --profile mcp)
MCP_SERVICES=(e2e-api e2e-fast e2e-db rtsp rtsp-feed mcp)

# ruff on the package; the examples only need to parse and have no unused names or undefined ones.
MCP_LINT='ruff check . && ruff format --check . && ruff check --isolated --select F,E9 /src/examples'

mcp_build() {
  "${DEV[@]}" build --quiet dev >/dev/null
  "${MCP[@]}" build --quiet mcp >/dev/null
}

mcp_run() { "${MCP[@]}" run --rm --no-deps ${REAL[@]+"${REAL[@]}"} "$@"; }

mcp_down() { "${MCP[@]}" rm --stop --force --volumes "${MCP_SERVICES[@]}" >/dev/null 2>&1 || true; }

# A real backend (the e2e services: Postgres, the API, the truth server as the fast model) and
# a real RTSP feed looping a real clip; the tests are the client.
mcp_int() {
  local rc=0 code
  mcp_build
  mcp_down
  trap mcp_down EXIT
  "${MCP[@]}" up --detach --wait e2e-db
  "${MCP[@]}" run --rm --no-deps e2e-api alembic upgrade head
  "${MCP[@]}" up --detach --wait e2e-api
  "${MCP[@]}" up --detach rtsp rtsp-feed
  code="$("${MCP[@]}" exec -T e2e-api cat /tmp/openspan03-data/setup-code)"
  mcp_run -e OPENSPAN03_TEST_API=http://e2e-api:8000 -e OPENSPAN03_SETUP_CODE="$code" -e OPENSPAN03_TEST_RTSP=rtsp:8554 \
    -e OPENSPAN03_TEST_OUT=/src/clients/mcp/.out mcp pytest -p no:cacheprovider tests/integration "$@" || rc=$?
  [ "$rc" = 0 ] || "${MCP[@]}" logs --tail 40 e2e-api >&2 || true
  mcp_down
  trap - EXIT
  return "$rc"
}

# `pipx install ./clients/mcp` and `uvx --from ./clients/mcp openspan03-mcp` in a clean Python
# image that has only the source of the package, then a real MCP handshake over stdio.
MCP_INSTALL_PROBE='import json, subprocess, sys
proc = subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                        env={"PATH": "/tmp/tools/bin:/tmp/.local/bin:/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp",
                             "OPENSPAN03_API_TOKEN": "osp_install_probe_token", "OPENSPAN03_MCP_READ_ONLY": "1"})
def send(message):
    proc.stdin.write(json.dumps(message) + "\n")
    proc.stdin.flush()
def reply(message_id):
    while True:
        message = json.loads(proc.stdout.readline())
        if message.get("id") == message_id:
            return message
send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18",
     "capabilities": {}, "clientInfo": {"name": "install-check", "version": "0"}}})
reply(1)
send({"jsonrpc": "2.0", "method": "notifications/initialized"})
send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
names = sorted(t["name"] for t in reply(2)["result"]["tools"])
proc.stdin.close()
proc.wait(timeout=20)
assert "get_answers" in names and "add_stream" not in names, names
print("handshake ok: %d read-only tools (%s ...)" % (len(names), ", ".join(names[:3])))'

mcp_install() {
  local image="${MCP_INSTALL_IMAGE:-python:3.12-slim-bookworm}"
  echo "--> clean container ($image): pipx install ./clients/mcp, uvx --from ./clients/mcp"
  docker run --rm --network host --user "$OPENSPAN03_UID:$OPENSPAN03_GID" -e HOME=/tmp -e PIP_ROOT_USER_ACTION=ignore \
    -e PIPX_HOME=/tmp/pipx -e PIPX_BIN_DIR=/tmp/.local/bin -e UV_CACHE_DIR=/tmp/uv-cache \
    -v "$ROOT/clients/mcp:/pkg:ro" -w /tmp "$image" sh -c '
      set -e
      python -m venv /tmp/tools && /tmp/tools/bin/pip install -q pipx uv
      export PATH=/tmp/tools/bin:/tmp/.local/bin:$PATH
      cp -r /pkg /tmp/pkg-src
      pipx install -q /tmp/pkg-src
      openspan03-mcp --version
      python - openspan03-mcp <<PY
'"$MCP_INSTALL_PROBE"'
PY
      uvx --quiet --from /tmp/pkg-src openspan03-mcp --version
      python - uvx --quiet --from /tmp/pkg-src openspan03-mcp <<PY
'"$MCP_INSTALL_PROBE"'
PY'
}

cmd_mcp() {
  [ -f clients/mcp/pyproject.toml ] || not_available mcp "no clients/mcp yet"
  local step="${1:-all}"
  [ $# -gt 0 ] && shift
  case "$step" in
    lint) mcp_build; mcp_run mcp sh -c "$MCP_LINT" ;;
    fmt) mcp_build; mcp_run mcp sh -c 'ruff format . && ruff check --fix .' ;;
    typecheck) mcp_build; mcp_run mcp mypy ;;
    test) mcp_build; mcp_run mcp pytest -p no:cacheprovider "$@" ;;
    int) mcp_int "$@" ;;
    install) mcp_install ;;
    all)
      mcp_build
      echo "--> ruff"; mcp_run mcp sh -c "$MCP_LINT"
      echo "--> mypy --strict"; mcp_run mcp mypy
      echo "--> pytest (unit)"; mcp_run mcp pytest -p no:cacheprovider -q
      echo "--> integration and examples (real backend, real clip)"; mcp_int -q
      mcp_install ;;
    *) echo "usage: ./x mcp [lint|fmt|typecheck|test|int|install|all]" >&2; exit 2 ;;
  esac
}

# The Python tools of tools/ and their tests. The Python is stdlib-only, so the unit tests run
# on a plain Python image of the oldest supported version (3.11), offline and read-only.
NODE_PYTHON_IMAGE=python:3.11.18-slim-trixie
TOOLS_PY=(tools/tests)

# Format the tools' Python files with their own ruff settings (./x fmt covers only backend/).
cmd_tools_fmt() {
  dev sh -c 'cd /src && ruff format --config tools/ruff.toml "$@" \
    && ruff check --fix --config tools/ruff.toml "$@"' sh "${TOOLS_PY[@]}"
}

cmd_tools_test() {
  echo "--> ruff, mypy --strict (Python 3.11 target)"
  dev sh -c 'cd /src && ruff check --config tools/ruff.toml "$@" \
    && ruff format --check --config tools/ruff.toml "$@" \
    && mypy --strict --python-version 3.11 --no-incremental tools/tests/*.py' sh "${TOOLS_PY[@]}"
  echo "--> unit tests (Python 3.11, no network)"
  docker run --rm --network none --user "$OPENSPAN03_UID:$OPENSPAN03_GID" -e HOME=/tmp \
    -e PYTHONDONTWRITEBYTECODE=1 -v "$ROOT:/src:ro" -w /src "$NODE_PYTHON_IMAGE" \
    sh -c 'python -m unittest discover -s tools/tests "$@"' sh "$@"
}

# Reads `docker compose logs api` on stdin; argv[1] is the secret sent in a query string.
CHECK_LOGS='import json, sys
secret, lines = sys.argv[1], sys.stdin.read().splitlines()
entries = [json.loads(line) for line in lines if line.startswith("{")]
probe = [e for e in entries if e.get("logger") == "uvicorn.access" and "redaction-probe" in e["msg"]]
started = [e for e in entries if e.get("logger") == "uvicorn.error" and "Started server" in e["msg"]]
leaks = [line for line in lines if secret in line]
ok = bool(probe) and bool(started) and not leaks and all("token=***" in e["msg"] for e in probe)
print("logs: %d JSON lines, access line %s, secret in clear %d time(s): %s"
      % (len(entries), probe[0]["msg"] if probe else "missing", len(leaks), "ok" if ok else "FAIL"))
sys.exit(0 if ok else 1)'

cmd_check_private() { tools/check-private; }

# Every `uses:` in the workflows and local actions is pinned to a 40-character commit SHA.
cmd_actions_pinned() {
  ! grep -nE 'uses: [^ ]+@' .github/workflows/*.yml .github/actions/*/action.yml \
    | grep -vE '@[0-9a-f]{40}( |$)'
}

# The all-in-one image from this checkout's API and web images; `test` proves it on a throwaway
# volume with Docker's default stop timeout (the database must log its clean shutdown last).
cmd_aio() {
  local api="$COMPOSE_PROJECT_NAME-api:latest" web="$COMPOSE_PROJECT_NAME-web:latest"
  docker build --quiet -f backend/Dockerfile -t "$api" . >/dev/null
  docker build --quiet -f frontend/Dockerfile -t "$web" . >/dev/null
  docker build --quiet -f deploy/aio.Dockerfile --build-arg API_IMAGE="$api" --build-arg WEB_IMAGE="$web" \
    -t openspan03-aio:latest . >/dev/null
  echo "x: built openspan03-aio:latest"
  [ "${1:-}" = test ] || return 0
  local name="$COMPOSE_PROJECT_NAME-aio" port=$((OPENSPAN03_PORT_BASE + 4)) rc=0 i
  aio_wait() {
    for i in $(seq 90); do
      [ "$(docker inspect -f '{{.State.Health.Status}}' "$name" 2>/dev/null)" = healthy ] && return 0
      sleep 2
    done
    docker logs --tail 50 "$name" >&2; return 1
  }
  docker rm -fv "$name" >/dev/null 2>&1 || :
  docker volume rm "$name" >/dev/null 2>&1 || :
  docker run -d --name "$name" -p "127.0.0.1:$port:8080" -v "$name:/data" openspan03-aio:latest >/dev/null
  { aio_wait && deploy/smoke.sh "http://127.0.0.1:$port" \
    && docker exec "$name" test -s /data/app/setup-code \
    && docker restart "$name" >/dev/null && aio_wait && deploy/smoke.sh "http://127.0.0.1:$port" \
    && docker stop "$name" >/dev/null \
    && [ "$(docker inspect -f '{{.State.ExitCode}}' "$name")" = 0 ] \
    && docker logs "$name" 2>&1 | tail -n 1 | grep 'database system is shut down' >/dev/null; } || rc=1
  # -v: the postgres base image declares a VOLUME this image does not use.
  docker rm -fv "$name" >/dev/null 2>&1 || :
  # A power loss leaves PostgreSQL's lock files with a PID that another process may have at the next
  # start: PID 1 here, which with --init is neither PostgreSQL nor its parent.
  docker run -d --init --name "$name" -p "127.0.0.1:$port:8080" -v "$name:/data" openspan03-aio:latest >/dev/null
  { aio_wait && docker exec "$name" sh -c \
      'echo 1 > /data/postgres/pgdata/postmaster.pid && echo 1 > /var/run/postgresql/.s.PGSQL.5432.lock' \
    && docker kill "$name" >/dev/null && docker start "$name" >/dev/null && aio_wait; } \
    || { echo "x: aio test: no start after a power loss" >&2; rc=1; }
  # A second container on the same /data must refuse and leave the first one alone.
  { { timeout 60 docker run --rm --name "$name-2" -v "$name:/data" openspan03-aio:latest 2>&1 || :; } \
      | grep 'in use by another container' >/dev/null \
    && deploy/smoke.sh "http://127.0.0.1:$port" >/dev/null; } \
    || { echo "x: aio test: a second container opened the same /data" >&2; rc=1; }
  docker rm -fv "$name" "$name-2" >/dev/null 2>&1 || :
  docker volume rm "$name" >/dev/null 2>&1 || :
  [ "$rc" = 0 ] && echo "x: aio test passed" || echo "x: aio test FAILED" >&2
  return "$rc"
}

# The FFmpeg inside the dev and API images: LGPL, no GPL flag (CI runs the same script).
# The API image gets the tag the production compose file gives it, so the e2e-stack step reuses it.
cmd_ffmpeg_check() {
  "${DEV[@]}" build --quiet dev >/dev/null
  docker build --quiet -f backend/Dockerfile -t "$COMPOSE_PROJECT_NAME-api:latest" . >/dev/null
  deploy/ffmpeg/check-image.sh "$COMPOSE_PROJECT_NAME-dev:latest" "$COMPOSE_PROJECT_NAME-api:latest"
}

# Links and anchors, commands shown in code blocks, and docs/settings.md against the settings
# classes (needs the backend's dependencies, so it runs in the dev container). The quick start's
# own commands are run by tools/quickstart-check (`docker compose config` on the host).
cmd_docs() {
  if ! command -v docker >/dev/null 2>&1; then
    docs_without_docker "$@"
    return
  fi
  dev python /src/tools/check-docs --settings "$@"
  tools/quickstart-check
}

# A host without Docker (a Raspberry Pi, a laptop): `openspan03.config` imports only pydantic and
# pydantic-settings, so the settings table is checked in a small venv of those two packages
# (the versions of backend/uv.lock, kept in the user cache). The quick start's commands need
# `docker compose config` and are not checked here: say so, never pass silently.
docs_without_docker() {
  local venv="${XDG_CACHE_HOME:-$HOME/.cache}/openspan03-docs-venv" want have
  want="$(python3 - <<'PY'
import tomllib
packages = tomllib.load(open("backend/uv.lock", "rb"))["package"]
print(" ".join(f"{p['name']}=={p['version']}" for p in packages if p["name"] in ("pydantic", "pydantic-settings")))
PY
)"
  have="$(cat "$venv/.openspan03-versions" 2>/dev/null || true)"
  if [ "$have" != "$want" ]; then
    echo "x docs: no Docker here; making a venv of $want in $venv"
    rm -rf "$venv"
    python3 -m venv "$venv"
    # shellcheck disable=SC2086 # one word per package
    "$venv/bin/pip" install -q $want
    printf '%s' "$want" > "$venv/.openspan03-versions"
  fi
  PYTHONPATH=backend/src "$venv/bin/python" tools/check-docs --settings "$@"
  echo "x docs: quickstart-check skipped (it needs docker compose config); run ./x docs where Docker is"
}

# Dependency audit and licence checks; they query PyPI, OSV and the npm registry, so
# their result can change from day to day without a code change.
AUDIT_PY='set -e
uv export --locked --no-dev --extra webcams --no-emit-project --format requirements-txt -o /tmp/req.txt -q
echo "--> pip-audit (runtime dependencies)"
uvx --quiet pip-audit==2.10.1 --strict --disable-pip --require-hashes -r /tmp/req.txt
echo "--> licences (Python runtime dependencies)"
UV_PROJECT_ENVIRONMENT=/tmp/rt uv sync --locked --no-dev --extra webcams --no-install-project -q
uvx --quiet pip-licenses==6.0.1 --python /tmp/rt/bin/python --format json > /tmp/licences.json
python - /tmp/licences.json <<EOF
import json, re, sys
packages = json.load(open(sys.argv[1], encoding="utf-8"))
bad = [p for p in packages
       if re.search(r"\bA?GPL|General Public License", p["License"])
       and not re.search(r"LGPL|Lesser", p["License"])]
for p in bad:
    print("  %s %s: %s" % (p["Name"], p["Version"], p["License"]))
print("  %d packages, %d under GPL/AGPL" % (len(packages), len(bad)))
sys.exit(1 if bad else 0)
EOF'

AUDIT_JS='set -e
corepack pnpm install --frozen-lockfile --reporter=append-only >/dev/null
echo "--> pnpm audit (high and critical)"
corepack pnpm audit --audit-level high
echo "--> licences (npm runtime dependencies)"
corepack pnpm licenses list --prod --json > /tmp/licences.json
node -e "
const all = JSON.parse(require(\"fs\").readFileSync(\"/tmp/licences.json\", \"utf8\"));
const bad = Object.entries(all).filter(([l]) => /\\bA?GPL|General Public/.test(l) && !/LGPL|Lesser/.test(l));
for (const [l, pkgs] of bad) for (const p of pkgs) console.log(\"  \" + p.name + \": \" + l);
const count = Object.values(all).reduce((n, pkgs) => n + pkgs.length, 0);
console.log(\"  \" + count + \" packages, \" + bad.length + \" licence(s) of the GPL/AGPL family\");
process.exit(bad.length ? 1 : 0);
"'

cmd_audit() {
  dev sh -c "$AUDIT_PY"
  "${DEV[@]}" --profile fe run --rm --no-deps fe sh -c "$AUDIT_JS"
}

cmd_openapi() {
  [ -f backend/src/openspan03/api/app.py ] || not_available openapi "no backend/src/openspan03/api/app.py yet"
  [ -f backend/scripts/export_openapi.py ] || not_available openapi "no backend/scripts/export_openapi.py yet"
  dev python scripts/export_openapi.py "$@"
  # Hook for the frontend: regenerate (or, with --check, verify) the TypeScript API types
  # when frontend/package.json defines "gen:api" (and "gen:api:check").
  if [ -f frontend/package.json ]; then
    local script=gen:api
    case " $* " in *" --check "*) script=gen:api:check ;; esac
    if grep -q "\"$script\"" frontend/package.json; then cmd_fe "$script"; fi
  fi
}

cmd_up() {
  [ -f backend/src/openspan03/api/app.py ] || not_available up "no backend/src/openspan03/api/app.py yet"
  "${DEV[@]}" --profile app build --quiet app >/dev/null
  "${DEV[@]}" --profile app up --detach --wait devdb
  "${DEV[@]}" --profile app run --rm --no-deps app alembic upgrade head
  "${DEV[@]}" --profile app up --detach --wait app
  echo "API on port $OPENSPAN03_PORT_API, Postgres on $OPENSPAN03_PORT_DB (project $COMPOSE_PROJECT_NAME)"
  if "${DEV[@]}" --profile app exec app test -f /tmp/openspan03-data/setup-code; then
    echo "First-run setup code: $("${DEV[@]}" --profile app exec app cat /tmp/openspan03-data/setup-code)"
  fi
}

cmd_down() {
  "${TEST[@]}" --profile app --profile fe --profile e2e --profile tools down --remove-orphans "$@"
}

cmd_logs() { "${DEV[@]}" --profile app logs "$@"; }

cmd_bench() {
  [ -f bench/spanbench/runner.py ] || not_available bench "no bench/spanbench/runner.py yet"
  dev env PYTHONPATH=/src/bench python -m spanbench.runner "$@"
}

cmd_lock() {
  "${DEV[@]}" --profile tools build --quiet lock >/dev/null
  "${DEV[@]}" --profile tools run --rm --no-deps lock uv lock "$@"
  "${DEV[@]}" --profile tools run --rm --no-deps lock uv lock --directory /src/clients/mcp "$@"
}

cmd_gate() {
  local step
  echo "==> gate: check-private"
  cmd_check_private
  echo "==> gate: actions-pinned"
  cmd_actions_pinned
  echo "==> gate: docs (links, commands, settings, quick start)"
  cmd_docs
  for step in lint typecheck; do
    echo "==> gate: $step"
    "cmd_$step"
  done
  if [ -x deploy/ffmpeg/check-image.sh ]; then
    echo "==> gate: ffmpeg-check (FFmpeg licence of the dev and API images)"
    cmd_ffmpeg_check
  fi
  # Steps whose code does not exist yet are skipped, not failed.
  if [ -d backend/tests/integration ]; then
    echo "==> gate: test + test-int, with coverage"
  else
    echo "==> gate: test, with coverage"
  fi
  cmd_cov
  echo "==> gate: loop (event-loop timing tests, no coverage)"
  cmd_loop
  if [ -f perception/pyproject.toml ]; then
    echo "==> gate: perception (lint, typecheck, test)"
    cmd_perception all
  fi
  if [ -x tools/perception-check ]; then
    echo "==> gate: perception-check (the add-on started as docs/perception.md says)"
    tools/perception-check
  fi
  if [ -f clients/mcp/pyproject.toml ]; then
    echo "==> gate: mcp (openspan03-mcp: lint, typecheck, unit, integration and examples, clean install)"
    cmd_mcp all
  fi
  if [ -d tools/tests ]; then
    echo "==> gate: tools-test"
    cmd_tools_test
  fi
  if [ -f backend/scripts/export_openapi.py ]; then
    echo "==> gate: openapi --check"
    cmd_openapi --check
  fi
  if [ -f frontend/package.json ]; then
    for step in lint typecheck test build storybook; do
      echo "==> gate: fe $step"
      cmd_fe "$step"
    done
  fi
  if [ -d frontend/e2e ]; then
    echo "==> gate: e2e"
    cmd_e2e
  fi
  if [ -f deploy/compose.yaml ]; then
    echo "==> gate: e2e-stack (production images)"
    cmd_e2e_stack
  fi
  if [ -f deploy/backup-test/run.sh ]; then
    if [ -n "${OPENSPAN03_BACKUP_CLIP:-}" ] || ls "${OPENSPAN03_BENCH_DIR:-./test-media}"/security/clips/*.mp4 >/dev/null 2>&1; then
      echo "==> gate: backup-test (backup, destroy, restore on a real clip)"
      cmd_backup_test
    else
      echo "==> gate: backup-test skipped (no real clip: set OPENSPAN03_BENCH_DIR or OPENSPAN03_BACKUP_CLIP)"
    fi
  fi
  if [ -f deploy/deploy-test/run.sh ]; then
    echo "==> gate: deploy-test (tools/deploy --local: backup before a migration)"
    cmd_deploy_test
  fi
  echo "==> gate: aio test (the all-in-one image: smoke, restart, clean stop)"
  cmd_aio test
  if [ -f deploy/fault-test/compose.yml ]; then
    if ls "${OPENSPAN03_BENCH_DIR:-./test-media}"/security/clips/*.mp4 >/dev/null 2>&1; then
      echo "==> gate: fault-smoke (a 60 s camera cut and a 30 s database freeze on the production images)"
      cmd_fault_test --smoke
    else
      echo "==> gate: fault-smoke skipped (no real clip: set OPENSPAN03_BENCH_DIR)"
    fi
  fi
  echo "==> gate: green"
}

main() {
  local cmd="${1:-help}"
  [ $# -gt 0 ] && shift
  case "$cmd" in
    help | -h | --help) usage ;;
    fmt | lint | typecheck | test | cov | loop | gate | down | logs | lock) "cmd_$cmd" "$@" ;;
    test-int) cmd_test_int "$@" ;;
    test-live) cmd_test_live "$@" ;;
    test-net) cmd_test_net "$@" ;;
    perception) cmd_perception "$@" ;;
    perception-check) tools/perception-check ;;
    tools-test) cmd_tools_test "$@" ;;
    tools-fmt) cmd_tools_fmt ;;
    mcp) cmd_mcp "$@" ;;
    fe) cmd_fe "$@" ;;
    e2e) cmd_e2e "$@" ;;
    e2e-stack) cmd_e2e_stack "$@" ;;
    backup-test) cmd_backup_test ;;
    deploy-test) cmd_deploy_test ;;
    fault-test) cmd_fault_test "$@" ;;
    check-private) cmd_check_private ;;
    ffmpeg-check) cmd_ffmpeg_check ;;
    aio) cmd_aio "$@" ;;
    actions-pinned) cmd_actions_pinned ;;
    docs) cmd_docs "$@" ;;
    audit) cmd_audit ;;
    openapi) cmd_openapi "$@" ;;
    up) cmd_up "$@" ;;
    bench) cmd_bench "$@" ;;
    *) echo "x: unknown command '$cmd'" >&2; usage >&2; exit 2 ;;
  esac
}

main "$@"
