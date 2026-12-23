import { Cctv, Eye, Pencil, Plus, Server } from "lucide-react";
import { useCallback, useMemo, useRef, useState } from "react";
import { Link } from "react-router";

import { Page, PageHeader } from "@/app/PageHeader";
import { PageStatus } from "@/app/PageStatus";
import { sectionFor } from "@/app/sections";
import { OnboardingEmpty } from "@/components/OnboardingEmpty";
import { ErrorState, LoadingState } from "@/components/states";
import { StatusPill } from "@/components/StatusPill";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { api } from "@/lib/api/client";
import { detailLabel, type DetailChoice } from "@/features/detail/highDetail";
import { describeError } from "@/lib/api/messages";
import { useNoFastModel } from "@/app/useNoFastModel";
import { useSystemStatus } from "@/app/useSystemStatus";
import type { Monitor } from "@/lib/api/types";
import { useApi } from "@/lib/api/useApi";

import { CADENCE_PRESETS, cadenceTruth, healthDetail, highDetailFallback, healthFacts, healthNotes, healthRaw, healthState, switchOn } from "./health";
import { MonitorForm } from "./MonitorForm";
import { retentionSummary, usageOf, type StreamStorage } from "@/features/storage/retention";
import { describeSchedule } from "./schedule";

/** Health changes by the second (frame age, retries): poll a little faster than the System page. */
export const MONITOR_POLL_MS = 5_000;

const KIND = { rtsp: "RTSP camera", http: "HTTP camera" } as Record<string, string>;

function MonitorRow({
  monitor,
  enabled,
  onToggle,
  onEdit,
  busy,
  detail: streamDetail,
  usage,
}: {
  monitor: Monitor;
  /** The stream's disk use (system status), for the "keeps everything" growth; undefined before it is known. */
  usage?: StreamStorage | undefined;
  /** The stream's High detail setting and what is in effect (read from the stream: monitors do not carry it). */
  detail?: { setting: DetailChoice; inEffect: DetailChoice | undefined } | undefined;
  /** The switch position (the click shows at once; the server's answer follows). */
  enabled: boolean;
  onToggle: (on: boolean) => void;
  onEdit: () => void;
  busy: boolean;
}) {
  const state = healthState(monitor.health);
  const detail = healthDetail(monitor.health);
  const raw = healthRaw(monitor.health);
  const facts = healthFacts(monitor.health);
  const notes = healthNotes(monitor.health);
  const switchId = `monitor-on-${monitor.stream_id}`;
  const cadence = CADENCE_PRESETS.find((p) => p.key === monitor.cadence_preset)?.label ?? monitor.cadence_preset;
  const cadenceInfo = cadenceTruth(monitor);
  const fallback = highDetailFallback(monitor.health);
  const detailText = streamDetail ? detailLabel(streamDetail.setting, streamDetail.inEffect) : null;
  return (
    <li
      className="grid grid-cols-1 items-start gap-x-6 md:grid-cols-[minmax(0,1.3fr)_minmax(0,1.6fr)_auto] gap-y-2 rounded-lg border border-border bg-surface-1 p-4"
      data-testid="monitor-row"
      data-state={monitor.health.state}
      data-reason={monitor.health.reason ?? undefined}
    >
      <div className="flex min-w-0 flex-col gap-1">
        <h3 className="truncate text-sm font-semibold text-text" title={monitor.name}>
          {monitor.name}
        </h3>
        <p className="text-xs text-muted">{KIND[monitor.kind] ?? monitor.kind}</p>
        {monitor.link_title ? (
          <p className="truncate text-xs text-text" title={monitor.link_title} data-testid="monitor-link-title">
            {monitor.link_title}
            {monitor.link_kind === "resolved" ? <span className="text-muted"> · page link, looked up again by itself</span> : null}
          </p>
        ) : monitor.link_kind === "resolved" ? (
          <p className="text-xs text-muted" data-testid="monitor-link-title">Page link, looked up again by itself</p>
        ) : null}
        {detailText ? (
          <p className="text-xs text-muted" data-testid="monitor-detail-setting">
            {detailText}
          </p>
        ) : null}
        <p className="truncate text-xs text-muted" title={describeSchedule(monitor.schedule)}>
          {describeSchedule(monitor.schedule)}
        </p>
        <p className="text-xs text-muted">
          <span data-testid="monitor-retention">{retentionSummary(monitor.retention_days, usage)}</span> · cadence {cadence}
          {cadenceInfo.applied === false ? (
            <span title={cadenceInfo.note} data-testid="monitor-cadence-note">
              {" "}
              (not applied yet)
            </span>
          ) : null}
        </p>
      </div>
      <div className="flex min-w-0 flex-col items-start gap-1.5">
        <StatusPill tone={state.tone} title={detail ?? undefined}>
          <span data-testid="monitor-health">{state.label}</span>
        </StatusPill>
        {detail ? (
          <p className={fallback ? "text-xs text-muted" : "text-xs text-text"} data-testid="monitor-detail">
            {detail}
          </p>
        ) : null}
        {raw ? (
          <details className="max-w-full text-xs text-muted">
            <summary className="cursor-pointer select-none hover:text-text">Details</summary>
            <p className="mt-1 max-h-32 overflow-y-auto font-mono break-all" data-testid="monitor-raw">
              {raw}
            </p>
          </details>
        ) : null}
        {notes.length ? (
          <p className="max-w-full text-xs text-muted" data-testid="monitor-notes">
            <span className="font-medium">Also:</span> {notes.join(" ")}
          </p>
        ) : null}
        {facts.length ? (
          <p className="font-mono text-xs text-muted tabular-nums" data-testid="monitor-facts">
            {facts.join(" · ")}
          </p>
        ) : null}
        {monitor.health.state === "running" || monitor.health.state === "degraded" ? (
          <p className="font-mono text-xs text-muted tabular-nums">
            {monitor.health.effective_hz.toFixed(1)} beats/s · asks want {monitor.health.demand_hz.toFixed(1)}/s
          </p>
        ) : null}
      </div>
      <div className="flex items-center gap-2">
        <label htmlFor={switchId} className="flex items-center gap-2 text-sm text-text">
          <Switch writes
            id={switchId}
            checked={enabled}
            disabled={busy}
            onChange={(e) => {
              onToggle(e.target.checked);
            }}
          />
          <span className="w-7">{enabled ? "On" : "Off"}</span>
          <span className="sr-only">: monitor {monitor.name}</span>
        </label>
        <Button size="sm" variant="secondary" asChild>
          <Link to={`/live/${encodeURIComponent(monitor.stream_id)}`} aria-label={`Open ${monitor.name} in Watch`}>
            <Eye aria-hidden="true" /> Watch
          </Link>
        </Button>
        <Button writes size="icon-sm" variant="ghost" aria-label={`Edit ${monitor.name}`} title="Edit" onClick={onEdit}>
          <Pencil aria-hidden="true" />
        </Button>
      </div>
    </li>
  );
}

