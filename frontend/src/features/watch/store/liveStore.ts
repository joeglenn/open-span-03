import {
  WAITING_STATE,
  type BeatEvent,
  type BeatLocalization,
  type DecisionPage,
  type EventRecord,
  type RunMessage,
  type RunState,
  type StreamStatus,
} from "../api/types";

import { allowedLocAgeMs } from "./locAge";

import { Track } from "./track";

/** 2 hours at 5 beats a second: what one ask keeps in memory. */
export const DEFAULT_MAX_BEATS = 36_000;
/** Events kept per run (newest win): a flickery ask on a 24/7 camera must not grow forever. */
export const DEFAULT_MAX_EVENTS = 5_000;
const LOCS_PER_ASK = 64;

export type Connection = "idle" | "connecting" | "open" | "reconnecting" | "closed";
/** Why the socket closed for good (no retry): see TERMINAL_CLOSE in liveClient.ts. */
export type CloseReason = "session" | "forbidden" | "not_found" | "bad_request";

export type LatestDecision = {
  t: number;
  answer: string | null;
  confidence: number;
  carried: boolean;
  /** The shown state is `unknown`: seconds without a clear reading (null otherwise). */
  noReadingS: number | null;
};

/** The server's default for `stale_s`, used when an ask does not say. */
export const DEFAULT_STALE_S = 10;

/**
 * A localization as kept: `t_ms` is the frame it was computed on (the item's own `t_ms`,
 * else the beat's), `beat_ms` the beat that carried it. The optional fields of the
 * beat item (`tracks`, `count`, `source`) stay optional: older servers and heatmap-only
 * items leave them out.
 */
export type StoredLoc = Omit<BeatLocalization, "t_ms"> & { t_ms: number; beat_ms: number };

/**
 * The live state of one run: a bounded window of decisions per ask (Track), coarse
 * history paged from REST, events, recent localizations and the connection state.
 * Framework-free; React reads it through `useLiveStore` (useSyncExternalStore on
 * `version`).
 */
export class LiveStore {
  readonly maxBeats: number;
  /** The run this store holds (a new run gets a new store). */
  readonly runId: string | null;
  version = 0;
  head = 0;
  effectiveHz = 0;
  runState: RunState = "idle";
  reason: string | null = null;
  /** The cause as a stable code, the sentence for people, the scrubbed error text, the notes. */
  reasonCode: string | null = null;
  detail: string | null = null;
  raw: string | null = null;
  notes: { code: string; text: string }[] = [];
  /** A live run that has not ended: there is a live head to follow (from the server). */
  followable = false;
  /** From the status (absent on older servers). */
  limitedBy: string | null = null;
  healthy: boolean | null = null;
  /** The newest stream status (REST on open, then `status` messages). */
  status: StreamStatus | null = null;
  connection: Connection = "idle";
  /** Wall-clock ms when the next reconnect is due (while reconnecting). */
  retryAt: number | null = null;
  /** Set when the connection is closed for good. */
  closeReason: CloseReason | null = null;
  readonly maxEvents: number;

  private readonly tracks = new Map<string, Track>();
  private readonly histories = new Map<string, Track>();
  private readonly locs = new Map<string, StoredLoc[]>();
  private readonly eventsById = new Map<string, BeatEvent>();
  /** Events in time order (t_ms, then id), at most maxEvents, oldest dropped first. */
  private readonly eventList: BeatEvent[] = [];
  /** Window asks whose window is not full yet (state "waiting" on the newest beat). */
  private readonly waitingAsks = new Set<string>();
  /** Asks a detector count arrived for. */
  private readonly countedAsks = new Set<string>();
  private eventCache: BeatEvent[] | null = [];
  private readonly listeners = new Set<() => void>();
  private pending = false;

