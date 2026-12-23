import { Activity, ArrowRight, Cctv, LayoutTemplate, Upload } from "lucide-react";
import { Link } from "react-router";

import { Page, PageHeader } from "@/app/PageHeader";
import { PageStatus } from "@/app/PageStatus";
import { sectionFor } from "@/app/sections";
import { endpointView } from "@/app/inference";
import { useSystemStatus } from "@/app/useSystemStatus";
import { AnswerChip } from "@/components/AnswerChip";
import { ErrorState, LoadingState } from "@/components/states";
import { StatusPill } from "@/components/StatusPill";
import { Button } from "@/components/ui/button";
import { describeError } from "@/lib/api/messages";
import type { EndpointStatus, FeedEvent, SystemStatus } from "@/lib/api/types";
import type { Loadable } from "@/lib/api/useApi";
import { formatWhen } from "@/lib/format";
import { formatTimecode } from "@/lib/time";

import { noReadingText, stateView, traceLink } from "../events/feed";
import { capacityLine, formatCount, isFresh, isWatching, type StreamNow } from "./overview";
import { useOverview, type OverviewData } from "./useOverview";

function Panel({ id, title, aside, children }: { id: string; title: string; aside?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section aria-labelledby={id} className="flex min-w-0 flex-col gap-4 rounded-lg border border-border bg-surface-1 p-6">
      <div className="flex items-baseline justify-between gap-3">
        <h2 id={id} className="text-base font-semibold text-text">
          {title}
        </h2>
        {aside}
      </div>
      {children}
    </section>
  );
}

function Counter({ label, value, note, noteTitle, testId }: { label: string; value: string; note?: string | undefined; noteTitle?: string; testId: string }) {
  return (
    <div className="flex min-w-0 flex-col gap-1 rounded-lg border border-border bg-surface-1 p-4" data-testid={testId}>
      <dt className="text-xs font-medium tracking-wide text-muted uppercase">{label}</dt>
      <dd className="font-mono text-2xl font-semibold text-text tabular-nums">{value}</dd>
      {note ? <dd className="truncate text-xs text-muted" title={noteTitle ?? note} tabIndex={noteTitle ? 0 : undefined}>{note}</dd> : null}
    </div>
  );
}

const ENDPOINT_ORDER: EndpointStatus["name"][] = ["fast", "deep", "perception", "embed"];
const ENDPOINT_ROLE: Record<EndpointStatus["name"], string> = {
  fast: "Decisions",
  deep: "Questions, notes",
  perception: "Heatmaps",
  embed: "Memory search",
};

function EndpointList({ status }: { status: Loadable<SystemStatus> }) {
  if (status.state === "loading") return <LoadingState label="Checking the endpoints" className="py-4" />;
  const error = status.state === "error" ? status.error : status.refreshError;
  if (error || status.state === "error") {
    return (
      <p role="alert" className="text-sm text-alert-fg">
        {describeError(error).title}
      </p>
    );
  }
  const endpoints = [...status.data.endpoints].sort((a, b) => ENDPOINT_ORDER.indexOf(a.name) - ENDPOINT_ORDER.indexOf(b.name));
  return (
    <ul className="flex flex-col gap-3" data-testid="overview-endpoints">
      {endpoints.map((endpoint) => {
        const view = endpointView(endpoint);
        return (
          <li key={endpoint.name} className="flex items-center justify-between gap-3">
            <span className="flex min-w-0 flex-col">
              <span className="font-mono text-sm text-text">{endpoint.name}</span>
              <span className="truncate text-xs text-muted">{ENDPOINT_ROLE[endpoint.name]}</span>
            </span>
            <StatusPill tone={view.tone}>{view.label}</StatusPill>
          </li>
        );
      })}
    </ul>
  );
}

function RunningStreams({ now }: { now: StreamNow[] }) {
  const running = now.filter((s) => s.status && isWatching(s.status.state));
  if (!running.length) {
    return (
      <p className="text-sm text-muted" data-testid="nothing-running">
        Nothing is being watched right now. Start one from the <Link className="text-text underline underline-offset-2" to="/library">Library</Link> or run a{" "}
        <Link className="text-text underline underline-offset-2" to="/templates">template</Link>.
      </p>
    );
  }
  return (
    <ul className="flex flex-col divide-y divide-border" aria-label="Streams being watched">
      {running.map((s) => (
        <li key={s.id} className="flex items-center gap-3 py-2 first:pt-0 last:pb-0" data-testid="running-stream">
          <span className="min-w-0 flex-1 truncate text-sm font-medium text-text" title={s.name}>
            {s.name}
          </span>
          <span className="shrink-0 font-mono text-xs text-muted tabular-nums">{s.status?.effective_hz.toFixed(1)} beats/s</span>
          <StatusPill tone={s.status?.state === "degraded" ? "warn" : "ok"}>{s.status?.state === "degraded" ? "Degraded" : s.status?.state === "starting" ? "Starting" : "Running"}</StatusPill>
          <Button asChild size="sm" variant="secondary">
            <Link to={`/live/${encodeURIComponent(s.id)}`}>
              Watch<span className="sr-only"> {s.name}</span>
            </Link>
          </Button>
        </li>
      ))}
    </ul>
  );
}

