import { Check, Copy, KeyRound } from "lucide-react";
import { useId, useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";

/**
 * A secret shown once (an API token, a webhook signing secret): copy it now, it is
 * never shown again. Without the clipboard API (plain HTTP) the text is selected for
 * a manual copy.
 */
export function SecretReveal({
  open,
  title,
  secret,
  children,
  onClose,
}: {
  open: boolean;
  title: string;
  secret: string;
  children?: ReactNode;
  onClose: () => void;
}) {
  const id = useId();
  const [copied, setCopied] = useState<"yes" | "select" | null>(null);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(secret);
      setCopied("yes");
    } catch {
      const el = document.getElementById(`${id}-secret`);
      const range = document.createRange();
      if (el) {
        range.selectNodeContents(el);
        window.getSelection()?.removeAllRanges();
        window.getSelection()?.addRange(range);
      }
      setCopied("select");
    }
  };
  return (
    <Modal
      open={open}
      onClose={onClose}
      labelledBy={`${id}-title`}
      describedBy={`${id}-desc`}
      className="m-auto w-[min(36rem,calc(100vw-2rem))] rounded-lg border border-border bg-surface-1"
      testId="secret-reveal"
    >
      <div className="flex flex-col gap-4 p-6">
        <h2 id={`${id}-title`} className="flex items-center gap-2 text-base font-semibold text-text">
          <KeyRound aria-hidden="true" className="size-4 text-muted" /> {title}
        </h2>
        <p id={`${id}-desc`} className="text-sm text-muted">
          Copy it now: it is shown only this once and stored only as a hash or encrypted.
          {children ? <> {children}</> : null}
        </p>
        <code
          id={`${id}-secret`}
          className="rounded-md border border-border bg-surface-0 px-3 py-2 font-mono text-sm break-all text-text select-all"
          data-testid="secret-value"
        >
          {secret}
        </code>
        <p role="status" className="min-h-5 text-sm text-muted">
          {copied === "yes" ? "Copied." : copied === "select" ? "The clipboard is not available here: the text is selected, press Ctrl+C." : ""}
        </p>
        <div className="flex justify-end gap-3">
          <Button
            variant="secondary"
            onClick={() => {
              void copy();
            }}
          >
            {copied === "yes" ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />} Copy
          </Button>
          <Button onClick={onClose}>I have copied it</Button>
        </div>
      </div>
    </Modal>
  );
}
