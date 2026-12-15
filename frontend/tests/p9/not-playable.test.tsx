import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { describe, expect, it } from "vitest";

import { WatchApiContext } from "@/features/watch/api-context";
import { createMockWatchApi } from "@/features/watch/api/mock/mockWatchApi";
import { LivePage } from "@/features/watch/LivePage";
import { FAKE_STATUS } from "@/stories/fixtures/fakeApi";

import { mockApi } from "../helpers";

describe("an upload no browser can play", () => {
  async function watch(state: unknown) {
    const api = createMockWatchApi({ latencyMs: 0, renderFrames: false, scenario: "default" });
    const [stream] = await api.listStreams();
    if (!stream) throw new Error("no stream");
    mockApi((_m, url) => (url.endsWith("/system/status") ? { status: 200, body: FAKE_STATUS } : undefined));
    render(
      <WatchApiContext value={api}>
        <MemoryRouter initialEntries={[{ pathname: `/live/${stream.id}`, state }]}>
          <Routes>
            <Route path="/live/:streamId?" element={<LivePage />} />
          </Routes>
        </MemoryRouter>
      </WatchApiContext>,
    );
  }

  it("after an upload the Library says so once on the Watch page", async () => {
    await watch({ notPlayable: { codec: "mpeg4" } });
    const note = await screen.findByTestId("not-playable-note");
    expect(note).toHaveTextContent("cannot be played in the browser");
    expect(note).toHaveTextContent("Analysis works as usual");
  });

  it("no note for a playable upload", async () => {
    await watch(null);
    await screen.findByRole("list", { name: "Asks" });
    expect(screen.queryByTestId("not-playable-note")).toBeNull();
  });
});
