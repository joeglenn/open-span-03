/*
 * The Watch API over HTTP and WebSocket, on the routes in
 * docs/design/watch-api-contract.md. Not selected yet (the backend routes do not
 * exist); `index.ts` switches to it with one line once they do. The paths are not in
 * docs/openapi.json yet, so this uses fetch directly with the shared error mapping.
 */
import { ApiError, toApiError } from "@/lib/api/client";

import type { DecisionQuery, RunSocketHandlers, WatchApi } from "./WatchApi";
import type { RunMessage } from "./types";

const BASE = "/api/v1";

async function call<T>(method: string, path: string, init: { body?: unknown; signal?: AbortSignal | undefined; form?: FormData } = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json, application/problem+json" };
  const request: RequestInit = { method, headers, credentials: "same-origin" };
  if (init.signal) request.signal = init.signal;
  if (init.form) request.body = init.form;
  else if (init.body !== undefined) {
    headers["Content-Type"] = "application/json";
    request.body = JSON.stringify(init.body);
  }
  let response: Response;
  try {
    response = await fetch(`${BASE}${path}`, request);
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === "AbortError") throw cause;
    throw new ApiError({ status: 0, code: "network.unreachable", title: "Cannot reach the server" });
  }
  if (!response.ok) throw await toApiError(response);
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

const enc = encodeURIComponent;

function range(query: DecisionQuery): string {
  const q = new URLSearchParams({ from_ms: String(query.from_ms), to_ms: String(query.to_ms) });
  if (query.max_points !== undefined) q.set("max_points", String(query.max_points));
  return q.toString();
}

export function createHttpWatchApi(): WatchApi {
  return {
    listStreams: (signal) => call("GET", "/streams", { signal }),
    getStream: (id, signal) => call("GET", `/streams/${enc(id)}`, { signal }),
    createStream: (body) => call("POST", "/streams", { body }),
    updateStream: (id, patch) => call("PATCH", `/streams/${enc(id)}`, { body: patch }),
    deleteStream: (id) => call("DELETE", `/streams/${enc(id)}`),
    upload: (file) => {
      const form = new FormData();
      form.append("file", file);
      return call("POST", "/uploads", { form });
    },
    discardUpload: (id) => call("DELETE", `/uploads/${enc(id)}`),
    listRuns: (id, signal) => call("GET", `/streams/${enc(id)}/runs`, { signal }),
    getRun: (runId, signal) => call("GET", `/runs/${enc(runId)}`, { signal }),
    getStatus: (id, signal) => call("GET", `/streams/${enc(id)}/status`, { signal }),
    startStream: (id) => call("POST", `/streams/${enc(id)}/start`),
    stopStream: (id) => call("POST", `/streams/${enc(id)}/stop`),
    listAsks: (id, signal, includeArchived = false) =>
      call("GET", `/streams/${enc(id)}/asks${includeArchived ? "?include_archived=true" : ""}`, { signal }),
    createAsk: (id, body) => call("POST", `/streams/${enc(id)}/asks`, { body }),
    updateAsk: (id, askId, patch) => call("PATCH", `/streams/${enc(id)}/asks/${enc(askId)}`, { body: patch }),
    deleteAsk: (id, askId) => call("DELETE", `/streams/${enc(id)}/asks/${enc(askId)}`),
    compileAsk: (body, signal) => call("POST", "/asks/compile", { body, signal }),
    getDecisions: (runId, query, signal) => call("GET", `/runs/${enc(runId)}/decisions?${range(query)}`, { signal }),
    // Without to_ms the server ends the range at the run's newest beat and says so.
    runHead: async (runId, signal) =>
      (await call<{ to_ms: number }>("GET", `/runs/${enc(runId)}/decisions?from_ms=0&max_points=1`, { signal })).to_ms,
    getEvents: (runId, query, signal) => call("GET", `/runs/${enc(runId)}/events?${range(query)}`, { signal }),
    mediaUrl: (id) => `${BASE}/streams/${enc(id)}/media`,
    // The server serves the frame of the nearest beat (200 ms, 5 fps): one URL per beat, so a
    // playhead moving in 100 ms steps reuses the cached picture instead of asking again.
    frameUrl: (runId, tMs) => `${BASE}/runs/${enc(runId)}/frame?t_ms=${Math.max(0, Math.round(tMs / 200) * 200)}`,
    connectRun: (runId, sinceMs, handlers: RunSocketHandlers) => {
      const origin = window.location.origin.replace(/^http/, "ws");
      const query = sinceMs === null ? "" : `?since_ms=${sinceMs}`;
      const ws = new WebSocket(`${origin}/ws/runs/${enc(runId)}${query}`);
      ws.onopen = () => {
        handlers.onOpen();
      };
      ws.onmessage = (event: MessageEvent<string>) => {
        try {
          handlers.onMessage(JSON.parse(event.data) as RunMessage);
        } catch {
          // A malformed message is dropped; the next beat carries the state again.
        }
      };
      ws.onclose = (event) => {
        handlers.onClose(event.code);
      };
      return {
        close: () => {
          ws.onclose = null;
          ws.close();
        },
      };
    },
  };
}
