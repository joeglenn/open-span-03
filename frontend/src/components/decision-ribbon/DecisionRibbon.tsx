import { Maximize2, Radio, ZoomIn, ZoomOut } from "lucide-react";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";

import { answerView } from "@/features/watch/answers";
import { usePalette } from "@/lib/palette";
import { formatTimecode, spokenTime } from "@/lib/time";
import { matchShortcut } from "@/lib/shortcuts";
import { cn } from "@/lib/utils";

import { MIN_SPAN_MS, zoomView, type View } from "./binning";
import {
  AXIS_H,
  createPainter,
  ribbonHeight,
  ROW_H,
  TOP_PAD,
  type RibbonEvent,
  type RibbonTrack,
} from "./draw";

export type { RibbonEvent, RibbonTrack } from "./draw";

export type DecisionRibbonProps = {
  tracks: RibbonTrack[];
  events: RibbonEvent[];
  /** Bump on new data to redraw. */
  version: number;
  view: View;
  onViewChange: (view: View, byUser: boolean) => void;
  playhead: number;
  onScrub: (tMs: number) => void;
  /** Media time of the newest beat. */
  head: number;
  live: boolean;
  onLive: () => void;
  /** Show the Live follow button (not on files or runs that have ended: nothing to follow). */
  showLive?: boolean;
  thumbnailUrl?: ((tMs: number) => string) | undefined;
  /** The view reaches before the in-memory window: page coarse history from REST. */
  onNeedHistory?: ((fromMs: number, toMs: number, points: number) => void) | undefined;
  className?: string;
};

const TONE_TEXT = { yes: "text-yes-fg", no: "text-no-fg", unsure: "text-unsure-fg", alert: "text-alert-fg" } as const;
const PERF_FRAMES = 240;

function record(canvas: HTMLCanvasElement, name: string, list: number[], ms: number): void {
  list.push(ms);
  if (list.length > PERF_FRAMES) list.shift();
  const sorted = [...list].sort((a, b) => a - b);
  canvas.dataset[`${name}Ms`] = ms.toFixed(2);
  canvas.dataset[`${name}P95`] = (sorted[Math.floor(sorted.length * 0.95)] ?? ms).toFixed(2);
  canvas.dataset[`${name}Max`] = (sorted[sorted.length - 1] ?? ms).toFixed(2);
  canvas.dataset[`${name}s`] = String(list.length);
}

function decisionAtTrack(row: RibbonTrack, t: number) {
  for (const track of [row.track, row.history]) {
    if (!track?.n) continue;
    const i = track.indexAtOrBefore(t);
    if (i >= 0 && t - (track.t[i] ?? 0) <= 2_000) return { key: track.keyAt(i), conf: track.conf[i] ?? 0, carried: track.carried[i] === 1, unknown: track.unk[i] === 1 };
  }
  return null;
}

/**
 * The decision ribbon: one track per ask on a canvas, with scrub, zoom, hover
 * frame and tooltip, event markers and Live follow. Stays smooth with hours of data:
 * cells are binned per pixel column and drawn in a few batched fills.
 */
