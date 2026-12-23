import { describe, expect, it, vi } from "vitest";

import type { RunSocketHandlers, WatchApi } from "@/features/watch/api/WatchApi";
import type { BeatMessage, DecisionPage } from "@/features/watch/api/types";
import { LiveRunClient } from "@/features/watch/store/liveClient";
import { LiveStore } from "@/features/watch/store/liveStore";
import { measuredRate, sparklineValues } from "@/features/watch/store/selectors";
import { Track } from "@/features/watch/store/track";

import { boolSpec } from "./fixtures";

function beat(t: number, answer: string | null = "yes", extra: Partial<BeatMessage> = {}): BeatMessage {
  return {
    type: "beat",
    t_ms: t,
    effective_hz: 2,
    asks: [{ ask_id: "a1", answer, confidence: 0.9, state: answer, carried: false, probs: {} }],
    loc: [],
    events: [],
    ...extra,
  };
}

describe("Track", () => {
  it("keeps decisions sorted, out of order beats included", () => {
    const track = new Track(100);
    for (const t of [0, 400, 200, 800, 600]) track.insert(t, "yes", 0.9, false);
    expect(Array.from(track.t.subarray(0, track.n))).toEqual([0, 200, 400, 600, 800]);
  });

  it("ignores duplicates (same t_ms): the newest copy wins, nothing grows", () => {
    const track = new Track(100);
    track.insert(200, "yes", 0.9, false);
    expect(track.insert(200, "no", 0.8, false)).toBe("duplicate");
    expect(track.n).toBe(1);
    expect(track.keys[track.ans[0] ?? -1]).toBe("no");
  });

  it("is bounded: the oldest decisions drop out", () => {
    const track = new Track(3);
    for (let t = 0; t < 10; t++) track.insert(t * 200, "yes", 0.9, false);
    expect(track.n).toBe(3);
    expect(track.firstT).toBe(1400);
    expect(track.lastT).toBe(1800);
  });

  it("maps abstentions to -1 and keeps option keys", () => {
    const track = new Track(10);
    track.insert(0, null, 0.3, false);
    track.insert(200, "motorbike", 0.8, true);
    expect(track.ans[0]).toBe(-1);
    expect(track.keys[track.ans[1] ?? -1]).toBe("motorbike");
    expect(track.carried[1]).toBe(1);
  });

  it("finds indexes by time", () => {
    const track = new Track(10);
    for (const t of [0, 200, 400]) track.insert(t, "yes", 0.9, false);
    expect(track.lowerBound(150)).toBe(1);
    expect(track.lowerBound(1000)).toBe(3);
    expect(track.indexAtOrBefore(399)).toBe(1);
    expect(track.indexAtOrBefore(-5)).toBe(-1);
  });
});

