/**
 * A stream's retention (`retention_days`) and its disk use, in plain words (docs/operations.md,
 * "Retention" and "Disk use per stream"). The setting covers everything the stream keeps:
 * decisions, events, heatmaps and boxes, pictures and scene notes. Empty keeps everything: that is
 * a choice, so it is said calmly, with the measured growth once there is one.
 */
import type { SystemStatus } from "@/lib/api/types";
import { formatDateTime } from "@/lib/format";

import { formatBytes } from "@/features/system/storage";

export type StorageUsage = NonNullable<NonNullable<SystemStatus["storage"]>["usage"]>;
export type StreamStorage = StorageUsage["streams"][number];
export type RetentionPass = NonNullable<NonNullable<SystemStatus["storage"]>["retention"]>;

export const RETENTION_LABEL = "Keep history for (days)";

/**
 * What happens to unacknowledged alerts, from this install's setting (OPENSPAN03_RETENTION_UNACKED_EXTRA_DAYS,
 * `unacked_extra_days` in the system status): kept that many days past the stream's setting, then removed.
 */
export function unackedRule(extraDays: number | undefined): string {
  if (extraDays === undefined) return "unacknowledged alerts are kept longer, then removed too";
  if (extraDays <= 0) return "unacknowledged alerts go with the rest";
  return `unacknowledged alerts are kept ${String(extraDays)} more day${extraDays === 1 ? "" : "s"}, then removed too`;
}

/**
 * The hint under the setting. What a shorter value does depends on this install's wait
 * (OPENSPAN03_RETENTION_HOLD_HOURS, from the system status): never promise a wait it does not have.
 */
export function retentionHint(coolingOffHours: number | undefined, unackedExtraDays?: number): string {
  const head = `Readings, events with their pictures, boxes and heatmaps, frames and scene notes older than this are removed by the regular upkeep, also while the stream runs. Each question's latest change is always kept; ${unackedRule(unackedExtraDays)}.`;
  let shorter: string;
  if (coolingOffHours === undefined) shorter = " A shorter value asks you to confirm first.";
  else if (coolingOffHours <= 0) shorter = " A shorter value asks you to confirm first; removal then starts within minutes.";
  else {
    const wait = coolingOffHours === 24 ? "a day" : `${String(coolingOffHours)} hour${coolingOffHours === 1 ? "" : "s"}`;
    shorter = ` After a shorter value is saved, removal at the new value waits ${wait}; meanwhile it goes on at the previous value.`;
  }
  return `${head}${shorter} Empty: keep everything.`;
}
export const MAX_RETENTION_DAYS = 36500;

/** The figures of one stream, when the last refresh has them. */
export function usageOf(status: Pick<SystemStatus, "storage"> | null | undefined, streamId: string): StreamStorage | undefined {
  return status?.storage?.usage?.streams.find((s) => s.stream_id === streamId);
}

/** "7" -> 7, "" -> null; anything else is an error sentence. */
export function parseRetention(text: string): { value: number | null; error: string | null } {
  const t = text.trim();
  if (!t) return { value: null, error: null };
  const n = Number(t);
  if (!Number.isInteger(n) || n < 1 || n > MAX_RETENTION_DAYS) {
    return { value: null, error: "Whole days from 1 to 36500, or empty to keep everything." };
  }
  return { value: n, error: null };
}

/** "about 1.2 GB a day"; null when there is no measured rate yet. */
export function perDay(usage: StreamStorage | undefined): string | null {
  if (usage === undefined || usage.per_day_bytes === null) return null;
  return `about ${formatBytes(usage.per_day_bytes)} a day`;
}

/**
 * The calm note under the setting when it is empty. With a measured rate it gives the number;
 * before that, a plain sentence without one. Null when a retention is set.
 */
export function keepingNote(days: number | null, usage: StreamStorage | undefined): string | null {
  if (days !== null) return null;
  const rate = perDay(usage);
  if (rate) return `Keeping everything: ${rate} at the current rate.`;
  return "Keeping everything: the stored history grows for as long as the stream runs.";
}

