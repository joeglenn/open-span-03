/** High detail (docs/models.md, "High detail (per stream)"): what it is, and how to say what is in effect. */
import type { StatusTone } from "@/components/StatusPill";
import type { Loadable } from "@/lib/api/useApi";
import type { SystemStatus } from "@/lib/api/types";

export type HighDetail = NonNullable<SystemStatus["high_detail"]>;
export type DetailChoice = "standard" | "high";

/** The plain sentence next to the switch. The numbers are the measured ones of docs/models.md, with the hardware and date beside them. */
export const HIGH_DETAIL_SENTENCE =
  "Sees small and distant things better, with about 40 % fewer readings a second (41 % with one ask, 36 % with two; idle AMD Strix Halo GPU, Decision-4B, 2026-12-10), and with both fast servers loaded the GPU memory in use is 9.85 GB (idle AMD Strix Halo GPU, 2026-12-11). Each High detail camera takes about as much of the GPU as 1.7 standard ones.";

export const HIGH_DETAIL_DOCS = "docs/models.md, “High detail (per stream)”";

/**
 * The High detail server on its own row (never in the header pill): not set up, asleep (normal:
 * it unloads its model when idle), ready, or not answering (the only red one).
 */
export function highDetailView(hd: (Pick<HighDetail, "configured" | "sleeping"> & Partial<HighDetail>) | undefined): { tone: StatusTone; label: string; note: string } {
  if (!hd?.configured) {
    return { tone: "idle", label: "Not set up", note: "Optional. Streams set to High detail run on the standard server." };
  }
  if (hd.reachable === false) {
    return {
      tone: "down",
      label: "Not answering",
      note: "Streams set to High detail keep running on the standard server and try this one again by themselves.",
    };
  }
  if (hd.sleeping) {
    return { tone: "idle", label: "Asleep (normal)", note: "It unloads its model when idle; the first request after that is a little slower." };
  }
  if (hd.reachable === true) return { tone: "ok", label: "Ready", note: "" };
  return { tone: "warn", label: "Checking", note: "Not probed yet." };
}

/** One thing in the stream settings the user should know about: a note (amber) or a problem (red, a failed save). */
export type SettingsItem = { id: string; kind: "note" | "problem" };

/**
 * The High detail things that count for the marker on the Asks heading: the server is down and the
 * setting is off (a note), and a save that failed (a problem). Not set up is a standing fact of the
 * install, shown as a pill, and does not count. The switch renders from this list.
 */
export function highDetailItems(p: { highDetail: HighDetail | undefined | "loading"; checked: boolean; error?: string | null | undefined }): SettingsItem[] {
  const out: SettingsItem[] = [];
  const hd = p.highDetail === "loading" ? undefined : p.highDetail;
  if (hd?.configured === true && highDetailView(hd).tone === "down" && !p.checked) out.push({ id: "high-detail-down", kind: "note" });
  if (p.error) out.push({ id: "high-detail-error", kind: "problem" });
  return out;
}

/** Can a stream be switched to High detail on this install? (The setting is accepted either way.) */
export function highDetailConfigured(status: Loadable<SystemStatus>): boolean | null {
  if (status.state !== "ready") return null;
  return status.data.high_detail?.configured ?? false;
}

/**
 * The label for a stream: nothing for standard; "High detail" when it is in effect;
 * "High detail (not available: using standard)" when it is set but running on standard.
 */
export function detailLabel(setting: DetailChoice | undefined, inEffect: DetailChoice | undefined): string | null {
  if (setting !== "high") return null;
  return inEffect === "high" ? "High detail" : "High detail (not available: using standard)";
}

/**
 * A stream degraded only because the High detail server does not answer is still running, on the
 * standard server: not a failing camera. True when the cause is that code and nothing else.
 */
export function onlyHighDetailTrouble(code: string | null | undefined, notes: readonly { code: string }[] = []): boolean {
  return code === "high_detail_unavailable" && notes.every((n) => n.code === "high_detail_unavailable" || n.code === "high_detail_not_configured");
}

export const HIGH_DETAIL_CODES: ReadonlySet<string> = new Set(["high_detail_unavailable", "high_detail_not_configured"]);
