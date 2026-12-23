/* Unit tests for the Phase 4-5 logic: sockets, SSE, schedules, feeds, citations, layout. */
import { describe, expect, it, vi } from "vitest";

import { MAX_UPSCALE, stageRect } from "@/components/video-stage/geometry";
import { latencyText } from "@/components/video-stage/rates";
import { mergeNewest, appendOlder } from "@/features/events/useEventFeed";
import { stateView, traceLink } from "@/features/events/feed";
import { captureUnavailable } from "@/features/live/captureSession";
import { parsePreviewFrame, PreviewClient, type SocketLike } from "@/features/live/previewClient";
import { fitWithin, PushClient, MAX_IN_FLIGHT, NOT_WATCHING_PROBE_MS } from "@/features/live/pushClient";
import { pushStatus } from "@/features/live/pushStatus";
import { backoffDelay } from "@/features/watch/store/liveClient";
import { momentLink, splitCitations } from "@/features/memory/memory";
import { applyAskEvent, type AskState } from "@/features/memory/useMemoryAsk";
import { kindOfUrl } from "@/features/monitors/camera";
import { cadenceTruth, cameraTrouble, healthDetail, healthFacts, healthNotes, healthRaw, healthState } from "@/features/monitors/health";
import { daysText, describeSchedule, toSchedule, validateSchedule } from "@/features/monitors/schedule";
import { ApiError, buildUrl } from "@/lib/api/client";
import { describeError, fieldErrors } from "@/lib/api/messages";
import { SseParser } from "@/lib/api/sse";
import { formatSeconds } from "@/lib/format";
import { SAMPLE_MONITORS, sampleEvent } from "@/stories/fixtures/p5-data";

function previewMessage(tMs: number, wallMs: number, jpeg = [0xff, 0xd8, 0xff, 0xd9]): ArrayBuffer {
  const buf = new ArrayBuffer(20 + jpeg.length);
  const bytes = new Uint8Array(buf);
  bytes.set([0x4f, 0x53, 0x50, 0x46]);
  const view = new DataView(buf);
  view.setBigUint64(4, BigInt(tMs));
  view.setBigUint64(12, BigInt(wallMs));
  bytes.set(jpeg, 20);
  return buf;
}

