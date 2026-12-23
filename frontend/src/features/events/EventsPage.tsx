import { BellRing, Check, ExternalLink, ImageOff, TriangleAlert } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router";

import { Page, PageHeader } from "@/app/PageHeader";
import { PageStatus } from "@/app/PageStatus";
import { sectionFor } from "@/app/sections";
import { AnswerChip } from "@/components/AnswerChip";
import { OnboardingEmpty } from "@/components/OnboardingEmpty";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/select";
import { api } from "@/lib/api/client";
import { describeError, problemLine } from "@/lib/api/messages";
import type { EventKind, FeedEvent } from "@/lib/api/types";
import { useApi } from "@/lib/api/useApi";
import { formatWhen } from "@/lib/format";
import { formatTimecode } from "@/lib/time";
import { cn } from "@/lib/utils";

import { FEED_ROW_PX, OVERSCAN, stateView, traceLink } from "./feed";
import { THUMB_PX, withMaxPx } from "@/lib/thumbnail";
import { useEventFeed, type FeedFilters } from "./useEventFeed";

function Thumbnail({ url, label }: { url: string | null; label: string }) {
  const [failed, setFailed] = useState(false);
  return (
    <span className="relative flex h-[54px] w-24 shrink-0 items-center justify-center overflow-hidden rounded-md border border-border bg-stage">
      {url && !failed ? (
        <img
          src={withMaxPx(url, THUMB_PX.eventRow) ?? url}
          alt={label}
          loading="lazy"
          className="size-full object-cover"
          onError={() => {
            setFailed(true);
          }}
        />
      ) : (
        <ImageOff aria-hidden="true" className="size-4 text-stage-muted" />
      )}
    </span>
  );
}

function EventRow({ event, onAck, busy }: { event: FeedEvent; onAck: () => void; busy: boolean }) {
  const view = stateView(event);
  const Icon = event.kind === "alert" ? TriangleAlert : BellRing;
  const question = event.question ?? "A deleted ask";
  const stream = event.stream_name ?? "A deleted stream";
  return (
    <div
      className={cn("flex h-full items-center gap-4 px-4", event.acknowledged ? "opacity-80" : "")}
      data-testid="event-row"
      data-acknowledged={event.acknowledged}
    >
      <Thumbnail url={event.frame_url} label={`Frame of ${stream} at ${formatTimecode(event.start_ms)}`} />
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <div className="flex min-w-0 items-center gap-2">
          <Icon aria-hidden="true" className={cn("size-4 shrink-0", event.kind === "alert" ? "text-alert-fg" : "text-muted")} />
          <span className="truncate text-sm font-medium text-text" title={question}>
            {question}
          </span>
        </div>
        <p className="flex min-w-0 items-center gap-2 text-xs text-muted">
          <span className="truncate" title={stream}>
            {stream}
          </span>
          <span aria-hidden="true">·</span>
          <span className="shrink-0 font-mono tabular-nums" title={event.at}>
            {formatWhen(event.at)}
          </span>
          <span aria-hidden="true">·</span>
          <span className="shrink-0 font-mono tabular-nums">media {formatTimecode(event.start_ms)}</span>
          {event.confirmed === false ? <span className="shrink-0">· the deep model disagreed</span> : null}
        </p>
      </div>
      {event.from_state !== null && event.kind !== "alert" ? (
        <span className="shrink-0 font-mono text-xs text-muted tabular-nums" data-testid="event-from">
          from {stateView({ kind: event.kind, to_state: event.from_state }).text}
        </span>
      ) : null}
      <span className="sr-only">{event.kind === "alert" ? "Alert, now" : "to"}</span>
      <AnswerChip size="sm" answer={view.tone} value={view.text} className="shrink-0" />
      <div className="flex shrink-0 items-center gap-2">
        <Button asChild size="sm" variant="secondary">
          <Link to={traceLink(event)} title="Open the decision ribbon of this run at this moment">
            <ExternalLink aria-hidden="true" />
            Decision trace
            <span className="sr-only"> of {question} at {formatTimecode(event.start_ms)}</span>
          </Link>
        </Button>
        {event.acknowledged ? (
          <span className="inline-flex h-8 w-32 items-center justify-center gap-1.5 text-xs text-muted">
            <Check aria-hidden="true" className="size-4" /> Acknowledged
          </span>
        ) : (
          <Button writes size="sm" variant="ghost" className="w-32" disabled={busy} onClick={onAck}>
            <Check aria-hidden="true" /> Acknowledge
            <span className="sr-only"> {question}</span>
          </Button>
        )}
      </div>
    </div>
  );
}

