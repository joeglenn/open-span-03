import { ArrowDown, ArrowUp, Trash2 } from "lucide-react";
import { useId, useRef, useState } from "react";

import { ProblemAlert } from "@/components/ProblemAlert";
import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { AddAsk } from "@/features/watch/AddAsk";
import type { AskSpec } from "@/features/watch/api/types";
import { previewLine } from "@/features/watch/spec";
import { api, ApiError } from "@/lib/api/client";
import { describeError } from "@/lib/api/messages";
import type { CameraTemplate, CameraTemplateAskIn } from "@/lib/api/types";

import {
  alertCondition,
  type DraftAsk,
  type TemplateDraft,
  DESCRIPTION_MAX,
  describeTemplateProblem,
  heatmapOn,
  MAX_TEMPLATE_ASKS,
  NAME_MAX,
  questionCount,
  showsAlertControl,
  SUGGESTED_ALERT,
  toggleAlert,
  withHeatmap,
} from "./cameraTemplates";

/**
 * The template editor: name, description and the asks (each one compiled from a plain question,
 * as on the live page), with the options an ask already has: a heatmap or boxes only, and a
 * suggested alert for a yes/no ask. `existing` edits that template; without it a new one is made
 * (also from a stream's asks or a copy of another template: `initial`).
 */
