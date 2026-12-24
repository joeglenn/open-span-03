import { ErrorState, LoadingState } from "@/components/states";
import { StatusPill } from "@/components/StatusPill";
import { describeError } from "@/lib/api/messages";
import type { EndpointStatus, SystemStatus } from "@/lib/api/types";

import { DiskSection, MemoryVectorsLine } from "@/features/system/DiskSection";
import { PerceptionSection } from "@/features/system/PerceptionSection";
import { diskNeedsAttention } from "@/features/system/storage";
import { StorageUseSection } from "@/features/storage/StorageUseSection";
import { highDetailView } from "@/features/detail/highDetail";
import { limitedText, limitedTodo, sharedNote } from "@/features/watch/limited";
import { endpointView } from "./inference";
import { Page, PageHeader } from "./PageHeader";
import { RefreshNotice } from "./PageStatus";
import { sectionFor } from "./sections";
import { useSystemStatus } from "./useSystemStatus";

const ROLE: Record<EndpointStatus["name"], string> = {
  fast: "Decisions, several times a second",
  deep: "Compiling questions, notes",
  perception: "Heatmaps, boxes and image embeddings",
  embed: "Note embeddings for memory search",
};

const BREAKER: Record<NonNullable<EndpointStatus["breaker"]>, string> = {
  closed: "Closed (normal)",
  half_open: "Half open (trying)",
  open: "Open (refusing calls)",
};

const CAPACITY_NAME: Record<string, string> = {
  fast: "Standard detail (fast)",
  fast_hd: "High detail (fast_hd)",
};

/** The optional High detail server: its own row, never part of the header's inference pill. */
export function HighDetailRow({ status }: { status: SystemStatus }) {
  const view = highDetailView(status.high_detail);
  const hd = status.high_detail;
  return (
    <section aria-labelledby="hd-heading" className="flex flex-col gap-3" data-testid="high-detail-server">
      <h2 id="hd-heading" className="text-base font-semibold text-text">
        High detail server (optional)
      </h2>
      <div className="grid grid-cols-1 items-start gap-x-6 gap-y-2 rounded-lg border border-border bg-surface-1 p-4 md:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)_minmax(0,1fr)]">
        <div className="flex flex-col gap-1">
          <p className="font-mono text-sm font-medium text-text">fast_hd</p>
          <p className="text-xs text-muted">Streams set to High detail: small and distant things, text on screen</p>
        </div>
        <div className="flex flex-col items-start gap-1">
          <StatusPill tone={view.tone}>
            <span data-testid="high-detail-state">{view.label}</span>
          </StatusPill>
          {view.note ? <p className="text-xs text-muted">{view.note}</p> : null}
          {hd?.detail ? <p className="text-xs text-muted">{hd.detail}</p> : null}
        </div>
        <p className="font-mono text-xs text-text">
          {hd?.model ?? <span className="text-muted">no model reported</span>}
          {hd?.image_tokens ? ` · ${String(hd.image_tokens)} image tokens` : ""}
        </p>
      </div>
    </section>
  );
}

/** Why each running stream's rate is what it is. Only the models are an overload. */
function StreamLimits({ status }: { status: SystemStatus }) {
  const limited = (status.capacity?.streams ?? []).filter((s) => limitedText(s.limited_by) !== null);
  const overloaded = status.capacity?.overloaded === true;
  const running = (status.capacity?.streams ?? []).filter((s) => s.state === "running").length;
  // The server writes this sentence from its own counters (the deep model's busy share and its calls a minute).
  const background = status.capacity?.background?.note ?? null;
  if (!limited.length && !overloaded) return null;
  return (
    <div className="flex flex-col gap-1 text-xs text-muted" data-testid="stream-limits">
      {overloaded ? (
        <p className="font-medium text-unsure-fg" data-testid="overloaded">
          The models cannot keep up with at least one running stream. {limitedTodo("model")}
        </p>
      ) : null}
      {background ? (
        <p data-testid="background-load">{background}</p>
      ) : null}
      <ul className="flex flex-col gap-0.5">
        {limited.map((s) => (
          <li key={s.stream_id} data-limited-by={s.limited_by}>
            <span className="font-medium text-text">{s.name ?? "A stream"}:</span> {limitedText(s.limited_by)}
            {s.limited_by === "model" ? ` ${sharedNote(running) ?? ""}` : ` ${limitedTodo(s.limited_by) ?? ""}`}
          </li>
        ))}
      </ul>
    </div>
  );
}

