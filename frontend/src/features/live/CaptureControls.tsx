import { Camera, CircleStop, MonitorUp, Play, RefreshCw, ShieldAlert, VideoOff } from "lucide-react";
import { useState, useSyncExternalStore } from "react";
import { Link } from "react-router";

import { StatusPill, type StatusTone } from "@/components/StatusPill";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

import { captureUnavailable, stopCapture, useCapture, type CaptureKind, type CaptureSession } from "./captureSession";
import type { PushState } from "./pushClient";
import { pushStatus, REJECTION_TEXT } from "./pushStatus";

const KIND_WORD: Record<CaptureKind, string> = { webcam: "webcam", screen: "screen" };

/** "Use webcam" and "Share screen"; explains instead when the page cannot capture. */
export function CaptureButtons({
  onCapture,
  busy,
  size = "sm",
}: {
  onCapture: (kind: CaptureKind) => void;
  busy?: CaptureKind | null;
  size?: "sm" | "md";
}) {
  const [why, setWhy] = useState<string | null>(null);
  const press = (kind: CaptureKind) => {
    const reason = captureUnavailable(kind);
    if (reason) setWhy(reason);
    else {
      setWhy(null);
      onCapture(kind);
    }
  };
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <Button writes
          size={size}
          variant="secondary"
          disabled={busy != null}
          onClick={() => {
            press("webcam");
          }}
        >
          <Camera aria-hidden="true" />
          {busy === "webcam" ? "Starting the webcam…" : "Use webcam"}
        </Button>
        <Button writes
          size={size}
          variant="secondary"
          disabled={busy != null}
          onClick={() => {
            press("screen");
          }}
        >
          <MonitorUp aria-hidden="true" />
          {busy === "screen" ? "Waiting for the share…" : "Share screen"}
        </Button>
      </div>
      {why ? (
        <p role="alert" className="flex max-w-xl items-start gap-2 text-sm text-text" data-testid="capture-unavailable">
          <ShieldAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-unsure-fg" />
          <span>{why}</span>
        </p>
      ) : null}
    </div>
  );
}

function useSessionState(session: CaptureSession): PushState {
  return useSyncExternalStore(session.client.subscribe, session.client.getSnapshot, session.client.getSnapshot);
}

function CaptureState({ session }: { session: CaptureSession }) {
  const state = useSessionState(session);
  return (
    <CaptureStatus
      kind={session.kind}
      state={state}
      onRetry={() => {
        session.client.retryNow();
      }}
      onStop={() => {
        stopCapture();
      }}
    />
  );
}

/** What a capture is doing: sent/analysed/refused counts, its state in words, Retry and Stop. */
export function CaptureStatus({
  kind,
  state,
  onRetry,
  onStop,
}: {
  kind: CaptureKind;
  state: PushState;
  onRetry: () => void;
  onStop: () => void;
}) {
  const { tone, text } = pushStatus(state);
  const rejection = state.lastRejection ? REJECTION_TEXT[state.lastRejection.reason] : undefined;
  const closed = state.connection === "closed";
  const retryable = closed && state.closeReason !== "ended" && state.closeReason !== "not_found" && state.closeReason !== "not_push";
  return (
    <div className="flex flex-col gap-2" data-testid="capture-state" data-connection={state.connection} data-close-reason={state.closeReason ?? ""}>
      <div className="flex flex-wrap items-center gap-3">
        <StatusPill tone={tone}>{closed ? "Capture stopped" : `Capturing the ${KIND_WORD[kind]}`}</StatusPill>
        <span className="font-mono text-xs text-muted tabular-nums" data-testid="capture-counts">
          {state.sent} sent · {state.acked} analysed{state.rejected ? ` · ${String(state.rejected)} refused` : ""}
        </span>
        <span className="ml-auto flex gap-2">
          {retryable ? (
            <Button size="sm" variant="secondary" onClick={onRetry}>
              <RefreshCw aria-hidden="true" /> Try again
            </Button>
          ) : null}
          <Button size="sm" variant="ghost" onClick={onStop}>
            <VideoOff aria-hidden="true" /> Stop capture
          </Button>
        </span>
      </div>
      <p role="status" aria-live="polite" className={cn("text-sm", tone === "down" ? "text-alert-fg" : "text-muted")}>
        {text}
        {rejection ? ` ${rejection}` : ""}
      </p>
    </div>
  );
}

