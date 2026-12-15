import type { CountSourcesView } from "@/components/ask-card/AskCard";

import { countValue } from "../answers";
import type { AskSpec } from "../api/types";

import type { LiveStore, StoredLoc } from "./liveStore";
import { allowedLocAgeMs } from "./locAge";
import type { Track } from "./track";

/** A detector count older than this no longer drives the state (docs/perception.md). */
export const DETECTOR_COUNT_MAX_AGE_MS = 2_000;

/**
 * The detector's and the fast model's counts for a count ask with a target, and which one
 * drives the state, following the backend's rule: the ask's `localize.count_source` (the
 * server default is the detector); with "detector", a recent detector count (2 s, or 1.5 beats when beats are slower)
 * drives it, otherwise the model's readout does. Null for other asks, and while no detector
 * count was ever seen for the ask (a stream without a detector) unless the ask asks for one.
 */
export function countSources(
  spec: AskSpec | null,
  loc: StoredLoc | undefined,
  atMs: number,
  modelAnswer: string | null | undefined,
  everCounted: boolean,
): CountSourcesView | null {
  if (spec?.kind !== "count" || !spec.target) return null;
  const setting = spec.localize?.count_source ?? null;
  if (!everCounted && setting !== "detector") return null;
  const count = loc?.count ?? null;
  const age = loc ? atMs - loc.t_ms : -1;
  const fresh = loc !== undefined && age >= 0 && age <= allowedLocAgeMs(loc, DETECTOR_COUNT_MAX_AGE_MS);
  const detector = count !== null && fresh ? String(count) : null;
  let model: string | null = null;
  if (modelAnswer && modelAnswer !== "abstain") model = modelAnswer === "11_plus" ? "11+" : modelAnswer;
  if (setting === "vlm") {
    return { detector, model, drives: "model", note: "This ask counts with the model; the detector count is shown for comparison." };
  }
  if (detector !== null) {
    return { detector, model, drives: "detector", note: "The detector's count (from the last beat or two) drives the state; the model's answer is shown beside it." };
  }
  return { detector, model, drives: "model", note: "No recent detector count, so the model's count drives the state." };
}

/**
 * Answers per second actually evaluated (carried beats excluded) over the last
 * `windowMs` of media time ending at the track's newest decision.
 */
export function measuredRate(track: Track | undefined, windowMs = 10_000): number {
  if (!track?.n) return 0;
  const last = track.lastT ?? 0;
  const from = track.lowerBound(last - windowMs);
  let first = -1;
  let lastEval = -1;
  let count = 0;
  for (let i = from; i < track.n; i++) {
    if (track.carried[i] === 1) continue;
    if (first < 0) first = track.t[i] ?? 0;
    lastEval = track.t[i] ?? 0;
    count += 1;
  }
  const span = lastEval - first;
  if (count < 2 || span <= 0) return 0;
  return ((count - 1) * 1000) / span;
}

/** Answers per second over all asks (the stage badge). */
export function answersPerSecond(store: LiveStore, askIds: string[], windowMs = 10_000): number {
  let total = 0;
  for (const id of askIds) total += measuredRate(store.track(id), windowMs);
  return total;
}

/**
 * One value in 0..1 per decision for a sparkline: yes-ness for yes/no asks
 * (confidence of yes, 1 - confidence of no, 0.5 for unsure), the value over the
 * largest seen for counts, and "something there" for choices.
 */
export function sparklineValues(track: Track | undefined, spec: AskSpec | null, n: number, endMs?: number): number[] {
  if (!track?.n) return [];
  const end = endMs === undefined ? track.n : track.indexAtOrBefore(endMs) + 1;
  const start = Math.max(0, end - n);
  const out: number[] = [];
  const kind = spec?.kind ?? "bool";
  let maxCount = 1;
  if (kind === "count") {
    for (let i = start; i < end; i++) maxCount = Math.max(maxCount, countValue(track.keyAt(i)) ?? 0);
  }
  for (let i = start; i < end; i++) {
    const key = track.keyAt(i);
    const conf = track.conf[i] ?? 0;
    if (key === null) out.push(0.5);
    else if (kind === "count") out.push((countValue(key) ?? 0) / maxCount);
    else if (key === "no" || key === "none") out.push(1 - conf);
    else out.push(conf);
  }
  return out;
}
