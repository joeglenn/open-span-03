import { Keyboard, X } from "lucide-react";
import { useId } from "react";

import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { SCOPE_TITLE, SHORTCUTS, type Scope } from "@/lib/shortcuts";

const SCOPES: Scope[] = ["global", "watch", "ribbon"];

function Keys({ labels }: { labels: readonly string[] }) {
  return (
    <span className="flex flex-wrap items-center justify-end gap-x-1.5 gap-y-1">
      {labels.map((label, i) => (
        <span key={label} className="inline-flex items-center gap-1.5">
          {i > 0 ? <span className="text-xs text-muted">or</span> : null}
          <kbd className="inline-flex h-6 min-w-6 items-center justify-center rounded-md border border-border-strong bg-surface-2 px-1.5 font-mono text-xs text-text">
            {label}
          </kbd>
        </span>
      ))}
    </span>
  );
}

/** Every shortcut, read from the same table the key handlers use (lib/shortcuts.ts). */
export function ShortcutsDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const id = useId();
  return (
    <Modal
      open={open}
      onClose={onClose}
      labelledBy={`${id}-title`}
      className="m-auto max-h-[calc(100dvh-2rem)] w-[min(34rem,calc(100vw-2rem))] overflow-y-auto rounded-lg border border-border bg-surface-1"
      testId="shortcuts-dialog"
    >
      <div className="flex flex-col gap-6 p-6">
        <div className="flex items-start justify-between gap-4">
          <div className="flex flex-col gap-1">
            <h2 id={`${id}-title`} className="flex items-center gap-2 text-base font-semibold text-text">
              <Keyboard aria-hidden="true" className="size-4 text-accent" />
              Keyboard shortcuts
            </h2>
            <p className="text-sm text-muted">
              Everything else works with Tab, Enter and Space. <kbd className="font-mono text-xs text-text">Esc</kbd> closes this.
            </p>
          </div>
          <Button size="icon-sm" variant="ghost" aria-label="Close" onClick={onClose}>
            <X aria-hidden="true" />
          </Button>
        </div>
        {SCOPES.map((scope) => (
          <section key={scope} aria-labelledby={`${id}-${scope}`} className="flex flex-col gap-2">
            <div className="flex flex-col gap-0.5">
              <h3 id={`${id}-${scope}`} className="text-sm font-semibold text-text">
                {SCOPE_TITLE[scope].title}
              </h3>
              <p className="text-xs text-muted">{SCOPE_TITLE[scope].note}</p>
            </div>
            <dl className="divide-y divide-border rounded-md border border-border" data-testid={`shortcuts-${scope}`}>
              {SHORTCUTS.filter((s) => s.scope === scope).map((shortcut) => (
                <div key={shortcut.id} className="flex items-center justify-between gap-4 px-3 py-2" data-shortcut={shortcut.id}>
                  <dt className="min-w-0 text-sm text-text">{shortcut.description}</dt>
                  <dd className="shrink-0">
                    <Keys labels={shortcut.bindings.map((b) => b.label)} />
                  </dd>
                </div>
              ))}
            </dl>
          </section>
        ))}
      </div>
    </Modal>
  );
}
