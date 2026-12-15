import type { Answer } from "@/components/AnswerChip";

import { WAITING_STATE, type AskSpec } from "./api/types";

/** Option keys that mean "nothing there" for choice asks. */
const NONE_KEYS = new Set(["none", "nothing", "no", "neither", "empty"]);

/** A count option key as a number: "11_plus" is 11; anything else non-numeric is null. */
export function countValue(key: string | null): number | null {
  if (key === null) return null;
  if (key === "11_plus") return 11;
  return /^\d+$/.test(key) ? Number(key) : null;
}

export type AnswerView = { tone: Answer; text: string };

function humanize(key: string): string {
  const words = key.replace(/[_-]+/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/**
 * How an answer looks: its tone (colour) and its words. Abstentions are "Unsure";
 * the key an alert fires on is "alert"; counts and categories show their value.
 */
export function answerView(spec: AskSpec | null, answer: string | null): AnswerView {
  if (answer === null || answer === "abstain") return { tone: "unsure", text: "Unsure" };
  if (answer === WAITING_STATE) return { tone: "unsure", text: "Waiting" };
  const alert = spec?.alert?.on === answer;
  const kind = spec?.kind ?? "bool";
  let view: AnswerView;
  if (kind === "count") {
    view = { tone: answer === "0" ? "no" : "yes", text: answer === "11_plus" ? "11+" : answer };
  } else if (kind === "bool" || answer === "yes" || answer === "no") {
    view = answer === "yes" ? { tone: "yes", text: "Yes" } : answer === "no" ? { tone: "no", text: "No" } : { tone: "yes", text: humanize(answer) };
  } else {
    view = { tone: NONE_KEYS.has(answer) ? "no" : "yes", text: humanize(answer) };
  }
  return alert ? { ...view, tone: "alert" } : view;
}
