import { useCallback } from "react";

import { api } from "@/lib/api/client";
import type { SystemStatus } from "@/lib/api/types";
import { useApi } from "@/lib/api/useApi";

export const STATUS_POLL_MS = 15_000;

export function useSystemStatus() {
  const load = useCallback(
    (signal: AbortSignal): Promise<SystemStatus> => api.get("/api/v1/system/status", { signal }),
    [],
  );
  return useApi(load, { pollMs: STATUS_POLL_MS });
}
