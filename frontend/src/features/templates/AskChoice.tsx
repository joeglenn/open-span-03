import { useId } from "react";

import type { CameraTemplateAsk } from "@/lib/api/types";

import type { AskPick } from "./askPicks";
import { alertCondition, askLine, questionCount, watchSpec } from "./cameraTemplates";

/**
 * The asks of a template with a checkbox each (all on to begin with), so one can be left out.
 * An alert the template suggests is its own checkbox under the ask, off until ticked.
 */
export function AskChoice({
  asks,
  picks,
  onChange,
  disabled = false,
  canLocate = true,
}: {
  asks: readonly CameraTemplateAsk[];
  picks: readonly AskPick[];
  onChange: (picks: AskPick[]) => void;
  disabled?: boolean;
  canLocate?: boolean;
}) {
  const id = useId();
  const chosen = picks.filter((p) => p.use).length;
  const set = (i: number, change: Partial<AskPick>) => {
    onChange(picks.map((p, j) => (j === i ? { ...p, ...change } : p)));
  };
  return (
    <fieldset className="flex min-w-0 flex-col gap-3" data-testid="ask-choice" disabled={disabled}>
      <legend className="mb-1 text-sm font-medium text-text">
        Questions to add ({chosen} of {asks.length})
      </legend>
      <ul className="flex flex-col gap-3">
        {asks.map((ask, i) => {
          const pick = picks[i] ?? { use: true, alert: false };
          const alert = watchSpec(ask).alert;
          return (
            <li key={`${ask.question}-${String(i)}`} className="flex min-w-0 flex-col gap-1.5">
              <label className="flex items-start gap-3 text-sm text-text">
                <input
                  type="checkbox"
                  className="mt-0.5 size-4 shrink-0 accent-[var(--color-accent)]"
                  checked={pick.use}
                  onChange={(e) => {
                    set(i, { use: e.target.checked, ...(e.target.checked ? {} : { alert: false }) });
                  }}
                />
                <span className="flex min-w-0 flex-col gap-0.5">
                  <span>{ask.question}</span>
                  <span className="text-xs text-muted">{askLine(ask, canLocate)}</span>
                </span>
              </label>
              {alert ? (
                <label className="ml-7 flex items-start gap-3 text-xs text-muted" htmlFor={`${id}-alert-${String(i)}`}>
                  <input
                    id={`${id}-alert-${String(i)}`}
                    type="checkbox"
                    className="mt-0.5 size-4 shrink-0 accent-[var(--color-accent)]"
                    checked={pick.alert}
                    disabled={!pick.use}
                    onChange={(e) => {
                      set(i, { alert: e.target.checked });
                    }}
                  />
                  <span>
                    <span className="text-text">Raise an alert</span> {alertCondition(alert)}
                    <span className="block">The template suggests it; it is off unless you tick it.</span>
                  </span>
                </label>
              ) : null}
            </li>
          );
        })}
      </ul>
      {chosen === 0 ? <p className="text-xs text-unsure-fg">Tick at least one question.</p> : <p className="sr-only">{questionCount(chosen)} selected</p>}
    </fieldset>
  );
}
