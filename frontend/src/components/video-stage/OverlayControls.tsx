import { ChevronDown, Layers } from "lucide-react";
import { DropdownMenu } from "radix-ui";
import { useEffect, useId, useRef, useState } from "react";

import { cn } from "@/lib/utils";

import { fitChips } from "./chips";
import { MAGMA_GRADIENT } from "./heatmap";
import { TRACK_COLORS } from "./localization";

export type OverlayToggle = { id: string; label: string; on: boolean };
/** Where the boxes on screen come from (beat `loc[].source`). */
export type BoxSource = "detector" | "heatmap";

/**
 * The width of the chip row and of every chip, measured in a hidden copy of the row; both
 * are watched, so a resize or a new label measures again.
 */
function useChipRow() {
  const rowRef = useRef<HTMLDivElement>(null);
  const measureRef = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState<{ width: number; widths: number[] }>({ width: 0, widths: [] });
  useEffect(() => {
    const row = rowRef.current;
    const measure = measureRef.current;
    if (!row || !measure || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      setSize({ width: row.clientWidth, widths: Array.from(measure.children, (c) => (c as HTMLElement).offsetWidth) });
    });
    observer.observe(row);
    observer.observe(measure);
    return () => {
      observer.disconnect();
    };
  }, []);
  return { rowRef, measureRef, ...size };
}

const menuItem =
  "flex h-8 cursor-default items-center gap-2 rounded-md px-2 text-sm text-text outline-none select-none data-[highlighted]:bg-surface-2";

/**
 * The overlay toolbar under the stage: one toggle per ask that locates something (on one
 * row; what does not fit goes in a "More" menu), a legend for the heatmap colours and the
 * boxes on screen, and the opacity slider.
 */
