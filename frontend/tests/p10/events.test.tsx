/* The Events feed: a failing older page, a gap after a long sleep, a read-only sign-in. */
import { act, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { fakeProblem, p5Routes, type FakeRoute } from "@/stories/fixtures/fakeApi";
import { sampleEvent } from "@/stories/fixtures/p5-data";

import { mockApi, renderApp } from "../helpers";

function serve(override: FakeRoute) {
  const base = p5Routes("data");
  mockApi((method, url, body) => override(method, url, body) ?? base(method, url, body));
}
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

describe("an older page that fails", () => {
  it("is not asked for again by itself: the error is shown with a button", async () => {
    let asked = 0;
    let up = false;
    serve((_method, url) => {
      if (!url.includes("/api/v1/events")) return undefined;
      if (!url.includes("cursor=")) return { status: 200, body: { items: [sampleEvent(1), sampleEvent(2)], next_cursor: "c1" } };
      asked++;
      return up ? { status: 200, body: { items: [sampleEvent(3)], next_cursor: null } } : { status: 500, body: fakeProblem(500, "server.error", "Server error") };
    });
    renderApp("/events");
    for (let i = 0; i < 50; i++) await wait(20);
    expect(asked).toBe(1);
    const scroller = within(screen.getByTestId("feed-scroller"));
    expect(scroller.getByRole("alert")).toHaveTextContent("Older events did not load");
    up = true;
    fireEvent.click(scroller.getByRole("button", { name: "Try again" }));
    await wait(20);
    expect(asked).toBe(2);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getAllByTestId("event-row")).toHaveLength(3);
  });
});
