import { Plus, X } from "lucide-react";
import { useId, useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { Input } from "@/components/ui/input";
import { ApiError } from "@/lib/api/client";
import { problemLine } from "@/lib/api/messages";
import { cn } from "@/lib/utils";

import type { Aggregate, AskKind, AskSpec, ContextPolicy } from "./api/types";
import {
  aggregatesFor,
  DEFAULT_EXIT_S,
  defaultAggregate,
  exitsByCount,
  hasEditedBeats,
  LETTERS,
  MAX_CADENCE_HZ,
  MAX_OPTIONS,
  MIN_CADENCE_HZ,
  previewLine,
  relabel,
  validateSpec,
  withKind,
  type SpecErrors,
} from "./spec";

const selectClass =
  "h-10 w-full rounded-md border border-border-strong bg-surface-0 px-3 text-sm text-text hover:border-muted focus-visible:border-focus aria-invalid:border-alert-fg";

const KIND_LABELS: Record<AskKind, string> = {
  bool: "Yes / no",
  count: "Count",
  choice: "One of several options",
  window: "Over a time window",
};

const CONTEXT_LABELS: Record<ContextPolicy, string> = {
  frame: "One frame",
  pair: "This frame and the one before",
  strip: "A strip of recent frames",
};

function FieldRow({
  label,
  hint,
  error,
  children,
  className,
}: {
  label: string;
  hint?: ReactNode;
  error?: string | undefined;
  children: (props: { id: string; "aria-invalid"?: true; "aria-describedby"?: string }) => ReactNode;
  className?: string;
}) {
  const id = useId();
  const describedBy = error ? `${id}-error` : hint ? `${id}-hint` : undefined;
  return (
    <div className={cn("flex flex-col gap-1.5", className)}>
      <label htmlFor={id} className="text-sm font-medium text-text">
        {label}
      </label>
      {children({
        id,
        ...(error ? { "aria-invalid": true as const } : {}),
        ...(describedBy ? { "aria-describedby": describedBy } : {}),
      })}
      {error ? (
        <p id={`${id}-error`} className="text-xs text-alert-fg">
          {error}
        </p>
      ) : hint ? (
        <p id={`${id}-hint`} className="text-xs text-muted">
          {hint}
        </p>
      ) : null}
    </div>
  );
}

function num(value: string): number {
  return value.trim() === "" ? Number.NaN : Number(value);
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <fieldset className="flex flex-col gap-4 border-t border-border pt-5">
      <legend className="float-left mb-1 text-xs font-semibold tracking-wide text-muted uppercase">{title}</legend>
      <div className="clear-both flex flex-col gap-4">{children}</div>
    </fieldset>
  );
}

export type AdvancedDrawerProps = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  question: string;
  spec: AskSpec;
  onSave: (question: string, spec: AskSpec) => Promise<void>;
  /** Shown under the fields when editing an ask of a run (the decision trace). */
  trace?: ReactNode;
};

/**
 * Every AskSpec field, with the backend's rules checked next to each field. Mount it
 * with a new `key` per ask being edited: it copies `question` and `spec` once.
 */
