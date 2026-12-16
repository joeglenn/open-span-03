import { useEffect, useId, useRef } from "react";

import { Button } from "@/components/ui/button";

import type { RemovalNotice } from "./retention";

/**
 * The second, explicit step before a save that removes history (the Watch view's setting and the
 * camera form use the same words, `removalNotice`). It takes the focus when it appears, so a
 * screen reader reads it; Escape or "Go back" returns to the field without saving.
 */
export function RemovalConfirm({
  notice,
  busy,
  onConfirm,
  onCancel,
}: {
  notice: RemovalNotice;
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const id = useId();
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    box.current?.focus();
  }, []);
  return (
    <div
      ref={box}
      role="alertdialog"
      aria-modal="false"
      aria-labelledby={`${id}-title`}
      aria-describedby={`${id}-body`}
      tabIndex={-1}
      data-testid="retention-confirm"
      className="flex flex-col gap-2 rounded-md border border-alert bg-alert-soft p-3 outline-none focus-visible:ring-2 focus-visible:ring-focus"
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          e.stopPropagation();
          onCancel();
        }
      }}
    >
      <p id={`${id}-title`} className="text-sm font-medium text-text">
        {notice.title}
      </p>
      <div id={`${id}-body`} className="flex flex-col gap-1 text-xs text-text">
        <p>{notice.lines[0]}</p>
        <p>{notice.lines[1]}</p>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button type="button" variant="danger" writes disabled={busy} onClick={onConfirm}>
          {busy ? "Saving…" : notice.confirm}
        </Button>
        <Button type="button" variant="secondary" disabled={busy} onClick={onCancel}>
          {notice.cancel}
        </Button>
      </div>
    </div>
  );
}
