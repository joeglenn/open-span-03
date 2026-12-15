/*
 * Tests for the Phase 2 review fixes (batch C) and the localization drawing:
 * M10 reconnect policy, L7 bounded events, the virtualised event list, the overlay
 * toolbar's one-row chips, tracked boxes and detector counts, and the LIVE badge.
 */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { AskCard } from "@/components/ask-card/AskCard";
import { fitChips } from "@/components/video-stage/chips";
import { drawBoxes, isNoHeatmap, TRACK_COLORS, trackColor } from "@/components/video-stage/localization";
import { OverlayControls } from "@/components/video-stage/OverlayControls";
import { VideoStage } from "@/components/video-stage/VideoStage";
import { WatchApiContext } from "@/features/watch/api-context";
import { heuristicCompile } from "@/features/watch/api/mock/compile";
import { createMockWatchApi } from "@/features/watch/api/mock/mockWatchApi";
import type { RunSocketHandlers, WatchApi } from "@/features/watch/api/WatchApi";
import type { BeatEvent, BeatLocalization, BeatMessage, DecisionPage } from "@/features/watch/api/types";
import { EventList } from "@/features/watch/EventList";
import { visibleRows } from "@/features/watch/events";
import { LibraryPage } from "@/features/library/LibraryPage";
import { LivePage } from "@/features/watch/LivePage";
import { DEFAULT_BACKOFF_MS, LiveRunClient, MAX_RETRY_MS } from "@/features/watch/store/liveClient";
import { LiveStore } from "@/features/watch/store/liveStore";
import { countSources } from "@/features/watch/store/selectors";

import { mockApi, STATUS } from "../helpers";

function beat(t: number, extra: Partial<BeatMessage> = {}): BeatMessage {
  return {
    type: "beat",
    t_ms: t,
    effective_hz: 2,
    asks: [{ ask_id: "a1", answer: "2", confidence: 0.9, state: "2", carried: false, probs: {} }],
    loc: [],
    events: [],
    ...extra,
  };
}

type FakeSocket = { since: number | null; handlers: RunSocketHandlers; closed: boolean };

