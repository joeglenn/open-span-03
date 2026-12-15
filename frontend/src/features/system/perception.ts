import type { StatusTone } from "@/components/StatusPill";
import type { EndpointStatus, SystemStatus } from "@/lib/api/types";
import { endpointView } from "@/app/inference";

export type PerceptionStatus = NonNullable<SystemStatus["perception"]>;
export type PerceptionModel = NonNullable<PerceptionStatus["models"]>[number];

/** The page for the service's own guide: how to set it up. */
export const PERCEPTION_DOCS = "https://github.com/joeglenn/open-span-03/blob/main/docs/perception.md";

/** The same words as the endpoint row's note (the server writes that one). */
export const NOT_LOADED = "Not loaded (loads when a stream needs it)";

export type PanelKind =
  | "not-set-up" // no address saved: the app runs without it
  | "waiting" // set up, not probed yet
  | "details" // the service gave its details
  | "partial" // it answered, without its details
  | "no-details"; // it is not answering and there is no earlier reading

export type PerceptionPanel = {
  kind: PanelKind;
  /** What the endpoint row says (the same pill). */
  tone: StatusTone;
  label: string;
  /** Earlier reading shown because the service is not answering now, or the last check got no details. */
  earlier: boolean;
  down: boolean;
  data: PerceptionStatus | null;
};

/** What the panel shows, from the status. Works with an older server that sends no `perception`. */
export function perceptionPanel(status: SystemStatus): PerceptionPanel {
  const row: EndpointStatus | undefined = status.endpoints.find((e) => e.name === "perception");
  const data = status.perception ?? null;
  const configured = data?.configured ?? row?.configured ?? false;
  if (!configured) {
    return { kind: "not-set-up", tone: "idle", label: "Not set up", earlier: false, down: false, data };
  }
  const view = row ? endpointView(row) : { tone: "idle" as const, label: "Not checked yet" };
  const down = (data?.state ?? row?.state) === "down" || row?.breaker === "open";
  const hasModels = (data?.models?.length ?? 0) > 0;
  let kind: PanelKind;
  if (data?.age_s === null || data?.age_s === undefined) kind = down ? "no-details" : "waiting";
  else if (!data.reported || !hasModels) kind = down ? "no-details" : "partial";
  else kind = "details";
  return { ...view, kind, earlier: data?.stale === true || (down && kind === "details"), down, data };
}

export function roleText(m: PerceptionModel): string {
  if (m.role === "heatmaps") return "Heatmaps and where-answers";
  if (m.role === "masks") return "Boxes, counts and masks (optional)";
  return m.default ? "Boxes and counts" : "Boxes and counts (optional)";
}

export function stateText(m: PerceptionModel): { tone: StatusTone; label: string; note: string | null } {
  switch (m.state) {
    case "loaded":
      return { tone: "ok", label: "Loaded", note: null };
    case "not_loaded":
      return { tone: "idle", label: "Not loaded", note: "(loads when a stream needs it)" };
    case "loading":
      return { tone: "warn", label: "Loading", note: null };
    case "failed":
      return { tone: "down", label: "Failed", note: null };
    default:
      return { tone: "idle", label: "Not reported", note: null };
  }
}

/** The first 12 characters of a 40-character revision; shorter ones as they are. */
export function shortRevision(revision: string): string {
  return revision.length > 12 ? revision.slice(0, 12) : revision;
}

export function ageText(seconds: number): string {
  if (seconds < 1.5) return "just now";
  if (seconds < 90) return `${String(Math.round(seconds))} s ago`;
  if (seconds < 5400) return `${String(Math.round(seconds / 60))} min ago`;
  return `${String(Math.round(seconds / 3600))} h ago`;
}

const CAPABILITY: Record<string, string> = {
  heatmap: "Heatmaps",
  zoom: "Zoom on small targets",
  detect: "Boxes and counts",
};

const DETECTOR_NAME: Record<string, string> = { owlv2: "OWLv2", sam3: "SAM 3", yoloe: "YOLOE" };

export function capabilityText(id: string): string {
  if (id.startsWith("detector:")) {
    const name = id.slice("detector:".length);
    return `Detector ${DETECTOR_NAME[name] ?? name}`;
  }
  return CAPABILITY[id] ?? id;
}

export function detectorName(id: string): string {
  return DETECTOR_NAME[id] ?? id;
}

export function unloadText(seconds: number): string {
  if (seconds <= 0) return "Models stay loaded";
  if (seconds < 120) return `Models unload after ${String(Math.round(seconds))} s without a request`;
  return `Models unload after ${String(Math.round(seconds / 60))} min without a request`;
}

/** Without a perception service the app still runs: what it cannot do. */
export const WITHOUT_IT =
  "Without it the app still watches and answers. It draws no heatmaps or boxes, counts by detection and finds no frames by picture.";
