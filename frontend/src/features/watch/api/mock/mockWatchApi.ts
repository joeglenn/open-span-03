/*
 * A hand-written fake of the Watch API: in-memory streams, asks and runs, answers
 * from the scripted generator, a timer-driven "socket". Selected in `../index.ts`
 * until the backend routes exist. Scenarios (`?mock=` in the page URL) force the
 * view's states for reviews and e2e: empty, error, paused, offline, long.
 */
import { ApiError } from "@/lib/api/client";

import type { DecisionQuery, RunSocket, RunSocketHandlers, WatchApi } from "../WatchApi";
import type {
  Ask,
  AskCreate,
  AskPatch,
  BeatMessage,
  CompileResult,
  DecisionPage,
  DecisionSeries,
  EventRecord,
  Run,
  RunState,
  Stream,
  StreamCreate,
  StreamStatus,
  Upload,
} from "../types";

import { previewLine } from "../../spec";

import { heuristicCompile } from "./compile";
import { drawScene, FRAME_H, FRAME_W } from "./scene";
import {
  BEAT_MS,
  decisionAt,
  eventsIn,
  localizationAt,
  seedOf,
  type ScriptAsk,
} from "./script";

export type MockScenario = "default" | "empty" | "error" | "paused" | "offline" | "long" | "unknown" | "webcam" | "highdetail" | "highdetail-down" | "picture" | "picture-beyond" | "picture-capped" | "picture-camera" | "disk-full" | "database-down" | "fast-slow" | "restarting" | "deep-slow" | "limited-source" | "limited-scene" | "limited-model";

export const MOCK_SCENARIOS: readonly MockScenario[] = ["default", "empty", "error", "paused", "offline", "long", "unknown", "webcam", "highdetail", "highdetail-down", "picture", "picture-beyond", "picture-capped", "picture-camera", "disk-full", "database-down", "fast-slow", "restarting", "deep-slow", "limited-source", "limited-scene", "limited-model"];

export type MockOptions = {
  scenario?: MockScenario;
  /** Draw synthetic frames on a canvas (off in jsdom tests). */
  renderFrames?: boolean;
  /** Simulated request latency. */
  latencyMs?: number;
  now?: () => number;
};

type MockStream = {
  stream: Stream;
  run: Run;
  asks: Ask[];
  script: Map<string, ScriptAsk>;
  wallStart: number;
  headOffset: number;
  frozenHead: number | null;
  state: RunState;
  reason: string | null;
  reasonCode: string | null;
  reasonDetail: string | null;
  notes: { code: string; text: string }[];
  mediaUrl: string | null;
};

const LONG_MS = 2 * 3600_000;
const MAX_BACKLOG_BEATS = 3_000;

const DEMO_ASKS = ["Is there a person?", "Are the street lights on?", "How many people?", "Which vehicle is passing?"];
const LONG_EXTRA_ASKS = ["Is the street crowded?", "Looking at the camera?", "Is she holding food?", "How many animals?"];

const sleep = (ms: number) =>
  new Promise<void>((resolve) => {
    setTimeout(resolve, ms);
  });

function notFound(what: string): ApiError {
  return new ApiError({ status: 404, code: "resource.not_found", title: "Not found", detail: `${what} does not exist` });
}

