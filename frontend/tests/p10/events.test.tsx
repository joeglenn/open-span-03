/* The Events feed: a failing older page, a gap after a long sleep, a read-only sign-in. */
import { act, fireEvent, renderHook, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useEventFeed } from "@/features/events/useEventFeed";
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

describe("more new events than one page between two polls", () => {
  /** Events 1..newest, newest first, 50 a page; the cursor is the next page's first number. */
  function numbered() {
    const log = { newest: 60, slowOlder: false };
    serve((_method, url) => {
      if (!url.includes("/api/v1/events")) return undefined;
      const cursor = new URL(url, "http://x").searchParams.get("cursor");
      const top = cursor ? Number(cursor) : log.newest;
      const items = Array.from({ length: Math.min(50, top) }, (_, i) => sampleEvent(top - i));
      return { status: 200, body: { items, next_cursor: top > 50 ? String(top - 50) : null } };
    });
    return log;
  }
  const missing = (ids: string[], newest: number) => Array.from({ length: newest }, (_, i) => `e-${String(i + 1)}`).filter((id) => !ids.includes(id));

  it("leaves no gap: the list starts again from the newest page and pages on from there", async () => {
    const log = numbered();
    const { result } = renderHook(() => useEventFeed({ streamId: null, kind: null, acknowledged: null }));
    await wait(50);
    log.newest = 200;
    await wait(10_050);
    for (let i = 0; i < 6; i++) {
      act(() => {
        result.current.loadMore();
      });
      await wait(50);
    }
    const ids = result.current.items.map((e) => e.id);
    expect(missing(ids, 200)).toEqual([]);
    expect(ids).toHaveLength(200);
  });

  it("an older page asked for before the list started again is not put under it", async () => {
    const log = numbered();
    const answered = globalThis.fetch;
    vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
      const answer = await answered(url, init);
      if (url.includes("cursor=10")) await new Promise((r) => setTimeout(r, 15_000));
      return answer;
    });
    const { result } = renderHook(() => useEventFeed({ streamId: null, kind: null, acknowledged: null }));
    await wait(50);
    act(() => {
      result.current.loadMore();
    });
    log.newest = 200;
    await wait(10_050);
    await wait(6_000);
    expect(result.current.items.map((e) => e.id)).toEqual(Array.from({ length: 50 }, (_, i) => `e-${String(200 - i)}`));
    expect(result.current).toMatchObject({ nextCursor: "150", loadingMore: false });
  });

  it("fewer than a page: the ones already listed stay", async () => {
    const log = numbered();
    const { result } = renderHook(() => useEventFeed({ streamId: null, kind: null, acknowledged: null }));
    await wait(50);
    log.newest = 100;
    await wait(10_050);
    expect(result.current.items).toHaveLength(90);
    expect(result.current).toMatchObject({ arrived: 40, nextCursor: "10" });
  });
});

it("a read-only sign-in cannot acknowledge", async () => {
  serve((_method, url) => (url.endsWith("/auth/me") ? { status: 200, body: { id: "u", username: "a", via: "token", scope: "read" } } : undefined));
  renderApp("/events");
  await wait(100);
  for (const button of screen.getAllByRole("button", { name: /^Acknowledge/ })) expect(button).toBeDisabled();
});
