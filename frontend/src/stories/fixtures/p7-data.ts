/*
 * Sample API data for the Phase 7 pages (Demo clips section, overview), shared by the
 * stories and the component tests. The shapes follow the generated schema; the accuracy
 * numbers and licence lines are copies of demos/manifest.json, nothing is made up.
 */
import type { RunSummary, StreamStatus, Template } from "@/lib/api/types";

const bool = (probe: string, target: string | null, extra: Record<string, unknown> = {}) => ({
  kind: "bool",
  probe,
  options: [
    { label: "A", key: "yes", description: "Yes." },
    { label: "B", key: "no", description: "No." },
    { label: "C", key: "abstain", description: "Cannot tell." },
  ],
  target,
  cadence_hz: 1,
  context: "frame",
  aggregate: { type: "majority", window: 3, min_votes: 2 },
  abstain_below: 0.55,
  escalate: { on_transition: true, low_confidence_streak: 5 },
  alert: null,
  localize: { detect_hz: null, heatmap: true, small: false, count_source: null },
  ...extra,
});

const NOT_MEASURED = { measured: false, cell: null, accuracy: {}, n: null, note: "Not measured." };

export const SAMPLE_TEMPLATES = [
  {
    id: "wildlife",
    name: "Wildlife camera trap",
    category: "wildlife",
    description:
      "Garden camera traps: which animal, how many, and whether a person walks past. 27 trigger photos (9 sequences, mostly daylight), each held 1.5 s.",
    cadence_preset: "balanced",
    asks: [
      {
        question: "Which animal is in view?",
        spec: bool("Which animal is in this camera-trap image?", "animal"),
        expect: {
          measured: true,
          cell: "wildlife choice",
          accuracy: { "qwen3.5-2b": 61.0, "decision-4b@it512": 68.6 },
          n: 105,
          note: "Same photos as the eval set. Night (infrared) photos: 42.9 % / 53.1 % (n 49); small animals: 21.7 % (n 23) for both.",
        },
      },
      {
        question: "Is a person visible?",
        spec: bool("Is a person visible?", "person"),
        expect: {
          measured: true,
          cell: "wildlife yes/no",
          accuracy: { "qwen3.5-2b": 100.0, "decision-4b@it512": 100.0 },
          n: 105,
          note: "Only 12 yes labels, one person.",
        },
      },
      { question: "Has a deer visited?", spec: bool("Has a deer visited?", "deer", { latch: true }), expect: { ...NOT_MEASURED, note: "Not measured as yes/no; the species cell is the closest." } },
    ],
    clip: {
      file: "wildlife-v1.mp4",
      origin: "download",
      codec: "mpeg4",
      width: 1280,
      height: 720,
      duration_s: 40.6,
      download_bytes: 62_700_000,
      generate: null,
      sources: [
        {
          title: "Seattle(ish) Camera Traps",
          page_url: "https://lila.science/datasets/seattleish-camera-traps/",
          author: "Dan Morris, LILA BC",
          license: "CDLA-Permissive-1.0",
          license_url: "https://cdla.io/permissive-1-0/",
          license_quote: "Released on LILA BC under the Community Data License Agreement (permissive variant)",
          checked: "2026-12-09",
          changes: "27 photos scaled to 1280x720, each held 1.5 s, encoded with the mpeg4 encoder at 5 fps.",
        },
      ],
    },
    clip_available: false,
    fetch: { template_id: "wildlife", state: "idle", bytes_done: 0, bytes_total: 62_700_000, error: null },
  },
  {
    id: "security",
    name: "Entrance camera",
    category: "security",
    description: "MEVA school entrance, 90 s: an empty hall, then one person comes in and goes up the stairs.",
    cadence_preset: "responsive",
    asks: [
      {
        question: "Is anyone in the entrance hall?",
        spec: bool("Is anyone in the entrance hall?", "person", {
          alert: { on: "yes", for_s: 1, cooldown_s: 60 },
        }),
        expect: {
          measured: true,
          cell: "general yes/no",
          accuracy: { "qwen3.5-2b": 94.3, "decision-4b@it512": 97.1 },
          n: 35,
          note: "Measured on stock clips and camera-trap photos, not on ceiling cameras.",
        },
      },
      { question: "Has someone come in through the doors?", spec: bool("Has someone come in through the doors?", null, { latch: true }), expect: NOT_MEASURED },
    ],
    clip: {
      file: "security-v1.mp4",
      origin: "download",
      codec: "h264",
      width: 1920,
      height: 1072,
      duration_s: 90,
      download_bytes: 30_000_000,
      generate: null,
      sources: [
        {
          title: "MEVA KF1, camera G420 (school entrance), 2018-03-07 16:50:01",
          page_url: "https://mevadata.org/",
          author: "Kitware Inc. and IARPA (MEVA data set)",
          license: "CC-BY-4.0",
          license_url: "https://creativecommons.org/licenses/by/4.0/",
          license_quote: "All MEVA data is available for use under a CC BY-4.0 license",
          checked: "2026-12-09",
          changes: "Only the first 30,000,000 bytes of the 5-minute AVI are downloaded; 20-110 s stream-copied into MP4 (no re-encode).",
        },
      ],
    },
    clip_available: true,
    fetch: { template_id: "security", state: "done", bytes_done: 30_000_000, bytes_total: 30_000_000, error: null },
  },
  {
    id: "screen",
    name: "Screen recording",
    category: "screen",
    description: "TaskBoard (this repository's small web app), a scripted session: which page, is the dialog open, dark mode, task count.",
    cadence_preset: "balanced",
    asks: [{ question: "Is the new-task dialog open?", spec: bool("Is the new-task dialog open?", null), expect: { ...NOT_MEASURED, note: "Not measured: there is no labelled screen recording set." } }],
    clip: {
      file: "screen-v1.webm",
      origin: "generated",
      codec: "vp8",
      width: 1280,
      height: 720,
      duration_s: 31.6,
      download_bytes: 0,
      generate: "demos/record-screen <clips dir>",
      sources: [
        {
          title: "TaskBoard session, seed 7002, recorded with Playwright (Chromium)",
          page_url: "bench/spanbench/datasets/screen_app/",
          author: "Open-Span-03 contributors",
          license: "Apache-2.0",
          license_url: "https://www.apache.org/licenses/LICENSE-2.0",
          license_quote: "Generated from this repository's own app and recorder (Apache-2.0).",
          checked: "2026-12-09",
          changes: "None: Playwright's VP8 WebM is used as recorded.",
        },
      ],
    },
    clip_available: false,
    fetch: { template_id: "screen", state: "idle", bytes_done: 0, bytes_total: 0, error: null },
  },
] as unknown as Template[];

