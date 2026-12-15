/*
 * Sample API data for the Phase 4-5 pages, shared by the stories and the component
 * tests. Shapes follow the generated schema; values describe a small site.
 */
import type { Delivery, FeedEvent, MemoryHit, Monitor, Token, Webhook } from "@/lib/api/types";

const CADENCE_NOTE = "The preset is stored but the engine does not apply it: each ask runs at its own cadence_hz.";

const NOW = Date.parse("2026-12-09T14:00:00Z");
const iso = (agoS: number) => new Date(NOW - agoS * 1000).toISOString();

export const SAMPLE_STREAMS = [
  { id: "s-yard", name: "Yard camera", kind: "rtsp", cadence_preset: "balanced", retention_days: 30, schedule: null, created_at: iso(86_400), has_uri: true },
  { id: "s-gate", name: "Gate", kind: "http", cadence_preset: "balanced", retention_days: null, schedule: null, created_at: iso(80_000), has_uri: true },
  {
    id: "s-dock",
    name: "Loading dock clip",
    kind: "file",
    cadence_preset: "balanced",
    retention_days: null,
    schedule: null,
    created_at: iso(3_600),
    has_uri: false,
    upload: { id: "u-dock", filename: "dock.mp4", size: 7_172_000, content_type: "video/mp4", stream_id: "s-dock", format_name: "mov,mp4", video_codec: "h264", width: 1280, height: 720, duration_ms: 95_000, created_at: iso(3_600) },
  },
] as const;

function health(state: string, extra: Partial<Monitor["health"]> = {}): Monitor["health"] {
  return {
    state,
    reason: null,
    detail: null,
    raw: null,
    notes: [],
    in_schedule: true,
    next_change: null,
    run_id: "r-1",
    last_frame_age_s: null,
    reconnects: 0,
    source_outages: 0,
    restarts: 1,
    retry_in_s: null,
    effective_hz: 0,
    demand_hz: 0,
    ...extra,
  };
}

export const SAMPLE_MONITORS: Monitor[] = [
  {
    stream_id: "s-yard",
    name: "Yard camera",
    kind: "rtsp",
    enabled: true,
    schedule: { mode: "always", timezone: "Europe/Berlin", windows: [] },
    cadence_preset: "balanced",
    cadence_preset_applied: false,
    cadence_preset_note: CADENCE_NOTE,
    retention_days: 30,
    health: health("running", { last_frame_age_s: 0.4, effective_hz: 2, demand_hz: 2 }),
  },
  {
    stream_id: "s-gate",
    name: "Gate",
    kind: "http",
    enabled: true,
    schedule: {
      mode: "windows",
      timezone: "Europe/Berlin",
      windows: [{ days: ["mon", "tue", "wed", "thu", "fri"], start: "07:00", end: "19:00" }],
    },
    cadence_preset: "balanced",
    cadence_preset_applied: false,
    cadence_preset_note: CADENCE_NOTE,
    retention_days: null,
    health: health("degraded", {
      reason: "unreachable",
      detail: "The camera cannot be reached.",
      raw: "[tcp @ 0x55] Connection to tcp://gate.example:554 failed: Connection refused",
      last_frame_age_s: 42,
      source_outages: 2,
      reconnects: 3,
      effective_hz: 0,
      demand_hz: 1,
    }),
  },
  {
    stream_id: "s-shed",
    name: "Shed",
    kind: "rtsp",
    enabled: true,
    schedule: { mode: "always", timezone: "UTC", windows: [] },
    cadence_preset: "eco",
    cadence_preset_applied: false,
    cadence_preset_note: CADENCE_NOTE,
    retention_days: 7,
    health: health("waiting", {
      reason: "auth_failed",
      detail: "The camera refused the user name or password.",
      raw: "method DESCRIBE failed: 401 Unauthorized",
      retry_in_s: 40,
      restarts: 4,
    }),
  },
  {
    stream_id: "s-porch",
    name: "Porch",
    kind: "rtsp",
    enabled: false,
    schedule: { mode: "always", timezone: "UTC", windows: [] },
    cadence_preset: "balanced",
    cadence_preset_applied: false,
    cadence_preset_note: CADENCE_NOTE,
    retention_days: null,
    health: health("off", { run_id: null, restarts: 0 }),
  },
];

