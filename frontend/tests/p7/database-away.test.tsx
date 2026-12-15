import { act, render, screen } from "@testing-library/react";
import { useCallback } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ErrorBoundary } from "@/app/ErrorBoundary";
import { ApiError, api } from "@/lib/api/client";
import { useApi } from "@/lib/api/useApi";
import { isDatabaseAway, resetDatabaseAway, retryDelayMs } from "@/lib/api/databaseAway";
import { describeError } from "@/lib/api/messages";
import { FAKE_STATUS, p5Routes } from "@/stories/fixtures/fakeApi";

import { mockApi, problem, renderApp } from "../helpers";

afterEach(() => {
  resetDatabaseAway();
  vi.useRealTimers();
});

const AWAY = { status: 503, body: problem(503, "database.unavailable", "The database is not available"), headers: { "Retry-After": "5" } };

describe("database.unavailable", () => {
  it("is worded calmly and carries the Retry-After", () => {
    const error = new ApiError({ status: 503, code: "database.unavailable", title: "x", retryAfterS: 5 });
    expect(describeError(error).title).toBe("The database is not answering");
    expect(describeError(error).detail).toContain("trying again by itself");
    expect(retryDelayMs(5)).toBe(5000);
    expect(retryDelayMs(undefined)).toBe(5000);
    expect(retryDelayMs(0)).toBe(1000);
    expect(retryDelayMs(600)).toBe(30_000);
  });

  it("the client marks the app as away on the 503 and clears it on the next good answer", async () => {
    let up = false;
    mockApi((_m, url) => (url.endsWith("/system/status") ? (up ? { status: 200, body: FAKE_STATUS } : AWAY) : undefined));
    await expect(api.get("/api/v1/system/status")).rejects.toMatchObject({ code: "database.unavailable", retryAfterS: 5 });
    expect(isDatabaseAway()).toBe(true);
    up = true;
    await api.get("/api/v1/system/status");
    expect(isDatabaseAway()).toBe(false);
  });

  it("another call that works does not clear the notice: only the path that failed does", async () => {
    let monitorsUp = false;
    mockApi((_m, url) => {
      if (url.endsWith("/api/v1/monitors")) return monitorsUp ? { status: 200, body: [] } : AWAY;
      if (url.endsWith("/system/status")) return { status: 200, body: FAKE_STATUS };
      return undefined;
    });
    await expect(api.get("/api/v1/monitors")).rejects.toMatchObject({ code: "database.unavailable" });
    await api.get("/api/v1/system/status");
    expect(isDatabaseAway()).toBe(true);
    monitorsUp = true;
    await api.get("/api/v1/monitors");
    expect(isDatabaseAway()).toBe(false);
  });

  it("a page shows a calm state (not an alert) and loads by itself after the Retry-After", async () => {
    const base = p5Routes("data");
    let calls = 0;
    mockApi((m, url, b) => {
      if (url.endsWith("/api/v1/monitors")) {
        calls += 1;
        if (calls === 1) return AWAY;
      }
      return base(m, url, b);
    });
    vi.useFakeTimers({ shouldAdvanceTime: true });
    renderApp("/monitors");
    const notice = await screen.findByTestId("database-away");
    expect(notice).toHaveTextContent("trying again by itself");
    const state = await screen.findByText("Waiting for the database");
    expect(state.closest("[role=alert]")).toBeNull();
    expect(state.closest("[role=status]")).not.toBeNull();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5500);
    });
    expect((await screen.findAllByTestId("monitor-row")).length).toBeGreaterThan(0);
    expect(calls).toBeGreaterThanOrEqual(2);
    expect(screen.queryByTestId("database-away")).toBeNull();
  });

  it("a poll that meets the away database keeps the data on screen and asks again", async () => {
    let n = 0;
    mockApi((_m, url) => {
      if (!url.endsWith("/system/status")) return undefined;
      n += 1;
      return n === 2 ? AWAY : { status: 200, body: { ...FAKE_STATUS, version: `v${String(n)}` } };
    });
    function Probe() {
      const load = useCallback((signal: AbortSignal) => api.get("/api/v1/system/status", { signal }), []);
      const status = useApi(load, { pollMs: 1000 });
      return <p data-testid="probe">{status.state === "ready" ? status.data.version : status.state}</p>;
    }
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(<Probe />);
    expect(await screen.findByText("v1")).toBeVisible();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1200);
    });
    // The second answer was the 503: the first data is still shown, not an error.
    expect(screen.getByTestId("probe")).toHaveTextContent("v1");
    expect(isDatabaseAway()).toBe(true);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5500);
    });
    expect(await screen.findByText("v3")).toBeVisible();
    expect(isDatabaseAway()).toBe(false);
  });
});

describe("error boundary", () => {
  it("a page that throws while drawing becomes one plain panel; the shell survives", () => {
    const Boom = () => {
      throw new Error("boom");
    };
    const log = vi.spyOn(console, "error").mockImplementation(() => undefined);
    render(
      <ErrorBoundary>
        <Boom />
      </ErrorBoundary>,
    );
    expect(screen.getByTestId("page-crashed")).toHaveTextContent("This page could not be drawn");
    expect(screen.getByRole("button", { name: "Try again" })).toBeVisible();
    log.mockRestore();
  });
});