function CapacityRows({ status }: { status: SystemStatus }) {
  const rows = status.capacity?.endpoints ?? [];
  if (!rows.length) return null;
  return (
    <section aria-labelledby="capacity-heading" className="flex flex-col gap-3" data-testid="capacity-rows">
      <h2 id="capacity-heading" className="text-base font-semibold text-text">
        Answers per second
      </h2>
      <div className="overflow-x-auto rounded-lg border border-border bg-surface-1" role="region" aria-label="Answers per second table" tabIndex={0}>
        <table className="w-full text-left text-sm">
          <thead className="border-b border-border text-xs tracking-wide text-muted uppercase">
            <tr>
              <th scope="col" className="px-4 py-3 font-medium">Server</th>
              <th scope="col" className="px-4 py-3 text-right font-medium">Asked</th>
              <th scope="col" className="px-4 py-3 text-right font-medium">Answered (measured)</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {rows.map((r) => (
              <tr key={r.name} data-testid={`capacity-${r.name}`}>
                <th scope="row" className="px-4 py-3 font-medium text-text">{CAPACITY_NAME[r.name] ?? r.name}</th>
                <td className="px-4 py-3 text-right font-mono text-xs tabular-nums text-text">{r.demand_hz === null ? "–" : r.demand_hz.toFixed(1)}</td>
                <td className="px-4 py-3 text-right font-mono text-xs tabular-nums text-text">{r.capacity_hz === null ? "none yet" : r.capacity_hz.toFixed(1)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-muted">Streams on the High detail server are counted in their own row; each has its own measured rate.</p>
      <StreamLimits status={status} />
    </section>
  );
}

export function SystemPage() {
  const section = sectionFor("/system");
  const status = useSystemStatus();
  return (
    <Page>
      <PageHeader title={section.label} summary={section.summary} />
      <RefreshNotice of={status} />
      {status.state === "loading" ? <LoadingState label="Loading system status" /> : null}
      {/* A disk that is low or full, or has a note, comes first: a warning before it is full must be seen. */}
      {status.state === "ready" && diskNeedsAttention(status.data) ? <DiskSection status={status.data} /> : null}
      {status.state === "error" ? (
        <ErrorState title={describeError(status.error).title} onRetry={status.reload}>
          {describeError(status.error).detail}
        </ErrorState>
      ) : null}
      {status.state === "ready" ? (
        <section aria-labelledby="endpoints-heading" className="flex flex-col gap-4">
          <div className="flex items-baseline justify-between">
            <h2 id="endpoints-heading" className="text-base font-semibold text-text">
              Inference endpoints
            </h2>
            <p className="text-sm text-muted">
              Version <span className="font-mono tabular-nums text-text">{status.data.version}</span>
            </p>
          </div>
          <div className="overflow-x-auto rounded-lg border border-border bg-surface-1" role="region" aria-label="Inference endpoints table" tabIndex={0}>
            <table className="w-full text-left text-sm">
              <thead className="border-b border-border text-xs tracking-wide text-muted uppercase">
                <tr>
                  <th scope="col" className="px-4 py-3 font-medium">
                    Endpoint
                  </th>
                  <th scope="col" className="px-4 py-3 font-medium max-md:hidden">
                    Used for
                  </th>
                  <th scope="col" className="px-4 py-3 font-medium">
                    State
                  </th>
                  <th scope="col" className="px-4 py-3 font-medium max-md:hidden">
                    Model
                  </th>
                  <th scope="col" className="px-4 py-3 text-right font-medium max-md:hidden">
                    Slots
                  </th>
                  <th scope="col" className="px-4 py-3 font-medium max-md:hidden">
                    Breaker
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {status.data.endpoints.map((endpoint) => {
                  const state = endpointView(endpoint);
                  return (
                    <tr key={endpoint.name}>
                      <th scope="row" className="px-4 py-3 align-top font-mono font-medium text-text md:align-middle">
                        {endpoint.name}
                        {/* On a phone the table is two columns: what each other column says goes under these two. */}
                        <span className="mt-1 block font-sans text-xs font-normal text-muted md:hidden">{ROLE[endpoint.name]}</span>
                      </th>
                      <td className="px-4 py-3 text-muted max-md:hidden">{ROLE[endpoint.name]}</td>
                      <td className="px-4 py-3">
                        <div className="flex flex-col items-start gap-1">
                          <StatusPill tone={state.tone}>{state.label}</StatusPill>
                          {endpoint.detail ? (
                            <span className="max-w-72 text-xs text-muted">{endpoint.detail}</span>
                          ) : null}
                          <div className="flex flex-col gap-0.5 text-xs text-muted md:hidden">
                            {endpoint.model ? <span className="font-mono break-all text-text">{endpoint.model}</span> : null}
                            {endpoint.slots !== null && endpoint.slots !== undefined ? <span>{endpoint.slots} slots</span> : null}
                            {endpoint.breaker ? <span>Breaker: {BREAKER[endpoint.breaker].toLowerCase()}</span> : null}
                          </div>
                        </div>
                      </td>
                      <td className="max-w-56 truncate px-4 py-3 font-mono text-xs text-text max-md:hidden" title={endpoint.model ?? undefined}>
                        {endpoint.model ?? <span className="text-muted">–</span>}
                      </td>
                      <td className="px-4 py-3 text-right font-mono text-xs text-text tabular-nums max-md:hidden">
                        {endpoint.slots ?? <span className="text-muted">–</span>}
                      </td>
                      <td className="px-4 py-3 text-xs text-muted max-md:hidden">
                        {endpoint.breaker ? BREAKER[endpoint.breaker] : "–"}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <p className="text-xs text-muted">
            Probed every few seconds. An open breaker refuses calls for a while after repeated failures, then lets one
            trial call through.
          </p>
        </section>
      ) : null}
      {status.state === "ready" ? <PerceptionSection status={status.data} /> : null}
      {status.state === "ready" ? <HighDetailRow status={status.data} /> : null}
      {status.state === "ready" ? <CapacityRows status={status.data} /> : null}
      {status.state === "ready" && !diskNeedsAttention(status.data) ? <DiskSection status={status.data} /> : null}
      {status.state === "ready" ? <StorageUseSection status={status.data} /> : null}
      {status.state === "ready" ? <MemoryVectorsLine status={status.data} /> : null}
    </Page>
  );
}
