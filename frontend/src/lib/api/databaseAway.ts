/**
 * Whether the API says its database is not answering (503 `database.unavailable`, with
 * Retry-After). A calm, app-wide state: the pages that poll keep what they show and try again
 * by themselves, and the shell shows one notice until any request works again.
 */
import { useSyncExternalStore } from "react";

export const DATABASE_UNAVAILABLE = "database.unavailable";
/** Used when the 503 carries no Retry-After (docs/operations.md, Database limits: 5 s). */
export const DEFAULT_RETRY_S = 5;

/*
 * The notice is kept per request path: a path that got the 503 stays "away" until that same path
 * answers, so other calls that happen to work (the status poll, say) do not make the notice
 * flicker. A path that nobody asks about any more (its page was left) expires after 3 retry
 * waits, so the notice never outlives the trouble.
 */
const EXPIRES_AFTER_S = 3 * 30;
const awayPaths = new Map<string, number>();
let away = false;
let expiry: number | undefined;
const listeners = new Set<() => void>();

function refresh(): void {
  const now = Date.now();
  for (const [path, until] of awayPaths) if (until <= now) awayPaths.delete(path);
  const next = awayPaths.size > 0;
  window.clearTimeout(expiry);
  if (next) expiry = window.setTimeout(refresh, Math.max(1000, Math.min(...awayPaths.values()) - now));
  if (next === away) return;
  away = next;
  listeners.forEach((l) => {
    l();
  });
}

/** A request to `path` got 503 `database.unavailable`. */
export function markDatabaseAway(path: string, retryAfterS?: number): void {
  awayPaths.set(path, Date.now() + Math.max(EXPIRES_AFTER_S, 3 * (retryAfterS ?? DEFAULT_RETRY_S)) * 1000);
  refresh();
}

/** A request to `path` worked: that path is no longer away. */
export function markDatabaseOk(path: string): void {
  if (awayPaths.delete(path)) refresh();
}

/** Tests and sign-out: forget everything. */
export function resetDatabaseAway(): void {
  awayPaths.clear();
  refresh();
}

export function isDatabaseAway(): boolean {
  return away;
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useDatabaseAway(): boolean {
  return useSyncExternalStore(subscribe, isDatabaseAway, () => false);
}

/** Milliseconds to wait before asking again: Retry-After, never under 1 s, never over 30 s. */
export function retryDelayMs(retryAfterS: number | undefined): number {
  return Math.min(30, Math.max(1, retryAfterS ?? DEFAULT_RETRY_S)) * 1000;
}
