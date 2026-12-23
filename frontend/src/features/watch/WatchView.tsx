import { CircleStop, CloudOff, Gauge, History, Info, PauseCircle, Play, Radio, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router";

import { inferenceSummary } from "@/app/inference";
import { RefreshNotice } from "@/app/PageStatus";
import { useOnline } from "@/app/useOnline";
import { onlyHighDetailTrouble } from "@/features/detail/highDetail";
import type { SettingsItem } from "@/features/detail/highDetail";
import { StreamSettings, type StreamSettingsHandle } from "./StreamSettings";
import { SettingsMarker } from "./SettingsMarker";
import { useSystemStatus } from "@/app/useSystemStatus";
import { trimmedNote, usageOf } from "@/features/storage/retention";
import { AnswerChip } from "@/components/AnswerChip";
import { MIN_SPAN_MS, followView, zoomView, type View } from "@/components/decision-ribbon/binning";
import { DecisionRibbon, type RibbonEvent, type RibbonTrack } from "@/components/decision-ribbon/DecisionRibbon";
import { ribbonHeight } from "@/components/decision-ribbon/draw";
import { ErrorState, LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";
import type { OverlayLayer } from "@/components/video-stage/OverlayCanvas";
import { drawBoxes, isNoHeatmap } from "@/components/video-stage/localization";
import { OverlayControls, type BoxSource } from "@/components/video-stage/OverlayControls";
import { VideoStage, type StageSource } from "@/components/video-stage/VideoStage";
import { acquireMedia, describeMediaError, startCapture, type CaptureKind } from "@/features/live/captureSession";
import { CapturePanel } from "@/features/live/CaptureControls";
import { DecisionTrace } from "./DecisionTrace";
import { usePreview } from "@/features/live/usePreview";
import { toApiError } from "@/lib/api/client";
import { describeError, problemLine } from "@/lib/api/messages";
import { useApi } from "@/lib/api/useApi";
import { usePalette } from "@/lib/palette";
import { cn } from "@/lib/utils";

import { cameraTrouble } from "@/features/monitors/health";
import { degradedWords, fallbackSentence, isLongReason } from "@/features/monitors/reasonCodes";

import { AddAsk } from "./AddAsk";
import { AdvancedDrawer } from "./AdvancedDrawer";
import { limitedText, limitedTodo, rateNote } from "./limited";
import { useWatchApi } from "./api-context";
import { ArchivedAsks } from "./ArchivedAsks";
import type { Ask, AskSpec, Stream, StreamStatus } from "./api/types";
import { AsksMenu } from "@/features/templates/AsksMenu";
import { AskList } from "./AskList";
import { forSave } from "./spec";
import { EventList } from "./EventList";
import { commandFor, ownsKey } from "./keyboard";
import type { CloseReason } from "./store/liveStore";
import { answersPerSecond } from "./store/selectors";
import { useLiveRun } from "./useLiveRun";

const LIVE_SLACK_MS = 600;
const DEFAULT_SPAN_MS = 60_000;
/** Localization older than this is not drawn (docs/perception.md). */
const LOC_MAX_AGE_MS = 2_000;
/** One analysis frame at 5 fps: a result from an earlier frame is drawn as stale. */
const ANALYSIS_FRAME_MS = 200;
/** Height above and around the stage: app header, page title, gaps, overlay toolbar. */
const PAGE_CHROME_PX = 230;
/** The ribbon's own header and padding, on top of its tracks. */
const RIBBON_CHROME_PX = 64;

export function StageBanner({
  tone,
  title,
  children,
  action,
}: {
  tone: "paused" | "offline";
  title: string;
  children: ReactNode;
  action?: ReactNode;
}) {
  const Icon = tone === "paused" ? PauseCircle : CloudOff;
  return (
    <div
      role="status"
      className="flex max-w-xl items-start gap-3 rounded-lg border border-unsure/60 bg-surface-1 px-4 py-3 text-sm text-text"
      data-testid={`banner-${tone}`}
    >
      <Icon aria-hidden="true" className="mt-0.5 size-5 shrink-0 text-unsure-fg" />
      <div className="flex min-w-0 flex-col gap-1">
        <p className="font-semibold">{title}</p>
        <div className="text-muted">{children}</div>
      </div>
      {action ? <div className="shrink-0 self-center">{action}</div> : null}
    </div>
  );
}

/** "; reconnecting in about 4 s." counting down to `until` (wall-clock ms). */
function RetryIn({ until }: { until: number }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => {
      setNow(Date.now());
    }, 500);
    return () => {
      window.clearInterval(id);
    };
  }, []);
  const seconds = Math.max(0, Math.ceil((until - now) / 1000));
  // Inside the banner's live region: the ticking seconds are hidden from screen readers, which
  // would otherwise announce the banner again every second; they get the static words.
  return (
    <>
      <span aria-hidden="true">{seconds > 0 ? `; reconnecting in about ${seconds} s.` : "; reconnecting now."}</span>
      <span className="sr-only">; reconnecting.</span>
    </>
  );
}

type Drawer = { key: number; mode: "new" | "edit"; ask?: Ask; question: string; spec: AskSpec } | null;

