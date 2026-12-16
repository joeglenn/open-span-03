# Changelog

All notable changes to this project are listed here, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [1.1.3]

### Changed

- The built-in Driveway / parking template asks "Is a vehicle driving?" in place of "Is a vehicle moving?". Streams already made from a template keep their asks.

### Removed

- "Are the lights on?" and "Is the entrance door open?" (Shop or office interior) and "Is the door open?" (Front door / entrance) are no longer in the built-in templates: they did not answer reliably on real footage. You can still write such questions yourself.

### Added

- A note on the Driveway / parking template that its questions count every vehicle in view, including a street or car park in the background.
- The Use and Add to a stream dialogs of a template show the template's description.

### Docs

- A trial of the Driveway / parking and Shop or office interior templates on real footage ([docs/benchmarks/template-trial-more.md](docs/benchmarks/template-trial-more.md)).

## [1.1.2]

### Fixed

- A count question's shown count could stay at an old value on a still scene. When the picture changed too little for the app to notice (a person walking up to a door covers only a few pixels), the detectors' last count was reused for every later frame without ever going stale, so "How many people are in view?" stayed at 0 while the model saw a person; in a shop it rose 12 s late and stayed at 1 for half a minute after the room was empty. The detectors now look again every two seconds or so for count questions even when the picture seems unchanged.
- Counts from the slower detector (SAM 3) that arrived after such reused frames were thrown away as out of date; they are now used.

## [1.1.1]

### Fixed

- A stream slowed by the deep model, or with a full data disk, now says so (`deep_endpoint_slow`, `disk_full`) instead of "running with fewer features than the asks want".
- The app no longer keeps skipped events in memory for the whole run, and it forgets a deleted stream's runtime, locks and metric series.
- A start request that was queued behind a delete no longer starts a run for the deleted stream.

## [1.1.0]

This release has a database migration (`0013`, one new table). `tools/deploy` takes its usual backup first; see [docs/upgrade.md](docs/upgrade.md#the-camera-templates-migration-110).

### Added

- Camera templates: four built-in sets of questions for a kind of camera (front door / entrance, driveway / parking, yard / wildlife feeder, shop or office interior). Paste your own camera's link, name the stream, leave out any question, and the stream is made with its questions in one step; or add a template's questions to a stream you already have. They are suggestions and have not been measured. See [docs/templates.md](docs/templates.md).
- Templates of your own: make one, edit it, duplicate any template (a built-in one too), delete it, or save the questions of a stream as a template from the menu beside the Asks heading. The API has `/api/v1/camera-templates`; a new setting, `OPENSPAN03_MAX_CAMERA_TEMPLATES`, caps them.
- A "Demo clips" section on the Templates page, below the templates, holds the five ready-made demo scenarios that used to be the templates.

### Changed

- The Templates page is about camera types and your own link; the five demo clips moved to their own section. Their API (`/api/v1/templates`) is unchanged.
- Public cam cards no longer show an empty picture area: none of the cams has a preview picture.

## [1.0.3]

### Added

- The System page has a Perception panel: the models of the perception service (heatmaps, boxes and counts, masks), their pinned revisions, which are loaded now, the default detector, problems the service reports, and when it was last read. The system status in the API and the MCP `system_status` tool carry the same details.

### Fixed

- A perception service that answered its health check with a status that is not a word (a list, for example) made the app's probe fail with an error instead of marking the service down.

## [1.0.2]

### Changed

- On the live page, a small "Stream settings: N notes" link under the Asks heading jumps to the stream settings when they hold a note or a problem.
- The heatmap on the video is drawn as a fill only, without a line round the hot regions.

## [1.0.1]

### Changed

- On the live page the Asks come above the stream settings.

## [1.0.0]

First public release.
