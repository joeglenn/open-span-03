# Model providers

Open-Span-03 does not download or serve models. You run a model server yourself (on this
machine or another) and tell the app where it is: Settings > Models, one card per role.

**Supported provider: llama.cpp's `llama-server`.** The app is built and tested against it.
Other OpenAI-style servers may work through the generic readout route, but they are untested
and unsupported.

Suggested models, with measurements and the `llama-server` command line for each, are in
[models.md](models.md).

## Roles

| Role | Needed? | What it does | Without it |
|---|---|---|---|
| `fast` | yes | Reads a picture and answers each ask with probabilities (every decision) | The app starts and stays ready; streams refuse to start (`provider.fast_missing`) and the UI sends you to Settings > Models |
| `deep` | no | Compiles asks, writes memory notes, double-checks changes | Asks compile with the built-in rules, no notes, changes are not double-checked |
| `embed` | no | Turns note text into vectors for search | Memory search uses words only |
| `fast_hd` | no | A second fast server with more image tokens, for streams set to High detail | High detail streams use the fast model and say so |
| `perception` | no | Heatmaps and boxes ([perception.md](perception.md), an optional add-on) | No boxes or heatmaps; asks never claim to locate anything |

## Where the values live

Per role: an address, an optional key (sent as a bearer token), an optional model name
(sent as `model`; hosted and multi-model servers need it).

### Precedence

1. A value **saved in Settings > Models** (or by `PUT /api/v1/providers/{role}`) wins for that
   role, address, key and model name together. A saved role does not borrow the environment's
   key: the address may be a different server.
2. A role without a saved value uses the **environment**: `OPENSPAN03_FAST_URL`,
   `OPENSPAN03_DEEP_URL`, `OPENSPAN03_EMBED_URL`, `OPENSPAN03_FAST_HD_URL`,
   `OPENSPAN03_PERCEPTION_URL`, and one key file for all of them (`OPENSPAN03_INFERENCE_KEY_FILE`).
   That is the headless preset: an install configured only by environment keeps working.
3. `GET /api/v1/providers` says for each role whether the value is `saved`, comes from the
   `environment`, or is `none`. `DELETE /api/v1/providers/{role}` is "reset to environment".
   A saved entry with no address switches an optional role off even if the environment names
   one.

Changes apply at once, without a restart: the new address is probed before the save returns.
A request already in flight to the old address may fail once.

### Storage

Saved values are one JSON entry in the `settings` table (key `providers`). The key is encrypted
with the app's secret key (the file that also protects camera addresses and webhook secrets;
back it up with the database). The API never returns a key, only `has_key`. A saved key is
sent only to the address it was saved with: a changed address without a new key goes without
one. No migration is needed.

## What the app asks of a provider

This is the wire contract, for anyone who serves models. Every request carries
`Authorization: Bearer <key>` when a key is set; `/health` is the only route that needs none.
The app probes `GET /health`, and on llama.cpp also `/props` and `/v1/models`, and marks the
role `ready`, `warming` or `down` ([settings](settings.md)). Nothing in the app knows how the
server was started.

Connections and health. llama-server closes a connection that has been idle for 5 seconds
(it says so in every answer: `Keep-Alive: timeout=5`). A request that arrives just then gets no
answer at all (`RemoteProtocolError`, "Server disconnected"), and the app's own 5-second health
probe meets this regularly. So the app (1) drops its own idle connections after 2 seconds,
(2) sends a request once more on a new connection when the first one failed that way, before
any answer (every GET, and every inference POST: they change nothing on the server but its
caches; a call the caller marks as not repeatable is not), and (3) does not take a slow or
failing health check as a verdict while real requests were answered in the last 10 seconds:
the server is then busy (it shares its process and the GPU between the health check and the
work), not down, and the role stays `ready` with the detail `busy: answering requests`. A role
that answers nothing, to requests and to the health check, is still `down` and its circuit
breaker opens.

