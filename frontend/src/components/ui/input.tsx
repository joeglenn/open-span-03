import type { ComponentProps } from "react";

import { cn } from "@/lib/utils";

export function Input({ className, type = "text", ...props }: ComponentProps<"input">) {
  return (
    <input
      data-slot="input"
      type={type}
      className={cn(
        "h-10 w-full min-w-0 rounded-md border border-border-strong bg-surface-0 px-3 text-sm text-text",
        "placeholder:text-muted transition-colors duration-fast ease-out",
        "hover:border-muted focus-visible:border-focus",
        "aria-invalid:border-alert-fg aria-invalid:hover:border-alert-fg",
        "disabled:cursor-not-allowed disabled:opacity-50",
        className,
      )}
      {...props}
    />
  );
}
