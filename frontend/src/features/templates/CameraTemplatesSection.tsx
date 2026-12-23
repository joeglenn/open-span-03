import { LayoutTemplate, Plus } from "lucide-react";
import { useCallback, useId, useState } from "react";

import { RefreshNotice } from "@/app/PageStatus";
import { canLocateFrom, useSystemStatus } from "@/app/useSystemStatus";
import { ProblemAlert } from "@/components/ProblemAlert";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { api } from "@/lib/api/client";
import { describeError } from "@/lib/api/messages";
import { useApi } from "@/lib/api/useApi";
import type { CameraTemplate } from "@/lib/api/types";

import { AddToStreamDialog } from "./AddToStreamDialog";
import { CameraTemplateCard } from "./CameraTemplateCard";
import { copyName, describeTemplateProblem, draftAsks, locatesAnything, type TemplateDraft } from "./cameraTemplates";
import { TemplateEditorDialog } from "./TemplateEditorDialog";
import { UseTemplateDialog } from "./UseTemplateDialog";

type Open =
  | { kind: "use" | "add" | "delete"; template: CameraTemplate }
  | { kind: "edit"; template: CameraTemplate }
  | { kind: "new"; draft: TemplateDraft };

/**
 * The camera templates: sets of questions for a kind of camera view. Use one with your own
 * stream link, add one to a stream you have, or make, copy, edit and delete your own.
 */
export function CameraTemplatesSection() {
  const headingId = useId();
  const load = useCallback((signal: AbortSignal) => api.get("/api/v1/camera-templates", { signal }), []);
  const templates = useApi(load);
  const { reload } = templates;
  const canLocate = canLocateFrom(useSystemStatus());
  const [open, setOpen] = useState<Open | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const names = templates.state === "ready" ? templates.data.map((t) => t.name) : [];

  const close = useCallback(() => {
    setOpen(null);
  }, []);
  const saved = (template: CameraTemplate, verb: string) => {
    setOpen(null);
    setNotice(`${verb} “${template.name}”.`);
    reload();
  };

  return (
    <section aria-labelledby={headingId} className="flex flex-col gap-4" data-testid="camera-templates">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="flex max-w-3xl flex-col gap-1">
          <h2 id={headingId} className="text-base font-semibold text-text">
            Camera templates
          </h2>
          <p className="text-sm text-muted">
            A template is a set of questions for one kind of camera view. Pick one, paste your own camera&apos;s link, and the
            stream is made with those questions. The built-in questions are suggestions: they have not been measured, so check the
            answers on your own camera.
          </p>
        </div>
        <Button
          writes
          variant="secondary"
          onClick={() => {
            setOpen({ kind: "new", draft: { name: "", description: "", asks: [] } });
          }}
        >
          <Plus aria-hidden="true" />
          New template
        </Button>
      </div>

      <p role="status" className={notice ? "text-sm text-text" : "sr-only"} data-testid="template-notice">
        {notice ?? ""}
      </p>

      {templates.state === "ready" && !canLocate && locatesAnything(templates.data) ? (
        <p className="text-sm text-muted" data-testid="perception-note">
          Boxes and heatmaps need the optional perception service, which this install has not set up. The questions work without
          it (docs/perception.md).
        </p>
      ) : null}

      <RefreshNotice of={templates} />
      {templates.state === "loading" ? <LoadingState label="Loading the templates" /> : null}
      {templates.state === "error" ? (
        <ErrorState title={describeError(templates.error).title} onRetry={templates.reload}>
          {describeError(templates.error).detail}
        </ErrorState>
      ) : null}
      {templates.state === "ready" && templates.data.length === 0 ? (
        <EmptyState icon={LayoutTemplate} title="No templates on this server">
          The built-in templates come with the application. If you expect some here, the server may be an older build: check
          the version on the System page.
        </EmptyState>
      ) : null}
      {templates.state === "ready" && templates.data.length > 0 ? (
        <ul className="grid grid-cols-1 gap-6 min-[1100px]:grid-cols-2" aria-label="Camera templates">
          {templates.data.map((template) => (
            <li key={template.id} className="flex min-w-0 flex-col [&>*]:flex-1">
              <CameraTemplateCard
                template={template}
                canLocate={canLocate}
                onUse={() => {
                  setOpen({ kind: "use", template });
                }}
                onAddToStream={() => {
                  setOpen({ kind: "add", template });
                }}
                onDuplicate={() => {
                  setOpen({
                    kind: "new",
                    draft: {
                      name: copyName(template.name, names),
                      description: template.description,
                      asks: draftAsks(template),
                    },
                  });
                }}
                onEdit={() => {
                  setOpen({ kind: "edit", template });
                }}
                onDelete={() => {
                  setOpen({ kind: "delete", template });
                }}
              />
            </li>
          ))}
        </ul>
      ) : null}

      {open?.kind === "use" ? <UseTemplateDialog key={open.template.id} template={open.template} onClose={close} canLocate={canLocate} /> : null}
      {open?.kind === "add" ? <AddToStreamDialog key={open.template.id} template={open.template} onClose={close} canLocate={canLocate} /> : null}
      {open?.kind === "new" ? (
        <TemplateEditorDialog
          initial={open.draft}
          onClose={close}
          onSaved={(t) => {
            saved(t, "Saved");
          }}
        />
      ) : null}
      {open?.kind === "edit" ? (
        <TemplateEditorDialog
          existing={open.template}
          initial={{ name: open.template.name, description: open.template.description, asks: draftAsks(open.template) }}
          onClose={close}
          onSaved={(t) => {
            saved(t, "Saved");
          }}
        />
      ) : null}
      {open?.kind === "delete" ? (
        <DeleteTemplateDialog
          template={open.template}
          onClose={close}
          onDeleted={() => {
            setOpen(null);
            setNotice(`Deleted “${open.template.name}”.`);
            reload();
          }}
        />
      ) : null}
    </section>
  );
}

