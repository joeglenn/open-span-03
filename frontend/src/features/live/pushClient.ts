/*
 * Browser capture into a `push` stream: frames from the webcam or a shared screen are
 * drawn on a canvas, encoded as JPEG and sent over `/ws/push/{stream}` at the analysis
 * rate (5 fps), within the limits the server announces in `ready` (docs/api.md,
 * docs/sources.md). Acks and rejections are counted; close codes that a retry cannot
 * help stop it with a reason, anything else reconnects like the run socket.
 */
import { backoffDelay } from "@/features/watch/store/liveClient";

import { browserSocket, socketUrl, type SocketFactory, type SocketLike } from "./previewClient";

export type PushLimits = {
  max_bytes: number;
  max_fps: number;
  burst: number;
  max_width: number;
  max_height: number;
  idle_timeout_s: number;
};

/** Why sending stopped for good (until the user starts again). */
export type PushCloseReason =
  | "session"
  | "forbidden"
  | "not_found"
  | "not_push"
  | "second_producer"
  | "idle"
  | "ended";

export const PUSH_TERMINAL_CLOSE: Readonly<Record<number, PushCloseReason>> = {
  4400: "not_push",
  4401: "session",
  4403: "forbidden",
  4404: "not_found",
  4408: "idle",
  4409: "second_producer",
};

export type RejectReason =
  | "not_watching"
  | "closed"
  | "too_large"
  | "too_fast"
  | "not_jpeg"
  | "bad_dimensions"
  | "superseded"
  | "not_binary";

export type PushState = {
  connection: "connecting" | "open" | "reconnecting" | "closed";
  closeReason: PushCloseReason | null;
  retryAt: number | null;
  /** The stream is started: frames are analysed (else they are refused `not_watching`). */
  watching: boolean;
  limits: PushLimits | null;
  sent: number;
  acked: number;
  rejected: number;
  /** `reason` is a RejectReason, or a newer one this client does not know. */
  lastRejection: { reason: string; detail: string | null } | null;
  /** The stream's state from its `status` messages. */
  streamState: string | null;
  streamReason: string | null;
};

/** Grabs the current picture as a JPEG within the size limits; null when there is none yet. */
export type FrameGrabber = (limits: { maxWidth: number; maxHeight: number; maxBytes: number }) => Promise<Blob | null>;

/** Frames per second sent while analysing: the analysis rate. */
export const PUSH_FPS = 5;
/** While the stream is not started, one frame this often keeps the socket alive (4408 after 60 s idle). */
export const NOT_WATCHING_PROBE_MS = 5_000;
/** Frames sent without a verdict yet; above this a tick is skipped (the server is behind). */
export const MAX_IN_FLIGHT = 2;
/** The long side of a sent frame; the server analyses at 448 px. */
export const CAPTURE_LONG_SIDE = 640;

type Options = {
  streamId: string;
  grab: FrameGrabber;
  socket?: SocketFactory;
  random?: () => number;
  now?: () => number;
};

const STREAMING_STATES = new Set(["starting", "running", "degraded", "paused"]);

export class PushClient {
  private readonly opts: Options;
  private readonly socketFactory: SocketFactory;
  private readonly now: () => number;
  private socket: SocketLike | null = null;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private tickTimer: ReturnType<typeof setInterval> | null = null;
  private attempt = 0;
  private stopped = true;
  private grabbing = false;
  private lastSentAt = 0;
  private sentOnSocket = 0;
  private verdictsOnSocket = 0;
  private fps = PUSH_FPS;
  private state: PushState = {
    connection: "connecting",
    closeReason: null,
    retryAt: null,
    watching: false,
    limits: null,
    sent: 0,
    acked: 0,
    rejected: 0,
    lastRejection: null,
    streamState: null,
    streamReason: null,
  };
  private readonly listeners = new Set<() => void>();

