import { useCallback } from "react";

import { api } from "@/lib/api/client";
import type { SystemStatus } from "@/lib/api/types";
import { useApi } from "@/lib/api/useApi";

export const STATUS_POLL_MS = 15_000;

/**
 * Whether boxes and heatmaps can be made: false only when the app says the optional perception
 * service is not set up. While the status is not known it counts as available, so a note about
 * a missing service never flashes up first.
 */
export function canLocateFrom(status: ReturnType<typeof useSystemStatus>): boolean {
  return status.state !== "ready" || status.data.endpoints.find((e) => e.name === "perception")?.configured !== false;
}

export function useSystemStatus() {
  const load = useCallback(
    (signal: AbortSignal): Promise<SystemStatus> => api.get("/api/v1/system/status", { signal }),
    [],
  );
  return useApi(load, { pollMs: STATUS_POLL_MS });
}