  constructor(options: { maxBeats?: number; maxEvents?: number; runId?: string | null } = {}) {
    this.maxBeats = options.maxBeats ?? DEFAULT_MAX_BEATS;
    this.maxEvents = options.maxEvents ?? DEFAULT_MAX_EVENTS;
    this.runId = options.runId ?? null;
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getVersion = (): number => this.version;

  /** Mark a change and tell subscribers (synchronously; React batches the renders). */
  private changed(): void {
    this.version += 1;
    this.pending = false;
    this.listeners.forEach((listener) => {
      listener();
    });
  }

  track(askId: string): Track | undefined {
    return this.tracks.get(askId);
  }

  history(askId: string): Track | undefined {
    return this.histories.get(askId);
  }

  private trackFor(askId: string): Track {
    let track = this.tracks.get(askId);
    if (!track) {
      track = new Track(this.maxBeats);
      this.tracks.set(askId, track);
    }
    return track;
  }

  ingest(message: RunMessage, notify = true): void {
    if (message.type === "status") {
      this.setStatus(message, false);
    } else {
      const newest = message.t_ms >= this.head;
      this.head = Math.max(this.head, message.t_ms);
      this.effectiveHz = message.effective_hz;
      if (this.runState === "idle" || this.runState === "starting") this.runState = "running";
      for (const a of message.asks) {
        if (a.state === WAITING_STATE) {
          // Nothing to show yet: the window is still filling.
          if (newest) this.waitingAsks.add(a.ask_id);
          continue;
        }
        if (newest) this.waitingAsks.delete(a.ask_id);
        this.trackFor(a.ask_id).insert(message.t_ms, a.answer, a.confidence, a.carried, a.state === "unknown");
      }
      for (const loc of message.loc) this.addLoc({ ...loc, t_ms: loc.t_ms ?? message.t_ms, beat_ms: message.t_ms });
      for (const event of message.events) this.addEvent(event);
    }
    if (notify) this.changed();
    else this.pending = true;
  }

  /** Tell subscribers about changes ingested with notify=false. */
  flush(): void {
    if (this.pending) this.changed();
  }

  private addLoc(loc: StoredLoc): void {
    if (loc.count !== undefined && loc.count !== null) this.countedAsks.add(loc.ask_id);
    let list = this.locs.get(loc.ask_id);
    if (!list) {
      list = [];
      this.locs.set(loc.ask_id, list);
    }
    let at = list.length;
    while (at > 0 && (list[at - 1]?.t_ms ?? 0) > loc.t_ms) at -= 1;
    if (list[at - 1]?.t_ms === loc.t_ms) list[at - 1] = loc;
    else list.splice(at, 0, loc);
    if (list.length > LOCS_PER_ASK) list.splice(0, list.length - LOCS_PER_ASK);
  }

  /** Insert in time order (binary search: events mostly arrive newest last), then trim. */
  private addEvent(event: BeatEvent): void {
    const known = this.eventsById.get(event.id);
    if (known) {
      // A verdict on a pending event (same id): update it in place. A stale replay
      // of the pending copy never undoes a verdict.
      if (known.pending && !event.pending) {
        const at = this.eventList.indexOf(known);
        if (at >= 0) this.eventList[at] = event;
        this.eventsById.set(event.id, event);
        this.eventCache = null;
      }
      return;
    }
    const list = this.eventList;
    let lo = 0;
    let hi = list.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      const m = list[mid];
      if (m && (m.t_ms < event.t_ms || (m.t_ms === event.t_ms && m.id < event.id))) lo = mid + 1;
      else hi = mid;
    }
    // Older than everything kept in a full list: it would be dropped at once.
    if (lo === 0 && list.length >= this.maxEvents) return;
    list.splice(lo, 0, event);
    this.eventsById.set(event.id, event);
    while (list.length > this.maxEvents) {
      const dropped = list.shift();
      if (dropped) this.eventsById.delete(dropped.id);
    }
    this.eventCache = null;
  }

  ingestPage(page: DecisionPage, into: "window" | "history"): void {
    for (const series of page.series) {
      let track: Track;
      if (into === "window") {
        track = this.trackFor(series.ask_id);
      } else {
        track = new Track(Math.max(series.t_ms.length, 1));
        this.histories.set(series.ask_id, track);
      }
      for (let i = 0; i < series.t_ms.length; i++) {
        track.insert(series.t_ms[i] ?? 0, series.answer[i] ?? null, series.confidence[i] ?? 0, series.carried[i] ?? false, series.state?.[i] === "unknown");
      }
      if (into === "window" && track.lastT !== undefined) this.head = Math.max(this.head, track.lastT);
    }
    this.changed();
  }

  ingestEvents(records: EventRecord[]): void {
    for (const r of records) {
      this.addEvent({ id: r.id, ask_id: r.ask_id, kind: r.kind, to: r.to_state, t_ms: r.start_ms, confirmed: r.confirmed });
    }
    this.changed();
  }

