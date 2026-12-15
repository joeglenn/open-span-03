import { useCallback, useRef } from "react";

import { api } from "@/lib/api/client";
import type { FeedEvent, Monitor, StreamOut } from "@/lib/api/types";
import { useApi } from "@/lib/api/useApi";

import { countersOf, finishedTally, type Counters, type StreamNow, type Tally } from "./overview";

/** The numbers move while streams run: read them every few seconds. */
export const OVERVIEW_POLL_MS = 5_000;
const RECENT = 5;
const PARALLEL = 6;

export type OverviewData = {
  counters: Counters;
  streams: StreamOut[];
  monitors: Monitor[];
  now: StreamNow[];
  recent: FeedEvent[];
};

/** Run `task` over `items`, at most `limit` at a time; results keep the order. */
async function inBatches<T, R>(items: readonly T[], limit: number, task: (item: T) => Promise<R>): Promise<R[]> {
  const out: R[] = new Array<R>(items.length);
  let next = 0;
  const worker = async () => {
    while (next < items.length) {
      const i = next++;
      out[i] = await task(items[i] as T);
    }
  };
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, worker));
  return out;
}

/**
 * Everything the Overview shows, from the API as it is: the streams and their status,
 * the monitors, the newest events. Frames, decisions and events are the sums of the runs'
 * stats (there is no totals route): finished runs are read once per run, the run in
 * progress every time from the stream's status.
 */
export function useOverview() {
  // Finished runs do not change: remember their sum until the stream starts another run.
  const finished = useRef(new Map<string, { runId: string | null; tally: Tally }>());
  const load = useCallback(async (signal: AbortSignal): Promise<OverviewData> => {
    const [streams, monitors, feed] = await Promise.all([
      api.get("/api/v1/streams", { signal }),
      api.get("/api/v1/monitors", { signal }),
      api.get("/api/v1/events", { query: { limit: RECENT }, signal }),
    ]);
    const per = await inBatches(streams, PARALLEL, async (stream) => {
      const now: StreamNow = { id: stream.id, name: stream.name, kind: stream.kind, status: null };
      try {
        now.status = await api.get("/api/v1/streams/{stream_id}/status", { path: { stream_id: stream.id }, signal });
        const runId = now.status.run_id;
        const known = finished.current.get(stream.id);
        if (known?.runId !== runId) {
          const runs = await api.get("/api/v1/streams/{stream_id}/runs", { path: { stream_id: stream.id }, signal });
          finished.current.set(stream.id, { runId, tally: finishedTally(runs, runId) });
        }
        return { now, finished: finished.current.get(stream.id)?.tally ?? null };
      } catch (err) {
        if (signal.aborted) throw err;
        return { now, finished: finished.current.get(stream.id)?.tally ?? null };
      }
    });
    for (const id of [...finished.current.keys()]) {
      if (!streams.some((s) => s.id === id)) finished.current.delete(id);
    }
    return {
      counters: countersOf(per, monitors),
      streams,
      monitors,
      now: per.map((p) => p.now),
      recent: feed.items,
    };
  }, []);
  return useApi(load, { pollMs: OVERVIEW_POLL_MS });
}
