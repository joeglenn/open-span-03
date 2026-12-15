# Phase 0: engine benchmarks (fast model)

Measured on the inference node:
llama.cpp v1.1.1 (build `b1-1579b02`), Vulkan backend, AMD Strix Halo iGPU
(Radeon 8060S, RADV driver, unified memory), one `llama-server` per model with
`-c 8192 -fa on -ngl 999 --jinja`. Every number below was measured; anything not
measured says so. Scripts: `bench/scripts/h*.py` (stdlib only). Data: one CSV
per table in `docs/benchmarks/data/`.

**Test frames.** Eight real photographs from Wikimedia Commons, cropped and
scaled to 640x480 JPEG (parking lot, shopping carts, street dog, forklift in a
warehouse, warehouse loading, deer at night, crosswalk, cat in a living room;
licences CC0, public domain, CC BY 2.0/4.0, CC BY-SA 4.0). They are not in git.
To make every beat a new frame for the server's caches, a short unique tail is
appended after the JPEG end marker (same pixels, new bytes): the server hashes
image bytes (see H2), and its RAM prompt cache would otherwise make a repeated
test frame free.

**Shared GPU caveat.** Timing runs held the shared GPU lock, but other Phase 0
work (an accuracy evaluation on a separate server) used the same GPU without
the lock during part of the sweep. From the moment this was noticed, every H3
and H5 row records `other_gpu_busy_pct`: the GPU busy percentage in the second
before and after the run while this client sent nothing. A value above about 5
means the row was slowed by someone else and is an upper bound, not a clean
number. The qwen3.5-2b sweep, H1 and H2 ran before that load started. H5, H6
and the 64-token Docker comparison ran while it was starting; their rows carry
no busy value (the check was added later) and are consistent with the clean
qwen3.5-2b sweep within a few percent.

## H1 (0.7): first-token readout

One frame, one decision task in the Decision-4B shape (`state`, `question`,
`options[{label, key, description}]`), `max_tokens=1`, `temperature=0`. The
label probabilities are a softmax over the option letters only. Three routes:

- **a** `POST /v1/chat/completions` with `logprobs: true, top_logprobs: 20`.
- **b** same route with llama.cpp sampler fields: `logit_bias` +100 on each
  option token, `top_k` = number of options, `temperature: 1`, `top_p: 1`,
  `min_p: 0`, `post_sampling_probs: true`. The response carries `top_probs`
  (probabilities, not logprobs) over exactly the option tokens.
- **c** `POST /completion` with `prompt: {prompt_string, multimodal_data}`; the
  prompt comes from `POST /apply-template`, which emits the media marker from
  `/props` (`media_marker`, random per server start) where the image goes;
  `n_probs: 20`.

8 frames x 4 asks (yes/no and a 4-way place question) = 32 decisions per model.

| model | max abs prob diff a-b | a-c | b-c | same top label | min mass on labels (a, top 20) | 24 labels returned at top_logprobs 24 / 50 / 100 / 200 | route b, 24 options |
|---|---|---|---|---|---|---|---|
| qwen3.5-0.8b | 0.000208 | 0.0 | 0.000208 | 32/32 | 0.721 | 13 / 20 / 22 / 24 | 24 |
| qwen3.5-2b | 0.0 | 0.0 | 0.0 | 32/32 | 0.992 | 20 / 24 / 24 / 24 | 24 |
| qwen3.5-4b | 0.000002 | 0.0 | 0.000002 | 32/32 | 0.993 | 23 / 24 / 24 / 24 | 24 |
| decision-4b | 0.000001 | 0.0 | 0.000001 | 32/32 | 0.999 | 24 / 24 / 24 / 24 | 24 |

(Differences rounded to 6 decimals.)

- **The three routes agree.** Largest difference over 128 decisions: 0.0002.
- **`top_logprobs` has no cap** on this build: 20, 24, 50, 100, 1000 were all
  accepted and returned in full (100000 was accepted too). Asking for 24 does
  not cover 24 options: other tokens (`{"`, `The`, lowercase letters) take
  places in the list, so with `top_logprobs=24` only 13 to 23 of 24 letters
  came back. 50 covered all 24 for the 2B and 4B, 200 for the 0.8B. Route b
  covers every option by construction.
- **Thinking breaks the first token.** The Qwen3.5 chat template opens a
  `<think>` block unless told not to: with no switch the first token was
  reasoning text (`The`, returned in `reasoning_content`) and the mass on the
  option letters was 0.0001 or less. Each of these fixes it, with identical
  probabilities: `chat_template_kwargs: {"enable_thinking": false}`, or
  `reasoning_effort: "none"`. Adding `reasoning_format: "none"` leaves the
  empty `<think></think>` in `content` but the first sampled token is still the
  letter. Qwen3.5 family (0.8B, 2B, 4B) and decision-4b measured; Gemma 4 and LFM3 templates
  were not measured (see "Not measured").

**Recommendation.** Primary: route b (chat route, `logit_bias` + `top_k` +
`post_sampling_probs`): it always returns every option however many there
are, needs no tokens outside the options, and is the same chat request as the
portable route (prefix reuse, image handling and templates unchanged). Option
labels must be single tokens (the letters A-Z are, on Qwen3.5; check with
`/tokenize` per model). Portable fallback: route a (`logprobs` +
`top_logprobs`), with `top_logprobs` at least 50 (200 for the 0.8B) when there
are more than 20 options; report `covered_mass` and abstain under a profile
minimum. Route c gives the same numbers but needs a second round trip to
`/apply-template` and is llama.cpp only: not recommended. Send
`enable_thinking: false` in `chat_template_kwargs` on every decision request
(`reasoning_effort: "none"` works as well on this build).

Golden fixtures (real responses, images replaced by a 64x48 CC0 fixture):
`backend/tests/fixtures/llama/`. Data: `data/h1_readout.csv`.

## H2 (0.8): image-prefix reuse on one slot

