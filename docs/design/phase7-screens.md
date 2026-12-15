# Overview, templates gallery, shortcuts and onboarding: screens

> **Since 1.1.0** the Templates page (`/templates`) is about *camera templates*: sets of questions for a kind of camera,
> used with your own link ([templates.md](../templates.md)). The gallery described below is now its **Demo clips**
> section, a collapsed block under the templates, and what this page says about "templates" and "Try a template" is
> about the demo clips. The routes (`GET /templates`, `/templates/{id}/run`) kept their names.

Phase 7, on the tokens and components of [design-system.md](design-system.md). The shared
states of the [review checklist](review-checklist.md) apply: loading, empty (says what to
do next), error with Try again, paused (one slim line under the header) and offline.

## Overview (`/`, the page after sign-in)

| Part | What it shows | Where it comes from |
|---|---|---|
| Counters | frames watched, decisions (with the carried-forward count), events, streams running of N, monitors running of N, local cost `$0` | sums of `stats.frames`, `stats.answers`, `stats.carried`, `stats.events` over every run of every stream (`GET /streams/{id}/runs`; the run in progress from `GET /streams/{id}/status`); states from the same status and `GET /monitors`; the `$0` is a constant (the models run on your hardware) |
| Capacity line | what the streams ask against what the fast endpoint measurably gives | `GET /system/status` `capacity`; left out when none was measured |
| Running now | streams with state starting, running or degraded, beats per second, Watch link | `GET /streams/{id}/status` |
| Recent events | the newest 5, each linking to its run at the moment | `GET /events?limit=5` |
| Inference endpoints | the four endpoints in words (Ready, Warming up, Unavailable, Not configured) | `GET /system/status` |

Numbers refresh every 5 s. Finished runs are read once per run (they do not change), so
the cost per refresh is one status call per stream. A stream whose numbers could not be
read is named in a line under the counters; nothing is filled in for it.

A fresh install (no streams, no monitors) shows three steps instead of the counters:
check the inference endpoints (System, with the fast endpoint's state), try a template,
add a camera or upload a video.

## Templates gallery (`/templates`)

One card per template of `GET /templates` (two columns from 1100 px, one below):

- name, category, description; the questions in plain words with the compiler's one-line
  preview ("Yes/No · checks 1x/s · locates 'person'");
- **What to expect**, closed by default: per ask the benchmark cell, accuracy per measured
  run and the label count exactly as the API gives them, then the API's note. "Not
  measured." stays that; no number is computed, rounded or added;
- the clip: state (on this server, not here yet, getting it, download failed, not
  recorded yet), size, length and download size. A download shows `bytes_done` of
  `bytes_total` as a progress bar, read once a second while it runs and not after it ends
  or the page is left. A failed download says why and offers Try again;
- **Get clip** (downloadable clips) or, for the recorded screen clip, its record command
  (`clip.generate`; the server's own text when Get clip answers
  `template.clip_not_downloadable`);
- **Run** with Batch or Live and "Run as a new copy" (`new_stream`); it opens the Watch
  view on the returned stream and run; an `already_running` template opens the running
  one;
- **Clip source and licence**, closed by default: per `clip.sources` entry the title,
  author, licence (linked, with the licence line as read on the page), changes, source
  link and the date it was checked.

Problems: `template.clip_missing`, `template.clip_not_downloadable`,
`template.fetch_failed`, `template.checksum_mismatch`, `template.download_too_large` and
`template.not_found` each have a message of their own (`describeTemplateProblem`), with
the server's detail kept. A failed fetch carries no code in its status, so the two
special cases are recognised by the wording of its error text.

## Keyboard shortcuts

`?` (or the keyboard button in the header) opens the list. The list, the Watch view's
keys, the decision ribbon's keys and `?` itself all read one table,
`frontend/src/lib/shortcuts.ts`; a test walks the table and checks every binding against
the handlers, so a shortcut cannot be added, removed or changed without the list changing.
Keys typed into a field, a menu or a dialog are never taken, and Ctrl, Meta and Alt
combinations are left to the browser.

## Onboarding empty states

Library, Monitors, Events and Memory share one component (`OnboardingEmpty`): what will
appear here, then the page's own first step (a camera on Monitors) and **Try a template**.

## Screenshots of these screens

`OPENSPAN03_REVIEW_DIR=<dir outside the repo> ./x e2e --project p7` (the `smoke` project runs
first and writes the fresh-install screens: `real-overview-fresh`, `real-*-empty`). Names:
`real-*` is the real backend with the real demo clips (the directory with the built clips
is mounted read-only: `OPENSPAN03_E2E_DEMOS_DIR`, else `$OPENSPAN03_BENCH_DIR/demos`; nothing is
fetched from the internet); `mock-*` is a state the stack cannot be put in, made by a
response the test fakes (gallery states, a refused run, `memory.busy`, a camera with
model notes) or by the mock Watch API (the ribbon's "Cannot tell"). Answers on the e2e
stack come from the truth server, which computes them from pixels: they are not a
model's answers and these pictures are not product shots.
