import type { ComponentProps } from "react";

import { cn } from "@/lib/utils";

import { READ_ONLY_REASON, useReadOnly } from "./read-only";

/** An on/off switch: a native checkbox with `role="switch"`, so keyboard and forms just work. */
export function Switch({ className, writes = false, disabled, title, ...props }: Omit<ComponentProps<"input">, "type" | "role"> & { writes?: boolean }) {
  const readOnly = useReadOnly() && writes;
  return (
    <input
      disabled={readOnly || disabled}
      title={readOnly ? READ_ONLY_REASON : title}
      type="checkbox"
      role="switch"
      className={cn(
        "relative h-5 w-9 shrink-0 cursor-pointer appearance-none rounded-full border border-border-strong bg-surface-2",
        "transition-colors duration-fast ease-out checked:border-accent checked:bg-accent",
        "before:absolute before:top-0.5 before:left-0.5 before:size-3.5 before:rounded-full before:bg-muted before:transition-transform before:duration-fast",
        "checked:before:translate-x-4 checked:before:bg-accent-contrast",
        "disabled:cursor-not-allowed disabled:opacity-50",
        className,
      )}
      {...props}
    />
  );
}
