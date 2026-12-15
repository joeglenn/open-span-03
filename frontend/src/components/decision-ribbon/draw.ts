/*
 * Drawing the decision ribbon on a 2D canvas. Cells are batched into one path per
 * (answer tone, opacity step) so a frame costs a handful of fills, whatever the
 * amount of data: colour = answer, opacity = confidence, hatch = carried,
 * hollow = abstained. Count asks draw bars with their numbers.
 */
import type { Answer } from "@/components/AnswerChip";
import { answerView, countValue } from "@/features/watch/answers";
import type { AskSpec } from "@/features/watch/api/types";
import type { Track } from "@/features/watch/store/track";
import type { Palette } from "@/lib/palette";
import { formatTimecode } from "@/lib/time";

import { binTrack, cellsCapacity, createCells, tickStep, type Cells, type View } from "./binning";

export const ROW_H = 28;
export const CELL_H = 20;
export const AXIS_H = 24;
export const TOP_PAD = 8;
/** A decision stands until the next one, but no longer than this. */
export const MAX_GAP_MS = 2_000;

export type RibbonTrack = {
  id: string;
  label: string;
  spec: AskSpec | null;
  track: Track | undefined;
  history: Track | undefined;
  enabled: boolean;
};

export type RibbonEvent = { id: string; askId: string | null; t: number; kind: string; label: string };

export type DrawInput = {
  width: number;
  height: number;
  tracks: RibbonTrack[];
  events: RibbonEvent[];
  view: View;
  playhead: number;
  head: number;
  hoverX: number | null;
  palette: Palette;
  /** Bumped when track data changed in place. */
  version: number;
};

const TONES: Answer[] = ["yes", "no", "unsure", "alert"];
/** Cells narrower than this are too small to show a hatch. */
const HATCH_MIN_PX = 4;

