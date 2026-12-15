# Roadmap

What exists in version 1.0.3, what is planned, what is not planned, and where the limits are.
Numbers in the docs are measured, never assumed; each row points to the page that holds them.

## What exists

| Part | What it does | Where |
|---|---|---|
| Decision engine | Plain-English questions on a stream, answered continuously from a vision-language model's first-token readout, debounced into states and events | [asks.md](asks.md), [models.md](models.md) |
| Sources | Uploaded files, live network feeds, push from a script, public webcams | [sources.md](sources.md), [webcams.md](webcams.md) |
| Localization | Heatmaps and boxes on the asked-about target | [perception.md](perception.md) |
| Memory | Notes, rollups, search and questions about the past | [memory.md](memory.md) |
| Monitors and alerts | Streams that keep watching, with webhooks | [alerts.md](alerts.md), [operations.md](operations.md#what-happens-when-things-break) |
| Interface | The web app, a REST and WebSocket API, an MCP server | [api.md](api.md), [mcp.md](mcp.md) |
| Templates | Four camera templates (sets of questions for a kind of camera, used with your own link), your own templates, five demo clips | [templates.md](templates.md), [demos.md](demos.md) |
| Operations | Deploy, backup and restore, upgrade, fault tests | [install.md](install.md), [backup.md](backup.md), [upgrade.md](upgrade.md) |

## Known limits

[known-issues.md](known-issues.md) lists them. The ones that matter most: on an idle GPU the
default model reads 1.36 times a second with four questions, so the 5 readings a second
of the design target are not reached; no model reached 80 % on both yes/no cells of the
benchmark ([models.md](models.md#what-was-measured)); counts and small targets are limited
([perception.md](perception.md#measured)); robot footage is the weakest area; memory growth on
a real camera over months and very large histories are not measured; no soak test is recorded.

## Planned

Nothing is promised. The open work is the limits above: faster readings, better counts and
small targets, and more measured footage.

## Not planned

Training or fine-tuning a model, audio, multi-user roles, continuous full-rate recording, a
30 fps WebRTC view and a hosted service. Guide mode (turning a screen recording into steps)
is not part of the project. Instance detectors (OWLv2, optionally SAM 3 and YOLOE) are an
optional part of the perception service, not models of this project's own.
