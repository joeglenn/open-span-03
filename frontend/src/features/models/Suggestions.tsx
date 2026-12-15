import { Check, Copy, ExternalLink } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";

import { serveCommand, type Suggestion } from "./catalog";

function formatRate(readings: { asks: number; readingsPerSecond: number }[]): string {
  return readings.map((r) => `${r.readingsPerSecond.toFixed(2)}/s with ${String(r.asks)} ask${r.asks === 1 ? "" : "s"}`).join(" · ");
}

function CopyCommand({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="flex flex-col gap-2">
      <pre
        className="max-w-full overflow-x-auto rounded-md border border-border bg-surface-0 p-3 font-mono text-xs leading-5 text-text"
        tabIndex={0}
        aria-label="llama-server command line"
        data-testid="serve-command"
      >
        {text}
      </pre>
      <Button
        size="sm"
        variant="secondary"
        className="self-start"
        onClick={() => {
          void navigator.clipboard.writeText(text).then(() => {
            setCopied(true);
          });
        }}
      >
        {copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
        {copied ? "Copied" : "Copy the command"}
      </Button>
    </div>
  );
}

function Facts({ s }: { s: Suggestion }) {
  const rows: [string, string][] = [
    ["Quantisation", s.quant],
    ["Image tokens", s.imageTokens === null ? "not applicable" : String(s.imageTokens)],
    ["Download size", `${s.sizeGb.toFixed(2)} GB`],
    ["Licence", s.licence],
  ];
  return (
    <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1 text-xs">
      {rows.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-muted">{k}</dt>
          <dd className="min-w-0 break-words text-text">{v}</dd>
        </div>
      ))}
    </dl>
  );
}

function Measured({ s }: { s: Suggestion }) {
  const { speed, accuracy, memory } = s.measured;
  if (!speed && !accuracy && !memory) return <p className="text-xs text-muted">Not measured.</p>;
  return (
    <div className="flex flex-col gap-2 text-xs" data-testid="measured">
      {speed?.readings ? (
        <p className="text-text">
          <span className="text-muted">Readings per second: </span>
          {formatRate(speed.readings)}
          <span className="block text-muted">Measured on: {speed.hardware}</span>
        </p>
      ) : speed ? (
        <p className="text-muted">Speed: {speed.hardware}</p>
      ) : (
        <p className="text-muted">Speed: not measured.</p>
      )}
      {accuracy ? (
        <p className="text-text">
          <span className="text-muted">Accuracy on single readings: </span>
          {accuracy.cells.map((c) => `${c.label} ${c.percent.toFixed(1)} %`).join(" · ")}
          <span className="block text-muted">Measured on: {accuracy.hardware}</span>
        </p>
      ) : (
        <p className="text-muted">Accuracy: not measured.</p>
      )}
      {memory ? <p className="text-muted">Memory: {memory.hardware}</p> : null}
    </div>
  );
}

/** One suggested model: facts, measurements with the machine they come from, and how to serve it (text only). */
export function SuggestionCard({ s }: { s: Suggestion }) {
  return (
    <li className="flex flex-col gap-3 rounded-md border border-border bg-surface-0 p-3" data-testid="suggestion">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <h4 className="text-sm font-semibold text-text">{s.name}</h4>
        <span className="rounded-full border border-border px-2 py-0.5 text-xs text-muted">{s.tag}</span>
        <a
          href={s.pageUrl}
          target="_blank"
          rel="noreferrer noopener"
          className="inline-flex items-center gap-1 text-xs text-accent-fg underline-offset-2 hover:underline focus-visible:outline-2 focus-visible:outline-focus"
        >
          Model page <ExternalLink aria-hidden="true" className="size-3" />
          <span className="sr-only">(opens in a new tab)</span>
        </a>
      </div>
      <p className="text-sm text-muted">{s.summary}</p>
      <Facts s={s} />
      <Measured s={s} />
      <details className="group flex flex-col gap-2">
        <summary className="cursor-pointer rounded-md text-sm font-medium text-text focus-visible:outline-2 focus-visible:outline-focus">
          How to serve it
        </summary>
        <div className="mt-2 flex flex-col gap-3">
          <p className="text-xs text-muted">
            Open-Span-03 runs nothing for you. Get the files named below, then run this where your server lives, with the
            file paths adjusted. It is the llama.cpp release {`v1.1.1`} the figures were measured with.
          </p>
          <ul className="flex flex-col gap-1 text-xs text-text">
            {s.files.map((f) => (
              <li key={f.name} className="break-words">
                <span className="font-mono">{f.name}</span> <span className="text-muted">from</span>{" "}
                <a href={f.url} target="_blank" rel="noreferrer noopener" className="text-accent-fg underline-offset-2 hover:underline">
                  {f.from}
                </a>
              </li>
            ))}
          </ul>
          <CopyCommand text={serveCommand(s.serve.args)} />
          {s.serve.notes.length ? (
            <ul className="list-disc pl-4 text-xs text-muted">
              {s.serve.notes.map((n) => (
                <li key={n}>{n}</li>
              ))}
            </ul>
          ) : null}
        </div>
      </details>
    </li>
  );
}
