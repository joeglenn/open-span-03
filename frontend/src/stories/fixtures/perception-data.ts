import type { SystemStatus } from "@/lib/api/types";

/** Shapes of GET /system/status `perception` (invented values) for the Perception panel. */
const DEVICE = { device: "cuda (Test GPU 9000)", dtype: "bfloat16" };

const TIPS = {
  id: "tips",
  role: "heatmaps" as const,
  name: "google/tipsv2-b14",
  revision: "ed1e4dc6b74bf3935ae099e9d5eb30fa96528454",
  ...DEVICE,
  default: false,
  licence: null,
};
const OWL = {
  id: "owlv2",
  role: "boxes" as const,
  name: "google/owlv2-base-patch16-ensemble",
  revision: "cfd3195ba4ea9592eec887ded089f4c08eff231d",
  ...DEVICE,
  default: true,
  licence: "Apache-2.0 (weights and code)",
};
const SAM = {
  id: "sam3",
  role: "masks" as const,
  name: "facebook/sam3",
  revision: "3c879f39826c281e95690f02c7821c4de09afae7",
  ...DEVICE,
  default: false,
  licence: "SAM License (custom)",
};

const BASE = {
  configured: true,
  state: "ready" as const,
  reported: true,
  stale: false,
  age_s: 3.2,
  status: "ready" as const,
  version: null,
  runtime: "PyTorch 2.99.0+test",
  idle_unload_seconds: 300,
  gpu_memory_mb: 784,
  queue: 0,
  problems: [] as string[],
  capabilities: ["heatmap", "zoom", "detect", "detector:owlv2", "detector:sam3"],
  not_installed: ["yoloe"],
};

/** Everything loaded. */
export const PERCEPTION_LOADED = {
  ...BASE,
  models: [TIPS, OWL, SAM].map((m) => ({ ...m, state: "loaded" as const })),
};

/** Idle: nothing in memory; each model loads when a stream needs it. */
export const PERCEPTION_IDLE = {
  ...BASE,
  status: "idle-unloaded" as const,
  gpu_memory_mb: 32,
  models: [TIPS, OWL, SAM].map((m) => ({ ...m, state: "not_loaded" as const })),
};

/** One detector loaded, the others not; SAM 3 could not be set up. */
export const PERCEPTION_PROBLEM = {
  ...BASE,
  capabilities: ["heatmap", "zoom", "detect", "detector:owlv2"],
  problems: ["sam3: no --sam3-dir given", "yoloe: weights not found"],
  models: [
    { ...TIPS, state: "loaded" as const },
    { ...OWL, state: "not_loaded" as const },
  ],
};

/** An older or smaller service: the models, not the rest. */
export const PERCEPTION_SPARSE = {
  ...BASE,
  age_s: 1,
  runtime: null,
  idle_unload_seconds: null,
  gpu_memory_mb: null,
  queue: null,
  capabilities: [],
  not_installed: [],
  models: [{ id: "tips", role: "heatmaps" as const, name: "google/tipsv2-b14", state: "unknown" as const, default: false }],
};

/** The service answered with its status word only (a key it does not accept, or an old service). */
export const PERCEPTION_STATUS_ONLY = {
  ...BASE,
  reported: false,
  runtime: null,
  idle_unload_seconds: null,
  gpu_memory_mb: null,
  queue: null,
  capabilities: [],
  not_installed: [],
  models: [],
};

/** Not answering now: the last reading, with its age. */
export const PERCEPTION_DOWN_EARLIER = { ...PERCEPTION_IDLE, state: "down" as const, stale: true, age_s: 125 };

/** Not answering and never read. */
export const PERCEPTION_DOWN_NEVER = {
  ...BASE,
  state: "down" as const,
  reported: false,
  age_s: null,
  status: null,
  runtime: null,
  idle_unload_seconds: null,
  gpu_memory_mb: null,
  queue: null,
  capabilities: [],
  not_installed: [],
  models: [],
};

export const PERCEPTION_NOT_SET_UP = { configured: false, state: "unknown" as const, reported: false, stale: false };

/** A whole status for a perception object, with the perception endpoint row to match. */
export function statusWith(perception: object, endpoint: { state: string; detail?: string } = { state: "ready" }): SystemStatus {
  return {
    version: "1.1.3",
    endpoints: [
      { name: "fast", configured: true, state: "ready" },
      { name: "deep", configured: true, state: "ready" },
      {
        name: "perception",
        configured: (perception as { configured: boolean }).configured,
        state: endpoint.state,
        model: "google/tipsv2-b14",
        ...(endpoint.detail ? { detail: endpoint.detail } : {}),
      },
      { name: "embed", configured: true, state: "ready" },
    ],
    perception,
  } as SystemStatus;
}
