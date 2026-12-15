import { describe, expect, it, vi } from "vitest";

import { api, ApiError, setUnauthorizedHandler } from "@/lib/api/client";
import { describeError } from "@/lib/api/messages";

import { ME, mockApi, problem } from "./helpers";

describe("api client", () => {
  it("returns the typed JSON body", async () => {
    mockApi(() => ({ status: 200, body: ME }));
    const me = await api.get("/api/v1/auth/me");
    expect(me.username).toBe("admin");
  });

  it("sends JSON bodies with credentials", async () => {
    const fetchMock = mockApi(() => ({ status: 200, body: ME }));
    await api.post("/api/v1/auth/login", { body: { username: "admin", password: "x" } });
    const [url, init] = fetchMock.mock.calls[0] ?? [];
    expect(url).toBe("/api/v1/auth/login");
    expect(init?.method).toBe("POST");
    expect(init?.credentials).toBe("same-origin");
    expect(JSON.parse(init?.body as string)).toEqual({ username: "admin", password: "x" });
  });

  it("maps problem+json to an ApiError with its stable code", async () => {
    mockApi(() => ({ status: 401, body: problem(401, "auth.invalid_credentials", "Wrong credentials") }));
    const error = await api.post("/api/v1/auth/login", { body: { username: "admin", password: "x" } }).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 401, code: "auth.invalid_credentials" });
  });

  it("reads Retry-After on 429", async () => {
    mockApi(() => ({
      status: 429,
      body: problem(429, "auth.rate_limited", "Too many attempts", "too many attempts; try again in 30 s"),
      headers: { "Retry-After": "30" },
    }));
    const error = await api.post("/api/v1/auth/login", { body: { username: "admin", password: "x" } }).catch((e: unknown) => e);
    expect(error).toMatchObject({ code: "auth.rate_limited", retryAfterS: 30 });
    expect(describeError(error, "login")).toEqual({ title: "Too many attempts", detail: "Try again in 30 s." });
  });

  it("turns a network failure into network.unreachable", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new TypeError("Failed to fetch"))));
    const error = await api.get("/api/v1/auth/me").catch((e: unknown) => e);
    expect(error).toMatchObject({ status: 0, code: "network.unreachable" });
  });

  it("handles non-problem errors and 204", async () => {
    mockApi((method) =>
      method === "POST" ? { status: 204 } : { status: 502, body: "<html>bad gateway</html>" },
    );
    await expect(api.post("/api/v1/auth/logout")).resolves.toBeUndefined();
    await expect(api.get("/api/v1/auth/me")).rejects.toMatchObject({ status: 502, code: "http.502" });
  });

  it("fills path parameters", async () => {
    const fetchMock = mockApi(() => ({ status: 204 }));
    await api.delete("/api/v1/tokens/{token_id}", { path: { token_id: "a b" } });
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/v1/tokens/a%20b");
  });

  it("reports an ended session to the unauthorized handler", async () => {
    const onUnauthorized = vi.fn();
    setUnauthorizedHandler(onUnauthorized);
    mockApi(() => ({ status: 401, body: problem(401, "auth.required", "Sign in") }));
    await api.get("/api/v1/system/status").catch(() => undefined);
    expect(onUnauthorized).toHaveBeenCalledOnce();
    setUnauthorizedHandler(undefined);
  });
});
