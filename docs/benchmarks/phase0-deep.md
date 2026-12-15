# Phase 0: deep model and embeddings (H9), grounding (H8), lifecycle (H6)

Measured on the inference node (AMD Strix Halo iGPU, Vulkan llama.cpp build, one request at a time, each timed request holding the shared GPU lock). Other Phase 0 benchmarks ran on the same GPU between my requests, never during them.

- Deep model: Qwen3.5-9B Q4_K_M + F16 mmproj, `llama-server -c 32768 -np 1 -fa on --jinja`.
- Fast model (grounding comparison only, used as it was running): Qwen3.5-2B Q4_K_M + mmproj.
- Embedder: Qwen3-Embedding-0.6B Q8_0, `llama-server -c 8192 -np 4 --embedding --pooling last`.
- Scripts: `bench/scripts/h9_deep.py`, `bench/scripts/h9_embed.py`, `bench/scripts/h8_grounding.py`; prompts, schemas and test cases in `bench/scripts/prompts/`.
- Images: COCO val2017 images with licence id 4 (CC BY 2.0) only, fetched at run time from images.cocodataset.org; COCO annotations are CC BY 4.0. Nothing is in git.

Latencies are wall-clock seconds from the client on the same host as the server. They are upper bounds taken on a GPU shared with other work, not idle-GPU numbers (idle-GPU fast-model latency: [latency-idle.md](latency-idle.md)). The deep model decodes at about 32-35 tokens/s, so output length dominates every latency below.

## 1. Ask compiling

`h9_deep.py compile --mode schema|none --frame 0|1 --think 0|1`. 30 questions (`prompts/scenes.json`: 16 yes/no of which 5 "has X happened" and 2 "is ... making progress", 6 how-many, 8 which/what/where) compiled into an AskSpec (`prompts/askspec.schema.json`, system prompt `prompts/compile_system.txt`). "schema" sends `response_format: {type: json_schema}`; "none" sends the same prompt without it. "frame" adds one COCO photo matching the question. Temperature 0.2. "Auto-judge clean" = right kind, context and latch for the wording, labels A, B, C..., yes/no/abstain for bool, an abstain option, exit_p < enter_p, alert key is an option.

| condition | n | JSON valid | schema valid | auto-judge clean | p50 s | p95 s | mean output tokens |
|---|---|---|---|---|---|---|---|
| json_schema, no frame, thinking off | 30 | 30/30 | 30/30 | 26/30 | 5.5 | 8.9 | 240 |
| json_schema, with frame, thinking off | 30 | 30/30 | 30/30 | 26/30 | 6.0 | 9.5 | 230 |
| no constraint, no frame, thinking off | 30 | 30/30 | 17/30 | 14/30 | 5.6 | 8.8 | 233 |
| json_schema, no frame, thinking on (first 10 questions) | 10 | 6/10 | 6/10 | 6/10 | 123 | 205 | 4308 |

- Thinking on is not usable for compiling: 4/10 hit the 6000-token cap while still reasoning (no JSON at all), the other 6 took 68-126 s and produced the same specs as thinking off (same kind, probe, options and latch). The run was cut to 10 questions for that reason.

- json_schema worked every time (also together with thinking: the grammar applies after the reasoning block), so no GBNF fallback was needed or tested.
- Without the constraint the JSON still parses, but 13/30 miss `aggregate.latch` (every count/choice ask). Keep the schema on.
- Latency is ~5 s for a yes/no spec and ~7-9 s for counts and choices (more options = more tokens). Prompt processing is small: the 840-token system prompt is reused from cache (prompt_n ≈ 20 without a frame, ≈ 290-330 with one).
- Adding a frame costs about 0.5 s.

My judgement of every output (no frame / with frame), beyond the auto-judge:

| question | no frame | with frame |
|---|---|---|
| Has the motorcycle left? | **bad**: probe "Is the motorcycle still present?", latched, alert on "no": the latch holds the wrong polarity | weak: "Is the motorcycle currently leaving the scene?" latched; only fires if a beat lands on the moment it leaves |
| Is the person making progress? | **bad**: probe "Is the person moving forward or backward in this frame?" | **bad**: context frame, probe "actively working on a task" (progress lost) |
| Is she making progress on her work? | ok (window, "actively working") | **bad**: context frame, "actively typing or using the laptop" |
| Which way is the bus going? | ok (window, forward/backward/left/right/stationary) | **bad**: context frame, options only left/right, no "stopped" |
| Has she used her phone? | ok ("holding or looking at a phone", latched) | **bad**: "phone visible in her hand or on the ground near her", latched: a phone lying on the grass latches true |
| other 25 | sensible | sensible |

