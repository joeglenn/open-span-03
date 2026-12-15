import { useEffect, useMemo, useState, useSyncExternalStore } from "react";

import type { WatchApi } from "./api/WatchApi";
import type { StreamStatus } from "./api/types";
import { LiveRunClient } from "./store/liveClient";
import { LiveStore } from "./store/liveStore";

/**
 * One run's live store, fed by a LiveRunClient for as long as the component is
 * mounted. Re-renders on every store change (5 Hz at most from beats). `historic`: an
 * earlier run, loaded over REST only (see LiveRunClient).
 */
export function useLiveRun(
  api: WatchApi,
  runId: string | null,
  headMs: number,
  windowMs?: number,
  historic: StreamStatus | null = null,
) {
  const store = useMemo(() => new LiveStore({ runId }), [runId]);
  const client = useMemo(
    () =>
      runId ? new LiveRunClient({ api, runId, store, headMs, ...(windowMs ? { windowMs } : {}), historic }) : null,
    // headMs and historic are only the starting point; a new value must not restart the run.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [api, runId, store, windowMs],
  );
  const [failure, setFailure] = useState<{ client: LiveRunClient; error: unknown } | null>(null);

  useEffect(() => {
    if (!client) return;
    client.start().catch((error: unknown) => {
      setFailure({ client, error });
    });
    return () => {
      client.stop();
    };
  }, [client]);

  const version = useSyncExternalStore(store.subscribe, store.getVersion, store.getVersion);
  const error = failure?.client === client ? failure.error : null;
  return { store, version, client, error };
}
