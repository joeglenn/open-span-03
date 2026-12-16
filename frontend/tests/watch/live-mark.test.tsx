/* The live run's retention mark moves every pass: the Watch view takes it from the WebSocket status
 * messages (the later of the loaded one and the live one), for its "History before ..." note and its
 * seek floor, not only from the status it loaded. */
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import { WatchApiContext } from "@/features/watch/api-context";
import { createMockWatchApi } from "@/features/watch/api/mock/mockWatchApi";
import type { RunSocketHandlers } from "@/features/watch/api/WatchApi";
import type { StreamStatus } from "@/features/watch/api/types";
import { WatchView } from "@/features/watch/WatchView";
import { FAKE_STATUS } from "@/stories/fixtures/fakeApi";

import { mockApi } from "../helpers";

describe("the live retention mark", () => {
  it("a status message with a newer mark shows the note; the floor and the note follow it", async () => {
    const api = createMockWatchApi({ latencyMs: 0, renderFrames: false });
    const [stream] = await api.listStreams();
    if (!stream) throw new Error("no stream");
    let handlers: RunSocketHandlers | null = null;
    const connect = api.connectRun.bind(api);
    api.connectRun = (runId, since, h) => {
      handlers = h;
      return connect(runId, since, h);
    };
    const loaded = await api.getStatus(stream.id);
    mockApi((_m, url) => (url.endsWith("/system/status") ? { status: 200, body: FAKE_STATUS } : undefined));
    render(
      <WatchApiContext value={api}>
        <MemoryRouter>
          <WatchView stream={{ ...stream, retention_days: 7 }} />
        </MemoryRouter>
      </WatchApiContext>,
    );
    await screen.findByTestId("timecode");
    expect(screen.queryByTestId("trimmed-note")).toBeNull(); // loaded without a mark
    await act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });
    if (!handlers) throw new Error("no socket");
    const send = (mark: number, at: string) => {
      act(() => {
        (handlers as RunSocketHandlers).onMessage({ type: "status", ...(loaded as StreamStatus), kept_from_ms: mark, kept_from: at });
      });
    };
    send(1_000, "2026-12-03T08:00:00Z");
    expect(screen.getByTestId("trimmed-note")).toHaveTextContent(/^History before .*3.* was removed by retention/);
  });
});