qwen3.5-2b, one slot, `cache_prompt: true`, 640x480 frames at the default
image setting (64 to 256 tokens; these frames use 236). Three frames per case,
every frame new. "first" is the ask that brings a new frame, "later" every
following ask on the same frame. Times are wall-clock at the client.

| layout | asks | first: prompt_n | first ms | later: prompt_n | later: cache_n | later ms | beat ms (median) |
|---|---|---|---|---|---|---|---|
| inline: `user[image, task]` | 2 | 303 | 197 | 308 | 46 | 194 | 390 |
| inline | 4 | 303 | 202 | 308 | 46 | 197 | 793 |
| inline | 8 | 303 | 203 | 306 | 46 | 195 | 1576 |
| **split: `user[image]`, `user[task]`** | 2 | 308 | 215 | 72 | 287 | 56 | 270 |
| **split** | 4 | 308 | 215 | 72 | 287 | 55 | 386 |
| **split** | 8 | 308 | 217 | 70 | 287 | 56 | 595 |
| textfirst: `user[task, image]` | 2 | 303 | 196 | 308 | 46 | 196 | 392 |
| textfirst | 4 | 303 | 196 | 308 | 46 | 197 | 796 |
| textfirst | 8 | 303 | 196 | 306 | 46 | 198 | 1594 |

**H2 holds, but only with the split layout.** Qwen3.5 is a hybrid model
(recurrent layers plus attention): its state cannot be rolled back to an
arbitrary token, so the server reuses a cached prompt only up to a saved
*context checkpoint*. This build saves checkpoints at the start of the last
user message (and a few tokens before the end of the prompt), never inside or
right after an image. With the image and the task in the same user message the
only reusable point is the end of the system prompt (46 tokens), so every ask
pays the full image again. Putting the image in its own user message and the
task in a second user message moves a checkpoint to just after the image:
later asks then evaluate only the task (about 70 tokens, 55 ms instead of
200 ms). Putting the task after the image inside one message is not enough.

What must stay identical (split layout, second ask on the same frame):

| change before the second ask | prompt_n | cache_n | ms |
|---|---|---|---|
| nothing (same system prompt, same image bytes) | 72 | 287 | 55 |
| system prompt changed | 362 | 0 | 241 |
| same pixels, different bytes (JPEG with a trailing byte added) | 313 | 46 | 219 |
| another frame in between, then back to the first | 72 | 287 | 62 |
| slot erased (`/slots/0?action=erase`), then the same frame | 70 | 287 | 53 |

- The system prompt and every message before the task must be byte-identical,
  and the image must be the same bytes (the cache key is a hash of the bytes,
  not of the pixels). Re-encoding a frame breaks reuse.
- The server also keeps old prompts in a RAM cache (`--cache-ram`, default
  8192 MiB) and restores them into the slot: returning to an older frame or
  reusing an erased slot is a hit. Benchmarks must therefore use new bytes for
  every beat (done here), or they measure the cache instead of the model.

**Cost of a new frame** (same model, 236 image tokens, slot erased, median of
5): prompt 308 tokens in 198 ms server time. A text-only prompt of 351 tokens
takes 98 ms (0.28 ms per token), so prefill of 308 tokens is about 86 ms and
vision encoding about 112 ms. This split is estimated by subtraction, not read
from the server (the build does not log encode time at the default log level).
Data: `data/h2_prefix.csv`.

## 0.6: load table

Started with `-c 8192 -np 1 --image-min-tokens 64 --image-max-tokens 256`.
Load = start command to `/health` 200; cold start = start command to the
first decision answer. GPU memory is the change in the driver's GTT counter
(the iGPU allocates from system memory through GTT; the VRAM carve-out moved
by under 200 MiB for every model). Median of 3 starts for
qwen3.5-2b, one start for the others. Image tokens are the tokens one 640x480
frame takes with `--image-min-tokens N --image-max-tokens N`, wrapper tokens
included, measured from `prompt_n`.

| model | licence | GGUF arch | loads | load s | cold start to first answer s | RSS MiB | GPU (GTT) MiB | img tokens @64 | @128 | @256 | thinking |
|---|---|---|---|---|---|---|---|---|---|---|---|
| qwen3.5-0.8b | Apache-2.0 | qwen35 | yes | 0.82 | 0.96 | 393 | 1012 | 56 | 119 | 236 | on by default; off with `enable_thinking: false` or `reasoning_effort: none` |
| qwen3.5-2b | Apache-2.0 | qwen35 | yes | 0.92 | 1.17 | 395 | 2398 | 56 | 119 | 236 | on by default; off with `enable_thinking: false` or `reasoning_effort: none` |
| qwen3.5-4b | Apache-2.0 | qwen35 | yes | 1.23 | 1.64 | 621 | 4279 | 56 | 119 | 236 | on by default; off with `enable_thinking: false` or `reasoning_effort: none` |
| decision-0.8b | Apache-2.0 | qwen35 | not tested |  |  |  |  |  |  |  |  |
| decision-4b | Apache-2.0 | qwen35 | yes | 1.54 | 1.94 | 620 | 4111 | 56 | 119 | 236 | on by default; off with `enable_thinking: false` or `reasoning_effort: none` |
| gemma-4-e2b | Apache-2.0 | gemma4 | not tested |  |  |  |  |  |  |  |  |
| gemma-4-e4b | Apache-2.0 | gemma4 | not tested |  |  |  |  |  |  |  |  |
| lfm3-vl-2b | other (LFM 1.0) | lfm3 | not tested |  |  |  |  |  |  |  |  |
| qwen3.5-4b-heretic | Apache-2.0 | qwen35 | not tested |  |  |  |  |  |  |  |  |

