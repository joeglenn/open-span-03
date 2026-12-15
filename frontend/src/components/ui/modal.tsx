import { useEffect, useRef, type ReactNode } from "react";

import { cn } from "@/lib/utils";

/**
 * A modal on the native <dialog>: the browser traps focus, makes the page inert,
 * closes on Escape and puts it in the top layer. No injected <style> elements, so
 * it works under the strict Content-Security-Policy (style-src 'self').
 */
export function Modal({
  open,
  onClose,
  labelledBy,
  describedBy,
  role,
  className,
  children,
  testId,
  id,
}: {
  open: boolean;
  onClose: () => void;
  labelledBy: string;
  describedBy?: string;
  role?: "dialog" | "alertdialog";
  className?: string;
  children: ReactNode;
  testId?: string;
  id?: string;
}) {
  const ref = useRef<HTMLDialogElement>(null);

  // Whatever had focus when the dialog opened gets it back when it closes (or unmounts).
  // Declared before the effect that opens the dialog, so it reads focus before showModal moves it.
  useEffect(() => {
    if (!open) return;
    const opener = document.activeElement;
    return () => {
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
    };
  }, [open]);

  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (open && !dialog.open) {
      if (typeof dialog.showModal === "function") dialog.showModal();
      else dialog.setAttribute("open", "");
    } else if (!open && dialog.open) {
      if (typeof dialog.close === "function") dialog.close();
      else dialog.removeAttribute("open");
    }
  }, [open]);

  return (
    <dialog
      ref={ref}
      id={id}
      role={role === "alertdialog" ? "alertdialog" : undefined}
      aria-labelledby={labelledBy}
      aria-describedby={describedBy}
      data-testid={testId}
      className={cn("bg-transparent p-0 text-text backdrop:bg-overlay", className)}
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
      onClick={(e) => {
        // A click on the backdrop lands on the <dialog> itself.
        if (e.target === e.currentTarget) onClose();
      }}
    >
      {open ? children : null}
    </dialog>
  );
}
