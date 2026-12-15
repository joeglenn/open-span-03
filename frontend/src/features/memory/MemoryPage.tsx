import { Brain, CircleStop, Hourglass, ImageOff, MessageSquareText, Search, SearchX, Sparkles } from "lucide-react";
import { useCallback, useId, useMemo, useState, type SyntheticEvent } from "react";
import { Link } from "react-router";

import { Page, PageHeader } from "@/app/PageHeader";
import { PageStatus } from "@/app/PageStatus";
import { sectionFor } from "@/app/sections";
import { OnboardingEmpty } from "@/components/OnboardingEmpty";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { api, ApiError } from "@/lib/api/client";
import { describeError } from "@/lib/api/messages";
import type { MemoryCitation, MemoryHit, MemorySearch } from "@/lib/api/types";
import { useApi } from "@/lib/api/useApi";
import { formatDateTime } from "@/lib/format";
import { formatTimecode } from "@/lib/time";
import { cn } from "@/lib/utils";

import { LEVELS, levelLabel, momentLink, splitCitations } from "./memory";
import { SearchNote } from "./SearchNote";
import { useMemoryAsk, type AskState } from "./useMemoryAsk";

type SearchState =
  | { phase: "idle" }
  | { phase: "loading"; q: string }
  | { phase: "ready"; data: MemorySearch }
  | { phase: "error"; error: ApiError };