- **fast** (OpenAI-style `POST /v1/chat/completions`): three messages (a system message, a user
  message holding only the picture as a `data:image/jpeg;base64,...` URL, and a user message
  with the task as JSON; only this split lets later asks of a beat reuse the picture, see
  [benchmarks/phase0-engine.md](benchmarks/phase0-engine.md)), `max_tokens: 1`,
  `cache_prompt: true`, `chat_template_kwargs: {"enable_thinking": false}`, and `model` when a
  model name is saved. The answer is read from the first token's probabilities (the option
  letter): on llama.cpp with `logit_bias` on the option letters (`top_k`,
  `post_sampling_probs`, and `/tokenize`), on any other OpenAI-style server with
  `logprobs: true` and `top_logprobs` (`OPENSPAN03_READOUT_ROUTE` chooses; `auto` probes the
  server, and the test call says which route it found). Serve it with `--jinja`, `--alias <model
  name>`, a fixed image-token count (`--image-min-tokens N --image-max-tokens N`, see
  [models.md](models.md)) and `-np` slots (the app reads the count from the server and gives
  each stream a slot).
- **fast, high detail**: the same API and requests, started with more image tokens (512).
- **deep**: the same API with `response_format: {type: json_schema}` for compiled asks and
  notes, and streaming for answers. `--sleep-idle-seconds` is fine: the first request after the
  sleep waits for the load.
- **embeddings**: `POST /v1/embeddings` (`--embedding --pooling last`, `--alias <model name>`:
  the app names each stored vector by the name the server reports). Queries carry
  Qwen3-Embedding's instruction prefix; stored notes do not.
- **perception**: the add-on's own routes (`/health`, `/v1/heatmap`, `/v1/detect`,
  `/v1/embed/text`, `/v1/embed/image`), see [perception.md](perception.md).

## Security

- **Bearer key.** Set one on every server that listens beyond the machine
  (`--api-key-file` on llama-server, `--key-file` on the perception service). The app keeps the
  key encrypted. To rotate: change it on the server, then in Settings > Models.
- **Bind address.** Servers listen on `127.0.0.1` by default. When the app is on another machine,
  bind the LAN address and allow only the app's machine to reach the ports with the firewall.
  The traffic is plain HTTP unless you put a TLS proxy in between (an `https://` address works,
  with certificate checks). `/health` answers without the key and reveals model names.
