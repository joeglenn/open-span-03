import { CloudOff, Database, PauseCircle } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router";

import { Button } from "@/components/ui/button";

import type { Loadable } from "@/lib/api/useApi";
import { describeError } from "@/lib/api/messages";

import { inferenceSummary } from "./inference";
import { useOnline } from "./useOnline";
import { useSystemStatus } from "./useSystemStatus";

/** A slim notice under a page header: paused (no inference) or offline. */
export function PageNotice({
  tone,
  title,
  children,
  action,
  testId,
}: {
  tone: "paused" | "offline" | "database";
  title: string;
  children: ReactNode;
  action?: ReactNode;
  testId?: string;
}) {
  const Icon = tone === "paused" ? PauseCircle : tone === "database" ? Database : CloudOff;
  return (
    <div
      role="status"
      className="flex flex-wrap items-center gap-3 rounded-lg border border-unsure/60 bg-surface-1 px-4 py-3 text-sm"
      data-testid={testId ?? `notice-${tone}`}
    >
      <Icon aria-hidden="true" className="size-5 shrink-0 text-unsure-fg" />
      <p className="min-w-0 flex-1 text-muted">
        <span className="font-semibold text-text">{title}.</span> {children}
      </p>
      {action}
    </div>
  );
}

type Loaded = Loadable<unknown> & { reload: () => void };

function errorOf(of: Loaded | undefined) {
  if (of?.state === "error") return of.error;
  return of?.state === "ready" ? of.refreshError : undefined;
}

/** The data on screen stays when a refresh fails; this says that it is not the newest. */
export function RefreshNotice({ of }: { of: Loaded }) {
  if (of.state !== "ready" || !of.refreshError) return null;
  return (
    <PageNotice
      tone="offline"
      testId="notice-refresh"
      title={describeError(of.refreshError).title}
      action={
        <Button size="sm" variant="secondary" onClick={of.reload}>
          Try again
        </Button>
      }
    >
      What is on screen may be out of date.
    </PageNotice>
  );
}

/**
 * The page-wide states every data view shares: this device offline, the page's own data (`of`)
 * not refreshed, or the decision model unavailable (`paused`; what still works is said per page
 * in `pausedText`).
 */
export function PageStatus({ pausedText, of }: { pausedText: string; of?: Loaded }) {
  const online = useOnline();
  const status = useSystemStatus();
  if (!online) {
    return (
      <PageNotice tone="offline" title="This device is offline">
        What is on screen is the last thing loaded; it refreshes by itself when the connection is back.
      </PageNotice>
    );
  }
  if (errorOf(status)?.code === "network.unreachable" || (of?.state === "ready" && of.refreshError?.code === "network.unreachable")) {
    return (
      <PageNotice
        tone="offline"
        title="Cannot reach Open-Span-03"
        action={
          <Button
            size="sm"
            variant="secondary"
            onClick={() => {
              status.reload();
              of?.reload();
            }}
          >
            Try again
          </Button>
        }
      >
        The server did not answer; what is on screen may be out of date.
      </PageNotice>
    );
  }
  if (of?.state === "ready" && of.refreshError) return <RefreshNotice of={of} />;
  const summary = inferenceSummary(status);
  if (summary.label === "Inference not set up") return null; // the shell's banner says it (NoModelNotice)
  if (status.state === "ready" && !status.refreshError && summary.tone === "down") {
    return (
      <PageNotice
        tone="paused"
        title="Inference is unavailable"
        action={
          <Button asChild size="sm" variant="secondary">
            <Link to="/system">Open System</Link>
          </Button>
        }
      >
        {pausedText}
      </PageNotice>
    );
  }
  return null;
}
