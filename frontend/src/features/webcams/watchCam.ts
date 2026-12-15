import { api, ApiError } from "@/lib/api/client";
import { describeError } from "@/lib/api/messages";

import { freeName } from "./webcams";
import type { Webcam } from "./types";

export type StepState = "waiting" | "doing" | "done" | "failed";
export type Progress = {
  stream: { state: StepState; id?: string; name?: string; error?: string };
  asks: { question: string; state: StepState; error?: string }[];
  start: { state: StepState; error?: string };
};

export function initialProgress(questions: readonly string[]): Progress {
  return { stream: { state: "waiting" }, asks: questions.map((question) => ({ question, state: "waiting" as const })), start: { state: "waiting" } };
}

const line = (err: unknown): string => {
  const m = describeError(err);
  return m.detail ? `${m.title}. ${m.detail}` : m.title;
};

/**
 * "Watch this": create the stream (kind `http`, the cam's link as its address), add the chosen
 * questions one by one, then start watching. Nothing is rolled back when a step fails: the
 * progress says exactly what exists, and a later call can add the questions that failed
 * (`existing` carries the stream made the first time).
 */
export async function watchCam(
  cam: Webcam,
  questions: readonly Webcam["asks"][number][],
  options: { takenNames: readonly string[]; existing?: Progress; onProgress: (p: Progress) => void },
): Promise<Progress> {
  let progress: Progress = options.existing ?? initialProgress(questions.map((q) => q.question));
  const update = (change: (p: Progress) => Progress) => {
    progress = change(progress);
    options.onProgress(progress);
  };

  let streamId = progress.stream.id;
  if (!streamId) {
    update((p) => ({ ...p, stream: { state: "doing" } }));
    let name = freeName(cam.title, options.takenNames);
    for (let attempt = 0; attempt < 3 && !streamId; attempt++) {
      try {
        const created = await api.post("/api/v1/streams", { body: { name, kind: "http", uri: cam.link, cadence_preset: "balanced" } });
        streamId = created.id;
        update((p) => ({ ...p, stream: { state: "done", id: created.id, name } }));
      } catch (err) {
        if (err instanceof ApiError && err.code === "resource.conflict" && attempt < 2) {
          name = freeName(cam.title, [...options.takenNames, name]);
          continue;
        }
        update((p) => ({ ...p, stream: { state: "failed", error: line(err) } }));
        return progress;
      }
    }
    if (!streamId) return progress;
  }

  for (let i = 0; i < questions.length; i++) {
    const q = questions[i];
    if (!q || progress.asks[i]?.state === "done") continue;
    update((p) => ({ ...p, asks: p.asks.map((a, j) => (j === i ? { question: a.question, state: "doing" } : a)) }));
    try {
      await api.post("/api/v1/streams/{stream_id}/asks", { path: { stream_id: streamId }, body: { question: q.question, spec: q.spec, enabled: true } });
      update((p) => ({ ...p, asks: p.asks.map((a, j) => (j === i ? { question: a.question, state: "done" } : a)) }));
    } catch (err) {
      update((p) => ({ ...p, asks: p.asks.map((a, j) => (j === i ? { question: a.question, state: "failed", error: line(err) } : a)) }));
    }
  }

  if (progress.start.state !== "done") {
    update((p) => ({ ...p, start: { state: "doing" } }));
    try {
      await api.post("/api/v1/streams/{stream_id}/start", { path: { stream_id: streamId }, body: null });
      update((p) => ({ ...p, start: { state: "done" } }));
    } catch (err) {
      update((p) => ({ ...p, start: { state: "failed", error: line(err) } }));
    }
  }
  return progress;
}

export function allDone(p: Progress): boolean {
  return p.stream.state === "done" && p.asks.every((a) => a.state === "done") && p.start.state === "done";
}
