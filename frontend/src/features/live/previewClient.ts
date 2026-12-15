/*
 * The live stage's picture: `/ws/preview/{run}` sends each beat's analysis frame as one
 * binary message (docs/api.md): "OSPF", t_ms (u64 BE), wall_ms (u64 BE), then the JPEG.
 * Reconnects like the run socket (same backoff, same close codes that stop it).
 */
import { DEFAULT_BACKOFF_MS, MAX_RETRY_MS, TERMINAL_CLOSE } from "@/features/watch/store/liveClient";
import type { CloseReason } from "@/features/watch/store/liveStore";

export const PREVIEW_HEADER_BYTES = 20;
const MAGIC = [0x4f, 0x53, 0x50, 0x46]; // "OSPF"

export type RawPreviewFrame = { tMs: number; wallMs: number; jpeg: Blob };

/** One preview message, or null when it is not one (wrong magic, too short). */
export function parsePreviewFrame(buffer: ArrayBuffer): RawPreviewFrame | null {
  if (buffer.byteLength <= PREVIEW_HEADER_BYTES) return null;
  const bytes = new Uint8Array(buffer, 0, 4);
  if (MAGIC.some((b, i) => bytes[i] !== b)) return null;
  const view = new DataView(buffer);
  const tMs = Number(view.getBigUint64(4));
  const wallMs = Number(view.getBigUint64(12));
  return { tMs, wallMs, jpeg: new Blob([buffer.slice(PREVIEW_HEADER_BYTES)], { type: "image/jpeg" }) };
}

/** The part of WebSocket the clients use (tests pass a fake). */
export type SocketLike = {
  binaryType: BinaryType;
  readonly readyState: number;
  readonly bufferedAmount: number;
  onopen: ((event: Event) => void) | null;
  onmessage: ((event: MessageEvent) => void) | null;
  onclose: ((event: CloseEvent) => void) | null;
  onerror: ((event: Event) => void) | null;
  send: (data: Blob | ArrayBuffer | string) => void;
  close: (code?: number, reason?: string) => void;
};
export type SocketFactory = (url: string) => SocketLike;

export const browserSocket: SocketFactory = (url) => new WebSocket(url);

/** ws(s)://<this origin><path> */
export function socketUrl(path: string): string {
  return `${window.location.origin.replace(/^http/, "ws")}${path}`;
}

/** Wait before reconnect attempt `attempt` (0-based): the backoff step x 0.5-1.5, capped. */
export function backoffDelay(attempt: number, random: () => number = Math.random, steps = DEFAULT_BACKOFF_MS): number {
  const base = steps[Math.min(attempt, steps.length - 1)] ?? 1_000;
  return Math.min(MAX_RETRY_MS, Math.round(base * (0.5 + random())));
}

export type DecodedFrame<I> = { image: I; width: number; height: number };
export type Decoder<I> = (jpeg: Blob) => Promise<DecodedFrame<I>>;

export const bitmapDecoder: Decoder<ImageBitmap> = async (jpeg) => {
  const image = await createImageBitmap(jpeg);
  return { image, width: image.width, height: image.height };
};

export type PreviewConnection = "connecting" | "open" | "reconnecting" | "closed";

export type PreviewState<I> = {
  connection: PreviewConnection;
  closeReason: CloseReason | null;
  /** Wall-clock ms of the next reconnect attempt. */
  retryAt: number | null;
  frame: (DecodedFrame<I> & { tMs: number; wallMs: number; receivedAt: number }) | null;
  /** Frames shown since the socket opened (a slow client sees fewer, never old ones). */
  frames: number;
};

type Options<I> = {
  runId: string;
  onChange?: (state: PreviewState<I>) => void;
  decode: Decoder<I>;
  socket?: SocketFactory;
  random?: () => number;
  /** Called with a frame that is no longer shown (ImageBitmap.close). */
  release?: (image: I) => void;
};

