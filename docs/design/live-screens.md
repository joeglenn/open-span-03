# Live sources, monitors, events, memory and settings: screens

The screens of Phases 4 and 5, on the tokens and components of
[design-system.md](design-system.md). Every view that loads data has the shared states
of the [review checklist](review-checklist.md): loading, empty (says what to do next),
error with Try again, paused ("Inference is unavailable": what still works on this page)
and offline (this device, or the server unreachable). The paused and offline notices are
one slim line under the page header (`PageStatus`), never a banner over content.

## Monitors (`/monitors`)

| Part | What it shows |
|---|---|
| Row | name, kind, schedule in one line ("Mon–Fri 07:00–19:00 (Europe/Berlin)"), retention, cadence preset |
| Health | badge with the state in a word (Running, Degraded, Waiting, Outside its schedule, Off, Failed) plus the reason as a sentence; facts in mono tabular figures: last frame age, outages this run, retry in, next window |
| Actions | On/off switch, Watch (opens the live stage), Edit |
| Form | name, camera address (write-only: after saving it is never shown again; editing can only replace it), monitor on, schedule editor, retention days, cadence preset |

The server's validation problems sit at their field (`aria-invalid`,
`aria-describedby`, `role=alert`); the URL policy's refusal lands on the address field.
The cadence preset says what the server does with it today: it is stored only, each ask
keeps its own rate. Health refreshes every 5 s.

Schedule editor: Always, or windows of days (toggle buttons, `aria-pressed`) and HH:MM
start and end in an IANA time zone (the browser's by default); an end at or before the
start says "next day".

## Live stage (camera and push runs)

The stage draws the analysis frames of `/ws/preview/{run}` on a canvas, with the same
overlays as the file stage. Bottom right: `5 fps analysis · 2.0 answers/s · 0.4 s
behind`; the latency is now minus the frame's `wall_ms`. The preview reconnects like the
run socket and stops on the same close codes. Frames are decoded one at a time, newest
wins.

Small media are scaled up to the stage, letterboxed, at most 3 times.

## Browser capture

"Use webcam" and "Share screen" on the Live page (header, and the empty state) create a
push stream and send JPEG frames over `/ws/push/{stream}` at 5 fps (long side 640 px, at
most the `ready` limits, quality stepped down until a frame fits `max_bytes`). The
capture panel of a push stream shows sent, analysed and refused counts and the state in
words: connected but not started, sending, reconnecting, another producer (4409), idle
(4408), session ended, sharing ended. The header shows the capture while it runs, from
any page, with Stop.

On a page that is not a secure context (plain HTTP on a LAN address) the buttons
explain that the browser only shares a camera or the screen over HTTPS or on localhost,
instead of failing.

## Events (`/events`)

A list across streams, newest first: frame thumbnail, question, stream, wall time, media
time, the new state as an answer chip (word, not only colour), Decision trace (opens the
run paused at the event's moment) and Acknowledge. Filters (stream, kind, acknowledged)
are in the address, so a filtered view can be linked. Rows have one height (taller below 1024 px,
with the text above the buttons) and only the rows in view are rendered; the next page loads near
the bottom (keyset cursor), and one that fails shows the error with Try again. New events found
by the 10 s refresh are announced in a polite live region; when they fill more than a page the
list starts again from the newest.

## Memory (`/memory`)

Search (`GET /memory/search`): a keyframe grid above the list of notes; each opens the
player at its moment. "Ask the past" streams the answer (`citations`, `chunk`, `done`);
citation markers link to the cited moments listed under the answer. 404
`memory.no_evidence` is its own state: nothing noted answers the question, so the app
does not guess.

## Settings (`/settings`)

Appearance (dark, light), password (no route yet: says so), API tokens (a new token is
shown once in a dialog with Copy; opened with a token instead of the password the
section says token management needs the password session, from the server's 403),
webhooks (add, edit, enable, delete, signing secret shown once, rotate, send test with
its result, delivery log with a status filter) and dead letters with requeue.
