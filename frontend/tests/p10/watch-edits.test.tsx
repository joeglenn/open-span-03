/* The Watch view keeps what the user is typing: a failed poll and a restarted run must not discard it. */
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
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

async function openLive() {
  mockApi((_m, url) => (url.endsWith("/system/status") ? { status: 200, body: FAKE_STATUS } : undefined));
  const api = createMockWatchApi({ latencyMs: 0, renderFrames: false });
  const box: { handlers: RunSocketHandlers | null } = { handlers: null };
  const connect = api.connectRun.bind(api);
  api.connectRun = (runId, since, handlers) => {
    box.handlers = handlers;
    return connect(runId, since, handlers);
  };
  render(
    <WatchApiContext value={api}>
      <MemoryRouter initialEntries={["/live"]}>
        <LivePage />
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
    const list = api.listStreams.bind(api);
    api.listStreams = () => Promise.reject(new ApiError({ status: 0, code: "network.unreachable", title: "Cannot reach the server" }));
    await wait(10_100);
    expect(typed()).toHaveValue("Is the gate wide open?");
    expect(screen.getByTestId("notice-refresh")).toHaveTextContent("Cannot reach Open-Span-03");
    api.listStreams = list;
    await wait(10_500);
    expect(typed()).toHaveValue("Is the gate wide open?");
    expect(screen.queryByTestId("notice-refresh")).toBeNull();
  });
});
