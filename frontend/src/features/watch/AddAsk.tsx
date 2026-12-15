import { CornerDownLeft, LoaderCircle, Sparkles } from "lucide-react";
import { useId, useRef, useState, type SyntheticEvent } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { describeError, problemLine } from "@/lib/api/messages";

import { useWatchApi } from "./api-context";
import type { AskSpec, CompileResult } from "./api/types";
import { previewLine } from "./spec";

type Phase =
  | { name: "idle" }
  | { name: "compiling" }
  | { name: "preview"; result: CompileResult; question: string }
  | { name: "saving"; result: CompileResult; question: string };

/**
 * "Ask anything about this stream…": compiles the question, shows the compiler's
 * one-line preview, and saves it (or opens the Advanced drawer) on request.
 */
export function AddAsk({
  streamId,
  onSave,
  onAdvanced,
  disabled = false,
  label = "Ask anything about this stream",
  saveLabel = "Save ask",
}: {
  /** The stream the question is for: it gives a choice question a frame to look at. */
  streamId?: string;
  onSave: (question: string, spec: AskSpec) => Promise<void>;
  /** Without it there is no Advanced button (the template editor has its own options). */
  onAdvanced?: (question: string, spec: AskSpec) => void;
  disabled?: boolean;
  label?: string;
  saveLabel?: string;
}) {
  const api = useWatchApi();
  const [question, setQuestion] = useState("");
  const [phase, setPhase] = useState<Phase>({ name: "idle" });
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const errorId = useId();
  const abort = useRef<AbortController | null>(null);

  const compile = async (e: SyntheticEvent) => {
    e.preventDefault();
    const q = question.trim();
    if (!q) {
      setError("Type a question first, for example “Is there a person?”");
      inputRef.current?.focus();
      return;
    }
    abort.current?.abort();
    const controller = new AbortController();
    abort.current = controller;
    setError(null);
    setPhase({ name: "compiling" });
    try {
      const result = await api.compileAsk({ question: q, ...(streamId ? { stream_id: streamId } : {}) }, controller.signal);
      setPhase({ name: "preview", result, question: q });
    } catch (err) {
      if (controller.signal.aborted) return;
      const message = describeError(err);
      setError(message.detail ? `${message.title}. ${message.detail}` : message.title);
      setPhase({ name: "idle" });
    }
  };

  const save = async () => {
    if (phase.name !== "preview") return;
    setPhase({ name: "saving", result: phase.result, question: phase.question });
    try {
      await onSave(phase.question, phase.result.spec);
      setQuestion("");
      setPhase({ name: "idle" });
      inputRef.current?.focus();
    } catch (err) {
      setError(problemLine(err));
      setPhase({ name: "preview", result: phase.result, question: phase.question });
    }
  };

  const cancel = () => {
    abort.current?.abort();
    setPhase({ name: "idle" });
    inputRef.current?.focus();
  };

  const showing = phase.name === "preview" || phase.name === "saving" ? phase : null;

  return (
    <div className="flex flex-col gap-3">
      <form
        className="flex items-center gap-2"
        onSubmit={(e) => {
          void compile(e);
        }}
      >
        <label className="sr-only" htmlFor={`${errorId}-input`}>
          {label}
        </label>
        <Input
          ref={inputRef}
          id={`${errorId}-input`}
          value={question}
          disabled={disabled}
          placeholder={`${label}…`}
          maxLength={500}
          autoComplete="off"
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? errorId : undefined}
          onChange={(e) => {
            setQuestion(e.target.value);
            if (phase.name === "preview") setPhase({ name: "idle" });
            if (error) setError(null);
          }}
        />
        <Button
          type="submit"
          variant="secondary"
          disabled={disabled || phase.name === "compiling"}
          className="shrink-0 max-xl:w-10 max-xl:px-0"
          title="Preview what the question becomes (Enter)"
        >
          {phase.name === "compiling" ? (
            <LoaderCircle aria-hidden="true" className="animate-spin motion-reduce:animate-none" />
          ) : (
            <CornerDownLeft aria-hidden="true" />
          )}
          <span className="sr-only xl:not-sr-only">Preview</span>
        </Button>
      </form>
      {error ? (
        <p id={errorId} role="alert" className="text-sm text-alert-fg">
          {error}
        </p>
      ) : null}
      <div aria-live="polite">
        {phase.name === "compiling" ? <p className="text-sm text-muted">Compiling the question…</p> : null}
        {showing ? (
          <div className="flex flex-col gap-3 rounded-lg border border-accent/40 bg-accent-soft p-4" data-testid="ask-preview">
            <div className="flex flex-col gap-1">
              <p className="text-sm font-medium text-text">{showing.question}</p>
              <p className="text-sm text-text" data-testid="ask-preview-line">
                {showing.result.preview || previewLine(showing.result.spec)}
              </p>
              <p className="inline-flex items-center gap-1.5 text-xs text-muted">
                <Sparkles aria-hidden="true" className="size-3.5" />
                {showing.result.source === "deep"
                  ? "Refined by the deep model. Check it, then save."
                  : "Compiled from the wording alone."}
              </p>
              {showing.result.spec.notes ? <p className="text-xs text-muted">{showing.result.spec.notes}</p> : null}
              {showing.result.warnings.length ? (
                <ul className="list-disc pl-5 text-xs text-unsure-fg">
                  {showing.result.warnings.map((w) => (
                    <li key={w}>{w}</li>
                  ))}
                </ul>
              ) : null}
            </div>
            <div className="flex flex-wrap gap-2">
              <Button writes
                size="sm"
                disabled={phase.name === "saving"}
                onClick={() => {
                  void save();
                }}
              >
                {phase.name === "saving" ? "Saving…" : saveLabel}
              </Button>
              {onAdvanced ? (
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={phase.name === "saving"}
                  onClick={() => {
                    onAdvanced(showing.question, showing.result.spec);
                    setPhase({ name: "idle" });
                    setQuestion("");
                  }}
                >
                  Advanced…
                </Button>
              ) : null}
              <Button size="sm" variant="ghost" disabled={phase.name === "saving"} onClick={cancel}>
                Cancel
              </Button>
            </div>
          </div>
        ) : null}
      </div>
    </div>
  );
}
