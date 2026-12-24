import { ChevronDown, Film } from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { useLocation } from "react-router";

import { RefreshNotice } from "@/app/PageStatus";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { api } from "@/lib/api/client";
import { describeError } from "@/lib/api/messages";
import { useApi } from "@/lib/api/useApi";
import { cn } from "@/lib/utils";

import { DemoClipCard } from "./DemoClipCard";

export const DEMO_CLIPS_HASH = "#demo-clips";

/**
 * Demo clips: five short public clips with their questions already written, for trying the app
 * with no camera at hand. Kept apart from the camera templates, closed to begin with, and open
 * when the page is reached with `#demo-clips` (the "Try a demo clip" buttons on empty pages).
 * The clips load only once the section is open.
 */
export function DemoClipsSection({ defaultOpen = false }: { defaultOpen?: boolean } = {}) {
  const location = useLocation();
  const wanted = location.hash === DEMO_CLIPS_HASH;
  // Open when reached with the hash or told to; the toggle is the user's word after that.
  const [choice, setChoice] = useState<boolean | null>(null);
  const open = choice ?? (wanted || defaultOpen);
  const headingId = useId();
  const panelId = useId();
  const section = useRef<HTMLElement>(null);

  useEffect(() => {
    if (wanted) section.current?.scrollIntoView({ block: "start" });
  }, [wanted]);

  return (
    <section ref={section} id="demo-clips" aria-labelledby={headingId} className="flex flex-col gap-4 border-t border-border pt-6" data-testid="demo-clips">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex max-w-3xl flex-col gap-1">
          <h2 id={headingId} className="text-base font-semibold text-text">
            Demo clips
          </h2>
          <p className="text-sm text-muted">
            Five short public clips with questions already written, to try Open-Span-03 without a camera. Each clip is
            downloaded to this server once, then run like any video.
          </p>
        </div>
        <button
          type="button"
          aria-expanded={open}
          aria-controls={panelId}
          className="inline-flex h-9 items-center gap-2 rounded-md border border-border bg-surface-2 px-3 text-sm font-medium text-text transition-colors duration-fast ease-out hover:border-border-strong"
          onClick={() => {
            setChoice(!open);
          }}
        >
          <Film aria-hidden="true" className="size-4" />
          {open ? "Hide the demo clips" : "Show the demo clips"}
          <ChevronDown aria-hidden="true" className={cn("size-4 transition-transform duration-fast", open && "rotate-180")} />
        </button>
      </div>
      <div id={panelId} hidden={!open}>
        {open ? <DemoClipList /> : null}
      </div>
    </section>
  );
}

function DemoClipList() {
  const load = useCallback((signal: AbortSignal) => api.get("/api/v1/templates", { signal }), []);
  const clips = useApi(load);
  const { reload } = clips;
  // A finished download changes `clip_available`: read the list again.
  const onChanged = useCallback(() => {
    reload();
  }, [reload]);
  return (
    <div className="flex flex-col gap-4">
      <RefreshNotice of={clips} />
      {clips.state === "loading" ? <LoadingState label="Loading the demo clips" /> : null}
      {clips.state === "error" ? (
        <ErrorState title={describeError(clips.error).title} onRetry={clips.reload}>
          {describeError(clips.error).detail}
        </ErrorState>
      ) : null}
      {clips.state === "ready" && clips.data.length === 0 ? (
        <EmptyState icon={Film} title="No demo clips on this server">
          The demo clips come with the application. If you expect some here, the server may be an older build: check the version on the System page.
        </EmptyState>
      ) : null}
      {clips.state === "ready" && clips.data.length > 0 ? (
        <ul className="grid grid-cols-1 gap-6 min-[1100px]:grid-cols-2" aria-label="Demo clips">
          {clips.data.map((template) => (
            <li key={template.id} className="flex min-w-0 flex-col [&>*]:flex-1">
              <DemoClipCard template={template} onChanged={onChanged} />
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