export function createMockWatchApi(options: MockOptions = {}): WatchApi & { scenario: MockScenario } {
  const scenario = options.scenario ?? "default";
  const now = options.now ?? (() => Date.now());
  const latency = options.latencyMs ?? 120;
  const renderFrames =
    options.renderFrames ?? (typeof document !== "undefined" && !/jsdom/i.test(navigator.userAgent));
  const streams = new Map<string, MockStream>();
  const runs = new Map<string, MockStream>();
  const uploads = new Map<string, File>();
  let counter = 0;
  const id = (prefix: string) => `${prefix}${(++counter).toString(36)}${Math.floor(Math.random() * 1e6).toString(36)}`;

  const head = (s: MockStream) =>
    s.frozenHead ?? Math.floor((now() - s.wallStart + s.headOffset) / BEAT_MS) * BEAT_MS;

  function addAsk(s: MockStream, body: AskCreate, createdAt: number): Ask {
    const ask: Ask = {
      id: id("a"),
      stream_id: s.stream.id,
      question: body.question,
      spec: body.spec,
      enabled: body.enabled ?? true,
      position: s.asks.length,
      created_at: new Date(now()).toISOString(),
    };
    s.asks.push(ask);
    s.script.set(ask.id, {
      id: ask.id,
      spec: body.spec,
      createdAt,
      enabled: ask.enabled,
      seed: seedOf(body.question),
    });
    return ask;
  }

  function addStream(name: string, kind: Stream["kind"], mediaUrl: string | null, headOffset: number): MockStream {
    const streamId = id("s");
    const runId = id("r");
    const created = new Date(now() - headOffset).toISOString();
    const stream: Stream = {
      id: streamId,
      name,
      kind,
      cadence_preset: "balanced",
      retention_days: null,
      schedule: null,
      created_at: created,
    };
    const run: Run = {
      id: runId,
      stream_id: streamId,
      mode: kind === "file" ? "batch" : "live",
      models: { fast: "mock" },
      started_at: created,
      ended_at: null,
      stats: {},
    };
    const s: MockStream = {
      stream,
      run,
      asks: [],
      script: new Map(),
      wallStart: now(),
      headOffset,
      frozenHead: null,
      state: "running",
      reason: null,
      reasonCode: null,
      reasonDetail: null,
      notes: [],
      mediaUrl,
    };
    streams.set(streamId, s);
    runs.set(runId, s);
    return s;
  }

  if (scenario !== "empty" && scenario !== "error") {
    const offset = scenario === "long" ? LONG_MS : scenario === "paused" ? 95_000 : 42_000;
    const demo = addStream("Street corner (demo)", "demo", null, offset);
    const questions = scenario === "long" ? [...DEMO_ASKS, ...LONG_EXTRA_ASKS] : DEMO_ASKS;
    for (const q of questions) addAsk(demo, { question: q, spec: heuristicCompile(q) }, 0);
    if (scenario === "webcam") {
      demo.stream.kind = "http";
      demo.stream.name = "ISS live (public webcam)";
      demo.stream.link_kind = "resolved";
      demo.stream.link_title = "NASA: ISS live views of Earth";
      demo.stream.link_resolved_at = new Date(now() - 40 * 60_000).toISOString();
    }
    if (scenario === "highdetail" || scenario === "highdetail-down") {
      demo.stream.detail = "high";
      demo.stream.detail_in_effect = scenario === "highdetail" ? "high" : "standard";
    }
    if (scenario.startsWith("picture")) {
      // Picture size (docs/models.md): what the server reports for a stream with its own choice.
      const choice = scenario === "picture" ? 896 : scenario === "picture-beyond" ? 1280 : scenario === "picture-capped" ? 1920 : 896;
      demo.stream.frame_max_side = choice;
      demo.stream.frame_side_in_effect = scenario === "picture-capped" ? 896 : choice;
      demo.stream.frame_side_notes =
        scenario === "picture-beyond" ? ["beyond_model_input"] : scenario === "picture-capped" ? ["capped_by_operator"] : [];
      demo.stream.detail_in_effect = "standard";
    }
    if (scenario === "highdetail-down") {
      // The High detail server stopped answering: the stream runs on the standard server.
      demo.state = "degraded";
      demo.reason = "the High detail server is not answering";
      demo.reasonCode = "high_detail_unavailable";
      demo.reasonDetail = "The High detail server is not answering; this stream is running on the standard server.";
      demo.notes = [{ code: "high_detail_unavailable", text: "Answers come from the standard server until the High detail server answers again." }];
    }
    // Engine reasons (docs/api.md): each runs and answers; the line under the picture says why, quietly.
    if (scenario === "disk-full") {
      demo.state = "degraded";
      demo.reason = "data disk full: frames are not being kept";
      demo.reasonCode = "disk_full";
      demo.reasonDetail =
        "The data disk is full (0.2 GB free of 500 GB): new frames are skipped, so new events have no picture. The analysis goes on; frames are kept again as soon as there is space.";
      demo.notes = [];
    }
    if (scenario === "database-down") {
      demo.state = "degraded";
      demo.reason = "the database is not answering";
      demo.reasonCode = "database_down";
      demo.reasonDetail =
        "The database is not answering. Answers keep coming. 3 alerts are held in memory and will be written when it is back (0 lost). If Open-Span-03 restarts before that, held alerts are lost.";
    }
    if (scenario === "fast-slow") {
      demo.state = "degraded";
      demo.reason = "the decision model is slow";
      demo.reasonCode = "fast_endpoint_slow";
      demo.reasonDetail = "The decision model missed its deadline for several readings in a row; some are skipped until it keeps up.";
    }
    if (scenario === "restarting") {
      demo.state = "degraded";
      demo.reason = "beat restarting";
      demo.reasonCode = "beat_restarting";
      demo.reasonDetail = "The reading step stopped and is restarting.";
    }
    if (scenario === "deep-slow") {
      demo.state = "degraded";
      demo.reason = "deep endpoint slow: changes are not confirmed";
      demo.reasonCode = "deep_endpoint_slow";
      demo.reasonDetail = "The deep model answered too slowly, so some changes stand unconfirmed; answers from the fast model continue.";
    }
    if (scenario === "unknown") {
      // The first yes/no ask lost its readings 16 s before the head: its state is `unknown`.
      const first = demo.asks[0];
      const script = first ? demo.script.get(first.id) : undefined;
      if (script) script.blindFromMs = offset - 16_000;
    }
    if (scenario === "paused") {
      demo.frozenHead = offset;
      demo.state = "paused";
      demo.reason = "the fast endpoint is down";
      demo.reasonCode = "fast_endpoint_down";
      demo.reasonDetail = "The decision model is not answering.";
    }
  }

  async function ready(): Promise<void> {
    if (latency > 0) await sleep(latency);
    if (scenario === "error") {
      throw new ApiError({ status: 0, code: "network.unreachable", title: "Cannot reach the server" });
    }
  }

  function streamOf(streamId: string): MockStream {
    const s = streams.get(streamId);
    if (!s) throw notFound("stream");
    return s;
  }

  function runOf(runId: string): MockStream {
    const s = runs.get(runId);
    if (!s) throw notFound("run");
    return s;
  }

  function statusOf(s: MockStream): StreamStatus {
    const enabled = activeScripts(s);
    const demand = enabled.reduce((sum, a) => sum + a.spec.cadence_hz, 0);
    const running = s.state === "running";
    return {
      stream_id: s.stream.id,
      run_id: s.run.id,
      mode: s.run.mode,
      state: s.state,
      reason: s.reason,
      stats: {},
      source_kind: s.stream.kind,
      followable: s.run.mode === "live" && s.state !== "stopped" && s.state !== "failed",
      reason_code: s.reasonCode,
      detail: s.reasonDetail,
      raw:
        s.state === "degraded" && s.reasonCode === "high_detail_unavailable"
          ? "Connection refused: http://fast-hd:8105/health"
          : s.reasonCode === "disk_full"
            ? "OSError: [Errno 28] No space left on device"
            : null,
      notes: s.notes,
      image_detail: s.stream.detail ?? "standard",
      image_detail_in_effect: s.stream.detail_in_effect ?? "standard",
      frame_side_in_effect: scenario === "picture-camera" ? 640 : (s.stream.frame_side_in_effect ?? 448),
      frame_side_notes: scenario === "picture-camera" ? ["source_smaller"] : (s.stream.frame_side_notes ?? []),
      demand_hz: demand,
      effective_hz: running ? 1000 / BEAT_MS : 0,
      answers_hz: running ? demand : 0,
      capacity_hz: 12,
      // What holds the reading rate down (docs/api.md, capacity): only `model` is an overload.
      limited_by: scenario === "limited-source" ? "source" : scenario === "limited-scene" ? "scene" : scenario === "limited-model" ? "model" : "cadence",
      source_hz: scenario === "limited-source" ? 0.8 : 5,
      carried_hz: scenario === "limited-scene" ? 1.5 : 0,
      healthy: s.state === "running",
      dropped_rows: 0,
      head_ms: head(s),
    };
  }

  function activeScripts(s: MockStream): ScriptAsk[] {
    return s.asks.filter((a) => a.enabled).flatMap((a) => s.script.get(a.id) ?? []);
  }

  function beatAt(s: MockStream, t: number, withLoc: boolean): BeatMessage {
    const scripts = activeScripts(s).filter((a) => a.createdAt <= t);
    const asks = scripts.map((a) => decisionAt(a, t));
    const loc = withLoc
      ? scripts.flatMap((a) => {
          const l = localizationAt(a, t);
          return l ? [l] : [];
        })
      : [];
    const events = scripts.flatMap((a) => eventsIn(a, t - BEAT_MS, t));
    const evaluated = asks.filter((a) => !a.carried).length;
    return { type: "beat", t_ms: t, effective_hz: scripts.length ? evaluated * (1000 / BEAT_MS) / Math.max(1, scripts.length) : 0, asks, loc, events };
  }

  const frameCache = new Map<number, string>();
  let canvas: HTMLCanvasElement | null = null;

  const api: WatchApi & { scenario: MockScenario } = {
    scenario,

    async listStreams() {
      await ready();
      return [...streams.values()].map((s) => s.stream).reverse();
    },

    async getStream(streamId) {
      await ready();
      return streamOf(streamId).stream;
    },

    async createStream(body: StreamCreate) {
      await ready();
      let mediaUrl: string | null = null;
      if (body.upload_id) {
        const file = uploads.get(body.upload_id);
        if (!file) throw notFound("upload");
        mediaUrl = typeof URL.createObjectURL === "function" ? URL.createObjectURL(file) : null;
      }
      return addStream(body.name, body.kind, mediaUrl, 0).stream;
    },

    async updateStream(streamId, patch) {
      await ready();
      const s = streamOf(streamId);
      if (patch.name) s.stream.name = patch.name;
      if (patch.detail) {
        // Like a server with a High detail server set up: the setting is in effect at once.
        s.stream.detail = patch.detail;
        s.stream.detail_in_effect = scenario === "highdetail" || scenario === "highdetail-down" ? patch.detail : "standard";
      }
      if ("retention_days" in patch) {
        if (patch.retention_days !== null && patch.retention_days !== undefined && (patch.retention_days < 1 || patch.retention_days > 36500)) {
          throw new ApiError({ status: 422, code: "request.invalid", title: "Invalid request", detail: "retention_days must be from 1 to 36500" });
        }
        // Like the server: a shorter setting (or one where it kept everything) waits a cooling-off;
        // raising or clearing it ends one.
        const next = patch.retention_days ?? null;
        const was = s.stream.retention_days;
        if (next !== was) {
          const shorter = next !== null && (was === null || next < was);
          s.stream.retention_hold_until = shorter ? new Date(Date.now() + 24 * 3_600_000).toISOString() : null;
          s.stream.retention_held_days = shorter ? was : null;
        }
        s.stream.retention_days = next;
      }
      if ("frame_max_side" in patch) {
        // Like a server with no cap: the choice is what a start would use. A running run keeps its own size.
        s.stream.frame_max_side = patch.frame_max_side ?? null;
        s.stream.frame_side_in_effect = patch.frame_max_side ?? 448;
        s.stream.frame_side_notes = (patch.frame_max_side ?? 448) >= 1280 ? ["beyond_model_input"] : [];
      }
      return { ...s.stream };
    },

    async deleteStream(streamId) {
      await ready();
      const s = streamOf(streamId);
      streams.delete(streamId);
      runs.delete(s.run.id);
      if (s.mediaUrl?.startsWith("blob:")) URL.revokeObjectURL(s.mediaUrl);
    },

    async upload(file: File): Promise<Upload> {
      await ready();
      const uploadId = id("u");
      uploads.set(uploadId, file);
      return { id: uploadId, filename: file.name, size: file.size, content_type: file.type || "application/octet-stream" };
    },

    async discardUpload(uploadId) {
      await ready();
      if (!uploads.delete(uploadId)) throw notFound("upload");
    },

    async listRuns(streamId) {
      await ready();
      return [streamOf(streamId).run];
    },

    async getRun(runId) {
      await ready();
      const s = runs.get(runId);
      if (!s) throw new ApiError({ status: 404, code: "not_found", title: "Not found", detail: `run ${runId}` });
      return { ...s.run, source_kind: s.stream.kind, kept_from_ms: null, kept_from: null };
    },

    async getStatus(streamId): Promise<StreamStatus> {
      await ready();
      return statusOf(streamOf(streamId));
    },

    async startStream(streamId) {
      await ready();
      const s = streamOf(streamId);
      s.state = "running";
      s.reason = null;
      s.reasonCode = null;
      s.reasonDetail = null;
      return statusOf(s);
    },

    async stopStream(streamId) {
      await ready();
      const s = streamOf(streamId);
      s.frozenHead = head(s);
      s.state = "stopped";
      s.reason = "stopped by the user";
      s.reasonCode = "stopped";
      s.reasonDetail = "Stopped by the user.";
      return statusOf(s);
    },

    async listAsks(streamId, _signal, includeArchived = false) {
      await ready();
      return [...streamOf(streamId).asks].filter((a) => includeArchived || a.archived !== true).sort((a, b) => a.position - b.position);
    },

    async createAsk(streamId, body: AskCreate) {
      await ready();
      const s = streamOf(streamId);
      return addAsk(s, body, head(s) + BEAT_MS);
    },

    async updateAsk(streamId, askId, patch: AskPatch) {
      await ready();
      const s = streamOf(streamId);
      const index = s.asks.findIndex((a) => a.id === askId);
      const current = s.asks[index];
      if (!current) throw notFound("ask");
      // Archiving switches the ask off and keeps everything it read; bringing it back leaves it off.
      const next: Ask = {
        ...current,
        ...patch,
        ...(patch.archived === true ? { enabled: false, archived_at: new Date().toISOString() } : {}),
        ...(patch.archived === false ? { archived_at: null } : {}),
      };
      s.asks[index] = next;
      const script = s.script.get(askId);
      if (script) {
        const specChanged = patch.spec !== undefined && patch.spec !== current.spec;
        s.script.set(askId, {
          ...script,
          enabled: next.enabled,
          spec: next.spec ?? script.spec,
          createdAt: specChanged ? head(s) + BEAT_MS : script.createdAt,
        });
      }
      return next;
    },

    async deleteAsk(streamId, askId) {
      await ready();
      const s = streamOf(streamId);
      s.asks = s.asks.filter((a) => a.id !== askId);
      s.script.delete(askId);
    },

    async compileAsk(body): Promise<CompileResult> {
      await ready();
      await sleep(Math.min(400, latency * 2));
      const question = body.question.trim();
      if (!question) {
        throw new ApiError({ status: 422, code: "request.invalid", title: "Invalid request", detail: "question is empty" });
      }
      const spec = heuristicCompile(question);
      return {
        spec,
        source: "heuristic",
        warnings: ["the mock compiles from the wording alone"],
        preview: previewLine(spec),
      };
    },

    async getDecisions(runId, query: DecisionQuery): Promise<DecisionPage> {
      await ready();
      const s = runOf(runId);
      const to = Math.min(query.to_ms, head(s));
      const from = Math.max(0, query.from_ms);
      const beats = Math.max(0, Math.floor((to - from) / BEAT_MS));
      const step = query.max_points && beats > query.max_points ? Math.ceil(beats / query.max_points) * BEAT_MS : BEAT_MS;
      const series: DecisionSeries[] = activeScripts(s).map((a) => {
        const out: DecisionSeries = { ask_id: a.id, t_ms: [], answer: [], confidence: [], carried: [] };
        const start = Math.ceil(Math.max(from, a.createdAt) / step) * step;
        for (let t = start; t <= to; t += step) {
          const d = decisionAt(a, t);
          out.t_ms.push(t);
          out.answer.push(d.answer);
          out.confidence.push(d.confidence);
          out.carried.push(step === BEAT_MS ? d.carried : false);
        }
        return out;
      });
      return { run_id: runId, from_ms: from, to_ms: to, step_ms: step === BEAT_MS ? 0 : step, series };
    },

    async runHead(runId) {
      await ready();
      return head(runOf(runId));
    },

    async getEvents(runId, query: DecisionQuery): Promise<EventRecord[]> {
      await ready();
      const s = runOf(runId);
      const to = Math.min(query.to_ms, head(s));
      return activeScripts(s)
        .flatMap((a) => eventsIn(a, query.from_ms - 1, to))
        .sort((x, y) => x.t_ms - y.t_ms)
        .map((e) => ({
          id: e.id,
          run_id: runId,
          ask_id: e.ask_id,
          kind: e.kind,
          from_state: null,
          to_state: e.to,
          start_ms: e.t_ms,
          end_ms: null,
          confirmed: null,
          frame_id: null,
          acknowledged: false,
        }));
    },

    mediaUrl(streamId) {
      return streams.get(streamId)?.mediaUrl ?? null;
    },

    frameUrl(runId, tMs) {
      const s = runs.get(runId);
      if (!renderFrames || !s || s.stream.kind === "file") return "";
      const beat = Math.floor(tMs / BEAT_MS);
      const cached = frameCache.get(beat);
      if (cached) return cached;
      canvas ??= document.createElement("canvas");
      canvas.width = FRAME_W;
      canvas.height = FRAME_H;
      const ctx = canvas.getContext("2d");
      if (!ctx) return "";
      drawScene(ctx, beat * BEAT_MS, activeScripts(s));
      const url = canvas.toDataURL("image/jpeg", 0.8);
      frameCache.set(beat, url);
      if (frameCache.size > 150) {
        const oldest = frameCache.keys().next().value;
        if (oldest !== undefined) frameCache.delete(oldest);
      }
      return url;
    },

    connectRun(runId, sinceMs, handlers: RunSocketHandlers): RunSocket {
      let closed = false;
      let interval: ReturnType<typeof setInterval> | undefined;
      const s = runs.get(runId);
      const opener = setTimeout(() => {
        if (closed) return;
        if (!s || scenario === "offline") {
          closed = true;
          handlers.onClose(1006);
          return;
        }
        handlers.onOpen();
        handlers.onMessage({ type: "status", ...statusOf(s) });
        let last = sinceMs ?? head(s);
        const pump = () => {
          if (closed) return;
          const h = head(s);
          const first = Math.max(last + BEAT_MS, h - MAX_BACKLOG_BEATS * BEAT_MS);
          for (let t = first; t <= h; t += BEAT_MS) handlers.onMessage(beatAt(s, t, t === h));
          last = Math.max(last, h);
        };
        pump();
        interval = setInterval(pump, BEAT_MS);
      }, Math.max(10, latency / 2));
      return {
        close: () => {
          closed = true;
          clearTimeout(opener);
          clearInterval(interval);
        },
      };
    },
  };
  return api;
}
