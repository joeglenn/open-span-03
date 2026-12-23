import { useCallback, useEffect, useState } from "react";

import { ApiError } from "./client";
import { DATABASE_UNAVAILABLE, retryDelayMs } from "./databaseAway";

export type Loadable<T> =
  | { state: "loading" }
  | { state: "error"; error: ApiError }
  /** `refreshError`: the last refresh failed, so `data` may be out of date. */
  | { state: "ready"; data: T; refreshError?: ApiError };

/** A poll without an answer for this long is given up. The server bounds its own work far below it. */
const POLL_LIMIT_MS = 60_000;

const LOADING = { state: "loading" } as const;

function asApiError(error: unknown): ApiError {
  if (error instanceof ApiError) return error;
  return new ApiError({ status: 0, code: "client.error", title: "Something went wrong" });
}

/** The server refused or no longer has it (401, 403, 404, ...): unlike a failure on the way, that ends the old data. */
function isRefusal(error: ApiError): boolean {
  return error.status >= 400 && error.status < 500 && error.status !== 408 && error.status !== 429;
}

/**
 * Load data on mount (and every `pollMs` if given). Keeps the last good data while
 * refreshing and when a refresh fails (`refreshError`), so a poll never takes away what is
 * shown. Another `load` is another target: it starts from "loading".
 */
export function useApi<T>(
  load: (signal: AbortSignal) => Promise<T>,
  options: { pollMs?: number } = {},
): Loadable<T> & { reload: () => void } {
  const [held, setHeld] = useState<{ load: typeof load; value: Loadable<T> }>({ load, value: LOADING });
  const value = held.load === load ? held.value : LOADING;
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => {
    setTick((t) => t + 1);
  }, []);
  const { pollMs } = options;

  useEffect(() => {
    const controller = new AbortController();
    let timer: number | undefined;
    let limit: number | undefined;
    // Counted from the answer, not the request: a reload aborts what is in flight, so an answer
    // slower than the interval would never arrive.
    const next = (ms: number | undefined) => {
      if (ms) timer = window.setTimeout(reload, ms);
    };
    const failed = (error: unknown) => {
      if (controller.signal.aborted) return;
      window.clearTimeout(limit);
      const failure = asApiError(error);
      const databaseAway = failure.code === DATABASE_UNAVAILABLE;
      setHeld((old) => {
        if (old.load !== load || old.value.state !== "ready" || isRefusal(failure)) return { load, value: { state: "error", error: failure } };
        // The database being away has its own notice for the whole app.
        return databaseAway ? old : { load, value: { ...old.value, refreshError: failure } };
      });
      // Asked again when the server says (every page, polling or not).
      next(databaseAway ? retryDelayMs(failure.retryAfterS) : pollMs);
    };
    // The next poll waits for this one, so one that never settles (a dead connection) must end.
    if (pollMs) {
      limit = window.setTimeout(() => {
        failed(new ApiError({ status: 0, code: "network.unreachable", title: "Cannot reach the server" }));
        controller.abort();
      }, POLL_LIMIT_MS);
    }
    load(controller.signal).then((data) => {
      if (controller.signal.aborted) return;
      window.clearTimeout(limit);
      setHeld({ load, value: { state: "ready", data } });
      next(pollMs);
    }, failed);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      window.clearTimeout(limit);
    };
  }, [load, pollMs, reload, tick]);

  return { ...value, reload };
}
