/* An earlier run of a stream whose current run retention has trimmed: the earlier run takes its own
 * retention mark (GET /runs/{id}), never the current run's. With the current run's mark it could not be
 * played (every seek clamped past its end) and the note would give the wrong date. */
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import { WatchApiContext } from "@/features/watch/api-context";
import { createMockWatchApi } from "@/features/watch/api/mock/mockWatchApi";
import { WatchView } from "@/features/watch/WatchView";
import { FAKE_STATUS } from "@/stories/fixtures/fakeApi";

import { mockApi } from "../helpers";

async function open(earlierMark: { kept_from_ms: number; kept_from: string } | null, atMs = 1_000_000) {
  const api = createMockWatchApi({ latencyMs: 0, renderFrames: false });
  const [stream] = await api.listStreams();
  if (!stream) throw new Error("no stream");
  const current = api.getStatus.bind(api);
  // The current run is a 24/7 run trimmed about 6 days in; the run opened is an earlier, one-hour run.
  api.getStatus = async (id, signal) => ({
    ...(await current(id, signal)),
    run_id: "the-current-run",
    kept_from_ms: 5e8,
    kept_from: "2026-12-03T08:00:00Z",
  });
  api.runHead = () => Promise.resolve(3_600_000);
  const own = api.getRun.bind(api);
  const asked: string[] = [];
  api.getRun = async (runId, signal) => {
    asked.push(runId);
    return { ...(await own(runId, signal)), kept_from_ms: earlierMark?.kept_from_ms ?? null, kept_from: earlierMark?.kept_from ?? null };
  };
  const earlier = (await api.listRuns(stream.id))[0];
  if (!earlier) throw new Error("no run");
  mockApi((_m, url) => (url.endsWith("/system/status") ? { status: 200, body: FAKE_STATUS } : undefined));
  render(
    <WatchApiContext value={api}>
      <MemoryRouter>
        <WatchView stream={{ ...stream, retention_days: 7 }} runId={earlier.id} atMs={atMs} />
      </MemoryRouter>
    </WatchApiContext>,
  );
  await screen.findByTestId("historic-note");
  return { asked, earlier };
}

function press(key: string) {
  act(() => {
    window.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true }));
  });
}

describe("an earlier run of a trimmed stream", () => {
  it("is not clamped by the current run's mark and shows no trimmed note", async () => {
    const { asked, earlier } = await open(null);
    expect(asked).toEqual([earlier.id]);
    expect(screen.getByTestId("timecode")).toHaveTextContent("Time 16:40.0");
    press("L"); // 5 s on
    expect(screen.getByTestId("timecode")).toHaveTextContent("Time 16:45.0");
    press("j"); // 5 s back
    expect(screen.getByTestId("timecode")).toHaveTextContent("Time 16:40.0");
    expect(screen.queryByTestId("trimmed-note")).toBeNull();
  });

  it("uses its own mark when retention trimmed it too", async () => {
    await open({ kept_from_ms: 900_000, kept_from: "2026-11-20T10:15:00Z" });
    expect(screen.getByTestId("trimmed-note")).toHaveTextContent(/^History before .* was removed by retention/);
    press("j");
    press("j");
    press("j"); // 15 s back from 1 000 000 ms would be 985 000: still after its own mark
    expect(screen.getByTestId("timecode")).toHaveTextContent("Time 16:25.0");
    for (let i = 0; i < 30; i++) press("j"); // far back: it stops just after its own mark, not the current run's
    expect(screen.getByTestId("timecode")).toHaveTextContent("Time 15:00.0");
  });

  it("a link to a moment retention removed opens where the kept history starts", async () => {
    await open({ kept_from_ms: 1_200_000, kept_from: "2026-11-20T10:20:00Z" }, 600_000);
    expect(screen.getByTestId("timecode")).toHaveTextContent("Time 20:00.0");
    expect(screen.getByTestId("trimmed-note")).toBeInTheDocument();
  });
});
