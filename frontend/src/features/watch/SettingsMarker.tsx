import { Info, TriangleAlert } from "lucide-react";
import { useState } from "react";

import type { SettingsItem } from "@/features/detail/highDetail";
import { cn } from "@/lib/utils";

import { settingsMarkerLabel } from "./settingsMarkerLabel";

/**
 * A small link under the Asks heading when the stream settings (last in the column, below the ask
 * list) hold a note or a problem. It appears and disappears without moving focus or the page; it
 * only acts when it is activated. A polite announcement says it when the first note appears; a
 * problem is already announced by its own alert in the settings.
 */
export function SettingsMarker({ items, onActivate }: { items: readonly SettingsItem[]; onActivate: () => void }) {
  const label = settingsMarkerLabel(items);
  const problem = items.some((i) => i.kind === "problem");
  const [said, setSaid] = useState("");
  const [count, setCount] = useState(0);
  if (items.length !== count) {
    // Adjusted while rendering (no extra pass): said when the count leaves 0, cleared when it returns to 0.
    setCount(items.length);
    if (items.length === 0) setSaid("");
    else if (count === 0 && !problem) setSaid(label ?? "");
  }
  return (
    <>
      <span className="sr-only" aria-live="polite" aria-atomic="true" data-testid="settings-marker-announcer">
        {said}
      </span>
      {label ? (
        <button
          type="button"
          onClick={onActivate}
          data-testid="settings-marker"
          data-count={items.length}
          className={cn(
            "inline-flex w-fit items-center gap-1.5 rounded-md text-xs font-medium underline underline-offset-2",
            "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus",
            problem ? "text-alert-fg" : "text-unsure-fg",
          )}
        >
          {problem ? <TriangleAlert className="size-3.5" aria-hidden="true" /> : <Info className="size-3.5" aria-hidden="true" />}
          {label}
        </button>
      ) : null}
    </>
  );
}
