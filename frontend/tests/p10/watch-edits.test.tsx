/* The Watch view keeps what the user is typing: a failed poll and a restarted run must not discard it. */
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { WatchApiContext } from "@/features/watch/api-context";
import { createMockWatchApi } from "@/features/watch/api/mock/mockWatchApi";
import type { RunSocketHandlers } from "@/features/watch/api/WatchApi";
import { LivePage } from "@/features/watch/LivePage";
import { ApiError } from "@/lib/api/client";
import { FAKE_STATUS } from "@/stories/fixtures/fakeApi";

import { mockApi } from "../helpers";

const wait = (ms: number) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
});

async function openLive(at: "/live" | "pinned" = "/live") {
  mockApi((_m, url) => (url.endsWith("/system/status") ? { status: 200, body: FAKE_STATUS } : undefined));
  const api = createMockWatchApi({ latencyMs: 0, renderFrames: false });
  const box: { handlers: RunSocketHandlers | null; runs: string[] } = { handlers: null, runs: [] };
  const connect = api.connectRun.bind(api);
  api.connectRun = (runId, since, handlers) => {
    box.handlers = handlers;
    box.runs.push(runId);
    return connect(runId, since, handlers);
  };
  const [stream] = await api.listStreams();
  if (!stream) throw new Error("no stream");
  const runId = (await api.getStatus(stream.id)).run_id ?? "";
  render(
    <WatchApiContext value={api}>
      <MemoryRouter initialEntries={[at === "/live" ? at : `/live/${stream.id}?run=${runId}&t=5000`]}>
        <Routes>
          <Route path="/live/:streamId?" element={<LivePage />} />
        </Routes>
      </MemoryRouter>
    </WatchApiContext>,
  );
  await wait(500);
  return { api, box };
}

const askBox = () => screen.getByRole("textbox", { name: /Ask anything/ });

async function openDrawerAndType() {
  fireEvent.change(askBox(), { target: { value: "Is the gate open?" } });
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  await wait(100);
  fireEvent.click(screen.getByRole("button", { name: /^Advanced/ }));
  await wait(50);
  fireEvent.change(within(screen.getByTestId("advanced-drawer")).getByLabelText("Question"), { target: { value: "Is the gate wide open?" } });
}
const typed = () => within(screen.getByTestId("advanced-drawer")).getByLabelText("Question");

describe("a stream list poll that fails", () => {
  it("keeps the drawer and its text, and says the page could not refresh", async () => {
    const { api } = await openLive();
    await openDrawerAndType();
    api.listStreams = () => Promise.reject(new ApiError({ status: 0, code: "network.unreachable", title: "Cannot reach the server" }));
    await wait(10_100);
    expect(typed()).toHaveValue("Is the gate wide open?");
    expect(screen.getByTestId("notice-refresh")).toHaveTextContent("Cannot reach Open-Span-03");
  });
});

describe("a run that is restarted elsewhere", () => {
  type Opened = Awaited<ReturnType<typeof openLive>>;

  /** The stream starts another run: its status comes over the old run's socket. */
  async function restart({ api, box }: Opened, headMs = 1_000) {
    const getStatus = api.getStatus.bind(api);
    const [stream] = await api.listStreams();
    if (!stream || !box.handlers) throw new Error("no stream or socket");
    const old = await getStatus(stream.id);
    const next = { ...old, run_id: "run-next", state: "running" as const, head_ms: headMs };
    api.getStatus = () => Promise.resolve(next);
    // The mock server knows one run per stream: the new one has nothing yet, and an open socket.
    api.getDecisions = (runId, query) => Promise.resolve({ run_id: runId, from_ms: query.from_ms, to_ms: query.to_ms, step_ms: 0, series: [] });
    api.getEvents = () => Promise.resolve([]);
    api.connectRun = (runId, _since, h) => {
      box.runs.push(runId);
      setTimeout(() => {
        h.onOpen();
      }, 0);
      return { close: () => undefined };
    };
    const { handlers } = box;
    act(() => {
      handlers.onMessage({ type: "status", ...next });
    });
    await wait(500);
  }

  it("keeps an open drawer with its text, and the page follows the new run", async () => {
    const opened = await openLive();
    await openDrawerAndType();
    await restart(opened);
    expect(typed()).toHaveValue("Is the gate wide open?");
    expect(opened.box.runs.at(-1)).toBe("run-next");
  });

  it("the decision trace of an open ask starts near the head of the new run", async () => {
    const opened = await openLive();
    const asked: string[] = [];
    const answered = globalThis.fetch;
    vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
      if (url.includes("/decisions/rows")) asked.push(url);
      return answered(url, init);
    });
    const menu = within(screen.getByRole("list", { name: "Asks" })).getAllByRole("button").find((b) => b.getAttribute("aria-haspopup") === "menu");
    if (!menu) throw new Error("no ask menu");
    fireEvent.keyDown(menu, { key: "Enter" });
    await wait(100);
    fireEvent.click(screen.getByRole("menuitem", { name: /Edit in Advanced/ }));
    await wait(200);
    await restart(opened, 7_200_000);
    const ofNew = asked.filter((url) => url.includes("run-next"));
    expect(ofNew).toHaveLength(1);
    expect(ofNew[0]).toContain("from_ms=7190000");
  });

  it("keeps the text in the ask box", async () => {
    const opened = await openLive();
    fireEvent.change(askBox(), { target: { value: "Is the gate" } });
    await restart(opened);
    expect(askBox()).toHaveValue("Is the gate");
    expect(opened.box.runs.at(-1)).toBe("run-next");
  });

  it("a run opened from an event stays, with the way to the current one", async () => {
    const opened = await openLive("pinned");
    const at = screen.getByTestId("timecode").textContent;
    fireEvent.change(askBox(), { target: { value: "Is the gate" } });
    await restart(opened);
    expect(screen.getByRole("link", { name: "Open the current run" })).toBeInTheDocument();
    expect(screen.queryByTestId("new-run-note")).toBeNull();
    expect(screen.getByTestId("timecode").textContent).toBe(at);
    expect(askBox()).toHaveValue("Is the gate");
  });

  it("someone reading the old run stays there, is told, and goes on when they choose", async () => {
    const opened = await openLive();
    fireEvent.keyDown(window, { key: "k", code: "KeyK" });
    await wait(50);
    const at = screen.getByTestId("timecode").textContent;
    await restart(opened);
    expect(screen.getByTestId("timecode").textContent).toBe(at);
    expect(opened.box.runs).not.toContain("run-next");
    const note = screen.getByTestId("new-run-note");
    expect(note).toHaveTextContent("This stream has started a new run");
    fireEvent.click(within(note).getByRole("button", { name: "Go to the new run" }));
    await wait(500);
    expect(opened.box.runs.at(-1)).toBe("run-next");
    expect(screen.queryByTestId("new-run-note")).toBeNull();
  });
});
