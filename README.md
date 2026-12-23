# Open-Span-03

**Ask a camera a question in plain English and get the answer continuously, on your own hardware.**

Open-Span-03, an unofficial open-source project, watches video streams and keeps answering the questions you give it: yes or no,
how many, which one, where. It draws boxes and heatmaps on the picture, remembers what it saw,
and raises alerts. Nothing leaves your machines. It is assembled from open models; no model is trained.

![The live view: a highway at dusk with a heatmap and tracked car boxes on the video, the decision ribbon, events, and in the right-hand column four questions with their answers above the stream settings](docs/img/watch.webp)

*The live view on a real clip, with real model answers shown as they came (the questions are at the top of the right-hand column, the stream settings below them): "cars in the frame" is yes, "how many cars" is 11 or more, and the truck and street-light questions show "No clear reading". The faint warm tint over the road is the heatmap of the "cars" ask (a fill, with no outline). How each screenshot was made: [docs/img/README.md](docs/img/README.md).*

> Open-Span-03 is an unofficial, independent, open-source project inspired by Respan's Span-03
> announcement. It is not affiliated with or endorsed by Respan and contains none of its code or
> models. Span-03 is a product of Respan; the name appears here only to say what inspired this project.

## More examples

Three more live views on real clips, with real model answers shown as they came, and the clip, the moment and the questions chosen by us (how: [docs/img/README.md](docs/img/README.md)). Each shows the video and asks of the matching [demo clip](docs/demos.md), with the boxes and heatmaps the app draws on its own.

![The live view of an entrance camera: a person with a backpack at the doors; the asks "Is anyone in the entrance hall?" yes 98 %, "Has someone come in through the doors?" yes 93 %](docs/img/sample-people.webp)

*People: an entrance camera 1 min 8 s into the clip. Anyone in the hall: yes 98 %; has someone come in through the doors: yes 93 %. Both are right. No box or heatmap is drawn: the perception service finds no person on this clip (known limit, [docs/img/README.md](docs/img/README.md)).*

![The live view of a garden camera trap with one deer walking towards the camera, a box labelled "#1 deer" on it; the asks "Has a deer visited?" yes 99 %, "Which animal is in view?" deer 100 %, "How many animals are visible?" 1](docs/img/sample-animals.webp)

*Animals: a camera-trap photo of one deer, with the app's tracked box on it. Has a deer visited: yes 99 %; which animal: deer 100 %; how many animals: 1 (detector 1, model 1). All three are right.*

![The live view of a robot arm over a table with a cup; a box labelled "#1 marker" on the marker lying on the table; the asks "Where is the marker?" elsewhere 87 %, "Has the marker been put in the cup?" no 96 %, "Is the robot arm moving?" with no clear reading](docs/img/sample-state.webp)

