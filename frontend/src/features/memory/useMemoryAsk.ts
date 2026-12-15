import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError } from "@/lib/api/client";
import { postEventStream } from "@/lib/api/sse";
import type { MemoryAskBody, MemoryCitation } from "@/lib/api/types";

export type AskPhase = "idle" | "waiting" | "streaming" | "done" | "no_evidence" | "busy" | "error";

export type AskState = {
  phase: AskPhase;
  question: string;
  /** `model`: the deep model wrote it; `extractive`: no deep model, the evidence is quoted. */
  mode: string | null;
  citations: MemoryCitation[];
  text: string;
  error: ApiError | null;
};

const EMPTY: AskState = { phase: "idle", question: "", mode: null, citations: [], text: "", error: null };

/** Reduces one server-sent event into the answer (exported for tests). */
export function applyAskEvent(state: AskState, event: string, data: string): AskState {
  let payload: Record<string, unknown>;
  try {
    payload = JSON.parse(data) as Record<string, unknown>;
  } catch {
    return state;
  }
  switch (event) {
    case "citations":
      return {
        ...state,
        phase: "streaming",
        mode: typeof payload.mode === "string" ? payload.mode : null,
        citations: Array.isArray(payload.citations) ? (payload.citations as MemoryCitation[]) : [],
      };
    case "chunk":
      return { ...state, phase: "streaming", text: state.text + (typeof payload.text === "string" ? payload.text : "") };
    case "done":
      return { ...state, phase: "done" };
    default:
      return state;
  }
}

/** "Ask the past": POST /memory/ask, read as server-sent events. */
export function useMemoryAsk() {
  const [state, setState] = useState<AskState>(EMPTY);
  const controller = useRef<AbortController | null>(null);

  useEffect(
    () => () => {
      controller.current?.abort();
    },
    [],
  );

  const ask = useCallback(async (body: MemoryAskBody) => {
    controller.current?.abort();
    const c = new AbortController();
    controller.current = c;
    setState({ ...EMPTY, phase: "waiting", question: body.question });
    try {
      await postEventStream(
        "/api/v1/memory/ask",
        body,
        (e) => {
          if (!c.signal.aborted) setState((s) => applyAskEvent(s, e.event, e.data));
        },
        c.signal,
      );
      // A stream that ends without `done` still ends: keep what came.
      if (!c.signal.aborted) setState((s) => (s.phase === "done" ? s : { ...s, phase: "done" }));
    } catch (error) {
      if (c.signal.aborted) return;
      if (error instanceof ApiError && error.code === "memory.no_evidence") {
        setState((s) => ({ ...s, phase: "no_evidence", error }));
      } else if (error instanceof ApiError && error.code === "memory.busy") {
        // The answers that may run at once share the deep model with the streams' checks.
        setState((s) => ({ ...s, phase: "busy", error }));
      } else {
        setState((s) => ({
          ...s,
          phase: "error",
          error: error instanceof ApiError ? error : new ApiError({ status: 0, code: "client.error", title: "Something went wrong" }),
        }));
      }
    }
  }, []);

  const stop = useCallback(() => {
    controller.current?.abort();
    setState((s) => (s.phase === "streaming" || s.phase === "waiting" ? { ...s, phase: "done" } : s));
  }, []);

  const reset = useCallback(() => {
    controller.current?.abort();
    setState(EMPTY);
  }, []);

  return { state, ask, stop, reset };
}
