import { useEffect, useRef, useState } from "react";

import { CONTOUR_RGB, contourSegments, decodeGrid, gridToRgba, mergeGrids } from "./heatmap";
import { containRect, type ContentRect } from "./geometry";
import { ageText, type DrawBox } from "./localization";

/** One ask's localization at the current time. */
export type OverlayLayer = {
  id: string;
  /** What it locates ("person"): the label on its boxes. */
  label: string;
  /** The raw payload; decoded here. Null: no heatmap (none computed, or a 1 x 1 grid). */
  heatmap: { w: number; h: number; grid: string } | null;
  boxes: DrawBox[];
  /** Computed on an earlier frame than the one shown: boxes dashed, tagged with the age. */
  stale?: { ageMs: number } | null;
  /** Where the boxes come from: the detector (tracked) or the heatmap's hot parts. */
  source?: "detector" | "heatmap";
};

type Decoded = { key: string; w: number; h: number; grid: Uint8Array };

const supportsImageData = typeof ImageData !== "undefined";

/**
 * Heatmaps (magma, alpha ramp) and boxes for the visible layers, on one canvas over
 * the media. Payloads are decoded off the render path and cached per layer.
 */
export function OverlayCanvas({
  layers,
  opacity,
  aspect,
  rect: mediaRect,
  boxColor,
  boxTextColor,
}: {
  layers: OverlayLayer[];
  opacity: number;
  aspect: number;
  /** Where the media sits on the stage (overrides `aspect`), e.g. a small video scaled up at most 3x. */
  rect?: ContentRect | undefined;
  boxColor: string;
  boxTextColor: string;
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [decoded, setDecoded] = useState<Record<string, Decoded>>({});
  const [size, setSize] = useState({ w: 0, h: 0 });
  const inFlight = useRef(new Set<string>());

  useEffect(() => {
    const canvas = canvasRef.current;
    const parent = canvas?.parentElement;
    if (!parent || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      setSize({ w: parent.clientWidth, h: parent.clientHeight });
    });
    observer.observe(parent);
    return () => {
      observer.disconnect();
    };
  }, []);

  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  useEffect(() => {
    for (const layer of layers) {
      const payload = layer.heatmap;
      if (!payload) continue;
      const key = payload.grid;
      if (decoded[layer.id]?.key === key || inFlight.current.has(key)) continue;
      inFlight.current.add(key);
      decodeGrid(payload.grid, payload.w, payload.h).then(
        (grid) => {
          inFlight.current.delete(key);
          if (!mounted.current) return;
          setDecoded((d) => ({ ...d, [layer.id]: { key, w: payload.w, h: payload.h, grid } }));
        },
        () => {
          inFlight.current.delete(key);
          // A bad payload draws nothing; the next beat brings a new one.
        },
      );
    }
  }, [layers, decoded]);

  useEffect(() => {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d");
    if (!canvas || !ctx) return;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(size.w * dpr);
    canvas.height = Math.round(size.h * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, size.w, size.h);
    const rect = mediaRect ?? containRect(size.w, size.h, aspect);
    const scratch = document.createElement("canvas");
    // Heat first, all layers together: the hottest layer wins in each cell (see mergeGrids), so showing
    // several asks never paints more than one does. Grids of different sizes are drawn separately.
    const groups = new Map<string, { w: number; h: number; grids: Uint8Array[] }>();
    for (const layer of layers) {
      const d = decoded[layer.id];
      if (!layer.heatmap || !supportsImageData || d?.key !== layer.heatmap.grid) continue;
      const group = groups.get(`${String(d.w)}x${String(d.h)}`) ?? { w: d.w, h: d.h, grids: [] };
      group.grids.push(d.grid);
      groups.set(`${String(d.w)}x${String(d.h)}`, group);
    }
    for (const { w, h, grids } of groups.values()) {
      const grid = mergeGrids(grids);
      scratch.width = w;
      scratch.height = h;
      scratch
        .getContext("2d")
        ?.putImageData(new ImageData(gridToRgba(grid, w, h) as Uint8ClampedArray<ArrayBuffer>, w, h), 0, 0);
      ctx.save();
      ctx.globalAlpha = opacity;
      ctx.imageSmoothingEnabled = true;
      ctx.imageSmoothingQuality = "high";
      ctx.drawImage(scratch, rect.x, rect.y, rect.w, rect.h);
      // A thin line round the hot region, so a faint fill still says where it is.
      ctx.strokeStyle = `rgb(${CONTOUR_RGB.join(",")})`;
      ctx.lineWidth = 1.5;
      ctx.lineJoin = "round";
      ctx.lineCap = "round";
      ctx.beginPath();
      for (const [x0 = 0, y0 = 0, x1 = 0, y1 = 0] of contourSegments(grid, w, h)) {
        ctx.moveTo(rect.x + (x0 / w) * rect.w, rect.y + (y0 / h) * rect.h);
        ctx.lineTo(rect.x + (x1 / w) * rect.w, rect.y + (y1 / h) * rect.h);
      }
      ctx.stroke();
      ctx.restore();
    }
    for (const layer of layers) {
      ctx.save();
      ctx.lineWidth = 2;
      ctx.font = "600 12px 'Inter Variable', Inter, sans-serif";
      const stale = layer.stale ?? null;
      if (stale) {
        // Belongs to an earlier frame: dashed and dimmed, and the tag says how old.
        ctx.setLineDash([6, 4]);
        ctx.globalAlpha = 0.75;
      }
      for (const item of layer.boxes) {
        const [x0, y0, x1, y1] = item.box;
        const color = item.color ?? boxColor;
        const bx = rect.x + x0 * rect.w;
        const by = rect.y + y0 * rect.h;
        const bw = (x1 - x0) * rect.w;
        const bh = (y1 - y0) * rect.h;
        ctx.strokeStyle = color;
        ctx.strokeRect(bx, by, bw, bh);
        const text = stale ? `${item.label} · ${ageText(stale.ageMs)} old` : item.label;
        const tw = ctx.measureText(text).width + 12;
        // The tag sits above the box, or inside its top edge when the box touches the top.
        const ty = by - 20 >= rect.y ? by - 20 : by;
        ctx.fillStyle = color;
        ctx.fillRect(bx - 1, ty, tw, 20);
        ctx.fillStyle = boxTextColor;
        ctx.fillText(text, bx + 5, ty + 14);
      }
      ctx.restore();
    }
  }, [layers, decoded, opacity, size, aspect, mediaRect, boxColor, boxTextColor]);

  return <canvas ref={canvasRef} aria-hidden="true" className="pointer-events-none absolute inset-0 size-full" />;
}
