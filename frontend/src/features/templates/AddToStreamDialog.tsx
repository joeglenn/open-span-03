import { useCallback, useId, useState } from "react";
import { useNavigate } from "react-router";

import { ProblemAlert } from "@/components/ProblemAlert";
import { LoadingState, ErrorState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { Modal } from "@/components/ui/modal";
import { Select } from "@/components/ui/select";
import { api } from "@/lib/api/client";
import { describeError } from "@/lib/api/messages";
import { useApi } from "@/lib/api/useApi";
import type { CameraTemplate, CameraTemplateApplied } from "@/lib/api/types";

import { AskChoice } from "./AskChoice";
import { allPicked, picksBody, type AskPick } from "./askPicks";
import { describeTemplateProblem, questionCount } from "./cameraTemplates";

/**
 * "Add to a stream": the template's questions go onto a stream that is already there. A question
 * the stream already asks (same words) is skipped and said so. All or nothing: over the limit of
 * asks per stream nothing is added.
 */
export function AddToStreamDialog({
  template,
  onClose,
  canLocate = true,
}: {
  template: CameraTemplate;
  onClose: () => void;
  canLocate?: boolean;
}) {
  const id = useId();
  const navigate = useNavigate();
  const load = useCallback((signal: AbortSignal) => api.get("/api/v1/streams", { signal }), []);
  const streams = useApi(load);
  const [chosenStream, setChosenStream] = useState("");
  const [picks, setPicks] = useState<AskPick[]>(() => allPicked(template.asks));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<CameraTemplateApplied | null>(null);
  const chosen = picks.filter((p) => p.use).length;
  const streamList = streams.state === "ready" ? streams.data : [];
  const target = chosenStream !== "" ? chosenStream : (streamList[0]?.id ?? "");

  const add = async () => {
    setBusy(true);
    setError(null);
    try {
      setResult(
        await api.post("/api/v1/camera-templates/{template_id}/apply", {
          path: { template_id: template.id },
          body: {
            stream_id: target,
            asks: picksBody(picks),
            ...(template.updated_at ? { if_updated_at: template.updated_at } : {}),
          },
        }),
      );
    } catch (err) {
      const m = describeTemplateProblem(err) ?? describeError(err);
      setError(`${m.title}${m.detail ? `. ${m.detail}` : ""}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open
      onClose={busy ? () => undefined : onClose}
      labelledBy={`${id}-title`}
      testId="add-to-stream"
      className="m-auto max-h-[calc(100dvh-2rem)] w-[min(40rem,calc(100vw-2rem))] overflow-y-auto rounded-lg border border-border bg-surface-1"
    >
      <div className="flex flex-col gap-5 p-6">
        <div className="flex flex-col gap-1">
          <h2 id={`${id}-title`} className="text-base font-semibold text-text">
            Add “{template.name}” to a stream
          </h2>
          {template.description ? (
            <p className="text-sm text-muted" data-testid="add-to-stream-description">
              {template.description}
            </p>
          ) : null}
          <p className="text-sm text-muted">
            The questions you keep ticked are added to the stream you pick. A question it already asks is left out.
          </p>
        </div>

        {result ? (
          <div className="flex flex-col gap-3" role="status" data-testid="add-to-stream-result">
            <p className="text-sm text-text">
              {result.added.length ? `Added ${questionCount(result.added.length)}.` : "Nothing new to add."}
              {result.skipped.length
                ? ` ${questionCount(result.skipped.length)} left out because the stream already asks ${result.skipped.length === 1 ? "it" : "them"}: ${result.skipped.join("; ")}.`
                : ""}
            </p>
            <div className="flex flex-wrap justify-end gap-3">
              <Button variant="ghost" onClick={onClose} autoFocus>
                Close
              </Button>
              <Button
                variant="secondary"
                onClick={() => {
                  void navigate(`/live/${encodeURIComponent(result.stream.id)}`);
                }}
              >
                Open the stream
              </Button>
            </div>
          </div>
        ) : (
          <>
            {streams.state === "loading" ? (
              <LoadingState label="Loading the streams" />
            ) : streams.state === "error" ? (
              <ErrorState title={describeError(streams.error).title} onRetry={streams.reload}>
                {describeError(streams.error).detail}
              </ErrorState>
            ) : streamList.length === 0 ? (
              <p className="text-sm text-muted" data-testid="no-streams">
                There is no stream yet. Use the template with a camera link instead, and it makes one.
              </p>
            ) : (
              <Field label="Stream">
                {(control) => (
                  <Select
                    {...control}
                    value={target}
                    onChange={(e) => {
                      setChosenStream(e.target.value);
                    }}
                  >
                    {streamList.map((s) => (
                      <option key={s.id} value={s.id}>
                        {s.name}
                      </option>
                    ))}
                  </Select>
                )}
              </Field>
            )}
            <AskChoice asks={template.asks} picks={picks} onChange={setPicks} disabled={busy} canLocate={canLocate} />
            {error ? (
              <ProblemAlert title="Nothing was added">
                <p>{error}</p>
              </ProblemAlert>
            ) : null}
            <div className="flex flex-wrap justify-end gap-3">
              <Button variant="ghost" disabled={busy} onClick={onClose}>
                Cancel
              </Button>
              <Button
                writes
                disabled={busy || chosen === 0 || !target}
                onClick={() => {
                  void add();
                }}
              >
                {busy ? "Adding…" : "Add the questions"}
              </Button>
            </div>
          </>
        )}
      </div>
    </Modal>
  );
}