  constructor(options: Options) {
    this.opts = options;
    this.socketFactory = options.socket ?? browserSocket;
    this.now = options.now ?? Date.now;
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getSnapshot = (): PushState => this.state;

  start(): void {
    this.stopped = false;
    this.attempt = 0;
    this.connect();
  }

  /** Stop sending and close the socket (`reason` "ended": the capture ended). */
  stop(reason: PushCloseReason | null = null): void {
    this.stopped = true;
    this.clearTimers();
    const socket = this.socket;
    this.socket = null;
    if (socket) {
      socket.onclose = null;
      socket.onmessage = null;
      socket.close(1000);
    }
    this.set({ connection: "closed", closeReason: reason, retryAt: null });
  }

  /** Connect again now (after a close that stopped it, or instead of waiting). */
  retryNow(): void {
    if (this.socket) return;
    this.stopped = false;
    this.clearTimers();
    this.connect();
  }

  private clearTimers(): void {
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    if (this.tickTimer) clearInterval(this.tickTimer);
    this.reconnectTimer = null;
    this.tickTimer = null;
  }

  private set(patch: Partial<PushState>): void {
    this.state = { ...this.state, ...patch };
    this.listeners.forEach((listener) => {
      listener();
    });
  }

  private connect(): void {
    if (this.stopped) return;
    this.set({ connection: this.attempt === 0 ? "connecting" : "reconnecting", closeReason: null, retryAt: null });
    const socket = this.socketFactory(socketUrl(`/ws/push/${encodeURIComponent(this.opts.streamId)}`));
    this.socket = socket;
    this.sentOnSocket = 0;
    this.verdictsOnSocket = 0;
    socket.onopen = () => {
      this.set({ connection: "open" });
    };
    socket.onmessage = (event: MessageEvent) => {
      if (typeof event.data !== "string") return;
      let message: Record<string, unknown>;
      try {
        message = JSON.parse(event.data) as Record<string, unknown>;
      } catch {
        return;
      }
      this.onMessage(message);
    };
    socket.onclose = (event: CloseEvent) => {
      this.socket = null;
      if (this.tickTimer) clearInterval(this.tickTimer);
      this.tickTimer = null;
      if (this.stopped) return;
      const terminal = PUSH_TERMINAL_CLOSE[event.code];
      if (terminal) {
        this.stopped = true;
        this.set({ connection: "closed", closeReason: terminal, watching: false });
        return;
      }
      const delay = backoffDelay(this.attempt, this.opts.random);
      this.attempt += 1;
      this.set({ connection: "reconnecting", retryAt: this.now() + delay });
      this.reconnectTimer = setTimeout(() => {
        this.reconnectTimer = null;
        this.connect();
      }, delay);
    };
    socket.onerror = () => undefined;
  }

  private onMessage(message: Record<string, unknown>): void {
    switch (message.type) {
      case "ready": {
        const limits = message.limits as PushLimits;
        this.attempt = 0;
        this.fps = Math.max(1, Math.min(PUSH_FPS, limits.max_fps || PUSH_FPS));
        this.set({ limits, watching: message.watching === true });
        if (this.tickTimer) clearInterval(this.tickTimer);
        this.tickTimer = setInterval(() => {
          void this.tick();
        }, Math.round(1000 / this.fps));
        void this.tick();
        break;
      }
      case "ack":
        this.verdictsOnSocket += 1;
        this.set({ acked: this.state.acked + 1, watching: true });
        break;
      case "rejected": {
        if (message.seq !== null) this.verdictsOnSocket += 1;
        const reason = String(message.reason);
        const detail = typeof message.detail === "string" ? message.detail : null;
        this.set({
          rejected: this.state.rejected + 1,
          lastRejection: { reason, detail },
          ...(reason === "not_watching" || reason === "closed" ? { watching: false } : {}),
        });
        break;
      }
      case "status": {
        const state = typeof message.state === "string" ? message.state : null;
        this.set({
          streamState: state,
          streamReason: typeof message.reason === "string" ? message.reason : null,
          watching: state ? STREAMING_STATES.has(state) : this.state.watching,
        });
        break;
      }
      default:
        break;
    }
  }

  /** One frame, if the socket is ready, nothing is being grabbed and the server keeps up. */
  async tick(): Promise<void> {
    const socket = this.socket;
    const limits = this.state.limits;
    if (!socket || !limits || this.state.connection !== "open" || this.grabbing) return;
    if (this.sentOnSocket - this.verdictsOnSocket >= MAX_IN_FLIGHT) return;
    if (socket.bufferedAmount > limits.max_bytes) return;
    if (!this.state.watching && this.now() - this.lastSentAt < NOT_WATCHING_PROBE_MS) return;
    this.grabbing = true;
    try {
      const blob = await this.opts.grab({
        maxWidth: Math.min(limits.max_width, CAPTURE_LONG_SIDE),
        maxHeight: Math.min(limits.max_height, CAPTURE_LONG_SIDE),
        maxBytes: limits.max_bytes,
      });
      if (!blob || this.socket !== socket || this.stopped) return;
      socket.send(blob);
      this.sentOnSocket += 1;
      this.lastSentAt = this.now();
      this.set({ sent: this.state.sent + 1 });
    } finally {
      this.grabbing = false;
    }
  }
}

/** Fits w x h inside maxW x maxH (never scaled up). */
export function fitWithin(w: number, h: number, maxW: number, maxH: number): { w: number; h: number } {
  if (w <= 0 || h <= 0) return { w: 0, h: 0 };
  const scale = Math.min(1, maxW / w, maxH / h);
  return { w: Math.max(1, Math.round(w * scale)), h: Math.max(1, Math.round(h * scale)) };
}

const QUALITIES = [0.8, 0.65, 0.5, 0.35];

/** A FrameGrabber that draws the playing `video` on a canvas and encodes it as JPEG. */
export function canvasGrabber(video: HTMLVideoElement): FrameGrabber {
  const canvas = document.createElement("canvas");
  return async ({ maxWidth, maxHeight, maxBytes }) => {
    if (video.readyState < 2 || !video.videoWidth || !video.videoHeight) return null;
    const { w, h } = fitWithin(video.videoWidth, video.videoHeight, maxWidth, maxHeight);
    if (w < 16 || h < 16) return null;
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext("2d");
    if (!ctx) return null;
    ctx.drawImage(video, 0, 0, w, h);
    for (const quality of QUALITIES) {
      const blob = await new Promise<Blob | null>((resolve) => {
        canvas.toBlob(resolve, "image/jpeg", quality);
      });
      if (blob && blob.size <= maxBytes) return blob;
    }
    return null;
  };
}