*An object in a state: a robot arm told to put the marker in the cup, 10 s in, with the marker still on the table (the box is on it). Where is the marker: elsewhere 87 %; marker in the cup: no 96 %; both right. Arm moving: "No clear reading". Robot footage is our weakest ([what to expect](#what-to-expect)): 2 s later the "where" ask said "in gripper" while the marker was still on the table (details in [docs/img/README.md](docs/img/README.md)).*

## What it does

| | |
|---|---|
| **Continuous answers** | "Is the gate open?", "How many people are in view?", "Which animal is this?" Each question is answered one to two times a second and smoothed into a state that does not flicker ([asks](docs/asks.md)). |
| **Any stream** | RTSP cameras, HLS and page links, public webcams (a starter list of 51; each feed is subject to its owner's terms, shown with each entry: [whose terms apply](docs/webcams.md#whose-terms-apply)), uploaded files, or a browser tab pushed from your own screen ([sources](docs/sources.md), [webcams](docs/webcams.md)). |
| **Where, not only whether** | Optional boxes, heatmaps and detector-backed counts drawn on the live picture ([perception](docs/perception.md)). |
| **Alerts** | Rules on any answer ("yes for 5 seconds"), incidents with the frame that caused them, signed webhooks delivered at least once ([alerts](docs/alerts.md)). |
| **Memory** | Short notes of what happened, rolled up by ten minutes, hour and day, with search and questions about the past ([memory](docs/memory.md)). |
| **For agents and scripts** | A documented HTTP API, a WebSocket feed, and an MCP server so an AI agent can add a camera, ask a question and wait for the answer ([api](docs/api.md), [mcp](docs/mcp.md), [examples](docs/examples.md)). |

![Memory page with search results, keyframes, notes and a cited answer to a question about the past](docs/img/memory.webp)

*Memory: a search for "headlights", keyframes, the notes behind them and a question about the past, answered from those notes.*

![System page: the fast, deep, perception and embed model servers, all ready, with the model each reports and its slots, and the Perception panel listing the heatmap model and the detectors with their revisions and whether each is loaded](docs/img/system.webp)

*System: the four model servers, each ready, with the model it reports, and the Perception panel: which models the perception service has, their revisions and whether each is loaded.*

## How it fits together

```mermaid
flowchart LR
  cam[Cameras, links,<br/>files, screen] --> app
  subgraph app[Open-Span-03: three containers]
    web[Web UI] --- api[API and watch loop] --- db[(PostgreSQL)]
  end
  api -->|every reading| fast[fast model<br/>required]
  api -.->|confirm, notes| deep[deep model]
  api -.->|search vectors| embed[embeddings]
  api -.->|boxes, heatmaps| perc[perception add-on]
  api --> out[Alerts and webhooks,<br/>API, WebSocket, MCP]
```

The app is three containers: web, API and database. **It does not download or start any
model.** You run a model server and point the app at it under *Settings > Models*; the page
lists suggested models for each role and the command that serves them. The supported server is
llama.cpp's `llama-server`. Each role has its own address, so everything can sit on one
machine with a GPU or be spread over several.

| Role | Needed | Does | Suggested model |
|---|---|---|---|
| fast | yes | reads each picture and answers every question | Decision-4B (Q4_K_M), 256 image tokens |
| deep | no | compiles questions, confirms changes, writes notes | Qwen3.5-9B |
| embed | no | vectors for memory search | Qwen3-Embedding-0.6B |
| fast, high detail | no | a second fast server with more image tokens, per camera | Decision-4B, 512 image tokens |
| perception | no | boxes and heatmaps; a separate small service in this repository | TIPSv2, OWLv2, optionally SAM 3 |

The suggested set is about 11 GB of model files. Smaller and larger sets, and what each was
measured to do, are in [docs/models.md](docs/models.md).

## Quick start

You need Linux with Docker and the Compose plugin, and a running `llama-server` with a vision
model. The full install is [docs/install.md](docs/install.md); in short:

```sh
git clone https://github.com/joeglenn/open-span-03.git && cd open-span-03
export OSP=$HOME/open-span-03-data
mkdir -p "$OSP"/data/app "$OSP"/data/postgres "$OSP"/data/backups "$OSP"/secrets
# then the secrets and openspan03.env of docs/install.md, step 2, and:
docker compose -f deploy/compose.yaml -p openspan03 --env-file "$OSP"/openspan03.env up -d --build --wait
```

Open `http://localhost:8600/`, sign in with the setup code, and enter your model server's
address under *Settings > Models*. Then pick a camera template and paste your camera's link, or pick a public webcam, and ask something.
To prove an install works end to end with your real models, run
[`tools/acceptance`](docs/acceptance.md).

To try it with one `docker run` instead, the [all-in-one container](docs/aio.md) holds the web
front, the API and the database in a single image (you still run the model server yourself):

```sh
./x aio
docker run -d --name openspan03 --restart unless-stopped \
  -p 8600:8080 -v openspan03-data:/data openspan03-aio:latest
docker exec openspan03 cat /data/app/setup-code
```

## What to expect

Every number in this repository is measured, with its date and conditions on the page it comes
from; where nothing was measured the page says so. The short version, for the suggested models
on one AMD Strix Halo machine:

| | Measured | Source |
|---|---|---|
| Speed, one camera | 2.6 answers a second with one question, 2.0 with two, 1.4 with four | [latency-idle](docs/benchmarks/latency-idle.md) |
| Speed, three cameras sharing the model | about one answer every 5 s per camera, over a Wi-Fi link to the model server | [known issues](docs/known-issues.md) |
| Security footage, yes/no | 83 % of frames right; 77 % of incidents found; no false alarm in 0.48 h; noticed a median 0.6 s after the labelled start | [phase0-events](docs/benchmarks/phase0-events.md) |
| Wildlife, how many | 54 % exactly right at the default picture size, 70 % at 896 px | [wildlife-loop](docs/benchmarks/wildlife-loop.md) |
| Robot footage, yes/no | 67.5 % of frames right: below our own 80 % bar | [robot-accuracy](docs/benchmarks/robot-accuracy.md) |

How this compares with what Respan has published for Span-03, and why the two are not
like-for-like, is in [vs-span-03](docs/benchmarks/vs-span-03.md).

**Known issues and limits** are listed plainly in [docs/known-issues.md](docs/known-issues.md).
The main ones: several cameras share one model and slow each other down; robot footage is
below the bar; nothing has been run on NVIDIA hardware yet.

## Documentation

Start at [docs/README.md](docs/README.md), the map of every page. The ones most people want:

- [Install](docs/install.md), [model providers](docs/providers.md), [models](docs/models.md)
- [Operations](docs/operations.md): deploying, settings, monitoring, what happens when things break
- [Backup and restore](docs/backup.md), [upgrading](docs/upgrade.md)
- [Threat model](docs/threat-model.md)
- [API](docs/api.md), [MCP server](docs/mcp.md), [examples](docs/examples.md)

## Development

[CONTRIBUTING.md](CONTRIBUTING.md) and [docs/development.md](docs/development.md). One command,
`./x gate`, runs most of what CI runs (lint, type checks, unit, integration and end-to-end tests,
the docs checks, the MCP server, the FFmpeg licence check) and the heavy checks CI leaves out
(a backup and restore test, an upgrade test, a fault smoke test and the perception add-on). CI also
runs the secret scan and the dependency audit, which need the network, so the gate does not. `tools/check-private` keeps
machine-specific details such as private addresses and host names out of the repository.

## Status

Version 1.2.1 ([changelog](CHANGELOG.md)). It has run on one two-machine home install; see
[the roadmap](docs/roadmap.md) for what exists, what is not planned and where the limits are
([known issues](docs/known-issues.md)).

## License

Apache-2.0, see [LICENSE](LICENSE). The container images include third-party software under
other licences ([NOTICE](NOTICE), [docs/licenses.md](docs/licenses.md)). The models you serve
have their own licences; check them before you use one.
