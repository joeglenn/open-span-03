/*
 * The one place that picks the Watch API implementation: the HTTP API, or the mock
 * when the address asks for one with `?mock=<scenario>` (reviews, e2e states the
 * backend cannot be put in on demand, such as offline or two hours of data).
 *
 * The mock exists only in builds made with it: the dev server, unit tests, Storybook and
 * `pnpm build:mock` (the `./x e2e` build). `__OPENSPAN03_MOCK__` is a build-time constant
 * (vite.config.ts), so in a production build the branch below is dead code and the
 * bundler leaves the mock out; `pnpm build` checks that it did (scripts/check-bundle.ts).
 * There a link with `?mock=` simply shows the real API.
 */
import { createHttpWatchApi } from "./httpWatchApi";
import { createMockWatchApi, MOCK_SCENARIOS, type MockScenario } from "./mock/mockWatchApi";
import type { WatchApi } from "./WatchApi";

/** The scenario a `?mock=` query names; null for unknown names and in builds without the mock. */
export function mockScenarioFrom(search: string, mockBuild: boolean): MockScenario | null {
  if (!mockBuild) return null;
  const value = new URLSearchParams(search).get("mock");
  return MOCK_SCENARIOS.find((s) => s === value) ?? null;
}

function pick(): { api: WatchApi; scenario: MockScenario | null } {
  // `typeof` guard: a bundler that does not apply vite.config.ts's `define` gets no mock.
  if (typeof __OPENSPAN03_MOCK__ !== "undefined" && __OPENSPAN03_MOCK__ && typeof window !== "undefined") {
    const scenario = mockScenarioFrom(window.location.search, true);
    if (scenario) return { api: createMockWatchApi({ scenario }), scenario };
  }
  return { api: createHttpWatchApi(), scenario: null };
}

const picked = pick();
export const watchApi = picked.api;
/** The mock scenario in use (the Live page shows a banner), or null on the real API. */
export const mockScenario = picked.scenario;
