# Changelog

All notable changes to this project are listed here, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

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