  setStatus(status: StreamStatus, notify = true): void {
    this.status = status;
    // The run socket relays every status of the stream: the next run's is not this run's state
    // (the Watch view sees the other run_id in `status` and loads that run).
    if (this.runId && status.run_id !== this.runId) {
      if (notify) this.changed();
      return;
    }
    this.runState = status.state;
    this.reason = status.reason;
    this.reasonCode = status.reason_code;
    this.detail = status.detail;
    this.raw = status.raw;
    this.notes = status.notes;
    this.followable = status.followable;
    this.limitedBy = status.limited_by ?? null;
    this.healthy = status.healthy ?? null;
    this.head = Math.max(this.head, status.head_ms);
    if (notify) this.changed();
  }

  isWaiting(askId: string): boolean {
    return this.waitingAsks.has(askId);
  }

  setConnection(connection: Connection, retryAt: number | null = null, closeReason: CloseReason | null = null): void {
    if (this.connection === connection && this.retryAt === retryAt && this.closeReason === closeReason) return;
    this.connection = connection;
    this.retryAt = retryAt;
    this.closeReason = closeReason;
    this.changed();
  }

  setHead(headMs: number): void {
    this.head = Math.max(this.head, headMs);
  }

  latest(askId: string): LatestDecision | undefined {
    return this.at(askId, Number.POSITIVE_INFINITY);
  }

  /** The decision in force at media time `tMs` (the last one at or before it). */
  at(askId: string, tMs: number, staleS = DEFAULT_STALE_S): LatestDecision | undefined {
    const track = this.tracks.get(askId);
    if (track?.n) {
      const i = track.indexAtOrBefore(tMs);
      if (i >= 0) return decisionAt(track, i, staleS);
    }
    const history = this.histories.get(askId);
    if (history?.n) {
      const i = history.indexAtOrBefore(tMs);
      if (i >= 0) return decisionAt(history, i, staleS);
    }
    return undefined;
  }

  locAt(askId: string, tMs: number): StoredLoc | undefined {
    const list = this.locs.get(askId);
    if (!list) return undefined;
    for (let i = list.length - 1; i >= 0; i--) {
      const loc = list[i];
      if (loc && loc.t_ms <= tMs) return loc;
    }
    return undefined;
  }

  /** The newest localization with a detector count at or before `tMs`. */
  countAt(askId: string, tMs: number): StoredLoc | undefined {
    const list = this.locs.get(askId);
    if (!list) return undefined;
    for (let i = list.length - 1; i >= 0; i--) {
      const loc = list[i];
      if (loc && loc.t_ms <= tMs && loc.count !== undefined && loc.count !== null) return loc;
    }
    return undefined;
  }

  /** Whether a detector count was ever received for this ask (it has a detector). */
  everCounted(askId: string): boolean {
    return this.countedAsks.has(askId);
  }

  /**
   * The localization to draw at media time `tMs`: the newest one computed on a frame at
   * or before it and at most `maxAgeMs` older. `stale` when it belongs to an earlier frame
   * than the one shown (older than `frameMs`): localization trails the beats by a frame
   * or two, so the boxes may no longer sit on the picture.
   */
  locFor(askId: string, tMs: number, frameMs: number, maxAgeMs: number): { loc: StoredLoc; ageMs: number; stale: boolean } | undefined {
    const loc = this.locAt(askId, tMs);
    if (!loc) return undefined;
    const ageMs = tMs - loc.t_ms;
    if (ageMs > allowedLocAgeMs(loc, maxAgeMs)) return undefined;
    return { loc, ageMs, stale: ageMs >= frameMs };
  }

  /** Events in time order (a new array after every change, the same one otherwise). */
  events(): BeatEvent[] {
    this.eventCache ??= this.eventList.slice();
    return this.eventCache;
  }

  /** Drop everything of an ask (after it was deleted). */
  forget(askId: string): void {
    this.tracks.delete(askId);
    this.histories.delete(askId);
    this.locs.delete(askId);
    this.changed();
  }
}

function decisionAt(track: Track, i: number, staleS = DEFAULT_STALE_S): LatestDecision {
  return {
    noReadingS: track.noReadingS(i, staleS),
    t: track.t[i] ?? 0,
    answer: track.keyAt(i),
    confidence: track.conf[i] ?? 0,
    carried: track.carried[i] === 1,
  };
}
