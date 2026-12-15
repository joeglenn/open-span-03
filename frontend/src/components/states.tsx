import { Database, TriangleAlert, LoaderCircle, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { DATABASE_AWAY_TITLE } from "@/lib/api/messages";
import { cn } from "@/lib/utils";

function StatePanel({
  icon: Icon,
  iconClassName,
  title,
  children,
  action,
  className,
  role,
}: {
  icon: LucideIcon;
  iconClassName?: string;
  title: string;
  children?: ReactNode;
  action?: ReactNode;
  className?: string;
  role?: "status" | "alert";
}) {
  return (
    <div
      role={role}
      className={cn(
        "flex flex-col items-center justify-center gap-4 rounded-lg border border-dashed border-border px-8 py-16 text-center",
        className,
      )}
    >
      <span className="flex size-12 items-center justify-center rounded-lg border border-border bg-surface-1">
        <Icon aria-hidden="true" className={cn("size-6 text-muted", iconClassName)} />
      </span>
      <div className="flex max-w-md flex-col gap-2">
        <p className="text-base font-semibold text-text">{title}</p>
        {children ? <div className="text-sm leading-6 text-muted">{children}</div> : null}
      </div>
      {action ? <div className="mt-2 flex flex-wrap justify-center gap-3">{action}</div> : null}
    </div>
  );
}

/** Nothing here yet: say what will appear and how to get there. */
export function EmptyState({
  icon,
  title,
  children,
  action,
  className,
}: {
  icon: LucideIcon;
  title: string;
  children?: ReactNode;
  action?: ReactNode;
  className?: string;
}) {
  return (
    <StatePanel icon={icon} title={title} action={action} className={className}>
      {children}
    </StatePanel>
  );
}

export function LoadingState({ label = "Loading", className }: { label?: string; className?: string }) {
  return (
    <div role="status" className={cn("flex items-center justify-center gap-3 py-16 text-sm text-muted", className)}>
      <LoaderCircle aria-hidden="true" className="size-5 animate-spin motion-reduce:animate-none" />
      <span>{label}…</span>
    </div>
  );
}

export function ErrorState({
  title = "This did not load",
  children,
  onRetry,
  className,
}: {
  title?: string;
  children?: ReactNode;
  onRetry?: () => void;
  className?: string;
}) {
  // A database that is not answering is a wait, not a crash: no alarm, and it retries by itself.
  if (title === DATABASE_AWAY_TITLE) {
    return (
      <StatePanel role="status" icon={Database} title="Waiting for the database" className={className} action={onRetry ? <Button variant="secondary" onClick={onRetry}>Try now</Button> : undefined}>
        {children}
      </StatePanel>
    );
  }
  return (
    <StatePanel
      role="alert"
      icon={TriangleAlert}
      iconClassName="text-alert-fg"
      title={title}
      className={className}
      action={
        onRetry ? (
          <Button variant="secondary" onClick={onRetry}>
            Try again
          </Button>
        ) : undefined
      }
    >
      {children}
    </StatePanel>
  );
}
