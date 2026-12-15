import { useId, useState } from "react";

import { AskCard } from "@/components/ask-card/AskCard";
import { Button } from "@/components/ui/button";
import { useSystemStatus } from "@/app/useSystemStatus";
import { Modal } from "@/components/ui/modal";

import { answerView } from "./answers";
import type { Ask } from "./api/types";
import { DEFAULT_STALE_S, type LiveStore } from "./store/liveStore";
import { countSources, measuredRate, sparklineValues } from "./store/selectors";

const SPARK_POINTS = 40;

/** The ask cards, in their saved order, with the answer in force at `atMs`. */
export function AskList({
  asks,
  store,
  atMs,
  stale,
  staleLabel = "Paused",
  onToggle,
  onEdit,
  onDelete,
  onArchive,
  onMove,
}: {
  asks: Ask[];
  store: LiveStore;
  atMs: number;
  stale: boolean;
  /** What a card without an answer says while no answers come in. */
  staleLabel?: string;
  onToggle: (ask: Ask, enabled: boolean) => void;
  onEdit: (ask: Ask) => void;
  onDelete: (ask: Ask) => void;
  onArchive?: (ask: Ask) => void;
  onMove: (ask: Ask, by: -1 | 1) => void;
}) {
  const [pendingDelete, setPendingDelete] = useState<Ask | null>(null);
  const status = useSystemStatus();
  // Unknown (status not loaded) counts as available: the note appears only when the app says there is none.
  const canLocate = status.state !== "ready" || status.data.endpoints.find((e) => e.name === "perception")?.configured !== false;
  const titleId = useId();
  return (
    <>
      <ol className="flex flex-col gap-3" aria-label="Asks">
        {asks.map((ask, i) => {
          const track = store.track(ask.id);
          const waiting = store.isWaiting(ask.id) && atMs >= store.head;
          const staleS = ask.spec?.aggregate.type === "hysteresis" ? (ask.spec.aggregate.stale_s ?? DEFAULT_STALE_S) : DEFAULT_STALE_S;
          const d = waiting ? undefined : store.at(ask.id, atMs, staleS);
          const view = d ? answerView(ask.spec, d.answer) : null;
          return (
            <li key={ask.id}>
              <AskCard
                question={ask.question}
                index={i + 1}
                noReadingS={d?.noReadingS ?? null}
                answer={view && d ? { ...view, confidence: d.confidence } : null}
                waitingLabel={
                  stale ? staleLabel : waiting && ask.spec?.window_s ? `Filling ${String(ask.spec.window_s)} s window` : "Waiting"
                }
                sparkline={sparklineValues(track, ask.spec, SPARK_POINTS, atMs)}
                rate={stale ? 0 : measuredRate(track)}
                target={ask.spec?.target ?? null}
                canLocate={canLocate}
                counts={countSources(ask.spec, store.countAt(ask.id, atMs), atMs, d?.answer, store.everCounted(ask.id))}
                enabled={ask.enabled}
                stale={stale}
                onToggle={(enabled) => {
                  onToggle(ask, enabled);
                }}
                onEdit={() => {
                  onEdit(ask);
                }}
                onDelete={() => {
                  setPendingDelete(ask);
                }}
                onArchive={
                  onArchive
                    ? () => {
                        onArchive(ask);
                      }
                    : undefined
                }
                onMoveUp={
                  i > 0
                    ? () => {
                        onMove(ask, -1);
                      }
                    : undefined
                }
                onMoveDown={
                  i < asks.length - 1
                    ? () => {
                        onMove(ask, 1);
                      }
                    : undefined
                }
              />
            </li>
          );
        })}
      </ol>
      <Modal
        open={pendingDelete !== null}
        onClose={() => {
          setPendingDelete(null);
        }}
        role="alertdialog"
        labelledBy={titleId}
        describedBy={`${titleId}-desc`}
        className="m-auto w-[min(28rem,calc(100vw-2rem))] rounded-lg border border-border bg-surface-1"
      >
        <div className="flex flex-col gap-4 p-6">
          <h2 id={titleId} className="text-base font-semibold">
            Delete this ask?
          </h2>
          <p id={`${titleId}-desc`} className="text-sm text-muted">
            “{pendingDelete?.question}” stops being asked, and <strong className="font-semibold text-text">its readings and events are erased for good</strong>, from every run of this stream. Nothing brings them back.
            {onArchive ? " To retire it and keep its history, archive it instead." : ""}
          </p>
          <div className="flex flex-wrap justify-end gap-3">
            <Button
              variant="ghost"
              autoFocus
              onClick={() => {
                setPendingDelete(null);
              }}
            >
              Keep it
            </Button>
            {onArchive ? (
              <Button
                variant="secondary"
                onClick={() => {
                  if (pendingDelete) onArchive(pendingDelete);
                  setPendingDelete(null);
                }}
              >
                Archive instead
              </Button>
            ) : null}
            <Button
              variant="danger"
              onClick={() => {
                if (pendingDelete) onDelete(pendingDelete);
                setPendingDelete(null);
              }}
            >
              Delete ask
            </Button>
          </div>
        </div>
      </Modal>
    </>
  );
}
