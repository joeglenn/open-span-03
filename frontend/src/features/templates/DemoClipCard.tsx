import { Download, LoaderCircle, Play } from "lucide-react";
import { useEffect, useId, useState } from "react";
import { useNavigate } from "react-router";

import { ProblemAlert } from "@/components/ProblemAlert";
import { StatusPill } from "@/components/StatusPill";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api/client";
import { describeError } from "@/lib/api/messages";
import type { RunMode, Template, TemplateFetch } from "@/lib/api/types";
import { cn } from "@/lib/utils";

import { ClipSources } from "./ClipSources";
import {
  askLine,
  clipLength,
  clipState,
  describeFailedFetch,
  describeTemplateProblem,
  expectView,
  fetchActive,
  fetchFraction,
  FETCH_POLL_MS,
  formatBytes,
  type TemplateMessage,
} from "./demoClips";

const MODES: { value: RunMode; label: string; hint: string }[] = [
  { value: "batch", label: "Batch", hint: "as fast as the model answers" },
  { value: "live", label: "Live", hint: "in real time, like a camera" },
];

function FetchProgress({ fetch }: { fetch: TemplateFetch }) {
  const fraction = fetchFraction(fetch);
  const building = fetch.state === "building";
  const text = building
    ? "Preparing the clip…"
    : fetch.state === "queued"
      ? "Waiting for a download slot…"
      : fraction === null
        ? "Starting the download…"
        : `${formatBytes(fetch.bytes_done)} of ${formatBytes(fetch.bytes_total)}`;
  return (
    <div className="flex flex-col gap-2" data-testid="fetch-progress">
      <div className="flex items-center justify-between gap-3 text-xs text-muted">
        <span className="inline-flex items-center gap-2">
          <LoaderCircle aria-hidden="true" className="size-3.5 animate-spin motion-reduce:animate-none" />
          <span role="status">{text}</span>
        </span>
        {fraction !== null && !building ? <span className="font-mono tabular-nums">{Math.round(fraction * 100)}%</span> : null}
      </div>
      <div
        role="progressbar"
        aria-label="Download progress"
        aria-valuemin={0}
        aria-valuemax={100}
        {...(fraction !== null && !building ? { "aria-valuenow": Math.round(fraction * 100) } : {})}
        className="h-1.5 overflow-hidden rounded-full bg-surface-2"
      >
        <div
          className={cn("h-full rounded-full bg-accent transition-[width] duration-fast ease-out", building && "animate-pulse motion-reduce:animate-none")}
          style={{ width: building || fraction === null ? "100%" : `${String(Math.round(fraction * 100))}%` }}
        />
      </div>
    </div>
  );
}

function MessageBox({ message, onRetry }: { message: TemplateMessage; onRetry?: (() => void) | undefined }) {
  return (
    <ProblemAlert title={message.title}>
      {message.detail ? <p className="break-words">{message.detail}</p> : null}
      {message.command ? (
        <code className="mt-2 block rounded-md border border-border bg-surface-0 px-3 py-2 font-mono text-xs break-all text-text select-all" data-testid="record-command">
          {message.command}
        </code>
      ) : null}
      {message.retry && onRetry ? (
        <Button size="sm" variant="secondary" className="mt-3 self-start" onClick={onRetry}>
          Try again
        </Button>
      ) : null}
    </ProblemAlert>
  );
}

