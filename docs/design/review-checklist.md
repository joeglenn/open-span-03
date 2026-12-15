# Design review checklist

Every UI phase ends with a design review. Screenshots of each screen, in dark and light,
at 1440 px (desktop) and 1024 px (tablet), are checked against this list. Fix what
fails, take the screenshots again, and check again.

Taking the screenshots: `OPENSPAN03_REVIEW_DIR=<dir outside the repo> ./x e2e --project review`
writes them with `e2e/review.spec.ts`; `--project p5` writes the Phase 4-5 screens
([live-screens.md](live-screens.md)) with `e2e/p5.spec.ts`, `--project p7` the Phase 7 screens
([phase7-screens.md](phase7-screens.md)) with `e2e/p7.spec.ts`. They never go into git. Names say what they show:

- `real-*`: the real backend with real footage uploaded (the committed camera-trap
  fixture always; with `OPENSPAN03_REAL_CLIPS=<bench dir>` also a security clip with 8
  asks and a camera-trap sequence). For answers from a real model and the production
  images, run the same on `./x e2e-stack --project review` with `OPENSPAN03_E2E_FAST_URL`
  and `OPENSPAN03_E2E_INFERENCE_KEY_FILE`.
- `mock-*`: the mock Watch API (mock build of `./x e2e` only), for states the backend
  cannot be put in on demand: empty, paused, offline, error, 2 hours of data, and tracked
  boxes while no perception service is running.

Automated alongside: axe reports no serious or critical violations (`./x e2e`).

## Hierarchy

- [ ] The most important thing on the screen is seen first (on Watch: the answers).
- [ ] One primary action per view at most; everything else is secondary or ghost.
- [ ] Page title, section titles and body text are clearly three different levels.
- [ ] Colour is spent on answers and state, not on chrome.

## Spacing rhythm

- [ ] Every gap is on the 4 px grid; the same kind of gap is the same size everywhere.
- [ ] Space inside a group is smaller than the space between groups.
- [ ] Panels have even padding on all sides (16 or 24 px).

## Alignment

- [ ] Left edges line up down the page (header, page title, content).
- [ ] Controls in a row share a height (32 or 40 px) and a centre line.
- [ ] Numbers that change (timecodes, rates, percentages) use tabular figures.

## Contrast

- [ ] Body text at least 4.5:1, large text and UI boundaries at least 3:1, in both themes.
- [ ] Muted text is still readable on every surface it sits on.
- [ ] Answer colours are never the only signal: a word or glyph is always there.

## States

- [ ] Empty, loading, error, paused ("Inference is unavailable") and offline states exist
      for every view that loads data, and each says what to do next.
- [ ] Hover, focus-visible, active and disabled look different from rest.
- [ ] Keyboard focus is always visible and follows reading order; a skip link exists.
- [ ] Form errors sit next to their field and are announced (`aria-describedby`, `role=alert`).

## Truncation and overflow

- [ ] Long names truncate with an ellipsis and have the full text in a tooltip or title.
- [ ] Nothing overflows or wraps awkwardly at 1024 px; nav and header stay on one line.
- [ ] Very long values (URLs, error details) wrap or scroll inside their panel.

## Motion

- [ ] Transitions are 120-200 ms, ease-out, and only on state changes.
- [ ] Nothing moves under `prefers-reduced-motion`.

## Originality

- [ ] The screen is our own design (calm control room), not a copy of any vendor's page.
