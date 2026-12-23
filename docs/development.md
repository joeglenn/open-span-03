# Development notes

Build, test and licence notes that an operator does not need. Setting up a checkout, the
`./x` commands and the gate are in [CONTRIBUTING.md](../CONTRIBUTING.md).

## CI

`.github/workflows/ci.yml` runs on every push, as six jobs in parallel (secret scan, backend, static checks and frontend, two end-to-end runs, audit) and a final job `ci-ok` that fails unless all six succeeded (require that one status), cancelling superseded runs
of the same branch. Every check is an `./x` target (or a script), so the local gate and CI run the
same commands where they overlap:

| Step | Command |
|---|---|
| no private addresses, tailnet names or foreign service names | `./x check-private` |
| actions pinned to commit SHAs (a tag after each SHA, as a comment) | `./x actions-pinned` (a grep over `.github`) |
| secret scan | gitleaks over the full history (`.gitleaks.toml` allows nine reviewed test values, each by exact file and exact value) |
| Docker builds of the dev, API and web images | buildx with the Actions cache (uv, pnpm, apt layers) |
| ruff lint and format check; mypy strict | `./x lint`, `./x typecheck` |
| unit, contract and integration tests (pgvector) with coverage gates | `./x cov` |
| event-loop timing tests | `./x loop` |
| FFmpeg licence of the dev and API images | `deploy/ffmpeg/check-image.sh` (`./x ffmpeg-check` locally) |
| documentation checks | `./x docs` |
| MCP server: lint, types, unit tests, clean install (the integration tests need real clips: gate only) | `./x mcp lint`, `typecheck`, `test`, `install` |
| OpenAPI drift | `./x openapi --check` |
| eslint, tsc, vitest, build, Storybook | `./x fe lint`, `typecheck`, `test`, `build`, `storybook` |
| Playwright against the dev stack | `./x e2e` |
| Playwright and the smoke test against the production images behind Caddy | `./x e2e-stack` |
| pip-audit, pnpm audit (high and critical), no GPL/AGPL runtime dependencies | `./x audit` |

`./x gate` runs everything above except the secret scan and the audit: they need the network (the scan's image and the full
history, the audit's advisories, which change from day to day) and the gate works offline; run
`./x audit` before a release. The gate also runs what CI leaves out because it needs real clips,
model servers or a deploy host: `./x perception all`, `tools/perception-check`, `./x backup-test`,
`./x deploy-test`, `./x aio test`, `./x fault-test --smoke` and the MCP integration tests (`./x mcp int`). No CI step needs a GPU or the inference node.

`tools/check-private` checks every tracked file for IPv4 addresses in the RFC 1918
private ranges and the RFC 6598 shared range, tailnet host names, and the names of a
few unrelated self-hosted LLM tools. Documentation examples use the RFC 5737 ranges.

## Licences

See [licences](licenses.md) and [NOTICE](../NOTICE).

### FFmpeg

The API image and the dev/test image carry Open-Span-03's own FFmpeg (version in
`deploy/ffmpeg/VERSION`): a minimal LGPL-2.1-or-later build from the release tarball,
made by `deploy/ffmpeg/build.sh` in the `ffmpeg` stage of `backend/Dockerfile` and
`deploy/dev.Dockerfile` (the stage is identical in both, so they share its layers).
The stage depends only on the Python base image and `deploy/ffmpeg/`, so it is rebuilt
only when one of those changes; CI caches it in its own scope.

| | |
|---|---|
| Check an image | `deploy/ffmpeg/check-image.sh <image>`: LGPL, TLS through GnuTLS, no GPL/version-3/non-free/OpenSSL/GMP flag, no Debian `ffmpeg` or `libav*` package, licence files present |
| Check the components | `backend/tests/integration/test_ffmpeg_build.py` (part of `./x test-int` and `./x gate`), including HTTPS against a local self-signed server |
| Update FFmpeg | [licences: updating FFmpeg](licenses.md#updating-ffmpeg) |
| Add a codec or format | add it to the configure line in `build.sh` and to the test; LGPL parts only |

Measured in December 2026 (build host: 20 threads; CI: GitHub's ubuntu-24.04 runner):

| | Before (Debian `ffmpeg`) | After (own build) |
|---|---|---|
| API image (`docker images`) | 1.27 GB | 685 MB |
| Dev image | 1.41 GB | 824 MB |
| FFmpeg in the API image | 457 MB (apt layer) | 32 MB (`ffmpeg`, `ffprobe` 22.6 MB; GnuTLS, its libraries and libdav1d 9 MB) |
| `ffmpeg` stage, uncached, build host | - | 1 min 28 s (apt included) |
| `ffmpeg` stage, uncached, CI | - | 4 min 43 s |
