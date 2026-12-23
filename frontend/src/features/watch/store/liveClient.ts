import type { RunSocket, WatchApi } from "../api/WatchApi";
import type { StreamStatus } from "../api/types";

import type { CloseReason, LiveStore } from "./liveStore";

/** Retry delays after a dropped socket, before jitter; the last one repeats. */
export const DEFAULT_BACKOFF_MS = [500, 1_000, 2_000, 5_000, 10_000];
/** No retry waits longer than this, jitter included. */
export const MAX_RETRY_MS = 15_000;
/** How much recent data is fetched over REST before the socket opens. */
export const DEFAULT_WINDOW_MS = 10 * 60_000;

/** Wait before reconnect attempt `attempt` (0-based): the backoff step x 0.5-1.5, capped. */
export function backoffDelay(attempt: number, random: () => number = Math.random, steps = DEFAULT_BACKOFF_MS): number {
  const base = steps[Math.min(attempt, steps.length - 1)] ?? 1_000;
  return Math.min(MAX_RETRY_MS, Math.round(base * (0.5 + random())));
}

/**
 * Close codes the server sends when a retry cannot help (docs/api.md): a bad query,
 * the session ended, a foreign origin, a run that does not exist. The client stops and
 * says why instead of reconnecting.
 */
export const TERMINAL_CLOSE: Readonly<Record<number, CloseReason>> = {
  4400: "bad_request",
  4401: "session",
  4403: "forbidden",
  4404: "not_found",
};

type Options = {
  api: WatchApi;
  runId: string;
  store: LiveStore;
  /** Media time of the newest beat when the view opened (from the status call). */
  headMs: number;
  windowMs?: number;
  backoffMs?: number[];
  /** 0..1, for the jitter; tests pass a constant. */
  random?: () => number;
  /**
   * An earlier, finished run opened at a moment: load it over REST and do not follow its
   * socket (whose status messages are the stream's, i.e. the newer run's). The store
   * takes this status instead.
   */
  historic?: StreamStatus | null;
};

/**
 * Keeps one run's LiveStore fed: loads the recent window over REST, then follows
 * /ws/runs/{id}, reconnecting with capped, jittered backoff and resuming from the last
 * t_ms it has. The backoff only starts over once a socket has delivered a message: a
 * server that accepts and then closes at once (unknown run, restart) does not reset it.
 */
export class LiveRunClient {
  private readonly api: WatchApi;
  private readonly runId: string;
  private readonly store: LiveStore;
  private readonly headMs: number;
  private readonly windowMs: number;
  private readonly backoffMs: number[];
  private readonly random: () => number;
  private readonly historic: StreamStatus | null;
  private socket: RunSocket | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private attempt = 0;
  private stopped = false;
  private generation = 0;
  private abort = new AbortController();

  constructor(options: Options) {
    this.api = options.api;
    this.runId = options.runId;
    this.store = options.store;
    this.headMs = options.headMs;
    this.windowMs = options.windowMs ?? DEFAULT_WINDOW_MS;
    this.backoffMs = options.backoffMs ?? DEFAULT_BACKOFF_MS;
    this.random = options.random ?? Math.random;
    this.historic = options.historic ?? null;
  }

  /** Load the window, then follow the socket. Can be called again after stop(). */
  async start(): Promise<void> {
    const generation = ++this.generation;
    this.stopped = false;
    this.attempt = 0;
    this.abort = new AbortController();
    this.store.setHead(this.headMs);
    const from = Math.max(0, this.headMs - this.windowMs);
    const signal = this.abort.signal;
    try {
      const [page, events] = await Promise.all([
        this.api.getDecisions(this.runId, { from_ms: from, to_ms: this.headMs }, signal),
        this.api.getEvents(this.runId, { from_ms: 0, to_ms: this.headMs }, signal),
      ]);
      if (!this.isCurrent(generation)) return;
      this.store.ingestPage(page, "window");
      this.store.ingestEvents(events);
    } catch (error) {
      if (!this.isCurrent(generation)) return;
      throw error;
    }
    if (this.historic) {
      this.store.setStatus(this.historic);
      return;
    }
    this.connect();
  }

  private isCurrent(generation: number): boolean {
    return !this.stopped && generation === this.generation;
  }

  /** Coarse decisions for the part of the run before the in-memory window. */
  async loadHistory(fromMs: number, toMs: number, maxPoints: number, signal?: AbortSignal): Promise<void> {
    const page = await this.api.getDecisions(this.runId, { from_ms: fromMs, to_ms: toMs, max_points: maxPoints }, signal);
    if (!this.stopped) this.store.ingestPage(page, "history");
  }

  private connect(): void {
    if (this.stopped) return;
    this.timer = null;
    this.store.setConnection(this.attempt === 0 ? "connecting" : "reconnecting");
    const since = this.store.head > 0 ? this.store.head : null;
    let delivered = false;
    this.socket = this.api.connectRun(this.runId, since, {
      onOpen: () => {
        this.store.setConnection("open");
      },
      onMessage: (message) => {
        if (!delivered) {
          // The server is really serving this run: the next drop starts the backoff over.
          delivered = true;
          this.attempt = 0;
        }
        this.store.ingest(message);
      },
      onClose: (code) => {
        this.socket = null;
        if (this.stopped) return;
        const terminal = TERMINAL_CLOSE[code];
        if (terminal) {
          this.store.setConnection("closed", null, terminal);
          return;
        }
        this.scheduleReconnect();
      },
    });
  }

  /** The wait before reconnect attempt `attempt` (0-based): backoff step x 0.5-1.5, capped. */
  delayFor(attempt: number): number {
    return backoffDelay(attempt, this.random, this.backoffMs);
  }

  private scheduleReconnect(): void {
    const delay = this.delayFor(this.attempt);
    this.attempt += 1;
    this.store.setConnection("reconnecting", Date.now() + delay);
    this.timer = setTimeout(() => {
      this.connect();
    }, delay);
  }

  /** Reconnect now instead of waiting (the user asked; also after a terminal close). */
  retryNow(): void {
    if (this.stopped || this.socket) return;
    if (this.timer) clearTimeout(this.timer);
    this.connect();
  }

  stop(): void {
    this.stopped = true;
    this.abort.abort();
    if (this.timer) clearTimeout(this.timer);
    this.socket?.close();
    this.socket = null;
  }
}