- All measured candidates loaded on the pinned build. GGUF architecture
  `qwen35` for Qwen3.5 and the Decision models (a fine-tune of Qwen3.5 that
  uses Qwen3.5's projector). The Decision models are not "native decision
  models" for this build (`/v1/models` reports output `text`; `/v1/systemone` answers 501); they are served as ordinary
  chat models.
- Chat template quirk (Qwen3.5 family, Decision included): thinking is on by
  default; see H1 for the switch. The server warns that Qwen-VL models want
  1024 image tokens for grounding; decisions here use 56 to 236.

## H3 (0.9): latency per beat

*Upper bound taken under load: this GPU was shared with other work. The idle-GPU measurement is in [latency-idle.md](latency-idle.md); where the two differ, use that one.*

A beat = one new frame + N asks on the stream's slot (split layout from H2,
route a). Beats run back to back for 30 beats per stream after 2 warm-up
beats; with S slots, S streams run at once, one per slot (`-np S`). p50/p95
are per beat; beats/s is the sustained total over all streams. `joint` is the
fallback: one request per beat with `response_format` json_schema answering all
N asks (output: a JSON object of letters), measured at one slot.

| model | image tokens (setting / measured) | mode | slots | asks | beats | p50 ms | p95 ms | beats/s (all streams) | other GPU busy % |
|---|---|---|---|---|---|---|---|---|---|
| qwen3.5-0.8b | 64 / 56 | split | 1 | 1 | 30 | 82.1 | 84.7 | 12.196 | 31.7 |
| qwen3.5-0.8b | 64 / 56 | split | 1 | 4 | 30 | 283.5 | 352.6 | 3.551 | 86.6 |
| qwen3.5-0.8b | 64 / 56 | split | 1 | 8 | 30 | 358.7 | 510.4 | 2.629 | 45.7 |
| qwen3.5-0.8b | 64 / 56 | split | 2 | 1 | 60 | 131.4 | 249.0 | 14.036 | 41.9 |
| qwen3.5-0.8b | 64 / 56 | split | 2 | 4 | 60 | 287.3 | 350.1 | 6.753 | 50.7 |
| qwen3.5-0.8b | 64 / 56 | split | 2 | 8 | 60 | 501.5 | 812.7 | 3.536 | 77.5 |
| qwen3.5-0.8b | 64 / 56 | split | 4 | 1 | 120 | 235.2 | 245.2 | 17.458 | 42.1 |
| qwen3.5-0.8b | 64 / 56 | split | 4 | 4 | 120 | 483.1 | 493.4 | 8.379 | 42.0 |
| qwen3.5-0.8b | 64 / 56 | split | 4 | 8 | 120 | 832.7 | 960.8 | 4.792 | 58.4 |
| qwen3.5-0.8b | 64 / 56 | joint | 1 | 1 | 30 | 189.0 | 288.5 | 4.831 | 56.7 |
| qwen3.5-0.8b | 64 / 56 | joint | 1 | 4 | 30 | 312.2 | 470.6 | 2.907 | 49.2 |
| qwen3.5-0.8b | 64 / 56 | joint | 1 | 8 | 30 | 480.8 | 746.3 | 1.873 | 81.8 |
| qwen3.5-0.8b | 128 / 119 | split | 1 | 1 | 30 | 98.8 | 103.4 | 10.111 | 37.9 |
| qwen3.5-0.8b | 128 / 119 | split | 1 | 4 | 30 | 223.1 | 245.1 | 4.412 | 37.2 |
| qwen3.5-0.8b | 128 / 119 | split | 1 | 8 | 30 | 378.1 | 397.8 | 2.624 | 35.1 |
| qwen3.5-0.8b | 128 / 119 | split | 2 | 1 | 60 | 169.3 | 173.9 | 11.811 | 40.3 |
| qwen3.5-0.8b | 128 / 119 | split | 2 | 4 | 60 | 342.2 | 360.8 | 5.898 | 42.5 |
| qwen3.5-0.8b | 128 / 119 | split | 2 | 8 | 60 | 533.2 | 596.1 | 3.71 | 46.7 |
| qwen3.5-0.8b | 128 / 119 | split | 4 | 1 | 120 | 306.7 | 346.8 | 12.854 | 38.9 |
| qwen3.5-0.8b | 128 / 119 | split | 4 | 4 | 120 | 537.1 | 603.5 | 7.298 | 55.7 |
| qwen3.5-0.8b | 128 / 119 | split | 4 | 8 | 120 | 872.8 | 896.9 | 4.625 | 41.6 |
| qwen3.5-0.8b | 128 / 119 | joint | 1 | 1 | 30 | 205.7 | 218.2 | 4.798 | 44.9 |
| qwen3.5-0.8b | 128 / 119 | joint | 1 | 4 | 30 | 298.4 | 354.7 | 3.229 | 54.2 |
| qwen3.5-0.8b | 128 / 119 | joint | 1 | 8 | 30 | 494.4 | 567.7 | 1.99 | 51.1 |
| qwen3.5-0.8b | 256 / 236 | split | 1 | 1 | 30 | 120.6 | 149.7 | 8.107 | 41.3 |
| qwen3.5-0.8b | 256 / 236 | split | 1 | 4 | 30 | 245.5 | 270.1 | 3.987 | 39.3 |
| qwen3.5-0.8b | 256 / 236 | split | 1 | 8 | 30 | 406.4 | 445.8 | 2.421 | 39.2 |
| qwen3.5-0.8b | 256 / 236 | split | 2 | 1 | 60 | 206.2 | 235.9 | 9.556 | 45.3 |
| qwen3.5-0.8b | 256 / 236 | split | 2 | 4 | 60 | 374.9 | 419.6 | 5.286 | 50.1 |
| qwen3.5-0.8b | 256 / 236 | split | 2 | 8 | 60 | 589.0 | 666.2 | 3.339 | 44.7 |
| qwen3.5-0.8b | 256 / 236 | split | 4 | 1 | 120 | 373.2 | 455.4 | 10.359 | 44.4 |
| qwen3.5-0.8b | 256 / 236 | split | 4 | 4 | 120 | 627.8 | 698.5 | 6.263 | 50.5 |
| qwen3.5-0.8b | 256 / 236 | split | 4 | 8 | 120 | 971.3 | 1031.0 | 4.119 | 42.0 |
| qwen3.5-0.8b | 256 / 236 | joint | 1 | 1 | 30 | 226.2 | 262.5 | 4.322 | 41.3 |
| qwen3.5-0.8b | 256 / 236 | joint | 1 | 4 | 30 | 321.5 | 363.6 | 3.045 | 54.7 |
| qwen3.5-0.8b | 256 / 236 | joint | 1 | 8 | 30 | 517.8 | 558.8 | 1.92 | 67.7 |
| qwen3.5-2b | 64 / 56 | split | 1 | 1 | 30 | 123.9 | 128.0 | 8.058 | n/a (before check) |
| qwen3.5-2b | 64 / 56 | split | 1 | 4 | 30 | 305.8 | 317.0 | 3.264 | n/a (before check) |
| qwen3.5-2b | 64 / 56 | split | 1 | 8 | 30 | 488.0 | 510.2 | 2.039 | n/a (before check) |
| qwen3.5-2b | 64 / 56 | split | 2 | 1 | 60 | 208.4 | 215.0 | 9.569 | n/a (before check) |
| qwen3.5-2b | 64 / 56 | split | 2 | 4 | 60 | 467.5 | 495.3 | 4.237 | n/a (before check) |
| qwen3.5-2b | 64 / 56 | split | 2 | 8 | 60 | 788.1 | 800.2 | 2.566 | n/a (before check) |
| qwen3.5-2b | 64 / 56 | split | 4 | 1 | 120 | 373.8 | 378.0 | 10.813 | n/a (before check) |
| qwen3.5-2b | 64 / 56 | split | 4 | 4 | 120 | 760.1 | 775.9 | 5.268 | n/a (before check) |
| qwen3.5-2b | 64 / 56 | split | 4 | 8 | 120 | 1233.9 | 1265.2 | 3.253 | n/a (before check) |
| qwen3.5-2b | 64 / 56 | joint | 1 | 1 | 30 | 246.7 | 251.3 | 4.071 | n/a (before check) |
| qwen3.5-2b | 64 / 56 | joint | 1 | 4 | 30 | 482.8 | 492.9 | 2.064 | n/a (before check) |
| qwen3.5-2b | 64 / 56 | joint | 1 | 8 | 30 | 830.1 | 843.4 | 1.207 | n/a (before check) |
| qwen3.5-2b | 128 / 119 | split | 1 | 1 | 30 | 163.4 | 166.1 | 6.11 | n/a (before check) |
| qwen3.5-2b | 128 / 119 | split | 1 | 4 | 30 | 349.1 | 363.8 | 2.85 | n/a (before check) |
| qwen3.5-2b | 128 / 119 | split | 1 | 8 | 30 | 553.4 | 584.4 | 1.804 | n/a (before check) |
| qwen3.5-2b | 128 / 119 | split | 2 | 1 | 60 | 286.0 | 290.1 | 6.985 | n/a (before check) |
| qwen3.5-2b | 128 / 119 | split | 2 | 4 | 60 | 545.9 | 583.6 | 3.652 | n/a (before check) |
| qwen3.5-2b | 128 / 119 | split | 2 | 8 | 60 | 864.5 | 896.1 | 2.308 | n/a (before check) |
| qwen3.5-2b | 128 / 119 | split | 4 | 1 | 120 | 533.6 | 552.8 | 7.469 | n/a (before check) |
| qwen3.5-2b | 128 / 119 | split | 4 | 4 | 120 | 917.0 | 931.9 | 4.38 | n/a (before check) |
| qwen3.5-2b | 128 / 119 | split | 4 | 8 | 120 | 1392.9 | 1573.5 | 2.854 | n/a (before check) |
| qwen3.5-2b | 128 / 119 | joint | 1 | 1 | 30 | 290.7 | 296.8 | 3.435 | n/a (before check) |
| qwen3.5-2b | 128 / 119 | joint | 1 | 4 | 30 | 522.9 | 536.6 | 1.912 | n/a (before check) |
| qwen3.5-2b | 128 / 119 | joint | 1 | 8 | 30 | 873.3 | 887.4 | 1.148 | n/a (before check) |
| qwen3.5-2b | 256 / 236 | split | 1 | 1 | 30 | 217.9 | 221.1 | 4.592 | n/a (before check) |
| qwen3.5-2b | 256 / 236 | split | 1 | 4 | 30 | 401.9 | 419.2 | 2.474 | n/a (before check) |
| qwen3.5-2b | 256 / 236 | split | 1 | 8 | 30 | 620.7 | 648.2 | 1.61 | n/a (before check) |
| qwen3.5-2b | 256 / 236 | split | 2 | 1 | 60 | 391.9 | 395.3 | 5.135 | n/a (before check) |
| qwen3.5-2b | 256 / 236 | split | 2 | 4 | 60 | 663.2 | 952.6 | 2.871 | n/a (before check) |
| qwen3.5-2b | 256 / 236 | split | 2 | 8 | 60 | 976.0 | 1006.7 | 2.046 | n/a (before check) |
| qwen3.5-2b | 256 / 236 | split | 4 | 1 | 120 | 748.3 | 1154.2 | 5.086 | n/a (before check) |
| qwen3.5-2b | 256 / 236 | split | 4 | 4 | 120 | 1131.7 | 1202.8 | 3.532 | n/a (before check) |
| qwen3.5-2b | 256 / 236 | split | 4 | 8 | 120 | 1601.5 | 1648.5 | 2.487 | n/a (before check) |
| qwen3.5-2b | 256 / 236 | joint | 1 | 1 | 30 | 342.9 | 363.5 | 2.897 | n/a (before check) |
| qwen3.5-2b | 256 / 236 | joint | 1 | 4 | 30 | 570.3 | 580.0 | 1.749 | n/a (before check) |
| qwen3.5-2b | 256 / 236 | joint | 1 | 8 | 30 | 921.0 | 938.5 | 1.089 | n/a (before check) |
| qwen3.5-4b | 64 / 56 | split | 1 | 1 | 30 | 227.1 | 231.7 | 4.406 | 44.1 |
| qwen3.5-4b | 64 / 56 | split | 1 | 4 | 30 | 579.8 | 618.9 | 1.714 | 52.9 |
| qwen3.5-4b | 64 / 56 | split | 1 | 8 | 30 | 1018.7 | 1093.1 | 0.987 | 47.5 |
| qwen3.5-4b | 64 / 56 | split | 2 | 1 | 60 | 390.9 | 472.0 | 4.968 | 52.4 |
| qwen3.5-4b | 64 / 56 | split | 2 | 4 | 60 | 1034.4 | 1112.4 | 1.92 | 65.9 |
| qwen3.5-4b | 64 / 56 | split | 2 | 8 | 60 | 1943.2 | 2013.4 | 1.038 | 47.7 |
| qwen3.5-4b | 64 / 56 | split | 4 | 1 | 120 | 804.8 | 1118.8 | 4.747 | 59.8 |
| qwen3.5-4b | 64 / 56 | split | 4 | 4 | 120 | 2047.9 | 2258.8 | 1.95 | 56.5 |
| qwen3.5-4b | 64 / 56 | split | 4 | 8 | 120 | 3676.2 | 4373.2 | 1.083 | 67.1 |
| qwen3.5-4b | 64 / 56 | joint | 1 | 1 | 30 | 432.0 | 490.1 | 2.271 | 53.3 |
| qwen3.5-4b | 64 / 56 | joint | 1 | 4 | 30 | 966.8 | 1066.7 | 1.016 | 63.7 |
| qwen3.5-4b | 64 / 56 | joint | 1 | 8 | 30 | 1756.8 | 2152.7 | 0.558 | 67.2 |
| qwen3.5-4b | 128 / 119 | split | 1 | 1 | 30 | 277.6 | 401.2 | 3.405 | 50.2 |
| qwen3.5-4b | 128 / 119 | split | 1 | 4 | 30 | 648.9 | 959.4 | 1.425 | 84.6 |
| qwen3.5-4b | 128 / 119 | split | 1 | 8 | 30 | 1567.4 | 1808.2 | 0.631 | 68.8 |
| qwen3.5-4b | 128 / 119 | split | 2 | 1 | 60 | 555.9 | 643.0 | 3.583 | 95.4 |
| qwen3.5-4b | 128 / 119 | split | 2 | 4 | 60 | 1132.2 | 1398.5 | 1.698 | 84.6 |
| qwen3.5-4b | 128 / 119 | split | 2 | 8 | 60 | 1910.8 | 2248.9 | 1.014 | 37.7 |
| qwen3.5-4b | 128 / 119 | split | 4 | 1 | 120 | 929.0 | 965.7 | 4.206 | 47.9 |
| qwen3.5-4b | 128 / 119 | split | 4 | 4 | 120 | 2137.6 | 2827.0 | 1.749 | 39.2 |
| qwen3.5-4b | 128 / 119 | split | 4 | 8 | 120 | 3474.4 | 4041.5 | 1.114 | 32.8 |
| qwen3.5-4b | 128 / 119 | joint | 1 | 1 | 30 | 778.8 | 825.4 | 1.359 | 69.3 |
| qwen3.5-4b | 128 / 119 | joint | 1 | 4 | 30 | 1333.8 | 1597.8 | 0.727 | 96.0 |
| qwen3.5-4b | 128 / 119 | joint | 1 | 8 | 30 | 1907.5 | 2168.9 | 0.511 | 92.7 |
| qwen3.5-4b | 256 / 236 | split | 1 | 1 | 30 | 355.6 | 361.5 | 2.807 | 50.6 |
| qwen3.5-4b | 256 / 236 | split | 1 | 4 | 30 | 723.6 | 740.2 | 1.383 | 44.1 |
| qwen3.5-4b | 256 / 236 | split | 1 | 8 | 30 | 1470.7 | 1803.9 | 0.706 | 39.9 |
| qwen3.5-4b | 256 / 236 | split | 2 | 1 | 60 | 785.5 | 888.1 | 2.627 | 51.5 |
| qwen3.5-4b | 256 / 236 | split | 2 | 4 | 60 | 1289.6 | 1673.2 | 1.418 | 42.7 |
| qwen3.5-4b | 256 / 236 | split | 2 | 8 | 60 | 2119.7 | 3114.4 | 0.855 | 43.6 |
| qwen3.5-4b | 256 / 236 | joint | 1 | 1 | 30 | 564.9 | 826.3 | 1.596 | 60.9 |
| qwen3.5-4b | 256 / 236 | joint | 1 | 4 | 30 | 1094.9 | 1595.5 | 0.824 | 61.4 |
| qwen3.5-4b | 256 / 236 | joint | 1 | 8 | 30 | 2355.6 | 2693.9 | 0.438 | 61.0 |
| decision-4b | 64 / 56 | split | 1 | 1 | 30 | 226.3 | 388.0 | 3.624 | 91.8 |
| decision-4b | 64 / 56 | split | 1 | 4 | 30 | 957.1 | 1070.8 | 1.1 | 87.1 |
| decision-4b | 64 / 56 | split | 1 | 8 | 30 | 1453.5 | 1629.7 | 0.768 | 92.1 |
| decision-4b | 64 / 56 | split | 4 | 1 | 120 | 740.8 | 1131.7 | 5.121 | 42.9 |
| decision-4b | 64 / 56 | split | 4 | 4 | 120 | 1901.7 | 2223.6 | 2.063 | 47.1 |
| decision-4b | 64 / 56 | split | 4 | 8 | 120 | 3296.2 | 3741.7 | 1.193 | 43.9 |
| decision-4b | 64 / 56 | joint | 1 | 1 | 30 | 363.1 | 527.1 | 2.598 | 92.4 |
| decision-4b | 64 / 56 | joint | 1 | 4 | 30 | 770.5 | 965.5 | 1.245 | 80.7 |
| decision-4b | 64 / 56 | joint | 1 | 8 | 30 | 1350.2 | 1998.6 | 0.658 | 69.6 |
| decision-4b | 128 / 119 | split | 1 | 1 | 30 | 269.7 | 433.5 | 3.337 | 49.8 |
| decision-4b | 128 / 119 | split | 1 | 4 | 30 | 628.5 | 909.2 | 1.464 | 52.8 |
| decision-4b | 128 / 119 | split | 1 | 8 | 30 | 1113.5 | 1351.6 | 0.872 | 66.9 |
| decision-4b | 128 / 119 | joint | 1 | 1 | 30 | 413.4 | 485.8 | 2.36 | 48.6 |
| decision-4b | 128 / 119 | joint | 1 | 4 | 30 | 819.2 | 1169.5 | 1.124 | 73.3 |
| decision-4b | 128 / 119 | joint | 1 | 8 | 30 | 1367.6 | 1724.5 | 0.68 | 83.0 |
| decision-4b | 256 / 236 | split | 1 | 1 | 30 | 353.8 | 545.4 | 2.609 | 53.9 |
| decision-4b | 256 / 236 | split | 1 | 4 | 30 | 735.4 | 1126.6 | 1.198 | 62.1 |
| decision-4b | 256 / 236 | split | 1 | 8 | 30 | 1368.7 | 1720.0 | 0.715 | 40.7 |
| decision-4b | 256 / 236 | joint | 1 | 1 | 30 | 703.1 | 798.8 | 1.5 | 93.3 |
| decision-4b | 256 / 236 | joint | 1 | 4 | 30 | 1257.0 | 1368.8 | 0.851 | 90.2 |
| decision-4b | 256 / 236 | joint | 1 | 8 | 30 | 1495.1 | 1751.7 | 0.646 | 60.6 |

