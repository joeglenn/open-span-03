/*
 * The Watch view's contract with the backend: REST shapes under /api/v1 and the
 * messages on /ws/runs/{id}. AskSpec, Stream, Ask, Run, Event, the beat message
 * (domain Beat) and StreamStatus mirror backend/src/openspan03/{domain/asks.py,
 * domain/models.py, services/stream_runtime.py}; the compile response follows
 * services/ask_compiler.py. What the routes add on top is listed in
 * docs/design/watch-api-contract.md. When the routes ship, these become aliases of the
 * generated schema types.
 */

export type AskKind = "bool" | "choice" | "count" | "window";
export type ContextPolicy = "frame" | "pair" | "strip";

export type AskOption = {
  /** The letter the model answers with, A-Z. */
  label: string;
  /** What gets stored: ^[a-z0-9][a-z0-9_+-]{0,39}$ */
  key: string;
  description: string;
};

/**
 * The yes/no debounce (docs/asks.md). New asks leave `enter_beats` and `exit_beats` out and
 * use `exit_s`; an ask whose stored `exit_s` is null exits by count of readings (`exit_beats`).
 */
export type HysteresisAggregate = {
  type: "hysteresis";
  enter_p: number;
  exit_p: number;
  enter_beats?: number;
  exit_beats?: number;
  /** Seconds of confident "no" before switching off (default 4.5); null: by `exit_beats`. */
  exit_s?: number | null;
  /** Seconds without a usable reading before the state shows `unknown` (default 10); null: never. */
  stale_s?: number | null;
  /** `strict` raises the enter to at least p >= 0.7 on 3 readings in a row. */
  sensitivity?: "responsive" | "strict";
  latch: boolean;
};
export type MajorityAggregate = { type: "majority"; window: number; min_votes: number };
export type MedianAggregate = { type: "median"; window: number };
export type Aggregate = HysteresisAggregate | MajorityAggregate | MedianAggregate;

export type Escalation = { on_transition: boolean; low_confidence_streak: number };
export type AlertRule = { on: string; min_duration_s: number; cooldown_s: number };
/** "Has X happened?": which answer proves it, optionally only after another state. */
export type LatchRule = { on: "yes" | "no"; after?: "yes" | "no" | null };
/** Per-ask localization options (asks with a target); unset fields take the stream's defaults. */
export type Localize = {
  /** For count asks: which count drives the state (server default: the detector). */
  count_source?: "detector" | "vlm" | null;
  detect_hz?: number | null;
  heatmap?: boolean;
};

export type AskSpec = {
  kind: AskKind;
  probe: string;
  options: AskOption[];
  target: string | null;
  cadence_hz: number;
  context: ContextPolicy;
  aggregate: Aggregate;
  abstain_below: number;
  escalate: Escalation;
  alert: AlertRule | null;
  /** Bool asks only, with a hysteresis aggregate that latches. Omitted when unset. */
  latch?: LatchRule | null;
  /** Window asks only: seconds of video each answer covers (default 30, max 600). */
  window_s?: number | null;
  /** Limitations shown to the user. Omitted when empty. */
  notes?: string;
  /** Localization options; omitted when unset. */
  localize?: Localize | null;
};

export type StreamKind = "file" | "rtsp" | "http" | "push" | "demo";

/** domain Stream (the uri stays on the server). */
export type Stream = {
  id: string;
  name: string;
  kind: StreamKind;
  cadence_preset: string;
  retention_days: number | null;
  /** The cooling-off after the setting was shortened: removal starts then (null: none). */
  retention_hold_until?: string | null;
  retention_held_days?: number | null;
  schedule: Record<string, unknown> | null;
  created_at: string;
  /** Cameras: a URL is stored (it is never sent back). */
  has_uri?: boolean;
  /** Image detail setting, and what it means on this install (`high` only with a High detail server). */
  detail?: "standard" | "high";
  detail_in_effect?: "standard" | "high";
  /** Picture size (docs/models.md): the stream's own choice (null: the install default), what a start would use, and why it differs. */
  frame_max_side?: number | null;
  frame_side_in_effect?: number;
  frame_side_notes?: string[];
  /** A page link (docs/webcams.md): how it resolved, the page's title, when it was last looked up. */
  link_kind?: "direct" | "resolved" | null;
  link_title?: string | null;
  link_resolved_at?: string | null;
};