/** What the setting does, for the line under the field when it is set. */
export function keepsLine(days: number | null): string | null {
  if (days === null) return null;
  return `History older than ${String(days)} day${days === 1 ? "" : "s"} is removed, oldest first, while the stream keeps running.`;
}

/**
 * A save that removes existing history: the value goes down, or from empty (keep everything) to a
 * number. Raising the value or clearing it removes nothing and saves directly.
 */
export function shortens(saved: number | null | undefined, next: number | null): boolean {
  return next !== null && (saved === null || saved === undefined || next < saved);
}

export type RemovalNotice = { title: string; lines: [string, string]; confirm: string; cancel: string };

/**
 * The second step before a save that removes history: the same words on the Watch view and in the
 * camera form. It names the date before which the stream's history goes, what goes and what stays,
 * that it cannot be undone, and when it starts (after the server's cooling-off).
 */
export function removalNotice(days: number, now: Date, coolingOffHours: number | undefined, unackedExtraDays?: number): RemovalNotice {
  const hour = 3_600_000;
  const before = new Date(now.getTime() - days * 24 * hour);
  // Only promise an undo window the install has (its status loaded and the wait not switched off).
  const starts =
    coolingOffHours !== undefined && coolingOffHours > 0
      ? `Removal starts ${formatDateTime(new Date(now.getTime() + coolingOffHours * hour).toISOString())}; change the setting back before then to keep it.`
      : "Removal starts within minutes.";
  return {
    title: "Remove older history?",
    lines: [
      `This stream's history from before ${formatDateTime(before.toISOString())} will be removed: readings, events with their pictures, boxes and heatmaps, frames and scene notes. Each question's latest change is kept; ${unackedRule(unackedExtraDays)}.`,
      `This cannot be undone. ${starts} After that, history older than ${String(days)} day${days === 1 ? "" : "s"} keeps being removed as it ages.`,
    ],
    confirm: "Remove older history",
    cancel: "Go back",
  };
}

/** Next to the setting while the server's cooling-off lasts; null when there is none (or it is over). */
export function holdNote(holdUntil: string | null | undefined, now: Date = new Date()): string | null {
  if (!holdUntil || new Date(holdUntil).getTime() <= now.getTime()) return null;
  return `Removal starts ${formatDateTime(holdUntil)}; change the setting back before then to keep it.`;
}

/** The one-line summary on the Monitors list. */
export function retentionSummary(days: number | null | undefined, usage: StreamStorage | undefined): string {
  if (days) return `Keeps history ${String(days)} day${days === 1 ? "" : "s"}`;
  const rate = perDay(usage);
  return rate ? `Keeps everything (${rate})` : "Keeps everything";
}

/** The growth cell of the storage panel. */
export function growthText(usage: StreamStorage): string {
  if (usage.per_day_bytes === null) return "not measured yet";
  const hours = usage.measured_hours ?? 24;
  const over = hours >= 24 ? "last 24 hours" : `last ${hours.toFixed(hours < 10 ? 1 : 0)} hours`;
  return `${formatBytes(usage.per_day_bytes)} a day (${over})`;
}

export function oldestText(usage: StreamStorage): string {
  return usage.oldest_at ? formatDateTime(usage.oldest_at) : "nothing kept yet";
}

export function retentionCell(days: number | null | undefined, holdUntil?: string | null, now: Date = new Date()): string {
  const cell = days ? `${String(days)} day${days === 1 ? "" : "s"}` : "everything";
  if (!holdUntil || new Date(holdUntil).getTime() <= now.getTime()) return cell;
  return `${cell} (removal starts ${formatDateTime(holdUntil)})`;
}

export type AgePass = NonNullable<NonNullable<SystemStatus["storage"]>["age"]>;

/**
 * Sentences about the retention passes: removals since start (or a counting period), and what went
 * wrong in the last finished pass. A failed plan comes first and is said as such in every mode
 * (removing, counting only, paused): no stream's retention ran then.
 */
