import { describe, expect, it } from "vitest";

import {
  binTrack,
  cellsCapacity,
  clampView,
  createCells,
  followView,
  MIN_SPAN_MS,
  tickStep,
  zoomView,
} from "@/components/decision-ribbon/binning";
import { Track } from "@/features/watch/store/track";

function track(values: [number, string | null, number, boolean?][]): Track {
  const tr = new Track(100_000);
  for (const [t, a, c, carried] of values) tr.insert(t, a, c, carried ?? false);
  return tr;
}

describe("binTrack", () => {
  it("zoomed in: one cell per decision, lasting until the next", () => {
    const tr = track([
      [0, "no", 0.9],
      [1000, "yes", 0.8, true],
      [2000, null, 0.3],
    ]);
    const out = createCells(cellsCapacity(100));
    binTrack(tr, 0, 4000, 100, out, 1000);
    expect(out.count).toBe(3);
    expect(Array.from(out.x0.subarray(0, 3))).toEqual([0, 25, 50]);
    expect(Array.from(out.x1.subarray(0, 3))).toEqual([25, 50, 75]);
    expect(tr.keys[out.ans[0] ?? -1]).toBe("no");
    expect(out.carried[1]).toBe(1);
    expect(out.ans[2]).toBe(-1);
  });

  it("leaves gaps longer than maxGapMs empty", () => {
    const tr = track([
      [0, "yes", 0.9],
      [10_000, "yes", 0.9],
    ]);
    const out = createCells(cellsCapacity(100));
    binTrack(tr, 0, 10_000, 100, out, 1000);
    expect(out.x1[0]).toBeCloseTo(10);
  });

  it("zoomed out: merges a column into its dominant answer", () => {
    const tr = new Track(10_000);
    // 100 decisions per 10 px column: 70 yes (0.8), 30 no.
    for (let i = 0; i < 1000; i++) tr.insert(i * 10, i % 10 < 7 ? "yes" : "no", i % 10 < 7 ? 0.8 : 0.6, i % 10 < 6);
    const out = createCells(cellsCapacity(10));
    binTrack(tr, 0, 10_000, 10, out, 200);
    expect(out.count).toBe(10);
    for (let c = 0; c < 10; c++) {
      expect(tr.keys[out.ans[c] ?? -1]).toBe("yes");
      expect(out.conf[c]).toBeCloseTo(0.8);
      expect(out.carried[c]).toBe(1);
      expect(out.x0[c]).toBe(c);
    }
  });

  it("zoomed out: a mostly abstained column is 'cannot tell'; otherwise abstentions lose", () => {
    const tr = new Track(10_000);
    // Column 0: 6 of 10 abstained (cannot tell). Column 1: 4 abstained, 4 yes, 2 no -> yes.
    for (let i = 0; i < 10; i++) tr.insert(i * 10, i < 6 ? null : "no", 0.5, false);
    for (let i = 0; i < 10; i++) tr.insert(100 + i * 10, i < 4 ? null : i < 8 ? "yes" : "no", 0.5, false);
    const out = createCells(cellsCapacity(2));
    binTrack(tr, 0, 200, 2, out, 20);
    expect(out.ans[0]).toBe(-1);
    expect(tr.keys[out.ans[1] ?? -1]).toBe("yes");
  });

  it("only uses decisions inside the clip range", () => {
    const tr = track([
      [0, "no", 0.9],
      [1000, "yes", 0.9],
      [2000, "yes", 0.9],
    ]);
    const out = createCells(cellsCapacity(30));
    binTrack(tr, 0, 3000, 30, out, 1000, 1000, 3000);
    expect(out.count).toBe(2);
    expect(out.x0[0]).toBe(10);
  });

  it("never writes past its capacity", () => {
    const tr = new Track(100_000);
    for (let i = 0; i < 50_000; i++) tr.insert(i * 200, i % 2 ? "yes" : "no", 0.9, false);
    const out = createCells(cellsCapacity(500));
    binTrack(tr, 0, 10_000_000, 500, out, 1000);
    expect(out.count).toBeLessThanOrEqual(out.x0.length);
  });
});

describe("views", () => {
  it("zooms around an anchor and clamps to the run", () => {
    const v = zoomView({ start: 0, end: 60_000 }, 0.5, 30_000, 60_000);
    expect(v).toEqual({ start: 15_000, end: 45_000 });
    const out = zoomView({ start: 0, end: 60_000 }, 4, 30_000, 60_000);
    expect(out).toEqual({ start: 0, end: 60_000 });
    const tiny = zoomView({ start: 0, end: 6_000 }, 0.1, 3_000, 60_000);
    expect(tiny.end - tiny.start).toBe(MIN_SPAN_MS);
  });

  it("follows the live head and keeps the view inside the run", () => {
    expect(followView({ start: 0, end: 30_000 }, 100_000)).toEqual({ start: 70_000, end: 100_000 });
    expect(followView({ start: 0, end: 30_000 }, 10_000)).toEqual({ start: 0, end: 30_000 });
    expect(clampView({ start: -5_000, end: 5_000 }, 60_000)).toEqual({ start: 0, end: 10_000 });
  });

  it("picks readable tick steps", () => {
    expect(tickStep(60_000, 1200)).toBe(5_000);
    expect(tickStep(7_200_000, 1200)).toBe(600_000);
  });
});