export function DecisionRibbon({
  tracks,
  events,
  version,
  view,
  onViewChange,
  playhead,
  onScrub,
  head,
  live,
  onLive,
  showLive = true,
  thumbnailUrl,
  onNeedHistory,
  className,
}: DecisionRibbonProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const boxRef = useRef<HTMLDivElement>(null);
  const painter = useMemo(() => createPainter(), []);
  const palette = usePalette();
  const [width, setWidth] = useState(0);
  const [hover, setHover] = useState<{ x: number; t: number } | null>(null);
  const dragging = useRef(false);
  const frameTimes = useRef<number[]>([]);
  const fullTimes = useRef<number[]>([]);
  const binTimes = useRef<number[]>([]);
  const hintId = useId();
  const height = ribbonHeight(tracks.length);

  useEffect(() => {
    const box = boxRef.current;
    if (!box || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      setWidth(box.clientWidth);
    });
    observer.observe(box);
    return () => {
      observer.disconnect();
    };
  }, []);

  // Draw on the next animation frame whenever an input changes (several changes in one
  // frame cost one draw). Each draw's duration is kept for the perf readout.
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || width <= 0) return;
    const handle = window.requestAnimationFrame(() => {
      const ctx = canvas.getContext("2d");
      if (!ctx) return;
      const dpr = window.devicePixelRatio || 1;
      const pw = Math.round(width * dpr);
      const ph = Math.round(height * dpr);
      if (canvas.width !== pw || canvas.height !== ph) {
        canvas.width = pw;
        canvas.height = ph;
      }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      const started = performance.now();
      const rebuilt = painter.draw(
        ctx,
        { width, height, tracks, events, view, playhead, head, hoverX: hover?.x ?? null, palette, version },
        dpr,
      );
      const ms = performance.now() - started;
      // Perf readout on the element (read by the e2e perf check): all frames, and the
      // frames that rebuilt the data layer (binning and cells), separately.
      record(canvas, "frame", frameTimes.current, ms);
      if (rebuilt) {
        record(canvas, "full", fullTimes.current, ms);
        record(canvas, "bin", binTimes.current, painter.lastBinMs());
      }
    });
    return () => {
      window.cancelAnimationFrame(handle);
    };
  }, [painter, width, height, tracks, events, view, playhead, head, hover, palette, version]);

  // Older data than the in-memory window is in view: ask for coarse history.
  const windowStart = useMemo(() => {
    let start = Number.POSITIVE_INFINITY;
    for (const row of tracks) start = Math.min(start, row.track?.firstT ?? Number.POSITIVE_INFINITY);
    return start;
    // version: tracks mutate in place.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tracks, version]);
  const zoomLevel = Math.round(Math.log2(Math.max(1, view.end - view.start)));
  useEffect(() => {
    if (!onNeedHistory || width <= 0 || !Number.isFinite(windowStart)) return;
    if (view.start >= windowStart - 1_000) return;
    const timer = window.setTimeout(() => {
      onNeedHistory(0, windowStart, Math.max(200, Math.round(width * 2)));
    }, 250);
    return () => {
      window.clearTimeout(timer);
    };
    // Re-request only when the zoom level changes, not on every pan.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [zoomLevel, windowStart > view.start, width]);

  const tAt = useCallback(
    (clientX: number) => {
      const rect = canvasRef.current?.getBoundingClientRect();
      if (!rect || rect.width <= 0) return { x: 0, t: view.start };
      const x = Math.min(rect.width, Math.max(0, clientX - rect.left));
      return { x, t: view.start + (x / rect.width) * (view.end - view.start) };
    },
    [view],
  );

  // Wheel: zoom around the pointer (vertical), pan (horizontal or with Shift).
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const span = view.end - view.start;
      const maxEnd = Math.max(head, MIN_SPAN_MS);
      if (e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
        const delta = ((e.shiftKey ? e.deltaY : e.deltaX) / Math.max(1, width)) * span;
        const start = Math.min(Math.max(0, view.start + delta), Math.max(0, maxEnd - span));
        onViewChange({ start, end: start + span }, true);
        return;
      }
      const { t } = tAt(e.clientX);
      onViewChange(zoomView(view, e.deltaY > 0 ? 1.25 : 0.8, t, maxEnd), true);
    };
    canvas.addEventListener("wheel", onWheel, { passive: false });
    return () => {
      canvas.removeEventListener("wheel", onWheel);
    };
  }, [view, head, width, onViewChange, tAt]);

  const zoom = (factor: number) => {
    const anchor = playhead >= view.start && playhead <= view.end ? playhead : (view.start + view.end) / 2;
    onViewChange(zoomView(view, factor, anchor, Math.max(head, MIN_SPAN_MS)), true);
  };

  const hoverRows = hover
    ? tracks.map((row) => {
        const d = decisionAtTrack(row, hover.t);
        return { row, d, view: d ? answerView(row.spec, d.key) : null };
      })
    : [];
  const thumb = hover && thumbnailUrl ? thumbnailUrl(hover.t) : "";
  const tooltipLeft = hover ? Math.min(Math.max(0, hover.x - 110), Math.max(0, width - 220)) : 0;

  return (
    <section aria-labelledby={`${hintId}-title`} className={cn("flex flex-col gap-3", className)}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <h2 id={`${hintId}-title`} className="text-base font-semibold text-text">
          Decision ribbon
        </h2>
        <span className="font-mono text-xs text-muted tabular-nums" data-testid="ribbon-range">
          {formatTimecode(view.start, false)} – {formatTimecode(view.end, false)}
        </span>
        <div className="ml-auto flex items-center gap-1">
          <button
            type="button"
            className="inline-flex size-8 items-center justify-center rounded-md text-muted hover:bg-surface-2 hover:text-text"
            title="Zoom out ( [ )"
            aria-label="Zoom out"
            aria-keyshortcuts="["
            onClick={() => {
              zoom(2);
            }}
          >
            <ZoomOut aria-hidden="true" className="size-4" />
          </button>
          <button
            type="button"
            className="inline-flex size-8 items-center justify-center rounded-md text-muted hover:bg-surface-2 hover:text-text"
            title="Zoom in ( ] )"
            aria-label="Zoom in"
            aria-keyshortcuts="]"
            onClick={() => {
              zoom(0.5);
            }}
          >
            <ZoomIn aria-hidden="true" className="size-4" />
          </button>
          <button
            type="button"
            className="inline-flex size-8 items-center justify-center rounded-md text-muted hover:bg-surface-2 hover:text-text"
            title="Show the whole run"
            aria-label="Show the whole run"
            onClick={() => {
              onViewChange({ start: 0, end: Math.max(head, MIN_SPAN_MS) }, true);
            }}
          >
            <Maximize2 aria-hidden="true" className="size-4" />
          </button>
          {showLive ? (
            <button
              type="button"
              aria-pressed={live}
              onClick={onLive}
              className={cn(
                "ml-2 inline-flex h-8 items-center gap-2 rounded-full border px-3 text-xs font-semibold tracking-wide uppercase",
                "transition-colors duration-fast ease-out",
                live ? "border-accent/60 bg-accent-soft text-text" : "border-border text-muted hover:text-text",
              )}
            >
              <Radio aria-hidden="true" className={cn("size-3.5", live && "text-accent")} />
              Live
            </button>
          ) : null}
        </div>
      </div>

      <div className="flex rounded-lg border border-border bg-surface-1 p-4">
        {/* Labels get two lines in a wide column; the full question is in the tooltip. */}
        <ul className="w-52 shrink-0 pr-3 xl:w-64" style={{ paddingTop: TOP_PAD }} aria-label="Ribbon tracks">
          {tracks.map((row, i) => (
            <li
              key={row.id}
              className={cn("flex items-start gap-2 text-xs leading-[13px]", row.enabled ? "text-text" : "text-muted")}
              style={{ height: ROW_H }}
              data-decisions={(row.track?.n ?? 0) + (row.history?.n ?? 0)}
              data-testid={`ribbon-track-${row.id}`}
            >
              <span className="w-3 shrink-0 font-mono text-muted tabular-nums" aria-hidden="true">
                {i < 9 ? i + 1 : ""}
              </span>
              <span className="line-clamp-2 min-w-0 break-words" title={row.label}>
                {row.label}
              </span>
            </li>
          ))}
          <li aria-hidden="true" style={{ height: AXIS_H }} />
        </ul>
        <div ref={boxRef} className="relative min-w-0 flex-1">
          <canvas
            ref={canvasRef}
            role="img"
            tabIndex={0}
            aria-label={`Decision ribbon, ${tracks.length} asks, from ${spokenTime(view.start)} to ${spokenTime(view.end)}. Playhead at ${spokenTime(playhead)}.`}
            aria-describedby={hintId}
            data-testid="ribbon-canvas"
            data-markers={events.length}
            className="block cursor-crosshair touch-none rounded-sm"
            style={{ width: "100%", height }}
            onPointerDown={(e) => {
              dragging.current = true;
              e.currentTarget.setPointerCapture(e.pointerId);
              onScrub(tAt(e.clientX).t);
            }}
            onPointerMove={(e) => {
              const at = tAt(e.clientX);
              setHover(at);
              if (dragging.current) onScrub(at.t);
            }}
            onPointerUp={(e) => {
              dragging.current = false;
              e.currentTarget.releasePointerCapture(e.pointerId);
            }}
            onPointerLeave={() => {
              setHover(null);
            }}
            onKeyDown={(e) => {
              const hit = matchShortcut("ribbon", { key: e.key, code: e.code, ctrl: e.ctrlKey, meta: e.metaKey, alt: e.altKey, shift: e.shiftKey });
              if (!hit) return;
              switch (hit.shortcut.id) {
                case "ribbon-back":
                  onScrub(Math.max(0, playhead - 1_000));
                  break;
                case "ribbon-back-big":
                  onScrub(Math.max(0, playhead - 10_000));
                  break;
                case "ribbon-forward":
                  onScrub(Math.min(head, playhead + 1_000));
                  break;
                case "ribbon-forward-big":
                  onScrub(Math.min(head, playhead + 10_000));
                  break;
                case "ribbon-start":
                  onScrub(view.start);
                  break;
                case "ribbon-live":
                  onLive();
                  break;
                default:
                  return;
              }
              e.preventDefault();
            }}
          />
          {hover ? (
            <div
              role="tooltip"
              className="pointer-events-none absolute z-10 flex w-[220px] flex-col gap-2 rounded-md border border-border bg-surface-1 p-2 text-xs"
              style={{ left: tooltipLeft, bottom: height + 8 }}
            >
              {thumb ? <img src={thumb} alt="" className="aspect-video w-full rounded-sm object-cover" /> : null}
              <span className="font-mono text-text tabular-nums">{formatTimecode(hover.t)}</span>
              <ul className="flex flex-col gap-1">
                {hoverRows.map(({ row, d, view: v }) => (
                  <li key={row.id} className="flex items-center gap-2">
                    <span className="min-w-0 flex-1 truncate text-muted">{row.label}</span>
                    {v && d ? (
                      <span className={cn("shrink-0 font-semibold", TONE_TEXT[v.tone])}>
                        {d.unknown ? "No clear reading" : d.key === null ? "Cannot tell" : v.text}
                        {d.unknown ? null : (
                          <span className="ml-1 font-mono font-normal text-muted tabular-nums">
                            {Math.round(d.conf * 100)}%{d.carried ? " carried" : ""}
                          </span>
                        )}
                      </span>
                    ) : (
                      <span className="shrink-0 text-muted">–</span>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      </div>
      <p id={hintId} className="text-xs text-muted">
        Click or drag to scrub · scroll to zoom, Shift+scroll to pan · [ and ] zoom · colour is the answer, strength its
        confidence, hatching a carried beat, an outline an abstention or a stretch with no clear reading.
      </p>
    </section>
  );
}