class FakeSocket implements SocketLike {
  binaryType: BinaryType = "blob";
  readyState = 1;
  bufferedAmount = 0;
  onopen: ((event: Event) => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onclose: ((event: CloseEvent) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  sent: unknown[] = [];
  closed = false;
  constructor(readonly url: string) {}
  send(data: unknown) {
    this.sent.push(data);
  }
  close() {
    this.closed = true;
  }
  open() {
    this.onopen?.(new Event("open"));
  }
  message(data: unknown) {
    this.onmessage?.(new MessageEvent("message", { data }));
  }
  shut(code: number) {
    this.onclose?.(new CloseEvent("close", { code }));
  }
}

function sockets() {
  const list: FakeSocket[] = [];
  return {
    list,
    factory: (url: string) => {
      const s = new FakeSocket(url);
      list.push(s);
      return s;
    },
  };
}

describe("preview frames (/ws/preview)", () => {
  it("parses the OSPF header: t_ms and wall_ms as u64 big-endian, then the JPEG", () => {
    const frame = parsePreviewFrame(previewMessage(123_456, 1_765_000_000_123));
    expect(frame?.tMs).toBe(123_456);
    expect(frame?.wallMs).toBe(1_765_000_000_123);
    expect(frame?.jpeg.size).toBe(4);
    expect(frame?.jpeg.type).toBe("image/jpeg");
  });

  it("ignores messages without the magic or too short", () => {
    const bad = previewMessage(1, 2);
    new Uint8Array(bad)[0] = 0x41;
    expect(parsePreviewFrame(bad)).toBeNull();
    expect(parsePreviewFrame(new ArrayBuffer(20))).toBeNull();
  });

  it("shows the newest frame only, decoding one at a time (latest wins)", async () => {
    const { list, factory } = sockets();
    let release: () => void = () => undefined;
    const decode = vi.fn(
      (jpeg: Blob) =>
        new Promise<{ image: string; width: number; height: number }>((resolve) => {
          release = () => {
            resolve({ image: String(jpeg.size), width: 640, height: 360 });
          };
        }),
    );
    const client = new PreviewClient<string>({ runId: "r1", decode, socket: factory });
    client.start();
    const s = list[0];
    if (!s) throw new Error("no socket");
    expect(s.url).toMatch(/\/ws\/preview\/r1$/);
    s.open();
    s.message(previewMessage(200, 1));
    s.message(previewMessage(400, 2));
    s.message(previewMessage(600, 3));
    release();
    await vi.waitFor(() => {
      expect(decode).toHaveBeenCalledTimes(2);
    });
    release();
    await vi.waitFor(() => {
      expect(client.current.frame?.tMs).toBe(600);
    });
    expect(client.current.frames).toBe(2);
    client.stop();
  });

  it("reconnects with backoff, but stops on the run socket's terminal close codes", () => {
    vi.useFakeTimers();
    try {
      const { list, factory } = sockets();
      const client = new PreviewClient<string>({ runId: "r1", decode: vi.fn(), socket: factory, random: () => 0.5 });
      client.start();
      list[0]?.shut(1006);
      expect(client.current.connection).toBe("reconnecting");
      vi.advanceTimersByTime(backoffDelay(0, () => 0.5));
      expect(list).toHaveLength(2);
      list[1]?.shut(4404);
      expect(client.current.connection).toBe("closed");
      expect(client.current.closeReason).toBe("not_found");
      vi.advanceTimersByTime(60_000);
      expect(list).toHaveLength(2);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("push capture (/ws/push)", () => {
  const READY = JSON.stringify({
    type: "ready",
    stream_id: "s1",
    watching: true,
    limits: { max_bytes: 2_000_000, max_fps: 10, burst: 10, max_width: 1920, max_height: 1080, idle_timeout_s: 60 },
  });

  it("sends frames after ready at 5 fps, counts acks and rejections", async () => {
    vi.useFakeTimers();
    try {
      const { list, factory } = sockets();
      const grab = vi.fn(() => Promise.resolve(new Blob([new Uint8Array([0xff, 0xd8, 0xff, 0xd9])], { type: "image/jpeg" })));
      const client = new PushClient({ streamId: "s1", grab, socket: factory });
      client.start();
      const s = list[0];
      if (!s) throw new Error("no socket");
      expect(s.url).toMatch(/\/ws\/push\/s1$/);
      s.open();
      s.message(READY);
      await vi.advanceTimersByTimeAsync(0);
      expect(s.sent).toHaveLength(1);
      expect(grab).toHaveBeenCalledWith({ maxWidth: 640, maxHeight: 640, maxBytes: 2_000_000 });
      s.message(JSON.stringify({ type: "ack", seq: 1, t_ms: 0 }));
      await vi.advanceTimersByTimeAsync(200);
      expect(s.sent).toHaveLength(2);
      s.message(JSON.stringify({ type: "rejected", seq: 2, reason: "too_large", detail: "too big" }));
      const state = client.getSnapshot();
      expect(state.acked).toBe(1);
      expect(state.rejected).toBe(1);
      expect(state.lastRejection?.reason).toBe("too_large");
      client.stop();
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not run ahead of the server: at most MAX_IN_FLIGHT frames without a verdict", async () => {
    vi.useFakeTimers();
    try {
      const { list, factory } = sockets();
      const client = new PushClient({ streamId: "s1", grab: () => Promise.resolve(new Blob(["x"])), socket: factory });
      client.start();
      list[0]?.open();
      list[0]?.message(READY);
      await vi.advanceTimersByTimeAsync(2_000);
      expect(list[0]?.sent).toHaveLength(MAX_IN_FLIGHT);
      client.stop();
    } finally {
      vi.useRealTimers();
    }
  });

  it("while the stream is not started, sends one keep-alive frame every few seconds", async () => {
    vi.useFakeTimers();
    try {
      const { list, factory } = sockets();
      const client = new PushClient({ streamId: "s1", grab: () => Promise.resolve(new Blob(["x"])), socket: factory });
      client.start();
      list[0]?.open();
      list[0]?.message(READY.replace('"watching":true', '"watching":false'));
      await vi.advanceTimersByTimeAsync(0);
      list[0]?.message(JSON.stringify({ type: "rejected", seq: 1, reason: "not_watching", detail: null }));
      await vi.advanceTimersByTimeAsync(NOT_WATCHING_PROBE_MS - 400);
      expect(list[0]?.sent).toHaveLength(1);
      await vi.advanceTimersByTimeAsync(600);
      expect(list[0]?.sent).toHaveLength(2);
      expect(pushStatus(client.getSnapshot()).text).toMatch(/once the stream is started/);
      client.stop();
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([
    [4409, "second_producer", /Another tab or device/],
    [4408, "idle", /nothing was sent for a minute/],
    [4401, "session", /session ended/],
  ] as const)("close %i stops with a reason (%s)", (code, reason, text) => {
    const { list, factory } = sockets();
    const client = new PushClient({ streamId: "s1", grab: vi.fn(), socket: factory });
    client.start();
    list[0]?.shut(code);
    expect(client.getSnapshot().closeReason).toBe(reason);
    expect(pushStatus(client.getSnapshot()).text).toMatch(text);
    expect(list).toHaveLength(1);
  });

  it("fits frames within the limits and never scales up", () => {
    expect(fitWithin(1920, 1080, 640, 640)).toEqual({ w: 640, h: 360 });
    expect(fitWithin(320, 240, 640, 640)).toEqual({ w: 320, h: 240 });
  });

  it("explains instead of failing when the page is not a secure context", () => {
    vi.stubGlobal("isSecureContext", false);
    expect(captureUnavailable("webcam")).toMatch(/HTTPS or from localhost/);
  });
});

describe("server-sent events", () => {
  it("parses events split across chunks, with CRLF and comments", () => {
    const p = new SseParser();
    expect(p.push("event: citations\r\ndata: {\"a\"")).toEqual([]);
    expect(p.push(":1}\r")).toEqual([]);
    const out = p.push("\n\r\n: keep-alive\n\nevent: chunk\ndata: {\"text\":\"Hi\"}\n\n");
    expect(out).toEqual([
      { event: "citations", data: "{\"a\":1}" },
      { event: "chunk", data: "{\"text\":\"Hi\"}" },
    ]);
    expect(p.push("event: done\ndata: {}")).toEqual([]);
    expect(p.end()).toEqual([{ event: "done", data: "{}" }]);
  });

  it("builds the answer from citations, chunks and done", () => {
    let s: AskState = { phase: "waiting", question: "q", mode: null, citations: [], text: "", error: null };
    s = applyAskEvent(s, "citations", JSON.stringify({ mode: "model", citations: [{ n: 1 }] }));
    s = applyAskEvent(s, "chunk", JSON.stringify({ text: "The van left " }));
    s = applyAskEvent(s, "chunk", JSON.stringify({ text: "at 14:02 [1]." }));
    expect(s.phase).toBe("streaming");
    s = applyAskEvent(s, "done", "{}");
    expect(s).toMatchObject({ phase: "done", mode: "model", text: "The van left at 14:02 [1]." });
    expect(s.citations).toHaveLength(1);
  });

  it("splits citation markers, including [1, 3]", () => {
    expect(splitCitations("A [1] and B [2, 3].")).toEqual([
      { kind: "text", text: "A " },
      { kind: "cite", n: 1 },
      { kind: "text", text: " and B " },
      { kind: "cite", n: 2 },
      { kind: "cite", n: 3 },
      { kind: "text", text: "." },
    ]);
  });

  it("links a moment to its run, paused at its start", () => {
    expect(momentLink({ stream_id: "s 1", run_id: "r1", start_ms: 4200 })).toBe("/live/s%201?run=r1&t=4200");
    expect(momentLink({ stream_id: "s1", run_id: null, start_ms: 0 })).toBe("/live/s1");
  });
});

describe("monitor schedules and health", () => {
  it("validates windows: days, HH:MM, start = end", () => {
    const draft = {
      mode: "windows" as const,
      timezone: "Europe/Berlin",
      windows: [
        { days: [], start: "07:00", end: "19:00" },
        { days: ["mon" as const], start: "7:00", end: "19:00" },
        { days: ["mon" as const], start: "08:00", end: "08:00" },
        { days: ["sat" as const], start: "22:00", end: "06:00" },
      ],
    };
    const errors = validateSchedule(draft);
    expect(Object.keys(errors.windows)).toEqual(["0", "1", "2"]);
    expect(validateSchedule({ ...draft, windows: [] }).schedule).toMatch(/at least one window/);
    expect(validateSchedule({ ...draft, mode: "always" }).windows).toEqual({});
  });

  it("stores days in week order and drops windows for always", () => {
    const s = toSchedule({ mode: "windows", timezone: "UTC", windows: [{ days: ["fri", "mon"], start: "07:00", end: "19:00" }] });
    expect(s.windows[0]?.days).toEqual(["mon", "fri"]);
    expect(toSchedule({ mode: "always", timezone: "UTC", windows: [{ days: ["mon"], start: "07:00", end: "08:00" }] }).windows).toEqual([]);
  });

  it("describes schedules in a line", () => {
    expect(daysText(["mon", "tue", "wed", "thu", "fri"])).toBe("Mon–Fri");
    expect(daysText(["sat", "sun"])).toBe("Sat, Sun");
    expect(daysText(["mon", "wed", "thu", "fri", "sun"])).toBe("Mon, Wed–Fri, Sun");
    expect(describeSchedule({ mode: "windows", timezone: "Europe/Berlin", windows: [{ days: ["sat"], start: "22:00", end: "06:00" }] })).toBe(
      "Sat 22:00–06:00 (next day) (Europe/Berlin)",
    );
    expect(describeSchedule(null)).toBe("Always");
  });

  it("puts health in words: state, reason, frame age, outages, retry", () => {
    const [running, degraded, waiting] = SAMPLE_MONITORS;
    if (!running || !degraded || !waiting) throw new Error("fixtures");
    expect(healthState(running.health)).toEqual({ tone: "ok", label: "Running" });
    expect(healthState(degraded.health).tone).toBe("warn");
    // The cause is decided from the stable code; no wording is read.
    expect(healthDetail(degraded.health)).toBe("The camera cannot be reached.");
    expect(healthRaw(degraded.health)).toContain("Connection refused");
    expect(healthState({ ...running.health, state: "degraded", reason: "reduced" }).label).toBe("Running with less");
    expect(healthState({ ...running.health, state: "degraded", reason: "fast_endpoint_down" }).label).toBe("Running with less");
    expect(healthState({ ...running.health, state: "degraded", reason: "stalled" }).label).toBe("Degraded");
    expect(healthState({ ...running.health, state: "degraded", reason: null }).label).toBe("Running with less");
    for (const code of ["auth_failed", "unreachable", "stalled", "bad_stream", "ended", "blocked", "ffmpeg_missing"]) {
      expect(cameraTrouble(code), code).toBe(true);
    }
    for (const code of ["reduced", "outside_schedule", "no_asks", "failed", null, undefined]) {
      expect(cameraTrouble(code), String(code)).toBe(false);
    }
    expect(healthFacts(degraded.health)).toEqual(["last frame 42 s ago", "2 outages this run"]);
    // Wording that looks like the old prefixes changes nothing.
    expect(healthState({ ...running.health, state: "degraded", reason: "reduced", detail: "source unreachable: x" }).label).toBe("Running with less");
    const noted = { ...degraded.health, notes: [{ code: "deep_down", text: "The deep model is down." }, { code: "deep_down", text: "The deep model is down." }, { code: "x", text: "  " }] };
    expect(healthNotes(noted)).toEqual(["The deep model is down."]);
    expect(healthNotes({ notes: [] })).toEqual([]);
    expect(healthDetail({ detail: null })).toBeNull();
    expect(healthRaw({ raw: "  " })).toBeNull();
    expect(cadenceTruth(null).applied).toBeNull();
    expect(cadenceTruth({ cadence_preset_applied: false, cadence_preset_note: "Stored only." })).toEqual({ applied: false, note: "Stored only." });
    expect(healthFacts(waiting.health)).toContain("retry in 40 s");
    expect(formatSeconds(3_725)).toBe("1 h 2 min");
  });

  it("tells the stream kind from the URL", () => {
    expect(kindOfUrl("rtsps://cam/x")).toBe("rtsp");
    expect(kindOfUrl("https://cam/x.m3u8")).toBe("http");
    expect(kindOfUrl("ftp://cam")).toBeNull();
  });
});

describe("problems at their fields", () => {
  it("maps validation errors by body field, and a URL-policy detail to the uri field", () => {
    const pydantic = new ApiError({
      status: 422,
      code: "request.invalid",
      title: "Invalid",
      problem: {
        type: "urn:openspan03:problem:request.invalid",
        title: "Invalid",
        status: 422,
        code: "request.invalid",
        errors: [{ loc: ["body", "retention_days"], msg: "Input should be greater than or equal to 1" }],
      },
    });
    expect(fieldErrors(pydantic)).toEqual({ retention_days: "Input should be greater than or equal to 1" });
    const policy = new ApiError({ status: 422, code: "request.invalid", title: "Invalid", detail: "the uri is not allowed: link-local address" });
    expect(fieldErrors(policy, ["uri", "name"])).toEqual({ uri: "The uri is not allowed: link-local address." });
  });

  it("says 429 upload.busy and the Range problems in words", () => {
    const busy = describeError(new ApiError({ status: 429, code: "upload.busy", title: "Busy", retryAfterS: 30 }));
    expect(busy.title).toBe("Two uploads are already running");
    expect(busy.detail).toMatch(/try again in/);
    expect(describeError(new ApiError({ status: 416, code: "media.range_not_satisfiable", title: "x" })).detail).toMatch(/Range not satisfiable/);
    expect(describeError(new ApiError({ status: 400, code: "media.malformed_range", title: "x" })).detail).toMatch(/malformed Range/);
  });

  it("repeats array query parameters", () => {
    expect(buildUrl("/api/v1/events", undefined, { stream_id: ["a", "b"], limit: 5, cursor: null })).toBe(
      "/api/v1/events?stream_id=a&stream_id=b&limit=5",
    );
  });
});

describe("events feed", () => {
  it("puts new events on top, updates known ones, and appends older pages without doubles", () => {
    const a = sampleEvent(1);
    const b = sampleEvent(2);
    const merged = mergeNewest([a, b], [sampleEvent(0), { ...a, acknowledged: true }]);
    expect(merged.added).toBe(1);
    expect(merged.items.map((e) => e.id)).toEqual(["e-0", "e-1", "e-2"]);
    expect(merged.items[1]?.acknowledged).toBe(true);
    expect(appendOlder(merged.items, [b, sampleEvent(3)]).map((e) => e.id)).toEqual(["e-0", "e-1", "e-2", "e-3"]);
  });

  it("reads states as answers and links the trace to the moment", () => {
    expect(stateView({ kind: "alert", to_state: "on" })).toEqual({ tone: "alert", text: "Yes" });
    expect(stateView({ kind: "state_change", to_state: "0" })).toEqual({ tone: "no", text: "0" });
    expect(stateView({ kind: "state_change", to_state: "unknown" }).tone).toBe("unsure");
    expect(traceLink({ stream_id: "s1", run_id: "r1", start_ms: 9000 })).toBe("/live/s1?run=r1&t=9000");
  });
});

describe("stage layout", () => {
  it("letterboxes and scales small media up, at most 3x", () => {
    expect(stageRect(1280, 720, 320, 180)).toEqual({ x: 160, y: 90, w: 960, h: 540 });
    expect(stageRect(1280, 720, 1920, 1080)).toEqual({ x: 0, y: 0, w: 1280, h: 720 });
    expect(stageRect(1280, 720, 640, 480)).toEqual({ x: 160, y: 0, w: 960, h: 720 });
    expect(MAX_UPSCALE).toBe(3);
  });

  it("says how far the live frame trails", () => {
    expect(latencyText(20)).toBe("now");
    expect(latencyText(420)).toBe("0.4 s behind");
    expect(latencyText(15_000)).toBe("15 s behind");
  });
});