So 28/30 sensible without a frame and 26/30 with one. The frame makes choice options concrete (sidewalk/grass for "Where is the woman sitting?", milking pump/bucket for "What is the woman holding?", "green double-decker bus" as target) but pulls probes toward what is visible right now, which hurts "progress" and "direction" questions. Recommendation: compile from the wording alone, use the frame only to propose choice options, and let the heuristic decide context=window for "progress/direction/getting fuller" wording. Minor everywhere: the model sets `alert.on = "yes"` on most bool asks, including harmless ones ("Is the bus at the stop?"); alerts should default to off and be set by the user.

## 2. Scene notes

`h9_deep.py notes --frames 1|2`: 10 COCO photos (`prompts/scenes.json`), the three asks of each scene with a made-up current state (bool "yes (p=0.82)", count "3 (p=0.64)", choice "abstain"), output schema `prompts/note.schema.json`, thinking off. For 2 frames the "previous keyframe" is a synthetic 85 % centre crop of the same photo (a small zoom), since COCO has no video.

| frames | n | JSON valid | schema valid | p50 s | p95 s | prompt tokens p50 | prompt ms p50 | output tokens p50 | note words p50 |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 10 | 10/10 | 10/10 | 6.1 | 8.9 | 387 | 554 | 206 | 30 |
| 2 | 10 | 10/10 | 10/10 | 5.9 | 8.6 | 696 | 990 | 178 | 28 |

- Content was right where I checked (bus route number "61" read correctly, green double-decker, four dogs, police motorcycle at night), with one clear error: for the empty kitchen the note says "The microwave door is open, and the oven door is also open" in both conditions. Both are closed; the model copied the ask states I gave it ("Is the microwave door open? -> yes"). Notes must not be fed ask states as facts, or the prompt must label them as unverified.
- With two frames the model describes change ("camera angle has shifted slightly", "a seagull walks into the frame") and sometimes invents one ("a red phone and a pink wallet are now visible": they were cropped out of the zoomed frame, so that is literally true but not an event).
- Most of the time is output: ~200 tokens of note + entities at ~33 tokens/s. A shorter entity list would cut it.

## 3. Evidence-bound Q&A

`h9_deep.py qa --evidence text|keyframes`: 4 streams × 6 invented notes with ids and timestamps (`prompts/qa_cases.json`), 10 answerable and 10 unanswerable questions, system prompt `prompts/qa_system.txt` (cite as `[id time]`, otherwise start with "No evidence:"). Streaming; TTFT = first content token. "Correct citation" = not refused, cites at least one gold note, cites no unknown id. "keyframes" attaches 4 COCO photos to 4 notes of the street stream (5 questions).

| condition | answerable: correct citation | unanswerable: correct refusal | TTFT p50 s | TTFT p95 s | total p50 s | total p95 s | prompt tokens p50 |
|---|---|---|---|---|---|---|---|
| notes only, thinking off | 8/10 | 10/10 | 0.30 | 0.34 | 1.12 | 2.14 | 288 |
| notes + 4 keyframes, thinking off (street, 5 q) | 3/3 | 2/2 | 2.04 | 2.10 | 2.85 | 3.03 | 1457 |

- Thinking on is not usable for compiling: 4/10 hit the 6000-token cap while still reasoning (no JSON at all), the other 6 took 68-126 s and produced the same specs as thinking off (same kind, probe, options and latch). The run was cut to 10 questions for that reason.

- No invented facts and no invented citations in 25 answers. Both misses are over-refusals: "Did anyone get hurt at the dock?" ("the notes show a worker stumbling and holding his wrist, but do not state whether he was hurt") and "Was the stove left on in the evening?" ("No evidence: the notes show the stove was turned off at 18:58:41": right answer, wrongly framed as no evidence and uncited). A prompt line such as "if the notes imply the answer, answer and cite" should fix both; not re-measured.
- Four keyframes add ~1170 prompt tokens and ~1.7 s to the first token.

## 4. Event confirmation (one-token readout on the deep model)

`h9_deep.py confirm`: image first, then "Question: Is there {target} in this frame?\nA. yes\nB. no\nAnswer with the letter only.", `max_tokens=1, logprobs, top_logprobs=10, cache_prompt, thinking off`; p(yes) = P(A) / (P(A) + P(B)), adding up "A" and " A". 10 scene photos × 3 checks (2 labelled present, 1 absent, truth from COCO labels, `prompts/confirm_checks.json`).

