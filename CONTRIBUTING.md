# Contributing

## What you need

Bash, git, and Docker with the Compose plugin. Everything else (Python, uv, ffmpeg,
Node) runs in containers, so nothing is installed on the host.

## The task runner

`./x` wraps Docker Compose. `./x help` lists the commands:

| Command | What it does |
|---|---|
| `./x fmt` | format Python (ruff format, ruff check --fix) |
| `./x lint` | ruff lint and format check |
| `./x typecheck` | mypy --strict |
| `./x test [pytest args]` | unit and contract tests, no network |
| `./x test-int` | integration tests against a throwaway Postgres |
| `./x cov` | all backend tests with the coverage gates (90% `domain/`, 80% overall) |
| `./x test-live` | a few real requests to a model provider (`-m live`) |
| `./x fe <script>` | frontend script (see below) |
| `./x fe install [args]` | `pnpm install`; updates `frontend/pnpm-lock.yaml` |
| `./x e2e [args]` | Playwright against a throwaway stack: database, API, built frontend |
| `./x e2e-stack [args]` | build the production images, run `deploy/compose.yaml` on a throwaway data dir (port base + 3), then `deploy/smoke.sh`, a log redaction check and the Playwright smoke through Caddy |
| `./x tools-test` | the Python tools in `tools/`: ruff, mypy, unit tests on Python 3.11 without network |
| `./x check-private` | no private addresses, tailnet names or foreign service names in tracked files |
| `./x audit` | pip-audit, pnpm audit (high and critical), no GPL/AGPL runtime licences; needs the network |
| `./x openapi [--check]` | export the OpenAPI schema and regenerate (or check) the TypeScript types |
| `./x gate` | most of what CI runs, plus the heavy checks CI leaves out (not the secret scan and `./x audit`: they need the network) |
| `./x up`, `down`, `logs` | dev stack; `up` prints the first-run setup code |
| `./x bench <args>` | spanbench |
| `./x lock` | regenerate `backend/uv.lock` |

Commands whose code does not exist yet say so and exit with status 3.

`COMPOSE_PROJECT_NAME` (default `osp03-dev`) and `OPENSPAN03_PORT_BASE` (default 8690)
keep several checkouts apart: each gets its own containers and a block of ten ports
(base + 0 API, base + 1 web dev server, base + 2 Postgres, base + 3 the production stack
of `./x e2e-stack`).

Dependencies are pinned in `backend/uv.lock`. After changing `backend/pyproject.toml`,
run `./x lock`; the dev image rebuilds itself on the next command.

`./x up` starts Postgres and the API and prints the one-time setup code on first run.
`./x fe dev` then serves the app on the web port (base + 1); choose "Set up Open-Span-03"
and enter the code and the admin password.

## The gate

`./x gate` runs, in order: `./x check-private`, `./x actions-pinned`, `./x docs`, ruff lint and
format check, mypy --strict, the FFmpeg licence check, the backend tests (unit,
contract and integration against a throwaway Postgres) with the coverage gates, `./x loop`,
`./x perception`, `tools/perception-check`, `./x mcp all`, `./x tools-test`, `./x openapi --check`
(the committed schema and TypeScript types match the code), the frontend `lint`, `typecheck`,
`test`, `build` and `storybook`, `./x e2e`, `./x e2e-stack`, and, with a real clip, the backup test
and the fault smoke test, plus the upgrade test and `./x aio test`. CI runs most of these, plus the secret scan and
`./x audit` (both need the network, so the gate leaves them out); it leaves out `./x perception`,
`tools/perception-check`, the backup, upgrade, all-in-one and fault tests and the MCP integration tests (heavy, and
they need what a runner lacks).

## Frontend

React, TypeScript (strict), Vite, Tailwind and shadcn/ui-style components in
`frontend/`, managed with pnpm (`frontend/pnpm-lock.yaml`). Node runs only in containers:
`./x fe <script>` uses the `fe` service (Node 24), and `./x e2e` uses Playwright's
official image.