export function AdvancedDrawer({ open, onOpenChange, title, question: initialQuestion, spec: initialSpec, onSave, trace }: AdvancedDrawerProps) {
  const [question, setQuestion] = useState(initialQuestion);
  const [spec, setSpec] = useState(initialSpec);
  const [tried, setTried] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const titleId = useId();

  const errors: SpecErrors = validateSpec(spec);
  if (!question.trim()) errors.question = "Write the question as people will read it.";
  const shown: SpecErrors = tried ? errors : {};
  const valid = Object.keys(errors).length === 0;
  const set = (patch: Partial<AskSpec>) => {
    setSpec((s) => ({ ...s, ...patch }));
  };
  const agg = spec.aggregate;

  const submit = async () => {
    setTried(true);
    if (!valid) return;
    setSaving(true);
    setSaveError(null);
    try {
      await onSave(question.trim(), { ...spec, probe: spec.probe.trim(), target: spec.target?.trim() ?? null });
      onOpenChange(false);
    } catch (err) {
      // The server's reason (a 422 names the field, a 409 the clash); a failure that is not the
      // server's (offline) keeps the drawer open and says so plainly.
      setSaveError(`The ask was not saved. ${err instanceof ApiError ? problemLine(err) : "Try again."}`);
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      open={open}
      onClose={() => {
        onOpenChange(false);
      }}
      labelledBy={titleId}
      describedBy={`${titleId}-desc`}
      testId="advanced-drawer"
      className="m-0 ml-auto h-dvh max-h-dvh w-full max-w-[520px] border-l border-border bg-surface-1"
    >
        <div className="flex h-full flex-col">
          <div className="flex items-start justify-between gap-4 border-b border-border px-6 py-5">
            <div className="flex min-w-0 flex-col gap-1">
              <h2 id={titleId} className="text-base font-semibold">
                {title}
              </h2>
              <p id={`${titleId}-desc`} className="text-sm text-muted">
                {previewLine(spec)}
              </p>
            </div>
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label="Close"
              onClick={() => {
                onOpenChange(false);
              }}
            >
              <X aria-hidden="true" />
            </Button>
          </div>

          <form
            className="flex min-h-0 flex-1 flex-col"
            noValidate
            onSubmit={(e) => {
              e.preventDefault();
              void submit();
            }}
          >
            <div className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto px-6 py-5">
              {tried && !valid ? (
                <p role="alert" className="rounded-md border border-alert/50 bg-alert-soft px-3 py-2 text-sm">
                  Some fields need a fix before this ask can be saved.
                </p>
              ) : null}
              <FieldRow label="Question" hint="What people see on the ask card." error={shown.question}>
                {(p) => (
                  <Input
                    {...p}
                    value={question}
                    maxLength={500}
                    onChange={(e) => {
                      setQuestion(e.target.value);
                    }}
                  />
                )}
              </FieldRow>
              <FieldRow label="Probe" hint="The exact question the model answers on every check." error={shown.probe}>
                {(p) => (
                  <textarea
                    {...p}
                    rows={2}
                    value={spec.probe}
                    maxLength={600}
                    className={cn(selectClass, "h-auto py-2 leading-6")}
                    onChange={(e) => {
                      set({ probe: e.target.value });
                    }}
                  />
                )}
              </FieldRow>

              <Section title="Answer">
                <FieldRow label="Kind">
                  {(p) => (
                    <select
                      {...p}
                      className={selectClass}
                      value={spec.kind}
                      onChange={(e) => {
                        setSpec((s) => withKind(s, e.target.value as AskKind));
                      }}
                    >
                      {(Object.keys(KIND_LABELS) as AskKind[]).map((k) => (
                        <option key={k} value={k}>
                          {KIND_LABELS[k]}
                        </option>
                      ))}
                    </select>
                  )}
                </FieldRow>
                <div className="flex flex-col gap-2" role="group" aria-labelledby="options-legend">
                  <div className="flex items-baseline justify-between">
                    <span id="options-legend" className="text-sm font-medium">
                      Options <span className="font-normal text-muted">({spec.options.length} of 2 to {MAX_OPTIONS})</span>
                    </span>
                  </div>
                  {shown.options ? <p className="text-xs text-alert-fg">{shown.options}</p> : null}
                  <ol className="flex flex-col gap-2">
                    {spec.options.map((option, i) => (
                      <li key={i} className="grid grid-cols-[28px_minmax(0,9rem)_minmax(0,1fr)_32px] items-start gap-2">
                        <span className="mt-2.5 text-center font-mono text-xs text-muted" aria-label={`Letter ${option.label}`}>
                          {option.label}
                        </span>
                        <div className="flex flex-col gap-1">
                          <Input
                            aria-label={`Key of option ${option.label}`}
                            value={option.key}
                            className="font-mono"
                            aria-invalid={shown[`options.${i}.key`] ? true : undefined}
                            onChange={(e) => {
                              const options = spec.options.map((o, j) => (j === i ? { ...o, key: e.target.value } : o));
                              set({ options });
                            }}
                          />
                          {shown[`options.${i}.key`] ? (
                            <p className="text-xs text-alert-fg">{shown[`options.${i}.key`]}</p>
                          ) : null}
                        </div>
                        <Input
                          aria-label={`Description of option ${option.label}`}
                          value={option.description}
                          placeholder="What this option means"
                          aria-invalid={shown[`options.${i}.description`] ? true : undefined}
                          onChange={(e) => {
                            const options = spec.options.map((o, j) => (j === i ? { ...o, description: e.target.value } : o));
                            set({ options });
                          }}
                        />
                        <Button
                          variant="ghost"
                          size="icon-sm"
                          className="mt-1"
                          aria-label={`Remove option ${option.label}`}
                          disabled={spec.options.length <= 2}
                          onClick={() => {
                            set({ options: relabel(spec.options.filter((_, j) => j !== i)) });
                          }}
                        >
                          <X aria-hidden="true" />
                        </Button>
                      </li>
                    ))}
                  </ol>
                  <Button
                    variant="secondary"
                    size="sm"
                    className="self-start"
                    disabled={spec.options.length >= MAX_OPTIONS}
                    onClick={() => {
                      set({
                        options: relabel([
                          ...spec.options,
                          { label: LETTERS[spec.options.length] ?? "Z", key: `option-${spec.options.length + 1}`, description: "" },
                        ]),
                      });
                    }}
                  >
                    <Plus aria-hidden="true" /> Add option
                  </Button>
                </div>
              </Section>

              <Section title="Where and how often">
                <div className="flex flex-col gap-2">
                  <label className="inline-flex items-center gap-2 text-sm">
                    <input
                      type="checkbox"
                      className="size-4 accent-accent"
                      checked={spec.target !== null}
                      onChange={(e) => {
                        set({ target: e.target.checked ? "" : null });
                      }}
                    />
                    Locate something (heatmap and boxes)
                  </label>
                  {spec.target !== null ? (
                    <FieldRow label="What it locates" error={shown.target}>
                      {(p) => (
                        <Input
                          {...p}
                          value={spec.target ?? ""}
                          maxLength={200}
                          placeholder="person"
                          onChange={(e) => {
                            set({ target: e.target.value });
                          }}
                        />
                      )}
                    </FieldRow>
                  ) : null}
                </div>
                <div className="grid grid-cols-2 gap-4">
                  <FieldRow
                    label="Checks per second"
                    hint={`${MIN_CADENCE_HZ} to ${MAX_CADENCE_HZ}`}
                    error={shown.cadence_hz}
                  >
                    {(p) => (
                      <Input
                        {...p}
                        type="number"
                        inputMode="decimal"
                        step={0.1}
                        min={MIN_CADENCE_HZ}
                        max={MAX_CADENCE_HZ}
                        value={Number.isNaN(spec.cadence_hz) ? "" : spec.cadence_hz}
                        className="font-mono tabular-nums"
                        onChange={(e) => {
                          set({ cadence_hz: num(e.target.value) });
                        }}
                      />
                    )}
                  </FieldRow>
                  {spec.kind === "window" ? (
                    <FieldRow label="Window (seconds)" hint="Up to 600" error={shown.window_s}>
                      {(p) => (
                        <Input
                          {...p}
                          type="number"
                          step={5}
                          value={spec.window_s === undefined || spec.window_s === null || Number.isNaN(spec.window_s) ? "" : spec.window_s}
                          className="font-mono tabular-nums"
                          onChange={(e) => {
                            set({ window_s: num(e.target.value) });
                          }}
                        />
                      )}
                    </FieldRow>
                  ) : null}
                  <FieldRow label="Context">
                    {(p) => (
                      <select
                        {...p}
                        className={selectClass}
                        value={spec.context}
                        onChange={(e) => {
                          set({ context: e.target.value as ContextPolicy });
                        }}
                      >
                        {(Object.keys(CONTEXT_LABELS) as ContextPolicy[]).map((c) => (
                          <option key={c} value={c}>
                            {CONTEXT_LABELS[c]}
                          </option>
                        ))}
                      </select>
                    )}
                  </FieldRow>
                </div>
              </Section>

              <Section title="Smoothing">
                <FieldRow label="Aggregate" error={shown.aggregate}>
                  {(p) => (
                    <select
                      {...p}
                      className={selectClass}
                      value={agg.type}
                      onChange={(e) => {
                        set({ aggregate: defaultAggregate(e.target.value as Aggregate["type"]) });
                      }}
                    >
                      {aggregatesFor(spec.kind).map((t) => (
                        <option key={t} value={t}>
                          {t === "hysteresis" ? "Hysteresis (enter / exit)" : t === "majority" ? "Majority vote" : "Median"}
                        </option>
                      ))}
                    </select>
                  )}
                </FieldRow>
                {agg.type === "hysteresis" ? (
                  <div className="grid grid-cols-2 gap-4" data-testid="debounce-settings">
                    <FieldRow
                      label="Sensitivity"
                      className="col-span-2"
                      hint={
                        agg.sensitivity === "strict"
                          ? "Strict: switches on only after three clear yes readings in a row (confidence 70 % or more). Fewer false alarms, but it misses more real events: in our replay tests it found about a third of the incidents the default found on security footage."
                          : "Responsive: switches on at the first clear yes reading. It finds the most events; on weak footage it can raise a false alarm. Add an alert delay to ask for more evidence."
                      }
                    >
                      {(p) => (
                        <select
                          {...p}
                          className={selectClass}
                          value={agg.sensitivity ?? "responsive"}
                          onChange={(e) => {
                            set({ aggregate: { ...agg, sensitivity: e.target.value === "strict" ? "strict" : "responsive" } });
                          }}
                        >
                          <option value="responsive">Responsive (default)</option>
                          <option value="strict">Strict</option>
                        </select>
                      )}
                    </FieldRow>
                    {exitsByCount(agg) ? (
                      <p className="col-span-2 rounded-md border border-border bg-surface-0 px-3 py-2 text-xs text-muted" data-testid="exit-by-count-note">
                        This ask switches off after a number of readings ({agg.exit_beats ?? "?"} in a row), because it was edited
                        before the exit delay in seconds existed. Its own numbers are kept and sent as they are.{" "}
                        <button
                          type="button"
                          className="font-medium text-text underline underline-offset-2"
                          onClick={() => {
                            set({ aggregate: { ...agg, exit_s: DEFAULT_EXIT_S } });
                          }}
                        >
                          Use the delay in seconds instead
                        </button>
                      </p>
                    ) : (
                      <FieldRow
                        label="Switch off after (seconds)"
                        hint="How long the answer must stay a confident no before the state turns off. Default 4.5."
                        error={shown["aggregate.exit_s"]}
                      >
                        {(p) => (
                          <Input
                            {...p}
                            type="number"
                            step={0.5}
                            min={0}
                            value={agg.exit_s == null || Number.isNaN(agg.exit_s) ? "" : agg.exit_s}
                            className="font-mono tabular-nums"
                            onChange={(e) => {
                              set({ aggregate: { ...agg, exit_s: num(e.target.value) } });
                            }}
                          />
                        )}
                      </FieldRow>
                    )}
                    <FieldRow
                      label="No clear reading after (seconds)"
                      hint="After this long without a usable reading the state shows “no clear reading” instead of the last answer. Empty: never. Default 10."
                      error={shown["aggregate.stale_s"]}
                    >
                      {(p) => (
                        <Input
                          {...p}
                          type="number"
                          step={1}
                          min={0}
                          value={agg.stale_s == null || Number.isNaN(agg.stale_s) ? "" : agg.stale_s}
                          placeholder="never"
                          className="font-mono tabular-nums"
                          onChange={(e) => {
                            set({ aggregate: { ...agg, stale_s: e.target.value.trim() === "" ? null : num(e.target.value) } });
                          }}
                        />
                      )}
                    </FieldRow>
                    <details className="col-span-2 rounded-md border border-border px-3 py-2" data-testid="debounce-raw">
                      <summary className="cursor-pointer text-sm font-medium text-text select-none">The raw numbers</summary>
                      <div className="mt-3 grid grid-cols-2 gap-4">
                        {(
                          [
                            ["enter_p", "Enter at confidence", 0.05],
                            ["exit_p", "Exit at confidence", 0.05],
                          ] as const
                        ).map(([field, label, step]) => (
                          <FieldRow key={field} label={label} error={shown[`aggregate.${field}`]}>
                            {(p) => (
                              <Input
                                {...p}
                                type="number"
                                step={step}
                                value={Number.isNaN(agg[field]) ? "" : agg[field]}
                                className="font-mono tabular-nums"
                                onChange={(e) => {
                                  set({ aggregate: { ...agg, [field]: num(e.target.value) } });
                                }}
                              />
                            )}
                          </FieldRow>
                        ))}
                        {hasEditedBeats(agg) || exitsByCount(agg) ? (
                          <>
                            {(
                              [
                                ["enter_beats", "Readings to enter"],
                                ["exit_beats", "Readings to exit (when counting)"],
                              ] as const
                            ).map(([field, label]) => (
                              <FieldRow key={field} label={label} error={shown[`aggregate.${field}`]}>
                                {(p) => (
                                  <Input
                                    {...p}
                                    type="number"
                                    step={1}
                                    value={agg[field] === undefined || Number.isNaN(agg[field]) ? "" : agg[field]}
                                    className="font-mono tabular-nums"
                                    onChange={(e) => {
                                      set({ aggregate: { ...agg, [field]: num(e.target.value) } });
                                    }}
                                  />
                                )}
                              </FieldRow>
                            ))}
                            <p className="col-span-2 text-xs text-muted" data-testid="edited-beats-note">
                              This ask has its own reading counts. They are kept and sent as they are; with an exit delay in seconds the counts for
                              leaving are not used.
                            </p>
                          </>
                        ) : (
                          <p className="col-span-2 text-xs text-muted">
                            Beat counts are not sent for this ask: it enters at one reading and leaves by the delay in seconds.
                          </p>
                        )}
                      </div>
                    </details>
                    <label className="col-span-2 inline-flex items-center gap-2 text-sm">
                      <input
                        type="checkbox"
                        className="size-4 accent-accent"
                        checked={agg.latch}
                        onChange={(e) => {
                          const latched = e.target.checked;
                          setSpec((cur) => {
                            const next: AskSpec = { ...cur, aggregate: { ...agg, latch: latched } };
                            if (latched && cur.kind === "bool") next.latch = cur.latch ?? { on: "yes" };
                            else delete next.latch;
                            return next;
                          });
                        }}
                      />
                      Latch: once on, stay on (“has it happened?”)
                    </label>
                    {spec.latch ? (
                      <>
                        <FieldRow label="Happened when the answer is" error={shown.latch}>
                          {(p) => (
                            <select
                              {...p}
                              className={selectClass}
                              value={spec.latch?.on ?? "yes"}
                              onChange={(e) => {
                                const on = e.target.value as "yes" | "no";
                                set({ latch: { on, after: spec.latch?.after === on ? null : (spec.latch?.after ?? null) } });
                              }}
                            >
                              <option value="yes">yes</option>
                              <option value="no">no</option>
                            </select>
                          )}
                        </FieldRow>
                        <FieldRow label="Only after it was" error={shown["latch.after"]}>
                          {(p) => (
                            <select
                              {...p}
                              className={selectClass}
                              value={spec.latch?.after ?? ""}
                              onChange={(e) => {
                                const after = e.target.value === "" ? null : (e.target.value as "yes" | "no");
                                set({ latch: { on: spec.latch?.on ?? "yes", after } });
                              }}
                            >
                              <option value="">any state</option>
                              <option value="yes">yes</option>
                              <option value="no">no</option>
                            </select>
                          )}
                        </FieldRow>
                      </>
                    ) : null}
                  </div>
                ) : null}
                {agg.type === "majority" ? (
                  <div className="grid grid-cols-2 gap-4">
                    {(
                      [
                        ["window", "Window (beats)"],
                        ["min_votes", "Votes needed"],
                      ] as const
                    ).map(([field, label]) => (
                      <FieldRow key={field} label={label} error={shown[`aggregate.${field}`]}>
                        {(p) => (
                          <Input
                            {...p}
                            type="number"
                            step={1}
                            value={Number.isNaN(agg[field]) ? "" : agg[field]}
                            className="font-mono tabular-nums"
                            onChange={(e) => {
                              set({ aggregate: { ...agg, [field]: num(e.target.value) } });
                            }}
                          />
                        )}
                      </FieldRow>
                    ))}
                  </div>
                ) : null}
                {agg.type === "median" ? (
                  <FieldRow label="Window (beats)" error={shown["aggregate.window"]}>
                    {(p) => (
                      <Input
                        {...p}
                        type="number"
                        step={1}
                        value={Number.isNaN(agg.window) ? "" : agg.window}
                        className="font-mono tabular-nums"
                        onChange={(e) => {
                          set({ aggregate: { ...agg, window: num(e.target.value) } });
                        }}
                      />
                    )}
                  </FieldRow>
                ) : null}
                <div className="grid grid-cols-2 gap-4">
                  <FieldRow label="Unsure below" hint="Confidence 0 to 1" error={shown.abstain_below}>
                    {(p) => (
                      <Input
                        {...p}
                        type="number"
                        step={0.05}
                        value={Number.isNaN(spec.abstain_below) ? "" : spec.abstain_below}
                        className="font-mono tabular-nums"
                        onChange={(e) => {
                          set({ abstain_below: num(e.target.value) });
                        }}
                      />
                    )}
                  </FieldRow>
                  <FieldRow
                    label="Escalate after unsure beats"
                    error={shown["escalate.low_confidence_streak"]}
                  >
                    {(p) => (
                      <Input
                        {...p}
                        type="number"
                        step={1}
                        value={Number.isNaN(spec.escalate.low_confidence_streak) ? "" : spec.escalate.low_confidence_streak}
                        className="font-mono tabular-nums"
                        onChange={(e) => {
                          set({ escalate: { ...spec.escalate, low_confidence_streak: num(e.target.value) } });
                        }}
                      />
                    )}
                  </FieldRow>
                </div>
                <label className="inline-flex items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    className="size-4 accent-accent"
                    checked={spec.escalate.on_transition}
                    onChange={(e) => {
                      set({ escalate: { ...spec.escalate, on_transition: e.target.checked } });
                    }}
                  />
                  Ask the deep model to confirm every change
                </label>
              </Section>

              <FieldRow label="Notes" hint="Limitations people should know, shown with the ask." error={shown.notes}>
                {(p) => (
                  <textarea
                    {...p}
                    rows={2}
                    value={spec.notes ?? ""}
                    maxLength={500}
                    className={cn(selectClass, "h-auto py-2 leading-6")}
                    onChange={(e) => {
                      set({ notes: e.target.value });
                    }}
                  />
                )}
              </FieldRow>

              <Section title="Alert">
                <label className="inline-flex items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    className="size-4 accent-accent"
                    checked={spec.alert !== null}
                    onChange={(e) => {
                      const firstKey = spec.options.find((o) => o.key !== "no" && o.key !== "abstain")?.key ?? "";
                      set({ alert: e.target.checked ? { on: firstKey, min_duration_s: 2, cooldown_s: 60 } : null });
                    }}
                  />
                  Raise an alert
                </label>
                {spec.alert ? (
                  <div className="grid grid-cols-3 gap-4">
                    <FieldRow label="When the answer is" error={shown["alert.on"]}>
                      {(p) => (
                        <select
                          {...p}
                          className={selectClass}
                          value={spec.alert?.on ?? ""}
                          onChange={(e) => {
                            if (spec.alert) set({ alert: { ...spec.alert, on: e.target.value } });
                          }}
                        >
                          {spec.options.map((o) => (
                            <option key={o.label} value={o.key}>
                              {o.key}
                            </option>
                          ))}
                        </select>
                      )}
                    </FieldRow>
                    <FieldRow label="For at least (s)" error={shown["alert.min_duration_s"]}>
                      {(p) => (
                        <Input
                          {...p}
                          type="number"
                          step={1}
                          value={spec.alert && !Number.isNaN(spec.alert.min_duration_s) ? spec.alert.min_duration_s : ""}
                          className="font-mono tabular-nums"
                          onChange={(e) => {
                            if (spec.alert) set({ alert: { ...spec.alert, min_duration_s: num(e.target.value) } });
                          }}
                        />
                      )}
                    </FieldRow>
                    <FieldRow label="Quiet for (s)" error={shown["alert.cooldown_s"]}>
                      {(p) => (
                        <Input
                          {...p}
                          type="number"
                          step={5}
                          value={spec.alert && !Number.isNaN(spec.alert.cooldown_s) ? spec.alert.cooldown_s : ""}
                          className="font-mono tabular-nums"
                          onChange={(e) => {
                            if (spec.alert) set({ alert: { ...spec.alert, cooldown_s: num(e.target.value) } });
                          }}
                        />
                      )}
                    </FieldRow>
                  </div>
                ) : null}
              </Section>
              {trace}
            </div>
            <div className="flex items-center justify-end gap-3 border-t border-border px-6 py-4">
              {saveError ? (
                <p role="alert" className="mr-auto text-sm text-alert-fg">
                  {saveError}
                </p>
              ) : null}
              <Button
                variant="ghost"
                onClick={() => {
                  onOpenChange(false);
                }}
              >
                Cancel
              </Button>
              <Button type="submit" disabled={saving}>
                {saving ? "Saving…" : "Save ask"}
              </Button>
            </div>
          </form>
        </div>
    </Modal>
  );
}
