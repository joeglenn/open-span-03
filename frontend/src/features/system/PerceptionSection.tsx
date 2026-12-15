import { Info, TriangleAlert } from "lucide-react";

import { StatusPill } from "@/components/StatusPill";
import { cn } from "@/lib/utils";
import type { SystemStatus } from "@/lib/api/types";

import {
  PERCEPTION_DOCS,
  WITHOUT_IT,
  ageText,
  capabilityText,
  detectorName,
  perceptionPanel,
  roleText,
  shortRevision,
  stateText,
  unloadText,
  type PerceptionModel,
  type PerceptionPanel,
} from "./perception";

function DocsLink({ children }: { children: string }) {
  return (
    <a href={PERCEPTION_DOCS} target="_blank" rel="noreferrer noopener" className="text-accent underline underline-offset-2">
      {children}
    </a>
  );
}

function Revision({ revision }: { revision: string | null | undefined }) {
  if (!revision) return <span className="text-muted">Not reported</span>;
  return (
    <>
      <code className="font-mono text-xs text-text" title={revision} aria-hidden="true">
        {revision.length > 12 ? shortRevision(revision) : revision}
      </code>
      <span className="sr-only">Revision {revision}</span>
    </>
  );
}

function ModelRows({ models, earlier }: { models: PerceptionModel[]; earlier: boolean }) {
  return (
    <div
      className={cn("overflow-x-auto rounded-lg border border-border bg-surface-1", earlier && "opacity-70")}
      role="region"
      aria-label="Perception models table"
      tabIndex={0}
    >
      <table className="w-full text-left text-sm" data-testid="perception-models">
        <thead className="border-b border-border text-xs tracking-wide text-muted uppercase">
          <tr>
            <th scope="col" className="px-4 py-3 font-medium">
              Model
            </th>
            <th scope="col" className="px-4 py-3 font-medium max-md:hidden">
              Revision
            </th>
            <th scope="col" className="px-4 py-3 font-medium">
              State
            </th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border">
          {models.map((m) => {
            const state = stateText(m);
            const where = [m.device, m.dtype].filter(Boolean).join(" · ");
            return (
              <tr key={m.id} data-testid={`perception-model-${m.id}`} data-state={m.state}>
                <th scope="row" className="px-4 py-3 align-top font-normal">
                  <span className="flex flex-wrap items-center gap-2">
                    <span className="font-medium text-text">{roleText(m)}</span>
                    {m.default ? (
                      <span className="rounded-full border border-border px-2 py-0.5 text-xs font-medium text-text">
                        Default detector
                      </span>
                    ) : null}
                  </span>
                  <span className="mt-1 block font-mono text-xs break-all text-text">
                    {m.name ?? <span className="font-sans text-muted">Name not reported</span>}
                  </span>
                  {m.id !== "tips" ? <span className="block text-xs text-muted">{detectorName(m.id)}</span> : null}
                  {where ? <span className="block text-xs text-muted">{where}</span> : null}
                  <span className="mt-1 block text-xs text-muted md:hidden">
                    Revision <Revision revision={m.revision} />
                  </span>
                </th>
                <td className="px-4 py-3 align-top max-md:hidden">
                  <Revision revision={m.revision} />
                </td>
                <td className="px-4 py-3 align-top">
                  <div className="flex flex-col items-start gap-1">
                    <StatusPill tone={state.tone}>{state.label}</StatusPill>
                    {state.note ? <span className="text-xs text-muted"><span className="sr-only">{" "}</span>{state.note}</span> : null}
                  </div>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function Details({ panel }: { panel: PerceptionPanel }) {
  const p = panel.data;
  if (!p) return null;
  const caps = p.capabilities ?? [];
  const missing = p.not_installed ?? [];
  const problems = p.problems ?? [];
  return (
    <>
      <ModelRows models={p.models ?? []} earlier={panel.earlier} />
      <dl
        className={cn(
          "grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1 rounded-lg border border-border bg-surface-1 p-4 text-sm",
          panel.earlier && "opacity-70",
        )}
        data-testid="perception-facts"
      >
        <dt className="text-muted">Service version</dt>
        <dd className="text-text">{p.version ?? <span className="text-muted">Not reported by the service</span>}</dd>
        {p.runtime ? (
          <>
            <dt className="text-muted">Runs on</dt>
            <dd className="text-text">{p.runtime}</dd>
          </>
        ) : null}
        {p.idle_unload_seconds !== null && p.idle_unload_seconds !== undefined ? (
          <>
            <dt className="text-muted">Memory</dt>
            <dd className="text-text">
              {unloadText(p.idle_unload_seconds)}
              {p.gpu_memory_mb !== null && p.gpu_memory_mb !== undefined
                ? `; ${String(Math.round(p.gpu_memory_mb))} MB of GPU memory in use`
                : ""}
            </dd>
          </>
        ) : null}
        <dt className="text-muted">Offers</dt>
        <dd className="text-text" data-testid="perception-offers">
          {caps.length ? caps.map(capabilityText).join(", ") : <span className="text-muted">Not reported by the service</span>}
          {missing.length ? <span className="block text-xs text-muted">Not installed: {missing.map(detectorName).join(", ")}</span> : null}
        </dd>
        <dt className="text-muted">Problems</dt>
        <dd className="text-text" data-testid="perception-problems">
          {problems.length ? (
            <ul className="flex flex-col gap-1">
              {problems.map((text) => (
                <li key={text} className="flex items-start gap-2">
                  <TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-unsure-fg" />
                  <span>
                    <span className="sr-only">Problem: </span>
                    {text}
                  </span>
                </li>
              ))}
            </ul>
          ) : (
            "None reported"
          )}
        </dd>
      </dl>
    </>
  );
}

function Message({ panel }: { panel: PerceptionPanel }) {
  switch (panel.kind) {
    case "waiting":
      return <p>Not checked yet. The first reading comes within a few seconds.</p>;
    case "partial":
      return (
        <p>
          The service answered, but sent no details about its models. That is how an older service answers, and also how
          it answers a key it does not accept: check the key in Settings, then Models.
        </p>
      );
    case "no-details":
      return <p>The service is not answering, and nothing has been read from it yet. Its address is under Settings, then Models.</p>;
    default:
      return null;
  }
}

/** What the optional perception service reports about itself, read by the page's own refresh. */
export function PerceptionSection({ status }: { status: SystemStatus }) {
  const panel = perceptionPanel(status);
  const p = panel.data;
  const age = p?.age_s;
  return (
    <section aria-labelledby="perception-heading" className="flex flex-col gap-3" data-testid="perception-panel" data-kind={panel.kind}>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 id="perception-heading" className="text-base font-semibold text-text">
          Perception
        </h2>
        {panel.kind !== "not-set-up" && age !== null && age !== undefined ? (
          <p className="text-sm text-muted" data-testid="perception-age">
            Last read {ageText(age)}, as of the page&apos;s last refresh
          </p>
        ) : null}
      </div>
      {panel.kind === "not-set-up" ? (
        <div className="flex flex-col gap-2 rounded-lg border border-border bg-surface-1 p-4 text-sm" data-testid="perception-not-set-up">
          <p className="flex items-center gap-2 font-medium text-text">
            <Info aria-hidden="true" className="size-4 text-muted" />
            Not set up
          </p>
          <p className="text-muted">
            Perception is optional. {WITHOUT_IT} <DocsLink>How to set it up</DocsLink>
          </p>
        </div>
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-3 rounded-lg border border-border bg-surface-1 p-4">
            <StatusPill tone={panel.tone}>
              <span data-testid="perception-state">{panel.label}</span>
            </StatusPill>
            <div className="min-w-0 text-sm text-muted">
              <Message panel={panel} />
              {panel.kind === "details" && panel.earlier ? (
                <p data-testid="perception-earlier">
                  {panel.down
                    ? "The service is not answering. These details are from the last reading."
                    : "The latest check got no details. These are from the last reading."}
                </p>
              ) : null}
              {panel.kind === "details" && !panel.earlier ? (
                <p>
                  {p?.status === "failed"
                    ? "The service reports that it failed."
                    : "The service answered its last check."}
                </p>
              ) : null}
            </div>
          </div>
          {panel.kind === "details" ? <Details panel={panel} /> : null}
          <p className="text-xs text-muted">
            {WITHOUT_IT} <DocsLink>About the perception service</DocsLink>
          </p>
        </>
      )}
    </section>
  );
}