function Keyframe({ url, alt, className }: { url: string | null; alt: string; className?: string }) {
  const [failed, setFailed] = useState(false);
  return (
    <span className={cn("relative flex items-center justify-center overflow-hidden rounded-md bg-stage", className)}>
      {url && !failed ? (
        <img
          src={url}
          alt={alt}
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

function HitRow({ hit, streamName }: { hit: MemoryHit; streamName: string }) {
  const note = hit.note;
  return (
    <li className="flex gap-4 py-3" data-testid="memory-hit">
      <Link to={momentLink(note)} className="shrink-0 rounded-md" aria-label={`Open ${streamName} at this moment`}>
        <Keyframe url={note.keyframe_url} alt="" className="h-[63px] w-28 border border-border" />
      </Link>
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <p className="text-sm text-text">{note.text}</p>
        <p className="flex flex-wrap items-center gap-x-2 text-xs text-muted">
          <span className="max-w-48 truncate" title={streamName}>
            {streamName}
          </span>
          <span aria-hidden="true">·</span>
          <span className="font-mono tabular-nums">{formatDateTime(note.wall_start)}</span>
          <span aria-hidden="true">·</span>
          <span>{levelLabel(note.level)}</span>
          {hit.evidence ? null : (
            <>
              <span aria-hidden="true">·</span>
              <span title="Ranked, but too far from the question to count as evidence for an answer">weak match</span>
            </>
          )}
        </p>
      </div>
      <Button asChild size="sm" variant="ghost" className="shrink-0 self-center">
        <Link to={momentLink(note)}>
          {note.run_id ? `Open at ${formatTimecode(note.start_ms, false)}` : "Open stream"}
        </Link>
      </Button>
    </li>
  );
}

function Results({ data, names }: { data: MemorySearch; names: Map<string, string> }) {
  const frames = data.items.filter((h) => h.note.keyframe_url);
  if (!data.items.length) {
    return (
      <EmptyState icon={SearchX} title="Nothing remembered matches">
        No note or keyframe matches “{data.query}”. Try other words, or a wider set of streams. Notes are written while a
        stream is watched, about once a minute when something changes.
      </EmptyState>
    );
  }
  return (
    <div className="flex flex-col gap-6">
      {frames.length ? (
        <section aria-labelledby="keyframes-heading" className="flex flex-col gap-3">
          <h3 id="keyframes-heading" className="text-sm font-semibold text-text">
            Keyframes
          </h3>
          <ul className="grid grid-cols-[repeat(auto-fill,minmax(160px,1fr))] gap-3" data-testid="keyframe-grid">
            {frames.map((h) => (
              <li key={h.note.id}>
                <Link
                  to={momentLink(h.note)}
                  className="group flex flex-col gap-1 rounded-md"
                  title={h.note.text}
                  aria-label={`${names.get(h.note.stream_id) ?? "A stream"}, ${formatDateTime(h.note.wall_start)}: ${h.note.text}`}
                >
                  <Keyframe url={h.note.keyframe_url} alt="" className="aspect-video w-full border border-border group-hover:border-border-strong" />
                  <span className="truncate font-mono text-xs text-muted tabular-nums">{formatDateTime(h.note.wall_start)}</span>
                </Link>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      <section aria-labelledby="notes-heading" className="flex flex-col gap-1">
        <h3 id="notes-heading" className="text-sm font-semibold text-text">
          Notes <span className="font-mono font-normal text-muted tabular-nums">{data.items.length}</span>
        </h3>
        <ol className="divide-y divide-border">
          {data.items.map((h) => (
            <HitRow key={h.note.id} hit={h} streamName={names.get(h.note.stream_id) ?? "A deleted stream"} />
          ))}
        </ol>
      </section>
    </div>
  );
}

function CitationList({ citations, names }: { citations: MemoryCitation[]; names: Map<string, string> }) {
  return (
    <ol className="flex flex-col gap-2" aria-label="Cited moments">
      {citations.map((c) => (
        <li key={c.n} id={`cite-${String(c.n)}`}>
          <Link
            to={momentLink(c)}
            className="flex gap-3 rounded-md border border-border p-2 hover:border-border-strong"
            data-testid="citation"
          >
            <Keyframe url={c.keyframe_url} alt="" className="h-[45px] w-20 shrink-0" />
            <span className="flex min-w-0 flex-col gap-0.5 text-xs">
              <span className="text-muted">
                <span className="font-mono">[{c.n}]</span> {names.get(c.stream_id) ?? "A stream"} ·{" "}
                <span className="tabular-nums">{formatDateTime(c.wall_start)}</span>
              </span>
              <span className="line-clamp-2 text-text">{c.text}</span>
            </span>
          </Link>
        </li>
      ))}
    </ol>
  );
}

function AnswerText({ state }: { state: AskState }) {
  const known = new Set(state.citations.map((c) => c.n));
  return (
    <p className="text-sm leading-6 whitespace-pre-wrap text-text" data-testid="memory-answer">
      {splitCitations(state.text).map((part, i) =>
        part.kind === "text" ? (
          <span key={i}>{part.text}</span>
        ) : known.has(part.n) ? (
          <a
            key={i}
            href={`#cite-${String(part.n)}`}
            className="mx-0.5 rounded-sm bg-accent-soft px-1 font-mono text-xs text-text no-underline hover:bg-accent/30"
            aria-label={`citation ${String(part.n)}`}
          >
            {part.n}
          </a>
        ) : (
          <span key={i} className="font-mono text-xs text-muted">
            [{part.n}]
          </span>
        ),
      )}
      {state.phase === "streaming" || state.phase === "waiting" ? (
        <span aria-hidden="true" className="ml-0.5 inline-block h-4 w-1.5 animate-pulse bg-muted align-middle motion-reduce:animate-none" />
      ) : null}
    </p>
  );
}

function AskPanel({ streamIds, names }: { streamIds: string[]; names: Map<string, string> }) {
  const id = useId();
  const { state, ask, stop, reset } = useMemoryAsk();
  const [question, setQuestion] = useState("");
  const [error, setError] = useState<string | null>(null);
  const busy = state.phase === "waiting" || state.phase === "streaming";

  const submit = (e: SyntheticEvent) => {
    e.preventDefault();
    const q = question.trim();
    if (!q) {
      setError("Type a question about what was seen.");
      return;
    }
    setError(null);
    void ask({ question: q, stream_ids: streamIds, levels: [] });
  };

  return (
    <section aria-labelledby={`${id}-title`} className="flex flex-col gap-4 rounded-lg border border-border bg-surface-1 p-4" data-testid="ask-panel">
      <div className="flex flex-col gap-1">
        <h2 id={`${id}-title`} className="flex items-center gap-2 text-base font-semibold text-text">
          <MessageSquareText aria-hidden="true" className="size-4 text-muted" /> Ask the past
        </h2>
        <p className="text-sm text-muted">An answer from the notes only, with the moments it rests on.</p>
      </div>
      <form className="flex flex-col gap-2" onSubmit={submit} noValidate>
        <label htmlFor={`${id}-q`} className="sr-only">
          Question about the past
        </label>
        <Input
          id={`${id}-q`}
          value={question}
          maxLength={500}
          placeholder="When did the red van leave?"
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? `${id}-err` : undefined}
          onChange={(e) => {
            setQuestion(e.target.value);
          }}
        />
        {error ? (
          <p id={`${id}-err`} role="alert" className="text-sm text-alert-fg">
            {error}
          </p>
        ) : null}
        <div className="flex gap-2">
          {busy ? (
            <Button variant="secondary" onClick={stop}>
              <CircleStop aria-hidden="true" /> Stop
            </Button>
          ) : (
            <Button type="submit" variant="secondary">
              <Sparkles aria-hidden="true" /> Ask
            </Button>
          )}
          {state.phase !== "idle" && !busy ? (
            <Button
              variant="ghost"
              onClick={() => {
                reset();
                setQuestion("");
              }}
            >
              Clear
            </Button>
          ) : null}
        </div>
      </form>

      <div aria-live="polite" aria-busy={busy} className="flex flex-col gap-3" data-phase={state.phase} data-testid="ask-result">
        {state.phase === "idle" ? (
          <p className="text-sm text-muted">
            For example: “Was anyone at the gate after dark?” or “When did the delivery arrive?”
          </p>
        ) : null}
        {state.phase === "waiting" ? <LoadingState label="Looking through memory" className="py-6" /> : null}
        {state.phase === "no_evidence" ? (
          <div className="flex flex-col gap-2 rounded-md border border-dashed border-border p-4 text-sm" data-testid="no-evidence">
            <p className="flex items-center gap-2 font-semibold text-text">
              <SearchX aria-hidden="true" className="size-4 text-muted" /> No evidence in memory
            </p>
            <p className="text-muted">
              Nothing Open-Span-03 noted answers “{state.question}”, so it does not guess. Try other words, or ask about a
              stream that was watched at that time.
            </p>
          </div>
        ) : null}
        {state.phase === "busy" ? (
          <div className="flex flex-col gap-2 rounded-md border border-dashed border-border p-4 text-sm" data-testid="ask-busy">
            <p className="flex items-center gap-2 font-semibold text-text">
              <Hourglass aria-hidden="true" className="size-4 text-muted" /> Busy answering other questions
            </p>
            <p className="text-muted">
              The deep model is answering other questions and checking the streams. Try again in
              {state.error?.retryAfterS ? ` about ${String(Math.ceil(state.error.retryAfterS))} s` : " a few seconds"}.
            </p>
            <div>
              <Button
                variant="secondary"
                size="sm"
                onClick={() => {
                  void ask({ question: state.question, stream_ids: streamIds, levels: [] });
                }}
              >
                Try again
              </Button>
            </div>
          </div>
        ) : null}
        {state.phase === "error" && state.error ? (
          <div role="alert" className="flex flex-col gap-1 text-sm">
            <p className="font-semibold text-alert-fg">{describeError(state.error).title}</p>
            {describeError(state.error).detail ? <p className="text-muted">{describeError(state.error).detail}</p> : null}
          </div>
        ) : null}
        {state.phase === "streaming" || state.phase === "done" ? (
          <>
            <p className="text-xs font-medium text-muted">{state.question}</p>
            <AnswerText state={state} />
            {state.mode === "extractive" ? (
              <p className="text-xs text-muted">No deep model is set up, so the answer quotes the notes it found.</p>
            ) : null}
            {state.phase === "done" ? <p className="sr-only">Answer complete.</p> : null}
          </>
        ) : null}
      </div>
      {state.citations.length ? <CitationList citations={state.citations} names={names} /> : null}
    </section>
  );
}

/** Search what was seen (notes and keyframes) and ask about the past. */
export function MemoryPage() {
  const section = sectionFor("/memory");
  const id = useId();
  const loadStreams = useCallback((signal: AbortSignal) => api.get("/api/v1/streams", { signal }), []);
  const streams = useApi(loadStreams);
  const names = useMemo(
    () => new Map((streams.state === "ready" ? streams.data : []).map((s) => [s.id, s.name])),
    [streams],
  );
  const [q, setQ] = useState("");
  const [streamId, setStreamId] = useState("");
  const [level, setLevel] = useState("");
  const [search, setSearch] = useState<SearchState>({ phase: "idle" });
  const [qError, setQError] = useState<string | null>(null);

  const run = async (e: SyntheticEvent) => {
    e.preventDefault();
    const query = q.trim();
    if (!query) {
      setQError("Type what to look for.");
      return;
    }
    setQError(null);
    setSearch({ phase: "loading", q: query });
    try {
      const data = await api.get("/api/v1/memory/search", {
        query: {
          q: query,
          limit: 30,
          ...(streamId ? { stream_id: [streamId] } : {}),
          ...(level ? { level: [Number(level)] } : {}),
        },
      });
      setSearch({ phase: "ready", data });
    } catch (err) {
      setSearch({ phase: "error", error: err instanceof ApiError ? err : new ApiError({ status: 0, code: "client.error", title: "Something went wrong" }) });
    }
  };

  return (
    <Page>
      <PageHeader title={section.label} summary={section.summary} />
      <PageStatus pausedText="Search and earlier notes still work; no new notes are written until the models are back." />
      <div className="grid grid-cols-1 items-start gap-6 lg:grid-cols-[minmax(0,1fr)_340px] xl:grid-cols-[minmax(0,1fr)_400px]">
        <section aria-labelledby={`${id}-search`} className="flex min-w-0 flex-col gap-6">
          <h2 id={`${id}-search`} className="sr-only">
            Search memory
          </h2>
          <form
            className="flex flex-wrap items-end gap-3"
            onSubmit={(e) => {
              void run(e);
            }}
            noValidate
            role="search"
          >
            <div className="flex min-w-64 flex-1 flex-col gap-2">
              <label htmlFor={`${id}-q`} className="text-sm font-medium text-text">
                Look for
              </label>
              <Input
                id={`${id}-q`}
                value={q}
                maxLength={500}
                placeholder="red van at the loading dock"
                aria-invalid={qError ? true : undefined}
                aria-describedby={qError ? `${id}-q-err` : undefined}
                onChange={(e) => {
                  setQ(e.target.value);
                }}
              />
            </div>
            <div className="flex w-48 flex-col gap-2">
              <label htmlFor={`${id}-stream`} className="text-sm font-medium text-text">
                Stream
              </label>
              <Select
                id={`${id}-stream`}
                value={streamId}
                onChange={(e) => {
                  setStreamId(e.target.value);
                }}
              >
                <option value="">All streams</option>
                {(streams.state === "ready" ? streams.data : []).map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}
                  </option>
                ))}
              </Select>
            </div>
            <div className="flex w-44 flex-col gap-2">
              <label htmlFor={`${id}-level`} className="text-sm font-medium text-text">
                Kind
              </label>
              <Select
                id={`${id}-level`}
                value={level}
                onChange={(e) => {
                  setLevel(e.target.value);
                }}
              >
                <option value="">Everything</option>
                {LEVELS.map((l) => (
                  <option key={l.value} value={l.value}>
                    {l.label}
                  </option>
                ))}
              </Select>
            </div>
            <Button type="submit" disabled={search.phase === "loading"}>
              <Search aria-hidden="true" /> Search
            </Button>
          </form>
          {qError ? (
            <p id={`${id}-q-err`} role="alert" className="-mt-3 text-sm text-alert-fg">
              {qError}
            </p>
          ) : null}

          <div aria-live="polite" className="sr-only">
            {search.phase === "ready" ? `${String(search.data.items.length)} results` : ""}
          </div>
          {search.phase === "idle" ? (
            <OnboardingEmpty icon={Brain} title="Search what was seen">
              {section.empty.body} Run a demo clip, then search what it saw.
            </OnboardingEmpty>
          ) : null}
          {search.phase === "loading" ? <LoadingState label="Searching memory" /> : null}
          {search.phase === "error" ? (
            <ErrorState
              title={describeError(search.error).title}
              onRetry={() => {
                setSearch({ phase: "idle" });
              }}
            >
              {describeError(search.error).detail}
            </ErrorState>
          ) : null}
          {search.phase === "ready" ? (
            <>
              <SearchNote data={search.data} />
              <Results data={search.data} names={names} />
            </>
          ) : null}
        </section>
        <AskPanel streamIds={streamId ? [streamId] : []} names={names} />
      </div>
    </Page>
  );
}
