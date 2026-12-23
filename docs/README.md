# Documentation

Open-Span-03 watches a video stream and answers plain-English questions about it, all the time,
on your own hardware. This is the map of its documentation. Numbers in these pages are
measured, with their date and conditions in the page they are quoted from; where nothing
was measured the page says so.

## What to read first

| You want to ... | Read, in this order |
|---|---|
| **try it out** | [install.md](install.md) (path A, one machine), then [templates.md](templates.md) for the sets of questions per kind of camera, [demos.md](demos.md) for the demo clips and [webcams.md](webcams.md) to watch a public camera |
| **run it at home** | [install.md](install.md) (the app), [providers.md](providers.md) (pointing it at your models), [acceptance.md](acceptance.md) to prove it works, [settings.md](settings.md), [operations.md](operations.md), [backup.md](backup.md), [upgrade.md](upgrade.md) and [models.md](models.md) (suggested models) |
| **connect an agent or a script** | [api.md](api.md), [examples.md](examples.md), [mcp.md](mcp.md), [alerts.md](alerts.md) for webhooks, [sources.md](sources.md) for what a stream can be |
| **operate it** | [operations.md](operations.md) (start at its table of contents), [settings.md](settings.md), [backup.md](backup.md), [alerts.md](alerts.md), [threat-model.md](threat-model.md) |
| **develop it** | [CONTRIBUTING.md](../CONTRIBUTING.md), [development.md](development.md), [design/](design/), the benchmark pages for why things are as they are |

## Every document

**Using and installing**

| Page | What it is |
|---|---|
| [install.md](install.md) | The two supported installs: everything on one machine, or the app here and the models on a GPU machine |
| [aio.md](aio.md) | The all-in-one container: web, API and database in one `docker run`, its data, upgrade and backup |
| [settings.md](settings.md) | Every setting with its default; the app's table is generated from the code and checked by `./x docs` |
| [operations.md](operations.md) | Running the stack: ports, first run, deploying, rolling back, monitors, limits, what happens when things break |
| [backup.md](backup.md) | Backup, verify, restore and disaster recovery with `tools/openspan03-backup` |
| [upgrade.md](upgrade.md) | The order of steps to move to a newer release and back |
| [acceptance.md](acceptance.md) | `tools/acceptance`: proves a real install works with the real models; run it after an install or an upgrade; what each failure means; what the test stack fakes |
| [templates.md](templates.md) | Camera templates: sets of questions for a kind of camera that you use with your own stream link, the four built-in ones, templates of your own |
| [demos.md](demos.md) | The five demo clips (a separate section of the Templates page), their clips and licences, and what each was seen to do |
| [webcams.md](webcams.md) | Watching a public webcam; the starter list of 51 feeds and what each one's terms say |

**How it works**

| Page | What it is |
|---|---|
| [asks.md](asks.md) | The kinds of ask, how a yes/no answer becomes a state, sensitivity |
| [providers.md](providers.md) | Pointing the app at your model servers (Settings > Models): roles, precedence, the test call, address policy |
| [models.md](models.md) | The models, the profiles, High detail, what was measured |
| [perception.md](perception.md) | The perception service: heatmaps, boxes, counts, image vectors |
| [sources.md](sources.md) | Cameras, links, HLS, browser push; URL policy and credentials |
| [alerts.md](alerts.md) | Alert rules, incidents, webhook delivery and signatures |
| [memory.md](memory.md) | What is remembered, for how long, search and questions about the past |
| [roadmap.md](roadmap.md) | What exists, the known limits, what is not planned |
| [known-issues.md](known-issues.md) | What is known to be wrong, weak or unproven in this release |

**Reference**

| Page | What it is |
|---|---|
| [api.md](api.md) | The HTTP API and WebSockets (the schema is [openapi.json](openapi.json)) |
| [mcp.md](mcp.md) | The MCP server for agents |
| [examples.md](examples.md) | Four short scripts that use the API, run by a test |
| [threat-model.md](threat-model.md) | What is protected, from whom, and what is not |
| [licenses.md](licenses.md) | FFmpeg and the other parts that are not Python or npm packages |
| [development.md](development.md) | CI and the FFmpeg build |

**Measurements** (records of single runs, with dates and conditions; the conclusions are on the pages above)

