/* The run socket relays every status of the stream: a status of another run (the stream was
 * restarted) makes the Watch view load the stream again instead of showing "Live" over the old run. */
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { WatchApiContext } from "@/features/watch/api-context";
import { createMockWatchApi } from "@/features/watch/api/mock/mockWatchApi";
import type { RunSocketHandlers } from "@/features/watch/api/WatchApi";
import { WatchView } from "@/features/watch/WatchView";
import { FAKE_STATUS } from "@/stories/fixtures/fakeApi";

import { mockApi } from "../helpers";

describe("a new run of the stream", () => {
  it("a status of another run loads the stream again", async () => {
    const api = createMockWatchApi({ latencyMs: 0, renderFrames: false });
    const [stream] = await api.listStreams();
    if (!stream) throw new Error("no stream");
    const box: { handlers: RunSocketHandlers | null } = { handlers: null };
    const connect = api.connectRun.bind(api);
    api.connectRun = (runId, since, h) => {
      box.handlers = h;
      return connect(runId, since, h);
    };
    const loaded = await api.getStatus(stream.id);
    const getStatus = vi.spyOn(api, "getStatus");
    mockApi((_m, url) => (url.endsWith("/system/status") ? { status: 200, body: FAKE_STATUS } : undefined));
    render(
      <WatchApiContext value={api}>
        <MemoryRouter>
          <WatchView stream={stream} />
        </MemoryRouter>
      </WatchApiContext>,
    );
    await screen.findByTestId("timecode");
    await act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });
    const handlers = box.handlers;
    if (handlers === null) throw new Error("no socket");
    const calls = getStatus.mock.calls.length;
    act(() => {
      handlers.onMessage({ type: "status", ...loaded });
    });
    expect(getStatus.mock.calls.length).toBe(calls); // its own run: nothing to load
    act(() => {
      handlers.onMessage({ type: "status", ...loaded, run_id: "run-next", state: "running" });
    });
    expect(getStatus.mock.calls.length).toBe(calls + 1);
  });
});
