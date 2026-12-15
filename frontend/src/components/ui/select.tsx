import type { ComponentProps } from "react";

import { cn } from "@/lib/utils";

/** A native select styled like Input (40 px, or 32 px with `size="sm"`). */
export function Select({ className, size = "md", ...props }: Omit<ComponentProps<"select">, "size"> & { size?: "sm" | "md" }) {
  return (
    <select
      className={cn(
        "w-full min-w-0 rounded-md border border-border-strong bg-surface-0 px-3 text-sm text-text",
        "transition-colors duration-fast ease-out hover:border-muted focus-visible:border-focus",
        "aria-invalid:border-alert-fg disabled:cursor-not-allowed disabled:opacity-50",
        size === "sm" ? "h-8 px-2" : "h-10",
        className,
      )}
      {...props}
    />
  );
}
