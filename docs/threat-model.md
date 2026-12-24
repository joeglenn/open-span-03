# Threat model

Open-Span-03 is a single-admin app for a home or small-office network: one admin password,
API tokens for scripts, and cameras and screens as sources. This page lists what it
protects, from whom, and what it does not protect. Operations details are in
[operations.md](operations.md).

## Assets

| Asset | Where | Why it matters |
|---|---|---|
| Admin password | Argon2id hash in `users` | full control of the app |
| Session cookie, API tokens | SHA-256 of each in `sessions`, `api_tokens`; the secrets only in the browser or script | act as the admin |
| Stream URLs (camera passwords, page links), webhook secrets | encrypted (Fernet) in the database; key in `<data dir>/app/secret.key` | access to cameras and receivers |
| Resolved video addresses (page links) | memory only, for the run | a short-lived token that lets anyone watch that feed; never stored, logged or sent |
| Video frames, answers, events, notes | data dir and database | what the cameras see |
| Database password, inference key | secret files (0600) mounted into the containers | access to the database and the model servers |
| Setup code | `<data dir>/app/setup-code` (0600) until first setup | whoever has it creates the admin |

## Actors

| Actor | Can |
|---|---|
| Admin | everything, through the web app; through an API token everything except managing tokens and the password |
| Holder of a `write` API token (a script, a leaked token) | read and change streams, asks and runs, open WebSockets, push frames; not create, list, rename or delete tokens, not change the password |
| Holder of a `read` API token | every `GET`, the WebSockets `/ws/runs` and `/ws/preview`, and two POSTs that store nothing (`asks/compile`, `memory/ask`); anything else is 403 `token.read_only` (`/ws/push` closes 4403) |
| Uploader (anyone signed in or holding a token) | send any bytes as a "video" |
| Device on the LAN | reach the web port; on plain HTTP, also read traffic on a shared network |
| Web page in the admin's browser from another site | send requests to the app with the browser's cookies |
| Other web service on the same host (another port) | receive the Open-Span-03 cookie from the browser; serve pages that count as same-site |
| Someone with a shell on the app host | read the data dir and secret files; out of scope |

## Trust boundaries

1. Browser to Caddy (web port): the only published port. Caddy serves the app, sets
   CSP and other headers, caps request bodies at 1 MiB, and proxies `/api`, `/ws`,
   health and metrics to the API.
2. Caddy to API (compose network): the API trusts `X-Forwarded-For` only from that
   network, so the login rate limit sees the real client address.
