import { ChevronDown, Globe, Search } from "lucide-react";
import { useCallback, useMemo, useState } from "react";

import { Page, PageHeader } from "@/app/PageHeader";
import { PageStatus } from "@/app/PageStatus";
import { WEBCAMS_SECTION } from "@/app/sections";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api/client";
import { describeError } from "@/lib/api/messages";
import { useApi } from "@/lib/api/useApi";
import { cn } from "@/lib/utils";

import { PlacesTabs } from "./PlacesTabs";
import type { Webcam, WebcamProblem } from "./types";
import { useNow } from "./useNow";
import { WatchCamDialog } from "./WatchCamDialog";
import { WebcamCard } from "./WebcamCard";
import { categoriesOf, categoryLabel, filterCams, groupByCategory, NO_FILTERS, TERMS, type Filters, type TermsStatus } from "./webcams";

function Chip({ active, onClick, children }: { active: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={onClick}
      className={cn(
        "inline-flex min-h-8 items-center gap-1.5 rounded-full border px-3 text-xs font-medium transition-colors",
        active ? "border-accent bg-accent/15 text-text" : "border-border text-muted hover:border-border-strong hover:text-text",
      )}
    >
      {children}
    </button>
  );
}

/** What is wrong in this install's own cam lists (`GET /webcams/problems`): a collapsible notice. */
export function ProblemsNotice({ problems }: { problems: readonly WebcamProblem[] }) {
  if (!problems.length) return null;
  return (
    <details className="rounded-lg border border-unsure/60 bg-surface-1 px-4 py-3 text-sm" data-testid="webcam-problems">
      <summary className="flex cursor-pointer list-none items-center gap-2 font-medium text-text select-none">
        <ChevronDown aria-hidden="true" className="size-4" />
        {problems.length} {problems.length === 1 ? "problem" : "problems"} in this install&apos;s own cam lists
      </summary>
      <p className="mt-2 text-xs text-muted">
        A bad entry is left out; the other entries and the shipped list load as usual. The lists are in the data directory&apos;s webcams.d folder.
      </p>
      <ul className="mt-2 flex flex-col gap-2">
        {problems.map((p, i) => (
          <li key={`${p.file}-${String(p.entry)}-${String(i)}`} className="text-xs text-text">
            <span className="font-mono">{p.file}</span>
            {p.entry === null || p.entry === undefined ? " (the whole file)" : ` (entry ${String(p.entry + 1)}${p.id ? `, ${p.id}` : ""})`}: <span className="text-muted">{p.error}</span>
          </li>
        ))}
      </ul>
    </details>
  );
}

