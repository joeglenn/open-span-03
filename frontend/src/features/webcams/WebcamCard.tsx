import { Eye, Link2, Moon, Sun } from "lucide-react";

import { StatusPill } from "@/components/StatusPill";
import { Button } from "@/components/ui/button";

import { CategoryIcon } from "./CategoryIcon";
import type { Webcam } from "./types";
import { TermsNote } from "./TermsNote";
import { categoryLabel, dayNight, isLocal, localTimeAt } from "./webcams";

/** One public cam: what it shows, where, the time there, its suggested questions, its terms. */
export function WebcamCard({ cam, now, onWatch }: { cam: Webcam; now: number; onWatch: () => void }) {
  const local = localTimeAt(cam.timezone, now);
  const phase = local ? dayNight(local.hour) : null;
  return (
    <article aria-label={cam.title} className="flex min-w-0 flex-col gap-4 rounded-lg border border-border bg-surface-1 p-4" data-testid="webcam" data-id={cam.id} data-terms={cam.terms_status}>
      <div className="flex items-start gap-3">
        <CategoryIcon category={cam.category} />
        <div className="flex min-w-0 flex-col gap-0.5">
          <h3 className="text-sm font-semibold text-text">{cam.title}</h3>
          <p className="text-xs text-muted">{cam.place}</p>
        </div>
      </div>
      <div className="flex min-w-0 flex-col gap-1">
        <div className="flex flex-wrap items-center gap-2 pt-1">
          <span className="rounded-full border border-border px-2 py-0.5 text-xs text-muted">{categoryLabel(cam.category)}</span>
          <span className="inline-flex items-center gap-1 rounded-full border border-border px-2 py-0.5 text-xs text-muted" data-testid="cam-kind">
            <Link2 aria-hidden="true" className="size-3" />
            {cam.link_kind === "resolved" ? "Page link, looked up" : "Direct stream"}
          </span>
          {isLocal(cam) ? (
            <StatusPill tone="idle" className="h-6 px-2">
              <span data-testid="cam-local">Added on this install</span>
            </StatusPill>
          ) : null}
        </div>
        {local ? (
          <p className="flex items-center gap-1.5 pt-1 text-xs text-muted" data-testid="cam-time">
            {phase === "day" ? <Sun aria-hidden="true" className="size-3.5" /> : <Moon aria-hidden="true" className="size-3.5" />}
            <span>
              <span className="font-mono tabular-nums text-text">{local.text}</span> there now, probably {phase === "day" ? "daytime" : "night"}
            </span>
          </p>
        ) : null}
      </div>
      <p className="text-sm text-text">{cam.shows}</p>
      {cam.caveat ? <p className="text-xs text-muted">{cam.caveat}</p> : null}
      {cam.note ? <p className="text-xs text-muted" data-testid="cam-note">{cam.note}</p> : null}
      <div className="flex flex-col gap-1">
        <p className="text-xs font-medium text-muted">Suggested questions</p>
        <ul className="flex flex-col gap-0.5 text-sm text-text">
          {cam.asks.map((a) => (
            <li key={a.question} className="flex gap-2">
              <span aria-hidden="true" className="text-muted">·</span>
              {a.question}
            </li>
          ))}
        </ul>
      </div>
      <TermsNote cam={cam} />
      <div className="mt-auto flex">
        <Button writes onClick={onWatch} aria-label={`Watch this: ${cam.title}`}>
          <Eye aria-hidden="true" /> Watch this
        </Button>
      </div>
    </article>
  );
}