/** Asks first: a template is gone for good (streams made from it keep their questions). */
export function DeleteTemplateDialog({
  template,
  onClose,
  onDeleted,
}: {
  template: CameraTemplate;
  onClose: () => void;
  onDeleted: () => void;
}) {
  const id = useId();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const remove = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.delete("/api/v1/camera-templates/{template_id}", { path: { template_id: template.id } });
      onDeleted();
    } catch (err) {
      const m = describeTemplateProblem(err) ?? describeError(err);
      setError(`${m.title}${m.detail ? `. ${m.detail}` : ""}`);
      setBusy(false);
    }
  };
  return (
    <Modal
      open
      onClose={busy ? () => undefined : onClose}
      role="alertdialog"
      labelledBy={`${id}-title`}
      describedBy={`${id}-desc`}
      testId="delete-template"
      className="m-auto w-[min(28rem,calc(100vw-2rem))] rounded-lg border border-border bg-surface-1"
    >
      <div className="flex flex-col gap-4 p-6">
        <h2 id={`${id}-title`} className="text-base font-semibold">
          Delete this template?
        </h2>
        <p id={`${id}-desc`} className="text-sm text-muted">
          “{template.name}” is deleted for good. Streams you made from it keep their questions.
        </p>
        {error ? (
          <ProblemAlert title="It was not deleted">
            <p>{error}</p>
          </ProblemAlert>
        ) : null}
        <div className="flex flex-wrap justify-end gap-3">
          <Button variant="ghost" autoFocus onClick={onClose}>
            Keep it
          </Button>
          <Button
            variant="danger"
            writes
            disabled={busy}
            onClick={() => {
              void remove();
            }}
          >
            {busy ? "Deleting…" : "Delete template"}
          </Button>
        </div>
      </div>
    </Modal>
  );
}