- **Model code.** Models that ship Python code (the perception add-on's TIPSv2) are checked
  against pinned hashes before they run ([perception.md](perception.md#model-snapshot)).

## Upgrading an existing install

Nothing to do. Addresses and the key file given by `OPENSPAN03_FAST_URL`, `OPENSPAN03_DEEP_URL`,
`OPENSPAN03_EMBED_URL`, `OPENSPAN03_FAST_HD_URL`, `OPENSPAN03_PERCEPTION_URL` and
`OPENSPAN03_INFERENCE_KEY_FILE` keep working and show as "environment" on the Models page. Model
servers started with the older tooling keep running from their own copy; this repository no
longer installs or updates them. A saved value wins over the environment, and "Reset to
environment" goes back. An empty `OPENSPAN03_INFERENCE_KEY_FILE` file now means "no key" (it used
to stop the app at start). The `deploy/compose.one-machine.yml` file and `tools/deploy --one-machine`
are gone: a container that must reach a server on the same machine uses the machine's address
(see above).

## What was tested with which server

llama.cpp's `llama-server` is the one server the app is built and tested against, and the only
supported one. Any other OpenAI-style server may work through the generic readout route
(`openai-logprobs`), but none has been run against this app: treat them as untested and
unsupported, and let the Test button tell you what a given server can do.

Dated 2026-12-11. "Tested" means the Test call (the same code as the button) was run against a
real server and one real decision request went through it.

| Provider | Status | What the test call reported |
|---|---|---|
| llama.cpp `llama-server` (build 12977, commit `1579b0254`, CPU image, Qwen3.5-0.8B Q4_K_M, 64 image tokens) | **Tested** (fast, deep, embeddings roles) | fast: reachable, kind `llama.cpp`, picture accepted, first-token probabilities returned, `logit-bias` route chosen, the sample question answered "yes" (94 %), thinking off. Forced `openai-logprobs` route: also passed, same answer. deep: JSON schema answered. embeddings on a server without an embedding model: failed with `no_embeddings` and the sentence on what to do |

## The test call

`POST /api/v1/providers/{role}/test` (the Test button) contacts the address from the form,
saved or not, and answers in plain words. Each step is `pass`, `warn` or `fail`; the first
failure gives a `code` and one sentence on what to do.

| Role | Checks |
|---|---|
| all language roles | the address answers; the key is accepted (`key_needed`, `key_refused`); `/v1/models` lists models; which kind of server it is (llama.cpp or generic, told by `/props`); thinking is off |
| `fast`, `fast_hd` | it accepts a picture; it returns first-token probabilities; which readout route decisions will use. One real decision request is made on a small photograph through the same code the streams use |
| `deep` | it answers in a JSON schema |
| `embed` | it returns a vector (the size is shown); what saving means for stored memory |
| `perception` | `/health`, the key, heatmaps, the detectors it lists |

Codes: `unreachable`, `timeout`, `tls`, `key_needed`, `key_refused`, `not_openai`, `no_vision`,
`image_refused`, `no_probabilities`, `request_refused`, `bad_answer`, `no_json_schema`,
`no_embeddings`, `not_perception`, `perception_failed`, `perception_loading`,
`perception_no_detector`, `not_configured`; `thinking_on` and `model_not_listed` are warnings.
Everything the server says (model names, error text) is untrusted: it is cut, stripped of
control characters and shown as text only. The one timing shown belongs to a single request
and is not a measurement.

**A pinned vector size.** With `OPENSPAN03_EMBED_DIM` set, the embeddings provider must return
vectors of that size. The test call checks it (check `size`, code `embed_size_pinned`, and no
"older notes will be re-embedded" note), the save is refused with the same reason (422) when the
server answers and says its size, and a server that is switched under the app anyway (the env
file changed, the model replaced on the server) makes `memory_vectors` `blocked` with a reason
that names the pin, instead of failing every embedding for ever. To change the size, remove
`OPENSPAN03_EMBED_DIM` (the size is then read from the server) and redeploy.

Changing the embedding model: vectors of different embedders are never compared. Older notes
keep their vectors but are found by text search only until the background pass has embedded
them again; switching back finds the old vectors again; nothing is deleted
([memory.md](memory.md#vectors-and-embedders)). The test call says so before you save.

## Address policy and threat model

Camera addresses are checked by the camera URL policy. Provider addresses are set by the
admin and usually are private or loopback addresses, so they are checked differently:

- allowed: `http` and `https`, private LAN addresses, loopback (`localhost`, `127.x`);
- refused: link-local and cloud-metadata addresses (`169.254.x`, `metadata.*`), unspecified and
  multicast addresses, a user name or password in the address, a query or fragment;
- a trailing `/v1` is dropped (the app adds `/v1/...` itself);
- a host **name** is looked up when the address is saved and again when it is tested, and the
  rules above apply to **every** address the name gives: `169.254.169.254.nip.io` is refused
  (`422 url.rejected`, the message names the name and the address it points at), a name that
  gives a private or loopback address is fine. A name that does not resolve is **saved with a
  warning** (`address_warning` in the answer of the save), not refused: a model server may be
  down when it is configured.

What this does **not** defend: the address is checked when it is saved and tested, not at
every request. A name that answers with a harmless address at that moment and another one
later (DNS rebinding) is not caught, and neither is a server that redirects to another address.
For a home install the one who sets the address is the admin; the defence is for a leaked
credential, which cannot set one (next paragraph).

Threat model line: saving, resetting or testing a provider makes the server send every frame
(a save) or a request (a test) to an address the caller names, so these three calls need a
**signed-in browser session**. An API token of either scope is refused (`403 auth.forbidden`
for a write token, `403 token.read_only` for a read token); reading (`GET /api/v1/providers`)
stays open to tokens and never shows a key. The MCP server neither offers nor needs these
calls. Keys are encrypted at rest and never returned; a test call reflects server text back to
the admin only as cleaned text.

From inside a container, `localhost` is the container itself. To reach a server on the same
machine use the machine's LAN address, or `host.docker.internal` with
`extra_hosts: ["host.docker.internal:host-gateway"]` on the `api` service.