| Page | What it is |
|---|---|
| [benchmarks/vs-span-03.md](benchmarks/vs-span-03.md) | Span-03's published figures next to ours, with the caveats; no head-to-head was run |
| [benchmarks/latency-idle.md](benchmarks/latency-idle.md) | Speed of the fast model on an idle GPU |
| [benchmarks/phase0-engine.md](benchmarks/phase0-engine.md) | Readout routes, image reuse, speed of the fast models |
| [benchmarks/phase0-accuracy.md](benchmarks/phase0-accuracy.md), [round 2](benchmarks/phase0-accuracy-round2.md) | Accuracy of the fast-model candidates on 746 labels |
| [benchmarks/template-trial.md](benchmarks/template-trial.md) | Two built-in camera templates run once on real demo clips: the answers, unlabelled, no accuracy claimed |
| [benchmarks/template-trial-more.md](benchmarks/template-trial-more.md) | The other two built-in camera templates (Driveway, Shop or office) run once on four open surveillance clips, compared with a by-eye timeline |
| [benchmarks/phase0-events.md](benchmarks/phase0-events.md) | What the debounced state finds in whole clips |
| [benchmarks/wildlife-loop.md](benchmarks/wildlife-loop.md) | Wildlife counts and species through the product loop, and what the frame size does |
| [benchmarks/robot-accuracy.md](benchmarks/robot-accuracy.md) | Why the robot clips and the object-in-container ask miss the bar, and what was tried without training |
| [benchmarks/escalation-beats.md](benchmarks/escalation-beats.md) | Whether deep-model confirmation costs beats |
| [benchmarks/phase0-deep.md](benchmarks/phase0-deep.md) | The deep model, embeddings, grounding, model sleep |
| [benchmarks/phase0-heatmap.md](benchmarks/phase0-heatmap.md) | Heatmaps with TIPSv2 |
| [benchmarks/phase0-perception-round2.md](benchmarks/phase0-perception-round2.md), [SAM 3](benchmarks/phase0-perception-sam3.md) | Detectors, counts, trackers, retrieval |

**Design** (for people changing the interface): [design-system.md](design/design-system.md), [live-screens.md](design/live-screens.md), [phase7-screens.md](design/phase7-screens.md), [review-checklist.md](design/review-checklist.md), [watch-api-contract.md](design/watch-api-contract.md). The README screenshots and how each was made: [img/README.md](img/README.md).

## Words used in these pages

| Word | Means |
|---|---|
| **stream** | One thing Open-Span-03 watches: an uploaded file, a network camera, frames pushed from a browser, or a demo clip. A stream has asks and, over time, runs |
| **ask** | A plain-English question about a stream, compiled once into a form the engine can run: yes/no, a choice, a count or a trend over a few seconds |
| **beat** | One round of the engine on one frame: every ask that is due is put to the model about that same picture |
| **reading** | The model's answer to one ask on one beat: a probability for each option. The readings per second a stream gets depends on the model, the image size and the number of asks ([models.md](models.md#what-was-measured)) |
| **state** | What an ask shows and alerts follow: the readings smoothed over time, so one odd frame does not flip it (yes/no asks: [asks.md](asks.md#yesno-asks-the-state-machine)) |
| **run** | One pass of a stream through its source, from start to stop or the end of the file. Its decisions and events belong to it |
| **monitor** | A camera stream switched on to be kept running by itself, on a schedule, with restarts ([operations.md](operations.md#monitors)) |
| **incident** | A stretch of time in which an ask's state stays on its alert answer; short gaps (the cooldown) do not end it ([alerts.md](alerts.md)) |
| **alert** | What is raised once for an incident and delivered to webhooks (at least once: de-duplicate on the `X-OpenSpan03-Delivery` header) and the Events list |
| **standard** | The normal level of detail: the fast model server reads each picture at 256 image tokens (the default profile) |
| **High detail** | A per-stream switch that sends that stream's readings to a second fast server at 512 image tokens: sharper for small things, about 40 % fewer readings a second ([models.md](models.md#high-detail-per-stream)) |
| **profile** | A named set of models for the four server roles (fast, deep, embed, perception): `default`, `quality`, `speed`, `gpu-12gb`, `cpu-small` ([models.md](models.md#profiles)) |
| **provider** | A model server the app is pointed at, on this machine or another, one per role ([providers.md](providers.md)) |
