import { BellRing, TriangleAlert } from "lucide-react";
import { useState } from "react";

import { AnswerChip } from "@/components/AnswerChip";
import { formatTimecode } from "@/lib/time";
import { cn } from "@/lib/utils";

import { answerView } from "./answers";
import { EVENT_ROW_PX, EVENT_VIEW_PX, eventSentence, keyForState, visibleRows } from "./events";
import type { Ask, BeatEvent } from "./api/types";

/**
 * Events, newest first; each jumps the player to its moment. Virtualised: a 24/7 run can
 * hold thousands of events, and only the rows in view are in the DOM. Its height is
 * fixed, so it never pushes anything below it. A polite live region announces the newest.
 */
export function EventList({
  events,
  asks,
  onSeek,
  className,
}: {
  events: BeatEvent[];
  asks: Ask[];
  onSeek: (tMs: number) => void;
  className?: string;
}) {
  const [scrollTop, setScrollTop] = useState(0);
  const byId = new Map(asks.map((a) => [a.id, a]));
  const total = events.length;
  const latest = events[total - 1];
  const [first, last] = visibleRows(total, scrollTop);
  const rows: { event: BeatEvent; index: number }[] = [];
  for (let i = first; i < last; i++) {
    const event = events[total - 1 - i];
    if (event) rows.push({ event, index: i });
  }
  return (
    <section aria-labelledby="events-heading" className={cn("flex min-h-0 flex-col gap-3", className)}>
      <div className="flex items-baseline justify-between">
        <h2 id="events-heading" className="text-base font-semibold text-text">
          Events
        </h2>
        <span className="font-mono text-xs text-muted tabular-nums" data-testid="event-count">
          {total.toLocaleString("en-US")}
        </span>
      </div>
      <p className="sr-only" aria-live="polite" aria-atomic="true" data-testid="event-announcer">
        {latest ? eventSentence(latest, byId.get(latest.ask_id ?? "")) : ""}
      </p>
      {total === 0 ? (
        <p className="rounded-lg border border-dashed border-border px-4 py-6 text-center text-sm text-muted">
          When an answer changes state, the moment is listed here.
        </p>
      ) : (
        <div
          className="overflow-y-auto rounded-lg border border-border bg-surface-1"
          style={{ height: Math.min(total * EVENT_ROW_PX, EVENT_VIEW_PX) + 2 }}
          onScroll={(e) => {
            setScrollTop(e.currentTarget.scrollTop);
          }}
          data-testid="event-scroller"
        >
          <ol className="relative" style={{ height: total * EVENT_ROW_PX }} aria-label="Events, newest first">
            {rows.map(({ event, index }) => {
              const ask = byId.get(event.ask_id ?? "");
              const v = answerView(ask?.spec ?? null, keyForState(event.to));
              const Icon = event.kind === "alert" ? TriangleAlert : BellRing;
              const checking = event.pending === true;
              const rejected = !checking && event.confirmed === false;
              return (
                <li
                  key={event.id}
                  aria-posinset={index + 1}
                  aria-setsize={total}
                  className="absolute inset-x-0 border-b border-border"
                  style={{ top: index * EVENT_ROW_PX, height: EVENT_ROW_PX }}
                >
                  <button
                    type="button"
                    className={cn(
                      "flex h-full w-full items-center gap-3 px-3 text-left text-sm hover:bg-surface-2",
                      (checking || rejected) && "opacity-70",
                    )}
                    data-pending={checking || undefined}
                    data-rejected={rejected || undefined}
                    title={eventSentence(event, ask)}
                    onClick={() => {
                      onSeek(event.t_ms);
                    }}
                  >
                    <Icon aria-hidden="true" className={cn("size-4 shrink-0", event.kind === "alert" ? "text-alert-fg" : "text-muted")} />
                    <span className="w-16 shrink-0 font-mono text-xs text-muted tabular-nums">{formatTimecode(event.t_ms)}</span>
                    <span className={cn("min-w-0 flex-1 truncate text-text", rejected && "line-through decoration-muted")} title={ask?.question}>
                      {ask?.question ?? "Deleted ask"}
                    </span>
                    {checking ? (
                      <span className="shrink-0 text-xs text-muted italic" title="The deep model is checking this change">
                        checking
                      </span>
                    ) : rejected ? (
                      <span className="shrink-0 text-xs text-muted" title="The deep model did not confirm this change">
                        taken back
                      </span>
                    ) : null}
                    <span className="sr-only">{event.kind === "alert" ? " raised an alert, now " : " changed, now "}</span>
                    <AnswerChip size="sm" answer={event.kind === "alert" ? "alert" : v.tone} value={v.text} />
                  </button>
                </li>
              );
            })}
          </ol>
        </div>
      )}
    </section>
  );
}
