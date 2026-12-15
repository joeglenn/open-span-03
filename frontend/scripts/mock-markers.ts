/*
 * What gives the mock Watch API away in built JavaScript. Used by check-bundle.ts after
 * `pnpm build` (the production bundle must contain none of these) and by its unit test.
 * Plain TypeScript without imports, so Node runs it directly (type stripping).
 */

export type MockMarker = { name: string; pattern: RegExp };

const q = "[\"'`]";

export const MOCK_MARKERS: readonly MockMarker[] = [
  // The switch: reading `?mock=` from the address.
  { name: "the ?mock= switch", pattern: new RegExp(`\\.get\\(\\s*${q}mock${q}\\s*\\)`) },
  // The scenario list of mock/mockWatchApi.ts (one word each would match ordinary code).
  {
    name: "the mock scenario names",
    pattern: new RegExp(
      ["default", "empty", "error", "paused", "offline", "long"].map((s) => `${q}${s}${q}`).join("\\s*,\\s*"),
    ),
  },
  // The demo stream's scripted questions (mock/mockWatchApi.ts DEMO_ASKS).
  { name: "the mock demo asks", pattern: /Are the street lights on\?|Is the street crowded\?/ },
];

/** The names of the markers found in `code`. */
export function findMockMarkers(code: string): string[] {
  return MOCK_MARKERS.filter((m) => m.pattern.test(code)).map((m) => m.name);
}
