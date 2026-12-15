/** Helpers for the Memory page: levels, citation markers, moment links. */
import type { MemoryCitation, MemoryNote } from "@/lib/api/types";

export const LEVELS = [
  { value: 0, label: "Notes" },
  { value: 1, label: "10-minute summaries" },
  { value: 2, label: "Hourly summaries" },
  { value: 3, label: "Daily summaries" },
] as const;

export function levelLabel(level: number): string {
  return ["Note", "10-minute summary", "Hourly summary", "Daily summary"][level] ?? `Level ${String(level)}`;
}

/** The Watch view at a note's moment: its run, paused at its start (rollups have no run: the stream). */
export function momentLink(note: Pick<MemoryNote | MemoryCitation, "stream_id" | "run_id" | "start_ms">): string {
  const base = `/live/${encodeURIComponent(note.stream_id)}`;
  return note.run_id ? `${base}?run=${encodeURIComponent(note.run_id)}&t=${String(note.start_ms)}` : base;
}

export type AnswerPart = { kind: "text"; text: string } | { kind: "cite"; n: number };

/** Splits an answer into text and `[n]` citation markers (`[1, 3]` and `[1][3]` too). */
export function splitCitations(text: string): AnswerPart[] {
  const parts: AnswerPart[] = [];
  const re = /\[(\d+(?:\s*,\s*\d+)*)\]/g;
  let last = 0;
  for (let m = re.exec(text); m; m = re.exec(text)) {
    if (m.index > last) parts.push({ kind: "text", text: text.slice(last, m.index) });
    for (const n of (m[1] ?? "").split(",")) parts.push({ kind: "cite", n: Number(n.trim()) });
    last = m.index + m[0].length;
  }
  if (last < text.length) parts.push({ kind: "text", text: text.slice(last) });
  return parts;
}
