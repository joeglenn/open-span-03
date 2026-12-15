/** The Disk and Memory-vectors sections of the System page (docs/operations.md "Disk space", docs/memory.md). */
import type { StatusTone } from "@/components/StatusPill";
import type { SystemStatus } from "@/lib/api/types";
import { formatDateTime } from "@/lib/format";

export type Storage = NonNullable<SystemStatus["storage"]>;
export type MemoryVectors = NonNullable<SystemStatus["memory_vectors"]>;

const UNITS = ["B", "KB", "MB", "GB", "TB"] as const;

/** 1536 -> "1.5 KB"; one decimal under 10, none above; null -> "unknown". */
export function formatBytes(n: number | null | undefined): string {
  if (n === null || n === undefined) return "unknown";
  let v = Math.max(0, n);
  let i = 0;
  while (v >= 1000 && i < UNITS.length - 1) {
    v /= 1000;
    i += 1;
  }
  return `${i === 0 || v >= 10 ? String(Math.round(v)) : v.toFixed(1)} ${UNITS[i] ?? "B"}`;
}

export type DiskView = { tone: StatusTone; label: string; sentence: string };

/** The level in plain words: calm when ok, a warning before it is full, red only when full. */
export function diskView(s: Storage): DiskView {
  const free = s.free_bytes === null || s.free_bytes === undefined ? "" : `${formatBytes(s.free_bytes)} free`;
  const pct = s.free_percent === null || s.free_percent === undefined ? "" : ` (${s.free_percent.toFixed(0)} %)`;
  switch (s.level) {
    case "ok":
      return { tone: "ok", label: "Enough space", sentence: `${free}${pct}.` };
    case "low":
      return {
        tone: "warn",
        label: "Getting low",
        sentence: `${free}${pct}, under the warning mark of ${formatBytes(s.warn_free_bytes)}. Free some space now: when it runs out, frames cannot be kept.`,
      };
    case "full":
      return {
        tone: "down",
        label: "Full",
        sentence: "The disk is full: frames are not being kept and every running stream says so. Free some space; it recovers by itself a few seconds after writes work again.",
      };
    default:
      return { tone: "idle", label: "Not read yet", sentence: "The free space has not been read yet." };
  }
}

/** The note's code is stable; the sentence is the server's own (it has the numbers). */
export const DISK_NOTE_TITLE: Record<string, string> = {
  disk_full_other_data: "Something else fills this disk",
  disk_recent_floor: "The newest frames are being kept",
};

export function diskNoteTitle(code: string): string {
  return DISK_NOTE_TITLE[code] ?? "About the disk";
}

/** The mark that starts the emergency pass and where it stops, in plain words. */
export function marksLine(s: Storage): string {
  return `Warning under ${formatBytes(s.warn_free_bytes)} free; the cleanup starts under ${formatBytes(s.low_water_bytes)} and stops at ${formatBytes(s.high_water_bytes)}.`;
}

export function keepRecentLine(s: Storage): string {
  return s.keep_recent_hours > 0 ? `Cleanup never deletes frames younger than ${String(s.keep_recent_hours)} hours.` : "Cleanup has no protected recent period.";
}

export function emergencyLine(s: Storage): string {
  const e = s.emergency;
  if (!e.enabled) return "The emergency cleanup is switched off.";
  if (e.passes === 0) return "The emergency cleanup has not had to run.";
  return `The emergency cleanup ran ${String(e.passes)} time${e.passes === 1 ? "" : "s"}: ${String(e.frames_deleted)} frames, ${formatBytes(e.bytes_freed)} freed.`;
}

/**
 * The last emergency pass as history: it sits beside a note that may say nothing is deleted now, so it
 * names itself as an earlier pass, with its time, and never as "last time".
 */
export function earlierPassLine(s: Storage): string | null {
  const e = s.emergency;
  if (!e.last_result) return null;
  const text = e.last_result.charAt(0).toLowerCase() + e.last_result.slice(1);
  return `Earlier pass${e.last_at ? ` (${formatDateTime(e.last_at)})` : ""}: ${text}`;
}

export type VectorsView = { tone: StatusTone; label: string; line: string | null };

/** The line under Memory: whether new notes get a vector and how many wait. */
export function vectorsView(v: MemoryVectors): VectorsView {
  const waiting = v.waiting ?? null;
  const changed = v.waiting_after_model_change ?? 0;
  const count = waiting === null ? "" : `${String(waiting)} note${waiting === 1 ? "" : "s"} still without a vector`;
  const after = changed > 0 ? ` (${String(changed)} of them since the embedding model changed: they are embedded again, and until then meaning search does not find them; word search still does)` : "";
  switch (v.state) {
    case "off":
      return { tone: "idle", label: "Off", line: "Notes are not given vectors; search finds words only." };
    case "idle":
      return { tone: "ok", label: "Up to date", line: waiting ? `${count}${after}.` : null };
    case "working":
      return { tone: "ok", label: "Working", line: waiting === null ? "Giving older notes a vector." : `${count}${after}; they are being embedded.` };
    case "waiting_for_embedder":
      return { tone: "warn", label: "Waiting for the embedding model", line: `${count || "Notes wait"}${after}. They are embedded when the model answers; word search works meanwhile.` };
    case "blocked":
      return { tone: "warn", label: "Needs a setting", line: `${v.last_error ?? "The embedding model cannot be identified."} New notes are saved without vectors; word search finds them meanwhile.` };
    default:
      return { tone: "warn", label: "Retrying", line: `${count || "Notes wait"}${after}. The last attempt failed; it tries again by itself.` };
  }
}

/** Low or full, or the server has something to say about it: shown first on the System page. */
export function diskNeedsAttention(status: Pick<SystemStatus, "storage">): boolean {
  const s = status.storage;
  return !!s && (s.level === "low" || s.level === "full" || s.note !== null);
}