const CLOSED_TITLE: Record<CloseReason, string> = {
  session: "Your session ended",
  not_found: "This run is gone",
  forbidden: "The server refused the connection",
  bad_request: "The server refused the connection",
};
const CLOSED_TEXT: Record<CloseReason, string> = {
  session: "Sign in again to follow the stream. The answers up to now stay below.",
  not_found: "The server no longer has this run (deleted, or restarted without it). Not retrying; the answers up to now stay below.",
  forbidden: "This page's address is not allowed to open the live connection. Not retrying; open Open-Span-03 at its own address.",
  bad_request: "The live connection was refused as malformed. Not retrying; reload the page.",
};

/** Everything about one stream once its asks and status are loaded. */
function WatchLoaded({
  stream,
  initialAsks,
  status,
  windowMs,
  historic,
  pinned,
  atMs,
  onRunChanged,
  onStreamChanged,
}: {
  stream: Stream;
  initialAsks: Ask[];
  status: StreamStatus;
  windowMs?: number | undefined;
  /** An earlier run of the stream, opened at a moment (Events, Memory). */
  historic: boolean;
  /** The address names the run: when another one starts, this one stays and becomes `historic`. */
  pinned: boolean;
  /** Open paused at this media time instead of following the newest beat. */
  atMs: number | null;
  /** A run was started or stopped here: load the stream's status again. */
  onRunChanged: () => void;
  /** The stream itself changed (its High detail setting): read it again. */
  onStreamChanged?: (() => void) | undefined;
}) {
  const api = useWatchApi();
  const palette = usePalette();
  const online = useOnline();
  const system = useSystemStatus();
  const fastSummary = inferenceSummary(system);
  const fast = { ready: fastSummary.tone === "ok", label: fastSummary.label };
  const runId = status.run_id;
  const { store, version, client, error } = useLiveRun(api, runId, status.head_ms, windowMs, historic ? status : null);
  // The kind the server reports for the run (a file is played from its media, not followed).
  const isFile = (status.source_kind ?? stream.kind) === "file";

  const [asks, setAsks] = useState(() => [...initialAsks].sort((a, b) => a.position - b.position));
  const [mutationError, setMutationError] = useState<string | null>(null);
  const [savedTemplate, setSavedTemplate] = useState<string | null>(null);
  const [drawer, setDrawer] = useState<Drawer>(null);
  // Opened at a moment (an event, a cited note): paused there, not following. A moment that
  // retention has removed opens where the kept history starts.
  const openAt = atMs === null ? null : Math.max(atMs, (status.kept_from_ms ?? -1) + 1);
  const [live, setLive] = useState(openAt === null);
  const [playing, setPlaying] = useState(openAt === null);
  const [playhead, setPlayhead] = useState(openAt ?? status.head_ms);
  const [seekToken, setSeekToken] = useState(openAt === null ? 0 : 1);
  const [view, setView] = useState<View>(() =>
    openAt === null
      ? followView({ start: 0, end: DEFAULT_SPAN_MS }, Math.max(status.head_ms, DEFAULT_SPAN_MS))
      : { start: Math.max(0, openAt - DEFAULT_SPAN_MS / 2), end: Math.max(0, openAt - DEFAULT_SPAN_MS / 2) + DEFAULT_SPAN_MS },
  );
  const [mediaProblem, setMediaProblem] = useState<string | null>(null);
  const [runBusy, setRunBusy] = useState(false);
  const [captureBusy, setCaptureBusy] = useState<CaptureKind | null>(null);
  const [opacity, setOpacity] = useState(0.6);
  // Overlays are calm by default: only the first ask that locates something shows.
  const [shownLayers, setShownLayers] = useState<ReadonlySet<string>>(
    () => new Set(initialAsks.filter((a) => a.enabled && a.spec?.target).slice(0, 1).map((a) => a.id)),
  );

  // Another run of the same stream: what belongs to a run starts again (as the initial values above);
  // what the user is writing (the drawer, the ask box, the settings) stays.
  const [shownRun, setShownRun] = useState(runId);
  if (shownRun !== runId) {
    setShownRun(runId);
    setAsks([...initialAsks].sort((a, b) => a.position - b.position));
    setLive(true);
    setPlaying(true);
    setPlayhead(status.head_ms);
    setSeekToken(0);
    setView(followView({ start: 0, end: DEFAULT_SPAN_MS }, Math.max(status.head_ms, DEFAULT_SPAN_MS)));
    setMediaProblem(null);
    setMutationError(null);
  }

  const head = Math.max(store.head, status.head_ms);
  // Live streams pin the playhead to the newest beat while Live is on.
  const displayT = !isFile && live ? head : playhead;
  const paused = store.runState === "paused";
  const ended = store.runState === "stopped" || store.runState === "failed";
  const degraded = store.runState === "degraded";
  // Closed for good (no retry): the run is gone, the session ended, the origin was refused.
  const closedFor = store.connection === "closed" ? store.closeReason : null;
  const reconnecting = store.connection === "reconnecting" || (store.connection === "closed" && !closedFor);
  const offline = !online || reconnecting || closedFor !== null;

  // Not live and playing (live streams): the playhead moves in real time until it
  // catches up with the newest beat, then Live takes over again.
  const playheadRef = useRef(playhead);
  useEffect(() => {
    playheadRef.current = playhead;
  }, [playhead]);
  useEffect(() => {
    if (isFile || live || !playing) return;
    let last = performance.now();
    const id = window.setInterval(() => {
      const now = performance.now();
      const next = playheadRef.current + (now - last);
      last = now;
      if (next >= store.head - LIVE_SLACK_MS) {
        setLive(true);
        setPlayhead(store.head);
      } else {
        playheadRef.current = next;
        setPlayhead(next);
      }
    }, 100);
    return () => {
      window.clearInterval(id);
    };
  }, [isFile, live, playing, store]);

  const shownView = useMemo(() => {
    if (!live) return view;
    const span = view.end - view.start;
    return followView(view, isFile ? displayT + span * 0.2 : head);
  }, [live, view, isFile, displayT, head]);

  // Retention removed this run's beginning: nothing before it can be shown, so the playhead stops there.
  // The live mark (WebSocket status messages of this run) moves every retention pass; marks only
  // move forward, so the later of the loaded one and the live one.
  const socketStatus = store.status?.run_id === status.run_id ? store.status : null;
  // The stream started another run (its status came over this run's socket): load that one, unless
  // the user has left the newest beat to look at this one; then a note says so and they choose.
  const otherRun = !historic && store.status !== null && store.status.run_id !== status.run_id;
  const reading = !pinned && !(live && playing);
  useEffect(() => {
    if (otherRun && !reading) onRunChanged();
  }, [otherRun, reading, onRunChanged]);
  const liveKept = socketStatus?.kept_from_ms ?? null;
  const keptFromMs = liveKept !== null && liveKept > (status.kept_from_ms ?? -1) ? liveKept : (status.kept_from_ms ?? null);
  const keptFrom = liveKept !== null && liveKept > (status.kept_from_ms ?? -1) ? (socketStatus?.kept_from ?? null) : (status.kept_from ?? null);
  const floorMs = keptFromMs === null ? 0 : keptFromMs + 1;
  const seek = useCallback(
    (t: number) => {
      const clamped = Math.max(floorMs, isFile ? t : Math.min(t, head));
      if (!isFile) {
        if (clamped >= head - LIVE_SLACK_MS) {
          setLive(true);
          setPlayhead(head);
          return;
        }
        setLive(false);
      } else {
        setSeekToken((n) => n + 1);
        const span = shownView.end - shownView.start;
        if (clamped < shownView.start || clamped > shownView.end) setView({ start: Math.max(0, clamped - span / 2), end: Math.max(0, clamped - span / 2) + span });
        setLive(false);
      }
      setPlayhead(clamped);
    },
    [head, isFile, shownView, floorMs],
  );

  const onViewChange = useCallback(
    (next: View) => {
      const zoomed = Math.abs(next.end - next.start - (shownView.end - shownView.start)) > 1;
      if (!zoomed) setLive(false);
      setView(next);
    },
    [shownView],
  );

  const goLive = useCallback(() => {
    setLive(true);
    setPlaying(true);
    if (!isFile) setPlayhead(head);
  }, [head, isFile]);

  const updateAsk = useCallback(
    async (ask: Ask, patch: Partial<Ask>) => {
      setAsks((list) => list.map((a) => (a.id === ask.id ? { ...a, ...patch } : a)));
      try {
        const saved = await api.updateAsk(stream.id, ask.id, patch);
        setAsks((list) => list.map((a) => (a.id === saved.id ? saved : a)));
        setMutationError(null);
      } catch (err) {
        // Undo this change only: other asks may have changed meanwhile.
        setAsks((list) => list.map((a) => (a.id === ask.id ? ask : a)));
        setMutationError(problemLine(err));
      }
    },
    [api, stream.id],
  );

  const toggleAsk = useCallback(
    (ask: Ask, enabled: boolean) => {
      void updateAsk(ask, { enabled });
    },
    [updateAsk],
  );

  // Keyboard: space/K play-pause, J/L 5 s back/forward, [ ] zoom, Shift+1-9 toggle asks.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || ownsKey(e.target, e.key)) return;
      const command = commandFor(e.key, { ctrl: e.ctrlKey, meta: e.metaKey, alt: e.altKey, shift: e.shiftKey }, e.code);
      if (!command) return;
      e.preventDefault();
      switch (command.type) {
        case "toggle-play":
          if (!isFile && live) {
            setLive(false);
            setPlaying(false);
            setPlayhead(head);
          } else setPlaying((p) => !p);
          break;
        case "seek":
          seek(displayT + command.deltaMs);
          break;
        case "zoom": {
          const anchor = displayT >= shownView.start && displayT <= shownView.end ? displayT : (shownView.start + shownView.end) / 2;
          setView(zoomView(shownView, command.factor, anchor, Math.max(head, MIN_SPAN_MS)));
          break;
        }
        case "toggle-ask": {
          const ask = asks[command.index];
          if (ask) toggleAsk(ask, !ask.enabled);
          break;
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
    };
  }, [asks, displayT, head, isFile, live, seek, shownView, toggleAsk]);

  const saveNew = async (question: string, spec: AskSpec) => {
    const ask = await api.createAsk(stream.id, { question, spec: forSave(spec), enabled: true });
    setAsks((list) => [...list, ask]);
  };

  const saveEdit = async (ask: Ask, question: string, spec: AskSpec) => {
    const saved = await api.updateAsk(stream.id, ask.id, { question, spec: forSave(spec) });
    setAsks((list) => list.map((a) => (a.id === saved.id ? saved : a)));
  };

  // A failed delete or archive puts back only its own ask (the list is in position order).
  const putBack = (ask: Ask) => {
    setAsks((list) => (list.some((a) => a.id === ask.id) ? list : [...list, ask].sort((a, b) => a.position - b.position)));
  };

  const deleteAsk = async (ask: Ask) => {
    setAsks((list) => list.filter((a) => a.id !== ask.id));
    try {
      await api.deleteAsk(stream.id, ask.id);
      store.forget(ask.id);
    } catch (err) {
      putBack(ask);
      setMutationError(problemLine(err));
    }
  };

  const [archiveTick, setArchiveTick] = useState(0);
  // Soft remove: the ask stops and disappears from the list, its readings and events stay.
  const archiveAsk = async (ask: Ask) => {
    setAsks((list) => list.filter((a) => a.id !== ask.id));
    try {
      await api.updateAsk(stream.id, ask.id, { archived: true });
      setArchiveTick((n) => n + 1);
    } catch (err) {
      putBack(ask);
      setMutationError(problemLine(err));
    }
  };

  const restoreAsk = async (ask: Ask) => {
    try {
      const saved = await api.updateAsk(stream.id, ask.id, { archived: false });
      setAsks((list) => [...list, saved].sort((a, b) => a.position - b.position));
      setArchiveTick((n) => n + 1);
      setMutationError(null);
    } catch (err) {
      setMutationError(problemLine(err));
    }
  };

  const moveAsk = async (ask: Ask, by: -1 | 1) => {
    const i = asks.findIndex((a) => a.id === ask.id);
    const other = asks[i + by];
    if (i < 0 || !other) return;
    const next = [...asks];
    next[i] = { ...other, position: ask.position };
    next[i + by] = { ...ask, position: other.position };
    setAsks(next);
    try {
      await Promise.all([
        api.updateAsk(stream.id, ask.id, { position: other.position }),
        api.updateAsk(stream.id, other.id, { position: ask.position }),
      ]);
    } catch (err) {
      setMutationError(problemLine(err));
      // One of the two may have been saved: the server's order, not a guess.
      api.listAsks(stream.id).then(
        (list) => {
          setAsks([...list].sort((a, b) => a.position - b.position));
        },
        () => undefined,
      );
    }
  };

  // version: the store mutates in place; these read it on every change.
  const tracks: RibbonTrack[] = useMemo(
    () =>
      asks.map((ask) => ({
        id: ask.id,
        label: ask.question,
        spec: ask.spec,
        track: store.track(ask.id),
        history: store.history(ask.id),
        enabled: ask.enabled,
      })),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [asks, store, version],
  );
  const events = store.events();
  const ribbonEvents: RibbonEvent[] = useMemo(
    // A change the deep model took back is not marked on the ribbon.
    () => events.filter((e) => e.pending === true || e.confirmed !== false).map((e) => ({ id: e.id, askId: e.ask_id, t: e.t_ms, kind: e.kind, label: e.to ?? "" })),
    [events],
  );

  // Following a live run: the analysis frames come over the preview socket.
  // `followable` comes from the server: a live run that has not ended.
  const followable = store.status ? store.followable : status.followable;
  const followPreview = followable && !historic && live && runId !== null;
  const preview = usePreview(runId, followPreview);
  const previewFrame = followPreview ? preview.frame : null;
  // Overlays belong to the frame on screen: the preview frame's beat when one is shown.
  const overlayT = previewFrame ? previewFrame.tMs : displayT;

  const located = useMemo(() => asks.filter((a) => a.enabled && a.spec?.target), [asks]);
  // Memoized: the overlay redraws when its layers change, not on every render (the playback clock ticks at 10 Hz).
  const layers: OverlayLayer[] = useMemo(() => located.flatMap((ask) => {
    if (!shownLayers.has(ask.id)) return [];
    const found = store.locFor(ask.id, overlayT, ANALYSIS_FRAME_MS, LOC_MAX_AGE_MS);
    if (!found) return [];
    const { loc, ageMs, stale } = found;
    const target = ask.spec?.target ?? "";
    return [
      {
        id: ask.id,
        label: target,
        heatmap: isNoHeatmap(loc.w, loc.h) ? null : { w: loc.w, h: loc.h, grid: loc.grid },
        boxes: drawBoxes(loc, target),
        stale: stale ? { ageMs } : null,
        source: loc.source ?? (loc.tracks?.length ? "detector" : "heatmap"),
      },
    ];
    // eslint-disable-next-line react-hooks/exhaustive-deps -- version: the store mutates in place
  }), [located, shownLayers, store, overlayT, version]);
  const boxSources: BoxSource[] = [...new Set(layers.flatMap((l) => (l.boxes.length && l.source ? [l.source] : [])))];

  const mediaUrl = isFile ? api.mediaUrl(stream.id) : null;
  const source: StageSource = mediaUrl
    ? { kind: "video", url: mediaUrl }
    : previewFrame
      ? { kind: "preview", frame: previewFrame }
      : runId
        ? { kind: "frames", frameUrl: (t: number) => api.frameUrl(runId, t) }
        : { kind: "none" };

  // The browser cannot play the file: ask the server why (a Range problem, a 404, ...).
  const probeMedia = useCallback(() => {
    if (!mediaUrl || typeof fetch !== "function") return;
    void (async () => {
      try {
        const response = await fetch(mediaUrl, { headers: { Range: "bytes=0-1" }, credentials: "same-origin" });
        if (response.ok) return;
        const message = describeError(await toApiError(response));
        setMediaProblem(message.detail ? `${message.title}. ${message.detail}` : message.title);
      } catch {
        // Unreachable server: the offline banner says so.
      }
    })();
  }, [mediaUrl]);

  const startRun = async () => {
    setRunBusy(true);
    try {
      await api.startStream(stream.id);
      onRunChanged();
    } catch (err) {
      setMutationError(describeError(err).detail ?? describeError(err).title);
    } finally {
      setRunBusy(false);
    }
  };
  const stopRun = async () => {
    setRunBusy(true);
    try {
      const stopped = await api.stopStream(stream.id);
      // The run socket says so too, but not before the next status message.
      store.setStatus(stopped);
      onRunChanged();
    } catch (err) {
      setMutationError(problemLine(err));
    } finally {
      setRunBusy(false);
    }
  };
  const capture = async (kind: CaptureKind) => {
    setCaptureBusy(kind);
    setMutationError(null);
    try {
      const media = await acquireMedia(kind);
      startCapture(kind, stream.id, stream.name, media);
    } catch (err) {
      setMutationError(describeMediaError(err, kind));
    } finally {
      setCaptureBusy(null);
    }
  };
  const running = !historic && (store.runState === "running" || store.runState === "starting" || store.runState === "degraded" || store.runState === "paused");
  const hasEnabledAsks = asks.some((a) => a.enabled);
  const [settingsItems, setSettingsItems] = useState<SettingsItem[]>([]);
  const settingsHandle = useRef<StreamSettingsHandle>(null);

  // Rates are measured on recent beats; with none coming in they would be stale.
  const stale = paused || offline || ended;
  const rate = stale
    ? 0
    : answersPerSecond(
        store,
        asks.filter((a) => a.enabled).map((a) => a.id),
      );

  // The sentence for people comes from the server (`detail`); the scrubbed error text is
  // behind a Details disclosure and the endpoint notes are a quieter line of their own.
  const noteText = store.notes.map((n) => n.text).join(" ");
  const reasonText = store.detail ?? fallbackSentence(store.reasonCode) ?? (noteText || null);
  const reason = reasonText ? `${reasonText} ` : "";
  const rawDetails = store.raw ? (
    <details className="mt-1 text-xs" data-testid="reason-raw">
      <summary className="cursor-pointer select-none">Details</summary>
      <p className="mt-1 max-h-24 overflow-y-auto font-mono break-all">{store.raw}</p>
    </details>
  ) : null;
  const systemLink = (
    <Button asChild size="sm" variant="secondary">
      <Link to="/system">Open System</Link>
    </Button>
  );
  const closedAction =
    closedFor === "session" ? (
      <Button asChild size="sm" variant="secondary">
        <Link to="/login">Sign in</Link>
      </Button>
    ) : (
      <Button
        size="sm"
        variant="secondary"
        onClick={() => {
          client?.retryNow();
        }}
      >
        <RefreshCw aria-hidden="true" /> Try again
      </Button>
    );
  let banner: ReactNode = null;
  if (closedFor) {
    banner = (
      <StageBanner tone="offline" title={CLOSED_TITLE[closedFor]} action={closedAction}>
        {CLOSED_TEXT[closedFor]}
      </StageBanner>
    );
  } else if (paused) {
    banner = (
      <StageBanner tone="paused" title="Inference is unavailable" action={systemLink}>
        {reason}The stream is still recorded; answers resume by themselves when the decision model is back.
        {rawDetails}
      </StageBanner>
    );
  } else if (store.runState === "failed") {
    banner = (
      <StageBanner tone="offline" title="The run stopped with an error" action={systemLink}>
        {reason || "Open System for the endpoint and stream states. "}The answers up to that moment stay below.
        {rawDetails}
      </StageBanner>
    );
  } else if (offline) {
    banner = (
      <StageBanner
        tone="offline"
        title="Offline"
        action={
          <Button
            size="sm"
            variant="secondary"
            onClick={() => {
              client?.retryNow();
            }}
          >
            <RefreshCw aria-hidden="true" /> Retry now
          </Button>
        }
      >
        {online ? "Lost the connection to Open-Span-03." : "This device is offline."} Showing the last answers
        {store.retryAt ? <RetryIn until={store.retryAt} /> : "."}
      </StageBanner>
    );
  }

  if (error) {
    const message = describeError(error);
    return (
      <ErrorState title={message.title} onRetry={() => { window.location.reload(); }}>
        {message.detail ?? "The run's answers did not load."}
      </ErrorState>
    );
  }

  // The stage gives way to the ribbon: it is as tall as the window allows once the header,
  // the overlay toolbar and every ribbon track have their room, so with 8 asks the ribbon
  // still starts above the fold (never below 240 px for the picture).
  const stageMaxHeight = `max(240px, min(56vh, calc(100vh - ${String(PAGE_CHROME_PX + RIBBON_CHROME_PX + ribbonHeight(tracks.length))}px)))`;
  // "Live" only when it is true: a live source, the run running, the socket open, this
  // device online and the decision model ready. Anything less says so instead.
  // Degraded for missing extras (no deep model, no heatmaps) is still live; a source in
  // trouble (the runtime's "source ..." reasons) is not.
  const answering = store.runState === "running" || (store.runState === "degraded" && !cameraTrouble(store.reasonCode));
  const liveNow = followable && answering && store.connection === "open" && online && fast.ready;
  let badge: ReactNode = null;
  if (!isFile && live && playing) {
    badge = liveNow ? (
      <span className="inline-flex items-center gap-1.5 rounded-full bg-stage-scrim px-2.5 py-1 text-xs font-semibold tracking-wide text-stage-text uppercase" data-testid="live-badge">
        <Radio aria-hidden="true" className="size-3.5 text-stage-accent" />
        Live
      </span>
    ) : (
      <span
        className="rounded-full bg-stage-scrim px-2.5 py-1 text-xs font-semibold tracking-wide text-stage-muted uppercase"
        title={fast.ready ? "No live answers right now" : fast.label}
        data-testid="not-live-badge"
      >
        Not live
      </span>
    );
  } else if (!playing) {
    badge = (
      <span className="rounded-full bg-stage-scrim px-2.5 py-1 text-xs font-semibold tracking-wide text-stage-text uppercase">
        Paused
      </span>
    );
  }

  return (
    <div className="flex flex-col gap-6" data-run-state={store.runState} data-connection={store.connection}>
      <div className="grid grid-cols-1 items-start gap-6 lg:grid-cols-[minmax(0,1fr)_340px] xl:grid-cols-[minmax(0,1fr)_400px]">
        <div className="flex min-w-0 flex-col gap-3">
          <VideoStage
            key={`stage:${runId ?? "none"}`}
            source={source}
            fallbackFrameUrl={runId ? (t: number) => api.frameUrl(runId, t) : undefined}
            clockLimitMs={head}
            timeMs={displayT}
            playing={playing && (isFile || !live)}
            seekToken={seekToken}
            onTime={
              isFile
                ? (t) => {
                    setPlayhead(t);
                  }
                : undefined
            }
            onEnded={() => {
              setPlaying(false);
            }}
            answersPerSecond={rate}
            rateNote={rateNote(store.limitedBy)}
            latencyMs={previewFrame ? preview.latencyMs : null}
            onMediaError={probeMedia}
            mediaProblem={mediaProblem}
            emptyText={stream.kind === "push" ? "No picture yet: start a capture on the right." : "No picture for this stream."}
            layers={layers}
            opacity={opacity}
            boxColor={palette.stageAccent}
            boxTextColor={palette.stage}
            style={{ maxHeight: stageMaxHeight }}
            badge={badge}
            banner={banner}
          />
          {degraded && !offline ? (
            // Answers keep coming, so the picture stays clear: one slim inline line.
            <div role="status" className="flex flex-col gap-1 text-xs text-muted" data-testid="degraded-note" data-reason={store.reasonCode ?? undefined}>
              <p className="flex items-center gap-1.5">
                <Info aria-hidden="true" className={cn("size-3.5 shrink-0", store.healthy === true ? "text-muted" : "text-unsure-fg")} />
                {onlyHighDetailTrouble(store.reasonCode, store.notes) ? (
                  <span className="min-w-0" data-testid="high-detail-note">
                    <span className="font-medium text-text">High detail (not available: using standard).</span> Still running: answers
                    come from the standard server, and High detail returns by itself when its server answers again.
                  </span>
                ) : (
                  <span className={isLongReason(store.reasonCode) ? "min-w-0" : "min-w-0 truncate"} title={`${reason}${degradedWords(store.reasonCode).tail}`} data-testid="degraded-reason">
                    <span className="font-medium text-text">{degradedWords(store.reasonCode).lead}</span> {reason}
                    {degradedWords(store.reasonCode).tail}
                  </span>
                )}
                <Link to="/system" className="shrink-0 font-medium text-text underline underline-offset-2">
                  System
                </Link>
              </p>
              {store.detail && noteText && !onlyHighDetailTrouble(store.reasonCode, store.notes) ? (
                <p className="pl-5" data-testid="degraded-notes">
                  {noteText}
                </p>
              ) : null}
              {rawDetails}
            </div>
          ) : null}
          {running && !offline && store.limitedBy && store.limitedBy !== "cadence" && limitedText(store.limitedBy) ? (
            // Where the readings-per-second figure is: why the rate is what it is. Only the models are an overload.
            <p className="flex items-center gap-1.5 text-xs text-muted" data-testid="limited-by" data-limited-by={store.limitedBy}>
              <Gauge aria-hidden="true" className="size-3.5 shrink-0" />
              <span>
                <span className="font-medium text-text">{limitedText(store.limitedBy)}</span> {limitedTodo(store.limitedBy)}
              </span>
            </p>
          ) : null}
          {trimmedNote(keptFrom, stream.retention_days) ? (
            <p role="note" className="flex items-center gap-1.5 text-xs text-muted" data-testid="trimmed-note">
              <History aria-hidden="true" className="size-3.5 shrink-0" />
              <span>{trimmedNote(keptFrom, stream.retention_days)}</span>
            </p>
          ) : null}
          {otherRun && reading ? (
            <div role="status" className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-text" data-testid="new-run-note">
              <Info aria-hidden="true" className="size-3.5 shrink-0" />
              <span>This stream has started a new run. You are looking at the one before it.</span>
              <Button size="sm" variant="secondary" onClick={onRunChanged}>
                Go to the new run
              </Button>
            </div>
          ) : null}
          {historic ? (
            <p role="note" className="flex items-center gap-1.5 text-xs text-muted" data-testid="historic-note">
              <History aria-hidden="true" className="size-3.5 shrink-0" />
              <span>An earlier run of this stream, opened at the moment you picked.</span>
              <Link to={`/live/${encodeURIComponent(stream.id)}`} className="shrink-0 font-medium text-text underline underline-offset-2">
                Open the current run
              </Link>
            </p>
          ) : null}
          <OverlayControls
            toggles={located.map((a) => ({
              id: a.id,
              label: `${String(asks.indexOf(a) + 1)} · ${a.spec?.target ?? a.question}`,
              on: shownLayers.has(a.id),
            }))}
            onToggle={(id, on) => {
              setShownLayers((set) => {
                const next = new Set(set);
                if (on) next.add(id);
                else next.delete(id);
                return next;
              });
            }}
            opacity={opacity}
            onOpacity={setOpacity}
            sources={boxSources}
          />
          <DecisionRibbon
            key={`ribbon:${runId ?? "none"}`}
            tracks={tracks}
            events={ribbonEvents}
            version={version}
            view={shownView}
            onViewChange={onViewChange}
            playhead={displayT}
            onScrub={seek}
            head={head}
            live={live}
            onLive={goLive}
            showLive={followable && !historic}
            thumbnailUrl={runId ? (t) => api.frameUrl(runId, t) : undefined}
            onNeedHistory={(from, to, points) => {
              void client?.loadHistory(from, to, points).catch(() => undefined);
            }}
          />
          <EventList events={events} asks={asks} onSeek={seek} className="mt-3" />
        </div>

        <aside className="flex min-w-0 flex-col gap-6" aria-label="Asks">
          {stream.kind === "push" && !historic ? (
            <CapturePanel
              streamId={stream.id}
              running={running}
              hasEnabledAsks={hasEnabledAsks}
              onCapture={(kind) => {
                void capture(kind);
              }}
              busy={captureBusy}
              onStart={() => {
                void startRun();
              }}
              onStop={() => {
                void stopRun();
              }}
              runBusy={runBusy}
            />
          ) : null}
          {(stream.kind === "rtsp" || stream.kind === "http") && !historic ? (
            <div className="flex flex-wrap items-center gap-3 rounded-lg border border-border bg-surface-1 p-4" data-testid="run-bar">
              <p className="min-w-0 flex-1 text-sm text-muted">
                {running ? "Analysing the camera live." : "Not analysing."}{" "}
                <Link to="/monitors" className="font-medium text-text underline underline-offset-2">
                  Monitors
                </Link>{" "}
                run cameras on a schedule.
                {stream.link_title ? (
                  <span className="mt-1 block text-text" data-testid="link-title-line">
                    {stream.link_title}
                    {stream.link_kind === "resolved" ? (
                      <span className="text-muted"> · a page link: the video address is looked up again by itself when it expires</span>
                    ) : null}
                  </span>
                ) : stream.link_kind === "resolved" ? (
                  <span className="mt-1 block" data-testid="link-title-line">
                    A page link: the video address is looked up again by itself when it expires.
                  </span>
                ) : null}
              </p>
              {running ? (
                <Button writes size="sm" variant="secondary" disabled={runBusy} onClick={() => {
                    void stopRun();
                  }}>
                  <CircleStop aria-hidden="true" /> Stop
                </Button>
              ) : (
                <Button writes size="sm" disabled={runBusy || !hasEnabledAsks} onClick={() => {
                    void startRun();
                  }} title={hasEnabledAsks ? undefined : "Add an ask first"}>
                  <Play aria-hidden="true" /> Start analysing
                </Button>
              )}
            </div>
          ) : null}
          <section aria-labelledby="asks-heading" className="flex flex-col gap-3">
            <div className="flex flex-col gap-1.5">
              <div className="flex items-baseline justify-between gap-3">
                <div className="flex items-center gap-1">
                  <h2 id="asks-heading" className="text-base font-semibold text-text">
                    Asks
                  </h2>
                  {historic ? null : (
                    <AsksMenu
                      streamName={stream.name}
                      asks={asks}
                      onSaved={(template) => {
                        setSavedTemplate(template.name);
                      }}
                    />
                  )}
                </div>
                <span className="text-xs text-muted">
                  <kbd className="font-sans">Shift</kbd>+1–9 turn an ask on or off
                </span>
              </div>
              <SettingsMarker
                items={historic ? [] : settingsItems}
                onActivate={() => {
                  settingsHandle.current?.reveal();
                }}
              />
            </div>
            {stale && asks.length ? (
              <p className={cn("text-xs font-medium", paused || offline ? "text-unsure-fg" : "text-muted")}>
                {paused
                  ? "Paused: these are the last answers before inference stopped."
                  : offline
                    ? "Offline: these are the last answers received."
                    : "This run has ended: the answers follow the playhead."}
              </p>
            ) : null}
            {savedTemplate ? (
              <p role="status" className="text-sm text-text" data-testid="saved-template">
                Saved as the template “{savedTemplate}”. <Link to="/templates" className="underline underline-offset-2">See your templates</Link>
              </p>
            ) : null}
            {mutationError ? (
              <p role="alert" className="text-sm text-alert-fg">
                {mutationError}
              </p>
            ) : null}
            {asks.length ? (
              <AskList
                asks={asks}
                store={store}
                atMs={displayT}
                stale={stale}
                staleLabel={paused ? "Paused" : offline ? "Offline" : "No answer"}
                onToggle={toggleAsk}
                onEdit={(ask) => {
                  if (ask.spec) setDrawer({ key: Date.now(), mode: "edit", ask, question: ask.question, spec: ask.spec });
                }}
                onDelete={(ask) => {
                  void deleteAsk(ask);
                }}
                onArchive={(ask) => {
                  void archiveAsk(ask);
                }}
                onMove={(ask, by) => {
                  void moveAsk(ask, by);
                }}
              />
            ) : (
              <div className="flex flex-col items-start gap-2 rounded-lg border border-dashed border-border p-4 text-sm text-muted">
                <p className="font-medium text-text">No asks yet</p>
                <p>
                  Ask a question in plain English, for example{" "}
                  <span className="text-text">“Is there a person?”</span> or{" "}
                  <span className="text-text">“How many people?”</span>
                </p>
                <AnswerChip size="sm" answer="yes" value="Answers show here" />
              </div>
            )}
            <ArchivedAsks
              streamId={stream.id}
              refreshKey={archiveTick}
              onRestore={(ask) => {
                void restoreAsk(ask);
              }}
            />
            <AddAsk
              streamId={stream.id}
              onSave={saveNew}
              onAdvanced={(question, spec) => {
                setDrawer({ key: Date.now(), mode: "new", question, spec });
              }}
            />
          </section>
          {!historic ? (
            <StreamSettings
              stream={stream}
              highDetail={system.state === "ready" ? system.data.high_detail : "loading"}
              frameSize={system.state === "ready" ? (system.data.frame_size ?? undefined) : undefined}
              status={socketStatus ?? status}
              onItems={setSettingsItems}
              handle={settingsHandle}
              usage={system.state === "ready" ? usageOf(system.data, stream.id) : undefined}
              coolingOffHours={system.state === "ready" ? system.data.storage?.retention?.cooling_off_hours : undefined}
              unackedExtraDays={system.state === "ready" ? system.data.storage?.retention?.unacked_extra_days : undefined}
              onChanged={() => {
                onStreamChanged?.();
              }}
            />
          ) : null}
        </aside>
      </div>

      {drawer ? (
        <AdvancedDrawer
          key={drawer.key}
          open
          onOpenChange={(open) => {
            if (!open) setDrawer(null);
          }}
          title={drawer.mode === "new" ? "New ask: Advanced" : "Edit ask"}
          question={drawer.question}
          spec={drawer.spec}
          trace={
            drawer.mode === "edit" && drawer.ask && runId ? (
              <DecisionTrace key={runId} runId={runId} askId={drawer.ask.id} headMs={store.head} />
            ) : undefined
          }
          onSave={async (question, spec) => {
            if (drawer.mode === "edit" && drawer.ask) await saveEdit(drawer.ask, question, spec);
            else await saveNew(question, spec);
          }}
        />
      ) : null}
    </div>
  );
}

