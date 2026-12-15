import type { StatusTone } from "@/components/StatusPill";

import type { Provider } from "./types";

const STATE_VIEW: Record<Provider["state"], { tone: StatusTone; label: string }> = {
  ready: { tone: "ok", label: "Ready" },
  warming: { tone: "warn", label: "Warming up" },
  down: { tone: "down", label: "Not answering" },
  unknown: { tone: "idle", label: "Not checked yet" },
};

export const SOURCE_WORDS: Record<Provider["source"], string> = {
  saved: "Saved here",
  environment: "From the install's settings (environment)",
  none: "Not set",
};

export function stateChip(p: Provider): { tone: StatusTone; label: string } {
  if (!p.configured) return { tone: "idle", label: p.source === "saved" ? "Switched off" : "Not set up" };
  return STATE_VIEW[p.state];
}

