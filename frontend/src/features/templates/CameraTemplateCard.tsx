import { Copy, Pencil, Plus, Trash2, Video } from "lucide-react";
import { useId } from "react";

import { Button } from "@/components/ui/button";
import type { CameraTemplate } from "@/lib/api/types";

import { alertLine, askLine, questionCount, watchSpec } from "./cameraTemplates";

/**
 * One camera template: what view it suits, its questions, and what you can do with it. A
 * built-in one is read-only (duplicate it to change it); your own can be edited and deleted.
 * It says nothing about how well the questions work: they are suggestions.
 */
export function CameraTemplateCard({
  template,
  onUse,
  onAddToStream,
  onDuplicate,
  onEdit,
  onDelete,
  canLocate = true,
}: {
  template: CameraTemplate;
  canLocate?: boolean;
  onUse: () => void;
  onAddToStream: () => void;
  onDuplicate: () => void;
  onEdit: () => void;
  onDelete: () => void;
}) {
  const id = useId();
  return (
    <article
      aria-labelledby={`${id}-name`}
      className="flex min-w-0 flex-col gap-4 rounded-lg border border-border bg-surface-1 p-6"
      data-testid="camera-template"
      data-template={template.id}
      data-builtin={template.builtin ? "true" : "false"}
    >
      <header className="flex flex-col gap-2">
        <p className="text-xs font-medium tracking-wide text-muted uppercase">{template.builtin ? "Built in" : "Yours"}</p>
        <h3 id={`${id}-name`} className="text-lg font-semibold text-text">
          {template.name}
        </h3>
        {template.description ? <p className="text-sm leading-6 text-muted">{template.description}</p> : null}
      </header>

      <section aria-label={`Questions of ${template.name}`} className="flex flex-col gap-2">
        <h4 className="text-sm font-semibold text-text">{questionCount(template.asks.length)}</h4>
        <ul className="flex flex-col gap-2">
          {template.asks.map((ask, i) => {
            const alert = alertLine(watchSpec(ask));
            return (
              <li key={`${ask.question}-${String(i)}`} className="flex flex-col gap-0.5">
                <span className="text-sm text-text">{ask.question}</span>
                <span className="text-xs text-muted">
                  {askLine(ask, canLocate)}
                  {alert ? ` · ${alert.toLowerCase()}` : ""}
                </span>
              </li>
            );
          })}
        </ul>
      </section>

      <footer className="mt-auto flex flex-col gap-3">
        <div className="flex flex-wrap gap-2">
          <Button writes onClick={onUse}>
            <Video aria-hidden="true" />
            Use this template<span className="sr-only">: {template.name}</span>
          </Button>
          <Button writes variant="secondary" onClick={onAddToStream}>
            <Plus aria-hidden="true" />
            Add to a stream<span className="sr-only">: {template.name}</span>
          </Button>
        </div>
        <div className="flex flex-wrap gap-1 border-t border-border pt-3">
          <Button writes size="sm" variant="ghost" onClick={onDuplicate}>
            <Copy aria-hidden="true" />
            {template.builtin ? "Duplicate to edit" : "Duplicate"}
            <span className="sr-only">: {template.name}</span>
          </Button>
          {template.builtin ? null : (
            <>
              <Button writes size="sm" variant="ghost" onClick={onEdit}>
                <Pencil aria-hidden="true" />
                Edit<span className="sr-only">: {template.name}</span>
              </Button>
              <Button writes size="sm" variant="ghost" onClick={onDelete}>
                <Trash2 aria-hidden="true" />
                Delete<span className="sr-only">: {template.name}</span>
              </Button>
            </>
          )}
        </div>
      </footer>
    </article>
  );
}