export function OverlayControls({
  toggles,
  onToggle,
  opacity,
  onOpacity,
  sources = [],
  className,
}: {
  toggles: OverlayToggle[];
  onToggle: (id: string, on: boolean) => void;
  opacity: number;
  onOpacity: (opacity: number) => void;
  /** Sources of the boxes drawn right now; the legend names them. */
  sources?: BoxSource[];
  className?: string;
}) {
  const sliderId = useId();
  const { rowRef, measureRef, width, widths } = useChipRow();
  const shown = fitChips(widths.length === toggles.length ? widths : toggles.map(() => 0), width);
  const inline = toggles.slice(0, shown);
  const more = toggles.slice(shown);
  const moreOn = more.filter((t) => t.on).length;
  const tracked = sources.includes("detector");
  const fromHeatmap = sources.includes("heatmap");
  return (
    <div
      role="group"
      aria-label="Overlay"
      className={cn("flex flex-wrap items-center gap-x-6 gap-y-2 text-xs text-muted", className)}
    >
      <div className="flex min-w-0 flex-[1_1_20rem] items-center gap-3">
        <span className="inline-flex shrink-0 items-center gap-2 font-medium text-text">
          <Layers aria-hidden="true" className="size-4 text-muted" />
          Overlay
        </span>
        <div ref={rowRef} className="relative flex min-w-0 flex-1 items-center gap-2 overflow-hidden" data-testid="overlay-toggles">
          <div ref={measureRef} aria-hidden="true" className="pointer-events-none invisible absolute top-0 left-0 flex gap-2 whitespace-nowrap">
            {toggles.map((t) => (
              <span key={t.id} className="inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-xs font-medium">
                <span>●</span>
                <span className="max-w-28 truncate">{t.label}</span>
              </span>
            ))}
          </div>
          {toggles.length ? (
            <>
              <ul className="flex shrink-0 flex-nowrap items-center gap-2" aria-label="Show overlay for">
                {inline.map((t) => (
                  <li key={t.id}>
                    <label
                      className={cn(
                        "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-full border px-2.5 text-xs font-medium",
                        "transition-colors duration-fast ease-out has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-focus",
                        t.on ? "border-accent/60 bg-accent-soft text-text" : "border-border text-muted hover:text-text",
                      )}
                    >
                      <input
                        type="checkbox"
                        className="sr-only"
                        checked={t.on}
                        onChange={(e) => {
                          onToggle(t.id, e.target.checked);
                        }}
                      />
                      <span aria-hidden="true">{t.on ? "●" : "○"}</span>
                      <span className="max-w-28 truncate" title={t.label}>
                        {t.label}
                      </span>
                    </label>
                  </li>
                ))}
              </ul>
              {more.length ? (
                <DropdownMenu.Root modal={false}>
                  <DropdownMenu.Trigger
                    aria-label={`${String(more.length)} more overlays${moreOn ? `, ${String(moreOn)} shown` : ""}`}
                    className="inline-flex h-7 shrink-0 items-center gap-1 rounded-full border border-border px-2.5 text-xs font-medium text-muted hover:text-text data-[state=open]:bg-surface-2"
                  >
                    More ({more.length})
                    <ChevronDown aria-hidden="true" className="size-3.5" />
                  </DropdownMenu.Trigger>
                  <DropdownMenu.Portal>
                    <DropdownMenu.Content
                      align="start"
                      sideOffset={4}
                      className="z-50 max-h-80 min-w-56 overflow-y-auto rounded-md border border-border bg-surface-1 p-1 text-text"
                    >
                      {more.map((t) => (
                        <DropdownMenu.CheckboxItem
                          key={t.id}
                          checked={t.on}
                          onSelect={(e) => {
                            e.preventDefault();
                          }}
                          onCheckedChange={(on) => {
                            onToggle(t.id, on);
                          }}
                          className={menuItem}
                        >
                          <span aria-hidden="true" className="w-3 text-accent">
                            {t.on ? "●" : "○"}
                          </span>
                          <span className="max-w-64 truncate" title={t.label}>
                            {t.label}
                          </span>
                        </DropdownMenu.CheckboxItem>
                      ))}
                    </DropdownMenu.Content>
                  </DropdownMenu.Portal>
                </DropdownMenu.Root>
              ) : null}
            </>
          ) : (
            <span>No ask locates anything yet.</span>
          )}
        </div>
      </div>
      <div className="flex min-w-0 flex-wrap items-center gap-x-6 gap-y-2">
        <span className="inline-flex items-center gap-2" data-testid="overlay-legend">
          <span title="Heatmap: where the target is likely">Low</span>
          <span aria-hidden="true" className="h-2 w-16 rounded-full" style={{ backgroundImage: MAGMA_GRADIENT }} />
          <span>High</span>
          {tracked ? (
            <>
              <span aria-hidden="true" className="ml-2 inline-flex gap-0.5">
                {TRACK_COLORS.slice(0, 3).map((c) => (
                  <span key={c} className="inline-block size-2.5 rounded-sm border-2" style={{ borderColor: c }} />
                ))}
              </span>
              <span title="Boxes from the detector; #n is the tracked object, the same number for the same object">
                Detector, #n = object
              </span>
            </>
          ) : null}
          {fromHeatmap ? (
            <>
              <span aria-hidden="true" className="ml-2 inline-block size-3 rounded-sm border-2 border-dashed border-accent" />
              <span title="Boxes around the hot parts of the heatmap (no detector)">Box from heatmap</span>
            </>
          ) : null}
          {!tracked && !fromHeatmap ? (
            <>
              <span aria-hidden="true" className="ml-2 inline-block size-3 rounded-sm border-2 border-accent" />
              <span>Located box</span>
            </>
          ) : null}
        </span>
        <span className="inline-flex items-center gap-2">
          <label htmlFor={sliderId}>Opacity</label>
          <input
            id={sliderId}
            type="range"
            min={0}
            max={100}
            step={5}
            value={Math.round(opacity * 100)}
            aria-valuetext={`${Math.round(opacity * 100)} percent`}
            onChange={(e) => {
              onOpacity(Number(e.target.value) / 100);
            }}
            className="h-1 w-20 cursor-pointer accent-accent"
          />
          <span className="w-9 font-mono text-text tabular-nums">{Math.round(opacity * 100)}%</span>
        </span>
      </div>
    </div>
  );
}
