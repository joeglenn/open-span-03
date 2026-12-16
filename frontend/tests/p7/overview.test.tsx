/* Component tests for the Overview page: counters from the API as it is, onboarding, states. */
import { act, renderHook, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { App } from "@/app/App";
import {
  addTally,
  capacityLine,
  countersOf,
  finishedTally,
  formatCount,
  isFresh,
  isWatching,
  statCount,
  tallyOf,
  ZERO,
} from "@/features/overview/overview";
import { useOverview } from "@/features/overview/useOverview";
import { fakeProblem, p5Routes, type FakeRoute } from "@/stories/fixtures/fakeApi";
import { SAMPLE_MONITORS } from "@/stories/fixtures/p5-data";
import type { StreamStatus } from "@/lib/api/types";
import { SAMPLE_RUNS, sampleStatus } from "@/stories/fixtures/p7-data";

import { mockApi, renderAt } from "../helpers";

function at<T>(list: T[], i: number): T {
  const item = list[i];
  if (item === undefined) throw new Error(`no item ${String(i)}`);
  return item;
}

type Call = { method: string; url: string };

function serve(override: FakeRoute = () => undefined, scenario: Parameters<typeof p5Routes>[0] = "data") {
  const calls: Call[] = [];
  const base = p5Routes(scenario);
  mockApi((method, url, body) => {
    calls.push({ method, url });
    return override(method, url, body) ?? base(method, url, body);
  });
  return calls;
}

describe("overview numbers", () => {
  it("reads a run's stats as counts and ignores anything else", () => {
    expect(statCount({ frames: 12.9, answers: -1, events: "7", carried: Number.NaN }, "frames")).toBe(12);
    expect(statCount({ answers: -1 }, "answers")).toBe(0);
    expect(statCount({ events: "7" }, "events")).toBe(0);
    expect(statCount(undefined, "frames")).toBe(0);
    expect(tallyOf({ frames: 10, answers: 25, carried: 5, events: 2 })).toEqual({ frames: 10, decisions: 25, carried: 5, events: 2 });
  });

  it("sums the finished runs without the run in progress", () => {
    const runs = SAMPLE_RUNS["s-yard"] ?? [];
    expect(finishedTally(runs, "r-yard-2")).toEqual({ frames: 215_000, decisions: 480_000, carried: 12_000, events: 41 });
    expect(finishedTally(runs, null).frames).toBe(219_000);
    expect(addTally(ZERO, ZERO)).toEqual(ZERO);
  });

  it("counts streams and monitors being watched; a stream that cannot be read is said so", () => {
    const now = (id: string, state: StreamStatus["state"] | null) => ({
      now: { id, name: id, kind: "file", status: state ? sampleStatus(id, state) : null },
      finished: state ? { ...ZERO, frames: 5 } : null,
    });
    const counters = countersOf([now("a", "running"), now("b", "stopped"), now("c", null)], SAMPLE_MONITORS);
    expect(counters.streams).toEqual({ watching: 1, total: 3 });
    expect(counters.monitors).toEqual({ watching: 2, total: 4 });
    expect(counters.unread).toBe(1);
    // a camera keeps a limited history: the totals say they include what retention removed
    expect(counters.retention).toBe(SAMPLE_MONITORS.some((m) => typeof m.retention_days === "number"));
    expect(countersOf([], SAMPLE_MONITORS.map((m) => ({ ...m, retention_days: null }))).retention).toBe(false);
    expect(countersOf([], SAMPLE_MONITORS.map((m) => ({ ...m, retention_days: 7 }))).retention).toBe(true);
    expect(isWatching("degraded")).toBe(true);
    expect(isWatching("paused")).toBe(false);
    expect(isFresh(0, 0)).toBe(true);
    expect(isFresh(0, 1)).toBe(false);
  });

  it("only mentions capacity when one was measured", () => {
    expect(capacityLine(null)).toBeNull();
    expect(capacityLine({ demand_hz: 9, capacity_hz: null, endpoints: [], streams: [] })).toBeNull();
    // More asked than answered is not an overload by itself (a slow camera or a still picture lowers it too).
    expect(capacityLine({ demand_hz: 9, capacity_hz: 6.6, endpoints: [], streams: [] })).toBe(
      "Your running streams ask for 9.0 answers per second; the fast model has answered up to 6.6 per second.",
    );
    // Only the server's `overloaded` (beats lost to the model) says the models cannot keep up.
    expect(capacityLine({ demand_hz: 9, capacity_hz: 6.6, endpoints: [], streams: [], overloaded: true })).toContain("The models cannot keep up");
    expect(capacityLine({ demand_hz: 9, capacity_hz: 6.6, endpoints: [], streams: [], overloaded: false })).not.toContain("cannot keep up");
    expect(capacityLine({ demand_hz: 2, capacity_hz: 6.6, endpoints: [], streams: [] })).toBe(
      "Your running streams ask for 2.0 answers per second; the fast model has answered up to 6.6 per second.",
    );
    // Nothing running: no line at all.
    expect(capacityLine({ demand_hz: 0, capacity_hz: 6.6, endpoints: [], streams: [] }, 0)).toBeNull();
  });

  it("reads finished runs once per run, not on every refresh", async () => {
    const calls = serve();
    const { result } = renderHook(() => useOverview());
    await waitFor(() => {
      expect(result.current.state).toBe("ready");
    });
    const runCalls = () => calls.filter((c) => c.url.endsWith("/runs")).length;
    expect(runCalls()).toBe(3);
    act(() => {
      result.current.reload();
    });
    await waitFor(() => {
      expect(calls.filter((c) => c.url.endsWith("/status")).length).toBe(6);
    });
    expect(runCalls()).toBe(3);
  });
});

describe("Overview page", () => {
  it("is the landing page and shows the counters from the API", async () => {
    const calls = serve();
    renderAt(<App />, "/");
    expect(await screen.findByRole("heading", { level: 1, name: "Overview" })).toBeInTheDocument();
    const frames = await screen.findByTestId("counter-frames");
    // yard: 215,000 finished + 4,000 running; gate: 100; dock: 300.
    expect(frames).toHaveTextContent(formatCount(219_400));
    expect(screen.getByTestId("counter-decisions")).toHaveTextContent(formatCount(490_150));
    expect(screen.getByTestId("counter-decisions")).toHaveTextContent(`${formatCount(12_000)} carried forward`);
    expect(screen.getByText(/carried forward/)).toHaveAttribute("title", expect.stringContaining("the earlier answer is carried forward"));
    expect(screen.getByTestId("counter-events")).toHaveTextContent("49");
    expect(screen.getByTestId("counter-streams")).toHaveTextContent("2");
    expect(screen.getByTestId("counter-streams")).toHaveTextContent("of 3");
    expect(screen.getByTestId("counter-monitors")).toHaveTextContent("of 4");
    expect(screen.getByTestId("counter-cost")).toHaveTextContent("$0");
    expect(calls.some((c) => c.url.includes("/api/v1/events?limit=5"))).toBe(true);
  });

  it("lists the newest 5 events and the running streams with links", async () => {
    serve();
    renderAt(<App />, "/");
    const events = await screen.findAllByTestId("recent-event");
    expect(events).toHaveLength(5);
    expect(within(at(events, 0)).getByRole("link")).toHaveAttribute("href", expect.stringMatching(/^\/live\/s-yard\?run=r-1&t=\d+$/));
    const running = await screen.findAllByTestId("running-stream");
    expect(running).toHaveLength(2);
    expect(within(at(running, 0)).getByRole("link", { name: /Watch\s*Yard camera/ })).toHaveAttribute("href", "/live/s-yard");
    expect(screen.getByRole("link", { name: "All events" })).toHaveAttribute("href", "/events");
  });

  it("shows the endpoint states from the system status", async () => {
    serve((_m, url) =>
      url.endsWith("/system/status")
        ? { status: 200, body: { version: "1.1.3", endpoints: [{ name: "fast", configured: true, state: "ready" }, { name: "deep", configured: false, state: "unknown" }, { name: "perception", configured: true, state: "down" }, { name: "embed", configured: true, state: "warming" }] } }
        : undefined,
    );
    renderAt(<App />, "/");
    const list = await screen.findByTestId("overview-endpoints");
    expect(within(list).getAllByRole("listitem")).toHaveLength(4);
    expect(list).toHaveTextContent("Ready");
    expect(list).toHaveTextContent("Not configured");
    expect(list).toHaveTextContent("Unavailable");
    expect(list).toHaveTextContent("Warming up");
  });

  it("leaves a counter out of the page rather than inventing one: no capacity line without a measurement", async () => {
    serve();
    renderAt(<App />, "/");
    await screen.findByTestId("counter-frames");
    expect(screen.queryByTestId("capacity-line")).toBeNull();
  });

  it("shows the capacity the system status reports", async () => {
    serve((_m, url) =>
      url.endsWith("/system/status")
        ? { status: 200, body: { version: "1.1.3", endpoints: [], capacity: { demand_hz: 9, capacity_hz: 6.6, endpoints: [], streams: [] } } }
        : undefined,
    );
    renderAt(<App />, "/");
    expect(await screen.findByTestId("capacity-line")).toHaveTextContent("Your running streams ask for 9.0 answers per second");
  });

  it("says so when one stream cannot be read, and keeps the rest", async () => {
    serve((_m, url) => (url.endsWith("/streams/s-gate/status") ? { status: 500, body: fakeProblem(500, "internal", "Oops") } : undefined));
    renderAt(<App />, "/");
    expect(await screen.findByTestId("unread-note")).toHaveTextContent("One stream could not be read");
    expect(screen.getByTestId("counter-frames")).toHaveTextContent(formatCount(219_300));
  });

  it("onboards a fresh install in three steps", async () => {
    serve(undefined, "empty");
    renderAt(<App />, "/");
    const steps = await screen.findAllByTestId("onboarding-step");
    expect(steps).toHaveLength(3);
    expect(within(at(steps, 0)).getByRole("link", { name: "Open System" })).toHaveAttribute("href", "/system");
    expect(within(at(steps, 0)).getByText(/Fast endpoint: Ready/)).toBeInTheDocument();
    expect(within(at(steps, 1)).getByRole("link", { name: "Open the demo clips" })).toHaveAttribute("href", "/templates#demo-clips");
    expect(within(at(steps, 2)).getByRole("link", { name: "Upload a video" })).toHaveAttribute("href", "/library");
    expect(within(at(steps, 2)).getByRole("link", { name: "Add a camera" })).toHaveAttribute("href", "/monitors");
    expect(screen.queryByTestId("counter-frames")).toBeNull();
  });

  it("has designed error and paused states", async () => {
    serve(undefined, "error");
    const first = renderAt(<App />, "/");
    expect(await screen.findByRole("button", { name: "Try again" })).toBeInTheDocument();
    first.unmount();
    serve(undefined, "paused");
    renderAt(<App />, "/");
    expect(await screen.findByTestId("notice-paused")).toHaveTextContent("last answers");
    expect(await screen.findByTestId("counter-frames")).toBeInTheDocument();
  });
});
