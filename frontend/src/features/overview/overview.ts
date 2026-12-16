/** The Overview page's numbers: pure functions over what the API returns. */
import type { Monitor, RunSummary, StreamStatus, SystemStatus } from "@/lib/api/types";

/** Stream states that mean "it is being watched now". */
const WATCHING = new Set(["starting", "running", "degraded"]);

export function isWatching(state: string): boolean {
  return WATCHING.has(state);
}

export type Tally = { frames: number; decisions: number; carried: number; events: number };
export const ZERO: Tally = { frames: 0, decisions: 0, carried: 0, events: 0 };

/** A run's stat as a count (the stats object is free-form JSON): anything else is 0. */
export function statCount(stats: Record<string, unknown> | undefined, key: string): number {
  const value = stats?.[key];
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? Math.floor(value) : 0;
}

/** What one run did: frames delivered, answers from the model, events raised. */
export function tallyOf(stats: Record<string, unknown> | undefined): Tally {
  return {
    frames: statCount(stats, "frames"),
    decisions: statCount(stats, "answers"),
    carried: statCount(stats, "carried"),
    events: statCount(stats, "events"),
  };
}

export function addTally(a: Tally, b: Tally): Tally {
  return {
    frames: a.frames + b.frames,
    decisions: a.decisions + b.decisions,
    carried: a.carried + b.carried,
    events: a.events + b.events,
  };
}

/** The finished runs of a stream, leaving out `currentRunId` (its numbers come from the live status). */
export function finishedTally(runs: readonly RunSummary[], currentRunId: string | null): Tally {
  return runs.filter((r) => r.id !== currentRunId).reduce((sum, r) => addTally(sum, tallyOf(r.stats)), ZERO);
}

export type StreamNow = { id: string; name: string; kind: string; status: StreamStatus | null };

export type Counters = {
  totals: Tally;
  streams: { watching: number; total: number };
  monitors: { watching: number; total: number };
  /** Streams whose numbers could not be read this time. */
  unread: number;
  /** Some stream keeps a limited history: the totals count work done, including history since removed. */
  retention: boolean;
};

export function monitorWatching(monitor: Monitor): boolean {
  return monitor.enabled && isWatching(monitor.health.state);
}

export function countersOf(
  perStream: readonly { now: StreamNow; finished: Tally | null }[],
  monitors: readonly Monitor[],
): Counters {
  let totals = ZERO;
  let unread = 0;
  for (const { now, finished } of perStream) {
    if (finished) totals = addTally(totals, finished);
    if (now.status) totals = addTally(totals, tallyOf(now.status.stats));
    if (!now.status || !finished) unread += 1;
  }
  return {
    totals,
    streams: { watching: perStream.filter((s) => s.now.status && isWatching(s.now.status.state)).length, total: perStream.length },
    monitors: { watching: monitors.filter(monitorWatching).length, total: monitors.length },
    unread,
    retention: monitors.some((m) => typeof m.retention_days === "number"),
  };
}

/** A big number with thin grouping: 12,345 (the user's locale). */
export function formatCount(n: number): string {
  return n.toLocaleString(undefined);
}

const TODO_MODEL = "Fewer questions or streams, a lower checking rate, or a faster model helps.";

/** "3.0 asked, 6.6 answered per second", or null when no capacity was measured. */
export function capacityLine(capacity: SystemStatus["capacity"] | undefined, running = 1): string | null {
  const answered = capacity?.capacity_hz;
  // Nothing running asks for nothing: a capacity line would only be a number without a meaning.
  if (running <= 0 || !capacity || answered === null || answered === undefined) return null;
  const asked = `Your running streams ask for ${capacity.demand_hz.toFixed(1)} answers per second; the fast model has answered up to ${answered.toFixed(1)} per second.`;
  // Asked more than answered is not an overload (a slow camera or a still picture lowers it too):
  // only the server's own `overloaded` says the models cannot keep up.
  return capacity.overloaded === true ? `${asked} The models cannot keep up: some questions are read less often than they ask. ${TODO_MODEL}` : asked;
}

/** A fresh install: nothing watched, nothing configured. */
export function isFresh(streamCount: number, monitorCount: number): boolean {
  return streamCount === 0 && monitorCount === 0;
}