function RecentEvents({ events }: { events: FeedEvent[] }) {
  if (!events.length) {
    return (
      <p className="text-sm text-muted" data-testid="no-recent-events">
        No events yet. One lands here when an answer changes, for example from no to yes.
      </p>
    );
  }
  return (
    <ul className="flex flex-col divide-y divide-border" aria-label="Recent events">
      {events.map((event) => {
        const view = stateView(event);
        const question = event.question ?? "A deleted ask";
        const stream = event.stream_name ?? "A deleted stream";
        return (
          <li key={event.id} data-testid="recent-event">
            <Link
              to={traceLink(event)}
              className="flex items-center gap-3 rounded-md py-2 hover:bg-surface-2/60"
              title="Open the decision ribbon of this run at this moment"
            >
              <AnswerChip size="sm" answer={view.tone} value={view.text} className="shrink-0" />
              <span className="flex min-w-0 flex-1 flex-col">
                <span className="truncate text-sm text-text" title={question}>
                  {question}
                </span>
                <span className="truncate text-xs text-muted">
                  {stream} · <span className="font-mono tabular-nums">{formatWhen(event.at)}</span> · <span className="font-mono tabular-nums">media {formatTimecode(event.start_ms)}</span>
                  {noReadingText(event) ? <span data-testid="no-reading-note"> · {noReadingText(event)}</span> : null}
                </span>
              </span>
              <ArrowRight aria-hidden="true" className="size-4 shrink-0 text-muted" />
            </Link>
          </li>
        );
      })}
    </ul>
  );
}

/** Three steps for a fresh install; step 1 shows the endpoints' state at a glance. */
export function Onboarding({ status }: { status: Loadable<SystemStatus> }) {
  const fast = status.state === "ready" ? status.data.endpoints.find((e) => e.name === "fast") : undefined;
  const fastView = fast ? endpointView(fast) : null;
  const steps = [
    {
      icon: Activity,
      title: "Check the inference endpoints",
      body: "Open-Span-03 answers with models on your own hardware. The fast endpoint must be ready before anything can be watched.",
      note: fastView ? (
        <StatusPill tone={fastView.tone}>Fast endpoint: {fastView.label}</StatusPill>
      ) : null,
      to: "/system",
      action: "Open System",
    },
    {
      icon: LayoutTemplate,
      title: "Try a demo clip",
      body: "A short public clip with questions already written. One click to run it, no camera needed.",
      note: null,
      to: "/templates#demo-clips",
      action: "Open the demo clips",
    },
    {
      icon: Cctv,
      title: "Add a camera or upload a video",
      body: "Point it at an RTSP or HTTP camera (a camera template brings questions for the kind of view), or upload a file, then ask your own questions in plain English.",
      note: null,
      to: "/library",
      action: "Upload a video",
      secondary: { to: "/monitors", action: "Add a camera" },
    },
  ];
  return (
    <section aria-labelledby="onboarding-title" className="flex flex-col gap-4" data-testid="onboarding">
      <div className="flex flex-col gap-1">
        <h2 id="onboarding-title" className="text-lg font-semibold text-text">
          Welcome. Three steps to your first answer.
        </h2>
        <p className="text-sm text-muted">Nothing is being watched yet. Do them in order, or jump to the one you want.</p>
      </div>
      <ol className="grid grid-cols-1 gap-4 min-[900px]:grid-cols-3">
        {steps.map((step, i) => (
          <li key={step.title} className="flex min-w-0 flex-col gap-3 rounded-lg border border-border bg-surface-1 p-6" data-testid="onboarding-step">
            <div className="flex items-center gap-3">
              <span className="flex size-8 shrink-0 items-center justify-center rounded-full border border-border bg-surface-2 font-mono text-sm font-semibold text-text">
                {i + 1}
              </span>
              <step.icon aria-hidden="true" className="size-5 text-accent" />
            </div>
            <h3 className="text-base font-semibold text-text">{step.title}</h3>
            <p className="text-sm leading-6 text-muted">{step.body}</p>
            {step.note ? <div>{step.note}</div> : null}
            <div className="mt-auto flex flex-wrap gap-2 pt-2">
              <Button asChild variant={i === 1 ? "primary" : "secondary"}>
                <Link to={step.to}>
                  {i === 2 ? <Upload aria-hidden="true" /> : null}
                  {step.action}
                </Link>
              </Button>
              {step.secondary ? (
                <Button asChild variant="ghost">
                  <Link to={step.secondary.to}>{step.secondary.action}</Link>
                </Button>
              ) : null}
            </div>
          </li>
        ))}
      </ol>
    </section>
  );
}

