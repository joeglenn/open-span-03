# Design system

Open-Span-03 is a calm control room. Dark first, with a matching light theme. The answers
are the loudest thing on screen; everything else steps back.

The tokens live in `frontend/src/styles/tokens.css` and are exposed to Tailwind in
`frontend/src/styles/index.css`. Storybook (`./x fe storybook:dev`) is the living style
guide: Foundations/Tokens shows every value in both themes.

## Principles

- **Answers first.** Chrome is neutral; colour is spent on answers and state.
- **Never colour alone.** Every answer chip has a glyph and a word; every status dot has
  words next to it; ribbon cells will carry glyphs and tooltips.
- **Borders over shadows.** Panels are separated by 1 px borders on stepped surfaces.
- **Quiet motion.** 120-200 ms, ease-out, only for state changes. None under reduced motion.
- **Keyboard first-class.** Everything reachable with Tab, one visible focus ring,
  a skip link, and focus moves to the page after navigation.

## Colour

| Token | Dark | Light | Use |
|---|---|---|---|
| `--os-surface-0` | `#0B0D10` | `#F4F6F8` | page |
| `--os-surface-1` | `#12151A` | `#FFFFFF` | panels, cards |
| `--os-surface-2` | `#171B21` | `#ECEFF3` | inputs, hover, active nav |
| `--os-border` | `#232831` | `#D9DEE5` | dividers, panel edges |
| `--os-border-strong` | `#687282` | `#7B8594` | input outlines (3:1 against their fill) |
| `--os-text` | `#E6E9EE` | `#0F1419` | text |
| `--os-text-muted` | `#9AA3AF` | `#545E6C` | supporting text |
| `--os-accent` | `#4FD1C5` | `#0F766E` | the one accent: primary action, active nav icon, focus |
| `--os-stage` | `#05070A` | `#05070A` | video stage background (dark in both themes) |
| `--os-stage-text`, `-muted`, `-scrim`, `-accent` | | | text, scrims, boxes and the Live mark over video |

Answer colours. The base colour is the identity (ribbon cells, chip borders, dots) and is
the same in both themes. `-fg` is the variant used for text, picked for WCAG AA on the
panel and on the chip fill. `-soft` is the chip fill.

| Answer | Base | Text, dark | Text, light | Glyph |
|---|---|---|---|---|
| yes | emerald `#34D399` | `#34D399` | `#047857` | check |
| no | slate `#64748B` | `#A3AFC0` | `#475569` | minus |
| unsure | amber `#F59E0B` | `#F5A623` | `#A35207` | question mark |
| alert | rose `#F43F5E` | `#FB7185` | `#BE123C` | warning triangle |

The slate and rose bases are below 4.5:1 as text on dark panels, which is why text uses
the `-fg` variants. Measured contrast (WCAG formula, on `--os-surface-1`):

| Pair | Dark | Light |
|---|---|---|
| text | 16.0 | 17.1 |
| muted text | 7.2 | 6.6 |
| accent | 9.8 | 5.5 |
| text on accent fill | 10.4 | 5.5 |
| yes / no / unsure / alert text on its chip fill | 7.7 / 6.8 / 7.5 / 6.1 | 4.9 / 6.4 / 4.9 / 5.4 |

## Type

- Inter (variable, self-hosted from `@fontsource-variable/inter`, OFL-1.1) for the UI.
- JetBrains Mono (variable, `@fontsource-variable/jetbrains-mono`, OFL-1.1) with
  `tabular-nums` for timecodes, rates, confidences and ids.
- Scale: page title 24/semibold, section 16/semibold, body 14, caption 12. Chip labels
  are uppercase semibold with slight tracking.

## Space, radius, motion

- 4 px grid: Tailwind's spacing unit is `--os-space` (4 px), so `p-4` is 16 px.
  Common steps: 8 (inside controls), 16 and 24 (inside panels), 32 (between page blocks).
- Two radii: 8 px for controls (`rounded-md`), 12 px for panels (`rounded-lg`).
  Pills use `rounded-full`. No other radii exist in the Tailwind theme.
- Motion: `--os-duration-fast` 120 ms, `--os-duration-base` 160 ms, `--os-duration-slow`
  200 ms, ease-out. All set to 0 under `prefers-reduced-motion`, and a base rule stops
  any remaining transition or animation.

## Components so far

| Component | File | Notes |
|---|---|---|
| Button | `components/ui/button.tsx` | primary, secondary, ghost, danger; sm/md/lg/icon |
| Input, Label, Field | `components/ui/` | Field wires label, hint and error to the control |
| AnswerChip | `components/AnswerChip.tsx` | yes/no/unsure/alert, optional value and confidence |
| StatusPill | `components/StatusPill.tsx` | dot plus words; the nav's inference pill uses it |
| Empty / Loading / Error states | `components/states.tsx` | every view uses these |
| ProblemAlert | `components/ProblemAlert.tsx` | form errors from problem+json |
| ThemeToggle, Logo | `components/` | |
| Modal | `components/ui/modal.tsx` | native `<dialog>`: focus trap, Escape, inert page; no injected styles (strict CSP) |
| AskCard, Sparkline | `components/ask-card/` | question, answer chip, sparkline, measured rate, what it locates, on/off, menu |
| VideoStage, OverlayCanvas, OverlayControls | `components/video-stage/` | video or frame sequence, heatmap and boxes, timecode, fps, answers/s |
| DecisionRibbon | `components/decision-ribbon/` | canvas ribbon: one track per ask, scrub, zoom, hover frame, Live |

