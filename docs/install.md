# Install

Open-Span-03 installs the app only: three containers (web, API, database). It does not download
or start any model. You run a model server yourself, on this machine or another, and point the
app at it from the page *Settings > Models* ([providers.md](providers.md)). To try it with a
single `docker run` instead, see the [all-in-one container](aio.md).

You need Linux with Docker and the Compose plugin, `git` and `curl`. Python, Node and ffmpeg run
in the containers (the images are built on the machine; the first time takes a few minutes).

**1. Clone, and choose where the app keeps its data** (any directory you own: database, frames,
secrets):

```sh
git clone <repository URL> open-span-03 && cd open-span-03
export OSP=$HOME/open-span-03-data
```

**2. Directories, secrets and settings.** The key file is a preset for a model server that needs
a key; it may stay empty and you can type keys on the Models page instead.

<!-- quickstart: run -->
```sh
mkdir -p "$OSP"/data/app "$OSP"/data/postgres "$OSP"/data/backups "$OSP"/secrets
chmod 700 "$OSP"/secrets "$OSP"/data/postgres "$OSP"/data/backups
(umask 077; head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$OSP"/secrets/db_password)
(umask 077; : > "$OSP"/secrets/inference_key)
cat > "$OSP"/openspan03.env <<EOF
OPENSPAN03_HTTP_PORT=8600
OPENSPAN03_DATA_DIR=$OSP/data
OPENSPAN03_SECRETS_DIR=$OSP/secrets
OPENSPAN03_UID=$(id -u)
OPENSPAN03_GID=$(id -g)
EOF
chmod 600 "$OSP"/openspan03.env
export OPENSPAN03_ENV_FILE="$OSP"/openspan03.env OPENSPAN03_RELEASE=local
```

**3. Start the app.** The API runs the database migrations when it starts. Port 8600 busy?
Change `OPENSPAN03_HTTP_PORT`. Every setting is in [settings.md](settings.md).

<!-- quickstart: config -->
```sh
docker compose -f deploy/compose.yaml -p openspan03 --env-file "$OPENSPAN03_ENV_FILE" up -d --build --wait
```

**4. Check it and sign in.**

```sh
deploy/smoke.sh http://localhost:8600
cat "$OSP"/data/app/setup-code
```

Open `http://localhost:8600/`, enter the setup code and choose the admin password. The app is
plain HTTP on that port: for anything beyond your own machine read
[operations.md](operations.md#https-recommended-and-plain-http-lan-mode).

**5. Point it at a model provider.** Open *Settings > Models*. The *fast* model is the one the
app needs: enter the address of your server (for example `http://192.0.2.10:8101`), a key if it
asks for one, press **Test**, then **Save**. The page lists suggested models for each role and the
`llama-server` command that serves them; the app runs nothing itself. Until a fast model works,
streams cannot start and the page says so. The other roles (deep, embeddings, high detail,
perception) are optional and each says what you lose without it. Boxes and heatmaps need the
[perception add-on](perception.md), which has its own guide.

If the app is in a container and the server runs on the same machine, `localhost` inside the
container is the container itself: use the machine's address on your network, or
`host.docker.internal` after adding `extra_hosts: ["host.docker.internal:host-gateway"]` to the
`api` service in a Compose override file.

## Check that it works

The install checks above prove the files and settings. To prove the whole chain with the real
models (a file run on real footage, a live run, alerts, memory, High detail, the MCP path), run
`tools/acceptance` against the app: [acceptance.md](acceptance.md). Do it after every upgrade too.

## Updating and removing

`git pull`, then `OPENSPAN03_ENV_FILE="$OSP"/openspan03.env OPENSPAN03_REMOTE_DIR="$OSP"/deploy tools/deploy --local HEAD`:
it builds the release, and when there are database migrations it takes a full backup
(`tools/openspan03-backup`, [backup.md](backup.md)), verifies it, and stops before migrating if that
fails (`--no-backup` skips it). From another machine over ssh,
`OPENSPAN03_REMOTE_HOST=<host> tools/deploy <ref>` does the same
([operations.md](operations.md#deploying), [upgrade.md](upgrade.md)). Saved model addresses live
in the database and survive updates. To remove everything: `docker compose -f deploy/compose.yaml -p openspan03 --env-file "$OPENSPAN03_ENV_FILE" down`
(add `--volumes` for the containers' volumes; the data in `$OSP` is plain directories you delete yourself).

## What is checked

`./x docs` (part of `./x gate`) runs the blocks marked in this page's source in an empty
directory (the directories, secrets and settings of step 2) and runs `docker compose config` in
place of `up`, so a renamed setting or file fails the gate. The settings file is loaded through
the app's own settings class by a unit test. The first run of the stack on real images, and the
sign-in, are exercised by `./x e2e-stack`. Not run by any check: the clone, and a model provider
(see [providers.md](providers.md) for what was tested with which server).
