/* The engine's reason codes on the Watch view: running, quiet, in their own words. */
import { render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router";
import { describe, expect, it } from "vitest";

import { WatchApiContext } from "@/features/watch/api-context";
import { createMockWatchApi, type MockScenario } from "@/features/watch/api/mock/mockWatchApi";
import type { WatchApi } from "@/features/watch/api/WatchApi";
import { LivePage } from "@/features/watch/LivePage";
import { FAKE_STATUS } from "@/stories/fixtures/fakeApi";

import { mockApi } from "../helpers";

function at(api: WatchApi, path: string, ui: ReactNode = <LivePage />) {
  mockApi((_m, url) => (url.endsWith("/system/status") ? { status: 200, body: FAKE_STATUS } : undefined));
  return render(
    <WatchApiContext value={api}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/live/:streamId?" element={ui} />
        </Routes>
      </MemoryRouter>
    </WatchApiContext>,
  );
}

async function open(scenario: MockScenario) {
  const api = createMockWatchApi({ latencyMs: 0, renderFrames: false, scenario });
  const [stream] = await api.listStreams();
  if (!stream) throw new Error("no demo stream");
  at(api, `/live/${stream.id}`);
  return await screen.findByTestId("degraded-note");
}

describe("Watch: engine reasons are quiet notes, not a failing camera", () => {
  it.each([
    ["fast-slow", "fast_endpoint_slow", "Running slowly:", "missed its deadline"],
    ["restarting", "beat_restarting", "Restarting a step:", "reading step stopped"],
    ["deep-slow", "reduced", "Running with less:", "changes stand unconfirmed"],
    ["disk-full", "reduced", "Running with less:", "data disk is full"],
  ] as const)("%s: %s", async (scenario, code, lead, text) => {
    const note = await open(scenario);
    expect(note).toHaveAttribute("data-reason", code);
    expect(note).toHaveTextContent(lead);
    expect(note).toHaveTextContent(text);
    expect(screen.queryByTestId("not-live-badge")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("disk_full: the note's own sentence is shown, the technical text sits in Details", async () => {
    const note = await open("disk-full");
    expect(within(note).getByTestId("degraded-notes")).toHaveTextContent("frames are not kept");
    expect(within(note).getByTestId("reason-raw")).not.toHaveAttribute("open");
  });

  it("database_down: the long sentence is shown whole, not cut to one line", async () => {
    const note = await open("database-down");
    expect(note).toHaveTextContent("Database away:");
    expect(note).toHaveTextContent("3 alerts are held in memory");
    expect(note).toHaveTextContent("held alerts are lost");
    expect(within(note).getByTestId("degraded-reason").className).not.toContain("truncate");
  });
});
