/*
 * Ribbon binning: turn a track's decisions into drawable cells for the current view.
 * Zoomed in, every decision is its own cell; zoomed out, decisions sharing a pixel
 * column are merged (dominant answer, its mean confidence, carried if most were). A
 * column where most beats abstained is "cannot tell", as the server's buckets are.
 * Cost is O(decisions in view + columns), with no allocation per frame.
 */
import type { Track } from "@/features/watch/store/track";

export type Cells = {
  count: number;
  x0: Float32Array;
  x1: Float32Array;
  /** Option index, -1 when abstained. */
  ans: Int16Array;
  conf: Float32Array;
  carried: Uint8Array;
};

export function createCells(capacity: number): Cells {
  return {
    count: 0,
    x0: new Float32Array(capacity),
    x1: new Float32Array(capacity),
    ans: new Int16Array(capacity),
    conf: new Float32Array(capacity),
    carried: new Uint8Array(capacity),
  };
}

/** Enough room for every column of a canvas this wide, zoomed in or out. */
export function cellsCapacity(width: number): number {
  return Math.ceil(width) * 2 + 8;
}

const MAX_OPTIONS = 64;
const counts = new Int32Array(MAX_OPTIONS + 1);
const confSums = new Float64Array(MAX_OPTIONS + 1);

/**
 * Append the cells of `track` between t0 and t1 (ms) on a canvas `width` px wide.
 * A decision lasts until the next one, at most `maxGapMs` (a gap in the data stays
 * empty). `clipFrom`/`clipTo` restrict which decisions are used (history vs window).
 */
export function binTrack(
  track: Track,
  t0: number,
  t1: number,
  width: number,
  out: Cells,
  maxGapMs: number,
  clipFrom = Number.NEGATIVE_INFINITY,
  clipTo = Number.POSITIVE_INFINITY,
): void {
  const span = t1 - t0;
  if (span <= 0 || width <= 0 || track.n === 0) return;
  const scale = width / span;
  const t = track.t;
  const ans = track.ans;
  const conf = track.conf;
  const carried = track.carried;
  const n = track.n;
  const from = Math.max(t0 - maxGapMs, clipFrom);
  const to = Math.min(t1, clipTo);
  let i = track.lowerBound(from);
  const end = track.lowerBound(to);
  const cap = out.x0.length;

  let col = -1;
  let colSamples = 0;
  let colCarried = 0;
  let touchedMax = 0;

  const flush = () => {
    if (colSamples === 0 || out.count >= cap) return;
    let best = 0;
    let bestCount = -1;
    const abstained = counts[0] ?? 0;
    // Mostly abstained: cannot tell. Otherwise the most frequent answer.
    for (let k = abstained * 2 > colSamples ? 0 : 1; k <= touchedMax; k++) {
      const c = counts[k] ?? 0;
      if (c > bestCount) {
        bestCount = c;
        best = k;
      }
    }
    const o = out.count++;
    out.x0[o] = col;
    out.x1[o] = Math.min(col + 1, width);
    out.ans[o] = best - 1;
    out.conf[o] = (confSums[best] ?? 0) / Math.max(1, bestCount);
    out.carried[o] = colCarried * 2 > colSamples ? 1 : 0;
    counts.fill(0, 0, touchedMax + 1);
    confSums.fill(0, 0, touchedMax + 1);
    colSamples = 0;
    colCarried = 0;
    touchedMax = 0;
  };

  for (; i < end; i++) {
    const ti = t[i] ?? 0;
    const next = i + 1 < n ? (t[i + 1] ?? ti) : Number.POSITIVE_INFINITY;
    const until = Math.min(next, ti + maxGapMs, clipTo);
    const xs = (ti - t0) * scale;
    const xe = (until - t0) * scale;
    if (xe <= 0) continue;
    if (xe - xs >= 1) {
      flush();
      col = -1;
      if (out.count >= cap) break;
      const o = out.count++;
      out.x0[o] = Math.max(0, xs);
      out.x1[o] = Math.min(width, xe);
      out.ans[o] = ans[i] ?? -1;
      out.conf[o] = conf[i] ?? 0;
      out.carried[o] = carried[i] ?? 0;
      continue;
    }
    const c = Math.max(0, Math.floor(xs));
    if (c !== col) {
      flush();
      col = c;
    }
    const k = Math.min(MAX_OPTIONS, (ans[i] ?? -1) + 1);
    counts[k] = (counts[k] ?? 0) + 1;
    confSums[k] = (confSums[k] ?? 0) + (conf[i] ?? 0);
    if (k > touchedMax) touchedMax = k;
    colSamples += 1;
    if (carried[i] === 1) colCarried += 1;
  }
  flush();
}

export type View = { start: number; end: number };

export const MIN_SPAN_MS = 5_000;

/** Zoom by `factor` (<1 zooms in) keeping `anchor` at the same place on screen. */
export function zoomView(view: View, factor: number, anchor: number, maxEnd: number): View {
  const span = view.end - view.start;
  // Never narrower than now when zooming out, never wider than the run (or the view).
  const maxSpan = Math.max(MIN_SPAN_MS, maxEnd, factor > 1 ? span : 0);
  const next = Math.min(maxSpan, Math.max(MIN_SPAN_MS, span * factor));
  const ratio = span > 0 ? (anchor - view.start) / span : 1;
  return clampView({ start: anchor - ratio * next, end: anchor - ratio * next + next }, maxEnd);
}

/** Keep the view inside [0, max(maxEnd, span)]. */
export function clampView(view: View, maxEnd: number): View {
  const span = view.end - view.start;
  let start = view.start;
  const limit = Math.max(maxEnd, span);
  if (start + span > limit) start = limit - span;
  if (start < 0) start = 0;
  return { start, end: start + span };
}

/** The view that ends at `head` (Live follow). */
export function followView(view: View, head: number): View {
  const span = view.end - view.start;
  const end = Math.max(head, span);
  return { start: end - span, end };
}

/** Readable tick spacing for a view of `spanMs` across `width` px. */
export function tickStep(spanMs: number, width: number, minPx = 90): number {
  const steps = [1e3, 2e3, 5e3, 10e3, 15e3, 30e3, 60e3, 120e3, 300e3, 600e3, 900e3, 1800e3, 3600e3, 7200e3];
  const msPerPx = spanMs / Math.max(1, width);
  return steps.find((s) => s / msPerPx >= minPx) ?? 7200e3;
}
