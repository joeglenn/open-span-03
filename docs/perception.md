# Perception service (optional add-on)

`perception/` is a small HTTP service, separate from the app, that runs the TIPSv2 image-text
model and open-vocabulary instance detectors (OWLv2 by default, SAM 3 as an optional second
one). No standard model server offers what it does. **The app works without it**: no heatmaps,
no boxes, no counts by detection, no image search by picture; asks say plainly that they
cannot locate ("cannot locate 'X' (no perception service)") and everything else runs.
Install it only if you want those.

## What it gives

- Heatmaps ("where is the target in this frame"), instance boxes with counts (`/v1/detect`; the
  app tracks them, see Localization below), and image and text embeddings for keyframe search.
- Without the detector the app draws heatmap boxes; without SAM 3 counts and confirmations come
  from OWLv2.

## Requirements

- Python 3.11 or newer with torch, torchvision, transformers, sentencepiece, pillow, numpy and
  aiohttp (a PyTorch environment for CUDA, ROCm or CPU), or Docker with the Compose plugin.
- Disk: TIPSv2 B/14 785 MB (L/14: 1,953 MB), OWLv2 622 MB, SAM 3 3,445 MB (optional).
- Memory: a GPU is recommended; on a CPU a heatmap takes seconds ([measurements below](#measured)).
- A key: any random string kept in a file; the app sends it as a bearer key.

## Download the models yourself

The app and the service download nothing. The service runs the models' own Python code
(`trust_remote_code`), so it only starts from a snapshot that is exactly the pinned one:
`perception/src/openspan03_perception/pins.json` holds the commit and the sha256 and size of every
file, and the service checks them at every start (see "Model snapshot"). Use `hf download` from
the [`huggingface_hub`](https://huggingface.co/docs/huggingface_hub/guides/cli) package, with
exactly these revisions:

```sh
M=/path/to/models
hf download google/tipsv2-b14 --revision ed1e4dc6b74bf3935ae099e9d5eb30fa96528454 --local-dir $M/tipsv2
# the OWLv2 and SAM 3 repos also hold a pickle copy of their weights, which the service refuses to load:
hf download google/owlv2-base-patch16-ensemble --revision cfd3195ba4ea9592eec887ded089f4c08eff231d --local-dir $M/owlv2 --exclude pytorch_model.bin
# optional, gated (accept the licence on the model page and `hf auth login` first):
hf download facebook/sam3 --revision 3c879f39826c281e95690f02c7821c4de09afae7 --local-dir $M/sam3 --exclude sam3.pt
# or, instead of tipsv2-b14, the larger one:
hf download google/tipsv2-l14 --revision 52847a71eb02a3082c370fbcd98cd799687bd4d0 --local-dir $M/tipsv2
```

| Model | Page | Revision | Size | Licence |
|---|---|---|---|---|
| TIPSv2 B/14 | <https://huggingface.co/google/tipsv2-b14> | `ed1e4dc6b74b` | 785 MB | Apache-2.0 |
| TIPSv2 L/14 | <https://huggingface.co/google/tipsv2-l14> | `52847a71eb02` | 1,953 MB | Apache-2.0 |
| OWLv2 base ensemble | <https://huggingface.co/google/owlv2-base-patch16-ensemble> | `cfd3195ba4ea` | 622 MB | Apache-2.0 |
| SAM 3 (gated) | <https://huggingface.co/facebook/sam3> | `3c879f39826c` | 3,445 MB | SAM License (Meta, custom: read it) |

Licence notes, from the cards at these revisions (the cards are the authority):

- **TIPSv2** (Google DeepMind, paper arXiv:2604.12012): Apache-2.0. The card does not say what
  it was trained on.
- **OWLv2** (Google): Apache-2.0. The card calls it "a research output" whose "primary intended
  users are AI researchers", with no use restriction; it says its image-caption training data
  was crawled from the web and public datasets (YFCC100M), and its detection heads were
  fine-tuned on COCO and Open Images. It adds "(to be updated for v2)": the data section is
  the one written for the first OWL-ViT.
- **SAM 3** (Meta): the SAM License, not Apache-2.0. The repository is gated (you give Meta your
  name, date of birth, country and affiliation), the licence forbids some end uses (military
  or warfare, nuclear, espionage, weapons, export-controlled uses) and passes its terms on to
  anyone you give the weights to. Summary and link in [models.md](models.md#sam-3-optional-detector);
  read the licence itself before you use it.

Do not use another revision or a mirror: the service refuses a snapshot whose files differ from
the pinned ones, and says which file.

## Start it

In Docker (CPU image; `perception/compose.yaml` is its own small file, separate from the app's):

<!-- perception-check: compose -->
```sh
(umask 077; head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > perception.key)
export PERCEPTION_MODELS=/path/to/models PERCEPTION_KEY_FILE=$PWD/perception.key
export PERCEPTION_UID=$(id -u) PERCEPTION_GID=$(id -g)
docker compose -f perception/compose.yaml up -d --build --wait
```

The key file is readable by you alone (mode 0600), so the container runs as your user and group
(`PERCEPTION_UID`, `PERCEPTION_GID`) and not as the image's default `nobody`, which could not
read it: the service would exit at once and restart for ever. The model directory must be
readable by you too (it is, if you downloaded it). Without the two variables `docker compose`
refuses to start and says so.

Or in a Python environment that has the dependencies (see "Running it" for every flag):

```sh
PYTHONPATH=perception/src python -m openspan03_perception --host 127.0.0.1 --port 8103 \
  --key-file perception.key --model-dir $M/tipsv2 --detector-dir $M/owlv2
```

It listens on `127.0.0.1` by default; bind another address only on a network you trust, and
allow only the app's machine to reach the port (the key is sent in clear text over HTTP).

## Tell the app

Settings > Models > Perception: the address (`http://<machine>:8103`), the key, Save, then Test.
The test shows the service's health and which detectors it has loaded. (Headless: set
`OPENSPAN03_PERCEPTION_URL`, and the key file `OPENSPAN03_INFERENCE_KEY_FILE`; see
[providers.md](providers.md).) Remove the address to go back to no boxes and heatmaps.

## Seeing it in the app

System, then Perception, shows what the service reports about itself:

- **Models.** One row for the heatmap model ("Heatmaps and where-answers") and one per detector
  ("Boxes and counts" for the default one, which carries a "Default detector" tag; "Boxes, counts
  and masks (optional)" for SAM 3), each with the model name, its pinned revision (the first 12
  characters, the whole value on hover and for screen readers), and whether it is loaded now.
  "Not loaded (loads when a stream needs it)" is the normal idle state, not a fault.
- **Facts.** The service version (the service does not report one yet, and the panel says so), the
  framework it runs on, the idle unload time and GPU memory when reported, what it offers
  (heatmaps, zoom, boxes and counts, which detectors) and which detectors are not installed.
- **Problems.** The service's own words for a detector it knows but could not set up (for example
  `sam3: no --sam3-dir given`), with any file path or address in them replaced.
- **Age.** "Last read N s ago, as of the page's last refresh": the age of the app's own status probe reading when the page received it (the page refreshes every 15 s).

Reading it costs the service nothing extra: the app already asks `/health` every few seconds to
show its state, the page reads that stored answer, and `/health` answers from the service's
counters without loading a model. When the service does not answer, the panel keeps the last
reading, greyed, with its age. When the app has no address for it, the panel says "Not set up"
and links here. The panel has no buttons: it cannot load or unload anything.

The panel gets the details only if the service accepts the app's key (without it `/health`
answers the status word alone, and the panel says it received no details). The API shape is in
[api.md](api.md#system-status-perception); the MCP `system_status` tool carries a bounded copy
([mcp.md](mcp.md)).

## Running it

Natively, from a Python environment that has the dependencies above:

```sh
PYTHONPATH=perception/src python -m openspan03_perception \
  --host 0.0.0.0 --port 8103 --key-file /path/to/inference_key \
  --model-dir /path/to/models/tipsv2 --device auto --idle-unload-seconds 300 \
  --detector-dir /path/to/models/owlv2-base-ensemble
```

Detector flags: `--detector owlv2|yoloe|none` (default `owlv2`), `--detector-dir`
(the pinned OWLv2 snapshot of "Download the models yourself"),
`--detector-weights` (YOLOE `.pt`), `--detector-dtype auto|float32|bfloat16` (auto:
bfloat16 autocast on a GPU, float32 on the CPU), `--detector-max-batch` (4),
`--detector-text-cache-size` (1024). A missing or broken detector is not fatal: the
service starts without one, `/v1/detect` answers 501 `detector_unavailable` and
`/health` says why in `detector_problem`.

SAM 3 flags: `--sam3-dir` (pinned SAM 3 snapshot, see "Two detectors" below; adds the
`sam3` detector, which a request picks with `"detector": "sam3"`), `--sam3-size`
(input side in px, default 1008; a multiple of 14, fastest at multiples of 336),
`--sam3-dtype auto|float32|bfloat16`, `--detector-residency keep|swap` (default `keep`:
both detectors stay loaded; `swap`: loading one unloads the other). `--detector sam3`
makes SAM 3 the default (and only) detector. A missing SAM 3 snapshot is not fatal
either: `/health` names the reason in `detectors_problems.sam3`.

In Docker (CPU image by default):

<!-- perception-check: run -->
```sh
docker build -f perception/Dockerfile -t openspan03-perception perception
docker run --rm -p 8103:8103 --user "$(id -u):$(id -g)" \
  -v /path/to/models/tipsv2:/models/tipsv2:ro \
  -v /path/to/models/owlv2:/models/owlv2:ro \
  -v /path/to/inference_key:/run/secrets/inference_key:ro \
  openspan03-perception --host 0.0.0.0 --port 8103 --key-file /run/secrets/inference_key \
  --model-dir /models/tipsv2 --detector-dir /models/owlv2
```

`--user` is for a key file that only you can read (mode 0600), as above. Without `--detector-dir`
and its mount the service runs heatmaps only, with no boxes. The container takes the flags you
give after the image name instead of its built-in ones, so the host, port, key and model flags
are repeated.

For an NVIDIA GPU build with `--build-arg TORCH_INDEX=cu128` (any PyTorch CUDA wheel
index name) and run with `--gpus all`. **The CUDA image has not been tested.** On AMD
GPUs the native route with the system's ROCm PyTorch is the tested one (see
"Measured" below).

### Settings

| Flag | Default | Meaning |
|---|---|---|
| `--host` | `127.0.0.1` | bind address |
| `--port` | `8103` | |
| `--key-file` | required | file holding the bearer key (mode 0600; a warning is logged otherwise) |
| `--model-dir` | required | pinned local TIPSv2 snapshot (see "Model snapshot") |
| `--device` | `auto` | `auto` uses the GPU when `torch.cuda` sees one (CUDA or ROCm), else the CPU |
| `--dtype` | `auto` | `auto` = bfloat16 autocast on the GPU, float32 on the CPU; or `float32`, `bfloat16` |
| `--idle-unload-seconds` | `300` | drop the model after this long without requests; `0` = never |
| `--dark-threshold` | per model | override the dark-frame threshold (below) |
| `--max-body-mb` | `8` | request size cap |
| `--max-targets` | `16` | targets per heatmap request |
| `--text-cache-size` | `4096` | phrases kept in the text-embedding cache (CPU memory, about 3-4 KB each) |
| `--frame-cache-size` | `8` | frame encodes kept on the device, keyed by the JPEG's SHA-256; `0` = off |
| `--max-batch-frames` | `8` | distinct frames per image-encoder call |
| `--max-queue` | `256` | queued jobs before 503 `busy` |
| `--cpu-threads` | `4` | pool for JPEG decode, base64, grid encoding and JSON |
| `--threads` | `0` | CPU threads for torch (`0` = torch's default) |
| `--lazy` | off | load the model on the first request instead of at start |
| `--log-level` | `INFO` | log level |

At start the service logs the torch version, the device (with the GPU name), the
dtype, the model id and revision, and the dark threshold. The process sets
`XFORMERS_DISABLED=1`, `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1` itself.

### Model snapshot

TIPSv2's model code is executed (`trust_remote_code`), so the service loads it only from a
local directory and with network access off, and only when the directory is one of the pinned
snapshots of `src/openspan03_perception/pins.json` (shipped with the service, so whoever can write
to the model directory cannot change what it is checked against):

- the snapshot is recognised by the sha256 of its `config.json`; anything else is refused with
  the list of known repositories;
- every `.py` file in the directory (any depth) must be listed in the pin with the same sha256,
  and every pinned `.py` file must be there: a changed, added or missing code file stops the start;
- the other pinned files (tokenizer, configuration) must match their sha256;
- weight files (`*.safetensors`) are checked by size (`hf download` has already verified them);
- pickle-based files (`*.bin`, `*.pt`, ...) are refused: loading them runs code.

`pins.json` records, per snapshot, the repository, the 40-character commit and each file's size
and sha256 as published at that commit. `google/tipsv2-b14` and `google/tipsv2-l14` (both
Apache-2.0) are the supported TIPSv2 models; the repository also selects the model profile
(dark threshold). To pin another revision: download it, read the file hashes from the
repository's page, edit `pins.json`, and run `./x perception`.

## API

Every route except `/health` needs `Authorization: Bearer <key>` (compared in
constant time). Errors are JSON with a stable code:

```json
{"error": {"code": "invalid_image", "message": "not a JPEG (missing the JPEG signature)"}}
```

| Status | Codes |
|---|---|
| 400 | `invalid_request` (also: `"masks": true` for a detector without masks), `invalid_image`, `too_many_targets`, `too_many_texts`, `too_many_parts` (more than 8 multipart parts) |
| 501 | `detector_unavailable` (`/v1/detect` without a detector, or naming one that is not configured) |
| 401 | `unauthorized` |
| 404, 405 | `not_found`, `method_not_allowed` |
| 413 | `payload_too_large` |
| 415 | `unsupported_media_type` |
| 503 | `model_unavailable` (load failed; retried on the next request), `shutting_down`, `busy` (queue full) |
| 500 | `internal` (details only in the service log) |

Wire encodings: grids are `u8-zlib-base64` (row-major `h x w` uint8, value =
round(p x 255), zlib-compressed, base64; about 1 KB, an all-zero grid about 30 bytes).
Vectors are `f32le-base64` (little-endian float32, base64). Embeddings are unit length.

### `GET /health`

Open to anyone, but only the key gets the report: without it the answer is `{"status": ...}`
and nothing else (the report says how the node is used: models, versions, queue, idle time, last
error). `status` is `ready`, `loading`, `idle-unloaded` (model dropped after idle
time; the next request loads it again) or `failed` (with `last_error`; the next request tries the
load again, so the app shows the service as `down` but keeps sending it requests). With the key also: `model`,
`revision`, `device`, `dtype`, `torch`, `grid`, `image_size`, `embed_dim`,
`dark_threshold`, `idle_unload_seconds`, `idle_seconds`, `queue`, cache statistics,
counters (`requests`, `batches`, `loads`, `unloads`, `text_encodes`, `image_encodes`,
`abandoned`: queued jobs dropped before the model because their client had already gone
(timed out or disconnected); `queue` does not count them)
and, on a GPU, `gpu_memory_allocated_mb`. `detector`: null, or `{id, status, model,
revision, device, dtype, input_size, box_threshold, count_threshold, licence, queue,
counters (with `abandoned`), text_cache}` for the default detector; `detector_problem` when there is none;
`detectors`: every configured detector by id (the default one included), each with the
same fields plus `masks` (bool) and `loaded` (bool); `detectors_problems`: why a known
detector is not configured (e.g. `{"sam3": "sam3: no --sam3-dir given"}`);
`capabilities`: `{"heatmap": true, "zoom": true, "detect": bool, "detectors": {"owlv2":
true, "sam3": true, "yoloe": "installed" | "not installed"}}` (code available, not
configured).

### `POST /v1/heatmap`

One JPEG frame and up to 16 targets. JSON:

```json
{
  "image": "<base64 JPEG>",
  "targets": [
    {"id": "ask-1", "target": "person lying on the floor"},
    {"id": "ask-2", "target": "forklift", "negatives": ["truck", "car"]}
  ],
  "dark_threshold": 0.99,
  "embedding": true
}
```

or `multipart/form-data` with an `image` part (the JPEG bytes) and a `request` part
holding the same JSON without `image`.

- `negatives` omitted or `null`: the default 12 negatives (background, wall, floor,
  ground, sky, ceiling, road, grass, tree, building, table, water). A list: those
  instead. `[]`: no negatives (see below). Negatives that share a word with the target
  are always dropped.
- `dark_threshold` (optional, 0..1): overrides the service default for this request.
- `embedding` (default true): include the frame's global embedding.

Response:

```json
{
  "model": "google/tipsv2-b14",
  "revision": "ed1e4dc6...",
  "grid": {"w": 32, "h": 32, "encoding": "u8-zlib-base64"},
  "results": [
    {"id": "ask-1", "target": "person lying on the floor", "negatives": ["background", "wall", "..."],
     "grid": "<base64>", "max": 0.9973, "dark": false, "dark_threshold": 0.99}
  ],
  "embedding": {"dim": 768, "encoding": "f32le-base64", "data": "<base64>"},
  "timings_ms": {"decode": 4.1, "queue": 0.2, "load": 0, "text": 0.3, "image": 14.9, "heatmap": 0.6, "total": 21.0},
  "batch": {"jobs": 1, "frames": 1}
}
```

Per target, each patch's value is the probability of the target among {target,
negatives} (softmax of patch-text cosine / the model's temperature). `max` is the
highest value in the frame. If `max` is below `dark_threshold` the grid is all zeros
and `dark` is true: the target is probably not in the frame. The app gets the raw
`max` and the threshold, so it can apply its own rule. With `negatives: []` the grid is
the min-max normalised cosine, `max` is the highest cosine, and no dark rule applies
(`dark_threshold` is `null`).

Default thresholds (model profile): B/14 0.99, L/14 0.94: the highest value seen on
COCO frames without the target in Phase 0. They have not been checked on camera
footage.

#### Crop-and-zoom for small targets

A target with `"small": true` gets a second pass: a square crop of side
`min(W, H) / zoom` (`"zoom"` in the request, integer 1-4, default 2; 1 = off) centred
on the first pass's peak, encoded again at 448 px. Its result then has a finer grid
(`"w"`, `"h"` = 64 at zoom 2, over the whole frame: the first pass repeated outside the
crop, the zoomed pass inside it) and `"zoom": {"factor", "crop": [x0, y0, x1, y1],
"max", "peak": [x, y]}` (`peak`: the zoomed pass's highest cell, fractions of the frame;
the point to use for "where is it"). Dark targets get no second pass. Measured on 100
small COCO targets: point hit 0.33 -> 0.45 at the zoomed peak (Phase 0: 0.32 -> 0.44);
the argmax of the merged grid only reaches 0.38, so clients that point should use
`zoom.peak`. The app sends frames for small-target asks at up to 896 px so the crop has
detail. Off by default; per ask in the app (`localize.small`).

### `POST /v1/detect`

One JPEG frame (JSON `image` or multipart, as for heatmaps) and up to 16 targets:

```json
{
  "image": "<base64 JPEG>",
  "targets": [
    {"id": "ask-1", "target": "deer"},
    {"id": "ask-2", "target": "person", "negatives": ["mannequin"], "box_threshold": 0.2,
     "count_threshold": 0.4, "max_boxes": 20}
  ],
  "box_threshold": 0.1, "count_threshold": 0.35, "max_boxes": 100, "nms_iou": 0.5
}
```

Request-wide thresholds apply to targets that do not set their own; omitted = the
detector's defaults (OWLv2: box 0.1, count 0.35; YOLOE: 0.1, 0.1; SAM 3: 0.5, 0.6, from
Phase 0). Optional `"detector": "<id>"` picks a configured detector (omitted: the
default); optional `"masks": true` (SAM 3 only) adds each box's instance mask.
Negatives are scored as extra phrases: a box that scores at least as high for one of
the target's negatives is dropped. Answer:

```json
{
  "detector": "owlv2", "model": "google/owlv2-base-patch16-ensemble", "revision": "cfd3...",
  "image": {"w": 1280, "h": 720},
  "results": [
    {"id": "ask-1", "target": "deer", "negatives": [],
     "boxes": [{"box": [0.41, 0.33, 0.52, 0.61], "score": 0.83}],
     "count": 1, "max_score": 0.83, "box_threshold": 0.1, "count_threshold": 0.35}
  ],
  "timings_ms": {"decode": 9.1, "queue": 0.1, "load": 0, "model": 71.0, "post": 0.4, "total": 82.3},
  "batch": {"jobs": 1, "frames": 1}
}
```

`box` is `[x0, y0, x1, y1]` as fractions of the frame; boxes are best first after
class-agnostic NMS (IoU `nms_iou`), at most `max_boxes`, all with `score >=
box_threshold`; `count` = boxes with `score >= count_threshold`. The service keeps no
state between requests: tracking is done by the app.

SAM 3 answers add, per result, `"presence"`: the model's own probability that the
target is in the frame at all (its score of a box is detection x presence). With
`"masks": true` each box has `"mask": {"size": [h, w], "counts": [...]}`: an
uncompressed COCO RLE (column-major run lengths, starting with a run of zeros) of the
instance mask on the model's mask grid (288 x 288 at 1008 px input), which covers the
whole frame (stretch it to the frame's size).

### `POST /v1/embed/text`

JSON only: `{"texts": ["a red car", "a person at the door"], "templates": "plain"}`
(up to 64 texts; `templates` is `plain` (default), `photo` ("a photo of a ...") or
`ensemble` (the 9 templates used for heatmaps)). Returns `{"model", "revision",
"templates", "dim", "encoding", "embeddings": [<base64>, ...], "timings_ms"}`, in the
same space as the image embeddings. Which template set retrieves keyframes best has not
been measured.

### `POST /v1/embed/image`

One JPEG, as JSON `{"image": "<base64>"}` or multipart (`image` part). Returns
`{"model", "revision", "dim", "encoding", "embedding": "<base64>", "timings_ms"}`: the
same global embedding `/v1/heatmap` returns for that frame.

## Instance detector

| Detector | Small-object point hit | Box IoU >= 0.5 (small) | p50 (shared GPU) | Licence | How to get it |
|---|---|---|---|---|---|
| heatmap only (TIPSv2-B/14) | 0.32 | - | 14-36 ms | Apache-2.0 | default |
| heatmap + crop-and-zoom x2 | 0.44 | - | 36 ms | Apache-2.0 | `"small": true` |
| **OWLv2 base ensemble, bf16 (default)** | **0.73** | **0.69** | **82 ms** | Apache-2.0 (code and weights) | the pinned snapshot above |
| YOLOE-26l-seg (optional) | 0.62 | - | 38 ms | AGPL-3.0 (ultralytics and weights) | install it yourself, below |

Numbers from docs/benchmarks/phase0-perception-round2.md (100 small COCO val2017
targets each, GPU shared with other jobs, so latencies are upper bounds). Counting from
instance boxes beat the fast VLM's count readout there. OWLv2 needs only torch,
torchvision and transformers, loads from the pinned local snapshot with network access
off, runs under bfloat16 autocast on a GPU and in float32 on the CPU, embeds each
phrase once (`"a photo of a {phrase}"`, LRU cache) and runs the image tower once per
frame for all its phrases.

### Optional: YOLOE

YOLOE comes from the `ultralytics` package, which is AGPL-3.0; Open-Span-03 does not
depend on it, vendor it or install it. To use it, install it yourself into the
service's Python environment, or (to keep that environment unchanged) into a separate
directory on `PYTHONPATH`:

```sh
python -m pip install --target /opt/openspan03/yoloe-lib ultralytics   # your decision: AGPL-3.0
# download a YOLOE weights file yourself, e.g. yoloe-26l-seg.pt (and its mobileclip text model)
PYTHONPATH=perception/src:/opt/openspan03/yoloe-lib python -m openspan03_perception ... \
  --detector yoloe --detector-weights /path/to/yoloe-26l-seg.pt
```

The adapter is imported only when selected; it sets `YOLO_AUTOINSTALL=False` and
`YOLO_OFFLINE=True` before importing ultralytics so it never pip-installs or downloads
anything. Without the package, `/health` shows `"yoloe": "not installed"` and the
service runs without a detector. A new phrase set costs a class re-embedding (seconds);
the vocabulary is kept until the phrases change.

## Localization in the app

`backend/src/openspan03/services/localization.py` runs one `Localizer` per run, beside
the decision loop (its own task, a one-slot latest-wins hand-over: the beat loop never
waits for it; frames replaced before they were looked at are counted as
`skipped` in `Localizer.stats`; these counters are not shown in the API). It localizes asks that have a `target` and a positive state (bool asks
ON, choice asks with an answer, count asks always). A count ask's target is usually a plural ("birds"); the detectors are asked for one instance of it ("bird", `singular_phrase` in `services/localization.py`), because a plural phrase scored lower on the same photo (OWLv2: 0.25 against 0.40), a new track needs the count threshold, and the ask then counted a bird and drew no box. The heatmap keeps the words of the ask.

- **A crowd: the readout can win.** A count ask's state comes from the detector's count when it
  has a fresh one. At 448 px, the app's picture size, a crowd of dozens is too small for it: on
  a real crowded crossing SAM 3 counted 1 (448 px), 3 (896 px) and 10 (1344 px) people and
  OWLv2 counted 0 at every size, while the language model's readout put 1.00 on `11_plus` at
  every size (probe: `backend/tests/live/test_count_readout_live.py`). So when the readout's top
  option is `11_plus` with a probability of at least 0.9 (`OPEN_TOP_MIN_P`) and the detector's
  count lands in another option, the readout drives the state. The decision row's
  `state_source` says which one drove it (`detector` or `vlm`); the boxes and the heatmap are
  shown as before. Ordinary counts (the readout's top is anything below `11_plus`) are the
  detector's, unchanged. The cure for a count that is too low in a crowd is a larger picture
  size (the stream's picture size, `docs/settings.md`), not this rule.

- **Cadence.** The detector runs per ask at 2 Hz of media time by default
  (`RuntimeConfig.localization.detect_hz`, per ask `spec.localize.detect_hz`; 5 = every
  frame). The heatmap follows the same cadence unless `spec.localize.heatmap` is false.
- **Tracking.** `domain/tracks.py` is a ByteTrack-style tracker written for Open-Span-03
  (Kalman filter, IoU assignment, high/low score two-stage matching, pure numpy,
  deterministic). It steps on every frame the localizer processes: with detections when
  the detector ran, predict-only in between, so boxes move at the frame rate. One
  tracker per run and ask; track ids start at 1 and are never reused in a run. Its
  thresholds come from the detector's (`/health`: high = count threshold, low = box
  threshold).
- **Change gate.** An unchanged frame reuses the last result: no perception call, unless a call
  for that scene failed (heatmaps alone, or all of it): it is made again after `retry_after_s`,
  which is also what makes perception load a failed model again. Count asks are the other exception: once their last detection is as old as a count may be to drive the state
  (`count_max_age_s`, 2 s, or more on a slow stream as in "When boxes are shown"), the
  detectors look again even on an unchanged frame. The gate compares 32 x 32 grey thumbnails
  and misses small things: on the front door demo clip a person who walked up at 59 s never
  made a frame "changed", the count of the empty first second was reused to the end, and the
  count ask stayed at 0 while the model read 1 (before 1.1.2). A yes/no ask's boxes on an
  unchanged frame are still reused without a limit.
- **Degraded.** No detector: the heatmap's hot components are the boxes (no tracks, no
  count), and the stream status says so. Endpoint down: nothing is localized for
  `retry_after_s` (5 s), then it is tried again.
- **Counts.** For `count` asks with a target, the detector count is published in `loc`
  next to the VLM's answer. Which one drives the ask's state is a setting
  (`RuntimeConfig.localization.count_source`, per ask `spec.localize.count_source`;
  default `detector`): a fresh detector count (see "When boxes are shown") is fed to the median
  aggregator instead of the VLM readout; without one (no detector, stale, endpoint down)
  the VLM readout drives it. Decision rows keep the VLM `answer`; the `state` follows
  the configured source; `localizations.count` stores the detector count.
- **Persistence.** One `localizations` row per ask and computed frame (not for
  predict-only steps): grid, boxes, `tracks` and `count` (migration `0005`), written in
  batches of 50 or every second; a bounded buffer drops the oldest rows if the database
  cannot keep up (`rows_dropped` in `Localizer.stats`).
- **Second detector (SAM 3).** Routing is set in `LocalizationConfig` (defaults below);
  each part needs the endpoint to offer `sam3` (`/health` `detectors`) and otherwise
  falls back to OWLv2, with the reason in `Localizer.second_problem`.

  | Setting | Default | Meaning |
  |---|---|---|
  | `box_detector` | `None` | per-beat boxes and tracks: `None` = the endpoint's default (OWLv2); `"sam3"` = SAM 3 is the only detector (boxes, tracks and counts from it; tracker thresholds from its `/health` entry) |
  | `count_detector` | `"sam3"` | count asks: SAM 3's count drives the state when fresh, else the box detector's (as before); `None` = the box detector only |
  | `count_hz` | `0.5` | SAM 3 count calls per count ask, media time |
  | `count_max_age_second_s` | `6.0` | an older SAM 3 count no longer drives the state |
  | `confirm_detector` | `"sam3"` | `Localizer.confirm()`; `None` = off |
  | `confirm_timeout_s` | `4.0` | `confirm()` gives up and answers "unknown" |

  SAM 3 counts run in their own worker per run with a one-slot latest-wins hand-over,
  so a slow call never holds up boxes or beats (a replaced job is counted as
  `second_skipped`); a result for an older frame than the one already stored is
  dropped (`second_stale`); a failing call pauses SAM 3 counts for `retry_after_s`
  (`second_failures`). Count asks are recognised from `LocTarget.count` or from
  the runtime's first `count_for` call for that ask. `Localizer.confirm(ask_id, target,
  jpeg, t_ms)` returns `Confirmation(present, presence, boxes, reason)`: `present` is
  true when SAM 3 boxes the target at its own threshold (score >= 0.5), false when it
  does not, and `None` when it cannot check (off, not offered, down, timeout); at most
  one confirmation per run is in flight. The engine calls it from its background
  confirmation path before publishing an alert-bearing change; it must not be awaited
  on the beat loop. The HTTP client gives SAM 3 requests a 20 s timeout (it loads on
  its first request).

Beat `loc` items (WebSocket `/ws/runs/{id}` and `GET /runs/{id}/localizations`):

```json
{"ask_id": "a1", "w": 32, "h": 32, "grid": "<u8 zlib base64>",
 "boxes": [[0.41, 0.33, 0.52, 0.61]],
 "tracks": [{"id": 3, "box": [0.41, 0.33, 0.52, 0.61], "score": 0.83}],
 "count": 1, "t_ms": 12400, "source": "detector"}
```

`boxes` keeps its meaning (the boxes to draw: the tracked instances with a detector,
heatmap components without one). The new fields are left out when unset, so a
heatmap-only item has exactly the old shape. A 1 x 1 zero grid means no heatmap was
computed. `t_ms` is the frame the result was computed on; it can trail the beat by a
frame or two, and a result older than the limit in "When boxes are shown" is not shown. To draw: boxes as rectangles,
`tracks[].id` as a stable label/colour per id (same id = same object across beats),
`count` next to the ask's VLM answer; a lost track keeps its predicted box for up to
0.6 s.

### When boxes are shown

A beat is sent before its own frame is located, so it carries the result of the
previous beat's frame: a result is always about one beat gap old when it is used. With a
model shared by several cameras beats can be more than 2 s apart (six cameras on one GPU
give each stream a beat about every 2.3 s), so a fixed 2 s limit would hide every box and
heatmap and switch count asks to the language model.

- A result may be as old as the larger of its floor (2 s for boxes and the box detector's
  count, 6 s for a second detector's count) and 1.5 times the stream's recent beat gap,
  and never older than 8 s (`LocalizationConfig.max_age_cap_s`; the factor is
  `max_age_gap_factor`). Beyond the cap a box is not shown and a count asks the model.
- `loc[].t_ms` is the frame the result belongs to, so a viewer can tell how old it is: the
  Watch view marks an overlay from an earlier frame with "N s old". The MCP `get_frame`
  overlay uses the stored result nearest the frame and reports `overlay_offset_ms`.
- The decision row's `state_source` says which source drove a count: `detector` only when
  a result inside the limit was used, otherwise `vlm`.
- On a moving scene a box can lag its object by up to the limit (one beat gap and a half
  at most, 8 s at worst). Not measured on a real install yet.

## How it works

- **Threads.** The aiohttp event loop only does network I/O, auth and validation of
  small fields; `/health` is answered from it without touching the model.
- **One model at a time.** The detector runs on the same single `perception-model`
  thread as TIPSv2: heatmap and detection batches queue behind each other, so two
  models never hit the GPU at once. Both keep their own micro-batching, idle unload and
  text cache. JPEG decode, resize and the OWLv2 preprocessing run on the CPU pool.

  | Work | Thread |
  |---|---|
  | HTTP I/O, auth, field validation, `/health` | event loop |
  | JSON body parsing and base64 decoding, JPEG decode and resize, grid encoding (zlib, base64), response JSON | `perception-cpu` pool (bounded, `--cpu-threads`, default 4) |
  | model load and unload, text encoding, image encoding, heatmap maths | one `perception-model` thread |

  Both pools are owned by the process and shut down on exit. The job queue is bounded
  (`--max-queue`, default 256); beyond it requests get 503 `busy`. A test holds the
  stand-in model inside a 0.6 s image encode and checks that `/health` answers in
  under 100 ms meanwhile.
- **One model lock.** A single worker owns the model; every model call runs on the
  `perception-model` thread. Requests queue jobs; the worker takes everything queued at that moment as one
  batch: all new phrases go through the text encoder in one call, and each distinct
  frame is encoded once (several frames in one call). Concurrent requests for the same
  frame share one image encode.
- **Text-embedding cache.** LRU keyed by (template set, phrase after lower-casing and
  collapsing spaces). Uncached text encoding is the expensive part (Phase 0: 170 ms for
  B/14, 359 ms for L/14, for 4 targets plus 12 negatives x 9 templates); cached, it costs
  nothing. The cache lives in CPU memory and survives an idle unload.
- **Frame cache.** The last few frame encodes, keyed by the JPEG's SHA-256.
- **Idle unload.** After `--idle-unload-seconds` without requests the worker drops the
  model and calls `torch.cuda.empty_cache()`; `/health` says `idle-unloaded`. The next
  request loads it again (`loading`), and its `timings_ms.load` shows the cost.
- **Shutdown.** On SIGTERM or SIGINT the server stops accepting connections, the
  worker finishes the jobs already queued, then the model is unloaded. New work during
  shutdown gets 503 `shutting_down`.
- **GPU paths** (from Phase 0, H7): patch embedding as reshape + matrix product (equal
  to the convolution up to float32 rounding) with cuDNN/MIOpen disabled, so no kernel
  compilation runs on ROCm; the vision attention through
  `scaled_dot_product_attention`; bfloat16 autocast on the GPU. Patch features use
  "value attention" in the last block; the global embedding uses the normal path.
- **Input.** The JPEG is decoded with Pillow (JPEG only, each side at most 8192 px and at most 36 megapixels in all: a bigger picture is refused before it is decoded),
  converted to RGB and resized to 448 x 448 (bilinear), giving a 32 x 32 grid of 14 px
  patches. For OWLv2, which pads the picture to a square, one with a side over 1920 px is
  shrunk to 1920 px first; smaller ones are not changed.

## Tests

Detector tests use a tiny random-weight OWLv2 built from the transformers classes on
the CPU (`tests/tiny_owl.py`); YOLOE is tested against a stand-in `ultralytics`
module. `tests/real_detect_check.py` (and `pytest -m real_weights
tests/test_real_detect.py`) measures `/v1/detect` and crop-and-zoom against a running
service on the COCO pointing set and compares the hit rates with Phase 0.

`./x perception` runs ruff, `mypy --strict` and pytest in a CPU container without
network access (also part of `./x gate`); `./x perception test -k cache` runs a subset.
The tests use a tiny random-weight model with TIPSv2's module layout, so the real
encoder code, the API, batching, caches, auth, limits, idle unload and the codecs run
in a few seconds without weights.

One slow test loads the real weights:

```sh
OPENSPAN03_PERCEPTION_MODEL_DIR=/path/to/tipsv2-b14 OPENSPAN03_PERCEPTION_KEY_FILE=/path/to/key \
  pytest -m real_weights
# or, without pytest:
python perception/tests/real_weights_check.py --model-dir ... --key-file ... --port 8113 \
  --image frame.jpg=person
```

It starts the service on a spare port, compares its grids with a float32 CPU reference
that uses the model's original code (convolution and its own attention), measures
latency, waits for the idle unload and checks a clean shutdown.

## Measured

Measured 2026-12-08 on the inference node (AMD Radeon 8060S, unified memory, PyTorch
2.14.1+rocm7.2, transformers 5.11, Python 3.11, from the existing ROCm environment with
nothing installed), model `google/tipsv2-b14`, `--device auto` (picked the GPU),
bfloat16 autocast. Five COCO val2017 frames (3 large, 2 medium objects; 640 px, mean
150 KB), each with its labelled category as the target and the default negatives,
`dark_threshold` 0 so no grid is zeroed. Grids compared after the uint8 round trip.

| Reference | Pearson r of the grid, min over 5 frames | Per frame |
|---|---|---|
| Phase 0 prototype (`bench/scripts/h7_heatmap`), GPU bfloat16 | 0.99995 | 1.00000, 0.99999, 0.99999, 0.99995, 0.99999 |
| model's original code (Conv2d, own attention), CPU float32 | 0.9991 | 0.99932, 0.99988, 0.99993, 0.99910, 0.99972 |

`max` agreed with the prototype to 1e-3. The argmax patch differs on the 3 frames
whose grid saturates at 1.0 over many patches (ties after quantising); on the other 2
it is the same patch.

Latency, `POST /v1/heatmap`, 1 target + 12 negatives, cached text, frame cache off,
frames in turn, a new connection per request, client on the same machine, under the
GPU lock:

| Run | p50 | p95 | Server total p50 | Image encode (one request) |
|---|---|---|---|---|
| 1 | 39.0 ms | 141.5 ms | 37.4 ms | 31.3 ms |
| 2 | 53.5 ms | 63.7 ms | 51.0 ms | 36.1 ms |

Other jobs kept the GPU 80-100 % busy outside the lock during both runs, so these are
upper bounds, not the idle numbers. An in-process A/B under the same load, interleaved
on 20 frames x 5: the prototype's image path p50 24.9 ms, this service's 24.3 ms; the
minimum of both was 14.4 ms, Phase 0's idle figure (14.5 ms). The service adds no
cost to the model path.

| Check | Result |
|---|---|
| Start to `ready` (B/14, weights cached by the OS) | 2.6-3.1 s |
| `/health` while 8 heatmap requests run at once | 263-503 probes, slowest 6.6 ms |
| Micro-batching of those 8 requests | up to 7 jobs in one batch |
| Idle unload after 20 s | torch GPU memory 780 MB -> 32 MB; `/health` `idle-unloaded` |
| First request after the unload (reload included) | 430-440 ms, then `ready` |
| SIGTERM | exit code 0 |

Not measured: L/14 through the service (same code path; Phase 0 measured it with the
prototype), the CUDA image, the CPU image with real weights, latency on an idle GPU,
keyframe-search quality of the text templates, the dark thresholds on camera footage.

### Detector, crop-and-zoom and localization (2026-12-09)

Real weights, from the existing ROCm environment with nothing installed (code on
`PYTHONPATH`), one service on a scratch port with TIPSv2-B/14 and OWLv2 base ensemble
(bfloat16 autocast) on the one model thread, under the GPU lock; the GPU was shared
with another benchmark (80-100 % busy before the lock), so latencies are upper bounds.
`tests/real_detect_check.py` on the COCO val2017 pointing set (100 targets per size
class, 50 target-absent frames), one request at a time:

| Measure | Small | Medium | Large | Phase 0 (small) |
|---|---|---|---|---|
| `/v1/detect` point hit (top box centre in the GT box) | 0.70 | 0.89 | 0.96 | 0.73 |
| `/v1/detect` top box IoU >= 0.5 | 0.66 | 0.86 | 0.90 | 0.69 |
| `/v1/heatmap` point hit (argmax) | 0.33 | 0.64 | 0.84 | 0.32 |
| `/v1/heatmap` + `"small": true`, zoom 2, `zoom.peak` | 0.45 | - | - | 0.44 |
| same, argmax of the merged 64 x 64 grid | 0.38 | - | - | - |
| target-absent frames with a box | 0.06 (n 50) | | | 0.04 |

Every rate is within its tolerance (max(0.1, 2.5 standard errors)) of Phase 0. Latency
p50 / p95: `/v1/detect` 147.5 / 187.5 ms (an earlier run of the same check: 102 / 186
ms), `/v1/heatmap` 61.6 / 113.8 ms, with zoom 68.7 / 80.4 ms. Both models loaded:
1398 MB torch GPU memory. OWLv2's phrase cache served 348 of 428 lookups.

Live, the app's real beat loop (`backend/tests/live/test_localization_live.py`) from
the app host against that service and the real fast endpoint, batch mode, 5 fps, one
bool and one count ask with the target, detector at 2 Hz:

| Clip | Target | Beats with `loc` | Track ids | Detect calls / processed / unchanged | `loc` lag p50 (max) | Detector counts stored | VLM counts stored |
|---|---|---|---|---|---|---|---|
| security `sec007` (road camera, 320 x 240, 12 s) | car | 59/60 | 1-5 | 14 / 59 / 26 | 200 (600) ms | 0, 3 (12 rows) | 0, 1, 2, 4 |
| wildlife `wl020` (camera-trap burst of 3 frames, each held 2 s, 6 s) | dog | 29/30 | 1 | 2 / 30 / 28 | 200 (200) ms | 0, 1 | 0, 1 |
| wildlife, repo fixture `camera_trap_heron.webm` (10 s) | bird | 24/25 | 1 | 2 / 25 / 23 | 200 (800) ms | 1 | 0, 1 |

Not measured: the CPU path with real OWLv2 weights, YOLOE through the service (the
adapter is tested against a stand-in module only), idle-GPU latency, tracking quality
on long footage (the Phase 0 tracker benchmark covers identity on 60-frame clips).
