# All-in-one container

One image, one `docker run`: the web front (Caddy), the API and PostgreSQL with pgvector in a
single container. Like the [three-container install](install.md), it does not download or start
any model: you run `llama-server` yourself and enter its address under *Settings > Models*
([providers.md](providers.md)).

Use it to try the app or for a one-machine home install. The three-container stack stays the
documented production setup: `tools/deploy`, `tools/openspan03-backup` and the CPU and memory
limits per service work on it only (see [Backup](#backup) below for this image).

## Build

From a clone of the repository (the first build takes a few minutes):

```sh
./x aio
```

This builds the API and web images (`backend/Dockerfile`, `frontend/Dockerfile`) and then
`openspan03-aio:latest` from them (`deploy/aio.Dockerfile`), so the all-in-one image runs exactly
the programs of the three-container stack. `./x aio test` also starts it on a throwaway volume,
runs `deploy/smoke.sh`, restarts it and checks that it stops cleanly.

## Run

```sh
docker run -d --name openspan03 --restart unless-stopped \
  -p 8600:8080 -v openspan03-data:/data openspan03-aio:latest
```

The first start takes up to half a minute while the database is created. Once `docker ps` shows the
container as healthy, read the setup code:

```sh
docker exec openspan03 cat /data/app/setup-code
```

Open `http://localhost:8600/`, enter the setup code and choose the admin password, then add your
model server under *Settings > Models*.

Settings from [settings.md](settings.md) are passed as environment variables, one by one with
`-e` or from a file with `--env-file` (the API settings of `deploy/env.example`), for example
`-e OPENSPAN03_FAST_URL=http://inference.example:8101`. The paths, the database address, the
API's address and port, and `OPENSPAN03_FORWARDED_ALLOW_IPS` are set by the image and cannot be
changed. Behind a TLS proxy,
set `OPENSPAN03_COOKIE_SECURE=true` as in [operations.md](operations.md).

A hardened run, as the compose stack does it (read-only root, no capabilities, your own user
owning a host directory):

```sh
mkdir -p "$HOME/open-span-03-data"
docker run -d --name openspan03 --restart unless-stopped -p 8600:8080 \
  --user "$(id -u):$(id -g)" --read-only --tmpfs /tmp --tmpfs /var/run/postgresql \
  --cap-drop ALL --security-opt no-new-privileges \
  -v "$HOME/open-span-03-data:/data" openspan03-aio:latest
```

## What is in `/data`

| Path | What |
|---|---|
| `postgres/` | the database files, created on the first start |
| `app/` | frames, uploads, `secret.key` (encrypts stored camera addresses and webhook secrets) and the first-run `setup-code` |
| `secrets/db_password` | the database password, generated on the first start |
| `secrets/inference_key` | preset bearer key for the model servers; empty means none (keys can also be saved on the Models page) |

Keep `/data` whole: the database without `app/secret.key` cannot decrypt the stored camera
addresses and webhook secrets.

## Inside the container

`openspan03-aio-start` (`deploy/aio-start.sh`) starts PostgreSQL (listening on 127.0.0.1 only),
the API (its migrations first, then uvicorn on 127.0.0.1:8000) and Caddy on :8080, the only port
to publish. If any of the three exits, the others are stopped and the container exits, so
`--restart` starts it again. On `docker stop` the API is stopped first, so its pending writes
reach the database, then Caddy, then PostgreSQL with a clean shutdown, all within Docker's default
stop timeout of 10 s (open responses such as a video download are cut after 5 s). Never
`docker kill` it. After a power loss the next start removes PostgreSQL's stale lock files and the
database recovers. Only one container can use a `/data` at a time: it holds a lock on `/data/.lock`,
and a second one says so and exits. (Images built before this lock do not take it: stop such a container
before you start a newer one on its `/data`.) If the very first start is interrupted while the database is being created, the
next start can fail to connect: remove `/data/postgres` (it holds nothing yet) and start again.

The base image declares a volume for its own database directory, which this image does not use:
each container gets an empty anonymous volume. Remove it with the container (`docker rm -v`).

All three run as one user, so there is no boundary between them inside the container. The
database and the API listen on loopback, which the address policy refuses for camera and webhook
addresses ([threat-model.md](threat-model.md)); Caddy's :8080 is also on the container's own
network address, a private one the policy allows, so a stored address can reach the app the same
blind way it can reach the web container under compose (its routes still need credentials). Setting `OPENSPAN03_ALLOW_LOOPBACK_SOURCES` or
`OPENSPAN03_ALLOW_LOOPBACK_WEBHOOKS` lifts that for this container's own database and API too.

## Upgrade

[Back up](#backup) first. Then rebuild the image from the newer release and remove the container
(`/data` stays, in the volume or in your directory):

```sh
git pull && ./x aio
docker stop openspan03
docker rm -v openspan03
```

Start it again with the same `docker run` command of [Run](#run) that you used before: the plain one
with `-v openspan03-data:/data`, the hardened one with its `--user` and
`-v "$HOME/open-span-03-data:/data"`. (The other one starts on a different `/data`, an empty app that
asks for a setup code; nothing is lost, remove that container and use the right command.)
The API runs the database migrations on start and refuses a database a newer release has migrated
([upgrade.md](upgrade.md)).

## Backup

`tools/openspan03-backup` needs the compose stack. For this image, stop the container and copy
`/data` (database files and app data from the same moment). `--volumes-from` takes the `/data` the
container really has, so this is the same for the plain and the hardened run:

```sh
docker stop openspan03
(umask 077; docker run --rm --user 0 --volumes-from openspan03:ro --entrypoint tar \
  openspan03-aio:latest -czf - -C /data . > openspan03-data.tar.gz)
docker start openspan03
tar -tzf openspan03-data.tar.gz | grep pgdata/PG_VERSION
```

The last command must print `./postgres/pgdata/PG_VERSION`: the archive holds the database. If it
prints nothing, the archive is no backup.

To restore, first remove the container if there still is one (its `/data` stays):

```sh
docker stop openspan03
docker rm -v openspan03
```

Then, for the plain run, unpack into a new, empty volume and start a container on it:

```sh
docker volume create openspan03-restored
docker run --rm -i -v openspan03-restored:/data --entrypoint tar openspan03-aio:latest \
  -xzf - -C /data < openspan03-data.tar.gz
docker run -d --name openspan03 --restart unless-stopped \
  -p 8600:8080 -v openspan03-restored:/data openspan03-aio:latest
```

For the hardened run, unpack into a new, empty directory of your own user:

```sh
mkdir "$HOME/open-span-03-restored"
tar -xzf openspan03-data.tar.gz -C "$HOME/open-span-03-restored"
docker run -d --name openspan03 --restart unless-stopped -p 8600:8080 \
  --user "$(id -u):$(id -g)" --read-only --tmpfs /tmp --tmpfs /var/run/postgresql \
  --cap-drop ALL --security-opt no-new-privileges \
  -v "$HOME/open-span-03-restored:/data" openspan03-aio:latest
```

An archive of either run can be restored into the other. From then on the app lives in
`openspan03-restored` (or `open-span-03-restored`): use that name in the run command of an upgrade.

The archive holds `secret.key` and the database password, so it is made readable by you only
(`umask 077`): keep it as private as the install.
