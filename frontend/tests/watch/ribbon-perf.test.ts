import { describe, expect, it } from "vitest";

import { binTrack, cellsCapacity, createCells } from "@/components/decision-ribbon/binning";
import { MAX_GAP_MS } from "@/components/decision-ribbon/draw";
import { Track } from "@/features/watch/store/track";

/**
 * Ribbon binning cost for the worst case the Watch view keeps in memory: 2 hours at
 * 5 beats a second for 8 asks (288,000 decisions), on a 1,400 px canvas. Binning is
 * the part of a frame that grows with the data; drawing is measured in the browser
 * (e2e). The numbers are printed for the report.
 */
const ASKS = 8;
const BEATS = 2 * 3600 * 5;
const WIDTH = 1400;

function bigTracks(): Track[] {
  return Array.from({ length: ASKS }, (_, a) => {
    const track = new Track(BEATS);
    for (let i = 0; i < BEATS; i++) {
      const block = Math.floor(i / (25 + a * 3));
      track.insert(i * 200, block % 3 === 0 ? "yes" : block % 7 === 0 ? null : "no", 0.6 + ((i * 7) % 40) / 100, i % 5 > 1);
    }
    return track;
  });
}

function timeIt(fn: () => void, runs: number): { median: number; p95: number } {
  const times: number[] = [];
  for (let r = 0; r < runs; r++) {
    const t0 = performance.now();
    fn();
    times.push(performance.now() - t0);
  }
  times.sort((x, y) => x - y);
  return { median: times[Math.floor(runs / 2)] ?? 0, p95: times[Math.floor(runs * 0.95)] ?? 0 };
}

describe("ribbon binning performance (2 h x 5 Hz x 8 asks)", () => {
  const tracks = bigTracks();
  const cells = createCells(cellsCapacity(WIDTH) * 2);
  const binAll = (start: number, end: number) => {
    for (const track of tracks) {
      cells.count = 0;
      binTrack(track, start, end, WIDTH, cells, MAX_GAP_MS);
    }
  };

  it("holds 288,000 decisions", () => {
    expect(tracks.reduce((n, t) => n + t.n, 0)).toBe(ASKS * BEATS);
  });

  it.each([
    ["whole run (2 h)", 0, BEATS * 200],
    ["10 minutes", 3_000_000, 3_600_000],
    ["1 minute", 3_000_000, 3_060_000],
  ])("bins %s within a frame budget", (label, start, end) => {
    binAll(start, end); // warm up
    const { median, p95 } = timeIt(() => {
      binAll(start, end);
    }, 40);
    console.log(`ribbon-perf bin ${label}: median ${median.toFixed(2)} ms, p95 ${p95.toFixed(2)} ms (8 asks, ${WIDTH} px)`);
    // The budget for the whole frame is 8 ms; binning must leave room for drawing.
    expect(median).toBeLessThan(8);
  });
});