/** The Watch view for one stream: loading and error states, then WatchLoaded. */
export function WatchView({
  stream,
  windowMs,
  runId = null,
  atMs = null,
  className,
  onStreamChanged,
}: {
  stream: Stream;
  windowMs?: number | undefined;
  /** Open this run (an earlier one is loaded over REST only); default the current run. */
  runId?: string | null;
  /** Open paused at this media time. */
  atMs?: number | null;
  className?: string;
  onStreamChanged?: () => void;
}) {
  const api = useWatchApi();
  const load = useCallback(
    async (signal: AbortSignal) => {
      const [asks, current] = await Promise.all([api.listAsks(stream.id, signal), api.getStatus(stream.id, signal)]);
      if (!runId || runId === current.run_id) return { asks, status: current, historic: false };
      // Everything that belongs to a run comes from that run, never from the current one: its mode,
      // kind and where retention cut its beginning (a mark of the current run would make an earlier
      // run unplayable and give it the wrong date).
      const [headMs, run] = await Promise.all([api.runHead(runId, signal), api.getRun(runId, signal)]);
      const status: StreamStatus = {
        ...current,
        run_id: runId,
        mode: run.mode,
        source_kind: run.source_kind ?? current.source_kind,
        kept_from_ms: run.kept_from_ms ?? null,
        kept_from: run.kept_from ?? null,
        limited_by: "none",
        image_detail_in_effect: "standard",
        frame_side_in_effect: null,
        frame_side_notes: [],
        demand_hz: 0,
        dropped_rows: 0,
        state: "stopped",
        reason: "an earlier run of this stream",
        reason_code: "ended",
        detail: "An earlier run of this stream.",
        raw: null,
        notes: [],
        followable: false,
        stats: {},
        effective_hz: 0,
        answers_hz: 0,
        head_ms: headMs,
      };
      return { asks, status, historic: true };
    },
    [api, stream.id, runId],
  );
  const data = useApi(load);
  return (
    <div className={cn("flex flex-col", className)}>
      <RefreshNotice of={data} />
      {data.state === "loading" ? <LoadingState label="Loading the stream" /> : null}
      {data.state === "error" ? (
        <ErrorState title={describeError(data.error).title} onRetry={data.reload}>
          {describeError(data.error).detail ?? "The stream did not load."}
        </ErrorState>
      ) : null}
      {data.state === "ready" ? (
        <WatchLoaded
          // Not the run: a restart must not discard what the user is writing.
          key={`${stream.id}:${runId ?? "current"}:${String(atMs)}`}
          stream={stream}
          initialAsks={data.data.asks}
          status={data.data.status}
          windowMs={windowMs}
          historic={data.data.historic}
          pinned={runId !== null}
          atMs={atMs}
          onRunChanged={data.reload}
          onStreamChanged={onStreamChanged}
        />
      ) : null}
    </div>
  );
}
