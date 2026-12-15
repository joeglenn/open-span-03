import { Archive, ArrowDown, ArrowUp, Crosshair, Ellipsis, SlidersHorizontal, Trash2 } from "lucide-react";
import { DropdownMenu } from "radix-ui";

import { AnswerChip, type Answer } from "@/components/AnswerChip";
import { READ_ONLY_REASON, useReadOnly } from "@/components/ui/read-only";
import { cn } from "@/lib/utils";

import { formatNoReading } from "./format";
import { Sparkline } from "./Sparkline";

/** Both counts of a count ask with a detector, as text; `drives` says which sets the state. */
export type CountSourcesView = {
  detector: string | null;
  model: string | null;
  drives: "detector" | "model";
  /** Why (tooltip): the ask's setting, or the fallback when no fresh detector count exists. */
  note: string;
};

export type AskCardProps = {
  question: string;
  /** 1-9: Shift and this digit toggle this ask. */
  index: number;
  answer: { tone: Answer; text: string; confidence: number } | null;
  /**
   * The ask's state is `unknown`: seconds without a clear reading. It is not an error and
   * not "cannot tell": the card says how long nothing clear came in.
   */
  noReadingS?: number | null;
  /** Shown instead of an answer while there is none. */
  waitingLabel?: string;
  sparkline: number[];
  /** Measured answers per second. */
  rate: number;
  target: string | null;
  /** Whether a perception service is set up: without one an ask cannot locate anything. Default true. */
  canLocate?: boolean;
  /** Count asks with a detector: both counts and which drives the state. */
  counts?: CountSourcesView | null;
  enabled: boolean;
  /** Inference paused: the answer is the last one known, not a live one. */
  stale?: boolean;
  onToggle: (enabled: boolean) => void;
  onEdit: () => void;
  onDelete: () => void;
  /** Soft remove: the ask stops, its readings and events stay. */
  onArchive?: (() => void) | undefined;
  onMoveUp?: (() => void) | undefined;
  onMoveDown?: (() => void) | undefined;
};

const menuItem =
  "flex h-8 cursor-default items-center gap-2 rounded-md px-2 text-sm text-text outline-none select-none data-[disabled]:opacity-50 data-[highlighted]:bg-surface-2 [&_svg]:size-4 [&_svg]:text-muted";

