import { cva, type VariantProps } from "class-variance-authority";
import { Slot } from "radix-ui";
import type { ComponentProps } from "react";

import { cn } from "@/lib/utils";

import { READ_ONLY_REASON, useReadOnly } from "./read-only";

export const buttonVariants = cva(
  [
    "inline-flex shrink-0 items-center justify-center gap-2 rounded-md font-medium whitespace-nowrap select-none",
    "transition-colors duration-fast ease-out",
    "disabled:pointer-events-none disabled:opacity-50 aria-disabled:pointer-events-none aria-disabled:opacity-50",
    "[&_svg]:pointer-events-none [&_svg]:size-4 [&_svg]:shrink-0",
  ],
  {
    variants: {
      variant: {
        primary: "bg-accent text-accent-contrast hover:bg-accent-hover",
        secondary: "border border-border bg-surface-2 text-text hover:border-border-strong",
        ghost: "text-muted hover:bg-surface-2 hover:text-text",
        danger: "bg-alert-fg text-surface-1 hover:bg-alert-fg/90",
      },
      size: {
        sm: "h-8 px-3 text-sm",
        md: "h-10 px-4 text-sm",
        lg: "h-12 px-6 text-base",
        icon: "size-10",
        "icon-sm": "size-8",
      },
    },
    defaultVariants: { variant: "primary", size: "md" },
  },
);

export type ButtonProps = ComponentProps<"button"> &
  VariantProps<typeof buttonVariants> & {
    /** Render the child element (e.g. a link) with button styles. */
    asChild?: boolean;
    /** This button changes something: it is turned off, with the reason, for a read-only sign-in. */
    writes?: boolean;
  };

export function Button({ className, variant, size, asChild = false, type, writes = false, disabled, title, ...props }: ButtonProps) {
  const readOnly = useReadOnly() && writes;
  const Comp = asChild ? Slot.Root : "button";
  return (
    <Comp
      data-slot="button"
      type={asChild ? undefined : (type ?? "button")}
      className={cn(buttonVariants({ variant, size }), className)}
      disabled={readOnly || disabled}
      title={readOnly ? READ_ONLY_REASON : title}
      data-read-only={readOnly ? "" : undefined}
      {...props}
    />
  );
}