| Script | What it does |
|---|---|
| `./x fe lint` | eslint (type-aware) with no warnings allowed |
| `./x fe typecheck` | `tsc --noEmit` |
| `./x fe test` | Vitest and Testing Library component tests |
| `./x fe build` | production build into `frontend/dist` |
| `./x fe storybook` | static Storybook build (the living style guide) |
| `./x fe storybook:dev` | Storybook on the web port (base + 1) |
| `./x fe dev` | Vite dev server on the web port, `/api` proxied to `./x up`'s API |
| `./x fe gen:api` | regenerate `src/lib/api/schema.gen.ts` from `docs/openapi.json` |

To reach the dev server from another machine, list its host name in
`OPENSPAN03_WEB_ALLOWED_HOSTS` (comma separated). `./x e2e` runs the Playwright suite
(first-run setup, sign in, shell, sign out, axe checks). With `OPENSPAN03_REVIEW_DIR` set
to a directory outside the repo, it also writes the design review screenshots there
(`docs/design/review-checklist.md`).

Design tokens are in `frontend/src/styles/tokens.css`; `docs/design/design-system.md`
explains them. Use the tokens through Tailwind classes (`bg-surface-1`, `text-muted`,
`text-yes-fg`), never raw colours.

## Running on another machine

If your editor runs on a machine without Docker, `tools/remote` copies the tree to a
Docker host over ssh and runs a command there:

```sh
export OPENSPAN03_REMOTE_HOST=user@docker-host   # any ssh destination
tools/remote --name my-branch ./x gate
tools/remote --name my-branch --pull ./x fmt   # copy formatted files back
```

Each sandbox lives in `${OPENSPAN03_REMOTE_DIR:-~/apps/open-span-03}/sandboxes/<name>/`
with compose project `osp03-<name>` and its own port block, recorded in
`sandboxes/.ports` on the remote host. `tools/remote --help` lists the options.
Stop a sandbox's containers with `tools/remote --name <name> ./x down`.

## How we work

Every change starts with a failing test:

1. Write the test and run it; see it fail for the right reason.
2. Write the smallest code that makes it pass.
3. Run `./x gate` (see "The gate" above).
4. Commit with a short message in the imperative (`feat: ...`, `fix: ...`).

Code rules:

- Python is fully typed and clean under ruff and `mypy --strict`.
- TypeScript is strict and clean under eslint; API calls go through the typed client
  in `frontend/src/lib/api/client.ts`, which turns problem+json into an `ApiError`.
- `domain/` is pure: no I/O, no clocks (use the `Clock` port), no network.
- Errors derive from `openspan03.errors.OpenSpan03Error`; each has one HTTP status and
  one stable problem code. Never rename a code.
- Never log a secret. Logs pass through a filter that redacts URL passwords,
  but do not rely on it: do not put keys in messages.
- Runtime dependencies must have permissive licences (no GPL or AGPL).
- No model weights, datasets or media files in git.

## Pre-commit hooks

`pre-commit install` enables the hooks in `.pre-commit-config.yaml` (whitespace,
YAML/TOML/JSON checks, ruff, gitleaks). To block words that must never be committed,
such as internal host names, list one regex per line in `.git/forbidden-words`
(not tracked) or in a file named by `OPENSPAN03_FORBIDDEN_WORDS`.

## Contributing

Open an issue before a large change, so that the direction is agreed. Small fixes can go
straight to a pull request. A pull request needs a test that failed before the change, a green
`./x gate` where you can run it (CI runs most of it), and docs that match the code (`./x docs`).
Contributions are accepted under the Apache License 2.0, the licence of the project (section 5
of the [LICENSE](LICENSE)): do not submit code you do not have the right to license that way,
and do not copy GPL or AGPL source into the repository. A security problem goes through
[SECURITY.md](SECURITY.md), not an issue.