| server setting | ask on the image | n | p50 ms | p95 ms | prompt tokens p50 | accuracy |
|---|---|---|---|---|---|---|
| default | first (new image) | 10 | 542 | 709 | 339 | 10/10 |
| default | 2nd and 3rd ask, same image | 20 | 532 | 797 | 339 | 20/20 |
| `--checkpoint-min-step 0` | first (new image) | 10 | 567 | 680 | 339 | 10/10 |
| `--checkpoint-min-step 0` | 2nd and 3rd ask, same image | 20 | 548 | 666 | 339 | 20/20 |

- About 0.55 s per check, 30/30 correct, P(A)+P(B) ≥ 0.998 every time; absent targets got p(yes) ≤ 0.05, present ones ≥ 0.83.
- **The image is not reused between different questions on the deep model**: every check reprocesses the whole prompt (`cache_n = 0`), with or without `--checkpoint-min-step 0`. A repeat of the identical prompt does hit the cache (prompt_n 4, 62 ms instead of 629 ms). Qwen3.5 is a hybrid (recurrent) model, so llama.cpp can only resume from a saved checkpoint, and none is placed at the end of the image. Budget ~0.5 s per deep check per image, or put several checks into one request.
- A first version of the script read the logprobs wrongly ("A" and " A" collided in a dict); those numbers were discarded.

## 5. H8 grounding (box JSON)

`h8_grounding.py prepare|run|report`: 40 COCO val2017 photos (CC BY 2.0 only), each with a target category that has exactly one labelled instance covering 2-60 % of the image, 40 different categories, no "person". Four wordings (`prompts/grounding.json`): `native` = Qwen's usual "Locate the {target} in the image and output its bbox coordinates in JSON format." with no constraint; `plain`, `norm1000`, `pixels` = asks for `{"bbox_2d": [x1, y1, x2, y2], "label": ...}` under json_schema, saying nothing, "0-1000 relative", or "pixels, the image is W×H". IoU is computed under both readings of the numbers. Thinking off, temperature 0. Fast model as it was running: `--image-min-tokens 64 --image-max-tokens 256` (one `native` request ran while it had 256/256).

| model | prompt | n | JSON valid | mean IoU (read as 0-1000) | IoU ≥ 0.5 (0-1000) | mean IoU (read as pixels) | p50 s | p95 s |
|---|---|---|---|---|---|---|---|---|
| deep 9B | native | 40 | 40/40 | 0.869 | 38/40 | 0.027 | 2.26 | 2.38 |
| deep 9B | plain | 40 | 40/40 | 0.845 | 37/40 | 0.027 | 2.29 | 2.52 |
| deep 9B | norm1000 | 40 | 40/40 | 0.868 | 38/40 | 0.027 | 2.10 | 2.29 |
| deep 9B | pixels | 40 | 40/40 | 0.848 | 37/40 | 0.027 | 1.62 | 2.19 |
| fast 2B | native | 40 | 40/40 | 0.785 | 36/40 | 0.029 | 0.40 | 0.48 |
| fast 2B | plain | 40 | 40/40 | 0.819 | 37/40 | 0.025 | 0.83 | 1.10 |
| fast 2B | norm1000 | 40 | 40/40 | 0.823 | 39/40 | 0.027 | 0.80 | 0.89 |
| fast 2B | pixels | 40 | 40/40 | 0.821 | 39/40 | 0.025 | 0.48 | 0.67 |

- **Coordinate convention: always 0-1000 normalised**, for both models, even when the prompt says pixels and gives the image size (pixel reading: IoU 0.03). Map with x·W/1000, y·H/1000.
- The `native` wording returns a fenced list `[{"bbox_2d": [...], "label": ...}]`; it parses every time.
- One "miss" is a COCO label error: the "laptop" box in image 301421 is the mouse pad; both models boxed the monitor. Without it the deep model has 38/39 at IoU ≥ 0.5 with the native or norm1000 wording.
- Prompt: `norm1000` under json_schema is best overall (deep 0.868, fast 0.823 with 39/40). On the deep model the native wording is just as good.
- Output is ~34-44 tokens; prompt ~260-360 tokens (image included).
- **Recommendation: yes, use VLM box JSON for event boxes**, with the `norm1000` wording and json_schema. The fast model is within 0.05 IoU of the deep one at 0.5-0.8 s instead of ~2 s, so ask it for the box when an event fires; use the deep model only when it is already looking at the frame (confirmation). Not tested: targets with several instances, small objects under 2 % of the image, and "where" questions without a named object.

## 6. Embeddings

