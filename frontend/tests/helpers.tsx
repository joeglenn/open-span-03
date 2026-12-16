import { render } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter } from "react-router";
import { vi } from "vitest";

import { App } from "@/app/App";

type Reply = { status: number; body?: unknown; headers?: Record<string, string>; text?: string };
export type Route = (method: string, url: string, body: unknown) => Reply | undefined;

export function problem(status: number, code: string, title: string, detail?: string) {
  return { type: `urn:openspan03:problem:${code}`, title, status, code, ...(detail ? { detail } : {}) };
}

/** Replace fetch with a router of canned replies; returns the mock to inspect calls. */
export function mockApi(route: Route) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    const method = init?.method ?? "GET";
    const body: unknown =
      typeof init?.body === "string" ? JSON.parse(init.body) : init?.body instanceof FormData ? Object.fromEntries(init.body.entries()) : undefined;
    const reply = route(method, url, body) ?? { status: 404, body: problem(404, "resource.not_found", "Not found") };
    const isProblem = reply.status >= 400;
    await Promise.resolve();
    return new Response(reply.status === 204 ? null : (reply.text ?? JSON.stringify(reply.body ?? {})), {
      status: reply.status,
      headers: {
        "Content-Type": isProblem ? "application/problem+json" : "application/json",
        ...reply.headers,
      },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

export const ME = { id: "u1", username: "admin", via: "session" as const };
export const STATUS = {
  version: "1.1.2",
  endpoints: [
    { name: "fast" as const, configured: true, state: "ready" as const },
    { name: "deep" as const, configured: true, state: "unknown" as const },
    { name: "perception" as const, configured: false, state: "unknown" as const },
    { name: "embed" as const, configured: false, state: "unknown" as const },
  ],
};

export function renderApp(at: string) {
  return renderAt(<App />, at);
}

export function renderAt(ui: ReactElement, at: string) {
  return render(<MemoryRouter initialEntries={[at]}>{ui}</MemoryRouter>);
}