/** A template whose clip is being downloaded (bytes as read by the poll). */
export function downloading(template: Template, done: number): Template {
  return {
    ...template,
    fetch: { ...template.fetch, state: "downloading", bytes_done: done, bytes_total: template.fetch.bytes_total },
  };
}

export const SAMPLE_RUNS: Record<string, RunSummary[]> = {
  "s-yard": [
    { id: "r-yard-2", stream_id: "s-yard", mode: "live", models: {}, started_at: "2026-12-09T08:00:00Z", ended_at: null, active: true, source_kind: "rtsp", followable: true, stats: { frames: 4_000, answers: 9_000, events: 3 } },
    { id: "r-yard-1", stream_id: "s-yard", mode: "live", models: {}, started_at: "2026-12-08T08:00:00Z", ended_at: "2026-12-08T20:00:00Z", active: false, source_kind: "rtsp", followable: false, stats: { frames: 215_000, answers: 480_000, carried: 12_000, events: 41 } },
  ],
  "s-gate": [
    { id: "r-gate-1", stream_id: "s-gate", mode: "live", models: {}, started_at: "2026-12-09T07:00:00Z", ended_at: null, active: true, source_kind: "rtsp", followable: true, stats: { frames: 100, answers: 250, events: 1 } },
  ],
  "s-dock": [
    { id: "r-dock-1", stream_id: "s-dock", mode: "batch", models: {}, started_at: "2026-12-09T13:00:00Z", ended_at: "2026-12-09T13:01:00Z", active: false, source_kind: "file", followable: false, stats: { frames: 300, answers: 900, events: 4 } },
  ],
};

export function sampleStatus(streamId: string, state: StreamStatus["state"], extra: Partial<StreamStatus> = {}): StreamStatus {
  const runs = SAMPLE_RUNS[streamId] ?? [];
  const current = runs[0];
  return {
    stream_id: streamId,
    run_id: current?.id ?? null,
    mode: current?.mode ?? null,
    state,
    reason: null,
    stats: (current?.stats ?? {}) as StreamStatus["stats"],
    demand_hz: 2,
    effective_hz: state === "running" ? 2 : 0,
    answers_hz: state === "running" ? 4 : 0,
    capacity_hz: 6.6,
    dropped_rows: 0,
    head_ms: 0,
    source_kind: current?.source_kind ?? null,
    followable: current?.mode === "live" && state !== "stopped" && state !== "failed",
    reason_code: null,
    detail: null,
    raw: null,
    notes: [],
    ...extra,
  };
}

export const SAMPLE_STATUS: Record<string, StreamStatus> = {
  "s-yard": sampleStatus("s-yard", "running"),
  "s-gate": sampleStatus("s-gate", "degraded", { effective_hz: 0.6 }),
  "s-dock": sampleStatus("s-dock", "stopped"),
};
