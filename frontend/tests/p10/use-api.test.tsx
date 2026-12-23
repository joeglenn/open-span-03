/* useApi: a refresh that fails keeps what is shown and says so; the next poll waits for the answer. */
import { act, renderHook, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api/client";
import { useApi } from "@/lib/api/useApi";
import { FAKE_STATUS, fakeProblem, p5Routes } from "@/stories/fixtures/fakeApi";

import { mockApi, renderApp } from "../helpers";

const wait = (ms: number) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
const failure = (status: number, code: string) => new ApiError({ status, code, title: code });

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("a refresh that fails", () => {
  it.each([
    [0, "network.unreachable"],
    [500, "server.error"],
    [429, "rate.limited"],
  ])("%i %s keeps the data and stands beside it until the next good answer", async (status, code) => {
    let answer: () => Promise<string> = () => Promise.resolve("one");
    const load = () => answer();
    const { result } = renderHook(() => useApi(load, { pollMs: 1000 }));
    await wait(0);
    answer = () => Promise.reject(failure(status, code));
    await wait(1000);
    expect(result.current).toMatchObject({ state: "ready", data: "one", refreshError: { code } });
    answer = () => Promise.resolve("two");
    await wait(1000);
    expect(result.current).toMatchObject({ state: "ready", data: "two" });
    expect(result.current).not.toHaveProperty("refreshError");
  });

  it.each([
    [401, "auth.required"],
    [403, "auth.forbidden"],
    [404, "resource.not_found"],
  ])("%i %s is an answer about the thing itself: the data goes", async (status, code) => {
    let answer: () => Promise<string> = () => Promise.resolve("one");
    const load = () => answer();
    const { result } = renderHook(() => useApi(load, { pollMs: 1000 }));
    await wait(0);
    answer = () => Promise.reject(failure(status, code));
    await wait(1000);
    expect(result.current).toMatchObject({ state: "error", error: { code } });
  });

  it("another `load` never shows the data of the one before", async () => {
    const good = () => Promise.resolve("first");
    const bad = () => Promise.reject(failure(500, "server.error"));
    const { result, rerender } = renderHook(({ load }: { load: () => Promise<string> }) => useApi(load), { initialProps: { load: good } });
    await wait(0);
    expect(result.current).toMatchObject({ state: "ready", data: "first" });
    rerender({ load: bad });
    expect(result.current.state).toBe("loading");
    await wait(0);
    expect(result.current).toMatchObject({ state: "error", error: { code: "server.error" } });
  });
});

describe("pages after a refresh that failed", () => {
  function serve() {
    const down = { status: false, monitors: false, unreachable: false };
    const base = p5Routes("data");
    mockApi((method, url, body) => {
      if (url.endsWith("/system/status")) return down.status ? { status: 500, body: fakeProblem(500, "server.error", "Server error") } : { status: 200, body: FAKE_STATUS };
      if (url.endsWith("/api/v1/monitors") && down.monitors) return { status: 500, body: fakeProblem(500, "server.error", "Server error") };
      return base(method, url, body);
    });
    const answered = globalThis.fetch;
    vi.stubGlobal("fetch", (input: string, init?: RequestInit) => (down.unreachable ? Promise.reject(new TypeError("failed")) : answered(input, init)));
    return down;
  }

  it("the server is gone: the list stays, the notice says so and the header's pill claims nothing", async () => {
    const down = serve();
    renderApp("/monitors");
    await wait(50);
    down.unreachable = true;
    await wait(16_000);
    expect(screen.getAllByTestId("monitor-row").length).toBeGreaterThan(0);
    expect(screen.getAllByTestId("notice-offline")).toHaveLength(1);
    expect(screen.getByTestId("notice-offline")).toHaveTextContent("Cannot reach Open-Span-03");
    expect(screen.getByRole("link", { name: /Status unavailable/ })).toBeInTheDocument();
  });

  it("only this page's list fails: the list stays with a note and a way to try again", async () => {
    const down = serve();
    renderApp("/monitors");
    await wait(50);
    down.monitors = true;
    await wait(5_100);
    expect(screen.getAllByTestId("monitor-row").length).toBeGreaterThan(0);
    expect(screen.getByTestId("notice-refresh")).toHaveTextContent("may be out of date");
    down.monitors = false;
    act(() => {
      screen.getByRole("button", { name: "Try again" }).click();
    });
    await wait(50);
    expect(screen.queryByTestId("notice-refresh")).toBeNull();
  });

  it("the system status fails: not taken for a model that is down", async () => {
    const down = serve();
    renderApp("/monitors");
    await wait(50);
    down.status = true;
    await wait(16_000);
    expect(screen.queryByTestId("notice-paused")).toBeNull();
    expect(screen.getByRole("link", { name: /Status unavailable/ })).toBeInTheDocument();
  });
});

describe("the poll timer", () => {
  it("an answer slower than the interval arrives, and the next request waits for it", async () => {
    let started = 0;
    let aborted = 0;
    const load = (signal: AbortSignal) =>
      new Promise<number>((resolve) => {
        const n = ++started;
        let open = true;
        setTimeout(() => {
          open = false;
          resolve(n);
        }, 6000);
        signal.addEventListener("abort", () => {
          if (open) aborted++;
        });
      });
    const { result } = renderHook(() => useApi(load, { pollMs: 5000 }));
    for (let i = 0; i < 25; i++) await wait(500);
    expect(result.current).toMatchObject({ state: "ready", data: 1 });
    expect({ started, aborted }).toEqual({ started: 2, aborted: 0 }); // 0 s, then 6 s + 5 s
  });

  it("goes on after a failed request", async () => {
    let started = 0;
    const load = () => {
      started++;
      return Promise.reject(failure(500, "server.error"));
    };
    renderHook(() => useApi(load, { pollMs: 1000 }));
    for (let i = 0; i < 7; i++) await wait(500);
    expect(started).toBe(4);
  });
});

describe("a poll request that never settles", () => {
  const silent = () => new Promise<string>(() => undefined);

  it("is given up after a minute: the data stays, marked, and polling goes on", async () => {
    let started = 0;
    const signals: AbortSignal[] = [];
    const load = (signal: AbortSignal) => {
      signals.push(signal);
      return ++started === 2 ? silent() : Promise.resolve(`v${String(started)}`);
    };
    const { result } = renderHook(() => useApi(load, { pollMs: 5000 }));
    await wait(0);
    await wait(5000); // on its own: the second request starts when this step has rendered
    expect(started).toBe(2);
    await wait(59_000);
    expect(result.current).not.toHaveProperty("refreshError");
    expect(signals[1]?.aborted).toBe(false);
    await wait(1000);
    expect(result.current).toMatchObject({ state: "ready", data: "v1", refreshError: { code: "network.unreachable" } });
    expect(signals[1]?.aborted).toBe(true); // its connection is free again
    await wait(5000);
    expect(result.current).toMatchObject({ state: "ready", data: "v3" });
    expect(result.current).not.toHaveProperty("refreshError");
  });

  it("an answer that takes most of the minute still arrives", async () => {
    const load = () =>
      new Promise<string>((resolve) => {
        setTimeout(() => {
          resolve("slow");
        }, 55_000);
      });
    const { result } = renderHook(() => useApi(load, { pollMs: 5000 }));
    await wait(55_000);
    expect(result.current).toMatchObject({ state: "ready", data: "slow" });
    await wait(10_000); // the limit of the first request is gone with it
    expect(result.current).not.toHaveProperty("refreshError");
  });

  it("a page that is loaded once has no limit", async () => {
    const { result } = renderHook(() => useApi(silent));
    await wait(120_000);
    expect(result.current.state).toBe("loading");
  });
});
