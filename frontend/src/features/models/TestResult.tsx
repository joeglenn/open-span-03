import { CircleAlert, CircleCheck, CircleMinus, CircleX } from "lucide-react";

import { cn } from "@/lib/utils";

import type { ProviderCheck, ProviderTest } from "./types";

const ICON = {
  pass: { Icon: CircleCheck, className: "text-yes-fg", word: "Worked" },
  warn: { Icon: CircleAlert, className: "text-unsure-fg", word: "Warning" },
  fail: { Icon: CircleX, className: "text-alert-fg", word: "Failed" },
  skipped: { Icon: CircleMinus, className: "text-muted", word: "Not checked" },
} as const;

function CheckRow({ check }: { check: ProviderCheck }) {
  const { Icon, className, word } = ICON[check.status];
  return (
    <li className="flex items-start gap-2 text-sm" data-testid="check-row" data-status={check.status}>
      <Icon aria-hidden="true" className={cn("mt-0.5 size-4 shrink-0", className)} />
      <span className="min-w-0 break-words text-text">
        <span className="sr-only">{word}: </span>
        {check.text}
      </span>
    </li>
  );
}

const KIND_WORDS: Record<ProviderTest["server_kind"], string> = {
  llama_cpp: "llama.cpp",
  openai_compatible: "another OpenAI-style server (untested, unsupported)",
  perception: "the perception service",
  unknown: "unknown",
};

/** The Test button's answer: one line per check, the first failure's advice, the models listed. */
export function TestResult({ result, onUseModel }: { result: ProviderTest; onUseModel?: (name: string) => void }) {
  return (
    <div
      className="flex flex-col gap-3 rounded-md border border-border bg-surface-0 p-3"
      data-testid="test-result"
      data-ok={result.ok ? "true" : "false"}
      aria-live="polite"
    >
      <p className="text-sm font-semibold text-text">
        {result.ok ? "This address works for this job." : "This address does not work yet."}
      </p>
      {result.code ? (
        <div className="flex flex-col gap-1 text-sm" data-testid="test-failure" role="alert">
          <p className="text-alert-fg">
            <span className="font-mono text-xs">{result.code}</span>
          </p>
          {result.advice ? <p className="text-text">{result.advice}</p> : null}
        </div>
      ) : result.advice ? (
        <p className="text-sm text-text" data-testid="test-advice">
          {result.advice}
        </p>
      ) : null}
      <ul className="flex flex-col gap-2">
        {result.checks.map((c) => (
          <CheckRow key={c.id} check={c} />
        ))}
      </ul>
      {result.server_kind !== "unknown" ? (
        <p className="text-xs text-muted" data-testid="test-kind">
          Kind of server: {KIND_WORDS[result.server_kind]}.
          {result.readout_route ? ` Decisions will read it with the ${result.readout_route} route.` : ""}
        </p>
      ) : null}
      {result.models.length ? (
        <div className="flex flex-col gap-1" data-testid="test-models">
          <p className="text-xs text-muted">The server lists these models (its own words):</p>
          <ul className="flex flex-wrap gap-2">
            {result.models.map((m) => (
              <li key={m} className="max-w-full">
                {onUseModel ? (
                  <button
                    type="button"
                    className="max-w-full truncate rounded-md border border-border bg-surface-1 px-2 py-1 font-mono text-xs text-text hover:border-border-strong focus-visible:outline-2 focus-visible:outline-focus"
                    title={`Use ${m} as the model name`}
                    onClick={() => {
                      onUseModel(m);
                    }}
                  >
                    {m}
                  </button>
                ) : (
                  <span className="font-mono text-xs text-text">{m}</span>
                )}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {result.detectors.length ? (
        <p className="text-xs text-muted" data-testid="test-detectors">
          Box detectors: {result.detectors.join(", ")}.
        </p>
      ) : null}
      {result.embedder_change ? (
        <p
          className={cn("text-sm", result.embedder_change.changes ? "text-text" : "text-muted")}
          data-testid="embedder-change"
        >
          {result.embedder_change.note}
        </p>
      ) : null}
    </div>
  );
}
