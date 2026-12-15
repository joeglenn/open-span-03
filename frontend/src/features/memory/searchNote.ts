import type { MemorySearch } from "@/lib/api/types";

export type Skipped = NonNullable<MemorySearch["skipped"]>[number];

const SOURCE: Record<Skipped["source"], string> = {
  vector: "meaning search over note text",
  image: "picture search over keyframes",
};

const WHY: Record<Skipped["code"], string> = {
  not_configured: "is not set up on this install",
  unavailable: "is not answering right now",
  timeout: "took too long",
  failed: "failed",
};

/** One plain line for a search source that did not take part. */
export function skippedLine(s: Skipped): string {
  const base = `The ${SOURCE[s.source]} ${WHY[s.code]}`;
  return s.code === "not_configured" || s.code === "unavailable" || !s.detail ? `${base}.` : `${base} (${s.detail}).`;
}

/**
 * What to tell the person about how a search was answered. Only the text fallback gets a note
 * (`method: "text"`); a meaning search needs none. The server's own `note` is the headline
 * when it sent one. Older answers carry no `method`: nothing is said.
 */
export function searchNote(data: Pick<MemorySearch, "method" | "note" | "skipped">): { title: string | null; body: string; reasons: string[] } | null {
  if (data.method !== "text") return null;
  return {
    // The server's sentence says it all; ours only when it sent none.
    title: data.note ? null : "Matched by words, not by meaning",
    body: data.note ?? "Only the full-text index answered, so this finds the words you typed, not other ways of saying them.",
    reasons: (data.skipped ?? []).map(skippedLine),
  };
}
