import { Radio, Upload } from "lucide-react";
import { useCallback, useState } from "react";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router";

import { RefreshNotice } from "@/app/PageStatus";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { StatusPill } from "@/components/StatusPill";
import { Button } from "@/components/ui/button";
import { describeError, problemLine } from "@/lib/api/messages";
import { useApi } from "@/lib/api/useApi";
import { acquireMedia, describeMediaError, startCapture, type CaptureKind } from "@/features/live/captureSession";
import { CaptureButtons } from "@/features/live/CaptureControls";

import { detailLabel } from "@/features/detail/highDetail";
import { pictureLabel } from "@/features/picturesize/pictureSize";
import { useSystemStatus } from "@/app/useSystemStatus";
import { mockScenario } from "./api";
import { useWatchApi } from "./api-context";
import { WatchView } from "./WatchView";

/** The stream list is read again now and then: a page link gets its title and kind once it has connected. */
export const STREAMS_POLL_MS = 10_000;

const KIND_LABEL = { file: "Video file", rtsp: "Camera (RTSP)", http: "Camera (HTTP)", push: "Browser camera or screen", demo: "Demo" };

/**
 * /live and /live/:streamId: the Watch view of one stream. `?window=<seconds>` keeps
 * more of the run in memory (diagnostics and the ribbon performance check).
 */
