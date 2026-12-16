import { useRef, useState, type SyntheticEvent } from "react";

import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";

import { keepingNote, keepsLine, parseRetention, RETENTION_HINT, RETENTION_LABEL, type StreamStorage } from "./retention";

/**
 * How long the stream keeps its history, on the Watch view's stream settings (the same setting as
 * on Monitors). Saved with its own button: a typed number is not applied while it is being typed.
 * Keeping everything is a choice, not a problem: it never raises the settings marker.
 */
export function RetentionSetting({
  value,
  usage,
  onSave,
}: {
  /** The stream's `retention_days` (null: keep everything). */
  value: number | null;
  usage?: StreamStorage | undefined;
  /** Saves the new value; throws with a sentence to show when the server refuses it. */
  onSave: (days: number | null) => Promise<void>;
}) {
  const [text, setText] = useState(value === null ? "" : String(value));
  const [saved, setSaved] = useState<number | null>(value);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const form = useRef<HTMLFormElement>(null);
  // The Save button is disabled while saving and drops focus: a refusal puts it back on the field.
  const refocus = () => {
    const el = form.current?.elements.namedItem("retention");
    if (el instanceof HTMLElement) el.focus();
  };
  const parsed = parseRetention(text);
  const changed = !parsed.error && parsed.value !== saved;
  const note = keepingNote(saved, usage) ?? keepsLine(saved);
  const submit = async (event: SyntheticEvent) => {
    event.preventDefault();
    setDone(false);
    if (parsed.error) {
      setError(parsed.error);
      refocus();
      return;
    }
    if (!changed) return;
    setBusy(true);
    setError(null);
    try {
      await onSave(parsed.value);
      setSaved(parsed.value);
      setDone(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Not saved.");
      refocus();
    } finally {
      setBusy(false);
    }
  };
  return (
    <form
      ref={form}
      noValidate
      className="flex flex-col gap-2"
      aria-label="History kept"
      data-testid="retention-setting"
      onSubmit={(e) => {
        void submit(e);
      }}
    >
      <div className="flex flex-wrap items-end gap-3">
        <div className="w-44 max-w-full">
          <Field label={RETENTION_LABEL} error={error ?? undefined}>
            {(control) => (
              <Input
                {...control}
                name="retention"
                inputMode="numeric"
                className="font-mono tabular-nums"
                value={text}
                placeholder="forever"
                onChange={(e) => {
                  setText(e.target.value);
                  setError(null);
                  setDone(false);
                }}
              />
            )}
          </Field>
        </div>
        <Button type="submit" variant="secondary" writes disabled={busy || (!parsed.error && !changed)}>
          {busy ? "Saving…" : "Save"}
        </Button>
      </div>
      <p className="text-xs text-muted">{RETENTION_HINT}</p>
      {note ? (
        <p className="text-xs text-text" data-testid="retention-note" aria-live="polite">
          {note}
        </p>
      ) : null}
      {done ? (
        <p className="text-xs text-muted" role="status">
          Saved.
        </p>
      ) : null}
    </form>
  );
}