export type RunMode = "live" | "batch";

/** domain Run. */
export type Run = {
  id: string;
  stream_id: string;
  mode: RunMode;
  models: Record<string, string>;
  started_at: string;
  ended_at: string | null;
  stats: Record<string, unknown>;
  /** The stream's kind (null when the stream is gone). GET /runs/{id} and the run lists. */
  source_kind?: StreamKind | null;
  /** Retention removed this run's history up to this media time (and wall time): it starts after it. */
  kept_from_ms?: number | null;
  kept_from?: string | null;
};

/** services.stream_runtime.Lifecycle, plus "idle" for a stream without a run. */
export type RunState = "idle" | "starting" | "running" | "paused" | "degraded" | "stopped" | "failed";

/** GET /streams/{id}/status and `status` messages: services.stream_runtime.StreamStatus. */
export type StreamStatus = {
  stream_id: string;
  run_id: string | null;
  mode: RunMode | null;
  state: RunState;
  /** Shown to the user; set for paused, degraded, failed ("fast endpoint down", ...). */
  reason: string | null;
  /** `reason` as a stable code (`unreachable`, `auth_failed`, `fast_endpoint_down`, ...); null while running. */
  reason_code: string | null;
  /** One sentence for people. */
  detail: string | null;
  /** The scrubbed underlying error text, for a Details disclosure. */
  raw: string | null;
  /** Facts beside the cause (an endpoint that is not configured or down). */
  notes: { code: string; text: string }[];
  /** The stream's kind. */
  source_kind: StreamKind | null;
  /** True for a live run that has not ended: there is a live head to follow. */
  followable: boolean;
  /** What holds the reading rate down: only `model` is an overload (docs/api.md, capacity). Older servers: absent. */
  limited_by?: "source" | "cadence" | "model" | "scene" | "none";
  /** Frames per second the source delivers, and readings per second carried over on a still picture (measured). */
  source_hz?: number;
  carried_hz?: number;
  /** `true` when running, or degraded only for an optional service that was never set up: decides alarm versus note. */
  healthy?: boolean;
  /** The stream's `detail` setting, and `high` only while the beats really go to the High detail server. */
  image_detail?: "standard" | "high";
  image_detail_in_effect?: "standard" | "high";
  /** The picture size this run uses (the camera's own when smaller), and why it differs from the setting. null before a run. */
  frame_side_in_effect?: number | null;
  frame_side_notes?: string[];
  stats: Record<string, unknown>;
  /** Answers per second the asks want. */
  demand_hz: number;
  /** Beats evaluated per second (measured). */
  effective_hz: number;
  /** Answers per second from the model (measured). */
  answers_hz: number;
  /** The fast endpoint's measured answers per second, all streams. */
  capacity_hz: number | null;
  dropped_rows: number;
  /** Assumed addition: media time of the newest beat, where the socket resumes. */
  head_ms: number;
  /** Retention removed the run's history up to this media time (and wall time): it starts after it. Only from GET /streams/{id}/status. */
  kept_from_ms?: number | null;
  kept_from?: string | null;
};

export type Ask = {
  id: string;
  stream_id: string;
  question: string;
  spec: AskSpec | null;
  enabled: boolean;
  position: number;
  created_at: string;
  /** Soft-removed: switched off, hidden, its readings and events kept (PATCH `archived`). */
  archived?: boolean;
  archived_at?: string | null;
};

export type AskCreate = { question: string; spec: AskSpec; enabled?: boolean };
export type AskPatch = Partial<Pick<Ask, "question" | "spec" | "enabled" | "position" | "archived">>;

/** POST /asks/compile */
export type CompileRequest = { question: string; stream_id?: string };
/** services.ask_compiler.CompileResult plus domain.ask_rules.preview_line(spec). */
export type CompileResult = {
  spec: AskSpec;
  /** "deep" when the deep model refined it, "heuristic" from the wording alone. */
  source: "heuristic" | "deep";
  warnings: string[];
  /** "Yes/No · checks 2x/s · locates 'person'" */
  preview: string;
};