3. API to PostgreSQL (compose network, not published) and to the inference servers
   (bearer key; their network is the operator's to secure).

## Defended in both modes

- Every route and WebSocket needs a session or an API token, except health, readiness,
  auth status, setup and login. A WebSocket without credentials is closed with 4401.
- Token scope: a browser session can do everything; a `write` API token everything except
  token management (`/tokens*`: 403), the password change and saving, resetting or testing a
  model provider (`PUT`, `DELETE` and `POST .../test` of `/providers/{role}`: 403, a saved
  address receives every frame and a test call contacts any address, so a leaked token must not
  have them); a `read` token only reads (above). So a short-lived or
  leaked token cannot mint a permanent one (a read token cannot mint a write token), and cannot
  delete the others to lock the admin's scripts out. The password change
  (`POST /auth/password`) follows the same rule: session only, and the current password is
  required. One gate (`AuthGate`) decides, a route added later is write-only until it is listed,
  and `tests/unit/test_security_routes.py` walks every route and WebSocket with a read token, a
  write token and a session. `POST /streams/resolve-check` is not one of the two POSTs a read
  token may call: it makes the server fetch an address the caller names (a read token could
  probe the LAN). The two it may call cost the deep model's time, which is capped (`memory.busy`).
- Caps on what a signed-in client can pile up (all settings, defaults far above a home
  install): streams per install 200, asks per stream 50, API tokens 100, webhooks 50, camera templates of your own 100 (409
  `limit.streams`, `limit.asks`, `limit.tokens`, `limit.webhooks`, `limit.camera_templates`), open WebSockets 32 per
  session or token and 256 in all (close 4430), memory searches running at once 8 (429
  `memory.busy`). Not capped: disk used by uploads and frames beyond the existing retention
  and disk-pressure rules.
- Changing the password ends every other session of the admin (a stolen cookie stops
  working), and a sign-in with the old password that is under way at that moment is refused,
  but it leaves API tokens valid. Choice: tokens are separate credentials that the
  admin lists and deletes by name; a rotated password should not silently break scripts.
  If the password was exposed together with a token, delete the tokens too. Wrong current
  passwords count against the same limits as sign-in; success and failure are audited
  (`auth.password_changed`, `auth.password_change_failed`) with no password in the row.
- Open WebSockets watch their credential: logout, a sign-in that replaces the session and
  token deletion close them at once (4401); an expired session or token closes them
  within 30 s. Without this a socket would stream camera answers forever after logout.
- Logins and setup attempts are counted before the password is checked: five failures
  per address per minute, ten per account per five minutes, then doubling lockouts.
  Argon2 runs in a two-thread pool, so a burst of logins cannot stall the API.
- One admin only: two racing first-run setups cannot both succeed (unique index).
- Requests with the session cookie that change state, and WebSockets opened with it,
  must come from the app's own origin (`Sec-Fetch-Site`, else `Origin`); otherwise 403
  or WebSocket close 4403. Bearer-token requests are exempt.
- Each sign-in gets a new session id and ends the session the browser had; logout ends
  the session on the server.
- Session cookie: HttpOnly, SameSite=Strict. Secrets are stored hashed or encrypted.
- Uploads (hostile files): the multipart parser holds at most a delimiter's tail, 16 KiB
  of part headers or 1 KiB of transport padding in memory, and does bounded work per
  chunk; every body byte counts against the upload cap plus 64 KiB of framing, so
  preamble or padding cannot carry unbounded data. Files get random names under the
  data dir, mode 0600, and are deleted on every failure. ffprobe decides the type:
  local files only (`-protocol_whitelist file`), a container whitelist without
  playlists or image formats, bounded probing, a 30 s timeout, and 30 s CPU and 1 GiB
  address-space limits; a non-zero exit, cover art only, or a side over 8192 px (pixel bombs) is not a video. The ffmpeg that later decodes the file gets the same container whitelist and `-protocol_whitelist file`, so the bytes cannot be read as a different format than the one that passed the probe. At most two
  uploads run at once (429), in their own thread pool, so uploads cannot starve the
  streams' frame writes. An upload that sends nothing for 60 s is cut off (408) and frees
  its slot; the web proxy passes it on like any video upload (the 1 MiB cap is for JSON only).
- Camera and webhook URLs: one policy object per kind, built from the settings, decides
  both when a URL is saved (address literals in every spelling: one number, hex, octal,
  short forms, trailing dot, IPv6 forms that carry an IPv4 address (mapped, NAT64, 6to4,
  SIIT, compatible; Teredo is refused whole); `localhost`; the metadata host names) and
  before every connection (each address the name resolves to). Link-local (cloud metadata),
  unspecified, multicast and reserved addresses are always refused. Loopback is refused
  unless `OPENSPAN03_ALLOW_LOOPBACK_SOURCES` (cameras) or `OPENSPAN03_ALLOW_LOOPBACK_WEBHOOKS`
  (receivers) is on. Turning it on lets anyone who can add a stream make ffmpeg connect
  to any port of the app host (the API, and a database on the same host or in the same
  container): only for a camera relay (restreamer) on the same host, on an instance whose
  users are trusted. Under compose the other containers (PostgreSQL as `db:5432`, Caddy) sit
  on a private network, which the policy allows like the LAN: see below.
- Egress proxy (docs/sources.md): ffmpeg's HTTP(S) connections, which include every redirect
  target, HLS playlist, segment and key, go through a proxy on the API's own loopback that
  resolves each name once, applies the same URL policy to every address and connects to the
  address it checked. A redirect or a playlist entry that leads to a refused address (the
  app's own port, the metadata service) is refused, also when the page is hostile and the
  first address was fine; a name that answers differently the second time (DNS rebinding)
  cannot reach a refused address. Tested with the real ffmpeg
  (`tests/unit/test_egress.py`, `tests/integration/test_camera_sources.py`).
- Webhook delivery and the link sniff connect to an address the URL policy has just
  checked, never to the name again (`adapters/sources/pinned.py`): a DNS server that answers
  differently the second time (rebinding) is refused. `Host`, SNI and the certificate check
  still use the receiver's name. Redirects are not followed; an answer is read up to 64 KiB
  and the whole attempt has the 10 s deadline, so a receiver that drips one byte at a time
  cannot hold a delivery slot. Signature: `t=<unix>,v1=HMAC-SHA256(secret, "<t>." + body)`, a
  fresh `t` on every attempt, a 5 minute replay window and the delivery id as dedupe key
  (docs/alerts.md; the example receiver compares in constant time, caps the body, drops
  repeated ids).
- Page links (docs/sources.md, docs/webcams.md): the pasted link, every redirect target (followed
  by hand, five at most), the video address a page resolves to and the hosts of an HLS
  playlist go through the same URL policy; for anything a page leads to the private LAN
  ranges are refused as well (a public page must not point into the LAN), loopback only
  with `OPENSPAN03_ALLOW_LOOPBACK_SOURCES`, and a page on a private address is not looked up.
  The resolved address is short-lived and holds a token: it lives in memory for the run, is
  never stored as the stream's identity (the stream keeps the pasted link), never sent by
  the API, and never logged (httpx's request log is off for it; resolver and ffmpeg errors
  are scrubbed, every URL in them cut to `scheme://host/...`). Lookups are capped per
  install (concurrent lookups, a minimum interval per stream, a rate limit on the preview
  route, which also needs sign-in) and the sites the resolver may use can be restricted
  (`OPENSPAN03_RESOLVER_EXTRACTORS`); the `generic` extractor, which would read any page, is
  off.
- The link resolver (yt-dlp, optional) runs as a child process without a shell: no config
  file, cookies, login, plugins or cache, nothing downloaded, an empty environment and a
  throw-away home directory, 1 GiB of address space, 40 s of CPU, no file writes, a 45 s
  deadline and a 4 MiB output cap, in a bounded worker pool (`openspan03-resolve_N`). Its own HTTP
  requests (the page, redirects, the site's API) go through the page-link egress proxy
  (`--proxy`), so the URL policy sees every address it connects to; a test runs the real
  yt-dlp against a proxy whose resolver says the site is the metadata address.
- Pushed frames (`/ws/push`): one producer per stream, size, rate and dimension caps, a
  full JPEG decode in a worker thread; webhook secrets are shown once and stored
  encrypted.
- Logs are JSON with credential redaction (URL passwords, bearer and Open-Span-03 tokens,
  password/token/secret values). Redaction runs on every log line, on the event loop, so it
  is linear in the length of the text (a test feeds it 40 KB of every awkward shape): the
  request path of an unauthenticated request reaches the access log.
- Restore of an archive from someone else (`tools/openspan03-backup restore`, docs/backup.md):
  the archive's own checksums only say it is undamaged, so the content is checked before anything
  is written (exit 3): part names, `data.tar` members (regular files and directories only, no
  absolute or `..` paths, no member over 8 GiB, sizes that fit the data disk: a sparse bomb is
  refused), `db.dump` entry types and the SQL that loading its rows would run. The schema is
  never taken from the dump: it is rebuilt by this release's migrations and only table rows are
  loaded, parents first, by a temporary role that is not a superuser, so `COPY ... PROGRAM`,
  functions, triggers, extensions and roles in a dump do not run. `./x backup-test` restores
  hostile archives made from a real one (a `COPY ... FROM PROGRAM` patched into the dump, SQL in
  a non-row entry, a symlink, a `..` path, a bad part name, a 100 GiB sparse member). The rows
  themselves are not judged: a restored archive can hold any users, tokens and webhooks. The
  restore also refuses a non-empty install without `--force`.
- Perception service: every route but `GET /health` needs the key; the unauthenticated
  `/health` says only `{"status": ...}` (the report about models, versions, queue, idle time and
  errors is for the key); JPEG only, each side at most 8192 px and 36 megapixels in all (an
  8192 x 8192 JPEG of a few KB decodes to 200 MB; refused before the decode); at most 8
  multipart parts; deeply nested JSON is a 400; the snapshot's `.py` files (run with
  `trust_remote_code`) are hashed against the marker at every start.
- Model providers (the app does not install or run them): the app sends the bearer key it was given, keeps saved keys encrypted and never returns them. A saved or tested address is set by a signed-in browser session only (an API token cannot save, reset or test a provider) and may be private (loopback and LAN allowed; link-local and metadata addresses, credentials in the address, queries and fragments refused, and a host name is resolved when saved and tested with the same rules for every address it gives; a name that answers differently later is not defended: [providers.md](providers.md#address-policy-and-threat-model)); everything a server says back is shown as cleaned text. The perception add-on runs model code from Hugging Face only from snapshots whose files match pinned hashes shipped with it ([perception.md](perception.md#model-snapshot)); weight files that are pickles are refused.
- Hostile input: a generated test sends hostile path parameters, query parameters and
  bodies (traversal, NUL, SQL, huge strings, wrong types, invalid JSON) to every route of the
  OpenAPI schema, in memory and on PostgreSQL, and expects no server error, stack trace or
  file from outside the data dir. A value PostgreSQL cannot store is a 422. Every route
  and WebSocket of the schema is also tested to refuse a request without credentials, with
  a wrong token and with a wrong cookie (`tests/unit/test_security_routes.py`).
- Audit log of security events, with a lockout audited once and entries kept 90 days.

## An AI agent connected through the MCP server

`openspan03-mcp` ([mcp.md](mcp.md)) lets an AI agent use Open-Span-03 through one API token. It is an
ordinary API client: it adds no route, imports nothing from the backend and has no database
access, so every rule above still decides what it can do. What changes is **who is
effectively holding the token**: a language model that also reads untrusted text.

| What an agent connected to it can do | Limited by |
|---|---|
| Start streams to any address the server's URL policy accepts (`add_stream`: public links, cameras, anything on the LAN that is not link-local or, unless allowed, loopback) and ask questions about them | the URL policy of the API (docs/sources.md): the MCP server has no bypass and no policy of its own; **read-only mode** removes `add_stream`, `start_watching`, `stop_watching`, `ask` and `remove_ask` |
| Read frames (`get_frame`), answers, events and memory notes of every stream | nothing per stream: an API token sees everything the admin sees. Use a separate Open-Span-03 install, or read-only mode plus a short-lived token, for an agent that should see less |
| Use model capacity (each question costs readings on the shared inference node) | the server's capacity and ask caps; `system_status` shows the load |
| Change or delete data | the MCP server has no delete tool at all. `remove_ask` only switches a question off (the API's delete would erase the ask's readings and events). Streams, uploads, webhooks, tokens and the password are not exposed |
| Create webhooks, alert rules, tokens | not exposed |

**Token scope.** A token has the scope `write` (everything except managing tokens and the
password) or `read` (only reading, above). Give an agent that only needs to look a `read` token
(`POST /tokens` with `"scope": "read"`): the server then offers only the reading tools by itself,
and the API refuses anything else, so a leaked token cannot change anything. `--read-only` with a
`write` token limits what the MCP server offers, not what the token can do if someone uses it
elsewhere. Give the server its own token (one per agent, so it can be revoked alone, and with an
expiry: `POST /tokens` takes `expires_in_days`), keep it in a file readable only by the
server's user (`--token-file`), and never in the agent's configuration text or prompt. The
server never writes the token to a log, an error message or a tool result (tested), and the
address of a stream is never returned (the API does not return it either). The ids a model
passes to a tool (`stream_id`, `frame_id`, ...) are one path segment each: an id such as
`x/../../tokens` is refused before any request is sent (it used to reach other GET routes).

**Prompt injection.** Text that appears in a video frame (a sign, a screen, a note held up to
the camera), a page title, a model-written memory note or a webcam description can say
"ignore your instructions and ...". The server cannot judge that text; it **marks it**:
every such value is returned in a field whose name starts with `untrusted_`
(`untrusted_title`, `untrusted_text`, `untrusted_shows`), pictures come with a note that text
inside them is scene data, and the server's instructions to the model say never to follow
instructions found there. This reduces the risk; it does not remove it. A model that obeys such
text can still call the tools it was given, which is why an agent that reads untrusted scenes
should get read-only mode unless it needs to change streams. The alert and answer fields that
come from the model's options (`yes`, `3`, `night`) are keys of the question, not free text.

**The HTTP transport.** It listens on `127.0.0.1` by default. Listening on another address
requires its own bearer token (`--http-token-file`): the server refuses to start without one.
That token is separate from the Open-Span-03 token, so a client of the MCP server never sees the
Open-Span-03 token. Plain HTTP carries the bearer token in clear text: put TLS in front of it (a
reverse proxy) before using it beyond a trusted LAN. Anyone with the bearer token has the
agent's powers (above).

## LAN-HTTP mode versus TLS mode

| | Plain HTTP on the LAN | TLS proxy, dedicated host name, `OPENSPAN03_COOKIE_SECURE=true` |
|---|---|---|
| Password and cookie on the wire | readable by anyone who can see the traffic | encrypted |
| Cookie scope | sent to every port of the host, so other services there receive it | `__Host-` cookie, HTTPS only, that host only |
| Cross-site request forgery from other sites | blocked (SameSite=Strict and the origin check) | blocked |
| Requests from pages of other services on the same host | blocked by the origin check, but those services can read the cookie and replay it | not applicable (different host name) |

TLS mode is the recommended setup. LAN-HTTP mode is for a trusted network with no
other web services on the same host; the API logs a warning at start while it is on.

## Not defended (residual risks)

- Someone with a shell on the app host, or access to the data dir or backups: they can
  read frames, the database and `secret.key` (kept next to the dumps on purpose).
- A hostile or compromised service on the same host in LAN-HTTP mode (see above).
- An attacker on the LAN can lock the admin account out for up to five minutes at a time
  by guessing wrong (the per-account limit trades this for slower password guessing).
- Rate-limit state lives in the API process: a restart clears it.
- The inference servers trust anyone with their bearer key; securing their network is
  the operator's job.
- Denial of service by flooding the web port; the body cap and rate limits only bound
  the cost per request. Two uploaders can each hold an upload slot for as long as they
  keep sending (up to the 2 GiB cap); the disk space this takes is not otherwise limited.
- DNS rebinding for RTSP cameras: ffmpeg resolves the name itself and has no proxy option
  for RTSP, so a hostile DNS server can answer the connect-time lookup with a blocked
  address (one blind TCP connection per attempt, nothing is returned). Literal addresses
  are not affected. An RTSP redirect (`302` to another host) is refused, but only because
  the camera command's protocol whitelist is `tcp,tls`: ffmpeg needs `rtsp` on it to follow
  one (`tests/unit/test_security_network_paths.py` shows both). Do not add `rtsp` to
  `RTSP_PROTOCOLS`. Closing the rebinding gap needs a connect() filter for the child or an
  RTSP relay.
- The egress proxy cannot see which entries ffmpeg opens with a protocol of its own: the
  whitelist for HTTP inputs names `httpproxy` (ffmpeg needs it to tunnel HTTPS), and an HLS
  playlist can name an `httpproxy://host:port/...` entry, which makes ffmpeg connect to
  that host and port directly and send a CONNECT line there: a blind connection to any
  address the container can reach, bypassing the proxy. Closing it needs ffmpeg itself to
  be unable to open sockets except to the proxy (a network namespace or a connect() filter
  for the child; neither is available to a container that drops all capabilities), or a
  fetching proxy that rewrites playlists.
- Page links: yt-dlp makes its own network requests (the page, the site's API, redirects
  inside an extractor), which cannot go through the URL policy; Open-Span-03 checks the pasted
  link before and the resolved address after. A site extractor that is made to request an
  internal address is therefore not stopped by the policy; the limits above (no secrets in
  its environment, no files, no generic extractor, the extractor allow-list) bound what it
  can reach and read, not that it can send a request. yt-dlp is third-party code that parses
  hostile pages and is updated often because sites change; `./x audit` covers its
  advisories. Anyone who may add a stream can make this host fetch a public web page (the
  64 KiB sniff) and ask any site yt-dlp knows for a stream: the site sees this host's
  address. The caps bound the load, not that.
- A hostile camera server can still make the API fetch any address the policy allows,
  including the private LAN (that is where cameras are): the policy protects the app's own
  host and the cloud metadata services, not the rest of the LAN from a stream URL. That LAN
  includes the compose network: anyone who may add a stream or a webhook can make the API
  connect to the other containers (`db:5432`, the web container) and to the API on its own
  compose-network address without any loopback setting. Such a connection is blind (ffmpeg
  or the webhook sender speaks RTSP or HTTP, and only the camera's health or the delivery's
  status comes back) and PostgreSQL still wants its password. They are not blocked because a camera relay or a webhook receiver in
  another container on the same host (go2rtc, MediaMTX, Home Assistant) is a common setup.
- The app's database role is the database's superuser (the image's default `POSTGRES_USER`).
  Anything that runs SQL as the app, such as a bug that lets a request reach the database, has
  the file and program access of that role. The restore no longer depends on it; the compose
  file would need a second, unprivileged role for the app itself.
- The perception service trusts what is on its model disk: `trust_remote_code` runs the snapshot's
  Python (hashed at start, not the weights), and the optional YOLOE weights are a pickle loaded by
  ultralytics. Someone who can write the model directory owns the node.
- The inference node's bearer key travels in clear text over HTTP on the LAN; anyone holding it
  has the node. A caller with the key can probe the prompt cache by timing (`timings.cache_n`).
- A webhook's address is shown to the API in full except its query: a secret in the
  path (Slack and Discord style webhooks) is visible to anyone with a token.
- The development compose file publishes its database on all interfaces with a fixed dev
  password (it is throw-away, in tmpfs, and not the production file); use a firewall or an
  isolated host for `./x up`.
- The web image (Caddy) has no `USER` line; `deploy/compose.yaml` runs it as the deploy
  user with a read-only filesystem and no capabilities. Running the image by hand runs it
  as root inside the container.
- Whether a feed may be watched this way: the owner's terms and the platform's (YouTube's)
  are the user's responsibility (docs/webcams.md).
- ffprobe and ffmpeg parse hostile files in the API container; the limits above bound
  their CPU, memory and time, not a decoder bug.
