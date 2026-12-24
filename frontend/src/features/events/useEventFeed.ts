/*
 * The Events feed (GET /events): newest first, keyset paged, filtered by stream, kind
 * and acknowledged. New events are found by re-reading the first page every few seconds
 * and putting the unseen ones on top; when more than a page is new, the list starts again.
 */
import { useCallback, useEffect, useRef, useState } from "react";

import { api, ApiError } from "@/lib/api/client";
import type { EventKind, FeedEvent } from "@/lib/api/types";

export const FEED_PAGE = 50;
export const FEED_POLL_MS = 10_000;

export type FeedFilters = { streamId: string | null; kind: EventKind | null; acknowledged: boolean | null };

export type FeedState = {
  items: FeedEvent[];
  nextCursor: string | null;
  status: "loading" | "ready" | "error";
  /** Why the first page (`status` "error") or an older page (`status` "ready") did not load. */
  error: ApiError | null;
  loadingMore: boolean;
  /** How many arrived with the last refresh (for the live region). */
  arrived: number;
};

function query(filters: FeedFilters, cursor: string | null) {
  return {
    limit: FEED_PAGE,
    ...(filters.streamId ? { stream_id: [filters.streamId] } : {}),
    ...(filters.kind ? { kind: [filters.kind] } : {}),
    ...(filters.acknowledged === null ? {} : { acknowledged: filters.acknowledged }),
    ...(cursor ? { cursor } : {}),
  };
}

/** Puts `fresh` (newest first) on top of `items`, skipping ids already there. */
export function mergeNewest(items: FeedEvent[], fresh: FeedEvent[]): { items: FeedEvent[]; added: number } {
  const seen = new Set(items.map((e) => e.id));
  const added = fresh.filter((e) => !seen.has(e.id));
  // An event already listed may have changed (acknowledged elsewhere, its end time written).
  const updated = new Map(fresh.map((e) => [e.id, e]));
  const kept = items.map((e) => updated.get(e.id) ?? e);
  return { items: [...added, ...kept], added: added.length };
}

/** Appends an older page, skipping ids already listed. */
export function appendOlder(items: FeedEvent[], older: FeedEvent[]): FeedEvent[] {
  const seen = new Set(items.map((e) => e.id));
  return [...items, ...older.filter((e) => !seen.has(e.id))];
}

function asError(error: unknown): ApiError {
  return error instanceof ApiError ? error : new ApiError({ status: 0, code: "client.error", title: "Something went wrong" });
}

const EMPTY: FeedState = { items: [], nextCursor: null, status: "loading", error: null, loadingMore: false, arrived: 0 };

export function useEventFeed(filters: FeedFilters, pollMs = FEED_POLL_MS) {
  const [state, setState] = useState<FeedState>(EMPTY);
  const [generation, setGeneration] = useState(0);
  const key = `${filters.streamId ?? ""}|${filters.kind ?? ""}|${String(filters.acknowledged)}`;
  // Other filters: the list and its cursor belong to the old ones (reset while rendering).
  const [shownKey, setShownKey] = useState(key);
  if (shownKey !== key) {
    setShownKey(key);
    setState(EMPTY);
  }
  const filtersRef = useRef(filters);
  const keyRef = useRef(key);
  useEffect(() => {
    filtersRef.current = filters;
    keyRef.current = key;
  });

  // First page, again whenever the filters change.
  useEffect(() => {
    const controller = new AbortController();
    api.get("/api/v1/events", { query: query(filtersRef.current, null), signal: controller.signal }).then(
      (page) => {
        setState({ items: page.items, nextCursor: page.next_cursor, status: "ready", error: null, loadingMore: false, arrived: 0 });
      },
      (error: unknown) => {
        if (controller.signal.aborted) return;
        setState((s) => ({ ...s, status: "error", error: asError(error) }));
      },
    );
    return () => {
      controller.abort();
    };
  }, [key, generation]);

  // New events: the first page again, merged on top.
  useEffect(() => {
    if (state.status !== "ready" || pollMs <= 0) return;
    const controller = new AbortController();
    const timer = window.setInterval(() => {
      api.get("/api/v1/events", { query: query(filtersRef.current, null), signal: controller.signal }).then(
        (page) => {
          setState((s) => {
            const merged = mergeNewest(s.items, page.items);
            // A full page of new events: more may lie between it and the list, so page on from here.
            if (page.next_cursor && merged.added === page.items.length) {
              return { ...s, items: page.items, nextCursor: page.next_cursor, error: null, loadingMore: false, arrived: merged.added };
            }
            return { ...s, items: merged.items, arrived: merged.added };
          });
        },
        () => undefined, // A failed poll keeps what is shown; the page notice says if the server is gone.
      );
    }, pollMs);
    return () => {
      window.clearInterval(timer);
      controller.abort();
    };
  }, [key, pollMs, state.status]);

  const stateRef = useRef(state);
  useEffect(() => {
    stateRef.current = state;
  });
  const loadMore = useCallback(() => {
    const s = stateRef.current;
    if (!s.nextCursor || s.loadingMore) return;
    const cursor = s.nextCursor;
    const asked = keyRef.current;
    stateRef.current = { ...s, loadingMore: true };
    setState((t) => ({ ...t, loadingMore: true, error: null }));
    api.get("/api/v1/events", { query: query(filtersRef.current, cursor) }).then(
      (page) => {
        if (keyRef.current !== asked) return; // a page of the previous filters
        // Another cursor: the list started again meanwhile, this page is not the one below it.
        setState((t) => (t.nextCursor === cursor ? { ...t, items: appendOlder(t.items, page.items), nextCursor: page.next_cursor, loadingMore: false } : t));
      },
      (error: unknown) => {
        if (keyRef.current !== asked) return;
        setState((t) => (t.nextCursor === cursor ? { ...t, loadingMore: false, error: asError(error) } : t));
      },
    );
  }, []);

  const replace = useCallback((event: FeedEvent) => {
    setState((s) => ({ ...s, items: s.items.map((e) => (e.id === event.id ? event : e)) }));
  }, []);

  const reload = useCallback(() => {
    setState((s) => ({ ...s, status: "loading", error: null }));
    setGeneration((g) => g + 1);
  }, []);

  return { ...state, loadMore, replace, reload };
}
