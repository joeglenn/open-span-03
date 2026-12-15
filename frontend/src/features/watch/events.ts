import { spokenTime } from "@/lib/time";

import { answerView } from "./answers";
import type { Ask, BeatEvent } from "./api/types";

/** What a state name means as an answer key ("on" -> "yes"). */
export function keyForState(state: string | null): string | null {
  if (state === "on") return "yes";
  if (state === "off") return "no";
  return state;
}

export function eventSentence(event: BeatEvent, ask: Ask | undefined): string {
  const question = ask?.question ?? "An ask";
  const v = answerView(ask?.spec ?? null, keyForState(event.to));
  const what = event.kind === "alert" ? "raised an alert" : "changed";
  const verdict = event.pending ? " (being checked)" : event.confirmed === false ? " (taken back)" : "";
  return `${spokenTime(event.t_ms)}: ${question} ${what}, now ${v.text.toLowerCase()}${verdict}.`;
}

/** Every row has this height, so the list only renders the rows in view. */
export const EVENT_ROW_PX = 40;
/** Height of the list's viewport; more events scroll inside it. */
export const EVENT_VIEW_PX = 240;
const OVERSCAN = 4;

/** The rows to render for a scroll position: [first, last) counted from the newest. */
export function visibleRows(total: number, scrollTop: number, viewPx = EVENT_VIEW_PX): [number, number] {
  const first = Math.max(0, Math.floor(scrollTop / EVENT_ROW_PX) - OVERSCAN);
  const last = Math.min(total, Math.ceil((scrollTop + viewPx) / EVENT_ROW_PX) + OVERSCAN);
  return [first, Math.max(first, last)];
}
