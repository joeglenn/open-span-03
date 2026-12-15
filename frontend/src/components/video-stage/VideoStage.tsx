import { ImageOff } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";

import { formatTimecode } from "@/lib/time";
import { cn } from "@/lib/utils";

import { stageRect } from "./geometry";
import { latencyText } from "./rates";
import { OverlayCanvas, type OverlayLayer } from "./OverlayCanvas";

/** One analysis frame from `/ws/preview/{run}`, decoded. */
export type PreviewFrame = {
  image: CanvasImageSource;
  width: number;
  height: number;
  /** Media time of its beat. */
  tMs: number;
  /** Unix ms when it entered analysis. */
  wallMs: number;
};

export type StageSource =
  | { kind: "video"; url: string }
  /** The analysis-frame image sequence: a URL per media time. */
  | { kind: "frames"; frameUrl: (tMs: number) => string }
  /** Live analysis frames pushed over the preview socket, drawn on a canvas. */
  | { kind: "preview"; frame: PreviewFrame | null }
  | { kind: "none" };

export type VideoStageProps = {
  source: StageSource;
  /** The playhead, in media ms. For video sources the video is the clock. */
  timeMs: number;
  playing: boolean;
  /** Bumped to make the video jump to `timeMs` (scrub, J/L). */
  seekToken?: number;
  /** Video sources report their clock here. */
  onTime?: (tMs: number) => void;
  onDuration?: (ms: number) => void;
  onEnded?: () => void;
  answersPerSecond: number;
  /** What limits the readings (`limited_by`), as a sentence: the figure's tooltip. */
  rateNote?: string | null;
  /** Frames per second the analysis looks at (not the video's own rate). */
  analysisFps?: number;
  /** How far the shown live frame trails real time, in ms (preview sources); null: unknown. */
  latencyMs?: number | null;
  layers: OverlayLayer[];
  opacity: number;
  /** Badge in the top-left (e.g. "Live"). */
  badge?: ReactNode;
  /** A state banner across the stage (paused, offline). */
  banner?: ReactNode;
  boxColor?: string;
  boxTextColor?: string;
  className?: string;
  style?: CSSProperties;
  /**
   * For video sources: the analysis frames to show instead when the browser cannot play
   * the file (H.264 in a browser without the codec, HEVC, ...).
   */
  fallbackFrameUrl?: ((tMs: number) => string) | undefined;
  /** The fallback frames' clock stops here (the newest analysed frame). */
  clockLimitMs?: number;
  /** Called with the measured frames per second about once a second. */
  onFps?: (fps: number) => void;
  /** The video element reported an error (the caller can ask the server why). */
  onMediaError?: () => void;
  /** Why the media failed, in words (e.g. the server's problem for the Range request). */
  mediaProblem?: string | null;
  /** Text when there is no picture at all. */
  emptyText?: string;
};

const FPS_WINDOW_MS = 2_000;
/** The fallback frame sequence advances at the analysis rate (5 fps). */
const FALLBACK_TICK_MS = 200;
/** Frames per second the sources hand to the analysis (docs/sources.md). */
export const ANALYSIS_FPS = 5;

/** Counts presented frames over a sliding window. */
function useFpsMeter() {
  const stamps = useRef<number[]>([]);
  const [fps, setFps] = useState(0);
  const tick = useCallback((now: number) => {
    const list = stamps.current;
    list.push(now);
    while (list.length && (list[0] ?? 0) < now - FPS_WINDOW_MS) list.shift();
  }, []);
  useEffect(() => {
    const id = window.setInterval(() => {
      const list = stamps.current;
      const now = performance.now();
      while (list.length && (list[0] ?? 0) < now - FPS_WINDOW_MS) list.shift();
      setFps(list.length >= 2 ? ((list.length - 1) * 1000) / Math.max(1, now - (list[0] ?? now)) : 0);
    }, 1_000);
    return () => {
      window.clearInterval(id);
    };
  }, []);
  return { fps, tick };
}

/** The stage's own size, for placing the media. */
function useBoxSize<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  const [size, setSize] = useState({ w: 0, h: 0 });
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      setSize({ w: el.clientWidth, h: el.clientHeight });
    });
    observer.observe(el);
    return () => {
      observer.disconnect();
    };
  }, []);
  return { ref, size };
}

