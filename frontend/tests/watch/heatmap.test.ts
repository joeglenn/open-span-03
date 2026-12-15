import { deflateSync, inflateSync } from "node:zlib";

import { describe, expect, it } from "vitest";

import {
  alphaAt,
  decodeGrid,
  fromBase64,
  gridToRgba,
  mergeGrids,
  MAGMA_LUT,
  toBase64,
  zlibStore,
} from "@/components/video-stage/heatmap";

describe("heatmap payload", () => {
  it("decodes base64 zlib uint8 grids", async () => {
    const grid = Uint8Array.from({ length: 32 * 18 }, (_, i) => i % 256);
    const b64 = Buffer.from(deflateSync(grid)).toString("base64");
    expect(Array.from(await decodeGrid(b64, 32, 18))).toEqual(Array.from(grid));
  });

  it("rejects a grid of the wrong size", async () => {
    const b64 = Buffer.from(deflateSync(new Uint8Array(10))).toString("base64");
    await expect(decodeGrid(b64, 4, 4)).rejects.toThrow(/16/);
  });

  it("writes zlib that any inflater reads (stored blocks, adler32)", () => {
    const data = Uint8Array.from({ length: 70_000 }, (_, i) => (i * 7) % 251);
    const z = zlibStore(data);
    expect(Array.from(inflateSync(z))).toEqual(Array.from(data));
    expect(Array.from(fromBase64(toBase64(z)))).toEqual(Array.from(z));
  });
});

describe("magma colormap with alpha ramp", () => {
  it("runs from near-black to orange (not to magma's pale yellow, which hides the picture)", () => {
    expect(Array.from(MAGMA_LUT.subarray(0, 3))).toEqual([0, 0, 4]);
    expect(Array.from(MAGMA_LUT.subarray(255 * 3, 256 * 3))).toEqual([252, 137, 97]);
  });

  it("keeps low values transparent and high values see-through", () => {
    expect(alphaAt(0)).toBe(0);
    expect(alphaAt(30)).toBe(0);
    expect(alphaAt(128)).toBeGreaterThan(0);
    expect(alphaAt(255)).toBeGreaterThan(120);
    // never close to opaque: the picture must show through the hottest cell
    expect(alphaAt(255)).toBeLessThanOrEqual(153);
    for (let v = 1; v < 256; v++) expect(alphaAt(v)).toBeGreaterThanOrEqual(alphaAt(v - 1));
  });

  it("turns a grid into RGBA pixels", () => {
    const rgba = gridToRgba(Uint8Array.from([0, 255]), 2, 1);
    expect(Array.from(rgba)).toEqual([0, 0, 4, 0, 252, 137, 97, alphaAt(255)]);
  });
});

describe("several heat layers at once", () => {
  it("takes the hottest value per cell, so overlap is never stronger than the strongest layer", () => {
    const a = Uint8Array.from([0, 200, 50, 255]);
    const b = Uint8Array.from([100, 200, 90, 0]);
    const merged = mergeGrids([a, b, a]);
    expect([...merged]).toEqual([100, 200, 90, 255]);
    const rgba = gridToRgba(merged, 4, 1);
    for (let i = 0; i < 4; i++) expect(rgba[i * 4 + 3]).toBe(alphaAt(merged[i] ?? 0));
    expect(Math.max(...[...merged].map(alphaAt))).toBe(alphaAt(255));
    expect(mergeGrids([])).toEqual(new Uint8Array(0));
  });
});
