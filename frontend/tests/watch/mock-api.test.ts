import { describe, expect, it, vi } from "vitest";

import { heuristicCompile } from "@/features/watch/api/mock/compile";
import { createMockWatchApi } from "@/features/watch/api/mock/mockWatchApi";
import { decisionAt, evaluatedAt, eventsIn, localizationAt, seedOf, truthAt, type ScriptAsk } from "@/features/watch/api/mock/script";
import type { BeatMessage, RunMessage } from "@/features/watch/api/types";
import { previewLine, validateSpec } from "@/features/watch/spec";

describe("mock compiler (the plan's heuristic step)", () => {
  it.each([
    ["Looking at the camera?", "Yes/No · checks 2x/s · locates 'camera'"],
    ["What is below?", "One of 6 · checks 1x/s"],
    ["Which vehicle is passing?", "One of 7 · checks 1x/s · locates 'vehicle'"],
    ["Is she holding food?", "Yes/No · checks 2x/s · locates 'food'"],
    ["Is there a person?", "Yes/No · checks 2x/s · locates 'person'"],
    ["Are the street lights on?", "Yes/No · checks 2x/s · locates 'street lights'"],
    ["How many people?", "Count 0-10 · checks 1x/s · locates 'person'"],
    ["Both hands on the keyboard?", "Yes/No · checks 2x/s · locates 'hands'"],
    ["Is the street crowded?", "Yes/No · checks 2x/s · locates 'street'"],
    ["How many animals?", "Count 0-10 · checks 1x/s · locates 'animal'"],
  ])("%s -> %s", (question, line) => {
    const spec = heuristicCompile(question);
    expect(validateSpec(spec)).toEqual({});
    expect(previewLine(spec)).toBe(line);
    if (spec.kind === "count") expect(spec.options.map((o) => o.key).slice(-2)).toEqual(["11_plus", "abstain"]);
  });
});

function scriptAsk(question: string, createdAt = 0): ScriptAsk {
  return { id: "a1", spec: heuristicCompile(question), createdAt, enabled: true, seed: seedOf(question) };
}

describe("scripted answers", () => {
  it("start with no, flip to yes after 3 s: an event soon after adding an ask", () => {
    const ask = scriptAsk("Is there a person?", 10_000);
    expect(truthAt(ask, 10_000)).toBe("no");
    expect(truthAt(ask, 13_000)).toBe("yes");
    const events = eventsIn(ask, 10_000, 14_000);
    expect(events).toEqual([{ id: "a1-13000", ask_id: "a1", kind: "state_change", to: "on", t_ms: 13_000 }]);
  });

  it("goes none -> motorbike for 'Which vehicle is passing?'", () => {
    const ask = scriptAsk("Which vehicle is passing?");
    expect(truthAt(ask, 0)).toBe("none");
    expect(truthAt(ask, 4_000)).toBe("motorbike");
  });

  it("evaluates at the ask's cadence and carries in between", () => {
    const ask = scriptAsk("Is there a person?"); // 2 Hz on a 5 Hz beat
    const carried = [0, 200, 400, 600, 800, 1000].map((t) => decisionAt(ask, t).carried);
    expect(carried.filter((c) => !c)).toHaveLength(3);
    expect(evaluatedAt(ask, 600)).toBeLessThanOrEqual(600);
  });

  it("is deterministic and keeps probabilities in range", () => {
    const ask = scriptAsk("How many people?");
    for (let t = 0; t < 60_000; t += 200) {
      const d = decisionAt(ask, t);
      expect(decisionAt(ask, t)).toEqual(d);
      expect(d.confidence).toBeGreaterThan(0);
      expect(d.confidence).toBeLessThan(1);
    }
  });

  it("localizes only when the target is there", () => {
    const ask = scriptAsk("Is there a person?");
    expect(localizationAt(ask, 1_000)).toBeNull();
    const loc = localizationAt(ask, 5_000);
    expect(loc).toMatchObject({ w: 32, h: 18 });
    expect(loc?.boxes).toHaveLength(1);
  });
});