describe("LiveStore", () => {
  it("consumes a scripted beat stream with out-of-order and duplicate beats", () => {
    const store = new LiveStore();
    const seen = vi.fn();
    store.subscribe(seen);
    const script = [0, 200, 600, 400, 400, 800, 200, 1000].map((t) => beat(t, t >= 600 ? "yes" : "no"));
    script.forEach((b) => {
      store.ingest(b);
    });
    const track = store.track("a1");
    expect(track?.n).toBe(6);
    expect(store.head).toBe(1000);
    expect(store.latest("a1")).toMatchObject({ t: 1000, answer: "yes", confidence: expect.closeTo(0.9, 5) as number });
    expect(seen).toHaveBeenCalled();
  });

  it("dedupes events by id and keeps them in time order", () => {
    const store = new LiveStore();
    const ev = (id: string, t: number) => ({ id, ask_id: "a1", kind: "state_change" as const, to: "on", t_ms: t });
    store.ingest(beat(400, "yes", { events: [ev("e2", 400)] }));
    store.ingest(beat(200, "yes", { events: [ev("e1", 200)] }));
    store.ingest(beat(400, "yes", { events: [ev("e2", 400)] }));
    expect(store.events().map((e) => e.id)).toEqual(["e1", "e2"]);
  });

  it("updates a pending event in place when its verdict arrives, and a replay never undoes it", () => {
    const store = new LiveStore();
    const ev = (extra: object) => ({ id: "e1", ask_id: "a1", kind: "alert" as const, to: "on", t_ms: 200, ...extra });
    store.ingest(beat(200, "yes", { events: [ev({ pending: true, confirmed: null })] }));
    expect(store.events()[0]?.pending).toBe(true);
    store.ingest(beat(600, "yes", { events: [ev({ pending: false, confirmed: false })] }));
    expect(store.events()).toHaveLength(1);
    expect(store.events()[0]).toMatchObject({ pending: false, confirmed: false });
    store.ingest(beat(200, "yes", { events: [ev({ pending: true, confirmed: null })] }));
    expect(store.events()[0]).toMatchObject({ pending: false, confirmed: false });
  });

  it("tracks run status and effective rate", () => {
    const store = new LiveStore();
    store.ingest({
      type: "status",
      stream_id: "s1",
      run_id: "r1",
      mode: "live",
      state: "paused",
      reason: "the fast endpoint is down",
      reason_code: "fast_endpoint_down",
      detail: "The decision model is not answering.",
      raw: "HTTP 503 from the fast endpoint",
      notes: [{ code: "deep_down", text: "The deep model is down." }],
      source_kind: "rtsp",
      followable: true,
      stats: {},
      demand_hz: 4,
      effective_hz: 0,
      answers_hz: 0,
      capacity_hz: null,
      dropped_rows: 0,
      head_ms: 5000,
    });
    expect(store.runState).toBe("paused");
    expect(store.reason).toBe("the fast endpoint is down");
    expect(store).toMatchObject({ reasonCode: "fast_endpoint_down", detail: "The decision model is not answering.", followable: true });
    expect(store.raw).toBe("HTTP 503 from the fast endpoint");
    expect(store.notes).toEqual([{ code: "deep_down", text: "The deep model is down." }]);
    expect(store.head).toBe(5000);
    store.ingest(beat(5200));
    expect(store.effectiveHz).toBe(2);
  });

  it("keeps the status of another run (the stream's next one) but not as this run's state", () => {
    const store = new LiveStore({ runId: "r1" });
    const status = (run_id: string, state: "running" | "stopped", followable: boolean, head_ms: number) => ({
      type: "status" as const,
      stream_id: "s1",
      run_id,
      mode: "live" as const,
      state,
      reason: null,
      reason_code: null,
      detail: null,
      raw: null,
      notes: [],
      source_kind: "rtsp" as const,
      followable,
      stats: {},
      demand_hz: 4,
      effective_hz: 2,
      answers_hz: 2,
      capacity_hz: null,
      dropped_rows: 0,
      head_ms,
    });
    store.ingest(status("r1", "stopped", false, 5000));
    store.ingest(status("r2", "running", true, 90_000));
    expect(store.status?.run_id).toBe("r2");
    expect(store).toMatchObject({ runState: "stopped", followable: false, head: 5000 });
  });

  it("keeps window asks waiting until their window is full", () => {
    const store = new LiveStore();
    const waiting = (t: number) =>
      beat(t, null, { asks: [{ ask_id: "a1", answer: null, confidence: 0, state: "waiting", carried: true, probs: {} }] });
    store.ingest(waiting(200));
    expect(store.isWaiting("a1")).toBe(true);
    expect(store.track("a1")).toBeUndefined();
    store.ingest(beat(400, "yes"));
    expect(store.isWaiting("a1")).toBe(false);
    expect(store.track("a1")?.n).toBe(1);
  });

  it("keeps the newest localization at or before a time", () => {
    const store = new LiveStore();
    const loc = (t: number) => ({ loc: [{ ask_id: "a1", w: 2, h: 1, grid: `g${t}`, boxes: [] }] });
    store.ingest(beat(200, "yes", loc(200)));
    store.ingest(beat(600, "yes", loc(600)));
    expect(store.locAt("a1", 500)?.grid).toBe("g200");
    expect(store.locAt("a1", 9999)?.grid).toBe("g600");
    expect(store.locAt("a1", 100)).toBeUndefined();
  });

  it("merges REST pages into the window and keeps history apart", () => {
    const store = new LiveStore();
    const page: DecisionPage = {
      run_id: "r1",
      from_ms: 0,
      to_ms: 1000,
      step_ms: 0,
      series: [{ ask_id: "a1", t_ms: [0, 200], answer: ["no", "yes"], confidence: [0.8, 0.9], carried: [false, true] }],
    };
    store.ingestPage(page, "window");
    expect(store.track("a1")?.n).toBe(2);
    store.ingestPage({ ...page, step_ms: 1000 }, "history");
    expect(store.history("a1")?.n).toBe(2);
    expect(store.track("a1")?.n).toBe(2);
  });
});

describe("selectors", () => {
  it("measures the answer rate from non-carried decisions", () => {
    const track = new Track(1000);
    // 5 Hz beats for 10 s; every second one carried -> 2.5 answers/s.
    for (let i = 0; i < 50; i++) track.insert(i * 200, "yes", 0.9, i % 2 === 1);
    expect(measuredRate(track, 10_000)).toBeCloseTo(2.5, 1);
    expect(measuredRate(new Track(10), 10_000)).toBe(0);
  });

  it("gives a sparkline of the last answers", () => {
    const track = new Track(100);
    track.insert(0, "no", 0.8, false);
    track.insert(200, "yes", 0.9, false);
    track.insert(400, null, 0.3, false);
    const values = sparklineValues(track, boolSpec(), 3);
    expect(values[0]).toBeCloseTo(0.2);
    expect(values[1]).toBeCloseTo(0.9);
    expect(values[2]).toBeCloseTo(0.5);
  });
});

