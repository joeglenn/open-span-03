import type { Answer } from "@/components/AnswerChip";
import { formatNoReading } from "@/components/ask-card/format";
import type { FeedEvent } from "@/lib/api/types";

/** Rows have one height, so only the rows in view are rendered. */
export const FEED_ROW_PX = 88;
/** Below the desktop header's width a row has its text above its buttons. */
export const FEED_ROW_NARROW_PX = 172;
export const OVERSCAN = 4;

/** How a state reads as an answer: counts are numbers, on/off are yes/no. */
export function stateView(event: Pick<FeedEvent, "kind" | "to_state">): { tone: Answer; text: string } {
  const to = event.to_state;
  if (event.kind === "alert") return { tone: "alert", text: to === "on" ? "Yes" : to ? humanize(to) : "Alert" };
  if (to === "unknown") return { tone: "unsure", text: "No clear reading" };
  if (to === null || to === "abstain") return { tone: "unsure", text: "Unsure" };
  if (to === "on" || to === "yes") return { tone: "yes", text: "Yes" };
  if (to === "off" || to === "no") return { tone: "no", text: "No" };
  if (to === "11_plus") return { tone: "yes", text: "11+" };
  if (/^\d+$/.test(to)) return { tone: to === "0" ? "no" : "yes", text: to };
  return { tone: "yes", text: humanize(to) };
}

function humanize(key: string): string {
  const words = key.replace(/[_-]+/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** The Watch view of the event's run, paused at its moment. */
export function traceLink(event: Pick<FeedEvent, "stream_id" | "run_id" | "start_ms">): string {
  return `/live/${encodeURIComponent(event.stream_id)}?run=${encodeURIComponent(event.run_id)}&t=${String(event.start_ms)}`;
}

/**
 * For an event into the `unknown` state: how long there was no clear reading ("for 14 s"), or
 * that it is not over. Not an error and not "cannot tell": nothing clear came in for a while.
 * Null for every other event.
 */
export function noReadingText(event: Pick<FeedEvent, "to_state" | "start_ms" | "end_ms">): string | null {
  if (event.to_state !== "unknown") return null;
  if (event.end_ms === null) return "no clear reading, not over yet";
  return `no clear reading for ${formatNoReading(Math.max(0, (event.end_ms - event.start_ms) / 1000))}`;
}