describe("mock Watch API", () => {
  it("serves the demo stream, its asks and status", async () => {
    const api = createMockWatchApi({ latencyMs: 0, renderFrames: false, now: () => 1_000_000 });
    const [stream] = await api.listStreams();
    expect(stream?.kind).toBe("demo");
    const asks = await api.listAsks(stream?.id ?? "");
    expect(asks.map((a) => a.question)).toContain("Which vehicle is passing?");
    const status = await api.getStatus(stream?.id ?? "");
    expect(status).toMatchObject({ state: "running", head_ms: 42_000, mode: "live" });
    expect(status.run_id).toEqual(expect.any(String));
    expect(status.demand_hz).toBeGreaterThan(0);
  });

  it("downsamples decisions to max_points", async () => {
    const api = createMockWatchApi({ scenario: "long", latencyMs: 0, renderFrames: false, now: () => 0 });
    const [stream] = await api.listStreams();
    const status = await api.getStatus(stream?.id ?? "");
    const page = await api.getDecisions(status.run_id ?? "", { from_ms: 0, to_ms: 7_200_000, max_points: 1000 });
    expect(page.series).toHaveLength(8);
    expect(page.series[0]?.t_ms.length).toBeLessThanOrEqual(1001);
    expect(page.step_ms).toBeGreaterThan(0);
  });

  it("streams beats from the resume point, then live", async () => {
    vi.useFakeTimers();
    let now = 1_000_000;
    const api = createMockWatchApi({ latencyMs: 0, renderFrames: false, now: () => now });
    const [stream] = await api.listStreams();
    const messages: RunMessage[] = [];
    const { run_id: runId } = await api.getStatus(stream?.id ?? "");
    const socket = api.connectRun(runId ?? "", 41_000, {
      onOpen: () => undefined,
      onMessage: (m) => messages.push(m),
      onClose: () => undefined,
    });
    vi.advanceTimersByTime(20);
    const beats = messages.filter((m): m is BeatMessage => m.type === "beat");
    expect(messages[0]).toMatchObject({ type: "status", state: "running" });
    expect(beats.map((b) => b.t_ms)).toEqual([41_200, 41_400, 41_600, 41_800, 42_000]);
    now += 400;
    vi.advanceTimersByTime(200);
    expect(messages.at(-1)).toMatchObject({ type: "beat", t_ms: 42_400 });
    socket.close();
    vi.useRealTimers();
  });

  it("forces states: error, empty, paused, offline", async () => {
    await expect(createMockWatchApi({ scenario: "error", latencyMs: 0 }).listStreams()).rejects.toMatchObject({
      code: "network.unreachable",
    });
    expect(await createMockWatchApi({ scenario: "empty", latencyMs: 0 }).listStreams()).toEqual([]);
    const paused = createMockWatchApi({ scenario: "paused", latencyMs: 0, renderFrames: false });
    const [s] = await paused.listStreams();
    expect(await paused.getStatus(s?.id ?? "")).toMatchObject({ state: "paused", reason: "the fast endpoint is down" });

    vi.useFakeTimers();
    const offline = createMockWatchApi({ scenario: "offline", latencyMs: 0, renderFrames: false });
    const closed = vi.fn();
    offline.connectRun("r", null, { onOpen: () => undefined, onMessage: () => undefined, onClose: closed });
    vi.advanceTimersByTime(50);
    expect(closed).toHaveBeenCalledWith(1006);
    vi.useRealTimers();
  });

  it("creates file streams from uploads and asks with a spec", async () => {
    const api = createMockWatchApi({ scenario: "empty", latencyMs: 0, renderFrames: false });
    const upload = await api.upload(new File(["x"], "clip.mp4", { type: "video/mp4" }));
    const stream = await api.createStream({ name: "clip", kind: "file", upload_id: upload.id });
    expect(stream.kind).toBe("file");
    expect(api.mediaUrl("nope")).toBeNull();
    const ask = await api.createAsk(stream.id, { question: "Is there a person?", spec: heuristicCompile("Is there a person?") });
    expect((await api.listAsks(stream.id)).map((a) => a.id)).toEqual([ask.id]);
    await api.updateAsk(stream.id, ask.id, { enabled: false });
    expect((await api.listAsks(stream.id))[0]?.enabled).toBe(false);
    await api.deleteAsk(stream.id, ask.id);
    expect(await api.listAsks(stream.id)).toEqual([]);
  });
});
