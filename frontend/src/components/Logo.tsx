import { cn } from "@/lib/utils";

/** The Open-Span-03 mark: three answer bars, like a decision ribbon at rest. */
export function LogoMark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 32 32" aria-hidden="true" className={cn("size-7", className)}>
      <rect width="32" height="32" rx="8" className="fill-surface-2" />
      <rect x="7" y="9" width="18" height="3" rx="1.5" className="fill-accent" />
      <rect x="7" y="14.5" width="12" height="3" rx="1.5" className="fill-yes" />
      <rect x="7" y="20" width="7" height="3" rx="1.5" className="fill-muted" />
    </svg>
  );
}

export function Logo({ className }: { className?: string }) {
  return (
    <span className={cn("inline-flex items-center gap-2.5 text-text", className)}>
      <LogoMark />
      <span className="text-base font-semibold tracking-tight max-[1359px]:hidden">Open-Span-03</span>
    </span>
  );
}
