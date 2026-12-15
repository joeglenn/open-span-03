import { CircleAlert, CircleCheck, Circle, LoaderCircle } from "lucide-react";
import { useEffect, useId, useMemo, useState } from "react";
import { useNavigate } from "react-router";

import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";

import { LinkPreview } from "./LinkPreview";
import { TermsNote } from "./TermsNote";
import type { Webcam } from "./types";
import { useLinkCheck } from "./useLinkCheck";
import { allDone, watchCam, type Progress, type StepState } from "./watchCam";

function Mark({ state }: { state: StepState }) {
  if (state === "done") return <CircleCheck aria-hidden="true" className="size-4 text-yes-fg" />;
  if (state === "failed") return <CircleAlert aria-hidden="true" className="size-4 text-alert-fg" />;
  if (state === "doing") return <LoaderCircle aria-hidden="true" className="size-4 animate-spin text-muted motion-reduce:animate-none" />;
  return <Circle aria-hidden="true" className="size-4 text-muted" />;
}

const WORD: Record<StepState, string> = { waiting: "waiting", doing: "in progress", done: "done", failed: "failed" };

/**
 * "Watch this": what will be created (the camera and the questions you keep ticked), the
 * link's check, then progress step by step. More than one question is asked about first.
 * A failed step is shown as failed: what exists stays, and the failed questions can be tried again.
 */
export function WatchCamDialog({ cam, takenNames, onClose }: { cam: Webcam; takenNames: readonly string[]; onClose: () => void }) {
  const id = useId();
  const navigate = useNavigate();
  const [chosen, setChosen] = useState<boolean[]>(() => cam.asks.map(() => true));
  const [progress, setProgress] = useState<Progress | null>(null);
  const [busy, setBusy] = useState(false);
  const [anyway, setAnyway] = useState(false);
  const link = useLinkCheck(cam.link, { debounceMs: 0 });
  const questions = useMemo(() => cam.asks.filter((_, i) => chosen[i]), [cam.asks, chosen]);
  const { checkNow } = link;
  useEffect(() => {
    void checkNow();
  }, [checkNow]);
  const problem = link.state.kind === "result" && !link.state.result.ok;

  const go = async () => {
    setBusy(true);
    const done = await watchCam(cam, questions, { takenNames, ...(progress ? { existing: progress } : {}), onProgress: setProgress });
    setBusy(false);
    if (allDone(done) && done.stream.id) void navigate(`/live/${encodeURIComponent(done.stream.id)}`);
  };
  // A retry adds only the questions that failed: a done step is skipped by watchCam.
  const failedCount = progress?.asks.filter((a) => a.state === "failed").length ?? 0;
  const streamId = progress?.stream.id;

  return (
    <Modal
      open
      onClose={onClose}
      labelledBy={`${id}-title`}
      testId="watch-cam"
      className="m-auto max-h-[calc(100dvh-2rem)] w-[min(40rem,calc(100vw-2rem))] overflow-y-auto rounded-lg border border-border bg-surface-1"
    >
      <div className="flex flex-col gap-5 p-6">
        <div className="flex flex-col gap-1">
          <h2 id={`${id}-title`} className="text-base font-semibold text-text">
            Watch {cam.title}
          </h2>
          <p className="text-sm text-muted">
            This adds the camera as a stream{questions.length ? ` and ${String(questions.length)} ${questions.length === 1 ? "question" : "questions"}` : ""}, then starts watching. Nothing is
            recorded unless you set that up.
          </p>
        </div>

        {!progress ? (
          <>
            <LinkPreview state={link.state} />
            {problem ? (
              <label className="flex items-center gap-3 text-sm text-text">
                <input type="checkbox" className="size-4" checked={anyway} onChange={(e) => { setAnyway(e.target.checked); }} />
                <span>Add it anyway <span className="text-muted">(it shows this reason until the feed works)</span></span>
              </label>
            ) : null}
            {cam.asks.length > 1 ? (
              <fieldset className="flex flex-col gap-2" data-testid="watch-cam-questions">
                <legend className="mb-1 text-sm font-medium text-text">Questions to add ({questions.length} of {cam.asks.length})</legend>
                {cam.asks.map((a, i) => (
                  <label key={a.question} className="flex items-center gap-3 text-sm text-text">
                    <input
                      type="checkbox"
                      className="size-4"
                      checked={chosen[i] ?? false}
                      onChange={(e) => {
                        setChosen((c) => c.map((v, j) => (j === i ? e.target.checked : v)));
                      }}
                    />
                    {a.question}
                  </label>
                ))}
              </fieldset>
            ) : cam.asks[0] ? (
              <p className="text-sm text-text">Question: {cam.asks[0].question}</p>
            ) : null}
            <TermsNote cam={cam} />
            <p className="text-xs text-muted">This is someone else&apos;s camera: its owner&apos;s terms apply and following them is your responsibility.</p>
          </>
        ) : (
          <ol className="flex flex-col gap-2" aria-label="Progress" data-testid="watch-cam-progress">
            <li className="flex items-start gap-2 text-sm text-text" data-state={progress.stream.state}>
              <Mark state={progress.stream.state} />
              <span>
                Adding the camera{progress.stream.name ? ` “${progress.stream.name}”` : ""}: {WORD[progress.stream.state]}
                {progress.stream.error ? <span className="block text-alert-fg">{progress.stream.error}</span> : null}
              </span>
            </li>
            {progress.asks.map((a) => (
              <li key={a.question} className="flex items-start gap-2 text-sm text-text" data-state={a.state}>
                <Mark state={a.state} />
                <span>
                  Question “{a.question}”: {WORD[a.state]}
                  {a.error ? <span className="block text-alert-fg">{a.error}</span> : null}
                </span>
              </li>
            ))}
            <li className="flex items-start gap-2 text-sm text-text" data-state={progress.start.state}>
              <Mark state={progress.start.state} />
              <span>
                Starting to watch: {WORD[progress.start.state]}
                {progress.start.error ? <span className="block text-alert-fg">{progress.start.error}</span> : null}
              </span>
            </li>
          </ol>
        )}

        {progress && !busy && !allDone(progress) ? (
          <p role="status" className="text-sm text-text" data-testid="watch-cam-partial">
            {streamId ? "The camera was added" : "Nothing was added"}
            {streamId && failedCount ? `, but ${String(failedCount)} ${failedCount === 1 ? "question" : "questions"} could not be added` : ""}
            {streamId && progress.start.state === "failed" ? ", and watching did not start" : ""}.
            {streamId ? " What was added stays." : ""}
          </p>
        ) : null}

        <div className="flex flex-wrap justify-end gap-3">
          <Button variant="ghost" onClick={onClose} disabled={busy}>
            {progress ? "Close" : "Cancel"}
          </Button>
          {streamId && !busy && !allDone(progress) ? (
            <Button variant="secondary" onClick={() => { void navigate(`/live/${encodeURIComponent(streamId)}`); }}>
              Open the stream
            </Button>
          ) : null}
          {!progress || (!busy && !allDone(progress)) ? (
            <Button writes disabled={busy || link.state.kind === "checking" || (problem && !anyway)} onClick={() => { void go(); }}>
              {progress ? "Try again" : "Watch this"}
            </Button>
          ) : null}
        </div>
      </div>
    </Modal>
  );
}