Reading the table:

- **qwen3.5-2b (clean run).** One stream, 4 asks: p50 306 ms / p95 317 ms at
  64 image tokens (3.3 beats/s), 349 / 364 ms at 128 (2.9/s), 402 / 419 ms at
  256 (2.5/s). The first ask of a beat costs about the whole image (124, 163,
  218 ms); each later ask adds about 55 to 60 ms (the task text, about 70
  tokens). 8 asks: 488 to 621 ms.
- **More slots raise throughput, not latency.** With 4 streams at 64 tokens
  the server sustains 5.3 beats/s of 4 asks in total (1.3/s per stream) at
  p50 760 ms. The GPU is shared, so per-stream latency grows with streams.
- **Joint request (fallback) is slower** than per-ask readout with prefix
  reuse: 483 ms vs 306 ms for 4 asks at 64 tokens, because it generates about
  10 output tokens per ask. It also gives no probabilities.
- Rows with a high "other GPU busy %" were slowed by unlocked work on the same
  GPU and are upper bounds: every qwen3.5-0.8b, qwen3.5-4b and decision-4b
  row. qwen3.5-0.8b still reached 82 ms per 1-ask beat and 224 to 284 ms per
  4-ask beat under that load; the 4B models need 580 ms and more for 4 asks
  under the same load.