export type Upload = {
  id: string;
  filename: string;
  size: number;
  content_type: string;
  /** Whether a browser can play the file (from `video_codec`); false for MPEG-4 part 2. Analysis works either way. */
  browser_playable?: boolean | null;
  video_codec?: string | null;
};
export type StreamCreate = { name: string; kind: StreamKind; upload_id?: string; uri?: string; detail?: "standard" | "high"; frame_max_side?: number | null };
export type StreamPatch = { name?: string; detail?: "standard" | "high"; frame_max_side?: number | null; retention_days?: number | null };

// --- /ws/runs/{id} ------------------------------------------------------------------

export type AskBeat = {
  ask_id: string;
  /** Option key; null when the beat abstained (or a window ask is still waiting). */
  answer: string | null;
  confidence: number;
  /** Aggregated state: "on"/"off"/"unknown" for bool asks, an option key otherwise,
   * "waiting" while a window ask's window is not full yet. */
  state: string | null;
  carried: boolean;
  probs: Record<string, number>;
};

export const WAITING_STATE = "waiting";

/** x0, y0, x1, y1 as fractions of the frame. */
export type Box = [number, number, number, number];

/** One tracked instance: `id` stays the same for the same object across beats (per run and ask). */
export type TrackBox = { id: number; box: Box; score: number };

/**
 * Where an ask's target is (beat `loc` items, docs/perception.md). The generated schema
 * marks `count`, `source` and `t_ms` as required, but servers leave unset fields out
 * (and older ones never send them), so every field after `grid` is optional here.
 */
export type BeatLocalization = {
  ask_id: string;
  w: number;
  h: number;
  /** base64 of zlib-compressed uint8, row-major w x h; a 1 x 1 zero grid means no heatmap. */
  grid: string;
  /** The boxes to draw: the tracked instances with a detector, heatmap components without. */
  boxes?: Box[] | null;
  /** The same instances as `boxes`, with their track ids (detector only). */
  tracks?: TrackBox[] | null;
  /** The detector's instance count (count asks with a detector). */
  count?: number | null;
  /** Where the boxes came from. */
  source?: "detector" | "heatmap" | null;
  /** The frame the result was computed on; it can trail the beat by a frame or two. */
  t_ms?: number | null;
};

export type EventKind = "state_change" | "alert";

export type BeatEvent = {
  id: string;
  ask_id: string | null;
  kind: EventKind;
  to: string | null;
  t_ms: number;
  /** Live: the deep model is still checking it; the verdict comes later with the same id. */
  pending?: boolean;
  /** The deep model's verdict: true confirmed, false taken back, null not checked. */
  confirmed?: boolean | null;
};

export type BeatMessage = {
  type: "beat";
  t_ms: number;
  effective_hz: number;
  asks: AskBeat[];
  loc: BeatLocalization[];
  events: BeatEvent[];
};

/** Assumed: the stream status, on connect and whenever it changes, on the same socket. */
export type StatusMessage = { type: "status" } & StreamStatus;

export type RunMessage = BeatMessage | StatusMessage;

// --- Timeline REST ------------------------------------------------------------------

/** Columnar decisions of one ask; `step_ms` > 0 when downsampled. */
export type DecisionSeries = {
  ask_id: string;
  t_ms: number[];
  answer: (string | null)[];
  confidence: number[];
  carried: boolean[];
  /** The aggregated state per point (`on`, `off`, `unknown` for bool asks); older servers omit it. */
  state?: (string | null)[];
};

/** GET /runs/{id}/decisions?from_ms&to_ms&max_points */
export type DecisionPage = {
  run_id: string;
  from_ms: number;
  to_ms: number;
  step_ms: number;
  series: DecisionSeries[];
};

/** GET /runs/{id}/events?from_ms&to_ms (the backend Event record). */
export type EventRecord = {
  id: string;
  run_id: string;
  ask_id: string | null;
  kind: EventKind;
  from_state: string | null;
  to_state: string | null;
  start_ms: number;
  end_ms: number | null;
  confirmed: boolean | null;
  frame_id: string | null;
  acknowledged: boolean;
};
