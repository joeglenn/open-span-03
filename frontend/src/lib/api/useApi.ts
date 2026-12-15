import { useCallback, useEffect, useState } from "react";

import { ApiError } from "./client";
import { DATABASE_UNAVAILABLE, retryDelayMs } from "./databaseAway";

export type Loadable<T> =
  | { state: "loading" }
  | { state: "error"; error: ApiError }
  | { state: "ready"; data: T };

function asApiError(error: unknown): ApiError {
  if (error instanceof ApiError) return error;
  return new ApiError({ status: 0, code: "client.error", title: "Something went wrong" });
}

/**
 * Load data on mount (and every `pollMs` if given). Keeps the last good data while
 * refreshing, so a poll does not flash a spinner.
 */
export function useApi<T>(
  load: (signal: AbortSignal) => Promise<T>,
  options: { pollMs?: number } = {},
): Loadable<T> & { reload: () => void } {
  const [value, setValue] = useState<Loadable<T>>({ state: "loading" });
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => {
    setTick((t) => t + 1);
  }, []);
  const { pollMs } = options;

  useEffect(() => {
    const controller = new AbortController();
    let retry: number | undefined;
    load(controller.signal).then(
      (data) => {
        setValue({ state: "ready", data });
      },
      (error: unknown) => {
        if (controller.signal.aborted) return;
        const failure = asApiError(error);
        if (failure.code === DATABASE_UNAVAILABLE) {
          // The database is away, not the page broken: keep what is shown and ask again when
          // the server says (every page, polling or not).
          setValue((old) => (old.state === "ready" ? old : { state: "error", error: failure }));
          retry = window.setTimeout(reload, retryDelayMs(failure.retryAfterS));
          return;
        }
        setValue({ state: "error", error: failure });
      },
    );
    const timer = pollMs ? window.setTimeout(reload, pollMs) : undefined;
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      window.clearTimeout(retry);
    };
  }, [load, pollMs, reload, tick]);

  return { ...value, reload };
}