/** One template: what it asks, how well that is known to work, its clip, and Run. */
export function DemoClipCard({ template, onChanged }: { template: Template; onChanged: () => void }) {
  const navigate = useNavigate();
  const [local, setLocal] = useState<TemplateFetch | null>(null);
  const fetch = local ?? template.fetch;
  const [message, setMessage] = useState<TemplateMessage | null>(null);
  const [mode, setMode] = useState<RunMode>("batch");
  const [newCopy, setNewCopy] = useState(false);
  const [fetching, setFetching] = useState(false);
  const [running, setRunning] = useState(false);
  const id = useId();

  const clip = template.clip;
  const state = clipState(template, fetch);
  const failedFetch = state === "failed" ? describeFailedFetch(fetch) : null;

  // While a download runs, read its progress once a second; stop when it ends or the
  // card (the page) goes away.
  useEffect(() => {
    if (!fetchActive(fetch)) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      api
        .get("/api/v1/templates/{template_id}/fetch", { path: { template_id: template.id }, signal: controller.signal })
        .then((next) => {
          setLocal(next);
          if (next.state === "done") onChanged();
        })
        .catch((err: unknown) => {
          if (controller.signal.aborted) return;
          setMessage(describeTemplateProblem(err) ?? describeError(err));
          setLocal({ ...fetch, state: "idle" });
        });
    }, FETCH_POLL_MS);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [fetch, template.id, onChanged]);

  const getClip = async () => {
    setFetching(true);
    setMessage(null);
    try {
      const next = await api.post("/api/v1/templates/{template_id}/fetch", { path: { template_id: template.id } });
      setLocal(next);
      if (next.state === "done") onChanged();
    } catch (err) {
      setMessage(describeTemplateProblem(err) ?? describeError(err));
    } finally {
      setFetching(false);
    }
  };

  const run = async () => {
    setRunning(true);
    setMessage(null);
    try {
      const result = await api.post("/api/v1/templates/{template_id}/run", {
        path: { template_id: template.id },
        body: { mode, new_stream: newCopy },
      });
      // Already running: the response carries that run, and that is the one opened.
      await navigate(`/live/${encodeURIComponent(result.stream_id)}?run=${encodeURIComponent(result.run_id)}`);
    } catch (err) {
      setMessage(describeTemplateProblem(err) ?? describeError(err));
      if (err instanceof Error && "code" in err && err.code === "template.clip_missing") onChanged();
      setRunning(false);
    }
  };

  const generate = clip?.origin === "generated" ? clip.generate : null;
  const shown: TemplateMessage | null = message ?? failedFetch;
  // A failed or missing clip has Get clip in the footer already: only a refused Run needs a retry in the alert.
  const retry = shown?.retry && state === "ready" ? () => void getClip() : undefined;
  return (
    <article
      aria-labelledby={`${id}-name`}
      className="flex min-w-0 flex-col gap-5 rounded-lg border border-border bg-surface-1 p-6"
      data-testid="demo-clip-card"
      data-template={template.id}
      data-clip={state}
    >
      <header className="flex flex-col gap-2">
        <p className="text-xs font-medium tracking-wide text-muted uppercase">{template.category}</p>
        <h2 id={`${id}-name`} className="text-lg font-semibold text-text">
          {template.name}
        </h2>
        <p className="text-sm leading-6 text-muted">{template.description}</p>
      </header>

      <section aria-label={`Questions of ${template.name}`} className="flex flex-col gap-2">
        <h3 className="text-sm font-semibold text-text">What it asks</h3>
        <ul className="flex flex-col gap-2">
          {template.asks.map((ask) => (
            <li key={ask.question} className="flex flex-col gap-0.5">
              <span className="text-sm text-text">{ask.question}</span>
              {askLine(ask) ? <span className="text-xs text-muted">{askLine(ask)}</span> : null}
            </li>
          ))}
        </ul>
        <details className="text-xs" data-testid="expect">
          <summary className="cursor-pointer text-muted select-none hover:text-text">
            What to expect<span className="sr-only"> from {template.name}</span>
          </summary>
          <ul className="mt-3 flex flex-col gap-3">
            {template.asks.map((ask) => {
              const view = expectView(ask.expect);
              return (
                <li key={ask.question} className="flex flex-col gap-0.5 border-l-2 border-border pl-3">
                  <span className="text-text">{ask.question}</span>
                  {view.sentence ? (
                    <span className="text-muted" title={view.figures ?? undefined} data-testid="expect-sentence">
                      {view.sentence}
                    </span>
                  ) : view.figures ? (
                    <span className="font-mono text-muted tabular-nums">{view.figures}</span>
                  ) : null}
                  <span className="text-muted">{view.note}</span>
                </li>
              );
            })}
          </ul>
        </details>
      </section>

      <section aria-label={`Clip of ${template.name}`} className="flex flex-col gap-3 border-t border-border pt-4">
        {clip ? (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            {state === "ready" ? (
              <StatusPill tone="ok">Clip on this server</StatusPill>
            ) : state === "fetching" ? (
              <StatusPill tone="warn">Getting the clip</StatusPill>
            ) : state === "failed" ? (
              <StatusPill tone="down">Download failed</StatusPill>
            ) : (
              <StatusPill tone="idle">{state === "recorded" ? "Not recorded yet" : "Clip not here yet"}</StatusPill>
            )}
            <span className="font-mono text-xs text-muted tabular-nums">
              {clip.width}×{clip.height} · {clipLength(clip.duration_s)}
              {clip.origin === "download" ? ` · ${formatBytes(clip.download_bytes)} download` : ""}
            </span>
          </div>
        ) : (
          <p className="text-sm text-muted" data-testid="no-clip">
            This demo has no clip on offer. To watch a video, upload your own on the Library page.
          </p>
        )}
        {state === "fetching" ? <FetchProgress fetch={fetch} /> : null}
        {generate && state !== "ready" ? (
          <div className="flex flex-col gap-1 text-xs text-muted">
            <span>Recorded on your machine (not downloaded). Record it with:</span>
            <code className="rounded-md border border-border bg-surface-0 px-3 py-2 font-mono break-all text-text select-all" data-testid="generate-command">
              {generate}
            </code>
          </div>
        ) : null}
        {shown ? <MessageBox message={shown} onRetry={retry} /> : null}
        {clip ? <ClipSources clip={clip} templateName={template.name} /> : null}
      </section>

      {clip ? (
        <footer className="mt-auto flex flex-wrap items-end justify-between gap-x-6 gap-y-3">
          {state === "ready" ? (
            <>
              <div className="flex flex-col gap-2">
                <fieldset className="flex w-fit items-center gap-1 rounded-md border border-border p-0.5" aria-label={`Run mode of ${template.name}`}>
                  {MODES.map((m) => (
                    <label
                      key={m.value}
                      title={m.hint}
                      className="inline-flex h-7 cursor-pointer items-center rounded-sm px-3 text-sm text-muted transition-colors duration-fast ease-out has-checked:bg-surface-2 has-checked:text-text has-focus-visible:outline-2 has-focus-visible:outline-offset-1 has-focus-visible:outline-focus"
                    >
                      <input
                        type="radio"
                        name={`${id}-mode`}
                        value={m.value}
                        checked={mode === m.value}
                        className="sr-only"
                        onChange={() => {
                          setMode(m.value);
                        }}
                      />
                      {m.label}
                    </label>
                  ))}
                </fieldset>
                <label className="flex items-center gap-2 text-xs text-muted">
                  <input
                    type="checkbox"
                    checked={newCopy}
                    className="size-4 accent-[var(--color-accent)]"
                    onChange={(e) => {
                      setNewCopy(e.target.checked);
                    }}
                  />
                  Run as a new copy (your edits to the questions are not reused)
                </label>
              </div>
              <Button writes disabled={running} onClick={() => void run()}>
                <Play aria-hidden="true" />
                {running ? "Starting…" : "Run"}
                <span className="sr-only"> {template.name}</span>
              </Button>
            </>
          ) : state === "fetching" ? null : (
            <Button writes disabled={fetching} onClick={() => void getClip()}>
              <Download aria-hidden="true" />
              {fetching ? "Starting…" : state === "failed" ? "Try the download again" : "Get clip"}
              <span className="sr-only"> for {template.name}</span>
            </Button>
          )}
        </footer>
      ) : null}
    </article>
  );
}