/** One ask: the question, its answer (loud), and how it is being checked (quiet). */
export function AskCard({
  question,
  index,
  answer,
  noReadingS = null,
  waitingLabel = "Waiting",
  sparkline,
  rate,
  target,
  canLocate = true,
  counts = null,
  enabled,
  stale = false,
  onToggle,
  onEdit,
  onDelete,
  onArchive,
  onMoveUp,
  onMoveDown,
}: AskCardProps) {
  const readOnly = useReadOnly();
  const switchId = `ask-enabled-${index}`;
  return (
    <article
      aria-label={question}
      data-enabled={enabled}
      className={cn(
        "flex flex-col gap-3 rounded-lg border border-border bg-surface-1 p-4",
        "transition-colors duration-fast ease-out",
        !enabled && "bg-surface-0",
      )}
    >
      <div className="flex items-start gap-3">
        <kbd
          title={`Press Shift+${String(index)} to turn this ask ${enabled ? "off" : "on"}`}
          className="mt-0.5 inline-flex size-6 shrink-0 items-center justify-center rounded-md border border-border font-mono text-xs text-muted tabular-nums"
        >
          {index}
        </kbd>
        <h3 className={cn("min-w-0 flex-1 text-sm leading-6 font-medium", enabled ? "text-text" : "text-muted")} title={question}>
          <span className="line-clamp-2">{question}</span>
        </h3>
        <div className="shrink-0" aria-live="off" title={stale ? "Last answer; not live" : undefined}>
          {!enabled ? (
            <span className="inline-flex h-8 items-center rounded-md border border-dashed border-border px-2.5 text-xs font-medium tracking-wide text-muted uppercase">
              Off
            </span>
          ) : noReadingS !== null ? (
            <span
              data-testid="no-reading"
              title="Nothing clear has come in for this ask for a while. The state returns with the next clear reading; nothing is wrong."
              className="inline-flex h-8 items-center rounded-md border border-dashed border-border-strong px-2.5 text-xs font-medium text-text"
            >
              No clear reading for {formatNoReading(noReadingS)}
            </span>
          ) : answer ? (
            <AnswerChip answer={answer.tone} value={answer.text} confidence={answer.confidence} />
          ) : (
            <span className="inline-flex h-8 items-center rounded-md border border-dashed border-border px-2.5 text-xs font-medium text-muted">
              {waitingLabel}…
            </span>
          )}
        </div>
      </div>
      <div className="flex items-center gap-3 pl-9 text-xs text-muted">
        <Sparkline values={enabled ? sparkline : []} />
        <span className="font-mono tabular-nums" title="Answers per second, measured">
          {enabled && rate > 0 ? `${rate.toFixed(1)}/s` : "–/s"}
        </span>
        <span className="ml-auto flex shrink-0 items-center gap-1">
          <label htmlFor={switchId} className="sr-only">
            Ask on
          </label>
          <input
            id={switchId}
            type="checkbox"
            role="switch"
            checked={enabled}
            disabled={readOnly}
            title={readOnly ? READ_ONLY_REASON : undefined}
            onChange={(e) => {
              onToggle(e.target.checked);
            }}
            className={cn(
              "relative h-5 w-9 shrink-0 cursor-pointer appearance-none rounded-full border border-border-strong bg-surface-2",
              "transition-colors duration-fast ease-out checked:border-accent checked:bg-accent",
              "before:absolute before:top-0.5 before:left-0.5 before:size-3.5 before:rounded-full before:bg-muted before:transition-transform before:duration-fast",
              "checked:before:translate-x-4 checked:before:bg-accent-contrast",
            )}
          />
          <DropdownMenu.Root modal={false}>
            <DropdownMenu.Trigger
              aria-label={`More for “${question}”`}
              className="inline-flex size-8 items-center justify-center rounded-md text-muted hover:bg-surface-2 hover:text-text data-[state=open]:bg-surface-2"
            >
              <Ellipsis aria-hidden="true" className="size-4" />
            </DropdownMenu.Trigger>
            <DropdownMenu.Portal>
              <DropdownMenu.Content
                align="end"
                sideOffset={4}
                className="z-50 min-w-44 rounded-md border border-border bg-surface-1 p-1 text-text"
              >
                <DropdownMenu.Item className={menuItem} disabled={readOnly} onSelect={onEdit}>
                  <SlidersHorizontal aria-hidden="true" /> Edit in Advanced
                </DropdownMenu.Item>
                <DropdownMenu.Item className={menuItem} disabled={!onMoveUp || readOnly} onSelect={onMoveUp}>
                  <ArrowUp aria-hidden="true" /> Move up
                </DropdownMenu.Item>
                <DropdownMenu.Item className={menuItem} disabled={!onMoveDown || readOnly} onSelect={onMoveDown}>
                  <ArrowDown aria-hidden="true" /> Move down
                </DropdownMenu.Item>
                <DropdownMenu.Separator className="my-1 h-px bg-border" />
                {onArchive ? (
                  <DropdownMenu.Item className={menuItem} disabled={readOnly} onSelect={onArchive}>
                    <Archive aria-hidden="true" /> Archive
                  </DropdownMenu.Item>
                ) : null}
                <DropdownMenu.Item className={cn(menuItem, "text-alert-fg [&_svg]:text-alert-fg")} disabled={readOnly} onSelect={onDelete}>
                  <Trash2 aria-hidden="true" /> Delete
                </DropdownMenu.Item>
              </DropdownMenu.Content>
            </DropdownMenu.Portal>
          </DropdownMenu.Root>
        </span>
      </div>
      {target || counts ? (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 pl-9 text-xs text-muted" data-testid="ask-locates">
          {target && canLocate ? (
            <span className="inline-flex min-w-0 items-start gap-1" title={`Locates “${target}”`}>
              <Crosshair aria-hidden="true" className="mt-px size-3.5 shrink-0" />
              <span className="sr-only">locates </span>
              <span className="break-words">{target}</span>
            </span>
          ) : null}
          {target && !canLocate ? (
            <span className="inline-flex min-w-0 items-start gap-1" data-testid="ask-cannot-locate" title="Boxes and heatmaps need the perception service">
              <Crosshair aria-hidden="true" className="mt-px size-3.5 shrink-0" />
              <span className="break-words">No boxes for “{target}”: no perception service is set up</span>
            </span>
          ) : null}
          {counts && enabled ? <CountSources counts={counts} /> : null}
        </div>
      ) : null}
    </article>
  );
}

/**
 * Two counts side by side for a count ask with a detector: the detector's and the fast
 * model's, with which one drives the ask's state marked in words (not by colour).
 */
function CountSources({ counts }: { counts: CountSourcesView }) {
  const item = (name: string, value: string, drives: boolean) => (
    <span
      className={cn(
        "inline-flex h-6 items-center gap-1 rounded-md border px-1.5 font-mono tabular-nums",
        drives ? "border-border-strong text-text" : "border-border text-muted",
      )}
    >
      <span className="font-sans">{name}</span>
      <span className="font-semibold">{value}</span>
      {drives ? <span className="font-sans font-medium">· drives state</span> : null}
    </span>
  );
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5" data-testid="count-sources" title={counts.note}>
      {item("Detector", counts.detector ?? "–", counts.drives === "detector")}
      {item("Model", counts.model ?? "–", counts.drives === "model")}
    </span>
  );
}