export function TemplateEditorDialog({
  initial,
  existing,
  notice,
  onClose,
  onSaved,
}: {
  initial: TemplateDraft;
  existing?: CameraTemplate | undefined;
  /** A line under the heading (what was left out when the draft came from a stream). */
  notice?: string | undefined;
  onClose: () => void;
  onSaved: (template: CameraTemplate) => void;
}) {
  const id = useId();
  const [name, setName] = useState(initial.name);
  const [description, setDescription] = useState(initial.description);
  const [asks, setAsks] = useState<DraftAsk[]>(initial.asks);
  const [errors, setErrors] = useState<{ name?: string | undefined; asks?: string | undefined; form?: string | undefined }>({});
  const [busy, setBusy] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const nameRef = useRef<HTMLInputElement>(null);
  const full = asks.length >= MAX_TEMPLATE_ASKS;

  const change = (i: number, spec: AskSpec) => {
    setAsks((list) => list.map((a, j) => (j === i ? { ...a, spec } : a)));
  };
  const move = (i: number, by: -1 | 1) => {
    setAsks((list) => {
      const next = [...list];
      const [item] = next.splice(i, 1);
      if (item) next.splice(i + by, 0, item);
      return next;
    });
  };

  const save = async () => {
    const e: typeof errors = {};
    if (!name.trim()) e.name = "Give the template a name.";
    if (asks.length === 0) e.asks = "Add at least one question.";
    setErrors(e);
    if (e.name || e.asks) {
      if (e.name) nameRef.current?.focus();
      else rootRef.current?.querySelector<HTMLInputElement>("[data-add-ask] input")?.focus();
      return;
    }
    setBusy(true);
    const body = { name: name.trim(), description: description.trim(), asks: asks.map((a) => ({ question: a.question, spec: a.spec as unknown as CameraTemplateAskIn["spec"] })) };
    try {
      const saved = existing
        ? await api.patch("/api/v1/camera-templates/{template_id}", {
            path: { template_id: existing.id },
            body,
          })
        : await api.post("/api/v1/camera-templates", { body });
      onSaved(saved);
    } catch (err) {
      const known = describeTemplateProblem(err);
      if (err instanceof ApiError && err.code === "resource.conflict") {
        setErrors({ name: "A template with this name exists already. Pick another name." });
      } else {
        const m = known ?? describeError(err);
        setErrors({ form: `${m.title}${m.detail ? `. ${m.detail}` : ""}` });
      }
      setBusy(false);
      // A disabled-while-busy button drops focus: put it back on the first field so Escape works.
      nameRef.current?.focus();
    }
  };

  return (
    <Modal
      open
      onClose={busy ? () => undefined : onClose}
      labelledBy={`${id}-title`}
      testId="template-editor"
      className="m-auto max-h-[calc(100dvh-2rem)] w-[min(44rem,calc(100vw-2rem))] overflow-y-auto rounded-lg border border-border bg-surface-1"
    >
      <div ref={rootRef} className="flex flex-col gap-5 p-6">
        <div className="flex flex-col gap-1">
          <h2 id={`${id}-title`} className="text-base font-semibold text-text">
            {existing ? `Edit “${existing.name}”` : "New template"}
          </h2>
          <p className="text-sm text-muted">
            A template is a set of questions for one kind of camera view. It holds no video and no link: you add the link when you use it.
          </p>
          {notice ? <p className="text-sm text-unsure-fg">{notice}</p> : null}
        </div>

        <Field label="Name" error={errors.name}>
          {(control) => (
            <Input
              {...control}
              ref={nameRef}
              value={name}
              maxLength={NAME_MAX}
              autoComplete="off"
              placeholder="Back garden"
              onChange={(e) => {
                setName(e.target.value);
              }}
            />
          )}
        </Field>

        <Field label="What camera view it suits (optional)" hint={`${String(description.length)} of ${String(DESCRIPTION_MAX)} characters`}>
          {(control) => (
            <textarea
              {...control}
              value={description}
              maxLength={DESCRIPTION_MAX}
              rows={2}
              className="w-full min-w-0 rounded-md border border-border-strong bg-surface-0 px-3 py-2 text-sm text-text placeholder:text-muted hover:border-muted focus-visible:border-focus"
              placeholder="A camera over the back garden, looking at the lawn and the shed."
              onChange={(e) => {
                setDescription(e.target.value);
              }}
            />
          )}
        </Field>

        <section aria-labelledby={`${id}-asks`} className="flex flex-col gap-3">
          <h3 id={`${id}-asks`} className="text-sm font-medium text-text">
            Questions ({asks.length} of {MAX_TEMPLATE_ASKS})
          </h3>
          {asks.length === 0 ? (
            <p className="rounded-md border border-dashed border-border p-3 text-sm text-muted" data-testid="editor-no-asks">
              No questions yet. Type one below, for example “Is there a person?”
            </p>
          ) : (
            <ol className="flex flex-col gap-3" aria-label="Questions of the template">
              {asks.map((ask, i) => (
                <li key={`${ask.question}-${String(i)}`} className="flex min-w-0 flex-col gap-2 rounded-md border border-border p-3" data-testid="editor-ask">
                  <div className="flex items-start justify-between gap-3">
                    <div className="flex min-w-0 flex-col gap-0.5">
                      <span className="text-sm text-text">{ask.question}</span>
                      <span className="text-xs text-muted">{previewLine(ask.spec)}</span>
                    </div>
                    <div className="flex shrink-0 gap-1">
                      <Button size="icon-sm" variant="ghost" disabled={i === 0} onClick={() => { move(i, -1); }} aria-label={`Move “${ask.question}” up`}>
                        <ArrowUp aria-hidden="true" />
                      </Button>
                      <Button size="icon-sm" variant="ghost" disabled={i === asks.length - 1} onClick={() => { move(i, 1); }} aria-label={`Move “${ask.question}” down`}>
                        <ArrowDown aria-hidden="true" />
                      </Button>
                      <Button
                        size="icon-sm"
                        variant="ghost"
                        onClick={() => {
                          setAsks((list) => list.filter((_, j) => j !== i));
                        }}
                        aria-label={`Remove “${ask.question}”`}
                      >
                        <Trash2 aria-hidden="true" />
                      </Button>
                    </div>
                  </div>
                  {ask.spec.target || showsAlertControl(ask.spec, ask.savedAlert) ? (
                    <div className="flex flex-col gap-1.5 text-xs text-muted">
                      {ask.spec.target ? (
                        <label className="flex items-center gap-2">
                          <input
                            type="checkbox"
                            className="size-4 accent-[var(--color-accent)]"
                            checked={heatmapOn(ask.spec)}
                            onChange={(e) => {
                              change(i, withHeatmap(ask.spec, e.target.checked));
                            }}
                          />
                          Draw a heatmap for “{ask.spec.target}” <span className="text-muted">(off: boxes only)</span>
                        </label>
                      ) : null}
                      {showsAlertControl(ask.spec, ask.savedAlert) ? (
                        <label className="flex items-center gap-2">
                          <input
                            type="checkbox"
                            className="size-4 accent-[var(--color-accent)]"
                            checked={ask.spec.alert !== null}
                            onChange={(e) => {
                              setAsks((list) => list.map((a, j) => (j === i ? toggleAlert(a, e.target.checked) : a)));
                            }}
                          />
                          Suggest an alert {alertCondition(ask.spec.alert ?? ask.savedAlert ?? SUGGESTED_ALERT)}{" "}
                          <span className="text-muted">(whoever uses the template can still leave it off)</span>
                        </label>
                      ) : null}
                    </div>
                  ) : null}
                </li>
              ))}
            </ol>
          )}
          {errors.asks ? (
            <p role="alert" className="text-sm text-alert-fg">
              {errors.asks}
            </p>
          ) : null}
          {full ? (
            <p className="text-xs text-muted">A template holds at most {MAX_TEMPLATE_ASKS} questions.</p>
          ) : (
            <div data-add-ask>
              <AddAsk
                label="Add a question"
                saveLabel="Add to the template"
                disabled={busy}
                onSave={(question, spec) => {
                  setAsks((list) => [...list, { question, spec }]);
                  setErrors((e) => ({ ...e, asks: undefined }));
                  return Promise.resolve();
                }}
              />
            </div>
          )}
        </section>

        {errors.form ? (
          <ProblemAlert title="The template was not saved">
            <p>{errors.form}</p>
          </ProblemAlert>
        ) : null}

        <div className="flex flex-wrap justify-end gap-3">
          <Button variant="ghost" disabled={busy} onClick={onClose}>
            Cancel
          </Button>
          <Button
            writes
            disabled={busy}
            onClick={() => {
              void save();
            }}
          >
            {busy ? "Saving…" : existing ? "Save changes" : `Save the template (${questionCount(asks.length)})`}
          </Button>
        </div>
      </div>
    </Modal>
  );
}