## Watch view

The answers are the loudest thing on screen: the ask cards carry the only large,
coloured elements; the stage, overlay toolbar and ribbon chrome stay neutral.

- **Layout.** Stage, overlay toolbar, decision ribbon and events run down the main
  column; the ask cards sit in a column beside it. The ribbon comes directly under the
  stage, so with 8 asks it still starts above the fold: the stage's height gives way to
  the ribbon's tracks (never below 240 px). The events list has a fixed height (240 px,
  virtualised, newest first) and sits below the ribbon, so it never pushes it down.
- **Stage.** Always dark (`--os-stage*` tokens, the same in both themes) so video and
  the text over it read the same everywhere. Timecode, fps and answers/s sit on a
  scrim in mono tabular figures. State banners (paused, offline, closed for good) sit
  at the top of the stage with words, an icon and the next step. A file the browser
  cannot play shows the analysis frames instead, tagged "Analysis frames".
- **Live badge.** "Live" only when it is true: a live source (not a file), the run
  running, the socket open, the device online and the decision model ready (System
  status). Otherwise a muted "Not live" with the reason in its tooltip; "Paused" when
  the viewer paused.
- **Stream settings marker.** The settings are last in the right-hand column, below the asks.
  When they show a note (amber) or a failed save (red), a small link with an icon and words
  ("Stream settings: 1 note", "2 notes", "1 problem", "1 problem, 1 note") sits on its own line
  under the Asks heading; activating it scrolls the settings into view (no smooth scroll under
  reduced motion) and moves focus to their heading. It appears quietly: it never moves focus or
  the page by itself, and a polite announcement says it when the first note appears. What counts:
  the amber notes and the red errors of High detail and Picture size; not the standing "Not set up
  on this install" pill, not asleep, and not "applies from the next start". Not shown for an
  earlier run.
- **Heatmap.** Magma's first 13 of 17 stops (near-black to orange; the pale yellow top is
  left out because over a picture it reads as fog) with an alpha ramp: values below 40/255
  are fully transparent, then a smoothstep up to about 60% opacity, so the picture always
  shows through. The opacity slider (60% by default) scales it further. The heat is a fill only: no line
  is drawn round it. When several asks' heat is shown at once, the
  hottest value wins in each cell, so overlap is never stronger than the strongest layer.
  A 1 x 1 grid means no heatmap was computed and draws nothing.
- **Boxes.** Detector boxes are tracked: each object has a number (`#3 car`) and a colour
  from an 8-colour track palette picked for the dark stage (no rose or amber, so a box
  never reads as an alert or "unsure"); the same id keeps the same number and colour
  across beats, and the number is always written, so colour is never alone. Boxes from
  the heatmap (no detector) are in the stage accent with the target's name. A result
  computed on an earlier frame than the one shown is dashed and dimmed and its tag says
  how old it is ("#3 car · 0.4 s old"); older than 2 s, nothing is drawn. The legend
  names the source of the boxes on screen (detector or heatmap).
- **Overlay toggles.** One chip per ask that locates something, on one row; what does
  not fit goes in a "More (n)" menu that says how many of them are shown.
- **Ask cards.** Question (two lines at most, full text in the tooltip) and answer chip
  on top; sparkline, rate, on/off switch and menu below; then what it locates, written
  out in full on its own line. Count asks with a detector also show both counts, the
  detector's and the model's, and "drives state" on the one the ask's state follows
  (the ask's `localize.count_source`; a detector count older than 2 s falls back to the
  model, as the backend does).
- **Ribbon encoding.** Colour = answer (the answer base colours), opacity = confidence
  (six steps from 35% to 100%), diagonal hatch = carried beat, outline in amber =
  abstained. Count tracks are bars with the number written where it changes. Event
  markers: a triangle above the row and a tick through it (rose for alerts). The
  playhead is the accent; the newest beat is a dotted line. Tooltips repeat every
  answer in words.
- **Keyboard.** Space or K play/pause (on a live stream: freeze, then resume behind
  live), J and L 5 s back/forward, `[` and `]` zoom, Shift+1-9 turn asks on/off (a bare
  digit does nothing: every toggle stops and resumes the stream's pipeline, so one stray
  key must not do it), arrows on the focused ribbon move the playhead (Shift: 10 s), End
  goes Live.
- **Motion.** Nothing animates on new data; the ribbon jumps to the newest beat. The
  only transitions are the shared 120-200 ms colour changes, off under reduced motion.

The shadcn/ui pattern is used: components are copied into `components/ui`, built on
Radix primitives and `class-variance-authority`, and styled only with our tokens.
`components.json` lets the shadcn CLI add more in the same shape.

## Themes

`<html data-theme="dark|light">`. Dark is the default. The choice is stored in
`localStorage` (`openspan03-theme`) and applied before first paint by
`public/theme-init.js` (an external file, so a strict CSP needs no inline script).