function parseHex(hex: string): [number, number, number] | null {
  const m = /^#([0-9a-f]{6})$/i.exec(hex.trim());
  if (!m?.[1]) return null;
  const n = parseInt(m[1], 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

/** `color` at opacity `t` over `bg`, as an opaque colour (opaque fills are cheaper). */
export function mixOver(color: string, bg: string, t: number): string {
  const a = parseHex(color);
  const b = parseHex(bg);
  if (!a || !b) return color;
  const c = a.map((v, i) => Math.round(v * t + (b[i] ?? 0) * (1 - t)));
  return `rgb(${c[0] ?? 0} ${c[1] ?? 0} ${c[2] ?? 0})`;
}
const ALPHA_STEPS = 6;

/** Per-track lookup: option index -> tone index (TONES), extended lazily as keys appear. */
function toneTable(track: Track, spec: AskSpec | null, cache: Map<Track, { n: number; spec: AskSpec | null; tones: Int8Array }>): Int8Array {
  const hit = cache.get(track);
  if (hit?.n === track.keys.length && hit.spec === spec) return hit.tones;
  const tones = new Int8Array(Math.max(1, track.keys.length));
  track.keys.forEach((key, i) => {
    tones[i] = TONES.indexOf(answerView(spec, key).tone);
  });
  cache.set(track, { n: track.keys.length, spec, tones });
  return tones;
}

export type RibbonPainter = {
  /** Time spent binning in the last rebuild (ms). */
  lastBinMs: () => number;
  /** Draw a frame; returns true when the data layer was rebuilt (binning included). */
  draw: (ctx: CanvasRenderingContext2D, input: DrawInput, dpr: number) => boolean;
};

export function createPainter(): RibbonPainter {
  let cells: Cells = createCells(cellsCapacity(2048));
  const toneCache = new Map<Track, { n: number; spec: AskSpec | null; tones: Int8Array }>();
  let hatch: CanvasPattern | null = null;
  let binMs = 0;
  let hatchColor = "";

  function hatchPattern(ctx: CanvasRenderingContext2D, color: string): CanvasPattern | null {
    if (hatch && hatchColor === color) return hatch;
    const tile = document.createElement("canvas");
    tile.width = 6;
    tile.height = 6;
    const t = tile.getContext("2d");
    if (!t) return null;
    t.strokeStyle = color;
    t.lineWidth = 1.5;
    t.beginPath();
    t.moveTo(-1, 7);
    t.lineTo(7, -1);
    t.stroke();
    hatch = ctx.createPattern(tile, "repeat");
    hatchColor = color;
    return hatch;
  }

  let runBuf = { x0: new Float32Array(0), x1: new Float32Array(0), look: new Int16Array(0), carried: new Uint8Array(0) };

  /** Cells -> runs of the same look (tone x opacity step, or -1 abstained) and carry. */
  function toRuns(c: Cells, tones: Int8Array) {
    if (runBuf.x0.length < c.count) {
      runBuf = {
        x0: new Float32Array(c.x0.length),
        x1: new Float32Array(c.x0.length),
        look: new Int16Array(c.x0.length),
        carried: new Uint8Array(c.x0.length),
      };
    }
    const used = new Uint8Array(TONES.length * ALPHA_STEPS);
    let count = 0;
    let anyCarried = false;
    let anyHollow = false;
    for (let i = 0; i < c.count; i++) {
      const a = c.ans[i] ?? -1;
      const look = a < 0 ? -1 : (tones[a] ?? 0) * ALPHA_STEPS + Math.min(ALPHA_STEPS - 1, Math.floor((c.conf[i] ?? 0) * ALPHA_STEPS));
      const x0 = c.x0[i] ?? 0;
      const x1 = Math.max(x0 + 1, c.x1[i] ?? 0);
      // Too narrow to show a hatch: the carry does not split runs.
      const carried = x1 - x0 >= HATCH_MIN_PX ? (c.carried[i] ?? 0) : 0;
      const last = count - 1;
      if (last >= 0 && runBuf.look[last] === look && runBuf.carried[last] === carried && Math.abs((runBuf.x1[last] ?? 0) - x0) < 0.01) {
        runBuf.x1[last] = x1;
        continue;
      }
      runBuf.x0[count] = x0;
      runBuf.x1[count] = x1;
      runBuf.look[count] = look;
      runBuf.carried[count] = carried;
      count += 1;
      if (look >= 0) used[look] = 1;
      else anyHollow = true;
      if (carried && look >= 0) anyCarried = true;
    }
    return { ...runBuf, count, used, anyCarried, anyHollow };
  }

  function drawTrackCells(ctx: CanvasRenderingContext2D, row: RibbonTrack, input: DrawInput, y: number): void {
    const { view, width, palette } = input;
    if (cells.x0.length < cellsCapacity(width) * 2) cells = createCells(cellsCapacity(width) * 2);
    const colors = [palette.yes, palette.no, palette.unsure, palette.alert];
    const isCount = row.spec?.kind === "count";
    const sources: [Track | undefined, number, number][] = [];
    const windowStart = row.track?.firstT ?? Number.POSITIVE_INFINITY;
    if (row.history?.n) sources.push([row.history, Number.NEGATIVE_INFINITY, windowStart]);
    // Nothing is drawn past the newest beat (plus one beat for the cell it starts).
    if (row.track?.n) sources.push([row.track, windowStart, input.head + 200]);

    for (const [track, clipFrom, clipTo] of sources) {
      if (!track) continue;
      cells.count = 0;
      const b0 = performance.now();
      binTrack(track, view.start, view.end, width, cells, MAX_GAP_MS, clipFrom, clipTo);
      binMs += performance.now() - b0;
      if (!cells.count) continue;
      if (isCount) {
        drawCountCells(ctx, track, cells, colors, palette, y, row.enabled);
        continue;
      }
      const tones = toneTable(track, row.spec, toneCache);
      // Merge neighbouring cells with the same look into runs, then fill each look
      // with plain fillRect calls (much cheaper than large rect paths).
      const runs = toRuns(cells, tones);
      const enabledAlpha = row.enabled ? 1 : 0.4;
      ctx.globalAlpha = 1;
      for (let k = 0; k < TONES.length * ALPHA_STEPS; k++) {
        if (!runs.used[k]) continue;
        const tone = Math.floor(k / ALPHA_STEPS);
        const step = k % ALPHA_STEPS;
        const alpha = enabledAlpha * (0.3 + (0.7 * (step + 1)) / ALPHA_STEPS);
        ctx.fillStyle = mixOver(colors[tone] ?? palette.yes, palette.surface0, alpha);
        for (let r = 0; r < runs.count; r++) {
          if (runs.look[r] === k) ctx.fillRect(runs.x0[r] ?? 0, y, (runs.x1[r] ?? 0) - (runs.x0[r] ?? 0), CELL_H);
        }
      }
      if (runs.anyCarried) {
        const pattern = hatchPattern(ctx, palette.surface0);
        if (pattern) {
          ctx.globalAlpha = 0.55;
          ctx.fillStyle = pattern;
          for (let r = 0; r < runs.count; r++) {
            if (runs.carried[r] === 1 && (runs.look[r] ?? -1) >= 0 && (runs.x1[r] ?? 0) - (runs.x0[r] ?? 0) >= HATCH_MIN_PX) {
              ctx.fillRect(runs.x0[r] ?? 0, y, (runs.x1[r] ?? 0) - (runs.x0[r] ?? 0), CELL_H);
            }
          }
        }
      }
      if (runs.anyHollow) {
        ctx.globalAlpha = enabledAlpha;
        ctx.strokeStyle = palette.unsure;
        ctx.lineWidth = 1;
        for (let r = 0; r < runs.count; r++) {
          if (runs.look[r] === -1) {
            const w = Math.max(1, (runs.x1[r] ?? 0) - (runs.x0[r] ?? 0));
            ctx.strokeRect((runs.x0[r] ?? 0) + 0.5, y + 0.5, Math.max(0, w - 1), CELL_H - 1);
          }
        }
      }
      ctx.globalAlpha = 1;
    }
  }

  function drawCountCells(
    ctx: CanvasRenderingContext2D,
    track: Track,
    c: Cells,
    colors: string[],
    palette: Palette,
    y: number,
    enabled: boolean,
  ): void {
    const values = track.keys.map((k) => countValue(k) ?? 0);
    let max = 1;
    for (let i = 0; i < c.count; i++) {
      const a = c.ans[i] ?? -1;
      if (a >= 0) max = Math.max(max, values[a] ?? 0);
    }
    // Bars merged into runs of the same value, filled with fillRect: zero in the "no"
    // colour, other counts in the "yes" colour, abstentions as an amber outline.
    for (const pass of [0, 1, 2] as const) {
      ctx.globalAlpha = enabled ? (pass === 2 ? 1 : 0.85) : 0.35;
      if (pass === 2) {
        ctx.strokeStyle = palette.unsure;
        ctx.lineWidth = 1;
      } else {
        ctx.fillStyle = (pass === 0 ? colors[0] : colors[1]) ?? palette.yes;
      }
      let i = 0;
      while (i < c.count) {
        const a = c.ans[i] ?? -1;
        const x0 = c.x0[i] ?? 0;
        let x1 = Math.max(x0 + 1, c.x1[i] ?? 0);
        let j = i + 1;
        while (j < c.count && c.ans[j] === a && Math.abs((c.x0[j] ?? 0) - x1) < 0.01) {
          x1 = Math.max(x1, c.x1[j] ?? 0);
          j += 1;
        }
        const v = a < 0 ? -1 : (values[a] ?? 0);
        if (pass === 2 && v < 0) ctx.strokeRect(x0 + 0.5, y + CELL_H - 3.5, Math.max(0, x1 - x0 - 1), 3);
        else if (pass === 1 && v === 0) ctx.fillRect(x0, y + CELL_H - 2, x1 - x0, 2);
        else if (pass === 0 && v > 0) {
          const h = Math.max(4, (v / max) * CELL_H);
          ctx.fillRect(x0, y + CELL_H - h, x1 - x0, h);
        }
        i = j;
      }
    }
    // Numbers where the value changes, when there is room for them.
    ctx.globalAlpha = enabled ? 1 : 0.5;
    ctx.font = "600 11px 'JetBrains Mono Variable', 'JetBrains Mono', monospace";
    ctx.textBaseline = "middle";
    ctx.fillStyle = palette.text;
    let lastLabelEnd = Number.NEGATIVE_INFINITY;
    let prev = -2;
    for (let i = 0; i < c.count; i++) {
      const a = c.ans[i] ?? -1;
      if (a === prev || a < 0) {
        prev = a;
        continue;
      }
      prev = a;
      const x = c.x0[i] ?? 0;
      let end = c.x1[i] ?? x;
      for (let j = i + 1; j < c.count && c.ans[j] === a; j++) end = c.x1[j] ?? end;
      if (x < lastLabelEnd + 6 || end - x < 18) continue;
      const text = (track.keys[a] ?? "").replace("11_plus", "11+");
      const tw = ctx.measureText(text).width;
      // Tag with a surface behind it so the number reads over any bar.
      ctx.fillStyle = palette.surface1;
      ctx.fillRect(x + 1, y + 2, tw + 6, 14);
      ctx.fillStyle = palette.text;
      ctx.fillText(text, x + 4, y + 9);
      lastLabelEnd = x + tw + 8;
    }
    ctx.globalAlpha = 1;
  }

  function drawBase(ctx: CanvasRenderingContext2D, input: DrawInput): void {
    const { width, height, tracks, view, palette } = input;
    ctx.clearRect(0, 0, width, height);
    const span = view.end - view.start;
    const xOf = (t: number) => ((t - view.start) / span) * width;

    // Row backgrounds
    ctx.fillStyle = palette.surface0;
    tracks.forEach((_, r) => {
      ctx.fillRect(0, TOP_PAD + r * ROW_H, width, CELL_H);
    });

    // Grid lines at ticks
    const step = tickStep(span, width);
    const firstTick = Math.ceil(view.start / step) * step;
    ctx.fillStyle = palette.border;
    for (let t = firstTick; t <= view.end; t += step) ctx.fillRect(Math.round(xOf(t)), TOP_PAD, 1, tracks.length * ROW_H);

    // Cells
    tracks.forEach((row, r) => {
      drawTrackCells(ctx, row, input, TOP_PAD + r * ROW_H);
    });

    // Event markers: a cap in the gap above the row, plus a tick through the row when
    // they are sparse enough not to hide the answers. Plain fillRect calls (paths with
    // many sub-paths are slow to fill); zoomed out, one cap per few pixels per row.
    const rowOf = new Map(tracks.map((t, r) => [t.id, r]));
    const inView = new Int32Array(tracks.length);
    for (const event of input.events) {
      if (event.t < view.start || event.t > view.end) continue;
      const r = rowOf.get(event.askId ?? "");
      if (r !== undefined) inView[r] = (inView[r] ?? 0) + 1;
    }
    for (const alert of [false, true]) {
      ctx.fillStyle = alert ? palette.alertFg : palette.muted;
      const lastX = new Float64Array(tracks.length).fill(Number.NEGATIVE_INFINITY);
      for (const event of input.events) {
        if ((event.kind === "alert") !== alert || event.t < view.start || event.t > view.end) continue;
        const r = rowOf.get(event.askId ?? "");
        if (r === undefined) continue;
        const x = Math.round(xOf(event.t));
        if (x - (lastX[r] ?? 0) < 6) continue;
        lastX[r] = x;
        const y = TOP_PAD + r * ROW_H;
        ctx.fillRect(x - 2, y - 5, 5, 3);
        if ((inView[r] ?? 0) * 24 <= width) ctx.fillRect(x, y - 2, 1, CELL_H + 2);
      }
    }

    // Axis
    const axisY = TOP_PAD + tracks.length * ROW_H + 2;
    ctx.fillStyle = palette.muted;
    ctx.font = "500 11px 'JetBrains Mono Variable', 'JetBrains Mono', monospace";
    ctx.textBaseline = "top";
    for (let t = firstTick; t <= view.end; t += step) {
      const x = Math.round(xOf(t));
      ctx.fillRect(x, axisY, 1, 4);
      const label = formatTimecode(t, step < 1000);
      const tw = ctx.measureText(label).width;
      ctx.fillText(label, Math.min(width - tw, Math.max(0, x - tw / 2)), axisY + 6);
    }

  }

  /** The parts that move every frame: newest-beat line, playhead, hover line. */
  function drawMarks(ctx: CanvasRenderingContext2D, input: DrawInput): void {
    const { width, tracks, view, palette } = input;
    const span = view.end - view.start;
    const xOf = (t: number) => ((t - view.start) / span) * width;
    // Live head (newest beat) and the playhead.
    const bottom = TOP_PAD + tracks.length * ROW_H;
    if (input.head >= view.start && input.head <= view.end) {
      ctx.fillStyle = palette.muted;
      const x = Math.round(xOf(input.head));
      for (let y = 0; y < bottom; y += 6) ctx.fillRect(x, y, 1, 3);
    }
    if (input.playhead >= view.start && input.playhead <= view.end) {
      const x = Math.round(xOf(input.playhead));
      ctx.fillStyle = palette.accent;
      ctx.fillRect(x - 1, 0, 2, bottom);
      ctx.beginPath();
      ctx.moveTo(x - 5, 0);
      ctx.lineTo(x + 5, 0);
      ctx.lineTo(x, 6);
      ctx.closePath();
      ctx.fill();
    }
    if (input.hoverX !== null) {
      ctx.fillStyle = palette.text;
      ctx.globalAlpha = 0.5;
      ctx.fillRect(Math.round(input.hoverX), 0, 1, bottom);
      ctx.globalAlpha = 1;
    }
  }


  let layer: HTMLCanvasElement | null = null;
  let layerKey: unknown[] = [];

  function draw(ctx: CanvasRenderingContext2D, input: DrawInput, dpr: number): boolean {
    const key = [input.width, input.height, dpr, input.view.start, input.view.end, input.tracks, input.events, input.palette, input.version];
    const rebuild = !layer || key.length !== layerKey.length || key.some((k, i) => k !== layerKey[i]);
    if (rebuild) {
      layer ??= document.createElement("canvas");
      const lw = Math.round(input.width * dpr);
      const lh = Math.round(input.height * dpr);
      if (layer.width !== lw || layer.height !== lh) {
        layer.width = lw;
        layer.height = lh;
      }
      const lctx = layer.getContext("2d");
      binMs = 0;
      if (lctx) {
        lctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        drawBase(lctx, input);
      }
      layerKey = key;
    }
    ctx.clearRect(0, 0, input.width, input.height);
    if (layer) ctx.drawImage(layer, 0, 0, input.width, input.height);
    drawMarks(ctx, input);
    return rebuild;
  }

  return { draw, lastBinMs: () => binMs };
}

export function ribbonHeight(trackCount: number): number {
  return TOP_PAD + Math.max(1, trackCount) * ROW_H + AXIS_H;
}
