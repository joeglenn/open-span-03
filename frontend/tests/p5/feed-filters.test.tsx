/* The Events feed is tied to its filters: a filter change empties the list at once, and an
 * older page asked for under the previous filters is dropped. */
import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { useEventFeed, type FeedFilters } from "@/features/events/useEventFeed";
import type { FeedEvent } from "@/lib/api/types";

import { mockApi } from "../helpers";

const ev = (id: string) => ({ id }) as FeedEvent;

describe("useEventFeed", () => {
  it("a filter change resets the list and drops a page of the old filters", async () => {
    mockApi((_m, url) => {
      const u = new URL(url, "http://x");
      const kind = u.searchParams.get("kind") ?? "all";
      if (u.searchParams.get("cursor")) return { status: 200, body: { items: [ev(`${kind}-old`)], next_cursor: null } };
      return { status: 200, body: { items: [ev(`${kind}-new`)], next_cursor: "c1" } };
    });
    const all: FeedFilters = { streamId: null, kind: null, acknowledged: null };
    const { result, rerender } = renderHook(({ f }) => useEventFeed(f, 0), { initialProps: { f: all } });
    await waitFor(() => {
      expect(result.current.status).toBe("ready");
    });
    act(() => {
      result.current.loadMore();
      rerender({ f: { ...all, kind: "alert" } });
    });
    expect(result.current).toMatchObject({ status: "loading", items: [], nextCursor: null });
    await waitFor(() => {
      expect(result.current.status).toBe("ready");
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(result.current.items.map((e) => e.id)).toEqual(["alert-new"]);
    expect(result.current.nextCursor).toBe("c1");
  });
});
