# Suggested models

Open-Span-03 does not download or serve models; you run a server and point the app at it
([providers.md](providers.md)). This page is what we know about the models we tried: what they
are, how big, their licence, what was measured (and on which hardware), and the settings that
matter when you serve them. The same list is shown, with a copyable `llama-server` command for
each, next to each role under Settings > Models (the data is `frontend/src/features/models/catalog.ts`).
Nothing is trained or fine-tuned here; all models are used as published.

**This repository contains no model weights and downloads none.** You get each model yourself,
from its publisher, and you use it under that publisher's licence and terms, which can differ
from this project's Apache-2.0 and from each other. The licence column below was read from each
model's Hugging Face card and files at the commit named; the cards are the authority, not this
table. Two entries need more than a licence name: Decision-4B (training data, see below) and
SAM 3 (gated, custom terms with use restrictions, [see below](#sam-3-optional-detector)). The repository and
commit below are the ones the figures were measured with; the sizes are what Hugging Face lists.

| Model | Kind | Repo @ commit | Files | Size | Licence |
|---|---|---|---|---|---|
| `qwen3.5-0.8b` | VLM (GGUF) | `unsloth/Qwen3.5-0.8B-GGUF` @ `6ab461498e20` | `Qwen3.5-0.8B-Q4_K_M.gguf`, `mmproj-F16.gguf` | 737 MB | Apache-2.0 |
| `qwen3.5-2b` | VLM (GGUF) | `unsloth/Qwen3.5-2B-GGUF` @ `f6d5376be1ed` | `Qwen3.5-2B-Q4_K_M.gguf`, `mmproj-F16.gguf` | 1.95 GB | Apache-2.0 |
| `decision-4b` | VLM (GGUF) | `evalengine/decision-4b-gguf` @ `76b147cb5da4`; `mmproj-F16.gguf` from `unsloth/Qwen3.5-4B-GGUF` @ `e87f176479d0` | `decision-4b-Q4_K_M.gguf`, `mmproj-F16.gguf` | 3.38 GB | Apache-2.0, **third-party terms on its training data apply** (see "Decision-4B" below) |
| `qwen3.5-4b` | VLM (GGUF) | `unsloth/Qwen3.5-4B-GGUF` @ `e87f176479d0` | `Qwen3.5-4B-Q4_K_M.gguf`, `mmproj-F16.gguf` | 3.41 GB | Apache-2.0 |
| `qwen3.5-9b` | VLM (GGUF) | `unsloth/Qwen3.5-9B-GGUF` @ `3885219b6810` | `Qwen3.5-9B-Q4_K_M.gguf`, `mmproj-F16.gguf` | 6.60 GB | Apache-2.0 |
| `qwen3-embedding-0.6b` | text embedding (GGUF) | `Qwen/Qwen3-Embedding-0.6B-GGUF` @ `370f27d7550e` | `Qwen3-Embedding-0.6B-Q8_0.gguf` | 639 MB | Apache-2.0 |
| `tipsv2-b14` | image-text (PyTorch) | `google/tipsv2-b14` @ `ed1e4dc6b74b` | whole snapshot (11 files, model code included) | 785 MB | Apache-2.0 |
| `tipsv2-l14` | image-text (PyTorch) | `google/tipsv2-l14` @ `52847a71eb02` | whole snapshot (11 files, model code included) | 1.95 GB | Apache-2.0 |
| `owlv2-base-ensemble` | instance detector (PyTorch) | `google/owlv2-base-patch16-ensemble` @ `cfd3195ba4ea` | whole snapshot | 622 MB | Apache-2.0; part of the optional [perception add-on](perception.md#download-the-models-yourself) |
| `sam3` | instance detector (PyTorch) | `facebook/sam3` @ `3c879f39826c` | whole snapshot | 3.4 GB | SAM License (Meta's own terms, not an OSI licence); gated; use restrictions (see [SAM 3](#sam-3-optional-detector)); part of the perception add-on |

Sizes and licences are from the Hugging Face API at those commits. The TIPSv2 and detector
models are not served by a model server: the perception add-on runs them
([perception.md](perception.md)).

**Decision-4B.** Read this before you choose it; the same short warning is shown next to the model
under Settings > Models.

- **What it is.** A LoRA adapter, merged into Qwen3.5-4B (Apache-2.0, Alibaba's Qwen team) and
  converted to GGUF, published by Eval Engine (the AI arm of Chromia; Hugging Face account
  `evalengine`). Adapter card: <https://huggingface.co/evalengine/decision-4b>; GGUF card (the
  files this project uses): <https://huggingface.co/evalengine/decision-4b-gguf>. It is the
  default fast model (profile `default`, 256 image tokens). Its repository
  ships no image projector, so the projector is the `mmproj-F16.gguf` of
  `unsloth/Qwen3.5-4B-GGUF` at the commit pinned for `qwen3.5-4b` (same size and sha256).
- **Licence.** Both cards say `license: apache-2.0` and, under "License": "Apache 2.0.
  Third-party terms and notices apply." The Apache-2.0 grant covers Eval Engine's own work; the
  `NOTICE` in the repository says it "does not replace any source's license or grant rights in
  third-party data".
- **Training data.** Per the card: one epoch of rank-8 LoRA on 74,308 examples from twelve
  public sources, text only (a state, a question and lettered options). Nothing in the card
  says it was trained on images: reading pictures comes from Qwen3.5-4B and its projector, and
  the accuracy here was measured by this project, not by the publisher. The sources and the
  terms the model's `NOTICE`, `SOURCES.json` and `SOURCE_REVIEW.md` give for them:

  | Source | Examples | Terms recorded by the publisher |
  |---|---|---|
  | togethercomputer/tev1 (four synthetic sets: policies, routing, research taxonomy) | 23,340 | MIT; authored synthetic data |
  | VitaminC | 12,000 | CC-BY-SA-3.0 with Wikipedia article terms; also FEVER material |
  | HelpSteer2 (NVIDIA) | 7,968 | CC-BY-4.0 |
  | PAWS | 8,000 | Google's custom "any purpose" licence, asks for acknowledgment; Wikipedia provenance |
  | CLINC150 | 8,000 | CC-BY-3.0 |
  | MultiNLI | 5,000 | mixed-source corpus: CC-BY-3.0, CC-BY-SA-3.0, MIT and other terms |
  | GoEmotions | 4,000 | Apache-2.0 dataset metadata; texts come from Reddit |
  | BoolQ | 3,000 | CC-BY-SA-3.0 |
  | Banking77 | 3,000 | CC-BY-4.0 |

  AG News and SST-5, whose licence metadata is unresolved, are named in the notice as
  excluded from the training of this model (they remain in some of the publisher's evaluation
  sets). The publisher's own review says it "does not conclude that a dataset license
  automatically applies to trained weights", does not decide whether attribution or
  share-alike terms reach learned weights, and has not resolved every underlying Wikipedia,
  Reddit or other text right; the package holds no corpus text. We do not know either, and we
  are not giving legal advice: if you use the weights commercially or redistribute them, read
  `NOTICE` and `SOURCE_REVIEW.md` in the repository and decide for yourself.
- **Limits the card states.** English only; weaker on response-quality grading and
  multi-rule policies; "not for unattended high-stakes decisions"; a context limit of 2,048
  tokens. We did not test it past the runs measured below.

## How a yes/no answer becomes the state

The model gives a probability for each option on every reading; the state the app shows is
not the raw answer. For a yes/no ask the state switches on at p(yes) >= 0.5 on one reading,
switches off after p(yes) <= 0.1 for 4.5 s, and shows `unknown` after 10 s without a usable
reading; `sensitivity: strict` asks for 3 readings at p >= 0.7 to switch on
([asks.md](asks.md#yesno-asks-the-state-machine)). The accuracy numbers below are of single
readings; what the debounced state finds in whole clips is in
[phase0-events](benchmarks/phase0-events.md), and how these numbers compare with the figures
Span-03 published (it was never run side by side) is in
[benchmarks/vs-span-03.md](benchmarks/vs-span-03.md).

## Profiles

A set maps the roles to models and names the fast server's image-token setting. Image tokens
are part of the model choice: accuracy and speed were measured at a fixed count
(`--image-min-tokens` = `--image-max-tokens`), so serve the fast model with exactly that
count (see the command under Settings > Models).

| Set | fast | image tokens | deep | embed | perception | Size |
|---|---|---|---|---|---|---|
| `default` | `decision-4b` | 256 | `qwen3.5-9b` | `qwen3-embedding-0.6b` | `tipsv2-b14` | 11.4 GB |
| `quality` | `decision-4b` | 512 | `qwen3.5-9b` | `qwen3-embedding-0.6b` | `tipsv2-l14` | 12.6 GB |
| `speed` | `qwen3.5-2b` | 256 | `qwen3.5-9b` | `qwen3-embedding-0.6b` | `tipsv2-b14` | 10.0 GB |
| `cpu-small` | `qwen3.5-0.8b` | 256 | - | - | - | 0.74 GB |
| `gpu-12gb` | `decision-4b` | 256 | `qwen3.5-4b` | `qwen3-embedding-0.6b` | `tipsv2-b14` | 8.2 GB |

- **`default`**: Decision-4B Q4_K_M at 256 image tokens (chosen 2026-12-09). Serve it
  a second time with 512 image tokens for the optional High detail role (below).
- **`quality`**: the same model at 512 image tokens, with the larger perception model.
- **`speed`**: Qwen3.5-2B at 256 tokens, for when beats per second matter more than
  accuracy.
- **`gpu-12gb`**: for a 12 GB NVIDIA card that also drives the desktop (RTX 4070 class).
  The `default` models, but the 4B model as `deep`, a smaller deep context, idle unloading
  after 2 minutes, and the embedding and heatmap models on the CPU, so that everything fits
  with room to spare ([Memory budget](#memory-budget-for-a-12-gb-nvidia-card)). **Not yet run
  on NVIDIA hardware.**
- **`cpu-small`**: for a machine without a usable GPU. Its accuracy and speed have not
  been measured at any fixed image-token count. A packaging check of the model on a CPU, with
  64-token images, answered a request; that is not a speed or accuracy measurement.

### What was measured

Accuracy, from [phase0-accuracy-round2.md](benchmarks/phase0-accuracy-round2.md) (round 2,
the product's request layout, the same Decision-4B file as pinned here; every run at a fixed
image-token count, base condition, all labels). Cells: security yes/no (n 160), robot
yes/no (n 74), wildlife species (n 105), and the mean over all scenario x ask-kind cells.

| Run | Security y/n | Robot y/n | Species | Cell mean | Overall |
|---|---|---|---|---|---|
| Decision-4B @512 (`quality`) | 70.6 % | 71.6 % | 68.6 % | 82.4 % | 76.5 % |
| Decision-4B @256 (`default`) | 68.8 % | 77.0 % | 63.8 % | 80.8 % | 74.9 % |
| Qwen3.5-2B (pinned file) @256 (`speed`) | 71.3 % | 56.8 % | 53.3 % | 71.2 % | 68.1 % |

Speed, from [latency-idle.md](benchmarks/latency-idle.md) (idle GPU, one stream, 80 real
frames at 448 px; beat time p50 and beats per second, logprobs route):

| Run | 1 ask | 2 asks | 4 asks | 8 asks |
|---|---|---|---|---|
| Decision-4B @512 (`quality`) | 656 ms / 1.52 | 775 ms / 1.29 | 1012 ms / 0.99 | 1450 ms / 0.69 |
| Decision-4B @256 (`default`) | 379 ms / 2.63 | 498 ms / 2.01 | 733 ms / 1.36 | 1160 ms / 0.86 |
| Qwen3.5-2B @256 (`speed`) | 227 ms / 4.41 | 281 ms / 3.56 | 384 ms / 2.62 | 559 ms / 1.79 |

What this says, and its limits:

- 512 instead of 256 tokens is +1.6 points overall for Decision-4B, not significant
  (p = 0.13), and costs about 1.7 times the beat time (one ask: 656 against 379 ms). The
  `default` is 256; 512 is the choice for when accuracy matters more than rate.
- No setting reaches 5 readings per second on one stream. The default gives about 2.6
  readings per second with one ask and 2 with two.
- No model clears the accuracy gate (80 % on both yes/no cells): Decision-4B @256 has
  the better robot cell, @512 the better security and species cells; the differences
  between them are inside the intervals of these small sets.
- The speed table was measured on the `logprobs` route, not the product's `logit_bias`
  route, with one clip at one width; an end-to-end run through the app is still owed.
- Accuracy and speed were measured by different runs (accuracy on the whole eval set, speed
  on 80 frames of one clip). Qwen3.5-2B is clearly less accurate than Decision-4B on
  robot yes/no and species.

The image-token setting is a flag of the server: `--image-min-tokens N --image-max-tokens N`
(the same N), and `--alias <name>` so that the name the server reports is the one the app
expects ([providers.md](providers.md#what-the-app-asks-of-a-provider)).

## High detail (per stream)

The image-token count is a setting of the server, so one server cannot read one stream
sharper than another. **High detail** is a switch on a stream that sends that stream's
decisions to a second server, the *fast, high detail* role: the same Decision-4B files as
`fast`, started with 512 image tokens. Streams that are not switched stay on the 256-token
server. Nothing more is downloaded for it.

**What it is for.** Small or distant objects (an animal at the edge of a camera-trap
frame, a person far down a corridor) and text on screen. The accuracy rounds that measured
512 against 256 are in the table above: +1.6 points overall, +1.8 on security yes/no, +4.8
on species, and the robot yes/no cell went the other way (71.6 % against 77.0 %). The
differences are inside the intervals of those sets. Accuracy through the app's High detail
switch itself was not measured separately: it is the same model and the same prompts as
`quality` for the fast server.

**Frame size matters more than the token count.** The sources scale every frame to 448 px on
the long side by default, so High detail upsamples a 448 px frame rather than showing the
model more of the scene. Whole-clip runs of wildlife counts and species
([wildlife-loop.md](benchmarks/wildlife-loop.md), report half, state the product shows at the
end of a 6 s hold): at 256 tokens, counts 53.6 % exact with 448 px frames and 69.6 % with
896 px frames, species 42.9 % and 57.1 %; at 512 tokens, counts 55.4 % and 73.2 %, species
51.8 % and 58.9 %. So 512 tokens at 448 px gains little (+2 points on counts, +9 on species),
and 896 px frames at 256 tokens gain more (+16, +14). On the robot clips (tune half) 896 px
frames at 512 tokens gained +3.3 balanced points (-0.9 to 8.5), 512 tokens alone +0.1
([robot-accuracy.md](benchmarks/robot-accuracy.md)). The size is a setting of the install
(`OPENSPAN03_FRAME_MAX_SIDE`, default 448, [settings.md](settings.md)) and of each stream:
see "Picture size (per camera)" below.

**What it costs.** Measured on an idle GPU on 2026-12-10 (the fast servers only; AMD Strix
Halo integrated GPU, llama.cpp with Vulkan, Decision-4B Q4_K_M; 60 s per phase, closed loop,
real frames; [latency-idle.md](benchmarks/latency-idle.md#high-detail-measured-2026-12-10)).
Readings per second of one stream:

| | Standard (256 tokens) | High detail (512 tokens) | Change |
|---|---|---|---|
| 1 ask | 2.61 | 1.54 | 41 % fewer |
| 2 asks | 2.03 | 1.30 | 36 % fewer |
| First ask of a request, prompt tokens (one real 448 x 336 frame, no system text, no task) | 280 | 554 | 1.98 x |

An earlier idle run (2026-12-09, a different clip and script, one stream) gave 2.63 and 1.52
for one ask and 1.36 and 0.99 for four asks (27 % fewer): with more asks the fixed cost of
the picture is a smaller share of the beat. The token counts (last row) were read once by hand
from the two servers on the node (`timings.prompt_n`, prompt cache off); they are not in
`docs/benchmarks/`.

- **GPU memory.** (Read once by hand on the node while the feature was built; no file in
  `docs/benchmarks/` records these figures and no script was kept, so treat them as
  indicative.) About 4.5 GB more while it is loaded: the node's GPU-mapped memory read
  4.06 GB with `fast` loaded and the others asleep, and 8.61 GB with `fast-hd` loaded too
  (one reading each, on the Strix Halo node). It is a second copy of the same model files.
  `fast-hd` unloads its model after 5 idle minutes (`--sleep-idle-seconds 300`), like
  `deep` and `embed`, so an install where nobody uses the switch holds no memory for it.
  Checked on the node: five minutes after its last request the server logged "entering
  sleeping state", `/props` reported `is_sleeping: true`, `/health` still answered 200, and
  the GPU-mapped memory fell from 8.65 GB to 4.22 GB. The first request after sleeping took
  1.84 s against 0.63 s for the next (one sample, GPU not otherwise controlled: not a
  measurement); the app's live deadline for a beat is 3 s, and a request that misses it
  falls back to the standard server like any other failure (below).
- **GPU memory with both servers loaded.** 9.85 GB (maintainer, 2026-12-11, GPU-mapped memory
  with `fast` and `fast-hd` both loaded, nothing else on the node's GPU; AMD Strix Halo,
  Vulkan llama.cpp).
- **Both servers share one GPU, and take turns.** Measured on an idle GPU on 2026-12-10
  (same hardware and model as above; 60 s per phase; readings per second of each stream):

  | Phase | 1 ask | 2 asks |
  |---|---|---|
  | One standard stream alone | 2.61 | 2.03 |
  | One High detail stream alone | 1.54 | 1.30 |
  | One standard and one High detail stream together | 1.30 + 1.09 | 1.07 + 0.95 |

  A High detail stream beside a standard one takes the standard stream from 2.61 to 1.30 (1 ask).
  Counted in standard cameras, each High detail camera costs about 1.7 of them. High detail
  spends shared capacity; it adds none. The app keeps the two servers' queues apart (a slow
  high-detail request never holds a standard stream's turn in the app), but the GPU is shared
  below that.
- **Capacity numbers.** The stream's `capacity_hz` and the capacity block of
  `GET /system/status` use the measured rate of the server the stream is on; the
  high-detail server has its own row (`fast_hd`).

**Where it applies.** Each stream has `detail`: `standard` (default) or `high`. It changes
from the Streams API at any time; a running stream follows within a few beats, without a
restart and without resetting its asks, states or events. It covers every decision the
stream sends to the fast model: the readout of each ask, on the same request layout,
`logit_bias` readout, prompts and model profile as the standard server (the alias
`decision-4b-hd` still matches the decision profile; no threshold, calibration or prompt
depends on the image size: the profile's `image_min_tokens` and `image_max_tokens` are
information and nothing reads them). The deep model, memory and perception are unaffected.

**When it is not available.** The app needs the High detail address (Settings > Models, or `OPENSPAN03_FAST_HD_URL`). Without it a stream
can still be set to `high`: the setting is stored, `detail_in_effect` says `standard`, the
stream runs on the standard server and carries the note `high_detail_not_configured`. If
the server is configured but does not answer, the stream falls back to the standard server
for that request, is marked `high_detail_unavailable` (state `degraded`, with the error
text under Details), is never dropped, and tries the high-detail server again after 1 s,
then 2, 4, up to 30 s; the mark clears when it answers. The system status lists the
server on its own (`high_detail`): not configured or asleep is normal and never turns the
header's status red.

## Picture size (per camera)

**Picture size is how many pixels the model is handed; High detail is how much of them it can
read.** The two are independent settings of a stream and work together: a larger picture
gives a High detail model more to read, and High detail gives a larger picture a chance to be
used at all (read "Pixels against tokens" below before choosing a size above 896).

Each stream has `frame_max_side`: the longest side, in pixels, of the frames its source hands
to the models. Empty means the install default, `OPENSPAN03_FRAME_MAX_SIDE` (448). The default
stays 448: a larger picture is an option for installs with a better GPU, and for the
cameras that need it while the others do not.

**The steps.** A choice of five sizes, not a free number: 448 and 896 are the two the
benchmarks measured, 672 and 1280 sit between and above them, 1920 is the largest a stream
may ask for, and the model server works in 32 px cells, so a number between two steps would
mostly land on the same grid. The API refuses anything else with `stream.frame_size_invalid`.
A source is never enlarged: a 320 px camera gives 320 px at every step, and the status says
so (`frame_side_in_effect`, note `source_smaller`).

| Step | What it is for | Disk per frame, as a multiple of 448 px (real clips, below) |
|---|---|---|
| 448 (standard) | The default. | 1 |
| 672 | About all a wide picture can give at standard detail: the model server reads about 700 px of a 16:9 frame and 600 of a 4:3 one. Slightly sharper than 448, for about twice the disk. | 1.8 to 2.1 |
| 896 | The measured gain: wildlife counts 54 % to 70 % (256 tokens). With High detail the server reads up to about 990 px of a wide picture, so 896 fits in full. | 2.6 to 3.6 (3.1 on the 1080p traffic clip) |
| 1280 | Only with High detail, and mostly lost at standard detail (below). Useful for the crop-and-zoom boxes of the perception service, which are cut from the stored frame (not measured). | 4.1 to 7.2 (5.1 on the 1080p traffic clip) |
| 1920 | Cameras larger than 1280 px, with High detail. The server reads at most about 960 px, so the rest is for the perception service. | 8.5 (1080p traffic clip, below) |

**Pixels against tokens: what the model server does with a larger frame.** The node starts
the fast servers with the same minimum and maximum image tokens (256, or 512 on `fast-hd`).
llama.cpp (the pinned build, `tools/mtmd/mtmd-image.cpp`, the Qwen-VL path) then resizes
every frame to a grid of 32 px cells holding that many tokens, enlarging a small frame and
**scaling a larger one down**. So pixels beyond what the tokens can carry are thrown away by
the server, after the app has encoded, sent and stored them. Repeating that rule for the
frames the sources deliver (`backend/src/openspan03/domain/frame_side.py`; it reproduces the
two prompt-token counts read from the servers in the High detail section: a 448 x 336 frame is
266 and 540 image tokens, plus the chat template's own 14, which are the 280 and 554 measured):

| Frame (16:9) | Model grid at 256 tokens | Model grid at 512 tokens |
|---|---|---|
| 448 px | 704 x 384 (enlarged 1.6 times) | 992 x 544 (enlarged 2.2 times) |
| 672 px | 704 x 384 | 992 x 544 |
| 896 px | 672 x 384 (scaled down) | 992 x 544 |
| 1280 px | 672 x 384 (more than half the pixels thrown away) | 960 x 512 |
| 1920 px | 672 x 384 (nine tenths thrown away) | 960 x 512 (three quarters) |

For a 4:3 frame the grids are 576 x 416 (256 tokens) and 832 x 608 (512); for a square one
512 x 512 and 704 x 704. What this means, plainly:

- **At 256 tokens every size from 448 up reaches the model as a grid of about 700 x 380.**
  A 448 px frame is enlarged to it, so the model sees a blurry picture; an 896 px frame is
  scaled down to it, so the model sees a sharp one. That is why 896 px helped (wildlife counts
  54 % to 70 %) although the number of tokens did not change. Above about 700 px nothing more
  is gained at standard detail: **1280 and 1920 px frames are mostly thrown away there**, and
  cost bytes, disk and time for nothing the model uses. The status says it
  (`frame_side_notes`: `beyond_model_input`, when more than half of the pixels would be thrown
  away) and the page asks to turn on High detail with such a size.
- **At 512 tokens (High detail) the grid is about 990 x 540**, so 896 px is read in full and
  1280 px is scaled down a little. The measured rows agree with it: 896 px at 512 tokens
  scored 73.2 % exact counts against 69.6 % at 256 tokens.
- Not measured: the accuracy of 1280 and 1920 px frames, at either token count. The table is the
  server's published resize rule repeated, checked against the two counts above. The prompt
  tokens of the first ask were then read from the real servers for 448 to 1920 px frames
  (below, 2026-12-11): they stay flat or fall as the picture grows (384, 360, 326, 326, 326 at
  256 tokens), which agrees with "a bigger frame is fitted down" but not token for token with this
  table, whose rule counts image tokens only (the prompt carries the system text and the task).

**What it costs.**

*Disk.* Every frame a run analyses goes into its frame ring (10 minutes or 512 MB per run,
`DiskFrameStore`), and the frames an event or note points to are kept for good. Bytes per
frame of the product's own file source (5 frames a second, JPEG quality 5), mean over the
first 25 frames of the first three or four clips of each kind in the bench set:

| Clips | 448 px | 672 px | 896 px | 1280 px | Source size |
|---|---|---|---|---|---|
| robot (4 clips) | 16.3 kB | 28.5 kB | 41.7 kB | 66.4 kB | 1280 x 720 |
| general (4) | 15.5 kB | 33.1 kB | 56.6 kB | 111.2 kB | 1280 x 720 |
| screen clips (3, TaskBoard) | 4.6 kB | 8.2 kB | 12.8 kB | 21.4 kB | 1280 x 720 |
| security (4) | 11.2 kB | 11.2 kB | 11.2 kB | 11.2 kB | 320 x 240 (never enlarged) |

A full ring of 3,000 frames (10 minutes) is therefore about 49 MB per running stream at 448 px
and 125 MB at 896 px on the robot clips; 334 MB at 1280 px on the general ones. The same
bytes go to the model server and the perception service for every beat. The 1920 px
column of the bench clips was not measured (they are 720p at most); the 1080p traffic clip in
the speed measurement below gives 1920 px, 8.5 times the 448 px frame. Wildlife stills were not
measured.

*Speed of the model.* **The picture size does not slow the model.** Maintainer, idle GPU,
2026-12-11, AMD Strix Halo integrated GPU, llama.cpp with Vulkan, Decision-4B Q4_K_M; one stream,
one ask per beat, 30 s per cell, closed loop; a 1920 x 1080 traffic clip cut with the product's
own filter (`bench/scripts/frame_rates.py`; [latency-idle.md](benchmarks/latency-idle.md#picture-size-measured-2026-12-11)).
Beats per second (each beat is one new frame and one ask), with the beat time p50 in brackets:

| Picture size | Standard, 256 tokens | High detail, 512 tokens | Mean JPEG per frame | Against 448 px |
|---|---|---|---|---|
| 448 px | 2.64 (380 ms) | 1.54 (647 ms) | 17,504 bytes | 1.0 x |
| 672 px | 2.51 (399 ms) | 1.53 (653 ms) | 34,641 bytes | 2.0 x |
| 896 px | 2.69 (372 ms) | 1.52 (658 ms) | 54,291 bytes | 3.1 x |
| 1280 px | 2.64 (378 ms) | 1.82 (552 ms) | 88,800 bytes | 5.1 x |
| 1920 px | 2.55 (392 ms) | 1.77 (564 ms) | 148,042 bytes | 8.5 x |

The rate stays where it is (standard: 2.51 to 2.69, p50 372 to 399 ms; High detail: 1.52 to
1.82, p50 552 to 658 ms). The prompt tokens of the first ask, read from the server, do not
grow with the picture: 384, 360, 326, 326, 326 at 256 tokens and 647, 601, 601, 554, 554 at
512 tokens, because the server fits every frame to its token budget (the grid above): the image-token
count is what costs time, and it does not grow with the picture. (At 512 tokens the two largest
sizes were even a little faster than the smaller ones, 1.77 to 1.82 against 1.52 to 1.54, with
fewer tokens; that is what the server did in this one run, not something this page explains.)

What a larger picture does cost, then: **disk** (the bytes per frame in the last two columns:
2.0, 3.1, 5.1 and 8.5 times the 448 px frame on this clip; the table above has the bench clips'
own factors), **network** from the app to the model server and the perception service, and
**work for the machine that runs the app** (decode, scale, encode, store). The last two were
**not measured**: the app host's CPU at the larger sizes, and the bandwidth from the camera
to the app. One clip, one GPU, one ask per beat; the figures are not a promise for other
cameras, other hardware or more asks.

**How it applies.** The size is read when a stream's source is built, so a change applies
**from the stream's next start** (stop and start it; a camera monitor restarts on its own
schedule or when switched off and on). It does not change a running stream, which keeps its
size and says so in its status (`frame_side_in_effect`); the stream itself shows what the next
start will use. High detail, in contrast, applies within a few beats. Per source kind:

| Source | What the size does |
|---|---|
| File and demo clips | ffmpeg scales to at most that long side, never up. |
| Cameras (RTSP, HTTP, page links) | The same filter on the camera's own picture. |
| Browser push | The client chooses what it sends and is never enlarged: the size is only the largest it may be; bigger frames are scaled down to it and re-encoded. |

**The operator's cap.** `OPENSPAN03_FRAME_MAX_SIDE_LIMIT` (default 1920) is the most a stream
may run at. An install with a small GPU sets it (say 896) so no camera can ask for more; a
stream that asks for more runs at the cap, keeps its own choice stored, and says so
(`frame_side_in_effect`, note `capped_by_operator`). The install default is held to the cap
too. `GET /system/status` lists `frame_size`: the default, the cap and the steps.

**What else uses the frame, and what changes with its size.**

| Part | Effect of a larger picture |
|---|---|
| Stored frames, event pictures | Stored at the size in effect: the disk figures above. Thumbnails (`max_px`) are made from them on request and cached in memory, so they do not grow. |
| Heatmaps and boxes | Coordinates are fractions of the frame: they are the same at every size (tested on drawn and real frames). The perception client shrinks what it sends: the heatmap at 448 px, the detectors at 960 px, the zoomed crops at 896 px. A larger frame therefore changes nothing for heatmaps, helps the detectors up to 960 px and the crops of small targets, and costs more bytes to the perception service (not measured). |
| Change gate and the carry rule | Both work on a 32 x 32 grey thumbnail, so the thresholds tuned at 448 px keep their meaning. Measured on real clips (`tests/integration/test_frame_size_real.py`, the gate run over the frames of each size, against 448 px): the same frames are marked changed on 100 % of a robot clip (53 frames) and a screen clip (100), 96-97 % of a portrait street clip (68; 2 to 3 frames differ), mean difference of the gate's measure at most 0.09 against its threshold of 2.0. The weakest case is the committed camera-trap clip (VP9, 640 x 480, noisy): at its own 640 px against 448 px, 84 % of 25 frames (4 differ) and a mean difference of 0.93. The security clips are 320 px, the same at every size. No threshold was changed. |
| Preview over the WebSocket | Kept at its current size: a frame above 448 px is shrunk before it is sent, so the bandwidth of a preview does not grow with the setting. |
| MCP `get_frame` | `max_px` (default 768, the server's ladder: 640 at that value) shrinks the picture for the agent; it does not make a stream's frames larger. Ask for `max_px` up to the stream's size to see all of it. |

**Where to set it.** The Watch page's stream settings (below High detail), the form that
adds or edits a camera, the Streams API (`frame_max_side` on create and update, `frame_side_in_effect`
and `frame_side_notes` on the stream and in its status), the monitor API, and the MCP server
(`add_stream` with `picture_size`, `set_picture_size`, shown by `list_streams`). The
Watch header shows a chip with the size only when it is not the standard one.
The stream settings sit below the asks, so when they hold a note (for example a size the model
cannot read at standard detail) or a failed save, a small link "Stream settings: 1 note" (or
"1 problem") appears under the Asks heading and takes you to them.

**Cards that are not 12 GB.** On the `gpu-12gb` profile (Decision-4B at 256 tokens) leave the
default; set `OPENSPAN03_FRAME_MAX_SIDE_LIMIT=896` if several cameras share the card, and give
a camera that needs it 896 (or 672). 1280 and 1920 need High detail to be read at all, and
High detail is a second server (9.85 GB with both fast servers loaded, measured 2026-12-11). On a larger card (16 GB and up, or the
Strix Halo node) with High detail set up, 896 px at 512 tokens is the combination the
benchmarks measured best (counts 73 %); 1280 and 1920 are unmeasured. Whether the extra
readings per second the card can still give are worth the larger frames is the measurement
of the previous section.

## Memory

Measured in Phase 0 on an AMD Strix Halo iGPU (unified memory, Vulkan llama.cpp, ROCm
PyTorch), one server per model, after load:

| Model | GPU memory | Process RSS | Source |
|---|---|---|---|
| `qwen3.5-0.8b` | 1,012 MiB | 393 MiB | [phase0-engine.md](benchmarks/phase0-engine.md), load table |
| `qwen3.5-2b` | 2,398 MiB | 395 MiB | same |
| `decision-4b` (Qwen3.5-4B weights, same size class) | not measured | | |
| `qwen3.5-4b` | 4,279 MiB | 621 MiB | same |
| `qwen3.5-9b` (`-c 32768`) | 8,095 MiB | 276 MiB | [phase0-deep.md](benchmarks/phase0-deep.md) |
| `qwen3-embedding-0.6b` (`-c 8192 -np 4`) | 1,698 MiB | 164 MiB | same |
| `tipsv2-b14` | +978 MB after load, +1,752 MB after requests | | [phase0-heatmap.md](benchmarks/phase0-heatmap.md) |
| `tipsv2-l14` | +2,016 MB after load, +3,026 MB after requests | | same |
| `sam3` (optional second detector, bf16) | 3.4 GB of weights resident; torch peak per call 4.9 GB at 1008 px, 4.4 GB at 672 px (5.6 GB in round 2 through the transformers processor path) | | [phase0-perception-sam3.md](benchmarks/phase0-perception-sam3.md) |
| `owlv2-base-ensemble` + `sam3` both resident (`--detector-residency keep`) | 4.0 GB between calls | | same, section 3 |

### SAM 3 (optional detector)

`sam3` belongs to the perception add-on, not to any set: download it as
[perception.md](perception.md#download-the-models-yourself) says and start the service with
`--sam3-dir`. Its Hugging Face repository is gated: accept Meta's terms on the model page
with the account you download with. Licence: the SAM License
(last updated 2025-11-19, <https://github.com/facebookresearch/sam3/blob/main/LICENSE>), Meta's own
terms, not an OSI licence. It grants a non-exclusive, non-transferable, royalty-free licence;
anyone you give the weights or a derivative to must get the same terms and a copy of them; it
forbids end uses subject to export controls and uses for military or warfare, nuclear,
espionage, or guns and illegal weapons; it requires you to comply with privacy and data
protection law; it forbids reverse engineering; it ends if you bring a claim against Meta that the materials infringe your rights; and
Meta can change it. The download form asks for your name, date of birth, country and
affiliation. Read the licence itself before you use SAM 3. `facebook/sam3.1` is not supported (its checkpoint needs Meta's own code).

`deep`, `embed` and the optional `fast-hd` give their GPU memory back after 5 idle minutes
(`--sleep-idle-seconds`), `perception` after 5 idle minutes (`--idle-unload-seconds`).
`fast-hd`'s measured cost is under "High detail (per stream)".

**Caveat.** The Q4_K_M files of the 2B, 4B and 9B models used in Phase 0 were an
earlier upload: their sizes differ from the files at the pinned commits (for example
1,396,198,496 bytes against 1,280,835,840 for the 2B). Memory and speed of the pinned
files have not been measured on the GPU; expect them to be close, not equal. The
mmproj files, the 0.8B, the embedding model and both TIPSv2 weight files used in Phase 0
have the same sizes as the pinned ones (their hashes were not compared).


## Memory budget for a 12 GB NVIDIA card

**Not yet run on NVIDIA hardware.** Every number below is an estimate from file sizes, from
the model files' own headers and from the AMD figures in the table above; no NVIDIA card has
loaded these models yet; read the real peak with `nvidia-smi` before you rely on them.

**How the estimate is made** (MiB; the `-c 8192`, one-slot setup of the node):

| Part | Weights | Projector | Cache `-c 8192` | State | Compute | CUDA context | Estimate |
|---|---|---|---|---|---|---|---|
| `decision-4b` Q4_K_M, 256 image tokens | 2,583 | 641 | 256 | 50 | 580 | 400 | 4,510, budgeted **4,500** |
| `qwen3.5-4b` Q4_K_M | 2,614 | 641 | 256 | 50 | 580 | 400 | 4,541, budgeted **4,550** |
| `qwen3.5-2b` Q4_K_M | 1,222 | 637 | 96 | 19 | 580 | 400 | 2,954, budgeted 2,950 |
| `qwen3.5-0.8b` Q4_K_M | measured as a whole on the AMD node: 1,012 | | | | | 400 | 1,412, budgeted 1,400 |
| `qwen3.5-9b` Q4_K_M, `-c 8192` | 5,417 | 876 | 256 | 50 | 580 | 400 | 7,579, budgeted 7,600 |
| `qwen3.5-9b` Q4_K_M, `-c 32768` (the default) | 5,417 | 876 | 1,024 | 50 | 580 | 400 | 8,347, budgeted 8,350 |

- Weights and projector: the file sizes of the repositories above (bytes / 1,048,576).
- Cache: Qwen3.5 has one full-attention layer in four (`full_attention_interval = 4`, read
  from the GGUF headers of the pinned files); each of them keeps 4 key-value heads of 256
  values in 16-bit (2 heads in the 2B): 32 KiB per token for the 4B and 9B (8 layers),
  12 KiB for the 2B (6 layers). `-c` is the total over all slots.
- State: the other layers keep a fixed recurrent state of about 2 MiB each per slot (50 MiB
  for the 4B and 9B).
- Compute (graph buffers and the image encoder): about 580 MiB, **found by subtraction**: the
  4,111 MiB measured for `decision-4b` on the AMD node (`-c 8192 -np 1`, image tokens at most
  256, [phase0-engine.md](benchmarks/phase0-engine.md)) minus the four parts above. Check on
  a second model: the same formula gives 7,947 MiB for the 9B at `-c 32768` against 8,095
  measured (the estimate is 2 % below), and 2,555 for the 2B against 2,398 measured on an
  older, larger upload of the file (7 % above). So expect errors of about 10 %.
- CUDA context: an **assumption** of 400 MiB per process (the driver's context and library
  buffers; not measured here, and not in the AMD figures).
- **The 256-token figure.** The only recorded one is the 4,111 MiB above: a start with
  `--image-min-tokens 64 --image-max-tokens 256` (frames came to 236 tokens), on an earlier
  upload of the file, so it is the nearest figure to "256 fixed", not a reading of the pinned
  file. The memory at 512 tokens is **not recorded** in these docs (neither is a
  3.9 GB figure for it); the `quality` profile and `fast-hd` need a larger compute buffer, and
  5,000 MiB would be a guess.
- Perception and embeddings, from the table above, +400 MiB CUDA context each when on an
  NVIDIA GPU: `tipsv2-b14` 1,752 MB after requests, about 2,150 MiB; `qwen3-embedding-0.6b`
  1,698 MiB, about 2,100 MiB. `sam3` (3.4 GB of weights, 4.9 GB torch peak per call) does not
  belong on a 12 GB card next to the others, and neither does `owlv2-base-ensemble` (it is
  small, but it would add to the heatmap model).

**The plan for 12 GB (set `gpu-12gb`)** on an RTX 4070
(12,282 MiB as `nvidia-smi` reports it):

| On the GPU | MiB | Why |
|---|---|---|
| Desktop and other programs (assumed 1 GB) | 1,024 | what the display and a browser use; the tool reads the real figure |
| fast: `decision-4b`, 256 image tokens, 1 slot, `-c 8192`, always loaded | 4,500 | every reading comes from it; the measured default model and image-token count |
| deep: `qwen3.5-4b`, `-c 8192`, unloads after 2 idle minutes | 4,550 | the largest deep model that fits next to fast |
| Together | **10,074** | **2,208 MiB to spare** (18 %) |
| embed: `qwen3-embedding-0.6b` | CPU | its 0.6 GB of weights in RAM instead of about 2.1 GiB of GPU memory |
| perception: `tipsv2-b14` | CPU | about 2.2 GiB of GPU memory would leave no margin |
| `owlv2-base-ensemble`, `sam3` | off | optional detectors of the perception add-on |

Why each choice, in two lines:

- **fast 256 always loaded.** It is the model every stream depends on and the one whose
  speed and accuracy were measured (the `default` profile); reloading it would stall every
  camera, so it never sleeps. 256 image tokens, because 512 costs 1.7 times the beat time for
  +1.6 points that are not significant.
- **deep = Qwen3.5-4B, not the 9B.** The 9B needs 7,600 MiB at the smallest sensible context
  (`-c 8192`), so fast and deep together would be 12,100 MiB against the 11,258 MiB the desktop
  leaves free; even Q3_K_S of the 9B (4,317 MB in the same repository; **not
  verified, not measured**) would leave about 480 MiB. The 4B shares the
  fast model's architecture and file sizes, so its figures follow from the same formula.
- **deep sleeps after 2 minutes** (`sleep_idle_seconds = 120`): it is used for occasional
  work (compiling an ask, notes, checking a change), so the 4.5 GiB come back for games and
  other programs between uses. Its load time on NVIDIA is not measured (about 2 s for the 9B on
  the AMD node).
- **embeddings on the CPU.** They are small, rare (notes and searches) and run fine from
  RAM; on the GPU they would cost 2.1 GiB plus a context.
- **heatmaps on the CPU.** All three would fit only without any margin (12,274 MiB against
  12,282), and a model that wakes up while the others are loaded and finds no memory fails.
  Everything on the GPU stays resident regardless of sleeping, so the plan is sized for
  fast + deep awake together.

**What you give up on 12 GB, and where the app says so:**

| Gives up | Effect | What the app shows |
|---|---|---|
| deep is the 4B, not the 9B | compiled asks, notes and escalation checks come from a smaller model. Its quality as deep is **not measured** (the 9B's JSON reliability was) | System status lists the model of each endpoint (`deep`: `qwen3.5-4b`); it does not judge its quality |
| deep context 8192, not 32768 | a deep request longer than 8192 tokens is refused by the server | it fails like any other deep error; what each use does with an over-long request, and how often a real one is that long, was not tested or measured |
| deep unloads when idle | the first deep request after 2 idle minutes waits for the load | none; the request just takes longer |
| heatmaps and boxes on the CPU | slower than the 40 ms target of the GPU; the CPU speed was **not measured**, and it shares the CPU with video decoding | nothing labels the device: perception shows `ready`, and the slowness is only visible in how long a heatmap takes |
| no OWLv2, no SAM 3 | boxes come from heatmap boxes, count asks have no detector count | the perception service starts without a detector (its `/health` lists none) and the app falls back to heatmap boxes ([perception.md](perception.md)) |
| no High detail (`fast-hd`) | a second copy of the fast model is 4,500 MiB more: 14,574 MiB in all | `fast-hd` is not configured, so `detail: high` is stored and `detail_in_effect` says `standard` |

**Other cards: the one-line change** (nominal sizes; `nvidia-smi` shows a little less):

| Card | Change | GPU use (MiB) | Gives up |
|---|---|---|---|
| 8 GB (8,192 MiB) | serve only the fast model | 1,024 + 4,500 = 5,524 (2,668 spare) | no deep model: heuristic ask compiler, no notes. The 4B deep (4,550) does not fit next to fast |
| 12 GB | the `gpu-12gb` set (the table above) | 10,074 | see above |
| 16 GB (16,384 MiB) | the `gpu-12gb` set with `qwen3.5-9b` as deep (context 8192) | 1,024 + 4,500 + 7,600 = 13,124 (3,260 spare) | heatmaps stay on the CPU: with the 2,200 for them there are only 1,060 MiB left |
| 24 GB (24,576 MiB) | the `default` set, everything on the GPU (and a 512-token copy of the fast model for High detail) | 1,024 + 4,500 + 8,350 + 2,200 + 2,100 = 18,174 (6,402 spare); `fast-hd` +4,500 | nothing; `quality` (512 tokens) also fits but its memory is not measured |

## How many cameras?

**No NVIDIA measurement yet.** The only real numbers are the idle-GPU ones from the AMD node
([latency-idle.md](benchmarks/latency-idle.md)). A separate benchmark tool exists that measures
how many cameras a given server can watch; run it against your own provider before believing any
figure here.

**The rule.** The fast server's readings per second are **shared** by all streams: one
stream is one frame at a time, and the server works on one beat at a time per slot. A beat
(one new frame and every question about it) costs about **one image plus about one third of
that for each extra question**: the first question evaluates the image (about 270 tokens at
256 image tokens), the next ones reuse it and evaluate only their task (about 70 tokens).
In formulas, with `T1` the time of a beat with one question and `n` questions:

- beat time ≈ `T1 × (1 + 0.31 × (n - 1))`
- readings per second, all cameras together ≈ `1 / beat time`
- one reading per camera every ≈ `cameras × beat time`, never faster than the camera's own
  5 frames a second.

The 0.31 comes from the measured table (`Decision-4B` at 256 image tokens on the AMD node:
379 ms with one question, 498 with two, 733 with four, 1,160 with eight, so each extra question
adds 112-119 ms, 0.30-0.31 of the first).

**What that gives on the AMD node, if six cameras share the server like one stream does** (a
calculation from the single-stream table, **not a measurement of six cameras**):

| Cameras | Questions each | Beat | One reading per camera every |
|---|---|---|---|
| 1 | 1 | 379 ms | 0.4 s |
| 6 | 1 | 379 ms | 2.3 s |
| 6 | 2 | 498 ms | 3.0 s |
| 6 | 4 | 733 ms | 4.4 s |
| 8 | 1 | 379 ms | 3.0 s |

When the cameras ask for more than the server can answer, the app does not queue forever:
a live stream's old beat is dropped in favour of its newest frame, so readings come less often
instead of later. `GET /api/v1/system/status` shows the asked rate (`demand_hz`) and the
rate the server really delivered over the last 10 seconds (`capacity_hz`, per stream
`effective_hz`); the delivered rate only equals the server's limit while the streams ask for
more than it can give. There is no "streams that still fit" figure.

**Slots.** `-np` slots (`--parallel`, default 1) let several beats be processed in
the same server at once; the app gives each stream a slot (its start number modulo the slot
count), keeps one beat in flight per stream and holds a slot for a whole beat, so a beat's questions
stay together and its image is reused. (llama-server also keeps recent prompts in host RAM,
`--cache-ram`, 8,192 MiB by default: system memory, not GPU memory; the app's frames are
always new, so it only ever helps the system text.) More slots cost about 300 MiB each at `-c 8192` per slot
(cache 256, state 50). Whether they raise the total readings per second on an NVIDIA card is
**not measured**; on the AMD node with the 0.8B model on a shared GPU, 2 and 4 slots gave 1.15
and 1.43 times the beats per second of one slot (an upper bound, not a measurement:
[phase0-engine.md](benchmarks/phase0-engine.md), H3). Measure it on your own server.

**Context.** `-c` is divided by `-np`. One beat needs about 450 tokens (system text 90,
image 268, task 70-150) and more with the `pair` or `frames` context (one more image each);
the 8192 tokens per slot of the default is generous, and a server with under 2048
tokens per slot is too small. 6 cameras with 1-3 questions each need no more than the one slot of 8192.

## Changing a model

Change the model name and address under Settings > Models. The image-token count and the
alias are flags of the server you run: restart it with the new flags. Models are used as
published; to compare another one, measure it with the benchmarks in `bench/` before trusting
it. A model entry in the catalog (`frontend/src/features/models/catalog.ts`) needs the
repository and commit, the file names and sizes, the licence, and the measurement with the
hardware it was measured on.