export function retentionPassLine(pass: RetentionPass | null | undefined, age?: AgePass | null): string | null {
  const parts = [
    pass ? planFailureLine(pass) : null,
    pass ? passLine(pass) : null,
    pass ? unackedGraceLine(pass) : null,
    pass ? failureLine(pass) : null,
    age ? ageFailureLine(age) : null,
  ];
  const out = parts.filter((p): p is string => p !== null);
  return out.length ? out.join(" ") : null;
}

/**
 * The first day of the time limit on unacknowledged alerts on this database (1.2.1): such alerts past
 * the limit are only counted until `unacked_grace_until`.
 */
export function unackedGraceLine(pass: RetentionPass, now: Date = new Date()): string | null {
  const until = pass.unacked_grace_until;
  if (!until || new Date(until).getTime() <= now.getTime()) return null;
  const extra = pass.unacked_extra_days;
  const n = pass.unacked_would_remove;
  const would = n > 0 ? `: ${String(n)} would be removed now` : "";
  return `Unacknowledged alerts older than their stream's setting plus ${String(extra)} day${extra === 1 ? "" : "s"} are new to removal: they are kept until ${formatDateTime(until)}${would}. Acknowledging one does not keep it; a longer setting does.`;
}

/** The last finished pass could not plan: nothing of retention ran, for any stream. */
export function planFailureLine(pass: RetentionPass): string | null {
  if (!pass.plan_failure) return null;
  return `Retention did not run on the last pass: ${pass.plan_failure}; nothing was removed by retention. The log says more.`;
}

/** The last finished pass's failures (streams, a month partition drop), in every mode. */
export function failureLine(pass: RetentionPass): string | null {
  if (pass.failures <= 0) return null;
  const n = pass.failures;
  const when = pass.last_failure_at ? ` (${formatDateTime(pass.last_failure_at)})` : "";
  const what = pass.last_failure ? `: ${pass.last_failure}${when}` : "";
  const times = n === 1 ? "once" : `${String(n)} times`;
  return `Retention failed ${times} in the last pass (the rest of the pass went on)${what}. The log says more.`;
}

/** The hourly frame age pass failed (it removes the frames of runs past their stream's retention). */
export function ageFailureLine(age: AgePass): string | null {
  if (!age.last_failure) return null;
  const when = age.last_failure_at ? ` (${formatDateTime(age.last_failure_at)})` : "";
  return `The hourly frame pass failed${when}: ${age.last_failure}. The log says more.`;
}

function passLine(pass: RetentionPass): string | null {
  if (pass.dry_run) {
    // The dry-run setting has no end; the grace period after the upgrade has one.
    const until = !pass.dry_run_setting && pass.grace_until ? ` until ${formatDateTime(pass.grace_until)}` : "";
    const would = Object.entries(pass.would_remove).filter(([, n]) => n > 0);
    const what = would.length ? `: it would remove ${would.map(([k, n]) => `${String(n)} ${k}`).join(", ")}` : "";
    return `Retention only reports for now${until}${what}. Nothing is removed yet.`;
  }
  if (pass.paused_until) {
    return `Retention is paused until ${formatDateTime(pass.paused_until)}: the clock jumped forward, and nothing is removed until it has run steadily for a day.`;
  }
  const removed = Object.entries(pass.removed).filter(([, n]) => n > 0);
  if (!removed.length) return pass.passes > 0 ? "Retention has had nothing to remove since the app started." : null;
  const backlog = pass.backlog ? " Older history is still being removed, a batch at a time." : "";
  return `Removed by retention since the app started: ${removed.map(([k, n]) => `${String(n)} ${k}`).join(", ")}.${backlog}`;
}

/** The note on the Watch view when the run's beginning was removed by retention. */
export function trimmedNote(keptFrom: string | null | undefined, days: number | null | undefined): string | null {
  if (!keptFrom) return null;
  const keep = days ? ` (this stream keeps ${String(days)} day${days === 1 ? "" : "s"})` : "";
  return `History before ${formatDateTime(keptFrom)} was removed by retention${keep}.`;
}