function fakeApi() {
  const sockets: FakeSocket[] = [];
  const api = {
    getDecisions: vi.fn(() => Promise.resolve<DecisionPage>({ run_id: "r1", from_ms: 0, to_ms: 0, step_ms: 0, series: [] })),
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
  return { api: api as unknown as WatchApi, sockets };
}

describe("reconnect policy (review M10)", () => {
  for (const [code, reason] of [
    [4404, "not_found"],
    [4403, "forbidden"],
    [4400, "bad_request"],
    [4401, "session"],
  ] as const) {
    it(`a socket that opens and then closes ${String(code)} is not retried, and says why`, async () => {
      vi.useFakeTimers();
      const { api, sockets } = fakeApi();
      const store = new LiveStore();
      const client = new LiveRunClient({ api, runId: "r1", store, headMs: 0 });
      await client.start();
      sockets[0]?.handlers.onOpen();
      sockets[0]?.handlers.onClose(code);
      vi.advanceTimersByTime(10_000);
      expect(sockets).toHaveLength(1);
      expect(store.connection).toBe("closed");
      expect(store.closeReason).toBe(reason);
      // The user can still ask for one more try.
      client.retryNow();
      expect(sockets).toHaveLength(2);
      client.stop();
      vi.useRealTimers();
    });
  }

  it("a server that accepts and closes at once does not reset the backoff (no 500 ms storm)", async () => {
    vi.useFakeTimers();
    const { api, sockets } = fakeApi();
    const store = new LiveStore();
    const client = new LiveRunClient({ api, runId: "r1", store, headMs: 0, random: () => 0.5 });
    await client.start();
    const flap = () => {
      const s = sockets[sockets.length - 1];
      s?.handlers.onOpen();
      s?.handlers.onClose(1006);
    };
    flap();
    // 0.5 + 1 + 2 + 5 s of waits: four reconnects in the first 10 s, not twenty.
    for (let i = 0; i < 4; i++) {
      vi.advanceTimersByTime(DEFAULT_BACKOFF_MS[i] ?? 0);
      flap();
    }
    expect(sockets).toHaveLength(5);
    vi.advanceTimersByTime(9_999);
    expect(sockets).toHaveLength(5);
    vi.advanceTimersByTime(1);
    expect(sockets).toHaveLength(6);
    expect(store.connection).toBe("reconnecting");
    client.stop();
    vi.useRealTimers();
  });

  it("a delivered message starts the backoff over", async () => {
    vi.useFakeTimers();
    const { api, sockets } = fakeApi();
    const store = new LiveStore();
    const client = new LiveRunClient({ api, runId: "r1", store, headMs: 0, random: () => 0.5 });
    await client.start();
    sockets[0]?.handlers.onClose(1006);
    vi.advanceTimersByTime(500);
    sockets[1]?.handlers.onClose(1006);
    vi.advanceTimersByTime(1_000);
    sockets[2]?.handlers.onOpen();
    sockets[2]?.handlers.onMessage(beat(200));
    sockets[2]?.handlers.onClose(1006);
    vi.advanceTimersByTime(499);
    expect(sockets).toHaveLength(3);
    vi.advanceTimersByTime(1);
    expect(sockets).toHaveLength(4);
    client.stop();
    vi.useRealTimers();
  });

  it("jitters every wait by 0.5x to 1.5x and caps it", () => {
    const { api } = fakeApi();
    const at = (r: number) => new LiveRunClient({ api, runId: "r1", store: new LiveStore(), headMs: 0, random: () => r });
    expect(at(0).delayFor(0)).toBe(250);
    expect(at(0.999).delayFor(0)).toBe(750);
    expect(at(0.999).delayFor(99)).toBe(14_990);
    expect(at(0).delayFor(99)).toBe(5_000);
    const slow = new LiveRunClient({ api, runId: "r1", store: new LiveStore(), headMs: 0, backoffMs: [12_000], random: () => 0.999 });
    expect(slow.delayFor(0)).toBe(MAX_RETRY_MS);
  });

  it("the stage says the run is gone instead of retrying", async () => {
    const mock = createMockWatchApi({ latencyMs: 0, renderFrames: false });
    const api: WatchApi = {
      ...mock,
      connectRun: (_run, _since, handlers) => {
        setTimeout(() => {
          handlers.onOpen();
          handlers.onClose(4404);
        }, 0);
        return { close: () => undefined };
      },
    };
    withApi(api, <LivePage />);
    expect(await screen.findByText("This run is gone")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
});

describe("events are bounded (review L7)", () => {
  const ev = (id: string, t: number): BeatEvent => ({ id, ask_id: "a1", kind: "state_change", to: "on", t_ms: t });

  it("keeps the newest maxEvents in time order, dedupes by id, ignores what would drop at once", () => {
    const store = new LiveStore({ maxEvents: 5 });
    const times = [700, 100, 500, 300, 900, 200, 800, 600];
    store.ingest(beat(1000, { events: times.map((t) => ev(`e${String(t)}`, t)) }));
    expect(store.events().map((e) => e.t_ms)).toEqual([500, 600, 700, 800, 900]);
    store.ingest(beat(1200, { events: [ev("e900", 900), ev("old", 50), ev("e1000", 1000)] }));
    expect(store.events().map((e) => e.id)).toEqual(["e600", "e700", "e800", "e900", "e1000"]);
  });

  it("holds 5,000 events by default and stays sorted with 20,000 arriving", () => {
    const store = new LiveStore();
    for (let i = 0; i < 20_000; i++) store.ingest(beat(i * 200, { events: [ev(`e${String(i)}`, i * 200)] }), false);
    store.flush();
    const events = store.events();
    expect(events).toHaveLength(5_000);
    expect(events[0]?.id).toBe("e15000");
    expect(events.every((e, i) => i === 0 || (events[i - 1]?.t_ms ?? 0) <= e.t_ms)).toBe(true);
  });
});

describe("event list is virtualised", () => {
  const asks = [
    { id: "a1", stream_id: "s", question: "Is there a person?", spec: heuristicCompile("Is there a person?"), enabled: true, position: 0, created_at: "" },
  ];

  it("renders only the rows in view, newest first, with the full count for assistive tech", () => {
    const events = Array.from({ length: 5_000 }, (_, i): BeatEvent => ({ id: `e${String(i)}`, ask_id: "a1", kind: "state_change", to: i % 2 ? "off" : "on", t_ms: i * 1000 }));
    render(<EventList events={events} asks={asks} onSeek={vi.fn()} />);
    const list = screen.getByRole("list", { name: "Events, newest first" });
    const items = within(list).getAllByRole("listitem");
    expect(items.length).toBeLessThanOrEqual(12);
    expect(items[0]).toHaveAttribute("aria-setsize", "5000");
    expect(items[0]).toHaveAttribute("aria-posinset", "1");
    expect(within(items[0] ?? list).getByRole("button")).toHaveAccessibleName(/1:23:19\.0/);
    expect(screen.getByTestId("event-count")).toHaveTextContent("5,000");
  });

  it("windows rows by scroll position", () => {
    expect(visibleRows(5_000, 0)).toEqual([0, 10]);
    expect(visibleRows(5_000, 4_000)).toEqual([96, 110]);
    expect(visibleRows(3, 0)).toEqual([0, 3]);
  });
});

describe("overlay toolbar", () => {
  it("keeps chips on one row and puts the rest in a menu", () => {
    const eight = Array.from({ length: 8 }, () => 100);
    expect(fitChips(eight, 0)).toBe(3); // not measured yet
    expect(fitChips(eight, 900)).toBe(8); // 8 x 100 + 7 gaps
    expect(fitChips(eight, 500)).toBe(3); // 96 for "More", then 3 x 108
    expect(fitChips(eight, 100)).toBe(1); // never none
    expect(fitChips([90, 110], 220)).toBe(2); // two short chips need no menu
    const toggles = Array.from({ length: 8 }, (_, i) => ({ id: `a${String(i)}`, label: `${String(i + 1)} · thing ${String(i)}`, on: i === 6 }));
    render(<OverlayControls toggles={toggles} onToggle={vi.fn()} opacity={0.5} onOpacity={vi.fn()} sources={["detector"]} />);
    expect(within(screen.getByRole("list", { name: "Show overlay for" })).getAllByRole("listitem")).toHaveLength(3);
    expect(screen.getByRole("button", { name: "5 more overlays, 1 shown" })).toBeInTheDocument();
    expect(screen.getByTestId("overlay-legend")).toHaveTextContent("Detector, #n = object");
  });

  it("names heatmap boxes in the legend", () => {
    render(<OverlayControls toggles={[]} onToggle={vi.fn()} opacity={0.5} onOpacity={vi.fn()} sources={["heatmap"]} />);
    expect(screen.getByTestId("overlay-legend")).toHaveTextContent("Box from heatmap");
  });
});

describe("localization drawing", () => {
  it("labels and colours boxes by track id, the same colour for the same id", () => {
    const boxes = drawBoxes(
      {
        boxes: [[0.1, 0.1, 0.2, 0.2], [0.5, 0.5, 0.6, 0.6]],
        tracks: [
          { id: 3, box: [0.1, 0.1, 0.2, 0.2], score: 0.8 },
          { id: 11, box: [0.5, 0.5, 0.6, 0.6], score: 0.7 },
        ],
      },
      "car",
    );
    expect(boxes.map((b) => b.label)).toEqual(["#3 car", "#11 car"]);
    expect(boxes[0]?.color).toBe(trackColor(3));
    expect(trackColor(3)).toBe(trackColor(3 + TRACK_COLORS.length));
    expect(trackColor(3)).not.toBe(trackColor(4));
  });

  it("falls back to plain boxes with the target's name, and tolerates missing fields", () => {
    expect(drawBoxes({ boxes: [[0, 0, 1, 1]] }, "bird")).toEqual([{ box: [0, 0, 1, 1], label: "bird", color: null, trackId: null }]);
    expect(drawBoxes({}, "bird")).toEqual([]);
    expect(drawBoxes({ boxes: null, tracks: null }, "bird")).toEqual([]);
  });

  it("treats a 1 x 1 grid as no heatmap", () => {
    expect(isNoHeatmap(1, 1)).toBe(true);
    expect(isNoHeatmap(32, 32)).toBe(false);
  });

  it("keeps a localization on the frame it was computed on, and marks it stale on later frames", () => {
    const store = new LiveStore();
    // The item says it belongs to frame 1000 while it rides on the beat of 1400.
    const item: BeatLocalization = { ask_id: "a1", w: 1, h: 1, grid: "AA==", boxes: [[0, 0, 1, 1]], tracks: [{ id: 1, box: [0, 0, 1, 1], score: 0.9 }], count: 1, source: "detector", t_ms: 1000 };
    store.ingest(beat(1400, { loc: [item] }));
    expect(store.locAt("a1", 999)).toBeUndefined();
    expect(store.locFor("a1", 1000, 200, 2000)).toMatchObject({ ageMs: 0, stale: false });
    expect(store.locFor("a1", 1100, 200, 2000)?.stale).toBe(false);
    expect(store.locFor("a1", 1400, 200, 2000)).toMatchObject({ ageMs: 400, stale: true });
    expect(store.locFor("a1", 3001, 200, 2000)).toBeUndefined();
    // An old-shape item (no t_ms, tracks, count, source) belongs to its beat.
    store.ingest(beat(2000, { loc: [{ ask_id: "a2", w: 2, h: 1, grid: "x", boxes: [] }] }));
    expect(store.locAt("a2", 2000)?.t_ms).toBe(2000);
    expect(store.everCounted("a2")).toBe(false);
    expect(store.everCounted("a1")).toBe(true);
  });
});

describe("detector count on count asks", () => {
  const spec = heuristicCompile("How many cars?");
  const loc = (count: number | null, t: number) => ({ ask_id: "a1", w: 1, h: 1, grid: "", t_ms: t, beat_ms: t, count });

  it("shows both counts; a fresh detector count drives the state by default", () => {
    expect(countSources({ ...spec, target: "car" }, loc(3, 1000), 1500, "2", true)).toMatchObject({ detector: "3", model: "2", drives: "detector" });
  });

  it("falls back to the model when the detector count is older than 2 s or missing", () => {
    expect(countSources({ ...spec, target: "car" }, loc(3, 1000), 3100, "2", true)).toMatchObject({ detector: null, drives: "model" });
    expect(countSources({ ...spec, target: "car" }, undefined, 3100, "11_plus", true)).toMatchObject({ model: "11+", drives: "model" });
  });

  it("follows the ask's count_source setting", () => {
    expect(countSources({ ...spec, target: "car", localize: { count_source: "vlm" } }, loc(3, 1000), 1000, "2", true)).toMatchObject({ detector: "3", drives: "model" });
  });

  it("stays out of the way without a detector and for other kinds", () => {
    expect(countSources({ ...spec, target: "car" }, undefined, 0, "2", false)).toBeNull();
    expect(countSources(heuristicCompile("Is there a car?"), loc(3, 0), 0, "yes", true)).toBeNull();
  });

  it("the card shows both counts and which one drives the state in words", () => {
    render(
      <AskCard
        question="How many cars?"
        index={2}
        answer={{ tone: "yes", text: "2", confidence: 0.8 }}
        sparkline={[]}
        rate={1}
        target="car"
        counts={{ detector: "3", model: "2", drives: "detector", note: "n" }}
        enabled
        onToggle={vi.fn()}
        onEdit={vi.fn()}
        onDelete={vi.fn()}
      />,
    );
    const counts = screen.getByTestId("count-sources");
    expect(counts).toHaveTextContent(/Detector\s*3\s*· drives state/);
    expect(counts).toHaveTextContent(/Model\s*2/);
    expect(within(counts).getAllByText(/drives state/)).toHaveLength(1);
    expect(screen.getByTitle("Locates “car”")).toHaveTextContent("car");
  });
});

describe("video that the browser cannot play", () => {
  it("falls back to the analysis frames", async () => {
    const { container } = render(
      <VideoStage
        source={{ kind: "video", url: "/media" }}
        fallbackFrameUrl={(t) => `/frame?t_ms=${String(t)}`}
        timeMs={1200}
        playing={false}
        answersPerSecond={0}
        layers={[]}
        opacity={0.6}
      />,
    );
    const video = container.querySelector("video");
    video?.dispatchEvent(new Event("error"));
    await waitFor(() => {
      expect(container.querySelector("img")).toHaveAttribute("src", "/frame?t_ms=1200");
    });
    expect(screen.getByTestId("video-stage")).toHaveAttribute("data-source", "frames-fallback");
    expect(screen.getByText("Analysis frames")).toBeInTheDocument();
  });
});

function withApi(api: WatchApi, ui: ReactNode) {
  return render(
    <WatchApiContext value={api}>
      <MemoryRouter initialEntries={["/live"]}>{ui}</MemoryRouter>
    </WatchApiContext>,
  );
}

describe("LIVE badge", () => {
  it("shows Live only when the stream is live, running and inference is ready", async () => {
    mockApi((_m, url) => (url.endsWith("/system/status") ? { status: 200, body: STATUS } : undefined));
    withApi(createMockWatchApi({ latencyMs: 0, renderFrames: false }), <LivePage />);
    expect(await screen.findByTestId("live-badge", undefined, { timeout: 3000 })).toHaveTextContent("Live");
  });

  it("says Not live when the decision model is not ready", async () => {
    const down = { ...STATUS, endpoints: STATUS.endpoints.map((e) => (e.name === "fast" ? { ...e, state: "down" as const } : e)) };
    mockApi((_m, url) => (url.endsWith("/system/status") ? { status: 200, body: down } : undefined));
    withApi(createMockWatchApi({ latencyMs: 0, renderFrames: false }), <LivePage />);
    expect(await screen.findByTestId("not-live-badge", undefined, { timeout: 3000 })).toHaveTextContent("Not live");
    expect(screen.queryByTestId("live-badge")).toBeNull();
  });

  it("says Not live while inference is paused", async () => {
    mockApi((_m, url) => (url.endsWith("/system/status") ? { status: 200, body: STATUS } : undefined));
    withApi(createMockWatchApi({ latencyMs: 0, renderFrames: false, scenario: "paused" }), <LivePage />);
    expect(await screen.findByText("Inference is unavailable")).toBeInTheDocument();
    expect(screen.queryByTestId("live-badge")).toBeNull();
  });
});

describe("ask toggles from the keyboard (review L9)", () => {
  it("Shift+digit turns an ask off; a bare digit does nothing", async () => {
    withApi(createMockWatchApi({ latencyMs: 0, renderFrames: false }), <LivePage />);
    const card = await screen.findByRole("article", { name: "Is there a person?" });
    fireEvent.keyDown(window, { key: "1", code: "Digit1" });
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(within(card).queryByText("Off")).toBeNull();
    fireEvent.keyDown(window, { key: "!", code: "Digit1", shiftKey: true });
    expect(await within(card).findByText("Off")).toBeInTheDocument();
  });
});

describe("Library: stream names are unique", () => {
  it("says the name is taken before uploading, next to the Name field", async () => {
    const mock = createMockWatchApi({ latencyMs: 0, renderFrames: false, scenario: "empty" });
    const upload = vi.fn(mock.upload);
    const api: WatchApi = {
      ...mock,
      upload,
      listStreams: () =>
        Promise.resolve([{ id: "s1", name: "dock camera", kind: "file", cadence_preset: "balanced", retention_days: null, schedule: null, created_at: "" }]),
    };
    withApi(api, <LibraryPage />);
    await screen.findByText("dock camera");
    fireEvent.change(screen.getByLabelText("Video file"), { target: { files: [new File(["x"], "dock camera.mp4", { type: "video/mp4" })] } });
    fireEvent.click(screen.getByRole("button", { name: "Upload and watch" }));
    expect(await screen.findByText("A stream named “dock camera” exists already. Enter another name.")).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveFocus();
    expect(upload).not.toHaveBeenCalled();
  });
});
