import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

export type StatusTone = "ok" | "warn" | "down" | "idle";

const DOT: Record<StatusTone, string> = {
  ok: "bg-yes",
  warn: "bg-unsure",
  down: "bg-alert",
  idle: "bg-no",
};

/** A small status readout: a dot plus words (never the dot alone). */
export function StatusPill({
  tone,
  children,
  title,
  className,
}: {
  tone: StatusTone;
  children: ReactNode;
  title?: string;
  className?: string;
}) {
  return (
    <span
      data-tone={tone}
      title={title}
      className={cn(
        "inline-flex h-8 items-center gap-2 rounded-full border border-border bg-surface-1 px-3 text-xs font-medium text-text",
        className,
      )}
    >
      <span aria-hidden="true" className={cn("size-2 rounded-full", DOT[tone])} />
      <span className="truncate">{children}</span>
    </span>
  );
}