function Counters({ data, status }: { data: OverviewData; status: Loadable<SystemStatus> }) {
  const { counters } = data;
  const capacity = capacityLine(status.state === "ready" ? status.data.capacity : null, counters.streams.watching + counters.monitors.watching);
  return (
    <div className="flex flex-col gap-2">
      <dl className="grid grid-cols-2 gap-4 min-[900px]:grid-cols-3 min-[1360px]:grid-cols-6" aria-label="Counters">
        <Counter testId="counter-frames" label="Frames watched" value={formatCount(counters.totals.frames)} />
        <Counter
          testId="counter-decisions"
          label="Decisions"
          value={formatCount(counters.totals.decisions)}
          note={counters.totals.carried ? `${formatCount(counters.totals.carried)} carried forward` : undefined}
          noteTitle="When a frame has not changed since the last one, the model is not asked again: the earlier answer is carried forward. These decisions cost no model time."
        />
        <Counter testId="counter-events" label="Events" value={formatCount(counters.totals.events)} />
        <Counter
          testId="counter-streams"
          label="Streams running"
          value={String(counters.streams.watching)}
          note={`of ${String(counters.streams.total)}`}
        />
        <Counter
          testId="counter-monitors"
          label="Monitors running"
          value={String(counters.monitors.watching)}
          note={`of ${String(counters.monitors.total)}`}
        />
        <Counter testId="counter-cost" label="Local cost" value="$0" note="models run on your hardware" />
      </dl>
      {counters.unread ? (
        <p className="text-xs text-muted" role="status" data-testid="unread-note">
          {counters.unread === 1 ? "One stream" : `${String(counters.unread)} streams`} could not be read this time; its numbers are missing or from earlier.
        </p>
      ) : null}
      {counters.retention ? (
        <p className="text-xs text-muted" data-testid="retention-totals-note">
          Frames, decisions and events are counted since each stream began, including history that retention has since removed.
        </p>
      ) : null}
      {capacity ? <p className="text-xs text-muted" data-testid="capacity-line">{capacity}</p> : null}
    </div>
  );
}

/** The landing page after sign-in: live counters, what is running, the newest events. */
export function OverviewPage() {
  const section = sectionFor("/");
  const overview = useOverview();
  const status = useSystemStatus();
  const data = overview.state === "ready" ? overview.data : null;
  const fresh = data ? isFresh(data.streams.length, data.monitors.length) : false;
  return (
    <Page>
      <PageHeader title={section.label} summary={section.summary} />
      <PageStatus of={overview} pausedText="Streams that are running keep their last answers; new ones wait until a model is back." />
      {overview.state === "loading" ? <LoadingState label="Loading the overview" /> : null}
      {overview.state === "error" ? (
        <ErrorState title={describeError(overview.error).title} onRetry={overview.reload}>
          {describeError(overview.error).detail}
        </ErrorState>
      ) : null}
      {data && fresh ? (
        <>
          <Onboarding status={status} />
          <Panel id="endpoints-title" title="Inference endpoints" aside={<Link className="text-sm text-muted underline underline-offset-2 hover:text-text" to="/system">Details</Link>}>
            <EndpointList status={status} />
          </Panel>
        </>
      ) : null}
      {data && !fresh ? (
        <>
          <Counters data={data} status={status} />
          <div className="grid grid-cols-1 gap-6 min-[1100px]:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
            <div className="flex min-w-0 flex-col gap-6">
              <Panel id="running-title" title="Running now">
                <RunningStreams now={data.now} />
              </Panel>
              <Panel
                id="recent-title"
                title="Recent events"
                aside={
                  <Link className="text-sm text-muted underline underline-offset-2 hover:text-text" to="/events">
                    All events
                  </Link>
                }
              >
                <RecentEvents events={data.recent.slice(0, 5)} />
              </Panel>
            </div>
            <Panel id="endpoints-title" title="Inference endpoints" aside={<Link className="text-sm text-muted underline underline-offset-2 hover:text-text" to="/system">Details</Link>}>
              <EndpointList status={status} />
            </Panel>
          </div>
        </>
      ) : null}
    </Page>
  );
}

