import { Ellipsis, LayoutTemplate } from "lucide-react";
import { useState } from "react";
import { DropdownMenu } from "radix-ui";

import { useReadOnly } from "@/components/ui/read-only";
import type { Ask } from "@/features/watch/api/types";
import type { CameraTemplate } from "@/lib/api/types";

import { draftFromAsks, MAX_TEMPLATE_ASKS, type TemplateDraft } from "./cameraTemplates";
import { TemplateEditorDialog } from "./TemplateEditorDialog";

const menuItem =
  "flex h-8 cursor-default items-center gap-2 rounded-md px-2 text-sm text-text outline-none select-none data-[disabled]:opacity-50 data-[highlighted]:bg-surface-2 [&_svg]:size-4 [&_svg]:text-muted";

/**
 * A quiet menu beside the Asks heading. One item: save the stream's asks as a template of your
 * own, opened in the template editor to name and trim first.
 */
export function AsksMenu({
  streamName,
  asks,
  onSaved,
}: {
  streamName: string;
  asks: readonly Ask[];
  onSaved: (template: CameraTemplate) => void;
}) {
  const readOnly = useReadOnly();
  const [editing, setEditing] = useState<{ draft: TemplateDraft; cut: number } | null>(null);
  const { draft } = draftFromAsks(streamName, asks);
  return (
    <>
      <DropdownMenu.Root modal={false}>
        <DropdownMenu.Trigger
          aria-label="More about the asks"
          className="inline-flex size-8 items-center justify-center rounded-md text-muted hover:bg-surface-2 hover:text-text data-[state=open]:bg-surface-2"
        >
          <Ellipsis aria-hidden="true" className="size-4" />
        </DropdownMenu.Trigger>
        <DropdownMenu.Portal>
          <DropdownMenu.Content align="start" sideOffset={4} className="z-50 min-w-56 rounded-md border border-border bg-surface-1 p-1 text-text">
            <DropdownMenu.Item
              className={menuItem}
              disabled={readOnly || draft.asks.length === 0}
              onSelect={() => {
                setEditing(draftFromAsks(streamName, asks));
              }}
            >
              <LayoutTemplate aria-hidden="true" /> Save these asks as a template…
            </DropdownMenu.Item>
          </DropdownMenu.Content>
        </DropdownMenu.Portal>
      </DropdownMenu.Root>
      {editing ? (
        <TemplateEditorDialog
          initial={editing.draft}
          notice={editing.cut ? `A template holds at most ${String(MAX_TEMPLATE_ASKS)} questions: the last ${String(editing.cut)} of this stream were left out.` : undefined}
          onClose={() => {
            setEditing(null);
          }}
          onSaved={(template) => {
            setEditing(null);
            onSaved(template);
          }}
        />
      ) : null}
    </>
  );
}