/** Cameras that run by themselves: health, on/off, schedule, retention, cadence. */
export function MonitorsPage() {
  const section = sectionFor("/monitors");
  const load = useCallback((signal: AbortSignal) => api.get("/api/v1/monitors", { signal }), []);
  const monitors = useApi(load, { pollMs: MONITOR_POLL_MS });
  const system = useSystemStatus();
  const noModel = useNoFastModel();
  const loadStreams = useCallback((signal: AbortSignal) => api.get("/api/v1/streams", { signal }), []);
  const streams = useApi(loadStreams, { pollMs: MONITOR_POLL_MS });
  const detailOf = (id: string) => {
    const s = streams.state === "ready" ? streams.data.find((x) => x.id === id) : undefined;
    return s ? { setting: s.detail ?? "standard", inEffect: s.detail_in_effect } : undefined;
  };
  const [form, setForm] = useState<{ key: number; monitor: Monitor | null } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  // The control that opened the form gets the focus back when it closes.
  const opener = useRef<HTMLElement | null>(null);
  const openForm = (monitor: Monitor | null) => {
    opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setForm({ key: Date.now(), monitor });
  };
  const closeForm = () => {
    setForm(null);
    const el = opener.current;
    window.setTimeout(() => {
      el?.focus();
    }, 0);
  };

  // Switch positions clicked, with the server's value at the click: shown until the
  // list reports a different value (the confirmation, or someone else's change).
  // `was` holds the run too, so a later run started by hand is not masked by an old click.
  const [pending, setPending] = useState<Record<string, { on: boolean; was: string }>>({});
  const shown = (m: Monitor) => `${String(switchOn(m))}|${m.health.run_id ?? ""}`;
  const toggle = async (monitor: Monitor, enabled: boolean) => {
    setBusy(monitor.stream_id);
    setError(null);
    setPending((p) => ({ ...p, [monitor.stream_id]: { on: enabled, was: shown(monitor) } }));
    try {
      await api.patch("/api/v1/streams/{stream_id}/monitor", { path: { stream_id: monitor.stream_id }, body: { enabled } });
      monitors.reload();
    } catch (err) {
      setPending((p) => Object.fromEntries(Object.entries(p).filter(([id]) => id !== monitor.stream_id)));
      const m = describeError(err);
      setError(`${monitor.name}: ${m.title}${m.detail ? `. ${m.detail}` : ""}`);
    } finally {
      setBusy(null);
    }
  };

  const list = useMemo(() => (monitors.state === "ready" ? monitors.data : []), [monitors]);
  // The list reports another value than at the click: that click is settled. Forgotten here, or it
  // would show again when the camera comes back to the value it had then.
  const settled = list.filter((m) => (pending[m.stream_id]?.was ?? shown(m)) !== shown(m)).map((m) => m.stream_id);
  if (settled.length) setPending((p) => Object.fromEntries(Object.entries(p).filter(([id]) => !settled.includes(id))));
  const addButton = (
    <Button writes
      onClick={() => {
        openForm(null);
      }}
    >
      <Plus aria-hidden="true" /> Add a camera
    </Button>
  );

  return (
    <Page>
      <PageHeader title={section.label} summary={section.summary} actions={addButton} />
      <PageStatus of={monitors} pausedText="Monitors keep their schedule and keep recording; answers resume by themselves when the decision model is back." />
      {error ? (
        <p role="alert" className="text-sm text-alert-fg">
          {error}
        </p>
      ) : null}
      {monitors.state === "loading" ? <LoadingState label="Loading monitors" /> : null}
      {monitors.state === "error" ? (
        <ErrorState title={describeError(monitors.error).title} onRetry={monitors.reload}>
          {describeError(monitors.error).detail}
        </ErrorState>
      ) : null}
      {monitors.state === "ready" && list.length === 0 ? (
        <OnboardingEmpty
          icon={Cctv}
          title={section.empty.title}
          first={
            <>
              {noModel ? (
                <Button asChild>
                  <Link to="/settings/models">
                    <Server aria-hidden="true" /> Set up a model first
                  </Link>
                </Button>
              ) : null}
              <Button writes
                variant={noModel ? "secondary" : "primary"}
                onClick={() => {
                  openForm(null);
                }}
              >
                <Plus aria-hidden="true" /> Add a camera
              </Button>
            </>
          }
        >
          {section.empty.body} Add an RTSP or HTTP camera; it watches by itself inside its schedule. No camera at hand? A
          demo clip runs without one.
          {noModel ? " Nothing can be watched until a model is connected: Settings > Models." : ""}
        </OnboardingEmpty>
      ) : null}
      {list.length ? (
        <section aria-labelledby="monitors-heading" className="flex flex-col gap-3">
          <h2 id="monitors-heading" className="sr-only">
            Cameras
          </h2>
          <ul className="flex flex-col gap-3">
            {list.map((m) => (
              <MonitorRow
                key={m.stream_id}
                monitor={m}
                enabled={pending[m.stream_id]?.on ?? switchOn(m)}
                busy={busy === m.stream_id}
                detail={detailOf(m.stream_id)}
                usage={system.state === "ready" ? usageOf(system.data, m.stream_id) : undefined}
                onToggle={(on) => {
                  void toggle(m, on);
                }}
                onEdit={() => {
                  openForm(m);
                }}
              />
            ))}
          </ul>
          <p className="text-xs text-muted">
            Refreshed every few seconds. A camera that drops shows Degraded and reconnects by itself; an outage counts once
            per run.
          </p>
        </section>
      ) : null}
      {form ? (
        <MonitorForm
          key={form.key}
          open
          monitor={form.monitor}
          takenNames={list.map((m) => m.name)}
          streamDetail={form.monitor ? (detailOf(form.monitor.stream_id)?.setting ?? "standard") : "standard"}
          highDetail={system.state === "ready" ? (system.data.high_detail ?? { configured: false, sleeping: false, state: "unknown" as const }) : "loading"}
          frameSize={system.state === "ready" ? (system.data.frame_size ?? undefined) : undefined}
          usage={form.monitor && system.state === "ready" ? usageOf(system.data, form.monitor.stream_id) : undefined}
          coolingOffHours={system.state === "ready" ? system.data.storage?.retention?.cooling_off_hours : undefined}
          unackedExtraDays={system.state === "ready" ? system.data.storage?.retention?.unacked_extra_days : undefined}
          onClose={closeForm}
          onSaved={() => {
            closeForm();
            monitors.reload();
          }}
        />
      ) : null}
    </Page>
  );
}