/**
 * The capture bar of a push stream on the Watch view: what this tab sends into it, and
 * starting or stopping the analysis.
 */
export function CapturePanel({
  streamId,
  running,
  hasEnabledAsks,
  onCapture,
  busy,
  onStart,
  onStop,
  runBusy,
}: {
  streamId: string;
  running: boolean;
  hasEnabledAsks: boolean;
  onCapture: (kind: CaptureKind) => void;
  busy: CaptureKind | null;
  onStart: () => void;
  onStop: () => void;
  runBusy: boolean;
}) {
  const session = useCapture();
  const mine = session?.streamId === streamId ? session : null;
  return (
    <section
      aria-label="Browser capture"
      className="flex flex-col gap-3 rounded-lg border border-border bg-surface-1 p-4"
      data-testid="capture-panel"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 flex-col gap-1">
          <h2 className="text-base font-semibold text-text">Browser capture</h2>
          <p className="text-sm text-muted">
            This stream gets its picture from a browser: a webcam or a shared screen, sent at 5 frames a second.
          </p>
        </div>
        {running ? (
          <Button writes size="sm" variant="secondary" disabled={runBusy} onClick={onStop}>
            <CircleStop aria-hidden="true" /> Stop analysing
          </Button>
        ) : (
          <Button writes size="sm" disabled={runBusy || !hasEnabledAsks} onClick={onStart} title={hasEnabledAsks ? undefined : "Add an ask first"}>
            <Play aria-hidden="true" /> Start analysing
          </Button>
        )}
      </div>
      {!running && !hasEnabledAsks ? (
        <p className="text-xs text-muted">Add an ask on the right, then start analysing.</p>
      ) : null}
      {mine ? (
        <CaptureState session={mine} />
      ) : session ? (
        <p className="text-sm text-muted">
          This tab is capturing into{" "}
          <Link className="font-medium text-text underline underline-offset-2" to={`/live/${encodeURIComponent(session.streamId)}`}>
            {session.streamName}
          </Link>
          . Stop that capture to use this stream.
        </p>
      ) : (
        <CaptureButtons onCapture={onCapture} busy={busy} />
      )}
    </section>
  );
}

/** In the header while this tab captures: where it goes, and Stop. */
/**
 * `bar`: the phone header, where the capture is shown while it runs (not only inside the menu):
 * 44 px targets for the stream link and for Stop. `menu`: inside the phone menu, Stop included.
 */
export function CaptureIndicator({ variant = "desktop" }: { variant?: "desktop" | "bar" | "menu" }) {
  const session = useCapture();
  if (!session) return null;
  return <Indicator session={session} variant={variant} />;
}

function Indicator({ session, variant }: { session: CaptureSession; variant: "desktop" | "bar" | "menu" }) {
  const phone = variant !== "desktop";
  const state = useSessionState(session);
  const tone: StatusTone = state.connection === "closed" ? "down" : state.watching ? "ok" : "warn";
  return (
    <span className="flex items-center gap-1" data-testid="capture-indicator">
      <Link
        to={`/live/${encodeURIComponent(session.streamId)}`}
        className={cn("rounded-full", variant === "bar" && "flex min-h-11 min-w-11 items-center justify-center")}
        title={`${session.kind === "webcam" ? "Webcam" : "Screen"} into ${session.streamName}. ${pushStatus(state).text} Open the stream.`}
      >
        {/* Short, so the header stays on one line at 1024 px; the stream is in the tooltip. */}
        <StatusPill tone={tone}>
          {session.kind === "webcam" ? <Camera aria-hidden="true" className="size-3.5" /> : <MonitorUp aria-hidden="true" className="size-3.5" />}
          <span className={phone ? "sr-only" : "sr-only xl:not-sr-only"}>{session.kind === "webcam" ? "Webcam" : "Screen"}</span>
        </StatusPill>
      </Link>
      {/* Below 1440 px Stop lives on the stream's capture panel (one click away). */}
      <Button
        size={variant === "bar" ? "icon" : "icon-sm"}
        variant="ghost"
        className={cn(phone ? "inline-flex" : "hidden xl:inline-flex", variant === "bar" && "size-11")}
        aria-label="Stop capture"
        title="Stop capture"
        onClick={() => {
          stopCapture();
        }}
      >
        <VideoOff aria-hidden="true" />
      </Button>
    </span>
  );
}
