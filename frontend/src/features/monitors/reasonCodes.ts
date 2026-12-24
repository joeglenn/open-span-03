/**
 * Every stable reason and note code the API sends (docs/api.md "reason_code", "notes", Monitors;
 * docs/sources.md "States and reasons", "Coded reasons") with one plain sentence. The server's
 * own `detail` is shown when it sends one; this is the sentence when it does not, and the kind
 * says how loud it may be: `camera` is the camera or feed in trouble, `engine` is Open-Span-03
 * itself, `note` is a fact beside the cause (still running, shown quietly), `monitor` is the
 * schedule and switches. Nothing here reads wording, only codes.
 * tests/p7/reason-codes.test.tsx parses the docs and fails when they list a code missing here.
 */
import { LINK_CODE_LIST, linkProblemText } from "@/features/webcams/linkAdvice";

export type ReasonKind = "camera" | "engine" | "note" | "monitor";

export const REASONS: Record<string, { kind: ReasonKind; sentence: string }> = {
  // The camera
  auth_failed: { kind: "camera", sentence: "The camera refused the user name or password." },
  unreachable: { kind: "camera", sentence: "The camera cannot be reached." },
  dns_timeout: { kind: "camera", sentence: "Looking up the camera's name took too long." },
  stalled: { kind: "camera", sentence: "The camera stopped sending frames." },
  bad_stream: { kind: "camera", sentence: "The camera sends something that cannot be read as video." },
  ended: { kind: "camera", sentence: "The stream ended; reconnecting." },
  blocked: { kind: "camera", sentence: "That address is refused by this server's address policy." },
  ffmpeg_missing: { kind: "camera", sentence: "ffmpeg cannot be run on this server, so the camera cannot be read." },
  connecting: { kind: "camera", sentence: "Connecting to the camera." },
  // The engine
  fast_endpoint_down: { kind: "engine", sentence: "The decision model is not answering. The stream is recorded; answers resume when it is back." },
  fast_endpoint_slow: { kind: "engine", sentence: "The decision model is answering too slowly, so some readings are skipped until it keeps up." },
  fast_endpoint_refused: { kind: "engine", sentence: "The decision model's server is refusing every request, so nothing is read. Open Settings > Models and test the fast model." },
  database_down: { kind: "engine", sentence: "The database is not answering. Answers keep coming and alerts are held until it is back." },
  prepare_restarting: { kind: "engine", sentence: "The frame preparation step stopped and is restarting." },
  beat_restarting: { kind: "engine", sentence: "The reading step stopped and is restarting." },
  source_restarting: { kind: "engine", sentence: "The camera reader stopped and is restarting." },
  reduced: { kind: "engine", sentence: "Running with less: an optional part is not set up or is not answering. Answers keep coming." },
  failed: { kind: "engine", sentence: "The run stopped with an error." },
  stopped: { kind: "engine", sentence: "The stream is stopped." },
  opening_source: { kind: "engine", sentence: "Opening the camera." },
  waiting_first_frame: { kind: "engine", sentence: "Waiting for the first picture." },
  waiting_for_ask: { kind: "engine", sentence: "Waiting for a question: add one to start reading." },
  asks_changed: { kind: "engine", sentence: "The questions changed: the run is restarting with the new list and answers resume at once." },
  interrupted: { kind: "engine", sentence: "The run was interrupted by a restart of Open-Span-03." },
  restart_not_watching: {
    kind: "engine",
    sentence: "The app restarted and this stream is not set to keep watching, so its run ended.",
  },
  high_detail_unavailable: { kind: "note", sentence: "The High detail server is not answering; the stream runs on the standard server." },
  high_detail_not_configured: { kind: "note", sentence: "High detail is not set up on this install; the stream runs on the standard server." },
  // Facts beside the cause
  deep_not_configured: { kind: "note", sentence: "The deep model is not set up: state changes are not confirmed." },
  deep_down: { kind: "note", sentence: "The deep model is not answering: state changes stand unconfirmed." },
  deep_endpoint_slow: { kind: "note", sentence: "The deep model answered too slowly, so some changes stand unconfirmed. Answers from the fast model continue." },
  perception_not_configured: { kind: "note", sentence: "The perception service is not set up: no heatmaps or boxes." },
  perception_down: { kind: "note", sentence: "The perception service is not answering: no heatmaps or boxes for now." },
  perception_unavailable: { kind: "note", sentence: "The perception service is unavailable: no heatmaps or boxes for now." },
  heatmaps_unavailable: { kind: "note", sentence: "The heatmap model is not answering: boxes go on without heatmaps for now." },
  perception_no_detector: { kind: "note", sentence: "The perception service has no detector for this question: no boxes." },
  disk_full: { kind: "note", sentence: "The data disk is full: frames are not kept. Answers keep coming. Free some space." },
  // The monitor
  outside_schedule: { kind: "monitor", sentence: "Outside its schedule: it starts by itself in the next window." },
  stopped_by_user: { kind: "monitor", sentence: "Stopped by you." },
  no_asks: { kind: "monitor", sentence: "It has no question yet, so it does not run." },
  restarting: { kind: "monitor", sentence: "Restarting." },
  starting: { kind: "monitor", sentence: "Starting." },
};

const STAGE = /^([a-z]+)_restarting$/;

/** The sentence for a code: the table, a link code's advice, or a restart of any named stage. */
export function reasonSentence(code: string | null | undefined): string | null {
  if (code === null || code === undefined || code === "") return null;
  const known = REASONS[code];
  if (known) return known.sentence;
  if (LINK_CODE_LIST.includes(code)) return linkProblemText({ code, detail: "" }).sentence;
  const stage = STAGE.exec(code)?.[1];
  return stage ? `The ${stage} step stopped and is restarting.` : null;
}

/** Codes of the camera or its feed in trouble (a camera code, or a link code). */
export const CAMERA_CODES: readonly string[] = [
  ...Object.entries(REASONS)
    .filter(([, v]) => v.kind === "camera" && v !== REASONS.connecting)
    .map(([k]) => k),
  ...LINK_CODE_LIST,
];

/** True when the code is a fact beside the cause: still running, shown quietly. */
export function isNoteCode(code: string | null | undefined): boolean {
  return code !== null && code !== undefined && REASONS[code]?.kind === "note";
}

/** A reason that is long on purpose (the database's alerts held and lost): shown whole, never cut to one line. */
export function isLongReason(code: string | null | undefined): boolean {
  return code === "database_down";
}

/** The sentence to fall back on when the server sent no `detail`: never for the monitor's own switches or `reduced` (the state label already says it). */
export function fallbackSentence(code: string | null | undefined): string | null {
  if (code === null || code === undefined || code === "reduced" || REASONS[code]?.kind === "monitor") return null;
  return reasonSentence(code);
}

/** The lead and tail of the quiet "degraded" line under the picture, by code. The default is the generic "running with less". */
export function degradedWords(code: string | null | undefined): { lead: string; tail: string } {
  if (code === "database_down") return { lead: "Database away:", tail: "" };
  if (code === "fast_endpoint_slow") return { lead: "Running slowly:", tail: "" };
  if (code === "fast_endpoint_refused") return { lead: "Model refusing requests:", tail: "Check Settings > Models." };
  if (code === "asks_changed") return { lead: "Applying your changes:", tail: "Answers resume at once." };
  if (code && STAGE.test(code)) return { lead: "Restarting a step:", tail: "Answers resume by themselves." };
  if (isNoteCode(code)) return { lead: "Still running:", tail: "" };
  return { lead: "Running with less:", tail: "Answers keep coming; some extras may be missing." };
}
