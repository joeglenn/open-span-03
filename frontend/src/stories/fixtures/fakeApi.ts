/*
 * A canned API for the stories and the component tests of the Phase 4-5 pages: a route
 * function (method, url, body) -> reply, and `installFakeFetch` that swaps
 * `window.fetch` for it (stories; tests use tests/helpers.tsx's mockApi with the same
 * routes).
 */
import { SAMPLE_CAMERA_TEMPLATES } from "./camera-templates-data";
import { SAMPLE_RUNS, SAMPLE_STATUS, SAMPLE_TEMPLATES } from "./p7-data";
import {
  SAMPLE_DELIVERIES,
  SAMPLE_EVENTS,
  SAMPLE_HITS,
  SAMPLE_MONITORS,
  SAMPLE_STREAMS,
  SAMPLE_TOKENS,
  SAMPLE_WEBHOOKS,
} from "./p5-data";

export type FakeReply = { status: number; body?: unknown; headers?: Record<string, string>; delayMs?: number; text?: string };
export type FakeRoute = (method: string, url: string, body: unknown) => FakeReply | undefined;

export function fakeProblem(status: number, code: string, title: string, detail?: string, extra: Record<string, unknown> = {}) {
  return { type: `urn:openspan03:problem:${code}`, title, status, code, ...(detail ? { detail } : {}), ...extra };
}

export const FAKE_STATUS = {
  version: "1.2.0",
  endpoints: [
    { name: "fast", configured: true, state: "ready" },
    { name: "deep", configured: true, state: "ready" },
    { name: "perception", configured: true, state: "ready" },
    { name: "embed", configured: true, state: "ready" },
  ],
};

export type FakeScenario = "data" | "empty" | "error" | "paused" | "loading";

/** Every route the new pages read, answered from the sample data (or per scenario). */
export function p5Routes(scenario: FakeScenario = "data"): FakeRoute {
  const empty = scenario === "empty";
  return (method, url) => {
    const path = url.replace(/^https?:\/\/[^/]+/, "").split("?")[0] ?? "";
    if (scenario === "loading" && !path.endsWith("/system/status")) return { status: 200, body: {}, delayMs: 3_600_000 };
    if (path.endsWith("/system/status")) {
      if (scenario === "paused") {
        return { status: 200, body: { ...FAKE_STATUS, endpoints: FAKE_STATUS.endpoints.map((e) => (e.name === "fast" ? { ...e, state: "down" } : e)) } };
      }
      return { status: 200, body: FAKE_STATUS };
    }
    if (path.endsWith("/auth/me")) return { status: 200, body: { id: "u1", username: "admin", via: "session" } };
    if (scenario === "error") return { status: 503, body: fakeProblem(503, "service.unavailable", "The server is not ready") };
    if (method !== "GET") return undefined;
    if (path === "/api/v1/camera-templates") return { status: 200, body: empty ? [] : SAMPLE_CAMERA_TEMPLATES };
    if (path === "/api/v1/templates") return { status: 200, body: empty ? [] : SAMPLE_TEMPLATES };
    const status = /^\/api\/v1\/streams\/([^/]+)\/status$/.exec(path);
    if (status) return { status: 200, body: SAMPLE_STATUS[status[1] ?? ""] ?? { stream_id: status[1], run_id: null, mode: null, state: "idle", reason: null, reason_code: null, detail: null, raw: null, notes: [], source_kind: null, followable: false, stats: {}, demand_hz: 0, effective_hz: 0, answers_hz: 0, capacity_hz: null, dropped_rows: 0, head_ms: 0 } };
    const runs = /^\/api\/v1\/streams\/([^/]+)\/runs$/.exec(path);
    if (runs) return { status: 200, body: SAMPLE_RUNS[runs[1] ?? ""] ?? [] };
    if (path === "/api/v1/streams") return { status: 200, body: empty ? [] : SAMPLE_STREAMS };
    if (path === "/api/v1/monitors") return { status: 200, body: empty ? [] : SAMPLE_MONITORS };
    if (path === "/api/v1/events") return { status: 200, body: { items: empty ? [] : SAMPLE_EVENTS, next_cursor: null } };
    if (path === "/api/v1/memory/search") return { status: 200, body: { query: "van", items: empty ? [] : SAMPLE_HITS } };
    if (path === "/api/v1/tokens") return { status: 200, body: empty ? [] : SAMPLE_TOKENS };
    if (path === "/api/v1/webhooks") return { status: 200, body: empty ? [] : SAMPLE_WEBHOOKS };
    if (path === "/api/v1/dead-letters") {
      return { status: 200, body: { items: empty ? [] : SAMPLE_DELIVERIES.filter((d) => d.status === "failed"), next_cursor: null } };
    }
    if (/\/api\/v1\/webhooks\/[^/]+\/deliveries$/.test(path)) return { status: 200, body: { items: empty ? [] : SAMPLE_DELIVERIES, next_cursor: null } };
    return undefined;
  };
}

/** Replaces window.fetch with `route` (unknown routes: 404 problem). Returns the restore function. */
export function installFakeFetch(route: FakeRoute): () => void {
  const real = window.fetch.bind(window);
  window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    if (!url.includes("/api/")) return real(input, init);
    const method = init?.method ?? "GET";
    const body: unknown = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
    const reply = route(method, url, body) ?? { status: 404, body: fakeProblem(404, "resource.not_found", "Not found") };
    if (reply.delayMs) await new Promise((resolve) => setTimeout(resolve, reply.delayMs));
    const problem = reply.status >= 400;
    return new Response(reply.status === 204 ? null : (reply.text ?? JSON.stringify(reply.body ?? {})), {
      status: reply.status,
      headers: { "Content-Type": problem ? "application/problem+json" : "application/json", ...reply.headers },
    });
  };
  return () => {
    window.fetch = real;
  };
}
