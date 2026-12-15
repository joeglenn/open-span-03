# Security policy

## Reporting a problem

Please report a vulnerability privately, not in a public issue: use GitHub's **Report a
vulnerability** button on the repository's *Security* tab (private vulnerability reporting).
Say what you found, how to reproduce it (a request, a file, a URL) and what it lets an attacker
do. You will get an answer within a week; fixes for confirmed problems are released as soon as
they are tested, and you are credited if you want to be.

If the button is not there, open a public issue that says only that you have a security report
and asks for a private way to send it; do not put details in the issue.

Not a vulnerability: anything that needs a shell on the host, the data directory or the
backups (see [docs/threat-model.md](docs/threat-model.md), "Not defended"), and the residual
risks listed there.

## Supported versions

Only the latest release and the `main` branch get security fixes. There are no long-term
branches.

## What the project assumes about the deployment

1. **One admin, a trusted network.** Open-Span-03 is for a home or small-office LAN or a tailnet,
   not the open internet: one admin password, API tokens for scripts, no per-user rights.
2. **TLS in front, in practice.** Plain HTTP on the LAN works but sends the password and the
   cookie in clear text; use a TLS proxy with a dedicated host name and
   `OPENSPAN03_COOKIE_SECURE=true` ([docs/operations.md](docs/operations.md)).
3. **Only the web port is published.** The database and the API stay on the compose network;
   the model servers listen on its own network behind a bearer key that you keep secret.
4. **Secrets are files.** The env file, the secret files and the data directory (which holds
   `secret.key`, the key that encrypts stream addresses and webhook secrets, and is copied
   into backups) are readable by the deploy user only. Whoever can read them owns the install.
5. **Anyone who can add a stream is trusted with the host's network.** A stream address makes
   the server connect to it. The URL policy keeps cameras away from the app's own host and the
   cloud metadata services, not from the rest of the LAN; leave `OPENSPAN03_ALLOW_LOOPBACK_SOURCES`
   off unless you run a camera relay on the same host.

6. **Restore only archives you made or trust.** `tools/openspan03-backup restore` refuses archives
   that try to run SQL or write outside the data directory, but the rows in an archive are loaded
   as they are: a restored archive can hold any users, API tokens and webhooks.
7. **Give scripts that only look a `read` API token** (`POST /tokens` with `"scope": "read"`).
   A `write` token can add streams (the server then connects to that address), webhooks and asks.

The full list of what is defended and what is not is [docs/threat-model.md](docs/threat-model.md).
