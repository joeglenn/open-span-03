import type {
  Ask,
  AskCreate,
  AskPatch,
  CompileRequest,
  CompileResult,
  DecisionPage,
  EventRecord,
  RunMessage,
  Stream,
  StreamCreate,
  StreamPatch,
  StreamStatus,
  Run,
  Upload,
} from "./types";

export type DecisionQuery = { from_ms: number; to_ms: number; max_points?: number };

export type RunSocketHandlers = {
  onOpen: () => void;
  onMessage: (message: RunMessage) => void;
  /** `code` 4401 means the session ended; anything else is retried. */
  onClose: (code: number) => void;
};

export type RunSocket = { close: () => void };

/**
 * Everything the Watch view and the Library need from the backend. One mock
 * (`mock/mockWatchApi.ts`) and one HTTP implementation (`httpWatchApi.ts`) exist;
 * `index.ts` picks one, so swapping in the real API is a one-line change.
 */
export type WatchApi = {
  listStreams: (signal?: AbortSignal) => Promise<Stream[]>;
  getStream: (streamId: string, signal?: AbortSignal) => Promise<Stream>;
  createStream: (body: StreamCreate) => Promise<Stream>;
  /** PATCH /streams/{id}: `detail` applies to a running stream within a few beats, without a restart. */
  updateStream: (streamId: string, patch: StreamPatch) => Promise<Stream>;
  deleteStream: (streamId: string) => Promise<void>;
  upload: (file: File) => Promise<Upload>;
  /** DELETE /uploads/{id}: an upload no stream uses (the one left behind when creating the stream failed). */
  discardUpload: (uploadId: string) => Promise<void>;
  listRuns: (streamId: string, signal?: AbortSignal) => Promise<Run[]>;
  /** One run (GET /runs/{id}): an earlier run takes its own mode, kind and retention mark from here. */
  getRun: (runId: string, signal?: AbortSignal) => Promise<Run>;
  getStatus: (streamId: string, signal?: AbortSignal) => Promise<StreamStatus>;
  /** POST /streams/{id}/start: a new run (cameras and push streams run live). */
  startStream: (streamId: string) => Promise<StreamStatus>;
  /** POST /streams/{id}/stop */
  stopStream: (streamId: string) => Promise<StreamStatus>;

  /** Archived asks are left out unless `includeArchived`. */
  listAsks: (streamId: string, signal?: AbortSignal, includeArchived?: boolean) => Promise<Ask[]>;
  createAsk: (streamId: string, body: AskCreate) => Promise<Ask>;
  updateAsk: (streamId: string, askId: string, patch: AskPatch) => Promise<Ask>;
  deleteAsk: (streamId: string, askId: string) => Promise<void>;
  compileAsk: (body: CompileRequest, signal?: AbortSignal) => Promise<CompileResult>;

  getDecisions: (runId: string, query: DecisionQuery, signal?: AbortSignal) => Promise<DecisionPage>;
  /** Media time of a run's newest stored beat (opening an earlier run at a moment). */
  runHead: (runId: string, signal?: AbortSignal) => Promise<number>;
  getEvents: (runId: string, query: DecisionQuery, signal?: AbortSignal) => Promise<EventRecord[]>;
  /** Playable media of a file stream (GET /streams/{id}/media), null otherwise. */
  mediaUrl: (streamId: string) => string | null;
  /** URL of the kept frame nearest to `tMs` (thumbnails, image-sequence playback). */
  frameUrl: (runId: string, tMs: number) => string;

  /** One WebSocket to /ws/runs/{id}; beats newer than `sinceMs` are sent first. */
  connectRun: (runId: string, sinceMs: number | null, handlers: RunSocketHandlers) => RunSocket;
};
