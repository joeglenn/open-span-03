import { CircleAlert, CircleCheck, Globe, Link2, TriangleAlert } from "lucide-react";
import { useEffect, useState } from "react";

import { cn } from "@/lib/utils";

import { linkProblemText, rateLimitedText, sizeText } from "./linkAdvice";
import type { LinkCheckState } from "./useLinkCheck";

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col gap-0.5">
      <dt className="text-xs text-muted">{label}</dt>
      <dd className="min-w-0 text-sm text-text">{children}</dd>
    </div>
  );
}

/**
 * What a pasted link is, from `POST /streams/resolve-check`: direct stream or a page that is
 * looked up, its title, live or not, the picture size, or the problem as a sentence with what
 * to do. The video address a page leads to is never in the response, so never here.
 */
export function LinkPreview({ state, className }: { state: LinkCheckState; className?: string }) {
  if (state.kind === "idle") return null;
  const shell = "flex flex-col gap-3 rounded-md border px-4 py-3 text-sm";

  if (state.kind === "checking") {
    return (
      <div role="status" className={cn(shell, "border-border bg-surface-0 text-muted", className)} data-testid="link-preview" data-state="checking">
        <p className="flex items-center gap-2">
          <Globe aria-hidden="true" className="size-4 animate-pulse" /> Checking the link…
        </p>
      </div>
    );
  }
  if (state.kind === "limited") return <Limited state={state} className={cn(shell, className)} />;
  if (state.kind === "invalid") {
    return (
      <div role="alert" className={cn(shell, "border-alert/50 bg-alert-soft", className)} data-testid="link-preview" data-state="invalid">
        <p className="flex items-start gap-2 text-text">
          <CircleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-alert-fg" />
          <span>{state.message}</span>
        </p>
      </div>
    );
  }
  if (state.kind === "unavailable") {
    return (
      <div role="status" className={cn(shell, "border-border-strong bg-surface-0", className)} data-testid="link-preview" data-state="unavailable">
        <p className="flex items-start gap-2 text-text">
          <TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-unsure-fg" />
          <span>
            The link could not be checked ({state.message}). You can still add it; it is looked at when it connects, and its health shows
            what is wrong if it cannot be watched.
          </span>
        </p>
      </div>
    );
  }

  const r = state.result;
  const size = sizeText(r.width, r.height);
  if (!r.ok && r.problem) {
    const text = linkProblemText(r.problem);
    return (
      <div role="alert" className={cn(shell, "border-alert/50 bg-alert-soft", className)} data-testid="link-preview" data-state="problem" data-code={r.problem.code}>
        <p className="flex items-start gap-2 font-medium text-text">
          <CircleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-alert-fg" />
          <span data-testid="link-problem">{text.sentence}</span>
        </p>
        <p className="pl-6 text-muted" data-testid="link-todo">
          {text.todo}
        </p>
        {r.title ? <p className="pl-6 text-muted">It looks like: {r.title}</p> : null}
        {r.problem.raw ? (
          <details className="pl-6 text-xs text-muted">
            <summary className="cursor-pointer select-none">Details</summary>
            <p className="mt-1 max-h-24 overflow-y-auto font-mono break-all" data-testid="link-raw">
              {r.problem.raw}
            </p>
          </details>
        ) : null}
      </div>
    );
  }
  const live = r.live === true ? "Live now" : r.live === false ? "Not live: a recording" : "Live or not: cannot be told from a direct link";
  return (
    <div role="status" className={cn(shell, "border-border-strong bg-surface-0", className)} data-testid="link-preview" data-state="ok" data-link-kind={r.link_kind ?? ""}>
      <p className="flex items-start gap-2 font-medium text-text">
        <CircleCheck aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-yes-fg" />
        <span className="min-w-0 break-words" data-testid="link-title">
          {r.title ?? (r.link_kind === "resolved" ? "A live page" : "A direct stream")}
        </span>
      </p>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-2 pl-6 sm:grid-cols-4">
        <Fact label="What it is">
          {r.link_kind === "resolved" ? (
            <span data-testid="link-kind">Page, looked up{r.extractor ? ` (${r.extractor})` : ""}</span>
          ) : (
            <span data-testid="link-kind">Direct stream</span>
          )}
        </Fact>
        <Fact label="Live">
          <span data-testid="link-live">{live}</span>
        </Fact>
        <Fact label="Picture">{size ?? "size not read"}</Fact>
        <Fact label="Checked">just now</Fact>
      </dl>
      {r.link_kind === "resolved" ? (
        <p className="flex items-start gap-2 pl-6 text-xs text-muted">
          <Link2 aria-hidden="true" className="mt-0.5 size-3.5 shrink-0" />
          <span>Only the link you pasted is stored. The video address behind the page changes every few hours; Open-Span-03 looks it up again by itself.</span>
        </p>
      ) : null}
    </div>
  );
}

function Limited({ state, className }: { state: Extract<LinkCheckState, { kind: "limited" }>; className: string }) {
  const [left, setLeft] = useState(state.retryAfterS === undefined ? 0 : Math.ceil(state.retryAfterS));
  useEffect(() => {
    if (left <= 0) return;
    const t = window.setTimeout(() => {
      setLeft((n) => n - 1);
    }, 1000);
    return () => {
      window.clearTimeout(t);
    };
  }, [left]);
  return (
    <div role="status" className={cn(className, "border-border-strong bg-surface-0")} data-testid="link-preview" data-state="limited">
      <p className="flex items-start gap-2 text-text">
        <TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-unsure-fg" />
        <span data-testid="link-limited">{left > 0 ? rateLimitedText(left) : "You can check again now."}</span>
      </p>
    </div>
  );
}