const KIND_OPTIONS: { value: "" | EventKind; label: string }[] = [
  { value: "", label: "All kinds" },
  { value: "alert", label: "Alerts" },
  { value: "state_change", label: "State changes" },
];
const ACK_OPTIONS = [
  { value: "", label: "All" },
  { value: "false", label: "Not acknowledged" },
  { value: "true", label: "Acknowledged" },
];

/** Every stream's events, newest first: filters, thumbnails, the decision trace, acknowledge. */
export function EventsPage() {
  const section = sectionFor("/events");
  const [search, setSearch] = useSearchParams();
  const kindParam = search.get("kind");
  const streamParam = search.get("stream");
  const filters: FeedFilters = {
    streamId: streamParam?.length ? streamParam : null,
    kind: kindParam === "alert" || kindParam === "state_change" ? kindParam : null,
    acknowledged: search.get("ack") === "true" ? true : search.get("ack") === "false" ? false : null,
  };
  const feed = useEventFeed(filters);
  const loadStreams = useCallback((signal: AbortSignal) => api.get("/api/v1/streams", { signal }), []);
  const streams = useApi(loadStreams);
  const [acking, setAcking] = useState<string | null>(null);
  const [ackError, setAckError] = useState<string | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const [viewPx, setViewPx] = useState(560);

  useEffect(() => {
    const el = scroller.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      setViewPx(el.clientHeight);
    });
    observer.observe(el);
    return () => {
      observer.disconnect();
    };
  }, [feed.status]);

  const setFilter = (key: string, value: string) => {
    const next = new URLSearchParams(search);
    if (value) next.set(key, value);
    else next.delete(key);
    setSearch(next, { replace: true });
    setScrollTop(0);
    if (scroller.current) scroller.current.scrollTop = 0;
  };

  const ack = async (event: FeedEvent) => {
    setAcking(event.id);
    setAckError(null);
    try {
      const saved = await api.post("/api/v1/events/{event_id}/ack", { path: { event_id: event.id } });
      feed.replace({ ...event, ...saved });
    } catch (err) {
      setAckError(problemLine(err));
    } finally {
      setAcking(null);
    }
  };

  const total = feed.items.length;
  const first = Math.max(0, Math.floor(scrollTop / FEED_ROW_PX) - OVERSCAN);
  const last = Math.min(total, Math.ceil((scrollTop + viewPx) / FEED_ROW_PX) + OVERSCAN);
  const filtered = filters.streamId !== null || filters.kind !== null || filters.acknowledged !== null;
  const unacked = feed.items.filter((e) => !e.acknowledged).length;

  // Near the bottom: the next page. One that failed waits for "Try again".
  useEffect(() => {
    if (feed.status === "ready" && !feed.error && feed.nextCursor && last >= total - OVERSCAN) feed.loadMore();
  }, [feed, last, total]);

  return (
    <Page>
      <PageHeader title={section.label} summary={section.summary} />
      <PageStatus pausedText="No new events arrive while the decision model is down; past events stay here." />
      <div className="flex flex-wrap items-end gap-4" role="group" aria-label="Filters">
        <label className="flex w-64 flex-col gap-2 text-sm font-medium text-text">
          Stream
          <Select
            value={filters.streamId ?? ""}
            onChange={(e) => {
              setFilter("stream", e.target.value);
            }}
          >
            <option value="">All streams</option>
            {(streams.state === "ready" ? streams.data : []).map((s) => (
              <option key={s.id} value={s.id}>
                {s.name}
              </option>
            ))}
          </Select>
        </label>
        <label className="flex w-48 flex-col gap-2 text-sm font-medium text-text">
          Kind
          <Select
            value={filters.kind ?? ""}
            onChange={(e) => {
              setFilter("kind", e.target.value);
            }}
          >
            {KIND_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </Select>
        </label>
        <label className="flex w-48 flex-col gap-2 text-sm font-medium text-text">
          Acknowledged
          <Select
            value={filters.acknowledged === null ? "" : String(filters.acknowledged)}
            onChange={(e) => {
              setFilter("ack", e.target.value);
            }}
          >
            {ACK_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </Select>
        </label>
        {feed.status === "ready" && total ? (
          <p className="ml-auto pb-2 font-mono text-xs text-muted tabular-nums" data-testid="feed-count">
            {total}
            {feed.nextCursor ? "+" : ""} shown · {unacked} not acknowledged
          </p>
        ) : null}
      </div>

      <p className="sr-only" aria-live="polite" aria-atomic="true" data-testid="feed-announcer">
        {feed.arrived ? `${String(feed.arrived)} new event${feed.arrived === 1 ? "" : "s"}` : ""}
      </p>
      {ackError ? (
        <p role="alert" className="text-sm text-alert-fg">
          {ackError}
        </p>
      ) : null}

      {feed.status === "loading" ? <LoadingState label="Loading events" /> : null}
      {feed.status === "error" && feed.error ? (
        <ErrorState title={describeError(feed.error).title} onRetry={feed.reload}>
          {describeError(feed.error).detail}
        </ErrorState>
      ) : null}
      {feed.status === "ready" && total === 0 && filtered ? (
        <EmptyState
          icon={BellRing}
          title="No events match these filters"
          action={
            <Button
              variant="secondary"
              onClick={() => {
                setSearch(new URLSearchParams(), { replace: true });
              }}
            >
              Clear the filters
            </Button>
          }
        >
          Try another stream or kind, or show acknowledged events too.
        </EmptyState>
      ) : null}
      {feed.status === "ready" && total === 0 && !filtered ? (
        <OnboardingEmpty icon={BellRing} title={section.empty.title}>
          {section.empty.body} Run a demo clip and its first events appear here as answers change.
        </OnboardingEmpty>
      ) : null}
      {feed.status === "ready" && total > 0 ? (
        <div
          ref={scroller}
          className="h-[max(360px,calc(100dvh-320px))] overflow-y-auto rounded-lg border border-border bg-surface-1"
          onScroll={(e) => {
            setScrollTop(e.currentTarget.scrollTop);
          }}
          data-testid="feed-scroller"
        >
          <ol className="relative" style={{ height: total * FEED_ROW_PX }} aria-label="Events, newest first">
            {feed.items.slice(first, last).map((event, k) => {
              const index = first + k;
              return (
                <li
                  key={event.id}
                  aria-posinset={index + 1}
                  aria-setsize={feed.nextCursor ? -1 : total}
                  className="absolute inset-x-0 border-b border-border"
                  style={{ top: index * FEED_ROW_PX, height: FEED_ROW_PX }}
                >
                  <EventRow
                    event={event}
                    busy={acking === event.id}
                    onAck={() => {
                      void ack(event);
                    }}
                  />
                </li>
              );
            })}
          </ol>
          {feed.loadingMore ? <LoadingState label="Loading older events" className="py-4" /> : null}
          {feed.error ? (
            <div role="alert" className="flex flex-wrap items-center justify-center gap-3 p-4 text-sm text-alert-fg">
              Older events did not load. {problemLine(feed.error)}
              <Button size="sm" variant="secondary" onClick={feed.loadMore}>
                Try again
              </Button>
            </div>
          ) : null}
        </div>
      ) : null}
    </Page>
  );
}
