import { Check, CircleHelp, Minus, TriangleAlert, type LucideIcon } from "lucide-react";

import { cn } from "@/lib/utils";

export type Answer = "yes" | "no" | "unsure" | "alert";

const STYLE: Record<Answer, { label: string; icon: LucideIcon; className: string }> = {
  yes: { label: "Yes", icon: Check, className: "bg-yes-soft text-yes-fg border-yes/50" },
  no: { label: "No", icon: Minus, className: "bg-no-soft text-no-fg border-no/60" },
  unsure: { label: "Unsure", icon: CircleHelp, className: "bg-unsure-soft text-unsure-fg border-unsure/50" },
  alert: { label: "Alert", icon: TriangleAlert, className: "bg-alert-soft text-alert-fg border-alert/60" },
};

/**
 * An answer, loud but never colour-only: every chip has a glyph and a word.
 * `value` replaces the word for counts and categories ("2", "forklift").
 */
export function AnswerChip({
  answer,
  value,
  confidence,
  size = "md",
  className,
}: {
  answer: Answer;
  value?: string | undefined;
  /** 0..1, shown as a whole percentage. */
  confidence?: number | undefined;
  size?: "sm" | "md";
  className?: string;
}) {
  const style = STYLE[answer];
  const Icon = style.icon;
  const text = value ?? style.label;
  const percent = confidence === undefined ? undefined : Math.round(confidence * 100);
  return (
    <span
      data-answer={answer}
      className={cn(
        "inline-flex items-center gap-1.5 rounded-md border font-semibold tracking-wide uppercase",
        size === "md" ? "h-8 px-2.5 text-sm" : "h-6 px-2 text-xs",
        style.className,
        className,
      )}
    >
      <Icon aria-hidden="true" className={size === "md" ? "size-4" : "size-3.5"} strokeWidth={2.5} />
      <span>{text}</span>
      {percent === undefined ? null : (
        <span className="font-mono font-medium tabular-nums">
          <span className="sr-only">, confidence </span>
          {percent}%
        </span>
      )}
    </span>
  );
}