### Native build vs the official Docker image

*Upper bound taken under load: this GPU was shared with other work. The idle-GPU measurement is in [latency-idle.md](latency-idle.md); where the two differ, use that one.*

Same tag (`ghcr.io/ggml-org/llama.cpp:server-vulkan-v1.1.1`, same commit
`1579b02`), the image sees the GPU through `/dev/dri` (RADV STRIX_HALO),
same flags, port 8105. qwen3.5-2b, 64 image tokens, one slot, two alternating
runs of 30 beats each.

| image tokens | asks | native p50 ms (run 1/2) | docker p50 ms (run 1/2) | native beats/s | docker beats/s | docker vs native (p50) |
|---|---|---|---|---|---|---|
| 64 | 1 | 124/122 | 123/151 | 8.16 | 7.09 | +11.4% |
| 64 | 4 | 314/280 | 316/286 | 3.36 | 3.28 | +1.4% |
| 64 | 8 | 512/469 | 545/479 | 2.04 | 1.93 | +4.4% |

Within 10% at 4 and 8 asks; the one-ask difference comes from a single
docker run (151 ms against 123 ms in its other run), which overlapped with
unlocked GPU work. Verdict: the Docker image is within 10% of native at 64
image tokens. The 256-token comparison was run while another job kept the GPU
88 to 94% busy, so it is not valid and is not reported.

