/** A monitor's health in words (docs/api.md, Monitors). */
import type { StatusTone } from "@/components/StatusPill";
import { formatAgo, formatSeconds, formatWhen } from "@/lib/format";
import type { Monitor, MonitorHealth } from "@/lib/api/types";

import { CAMERA_CODES, fallbackSentence } from "./reasonCodes";

const STATE: Record<string, { tone: StatusTone; label: string }> = {
  off: { tone: "idle", label: "Off" },
  scheduled: { tone: "idle", label: "Outside its schedule" },
  waiting: { tone: "warn", label: "Waiting" },
  stopped: { tone: "idle", label: "Stopped" },
  idle: { tone: "idle", label: "Idle" },
  starting: { tone: "warn", label: "Starting" },
  running: { tone: "ok", label: "Running" },
  degraded: { tone: "warn", label: "Degraded" },
  paused: { tone: "warn", label: "Paused" },
  failed: { tone: "down", label: "Failed" },
};

const LIVE = new Set(["starting", "running", "degraded", "paused", "waiting"]);

/** The Monitors switch shows "on" for a monitor that is on, and for a stream started by hand that
 * runs now (switching it off stops that run too, so one click turns a running camera off). */
export function switchOn(monitor: Pick<Monitor, "enabled" | "health">): boolean {
  return monitor.enabled || LIVE.has(monitor.health.state);
}

/**
 * Reason codes that mean the camera itself is in trouble (docs/api.md, Monitors); the
 * other codes come from the engine or the monitor (`fast_endpoint_down`, `reduced`,
 * `outside_schedule`, ...). The server sends the code, this never reads wording.
 */
export const CAMERA_TROUBLE_CODES: ReadonlySet<string> = new Set(CAMERA_CODES);

/** The camera itself is in trouble, decided from a stable reason code (never from wording). */
export function cameraTrouble(code: string | null | undefined): boolean {
  return code !== null && code !== undefined && CAMERA_TROUBLE_CODES.has(code);
}

export function sourceTrouble(health: Pick<MonitorHealth, "reason">): boolean {
  return cameraTrouble(health.reason);
}

/** Running on the standard server because the High detail server does not answer: a note, not a fault. */
export function highDetailFallback(health: Pick<MonitorHealth, "state" | "reason">): boolean {
  return health.state === "degraded" && health.reason === "high_detail_unavailable";
}

export function healthState(health: MonitorHealth): { tone: StatusTone; label: string } {
  if (highDetailFallback(health)) return { tone: "ok", label: "Running (standard detail)" };
  // The deep model missed its deadline: the camera and the fast answers run, changes stand unconfirmed.
  if (health.state === "degraded" && health.reason === "deep_endpoint_slow") return { tone: "warn", label: "Running (deep model slow)" };
  // Degraded only for missing extras (no deep model, no perception): the camera runs.
  if (health.state === "degraded" && !sourceTrouble(health)) return { tone: "warn", label: "Running with less" };
  return STATE[health.state] ?? { tone: "idle", label: health.state };
}

/** Short facts under the badge: last frame, outages, retry, next change. */
export function healthFacts(health: MonitorHealth): string[] {
  const facts: string[] = [];
  if (health.last_frame_age_s !== null) facts.push(`last frame ${formatAgo(health.last_frame_age_s)}`);
  if (health.source_outages) facts.push(`${health.source_outages} outage${health.source_outages === 1 ? "" : "s"} this run`);
  if (health.retry_in_s !== null) facts.push(`retry in ${formatSeconds(health.retry_in_s)}`);
  if (health.next_change) facts.push(`${health.in_schedule ? "window ends" : "next window"} ${formatWhen(health.next_change)}`);
  return facts;
}

/** The sentence for people, shown on the badge line (`detail`, else the sentence for the code), or null. */
export function healthDetail(health: Pick<MonitorHealth, "detail"> & Partial<Pick<MonitorHealth, "reason">>): string | null {
  const text = health.detail?.trim() ?? "";
  // The server's own sentence first; ours (per code) when it sent none.
  return text === "" ? fallbackSentence(health.reason) : text;
}

/** The scrubbed underlying error for the Details disclosure (`raw`), or null. */
export function healthRaw(health: Pick<MonitorHealth, "raw">): string | null {
  const text = health.raw?.trim() ?? "";
  return text === "" ? null : text;
}

/** Facts beside the cause (a model endpoint that is missing or down), one text each. */
export function healthNotes(health: Pick<MonitorHealth, "notes">): string[] {
  return [...new Set(health.notes.map((n) => n.text.trim()).filter(Boolean))];
}

/** Cadence presets offered in the form; the server stores any lower-case name. */
export const CADENCE_PRESETS = [
  { key: "balanced", label: "Balanced" },
  { key: "eco", label: "Eco" },
  { key: "responsive", label: "Responsive" },
] as const;

/**
 * What the server says it does with the cadence preset: `cadence_preset_applied` and
 * `cadence_preset_note` of the monitor (or stream). While the engine does not apply
 * presets the note says so; nothing here claims more than the server does.
 */
export function cadenceTruth(monitor: Pick<Monitor, "cadence_preset_applied" | "cadence_preset_note"> | null): {
  applied: boolean | null;
  note: string;
} {
  if (!monitor) {
    return { applied: null, note: "After saving, this page says whether the engine applies the preset." };
  }
  return { applied: monitor.cadence_preset_applied, note: monitor.cadence_preset_note };
}
