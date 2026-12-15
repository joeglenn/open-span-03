import { Info } from "lucide-react";

import type { MemorySearch } from "@/lib/api/types";

import { searchNote } from "./searchNote";

/** A quiet note over the results when only the text fallback answered, with the reason. */
export function SearchNote({ data }: { data: MemorySearch }) {
  const note = searchNote(data);
  if (!note) return null;
  return (
    <div role="note" className="flex items-start gap-2 rounded-md border border-border bg-surface-1 px-3 py-2 text-xs text-muted" data-testid="search-method-note">
      <Info aria-hidden="true" className="mt-0.5 size-3.5 shrink-0 text-unsure-fg" />
      <div className="flex min-w-0 flex-col gap-1">
        <p>
          {note.title ? <span className="font-medium text-text">{note.title}. </span> : null}
          {note.body}
        </p>
        {note.reasons.length ? (
          <ul className="list-disc pl-4" data-testid="search-skipped">
            {note.reasons.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        ) : null}
      </div>
    </div>
  );
}