export function sampleEvent(i: number, extra: Partial<FeedEvent> = {}): FeedEvent {
  const alert = i % 3 === 0;
  return {
    id: `e-${String(i)}`,
    run_id: "r-1",
    ask_id: "a-1",
    stream_id: i % 2 ? "s-gate" : "s-yard",
    stream_name: i % 2 ? "Gate" : "Yard camera",
    question: alert ? "Is a vehicle blocking the gate?" : "How many people are in the yard?",
    kind: alert ? "alert" : "state_change",
    from_state: alert ? "off" : String(i % 4),
    to_state: alert ? "on" : String((i + 1) % 4),
    start_ms: 60_000 + i * 7_400,
    end_ms: null,
    at: iso(i * 95),
    confirmed: null,
    acknowledged: i % 5 === 4,
    frame_id: null,
    frame_url: null,
    ...extra,
  };
}

export const SAMPLE_EVENTS: FeedEvent[] = Array.from({ length: 12 }, (_, i) => sampleEvent(i));

export function sampleHit(i: number, text: string, extra: Partial<MemoryHit["note"]> = {}): MemoryHit {
  return {
    note: {
      id: `n-${String(i)}`,
      stream_id: "s-yard",
      run_id: "r-1",
      level: 0,
      text,
      entities: [],
      start_ms: 30_000 + i * 60_000,
      end_ms: 30_000 + i * 60_000,
      wall_start: iso(3_600 - i * 60),
      wall_end: iso(3_600 - i * 60),
      keyframe_url: null,
      trigger: "periodic",
      sources: 0,
      created_at: iso(3_600 - i * 60),
      ...extra,
    },
    score: 0.03 - i * 0.001,
    ranks: {},
    evidence: i < 3,
    text_coverage: i < 3 ? 0.75 : 0.25,
    vector_distance: null,
    image_distance: null,
  };
}

export const SAMPLE_HITS: MemoryHit[] = [
  sampleHit(0, "A red van backs up to the loading dock; two people unload boxes."),
  sampleHit(1, "The van leaves the yard through the gate; the dock is empty."),
  sampleHit(2, "A person in a yellow jacket walks along the fence."),
  sampleHit(3, "Rain starts; the yard lights come on.", { level: 1, run_id: null }),
];

export const SAMPLE_TOKENS: Token[] = [
  { id: "t-1", name: "home automation", prefix: "osp_3fA9", created_at: iso(864_000), expires_at: null, last_used_at: iso(120) },
  { id: "t-2", name: "backup script", prefix: "osp_Qx81", created_at: iso(86_400), expires_at: iso(-2_592_000), last_used_at: null },
];

export const SAMPLE_WEBHOOKS: Webhook[] = [
  { id: "w-1", name: "Phone notifier", url: "https://ntfy.example.org/yard", events: ["alert"], enabled: true, breaker: "closed", created_at: iso(500_000) },
  { id: "w-2", name: "Old chat bridge", url: "https://chat.example.net/hook/abc", events: [], enabled: true, breaker: "open", created_at: iso(900_000) },
];

export const SAMPLE_DELIVERIES: Delivery[] = [
  { id: "d-1", webhook_id: "w-1", event: "alert", status: "delivered", attempts: 1, last_error: null, created_at: iso(300), next_attempt_at: iso(300), delivered_at: iso(299), alert_id: "al-1", payload: {} },
  { id: "d-late", webhook_id: "w-1", event: "alert", status: "delivered", attempts: 1, last_error: null, created_at: iso(900), next_attempt_at: iso(900), delivered_at: iso(899), alert_id: "al-3", payload: { type: "alert", delayed: true, t_media_ms: 81_200, at: iso(900) } },
  { id: "d-2", webhook_id: "w-2", event: "alert", status: "failed", attempts: 8, last_error: "HTTP 502 from the receiver", created_at: iso(7_200), next_attempt_at: iso(3_600), delivered_at: null, alert_id: "al-2", payload: {} },
];

/** A camera that is down, on a server whose deep and perception endpoints are not configured. */
export const MIXED_REASON_MONITOR: Monitor = {
  stream_id: "s-lot",
  name: "Parking lot",
  kind: "rtsp",
  enabled: true,
  schedule: { mode: "always", timezone: "UTC", windows: [] },
  cadence_preset: "balanced",
  cadence_preset_applied: false,
  cadence_preset_note: CADENCE_NOTE,
  retention_days: null,
  health: health("degraded", {
    reason: "unreachable",
    detail: "The camera cannot be reached.",
    raw: "[tcp @ 0x55] Connection to tcp://lot.example:554 failed: no first frame for 20 s",
    notes: [
      { code: "deep_not_configured", text: "The deep endpoint is not configured: state changes are not confirmed." },
      { code: "perception_not_configured", text: "The perception service is not configured: no heatmaps or boxes." },
    ],
    last_frame_age_s: null,
    source_outages: 1,
    effective_hz: 0,
    demand_hz: 2,
  }),
};
