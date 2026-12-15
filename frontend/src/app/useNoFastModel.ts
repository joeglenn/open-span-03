import { inferenceSummary } from "./inference";
import { useSystemStatus } from "./useSystemStatus";

/** Whether the fast model has no address at all (the app is up; nothing can be watched yet). */
export function useNoFastModel(): boolean {
  const status = useSystemStatus();
  return status.state === "ready" && inferenceSummary(status).label === "Inference not set up";
}