/** Draws the newest preview frame on a canvas the size of the media rectangle. */
function PreviewCanvas({ frame, style, onDrawn }: { frame: PreviewFrame | null; style: CSSProperties; onDrawn: () => void }) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const canvas = ref.current;
    if (!canvas || !frame) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    if (canvas.width !== frame.width || canvas.height !== frame.height) {
      canvas.width = frame.width;
      canvas.height = frame.height;
    }
    ctx.drawImage(frame.image, 0, 0, frame.width, frame.height);
    onDrawn();
  }, [frame, onDrawn]);
  return <canvas ref={ref} aria-hidden="true" data-testid="preview-canvas" data-t-ms={frame?.tMs} className="absolute" style={style} />;
}

/**
 * The media with its overlay layers: HTML video for file runs, the analysis-frame
 * image sequence, or live analysis frames from the preview socket. Small media are
 * scaled up to the stage (letterboxed, at most 3x). Timecode, the analysis rate,
 * answers/s and (live) how far behind the frame is sit on the stage in mono tabular
 * figures.
 */
export function VideoStage({
  source,
  timeMs,
  playing,
  seekToken = 0,
  onTime,
  onDuration,
  onEnded,
  answersPerSecond,
  rateNote = null,
  analysisFps = ANALYSIS_FPS,
  latencyMs = null,
  layers,
  opacity,
  badge,
  banner,
  boxColor = "#4fd1c5",
  boxTextColor = "#0b0d10",
  className,
  style,
  fallbackFrameUrl,
  clockLimitMs = Number.POSITIVE_INFINITY,
  onFps,
  onMediaError,
  mediaProblem = null,
  emptyText = "No picture for this stream.",
}: VideoStageProps) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const { ref: boxRef, size } = useBoxSize<HTMLDivElement>();
  const [natural, setNatural] = useState({ w: 0, h: 0 });
  const [failed, setFailed] = useState(false);
  const { fps, tick } = useFpsMeter();
  const onTimeRef = useRef(onTime);
  useEffect(() => {
    onTimeRef.current = onTime;
  }, [onTime]);

  useEffect(() => {
    onFps?.(fps);
  }, [fps, onFps]);

  // Video: play/pause follows `playing`.
  useEffect(() => {
    const video = videoRef.current;
    if (!video || source.kind !== "video") return;
    if (playing) {
      void (async () => {
        try {
          await video.play();
        } catch {
          // Autoplay can be refused; the user presses play.
        }
      })();
    } else {
      video.pause();
    }
  }, [playing, source.kind]);

  // Video: seek when asked to.
  useEffect(() => {
    const video = videoRef.current;
    if (!video || source.kind !== "video" || seekToken === 0) return;
    video.currentTime = timeMs / 1000;
    // Only the token triggers a seek; timeMs changes every frame.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [seekToken, source.kind]);

  // Video: report the clock on every presented frame (fps meter included).
  useEffect(() => {
    const video = videoRef.current;
    if (!video || source.kind !== "video") return;
    let handle = 0;
    let stopped = false;
    const hasRvfc = "requestVideoFrameCallback" in video;
    const onFrame = () => {
      if (stopped) return;
      tick(performance.now());
      onTimeRef.current?.(video.currentTime * 1000);
      handle = hasRvfc ? video.requestVideoFrameCallback(onFrame) : window.requestAnimationFrame(onFrame);
    };
    handle = hasRvfc ? video.requestVideoFrameCallback(onFrame) : window.requestAnimationFrame(onFrame);
    return () => {
      stopped = true;
      if (hasRvfc) video.cancelVideoFrameCallback(handle);
      else window.cancelAnimationFrame(handle);
    };
  }, [source.kind, tick]);

  // A file the browser cannot decode falls back to the analysis frames the server kept.
  const fallback = source.kind === "video" && failed && fallbackFrameUrl ? fallbackFrameUrl : null;

  // The fallback has no video clock: play it in real time up to the newest analysed frame.
  const clock = useRef({ t: timeMs, limit: clockLimitMs });
  useEffect(() => {
    clock.current = { t: timeMs, limit: clockLimitMs };
  }, [timeMs, clockLimitMs]);
  const usingFallback = fallback !== null;
  useEffect(() => {
    if (!usingFallback || !playing) return;
    let last = performance.now();
    const id = window.setInterval(() => {
      const now = performance.now();
      const { t, limit } = clock.current;
      const next = Math.min(limit, t + (now - last));
      last = now;
      if (next > t) onTimeRef.current?.(next);
    }, FALLBACK_TICK_MS);
    return () => {
      window.clearInterval(id);
    };
  }, [usingFallback, playing]);
  const frameUrl = source.kind === "frames" ? source.frameUrl(timeMs) : fallback ? fallback(timeMs) : "";

  const preview = source.kind === "preview" ? source.frame : null;
  const nw = preview ? preview.width : natural.w;
  const nh = preview ? preview.height : natural.h;
  const rect = useMemo(() => stageRect(size.w, size.h, nw, nh), [size.w, size.h, nw, nh]);
  // Until the media's own size is known, fill the stage (object-contain) as before.
  const placed = nw > 0 && nh > 0 && size.w > 0;
  const mediaStyle: CSSProperties = placed ? { left: rect.x, top: rect.y, width: rect.w, height: rect.h } : {};
  const mediaClass = placed ? "absolute" : "absolute inset-0 size-full object-contain";
  const onPreviewDrawn = useCallback(() => {
    tick(performance.now());
  }, [tick]);

  const noPicture = source.kind === "none" || (source.kind === "preview" && !preview) || (failed && !fallback);

  return (
    <div
      ref={boxRef}
      className={cn("relative isolate aspect-video w-full overflow-hidden rounded-lg border border-border bg-stage", className)}
      style={style}
      data-testid="video-stage"
      data-source={fallback ? "frames-fallback" : source.kind}
      data-presented-fps={fps.toFixed(1)}
      data-media-scale={placed && nw ? (rect.w / nw).toFixed(2) : undefined}
    >
      {source.kind === "video" ? (
        <video
          ref={videoRef}
          src={source.url}
          muted
          playsInline
          preload="metadata"
          className={mediaClass}
          style={mediaStyle}
          onLoadedMetadata={(e) => {
            const v = e.currentTarget;
            if (v.videoWidth && v.videoHeight) setNatural({ w: v.videoWidth, h: v.videoHeight });
            onDuration?.(v.duration * 1000);
            setFailed(false);
          }}
          onError={() => {
            setFailed(true);
            onMediaError?.();
          }}
          onEnded={onEnded}
        />
      ) : null}
      {frameUrl ? (
        <img
          src={frameUrl}
          alt=""
          className={mediaClass}
          style={mediaStyle}
          onLoad={(e) => {
            tick(performance.now());
            const img = e.currentTarget;
            if (img.naturalWidth && img.naturalHeight && (img.naturalWidth !== natural.w || img.naturalHeight !== natural.h)) {
              setNatural({ w: img.naturalWidth, h: img.naturalHeight });
            }
          }}
        />
      ) : null}
      {source.kind === "preview" ? <PreviewCanvas frame={preview} style={mediaStyle} onDrawn={onPreviewDrawn} /> : null}
      {noPicture ? (
        <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 px-6 text-center text-sm text-stage-muted">
          <ImageOff aria-hidden="true" className="size-6" />
          {failed ? (
            <>
              <span>This file cannot be played in the browser.</span>
              {mediaProblem ? <span className="max-w-md text-xs" data-testid="media-problem">{mediaProblem}</span> : null}
            </>
          ) : (
            emptyText
          )}
        </div>
      ) : null}

      <OverlayCanvas
        layers={layers}
        opacity={opacity}
        aspect={nw && nh ? nw / nh : 16 / 9}
        rect={placed ? rect : undefined}
        boxColor={boxColor}
        boxTextColor={boxTextColor}
      />

      {badge ? <div className="absolute top-3 left-3">{badge}</div> : null}

      <div className="pointer-events-none absolute inset-x-3 bottom-3 flex items-end justify-between gap-3 font-mono text-xs text-stage-text tabular-nums">
        <span className="rounded-md bg-stage-scrim px-2 py-1 text-sm" data-testid="timecode">
          <span className="sr-only">Time </span>
          {formatTimecode(timeMs)}
        </span>
        <span
          className="rounded-md bg-stage-scrim px-2 py-1"
          data-testid="stage-rates"
          title={`The analysis looks at this many frames per second, whatever the video's own frame rate.${rateNote ? ` ${rateNote}` : ""}`}
        >
          {analysisFps} fps analysis · {answersPerSecond.toFixed(1)} answers/s
          {latencyMs !== null ? (
            <span data-testid="latency-badge">
              {" "}
              · {latencyText(latencyMs)}
            </span>
          ) : null}
        </span>
      </div>

      {fallback ? (
        <span
          className="pointer-events-none absolute top-3 right-3 rounded-md bg-stage-scrim px-2 py-1 text-xs text-stage-text"
          title="This browser cannot play the file, so the stage shows the frames the analysis used."
        >
          Analysis frames
        </span>
      ) : null}

      {banner ? <div className="absolute inset-x-0 top-0 flex justify-center p-3">{banner}</div> : null}
    </div>
  );
}
