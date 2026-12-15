/*
 * Heatmap payloads (plan 2.10 `loc`): {w, h, grid: base64 of zlib uint8, row-major}.
 * Rendered with the magma colormap (perceptually uniform) and an alpha ramp, so
 * cold cells stay transparent and the video shows through. The map stops at magma's orange:
 * its pale yellow top, laid over a picture, reads as fog and hides what is under it. The
 * hottest cell is at most about 60 % opaque (ALPHA_MAX) before the slider scales it down,
 * so the picture is always visible through the heat.
 */

/** Magma's first 13 of 17 even stops (matplotlib's data, CC0); the LUT interpolates between them. */
const MAGMA_STOPS = [
  "#000004", "#0a0822", "#1d1147", "#36106b", "#51127c", "#6a1c81", "#832681", "#9c2e7f", "#b73779",
  "#d0416f", "#e75263", "#f56b5c", "#fc8961",
];

function buildLut(): Uint8ClampedArray {
  const rgb = MAGMA_STOPS.map((hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)));
  const lut = new Uint8ClampedArray(256 * 3);
  const segments = rgb.length - 1;
  for (let v = 0; v < 256; v++) {
    const pos = (v / 255) * segments;
    const i = Math.min(segments - 1, Math.floor(pos));
    const f = pos - i;
    const a = rgb[i] ?? [0, 0, 0];
    const b = rgb[i + 1] ?? a;
    for (let c = 0; c < 3; c++) lut[v * 3 + c] = Math.round((a[c] ?? 0) + ((b[c] ?? 0) - (a[c] ?? 0)) * f);
  }
  return lut;
}

export const MAGMA_LUT = buildLut();

/** CSS gradient of the colormap for the legend. */
export const MAGMA_GRADIENT = `linear-gradient(to right, ${MAGMA_STOPS.join(", ")})`;

/** Below this value (of 255) a cell is fully transparent. */
const ALPHA_FLOOR = 40;
const ALPHA_MAX = 150;

export function alphaAt(v: number): number {
  if (v <= ALPHA_FLOOR) return 0;
  const x = (v - ALPHA_FLOOR) / (255 - ALPHA_FLOOR);
  const smooth = x * x * (3 - 2 * x);
  return Math.round(smooth * ALPHA_MAX);
}

const ALPHA_LUT = Uint8ClampedArray.from({ length: 256 }, (_, v) => alphaAt(v));

export function gridToRgba(grid: Uint8Array, w: number, h: number, out?: Uint8ClampedArray): Uint8ClampedArray {
  const rgba = out ?? new Uint8ClampedArray(w * h * 4);
  for (let i = 0; i < w * h; i++) {
    const v = grid[i] ?? 0;
    rgba[i * 4] = MAGMA_LUT[v * 3] ?? 0;
    rgba[i * 4 + 1] = MAGMA_LUT[v * 3 + 1] ?? 0;
    rgba[i * 4 + 2] = MAGMA_LUT[v * 3 + 2] ?? 0;
    rgba[i * 4 + 3] = ALPHA_LUT[v] ?? 0;
  }
  return rgba;
}

/**
 * Several asks' heat shown at once: the hottest value wins in each cell, so where layers overlap
 * the result is as strong as the strongest one and never stronger (stacked layers must not add up
 * to paint). All grids must be the same size.
 */
export function mergeGrids(grids: readonly Uint8Array[]): Uint8Array {
  const first = grids[0];
  if (!first) return new Uint8Array(0);
  const out = Uint8Array.from(first);
  for (const g of grids.slice(1)) {
    for (let i = 0; i < out.length; i++) out[i] = Math.max(out[i] ?? 0, g[i] ?? 0);
  }
  return out;
}

export function fromBase64(b64: string): Uint8Array {
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

export function toBase64(bytes: Uint8Array): string {
  let bin = "";
  for (let i = 0; i < bytes.length; i += 0x8000) {
    bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  }
  return btoa(bin);
}

/** Inflate a base64 zlib grid with the browser's DecompressionStream. */
export async function decodeGrid(b64: string, w: number, h: number): Promise<Uint8Array> {
  const bytes = fromBase64(b64);
  const source = new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(bytes);
      controller.close();
    },
  });
  const stream = source.pipeThrough(new DecompressionStream("deflate") as ReadableWritablePair<Uint8Array, Uint8Array>);
  const grid = new Uint8Array(await new Response(stream).arrayBuffer());
  if (grid.length !== w * h) throw new Error(`grid has ${grid.length} bytes, expected ${w * h}`);
  return grid;
}

/**
 * zlib with stored (uncompressed) deflate blocks: valid input for any inflater.
 * Used by the mock API to produce payloads synchronously.
 */
export function zlibStore(data: Uint8Array): Uint8Array {
  const blocks = Math.max(1, Math.ceil(data.length / 65_535));
  const out = new Uint8Array(2 + data.length + blocks * 5 + 4);
  out[0] = 0x78;
  out[1] = 0x01;
  let o = 2;
  for (let b = 0; b < blocks; b++) {
    const chunk = data.subarray(b * 65_535, Math.min(data.length, (b + 1) * 65_535));
    const len = chunk.length;
    out[o++] = b === blocks - 1 ? 1 : 0;
    out[o++] = len & 0xff;
    out[o++] = len >>> 8;
    out[o++] = ~len & 0xff;
    out[o++] = (~len >>> 8) & 0xff;
    out.set(chunk, o);
    o += len;
  }
  let a = 1;
  let s = 0;
  for (const byte of data) {
    a = (a + byte) % 65_521;
    s = (s + a) % 65_521;
  }
  const adler = ((s << 16) | a) >>> 0;
  out[o++] = adler >>> 24;
  out[o++] = (adler >>> 16) & 0xff;
  out[o++] = (adler >>> 8) & 0xff;
  out[o] = adler & 0xff;
  return out;
}
