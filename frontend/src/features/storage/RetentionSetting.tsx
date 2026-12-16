import { useRef, useState, type SyntheticEvent } from "react";

import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";

import { RemovalConfirm } from "./RemovalConfirm";
import {
  holdNote,
  keepingNote,
  keepsLine,
  parseRetention,
  removalNotice,
  retentionHint,
  RETENTION_LABEL,
  shortens,
  type RemovalNotice,
  type StreamStorage,
} from "./retention";

/**
 * How long the stream keeps its history, on the Watch view's stream settings (the same setting as
 * on Monitors). Saved with its own button: a typed number is not applied while it is being typed.
 * A save that removes history (a smaller number, or a number where it kept everything) is a second
 * explicit step (`RemovalConfirm`); raising or clearing saves directly. Keeping everything is a
 * choice, not a problem: it never raises the settings marker.
 */
export function RetentionSetting({
  value,
  usage,
  holdUntil,
  coolingOffHours,
  unackedExtraDays,
  onSave,
  now = () => new Date(),
}: {
  /** The stream's `retention_days` (null: keep everything). */
  value: number | null;
  usage?: StreamStorage | undefined;
  /** The stream's cooling-off after the setting was shortened (`retention_hold_until`). */
  holdUntil?: string | null | undefined;
  /** How long a shortened setting only counts on this install (system status; undefined: not known). */
  coolingOffHours?: number | undefined;
  /** Days unacknowledged alerts are kept past the setting (system status `unacked_extra_days`). */
  unackedExtraDays?: number | undefined;
  /** Saves the new value; throws with a sentence to show when the server refuses it. */
  onSave: (days: number | null) => Promise<void>;
  now?: () => Date;
}) {
  const [text, setText] = useState(value === null ? "" : String(value));
  const [saved, setSaved] = useState<number | null>(value);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [confirm, setConfirm] = useState<RemovalNotice | null>(null);
  // The stream changed elsewhere (the camera form, another tab): start again from its new value, so
  // a shortening is always compared with what the server holds.
  const [loaded, setLoaded] = useState<number | null>(value);
  if (loaded !== value) {
    setLoaded(value);
    if (value !== saved) {
      // not this field's own save coming back
      setSaved(value);
      setText(value === null ? "" : String(value));
      setConfirm(null);
      setDone(false);
    }
  }
  const form = useRef<HTMLFormElement>(null);
  // The Save button is disabled while saving and drops focus: a refusal puts it back on the field.
  const refocus = () => {
    const el = form.current?.elements.namedItem("retention");
    if (el instanceof HTMLElement) el.focus();
  };
  const parsed = parseRetention(text);
  const changed = !parsed.error && parsed.value !== saved;
  // About the typed value, as in the camera form (never "keeping everything" under a removal question).
  const note = parsed.error ? null : (keepingNote(parsed.value, usage) ?? keepsLine(parsed.value));
  const hold = holdNote(holdUntil, now());
  const save = async (days: number | null) => {
    setBusy(true);
    setError(null);
    try {
      await onSave(days);
      setSaved(days);
      setConfirm(null);
      setDone(true);
    } catch (err) {
      setConfirm(null);
      setError(err instanceof Error ? err.message : "Not saved.");
      refocus();
    } finally {
      setBusy(false);
    }
  };
  const submit = (event: SyntheticEvent) => {
    event.preventDefault();
    setDone(false);
    if (parsed.error) {
      setError(parsed.error);
      refocus();
      return;
    }
    if (!changed) return;
    if (parsed.value !== null && shortens(saved, parsed.value)) {
      setConfirm(removalNotice(parsed.value, now(), coolingOffHours, unackedExtraDays));
      return;
    }
    void save(parsed.value);
  };
  return (
    <form ref={form} noValidate className="flex flex-col gap-2" aria-label="History kept" data-testid="retention-setting" onSubmit={submit}>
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
                  setConfirm(null);
                }}
              />
            )}
          </Field>
        </div>
        {confirm ? null : (
          <Button type="submit" variant="secondary" writes disabled={busy || (!parsed.error && !changed)}>
            {busy ? "Saving…" : "Save"}
          </Button>
        )}
      </div>
      {confirm ? (
        <RemovalConfirm
          notice={confirm}
          busy={busy}
          onConfirm={() => {
            void save(parsed.value);
          }}
          onCancel={() => {
            setConfirm(null);
            refocus();
          }}
        />
      ) : null}
      <p className="text-xs text-muted">{retentionHint(coolingOffHours, unackedExtraDays)}</p>
      {note ? (
        <p className="text-xs text-text" data-testid="retention-note" aria-live="polite">
          {note}
        </p>
      ) : null}
      {hold ? (
        <p className="text-xs text-text" data-testid="retention-hold" role="status">
          {hold}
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
