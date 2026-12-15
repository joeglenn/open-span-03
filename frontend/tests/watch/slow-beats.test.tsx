/*
 * Boxes and the detector count with slow beats (review 2, finding 1): a beat carries the
 * result of the previous beat's frame, so with beats over 2 s apart the result is more than
 * 2 s older than the frame on screen. It must still be drawn (marked with its age) and its
 * count still shown as driving the state, up to a hard cap.
 */
import { describe, expect, it } from "vitest";

import { heuristicCompile } from "@/features/watch/api/mock/compile";
import type { BeatLocalization, BeatMessage } from "@/features/watch/api/types";
import { LiveStore } from "@/features/watch/store/liveStore";
import { countSources } from "@/features/watch/store/selectors";

function beat(t: number, loc: BeatLocalization[]): BeatMessage {
  return {
    type: "beat",
    t_ms: t,
    effective_hz: 0.4,
    asks: [{ ask_id: "a1", answer: "2", confidence: 0.9, state: "2", carried: false, probs: {} }],
    loc,
    events: [],
  };
}

const item = (t: number): BeatLocalization => ({
  ask_id: "a1",
  w: 1,
  h: 1,
  grid: "AA==",
  boxes: [[0, 0, 1, 1]],
  tracks: [{ id: 1, box: [0, 0, 1, 1], score: 0.9 }],
  count: 2,
  source: "detector",
  t_ms: t,
});

describe("slow beats", () => {
  it("draws the previous beat's boxes when beats are 2.4 s apart, and says how old they are", () => {
    const store = new LiveStore();
    store.ingest(beat(2400, [item(0)]));
    expect(store.locFor("a1", 2400, 200, 2000)).toMatchObject({ ageMs: 2400, stale: true });
    // still shown until a beat and a half has passed, then gone
    expect(store.locFor("a1", 3600, 200, 2000)).toBeDefined();
    expect(store.locFor("a1", 3601, 200, 2000)).toBeUndefined();
  });

  it("keeps the 2 s limit when beats are fast", () => {
    const store = new LiveStore();
    store.ingest(beat(400, [item(0)]));
    expect(store.locFor("a1", 2000, 200, 2000)).toBeDefined();
    expect(store.locFor("a1", 2001, 200, 2000)).toBeUndefined();
  });

  it("never draws a result older than the hard cap", () => {
    const store = new LiveStore();
    store.ingest(beat(20_000, [item(0)]));
    expect(store.locFor("a1", 20_000, 200, 2000)).toBeUndefined();
    store.ingest(beat(7_000 + 20_000, [item(20_000)]));
    expect(store.locFor("a1", 27_000, 200, 2000)).toBeDefined(); // 7 s old, 4.7 beats... within 8 s
    expect(store.locFor("a1", 28_001, 200, 2000)).toBeUndefined();
  });

  it("shows the detector count as driving the state with slow beats", () => {
    const spec = { ...heuristicCompile("How many cars?"), target: "car" };
    const store = new LiveStore();
    store.ingest(beat(2400, [item(0)]));
    const loc = store.countAt("a1", 2400);
    expect(countSources(spec, loc, 2400, "3", true)).toMatchObject({ detector: "2", drives: "detector" });
    expect(countSources(spec, loc, 9000, "3", true)).toMatchObject({ detector: null, drives: "model" });
  });
});