## H5 (0.12): context policies

*Upper bound taken under load: this GPU was shared with other work. The idle-GPU measurement is in [latency-idle.md](latency-idle.md); where the two differ, use that one.*

qwen3.5-2b, one slot, split layout, 30 beats after the window is full. `frame`
= current frame only, `pair` = previous + current, `strip4`/`strip8` = the last
4/8 frames, oldest first, in one user message. Image setting: default
(64-256, 236 tokens per frame) and fixed 64 (56 tokens). `cache-reuse-256` =
the server started with `--cache-reuse 256` and requests sending
`n_cache_reuse: 256`.

| server | policy | frames | asks | first ask prompt_n | first ask cache_n | later asks prompt_n | first ask ms | beat p50 ms | beat p95 ms | beats/s |
|---|---|---|---|---|---|---|---|---|---|---|
| default | frame | 1 | 1 | 308.0 | 46.0 |  | 218.6 | 218.6 | 223.2 | 4.571 |
| default | frame | 1 | 4 | 308.0 | 46.0 | 72.0 | 213.9 | 404.4 | 419.3 | 2.458 |
| default | pair | 2 | 1 | 544.0 | 46.0 |  | 364.8 | 364.8 | 368.6 | 2.744 |
| default | pair | 2 | 4 | 544.0 | 46.0 | 72.0 | 367.3 | 565.0 | 583.3 | 1.765 |
| default | strip4 | 4 | 1 | 1016.0 | 46.0 |  | 664.2 | 664.2 | 674.5 | 1.503 |
| default | strip4 | 4 | 4 | 1016.0 | 46.0 | 72.0 | 663.5 | 907.3 | 920.3 | 1.104 |
| default | strip8 | 8 | 1 | 1960.0 | 46.0 |  | 1285.5 | 1285.5 | 1289.7 | 0.778 |
| default | strip8 | 8 | 4 | 1960.0 | 46.0 | 72.0 | 1262.9 | 1599.0 | 1626.7 | 0.624 |
| img64 | frame | 1 | 1 | 128.0 | 46.0 |  | 123.6 | 123.6 | 129.8 | 8.173 |
| img64 | frame | 1 | 4 | 128.0 | 46.0 | 72.0 | 116.5 | 293.8 | 310.7 | 3.409 |
| img64 | pair | 2 | 1 | 184.0 | 46.0 |  | 181.9 | 181.9 | 186.3 | 5.488 |
| img64 | pair | 2 | 4 | 184.0 | 46.0 | 72.0 | 175.9 | 363.5 | 383.6 | 2.726 |
| img64 | strip4 | 4 | 1 | 296.0 | 46.0 |  | 298.0 | 298.0 | 306.8 | 3.356 |
| img64 | strip4 | 4 | 4 | 296.0 | 46.0 | 72.0 | 280.2 | 480.0 | 497.3 | 2.083 |
| img64 | strip8 | 8 | 1 | 520.0 | 46.0 |  | 531.0 | 531.0 | 534.4 | 1.885 |
| img64 | strip8 | 8 | 4 | 520.0 | 46.0 | 72.0 | 500.8 | 753.4 | 759.9 | 1.327 |
| cache-reuse-256 | frame | 1 | 1 | 308.0 | 46.0 |  | 210.8 | 210.8 | 303.4 | 4.446 |
| cache-reuse-256 | frame | 1 | 4 | 308.0 | 46.0 | 72.0 | 213.5 | 403.0 | 418.2 | 2.474 |
| cache-reuse-256 | pair | 2 | 1 | 544.0 | 46.0 |  | 364.0 | 364.0 | 368.6 | 2.744 |
| cache-reuse-256 | pair | 2 | 4 | 544.0 | 46.0 | 72.0 | 367.9 | 565.6 | 582.3 | 1.766 |
| cache-reuse-256 | strip4 | 4 | 1 | 1016.0 | 46.0 |  | 663.4 | 663.4 | 672.5 | 1.506 |
| cache-reuse-256 | strip4 | 4 | 4 | 1016.0 | 46.0 | 72.0 | 663.1 | 903.6 | 920.0 | 1.106 |
| cache-reuse-256 | strip8 | 8 | 1 | 1960.0 | 46.0 |  | 1281.9 | 1281.9 | 1284.0 | 0.781 |
| cache-reuse-256 | strip8 | 8 | 4 | 1960.0 | 46.0 | 72.0 | 1258.1 | 1602.4 | 1610.4 | 0.624 |
| default | frame | 1 | 1 | 308.0 | 46.0 |  | 218.6 | 218.6 | 223.2 | 4.571 |
| default | frame | 1 | 4 | 308.0 | 46.0 | 72.0 | 213.9 | 404.4 | 419.3 | 2.458 |
| default | pair | 2 | 1 | 544.0 | 46.0 |  | 364.8 | 364.8 | 368.6 | 2.744 |
| default | pair | 2 | 4 | 544.0 | 46.0 | 72.0 | 367.3 | 565.0 | 583.3 | 1.765 |
| default | strip4 | 4 | 1 | 1016.0 | 46.0 |  | 664.2 | 664.2 | 674.5 | 1.503 |
| default | strip4 | 4 | 4 | 1016.0 | 46.0 | 72.0 | 663.5 | 907.3 | 920.3 | 1.104 |
| default | strip8 | 8 | 1 | 1960.0 | 46.0 |  | 1285.5 | 1285.5 | 1289.7 | 0.778 |
| default | strip8 | 8 | 4 | 1960.0 | 46.0 | 72.0 | 1262.9 | 1599.0 | 1626.7 | 0.624 |
| img64 | frame | 1 | 1 | 128.0 | 46.0 |  | 123.6 | 123.6 | 129.8 | 8.173 |
| img64 | frame | 1 | 4 | 128.0 | 46.0 | 72.0 | 116.5 | 293.8 | 310.7 | 3.409 |
| img64 | pair | 2 | 1 | 184.0 | 46.0 |  | 181.9 | 181.9 | 186.3 | 5.488 |
| img64 | pair | 2 | 4 | 184.0 | 46.0 | 72.0 | 175.9 | 363.5 | 383.6 | 2.726 |
| img64 | strip4 | 4 | 1 | 296.0 | 46.0 |  | 298.0 | 298.0 | 306.8 | 3.356 |
| img64 | strip4 | 4 | 4 | 296.0 | 46.0 | 72.0 | 280.2 | 480.0 | 497.3 | 2.083 |
| img64 | strip8 | 8 | 1 | 520.0 | 46.0 |  | 531.0 | 531.0 | 534.4 | 1.885 |
| img64 | strip8 | 8 | 4 | 520.0 | 46.0 | 72.0 | 500.8 | 753.4 | 759.9 | 1.327 |
| cache-reuse-256 | frame | 1 | 1 | 308.0 | 46.0 |  | 210.8 | 210.8 | 303.4 | 4.446 |
| cache-reuse-256 | frame | 1 | 4 | 308.0 | 46.0 | 72.0 | 213.5 | 403.0 | 418.2 | 2.474 |
| cache-reuse-256 | pair | 2 | 1 | 544.0 | 46.0 |  | 364.0 | 364.0 | 368.6 | 2.744 |
| cache-reuse-256 | pair | 2 | 4 | 544.0 | 46.0 | 72.0 | 367.9 | 565.6 | 582.3 | 1.766 |
| cache-reuse-256 | strip4 | 4 | 1 | 1016.0 | 46.0 |  | 663.4 | 663.4 | 672.5 | 1.506 |
| cache-reuse-256 | strip4 | 4 | 4 | 1016.0 | 46.0 | 72.0 | 663.1 | 903.6 | 920.0 | 1.106 |
| cache-reuse-256 | strip8 | 8 | 1 | 1960.0 | 46.0 |  | 1281.9 | 1281.9 | 1284.0 | 0.781 |
| cache-reuse-256 | strip8 | 8 | 4 | 1960.0 | 46.0 | 72.0 | 1258.1 | 1602.4 | 1610.4 | 0.624 |