/** The public cams gallery: `GET /webcams`, filtered by kind, terms and a search; Watch this adds one. */
export function WebcamsPage({ nowMs }: { nowMs?: number } = {}) {
  const section = WEBCAMS_SECTION;
  const load = useCallback((signal: AbortSignal) => api.get("/api/v1/webcams", { signal }), []);
  const cams = useApi(load);
  const loadProblems = useCallback((signal: AbortSignal) => api.get("/api/v1/webcams/problems", { signal }), []);
  const problems = useApi(loadProblems);
  const loadStreams = useCallback((signal: AbortSignal) => api.get("/api/v1/streams", { signal }), []);
  const streams = useApi(loadStreams);
  const clock = useNow();
  const now = nowMs ?? clock;
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const [watching, setWatching] = useState<Webcam | null>(null);

  const list = useMemo<Webcam[]>(() => (cams.state === "ready" ? cams.data : []), [cams]);
  const categories = useMemo(() => categoriesOf(list), [list]);
  const shown = useMemo(() => filterCams(list, filters), [list, filters]);
  const groups = useMemo(() => groupByCategory(shown), [shown]);
  const termsPresent = useMemo(() => (["permits", "unclear", "restricts"] as TermsStatus[]).filter((t) => list.some((c) => c.terms_status === t)), [list]);
  const filtered = filters.query !== "" || filters.category !== null || filters.terms !== null;

  return (
    <Page>
      <PageHeader title={section.label} summary={section.summary} />
      <PlacesTabs />
      <PageStatus of={cams} pausedText="You can still add a cam; its questions are answered once a model is back." />
      <p className="max-w-3xl text-sm text-muted">
        These are other people&apos;s cameras. Each owner&apos;s terms apply; check them before you use a feed. The list gives you no right to use a feed; each cam shows
        what its owner&apos;s terms say.
      </p>
      {problems.state === "ready" ? <ProblemsNotice problems={problems.data} /> : null}
      {cams.state === "loading" ? <LoadingState label="Loading the public cams" /> : null}
      {cams.state === "error" ? (
        <ErrorState title={describeError(cams.error).title} onRetry={cams.reload}>
          {describeError(cams.error).detail}
        </ErrorState>
      ) : null}
      {cams.state === "ready" && list.length === 0 ? (
        <EmptyState icon={Globe} title={section.empty.title}>
          {section.empty.body}
        </EmptyState>
      ) : null}
      {list.length > 0 ? (
        <>
          <div className="flex flex-col gap-3" role="search" aria-label="Find a public cam">
            <div className="relative max-w-md">
              <Search aria-hidden="true" className="pointer-events-none absolute top-3 left-3 size-4 text-muted" />
              <Input
                type="search"
                aria-label="Search the cams"
                placeholder="Search by place, what it shows or a question"
                className="pl-9"
                value={filters.query}
                onChange={(e) => {
                  setFilters((f) => ({ ...f, query: e.target.value }));
                }}
              />
            </div>
            <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Kind of cam">
              <Chip active={filters.category === null} onClick={() => { setFilters((f) => ({ ...f, category: null })); }}>
                All kinds <span className="font-mono tabular-nums">{list.length}</span>
              </Chip>
              {categories.map((c) => (
                <Chip key={c.category} active={filters.category === c.category} onClick={() => { setFilters((f) => ({ ...f, category: f.category === c.category ? null : c.category })); }}>
                  {categoryLabel(c.category)} <span className="font-mono tabular-nums">{c.count}</span>
                </Chip>
              ))}
            </div>
            <div className="flex flex-wrap items-center gap-2" role="group" aria-label="What the owner's terms say">
              <Chip active={filters.terms === null} onClick={() => { setFilters((f) => ({ ...f, terms: null })); }}>
                Any terms
              </Chip>
              {termsPresent.map((t) => (
                <Chip key={t} active={filters.terms === t} onClick={() => { setFilters((f) => ({ ...f, terms: f.terms === t ? null : t })); }}>
                  {TERMS[t].label}
                </Chip>
              ))}
            </div>
            <p className="text-xs text-muted" role="status" data-testid="cam-count">
              {shown.length} of {list.length} cams{filtered ? " match" : ""}
            </p>
          </div>
          {shown.length === 0 ? (
            <EmptyState
              icon={Search}
              title="No cam matches"
              action={
                <button type="button" className="text-sm font-medium text-text underline underline-offset-2" onClick={() => { setFilters(NO_FILTERS); }}>
                  Clear the filters
                </button>
              }
            >
              Try fewer words, or another kind of cam.
            </EmptyState>
          ) : (
            groups.map((g) => (
              <section key={g.category} aria-labelledby={`cams-${g.category}`} className="flex flex-col gap-4" data-testid="cam-group">
                <h2 id={`cams-${g.category}`} className="text-base font-semibold text-text">
                  {categoryLabel(g.category)} <span className="font-mono text-sm font-normal text-muted tabular-nums">{g.cams.length}</span>
                </h2>
                <ul className="grid grid-cols-1 gap-4 min-[820px]:grid-cols-2 min-[1280px]:grid-cols-3">
                  {g.cams.map((cam) => (
                    <li key={cam.id} className="flex min-w-0 flex-col [&>*]:flex-1">
                      <WebcamCard cam={cam} now={now} onWatch={() => { setWatching(cam); }} />
                    </li>
                  ))}
                </ul>
              </section>
            ))
          )}
        </>
      ) : null}
      {watching ? (
        <WatchCamDialog
          key={watching.id}
          cam={watching}
          takenNames={streams.state === "ready" ? streams.data.map((s) => s.name) : []}
          onClose={() => {
            setWatching(null);
            streams.reload();
          }}
        />
      ) : null}
    </Page>
  );
}
