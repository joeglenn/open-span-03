/* The heat is a fill only: nothing is stroked round a hot region. Boxes keep their own rectangles. */
import { render, waitFor } from "@testing-library/react";
import { deflateSync } from "node:zlib";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const calls: string[] = [];

beforeEach(() => {
  calls.length = 0;
  vi.resetModules();
  vi.stubGlobal("ImageData", class { constructor(public data: Uint8ClampedArray, public width: number, public height: number) {} });
  vi.stubGlobal("ResizeObserver", class { constructor(private cb: () => void) {} observe() { this.cb(); } disconnect() { /* nothing to release */ } });
  Object.defineProperty(HTMLElement.prototype, "clientWidth", { configurable: true, get: () => 320 });
  Object.defineProperty(HTMLElement.prototype, "clientHeight", { configurable: true, get: () => 180 });
  const record = new Proxy({}, {
    get: (_t, name: string) => (name === "canvas" ? null : () => { calls.push(name); }),
    set: () => true,
  });
  HTMLCanvasElement.prototype.getContext = (() => record) as unknown as typeof HTMLCanvasElement.prototype.getContext;
});
afterEach(() => {
  vi.unstubAllGlobals();
  Reflect.deleteProperty(HTMLElement.prototype, "clientWidth");
  Reflect.deleteProperty(HTMLElement.prototype, "clientHeight");
  HTMLCanvasElement.prototype.getContext = (() => null) as typeof HTMLCanvasElement.prototype.getContext;
});

describe("the heatmap overlay", () => {
  it("draws the heat as a fill and strokes no path round it", async () => {
    const { OverlayCanvas } = await import("@/components/video-stage/OverlayCanvas");
    const grid = new Uint8Array(8 * 4);
    grid.fill(255, 10, 14); // a hot region, well above 128
    const layer = { id: "a", label: "car", heatmap: { w: 8, h: 4, grid: Buffer.from(deflateSync(grid)).toString("base64") }, boxes: [] };
    render(<OverlayCanvas layers={[layer]} opacity={0.6} aspect={16 / 9} boxColor="#fff" boxTextColor="#000" />);
    await waitFor(() => {
      expect(calls).toContain("drawImage");
    });
    expect(calls).not.toContain("stroke");
    expect(calls).not.toContain("beginPath");
    expect(calls).not.toContain("strokeRect");
  });
});
