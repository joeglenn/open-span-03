import { HardDrive, Info } from "lucide-react";

import { StatusPill } from "@/components/StatusPill";
import type { SystemStatus } from "@/lib/api/types";

import { diskNoteTitle, diskView, earlierPassLine, emergencyLine, formatBytes, keepRecentLine, marksLine, vectorsView } from "./storage";

/** Free space of the frame volume: calm when ok, a warning before it is full, the server's own sentence for its note. */
export function DiskSection({ status }: { status: SystemStatus }) {
  const s = status.storage;
  if (!s) return null;
  const view = diskView(s);
  const used = s.total_bytes && s.free_bytes !== null && s.free_bytes !== undefined ? 1 - s.free_bytes / s.total_bytes : null;
  return (
    <section aria-labelledby="disk-heading" className="flex flex-col gap-3" data-testid="disk-section" data-level={s.level}>
      <h2 id="disk-heading" className="text-base font-semibold text-text">
        Disk
      </h2>
      <div className="flex flex-col gap-3 rounded-lg border border-border bg-surface-1 p-4">
        <div className="flex flex-wrap items-center gap-3">
          <HardDrive aria-hidden="true" className="size-4 text-muted" />
          <StatusPill tone={view.tone}>
            <span data-testid="disk-state">{view.label}</span>
          </StatusPill>
          <p className="text-sm text-text" data-testid="disk-sentence">
            {view.sentence}
          </p>
        </div>
        {used !== null ? (
          <div
            role="img"
            aria-label={`${String(Math.round(used * 100))} % of ${formatBytes(s.total_bytes)} used`}
            className="h-1.5 w-full overflow-hidden rounded-full bg-surface-2"
          >
            <div className={s.level === "ok" ? "h-full bg-muted" : s.level === "low" ? "h-full bg-unsure-fg" : "h-full bg-alert-fg"} style={{ width: `${String(Math.min(100, Math.round(used * 100)))}%` }} />
          </div>
        ) : null}
        {s.note ? (
          <div role="note" className="flex items-start gap-2 text-sm text-text" data-testid="disk-note" data-code={s.note.code}>
            <Info aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-unsure-fg" />
            <p>
              <span className="font-medium">{diskNoteTitle(s.note.code)}.</span> {s.note.text}
            </p>
          </div>
        ) : null}
        <ul className="flex flex-col gap-1 text-xs text-muted">
          <li>{marksLine(s)}</li>
          <li>{keepRecentLine(s)}</li>
          <li data-testid="disk-emergency">
            {emergencyLine(s)}
          </li>
          {earlierPassLine(s) ? <li data-testid="disk-earlier-pass">{earlierPassLine(s)}</li> : null}
          {s.frames_skipped > 0 ? <li>{String(s.frames_skipped)} frames were not kept for lack of space since the app started.</li> : null}
        </ul>
      </div>
    </section>
  );
}

/** The line under Memory: whether new notes get a vector and how many wait. */
export function MemoryVectorsLine({ status }: { status: SystemStatus }) {
  const v = status.memory_vectors;
  if (!v) return null;
  const view = vectorsView(v);
  return (
    <section aria-labelledby="vectors-heading" className="flex flex-col gap-3" data-testid="memory-vectors">
      <h2 id="vectors-heading" className="text-base font-semibold text-text">
        Memory
      </h2>
      <div className="flex flex-wrap items-center gap-3 rounded-lg border border-border bg-surface-1 p-4">
        <StatusPill tone={view.tone}>
          <span data-testid="vectors-state">{view.label}</span>
        </StatusPill>
        <p className="text-sm text-muted" data-testid="vectors-line">
          {view.line ?? "Every note has a vector."}
          {v.embedder ? <span className="ml-2 font-mono text-xs text-text">{v.embedder}</span> : null}
        </p>
        {v.last_error && view.tone === "warn" ? <p className="w-full text-xs text-muted">Last error: {v.last_error}</p> : null}
      </div>
    </section>
  );
}