/**
 * Follows one run's preview socket. Frames are decoded one at a time; while one decodes
 * only the newest waiting message is kept (latest wins), so the stage never lags behind.
 */
export class PreviewClient<I = ImageBitmap> {
  private readonly opts: Options<I>;
  private readonly socketFactory: SocketFactory;
  private socket: SocketLike | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private attempt = 0;
  private stopped = true;
  private decoding = false;
  private waiting: RawPreviewFrame | null = null;
  private state: PreviewState<I> = { connection: "connecting", closeReason: null, retryAt: null, frame: null, frames: 0 };

  constructor(options: Options<I>) {
    this.opts = options;
    this.socketFactory = options.socket ?? browserSocket;
  }

  get current(): PreviewState<I> {
    return this.state;
  }

  private readonly listeners = new Set<() => void>();

  /** For useSyncExternalStore. */
  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getSnapshot = (): PreviewState<I> => this.state;

  start(): void {
    this.stopped = false;
    this.attempt = 0;
    this.connect();
  }

  stop(): void {
    this.stopped = true;
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    this.closeSocket();
    this.waiting = null;
  }

  /** Reconnect now (the user asked, or after a close that stopped it). */
  retryNow(): void {
    if (this.stopped || this.socket) return;
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    this.connect();
  }

  /** Read after an await: stop() may have run meanwhile. */
  private isStopped(): boolean {
    return this.stopped;
  }

  private set(patch: Partial<PreviewState<I>>): void {
    this.state = { ...this.state, ...patch };
    this.opts.onChange?.(this.state);
    this.listeners.forEach((listener) => {
      listener();
    });
  }

  private closeSocket(): void {
    const socket = this.socket;
    this.socket = null;
    if (!socket) return;
    socket.onclose = null;
    socket.onmessage = null;
    socket.close();
  }

  private connect(): void {
    if (this.stopped) return;
    this.set({ connection: this.attempt === 0 ? "connecting" : "reconnecting", closeReason: null, retryAt: null });
    const socket = this.socketFactory(socketUrl(`/ws/preview/${encodeURIComponent(this.opts.runId)}`));
    socket.binaryType = "arraybuffer";
    this.socket = socket;
    let delivered = false;
    socket.onopen = () => {
      this.set({ connection: "open" });
    };
    socket.onmessage = (event: MessageEvent) => {
      if (!(event.data instanceof ArrayBuffer)) return;
      const raw = parsePreviewFrame(event.data);
      if (!raw) return;
      if (!delivered) {
        delivered = true;
        this.attempt = 0;
      }
      this.waiting = raw;
      void this.drain();
    };
    socket.onclose = (event: CloseEvent) => {
      this.socket = null;
      if (this.stopped) return;
      const terminal = TERMINAL_CLOSE[event.code];
      if (terminal) {
        this.set({ connection: "closed", closeReason: terminal });
        return;
      }
      const delay = backoffDelay(this.attempt, this.opts.random);
      this.attempt += 1;
      this.set({ connection: "reconnecting", retryAt: Date.now() + delay });
      this.timer = setTimeout(() => {
        this.timer = null;
        this.connect();
      }, delay);
    };
    socket.onerror = () => undefined;
  }

  private async drain(): Promise<void> {
    if (this.decoding) return;
    this.decoding = true;
    try {
      while (this.waiting && !this.stopped) {
        const raw = this.waiting;
        this.waiting = null;
        let decoded: DecodedFrame<I>;
        try {
          decoded = await this.opts.decode(raw.jpeg);
        } catch {
          continue; // A frame that does not decode is skipped; the next one comes in 200 ms.
        }
        if (this.isStopped()) {
          this.opts.release?.(decoded.image);
          return;
        }
        const previous = this.state.frame;
        this.set({ frame: { ...decoded, tMs: raw.tMs, wallMs: raw.wallMs, receivedAt: Date.now() }, frames: this.state.frames + 1 });
        if (previous) this.opts.release?.(previous.image);
      }
    } finally {
      this.decoding = false;
    }
  }
}