`python3 h9_embed.py info|throughput|retrieval`

| property | value |
|---|---|
| dimension | 1024 |
| output norm | 1.000 (already L2-normalised) |
| tokens for "hello world" | 3 (the server appends the end token itself; no manual `<|endoftext|>` needed) |

Throughput, 256 short notes (14.8 tokens each on average) per row, one client:

| texts per request | requests | texts/s | tokens/s | request p50 ms |
|---|---|---|---|---|
| 1 | 256 | 113 | 1672 | 9 |
| 8 | 32 | 131 | 1945 | 60 |
| 32 | 8 | 134 | 1991 | 239 |

Batching barely helps: one note embeds in about 9 ms, and a full batch of 32 takes 239 ms. Embedding is not a bottleneck for notes written every few seconds.

Retrieval sanity test: 60 short scene notes and 20 paraphrased queries, each with one known best note (`prompts/embed_retrieval.json`), cosine similarity over all 60:

| query form | top-1 | top-3 | mean rank of best note |
|---|---|---|---|
| raw query | 14/20 | 18/20 | 1.65 |
| with instruction prefix | 17/20 | 19/20 | 1.30 |

The instruction prefix (`Instruct: Given a question about what a camera saw, retrieve the scene note that answers it\nQuery: `, queries only, notes embedded plain) helps: +3 top-1. Misses with the prefix:

- "who collected the delivery from the front door": rank 3; top-1 was the note about the driver dropping the box off.
- "did someone make tea in the morning": rank 4; top-1 was "Someone left a coffee cup on the server cabinet."
- "office equipment broke down": rank 2; top-1 was "The office is empty and the overhead lights are off."

All three are the kind of near-miss that full-text search or a re-rank by the deep model would fix; hybrid retrieval as planned is the right call.

## 7. Lifecycle (H6)

`h9_deep.py lifecycle` stops the server, starts it, polls `/health` every 50 ms, then reads process RSS (`/proc/<pid>/status`) and the GPU memory charged to the process (amdgpu `fdinfo`, `drm-memory-gtt` + `drm-memory-vram`). With `--sleep-idle-seconds` it waits for `/props` to report `is_sleeping`, reads memory again and times the next request. Model files were in the page cache (warm disk); a cold-disk start was not measured (needs dropping caches, which needs root).

### Embed

| measure | value |
|---|---|
| start to `/health` 200 | 0.67 s |
| RSS after load | 164 MiB |
| GPU memory of the process | 1698 MiB |
| first request after start | 12 ms (then 8 ms) |
| asleep after idle (`--sleep-idle-seconds 15`) | 15.06 s |
| GPU memory while asleep | 2.6 MiB (1696 MiB released) |
| RSS while asleep | 166-171 MiB (not released) |
| first request after sleep (wake) | 0.52 s (3 cycles: 0.524, 0.523, 0.523) |
| request after wake | 8-10 ms |
| GPU memory after wake | 1698 MiB, same every cycle (no leak over 3 cycles) |

### Deep

| measure | value |
|---|---|
| start to `/health` 200 (model + mmproj, warm page cache) | 1.85 s / 1.80 s (2 starts) |
| RSS after load / after first requests | 276 MiB / 328 MiB |
| GPU memory of the process | 8095 MiB |
| first request after start ("Say OK.", 2 tokens) | 0.15 s (then 0.08 s) |
| asleep after idle (`--sleep-idle-seconds 30`) | 30.12 s |
| GPU memory while asleep | 57 MiB (8038 MiB released) |
| RSS while asleep | 285-289 MiB (not released) |
| first request after sleep (wake) | 1.89 s / 1.91 s (2 cycles) |
| request after wake | 0.08-0.12 s |
| GPU memory after wake | 8095 MiB both cycles (no growth) |

Sleep is clean on this build for both servers: the GPU memory goes back to the OS and returns unchanged on wake. Waking costs about the same as a cold start (deep ~1.9 s, embed ~0.5 s), so the plan's `--sleep-idle-seconds 300` default is safe for both; the first question after a quiet period pays ~2 s on the deep model. Both servers were restarted with their default flags afterwards (deep: qwen3.5-9b without sleep; embed running).

## Not measured

- Cold start from a cold disk (page cache not dropped; needs root).
- GBNF grammar instead of json_schema: json_schema never failed, so it was not needed.
- Thinking on: only 10 compile questions and 7 Q&A questions (stopped because it was far too slow; see above).
- Concurrent requests on any server; grounding of targets with several instances or under 2 % of the image.
- Re-running the Q&A prompt with the over-refusal fix.