export function LivePage() {
  const api = useWatchApi();
  const { streamId } = useParams();
  const [search] = useSearchParams();
  const navigate = useNavigate();
  const load = useCallback((signal: AbortSignal) => api.listStreams(signal), [api]);
  const streams = useApi(load, { pollMs: STREAMS_POLL_MS });
  const [captureBusy, setCaptureBusy] = useState<CaptureKind | null>(null);
  const [captureError, setCaptureError] = useState<string | null>(null);
  const windowS = Number(search.get("window"));
  // ?run=<id>&t=<ms>: open that run paused at that moment (from Events and Memory).
  const runParam = search.get("run");
  const tParam = search.get("t");
  const atMs = tParam !== null && Number.isFinite(Number(tParam)) && Number(tParam) >= 0 ? Number(tParam) : null;
  const windowMs = Number.isFinite(windowS) && windowS > 0 ? windowS * 1000 : undefined;

  const systemStatus = useSystemStatus();
  const list = streams.state === "ready" ? streams.data : [];
  // Set by the Library right after an upload that no browser can play (docs/api.md, `browser_playable`).
  const notPlayable = (useLocation().state as { notPlayable?: { codec: string | null } } | null)?.notPlayable;
  const stream = list.find((s) => s.id === streamId) ?? list[0];

  // "Use webcam" / "Share screen": ask for the picture first (it needs the click), then
  // make a push stream for it and open it.
  const capture = async (kind: CaptureKind) => {
    setCaptureBusy(kind);
    setCaptureError(null);
    let media: MediaStream;
    try {
      media = await acquireMedia(kind);
    } catch (err) {
      setCaptureError(describeMediaError(err, kind));
      setCaptureBusy(null);
      return;
    }
    try {
      const stamp = new Date().toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit" });
      const created = await api.createStream({ name: `${kind === "webcam" ? "Webcam" : "Screen"} ${stamp}`, kind: "push" });
      startCapture(kind, created.id, created.name, media);
      await navigate(`/live/${encodeURIComponent(created.id)}`);
      streams.reload();
    } catch (err) {
      for (const track of media.getTracks()) track.stop();
      setCaptureError(problemLine(err));
    } finally {
      setCaptureBusy(null);
    }
  };
  const captureButtons = (
    <CaptureButtons
      busy={captureBusy}
      onCapture={(kind) => {
        void capture(kind);
      }}
    />
  );

  return (
    <div className="mx-auto flex w-full max-w-[1600px] flex-col gap-6 px-4 py-6 sm:px-8">
      <div className="flex min-h-10 flex-wrap items-center gap-x-4 gap-y-2">
        <h1 className="text-2xl font-semibold tracking-tight text-text">Live</h1>
        {stream ? (
          <>
            <span className="h-6 w-px bg-border" aria-hidden="true" />
            {list.length > 1 ? (
              <>
                <label htmlFor="stream-picker" className="sr-only">
                  Stream
                </label>
                <select
                  id="stream-picker"
                  className="h-8 max-w-72 truncate rounded-md border border-border-strong bg-surface-0 px-2 text-sm text-text"
                  value={stream.id}
                  onChange={(e) => {
                    void navigate(`/live/${encodeURIComponent(e.target.value)}`);
                  }}
                >
                  {list.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.name}
                      {s.detail === "high" ? " · High detail" : ""}
                    </option>
                  ))}
                </select>
              </>
            ) : (
              <span className="max-w-72 truncate text-sm font-medium text-text" title={stream.name}>
                {stream.name}
              </span>
            )}
            <StatusPill tone="idle">{KIND_LABEL[stream.kind]}</StatusPill>
            {pictureLabel(stream.frame_side_in_effect, systemStatus.state === "ready" ? (systemStatus.data.frame_size?.default ?? 448) : 448, stream.frame_side_notes) ? (
              <StatusPill tone={stream.frame_side_notes?.includes("capped_by_operator") ? "warn" : "idle"}>
                <span data-testid="picture-label">
                  {pictureLabel(stream.frame_side_in_effect, systemStatus.state === "ready" ? (systemStatus.data.frame_size?.default ?? 448) : 448, stream.frame_side_notes)}
                </span>
              </StatusPill>
            ) : null}
            {detailLabel(stream.detail, stream.detail_in_effect) ? (
              <StatusPill tone={stream.detail_in_effect === "high" ? "ok" : "warn"}>
                <span data-testid="detail-label">{detailLabel(stream.detail, stream.detail_in_effect)}</span>
              </StatusPill>
            ) : null}
          </>
        ) : null}
        {streams.state === "ready" && stream ? <div className="ml-auto">{captureButtons}</div> : null}
      </div>
      {captureError ? (
        <p role="alert" className="text-sm text-alert-fg">
          {captureError}
        </p>
      ) : null}

      {mockScenario ? (
        <p role="note" className="rounded-md border border-unsure/60 bg-surface-1 px-3 py-2 text-sm text-text" data-testid="mock-banner">
          <span className="font-semibold">Demo data.</span> This page runs on the built-in mock API (scenario “{mockScenario}”),
          not on the server: nothing here is a real answer.
        </p>
      ) : null}
      {notPlayable ? (
        <p role="note" className="rounded-lg border border-border bg-surface-1 px-4 py-3 text-sm text-muted" data-testid="not-playable-note">
          <span className="font-medium text-text">This recording cannot be played in the browser</span>
          {notPlayable.codec ? ` (it is encoded as ${notPlayable.codec})` : ""}. Analysis works as usual and the answers appear below; only the picture is missing here.
        </p>
      ) : null}
      <RefreshNotice of={streams} />
      {streams.state === "loading" ? <LoadingState label="Loading streams" /> : null}
      {streams.state === "error" ? (
        <ErrorState title={describeError(streams.error).title} onRetry={streams.reload}>
          {describeError(streams.error).detail}
        </ErrorState>
      ) : null}
      {streams.state === "ready" && !stream ? (
        <EmptyState
          icon={Radio}
          title="Nothing is being watched yet"
          action={
            <div className="flex flex-col items-center gap-3">
              <Button asChild>
                <Link to="/library">
                  <Upload aria-hidden="true" />
                  Upload a video
                </Link>
              </Button>
              {captureButtons}
            </div>
          }
        >
          Add a camera, a video file or your screen, then ask questions about it in plain English. Answers, heatmaps and
          the decision ribbon appear here.
        </EmptyState>
      ) : null}
      {stream ? (
        <WatchView
          key={stream.id}
          stream={stream}
          windowMs={windowMs}
          runId={stream.id === streamId ? runParam : null}
          atMs={stream.id === streamId ? atMs : null}
          onStreamChanged={streams.reload}
        />
      ) : null}
    </div>
  );
}
