/** System status pieces for the Disk and Memory sections (shapes of GET /system/status `storage`, `memory_vectors`). */
const GB = 1_000_000_000;

const BASE = {
  path: "/data/frames",
  total_bytes: 500 * GB,
  free_bytes: 180 * GB,
  free_percent: 36,
  warn_free_percent: 10,
  warn_free_bytes: 50 * GB,
  low_water_percent: 5,
  low_water_bytes: 20 * GB,
  high_water_percent: 8,
  high_water_bytes: 30 * GB,
  keep_recent_hours: 24,
  delete_anyway: false,
  frames_skipped: 0,
  writes_failing: false,
  note: null,
  age: { passes: 3, runs: 0, frames_deleted: 0, bytes_freed: 0, last_at: null },
  emergency: { enabled: true, passes: 0, frames_deleted: 0, bytes_freed: 0, last_resort: false, last_resort_frames: 0, last_at: null, last_result: null },
};

export const STORAGE_OK = { ...BASE, level: "ok" as const };
export const STORAGE_LOW = { ...BASE, level: "low" as const, free_bytes: 38 * GB, free_percent: 7.6 };
export const STORAGE_FULL = { ...BASE, level: "full" as const, free_bytes: 0.2 * GB, free_percent: 0, writes_failing: true, frames_skipped: 412 };
export const STORAGE_OTHER_DATA = {
  ...BASE,
  level: "low" as const,
  free_bytes: 17 * GB,
  free_percent: 3.4,
  note: { code: "disk_full_other_data", since: "2026-12-10T07:00:00Z", text: "The disk is 96 % full, but the frames Open-Span-03 could free are only 1.2 GB of it: freeing them would not help. Free space on this disk or move the data directory." },
};
export const STORAGE_RECENT_FLOOR = {
  ...BASE,
  level: "low" as const,
  free_bytes: 18 * GB,
  free_percent: 3.6,
  note: { code: "disk_recent_floor", since: "2026-12-10T07:00:00Z", text: "Frames older than the 24-hour floor are only 3 GB, which would not reach the 30 GB mark: nothing was deleted. Free space, or lower the floor." },
  emergency: { ...BASE.emergency, passes: 2, frames_deleted: 31000, bytes_freed: 9.8 * GB, last_at: "2026-12-10T07:30:00Z", last_result: "Deleted 20000 frames (6.1 GB); the target was not reached, the next check goes on." },
};

const VECTORS = { embedder: "qwen3-embedding#1024", embedded: 12, last_error: null, last_at: "2026-12-10T07:58:01Z" };
export const VECTORS_IDLE = { ...VECTORS, state: "idle" as const, waiting: 0, waiting_after_model_change: 0 };
export const VECTORS_WORKING = { ...VECTORS, state: "working" as const, waiting: 340, waiting_after_model_change: 300 };
export const VECTORS_WAITING = { ...VECTORS, state: "waiting_for_embedder" as const, waiting: 58, waiting_after_model_change: 0 };
export const VECTORS_OFF = { ...VECTORS, state: "off" as const, waiting: null, waiting_after_model_change: null, embedder: null };

/** Disk use per stream (`storage.usage`) and the retention passes (`storage.retention`): the sample monitors' streams. */
const MB = 1_000_000;
const usageRow = (stream_id: string, name: string, retention_days: number | null, frames: number, db: number, perDay: number | null, hours: number | null, oldest: string | null) => ({
  stream_id,
  name,
  retention_days,
  retention_hold_until: null as string | null,
  frames_bytes: frames,
  frame_files: Math.round(frames / 30_000),
  database_bytes: db,
  total_bytes: frames + db,
  per_day_bytes: perDay,
  measured_hours: hours,
  oldest_at: oldest,
});
export const USAGE = {
  as_of: "2026-12-10T08:00:00Z",
  took_s: 1.4,
  frames_bytes: 21.4 * GB,
  unattributed_frames_bytes: 0,
  database_bytes: 19.8 * GB,
  streams: [
    usageRow("s-gate", "Gate", null, 15.9 * GB, 15.2 * GB, 0.41 * GB, 24, "2026-09-14T06:12:00Z"),
    usageRow("s-yard", "Yard camera", 30, 5.1 * GB, 4.4 * GB, 0.38 * GB, 24, "2026-11-10T08:00:00Z"),
    usageRow("s-shed", "Shed", 7, 0.4 * GB, 0.2 * GB, 52 * MB, 24, "2026-12-03T08:00:00Z"),
    usageRow("s-porch", "Porch", null, 12 * MB, 9 * MB, null, null, "2026-12-10T07:40:00Z"),
  ],
};
export const RETENTION_PASSES = {
  passes: 96,
  dry_run: false,
  dry_run_setting: false,
  cooling_off_hours: 24,
  unacked_extra_days: 30,
  unacked_grace_until: null as string | null,
  unacked_would_remove: 0,
  paused_until: null as string | null,
  grace_until: null as string | null,
  removed: { decisions: 2_100_000, events: 61_000, localizations: 690_000, frames: 48_000, files: 48_000 },
  would_remove: {},
  backlog: false,
  last_at: "2026-12-10T07:55:00Z",
  last: [],
  failures: 0,
  plan_failure: null as string | null,
  last_failure: null as string | null,
  last_failure_at: null as string | null,
};
export const RETENTION_GRACE = {
  ...RETENTION_PASSES,
  passes: 3,
  dry_run: true,
  grace_until: "2026-12-11T06:00:00Z",
  removed: {},
  would_remove: { events: 20_000, localizations: 20_000, frames: 20_000 },
};
export const STORAGE_WITH_USAGE = { ...STORAGE_OK, usage: USAGE, retention: RETENTION_PASSES };
/** The shed's setting was just shortened from 30 to 7 days: removal waits for the cooling-off. */
export const USAGE_COOLING = {
  ...USAGE,
  streams: USAGE.streams.map((r) => (r.stream_id === "s-shed" ? { ...r, retention_hold_until: "2026-12-11T08:00:00Z" } : r)),
};
export const STORAGE_COOLING = { ...STORAGE_OK, usage: USAGE_COOLING, retention: RETENTION_PASSES };
export const STORAGE_USAGE_PENDING = { ...STORAGE_OK, usage: null, retention: RETENTION_GRACE };