- Every beat re-encodes every frame of the window: `cache_n` of the first ask
  is 46 (system prompt only) for every policy. A sliding window changes the
  first image, so nothing after the system prompt matches the cached prompt.
  Cost grows about linearly: 0.65 ms per prompt token, i.e. a strip of 8 costs
  8 frames.
- `--cache-reuse` does nothing here: the server disables it when a projector
  is loaded and for this model's memory type, and logs `cache reuse is not
  supported - ignoring n_cache_reuse = 256` for each request. The numbers
  match the default server within noise.
- **Recommended default policy: `frame`.** Use `pair` only for asks that need
  motion (at 64 tokens it costs +70 ms per beat for 4 asks); `strip` only for
  window asks at a low cadence and at 64 tokens per frame (strip8 at 64 tokens
  = 753 ms per 4-ask beat, 1.3 beats/s; at 236 tokens 1.6 s). A strip should
  be sent as its own request, not mixed with frame asks, because it does not
  share the frame asks' prefix.

## H6 (0.13): lifecycle of the fast server

qwen3.5-2b, `--sleep-idle-seconds 10`, three runs:

| asleep after s | GTT awake MiB | GTT asleep MiB | released MiB | RSS awake MiB | RSS asleep MiB | decision awake ms | first decision after wake ms | next decision ms |
|---|---|---|---|---|---|---|---|---|
| 10.0 | 18109 | 15738 | 2371 | 402 | 404 | 221.8 | 1048.3 | 218.1 |
| 10.1 | 18109 | 15738 | 2371 | 454 | 454 | 206.1 | 1025.2 | 202.9 |
| 10.0 | 18109 | 15738 | 2371 | 489 | 489 | 204.2 | 1020.8 | 201.9 |

- Cold start of qwen3.5-2b from nothing to the first answer: about 1.2 s
  (0.9 s to `/health`, then 250 ms for the first decision, slightly slower
  than the 222 ms warm). Files were in the page cache; a cold disk was not
  measured.
- `--sleep-idle-seconds 10`: the server reported `is_sleeping` 10.0 s after
  the last request, released 2371 MiB of GTT (all of the model's GPU memory),
  and kept its process (RSS unchanged, about 400 to 490 MiB). The next
  decision took 1.02 to 1.05 s (wake + reload + answer), the one after it
  202 to 218 ms. For a 24/7 decision server sleep is not useful; for the deep
  server a one-second wake is acceptable.

## Gate G0 (engine part)

- **H1 holds**: the three readout routes agree (max difference 0.0002), every
  option of a 24-option ask can be covered. Primary: route b; portable
  fallback: route a with `top_logprobs` >= 50 for large option sets.
- **H2 holds with the split message layout** (image in its own user message):
  later asks on a frame cost about 55 ms instead of 200 ms. Without that layout
  H2 fails on Qwen3.5 (hybrid model) and every ask pays the image.
- **Rate: yes** (upper bounds taken under load; idle-GPU figures in
  [latency-idle.md](latency-idle.md)). qwen3.5-2b (Apache-2.0) answers 4 asks per beat on one stream
  at p50 306 ms / p95 317 ms with 64 image tokens (3.3 beats/s), and 402 /
  419 ms with 236 image tokens (2.5 beats/s). Both pass the 1 beat/s and
  p50 < 1 s target and the 2 beats/s stretch target. qwen3.5-0.8b is faster
  still (measured only under other load). The 4B models reach 1 beat/s with
  p50 under 1 s for 4 asks even under the shared load (qwen3.5-4b 580 to
  724 ms, decision-4b 629 to 957 ms) but not 2 beats/s; they were not measured
  on an idle GPU.
- The joint grammar-constrained fallback was measured although H1 and H2 hold:
  483 ms for 4 asks at 64 tokens (2.1 beats/s) on qwen3.5-2b, so it would also
  pass the 1 beat/s target.
- Not covered here: accuracy, the heatmap running alongside, and memory with
  all servers loaded (other Phase 0 tasks).

## Not measured

- Candidates not tested (sweep cut to what Gate G0 needs): decision-0.8b,
  gemma-4-e2b, gemma-4-e4b, lfm3-vl-2b, qwen3.5-4b-heretic. Their load, chat
  template and thinking switch (Gemma 4, LFM3) are unknown on this build.
- No idle-GPU numbers for qwen3.5-0.8b, qwen3.5-4b and decision-4b (see the
  shared GPU caveat). qwen3.5-4b at 256 image tokens with 4 slots was not run.
- Native vs Docker at 256 image tokens (run invalidated by other GPU load).
- Vision encode time read from the server (estimated by subtraction instead).
- Cold start from a cold disk cache; H6 for the deep and embed servers (owned
  by other tasks).
