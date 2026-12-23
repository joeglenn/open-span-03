import type { StatusTone } from "@/components/StatusPill";
import type { EndpointStatus, SystemStatus } from "@/lib/api/types";
import type { Loadable } from "@/lib/api/useApi";

export type EndpointView = { tone: StatusTone; label: string };

/**
 * One endpoint's state in words: the health monitor's state, overruled by an open
 * circuit breaker (calls are refused until it half-opens) and softened while it
 * half-opens (a trial call is under way).
 */
export function endpointView(endpoint: EndpointStatus): EndpointView {
  if (!endpoint.configured) return { tone: "idle", label: "Not configured" };
  if (endpoint.breaker === "open") return { tone: "down", label: "Unavailable, retrying" };
  switch (endpoint.state) {
    case "ready":
      return endpoint.breaker === "half_open" ? { tone: "warn", label: "Recovering" } : { tone: "ok", label: "Ready" };
    case "warming":
      return { tone: "warn", label: "Warming up" };
    case "down":
      return { tone: "down", label: "Unavailable" };
    default:
      return { tone: "idle", label: "Not checked yet" };
  }
}

/** What the nav pill says about the fast endpoint, which every answer depends on. */
export function inferenceSummary(status: Loadable<SystemStatus>): EndpointView & { detail?: string } {
  if (status.state === "loading") return { tone: "idle", label: "Checking inference" };
  // Old data must not claim "ready" for a server that stopped answering.
  if (status.state === "error" || status.refreshError) return { tone: "down", label: "Status unavailable" };
  const fast = status.data.endpoints.find((e) => e.name === "fast");
  if (!fast?.configured) return { tone: "down", label: "Inference not set up" };
  const view = endpointView(fast);
  const label = {
    "Ready": "Inference ready",
    "Recovering": "Inference recovering",
    "Warming up": "Inference warming up",
    "Unavailable": "Inference unavailable",
    "Unavailable, retrying": "Inference unavailable",
    "Not checked yet": "Inference not checked",
  }[view.label] ?? view.label;
  const detail = [fast.model, fast.detail].filter(Boolean).join(" · ");
  return { tone: view.tone, label, ...(detail ? { detail } : {}) };
}