type FakeSocket = { since: number | null; handlers: RunSocketHandlers; closed: boolean };

function fakeApi() {
  const sockets: FakeSocket[] = [];
  const api = {
    getDecisions: vi.fn(() =>
      Promise.resolve<DecisionPage>({ run_id: "r1", from_ms: 0, to_ms: 400, step_ms: 0, series: [
        { ask_id: "a1", t_ms: [0, 200, 400], answer: ["no", "no", "yes"], confidence: [0.9, 0.9, 0.9], carried: [false, false, false] },
      ] }),
    ),
    getEvents: vi.fn(() => Promise.resolve([])),
    connectRun: vi.fn((_run: string, since: number | null, handlers: RunSocketHandlers) => {
      const socket: FakeSocket = { since, handlers, closed: false };
      sockets.push(socket);
      return {
        close: () => {
          socket.closed = true;
        },
      };
    }),
  };
  return { api: api as unknown as WatchApi, sockets, raw: api };
}

describe("LiveRunClient", () => {
  it("loads the window, then connects from the last t_ms", async () => {
    const { api, sockets } = fakeApi();
    const store = new LiveStore();
    const client = new LiveRunClient({ api, runId: "r1", store, headMs: 400 });
    await client.start();
    expect(store.track("a1")?.n).toBe(3);
    expect(sockets[0]?.since).toBe(400);
    client.stop();
    expect(sockets[0]?.closed).toBe(true);
  });

  it("reconnects with backoff and resumes from the last beat", async () => {
    vi.useFakeTimers();
    const { api, sockets } = fakeApi();
    const store = new LiveStore();
    const client = new LiveRunClient({ api, runId: "r1", store, headMs: 400, backoffMs: [500, 1000], random: () => 0.5 });
    await client.start();
    const first = sockets[0];
    if (!first) throw new Error("no socket");
    first.handlers.onOpen();
    expect(store.connection).toBe("open");
    first.handlers.onMessage(beat(600));
    first.handlers.onMessage(beat(800));
    first.handlers.onClose(1006);
    expect(store.connection).toBe("reconnecting");
    expect(sockets).toHaveLength(1);
    vi.advanceTimersByTime(499);
    expect(sockets).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(sockets[1]?.since).toBe(800);
    sockets[1]?.handlers.onClose(1006);
    vi.advanceTimersByTime(999);
    expect(sockets).toHaveLength(2);
    vi.advanceTimersByTime(1);
    expect(sockets).toHaveLength(3);
    // Resent beats after a resume are duplicates and change nothing.
    sockets[2]?.handlers.onOpen();
    sockets[2]?.handlers.onMessage(beat(800));
    sockets[2]?.handlers.onMessage(beat(1000));
    expect(store.track("a1")?.n).toBe(6);
    client.stop();
    vi.useRealTimers();
  });

  it("stops retrying when the session ended (4401)", async () => {
    vi.useFakeTimers();
    const { api, sockets } = fakeApi();
    const store = new LiveStore();
    const client = new LiveRunClient({ api, runId: "r1", store, headMs: 400 });
    await client.start();
    sockets[0]?.handlers.onClose(4401);
    vi.advanceTimersByTime(60_000);
    expect(sockets).toHaveLength(1);
    expect(store.connection).toBe("closed");
    client.stop();
    vi.useRealTimers();
  });

  it("retries at once on request", async () => {
    vi.useFakeTimers();
    const { api, sockets } = fakeApi();
    const store = new LiveStore();
    const client = new LiveRunClient({ api, runId: "r1", store, headMs: 400, backoffMs: [10_000], random: () => 0.5 });
    await client.start();
    sockets[0]?.handlers.onClose(1006);
    client.retryNow();
    expect(sockets).toHaveLength(2);
    client.stop();
    vi.useRealTimers();
  });

  it("pages older data from REST into history", async () => {
    const { api, raw } = fakeApi();
    const store = new LiveStore();
    const client = new LiveRunClient({ api, runId: "r1", store, headMs: 400 });
    await client.loadHistory(0, 400, 100);
    expect(raw.getDecisions).toHaveBeenCalledWith("r1", { from_ms: 0, to_ms: 400, max_points: 100 }, undefined);
    expect(store.history("a1")?.n).toBe(3);
  });
});
