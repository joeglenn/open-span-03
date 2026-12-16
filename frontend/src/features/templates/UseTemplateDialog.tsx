import { useId, useRef, useState, type SyntheticEvent } from "react";
import { useNavigate } from "react-router";

import { ProblemAlert } from "@/components/ProblemAlert";
import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { LinkField } from "@/features/webcams/LinkField";
import { useLinkCheck } from "@/features/webcams/useLinkCheck";
import { linkProblemText } from "@/features/webcams/linkAdvice";
import { api, ApiError } from "@/lib/api/client";
import { describeError } from "@/lib/api/messages";
import type { CameraTemplate } from "@/lib/api/types";

import { AskChoice } from "./AskChoice";
import { allPicked, picksBody, type AskPick } from "./askPicks";
import { applyInvalidField, describeTemplateProblem, STREAM_NAME_MAX } from "./cameraTemplates";

const SCHEMES = /^(rtsps?|https?):\/\//i;

/**
 * "Use this template": paste your own stream link, name the stream, keep or leave out asks, and
 * Create. One request makes the stream and its asks together (nothing is half made), then the
 * live page opens. The stream is not started: Start analysing is on that page, so the asks can
 * be looked at first and nothing is sent to a model before you say so. (The public cams'
 * Watch this does start, because that button says watch.)
 */
export function UseTemplateDialog({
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
  const [uri, setUri] = useState("");
  const [name, setName] = useState("");
  const [picks, setPicks] = useState<AskPick[]>(() => allPicked(template.asks));
  const [anyway, setAnyway] = useState(false);
  const [errors, setErrors] = useState<{ uri?: string | undefined; name?: string | undefined; form?: string | undefined }>({});
  const [busy, setBusy] = useState(false);
  const link = useLinkCheck(uri);
  const formRef = useRef<HTMLFormElement>(null);
  const problemShown = link.state.kind === "result" && !link.state.result.ok;
  const chosen = picks.filter((p) => p.use).length;

  const focusField = (field: string) => {
    const el = formRef.current?.elements.namedItem(field);
    if (el instanceof HTMLElement) el.focus();
  };

  const submit = async (event: SyntheticEvent) => {
    event.preventDefault();
    const next: typeof errors = {};
    const u = uri.trim();
    if (!u) next.uri = "Paste the link of your camera.";
    else if (!SCHEMES.test(u)) next.uri = "The link starts with rtsp://, rtsps://, http:// or https://.";
    if (!name.trim()) next.name = "Give the stream a name.";
    if (chosen === 0) next.form = "Tick at least one question.";
    setErrors(next);
    if (Object.keys(next).length) {
      focusField(next.uri ? "uri" : next.name ? "name" : "");
      return;
    }
    setBusy(true);
    // The same check as everywhere a link is pasted (docs/webcams.md): it passes, it could not
    // run (a warning, adding is allowed), or it found a problem (add it anyway to override).
    const checked = await link.ensure();
    if (checked.kind === "invalid") {
      setErrors({ uri: checked.message });
      setBusy(false);
      focusField("uri");
      return;
    }
    if (checked.kind === "result" && !checked.result.ok && !anyway) {
      const text = checked.result.problem ? linkProblemText(checked.result.problem) : null;
      setErrors({ uri: `${text?.sentence ?? "This link cannot be watched right now."} Fix the link, or tick “Add it anyway”.` });
      setBusy(false);
      focusField("uri");
      return;
    }
    try {
      const made = await api.post("/api/v1/camera-templates/{template_id}/apply", {
        path: { template_id: template.id },
        body: { uri: u, name: name.trim(), asks: picksBody(picks), ...(template.updated_at ? { if_updated_at: template.updated_at } : {}) },
      });
      await navigate(`/live/${encodeURIComponent(made.stream.id)}`);
    } catch (err) {
      const known = describeTemplateProblem(err);
      if (err instanceof ApiError && err.code === "resource.conflict" && known?.field === "name") {
        setErrors({ name: "A stream with this name exists already. Pick another name." });
        focusField("name");
      } else if (err instanceof ApiError && err.code === "request.invalid") {
        const m = describeError(err);
        const text = m.detail ?? m.title;
        const where = applyInvalidField(err);
        if (where === "form") {
          setErrors({ form: `${text} Nothing was created.` });
          focusField("uri");
        } else {
          setErrors({ [where]: text });
          focusField(where);
        }
      } else {
        const m = known ?? describeError(err);
        setErrors({ form: `${m.title}${m.detail ? `. ${m.detail}` : ""}` });
        focusField("uri");
      }
      setBusy(false);
    }
  };

  return (
    <Modal
      open
      onClose={busy ? () => undefined : onClose}
      labelledBy={`${id}-title`}
      testId="use-template"
      className="m-auto max-h-[calc(100dvh-2rem)] w-[min(40rem,calc(100vw-2rem))] overflow-y-auto rounded-lg border border-border bg-surface-1"
    >
      <form
        ref={formRef}
        noValidate
        className="flex flex-col gap-5 p-6"
        onSubmit={(e) => {
          void submit(e);
        }}
      >
        <div className="flex flex-col gap-1">
          <h2 id={`${id}-title`} className="text-base font-semibold text-text">
            Use “{template.name}”
          </h2>
          {template.description ? (
            <p className="text-sm text-muted" data-testid="use-template-description">
              {template.description}
            </p>
          ) : null}
          <p className="text-sm text-muted">
            This makes a new stream from your camera&apos;s link, with the questions you keep ticked. It does not start
            watching: you start it on the next page, once you have looked at the questions.
          </p>
        </div>

        <LinkField
          label="Camera address or link"
          name="uri"
          value={uri}
          onChange={(v) => {
            setUri(v);
            setAnyway(false);
            setErrors((e) => ({ ...e, uri: undefined }));
          }}
          state={link.state}
          onCheck={() => {
            void link.checkNow();
          }}
          error={errors.uri}
          hint="An RTSP, HLS or MJPEG address, a YouTube Live link or a webcam page. Stored encrypted and never shown again."
        />
        {problemShown ? (
          <label className="flex items-center gap-3 text-sm text-text">
            <input
              type="checkbox"
              className="size-4"
              checked={anyway}
              onChange={(e) => {
                setAnyway(e.target.checked);
              }}
            />
            <span>
              Add it anyway <span className="text-muted">(it shows this reason until the feed works)</span>
            </span>
          </label>
        ) : null}

        <Field label="Name of the stream" error={errors.name}>
          {(control) => (
            <Input
              {...control}
              name="name"
              value={name}
              maxLength={STREAM_NAME_MAX}
              autoComplete="off"
              placeholder="Front door"
              onChange={(e) => {
                setName(e.target.value);
                setErrors((e) => ({ ...e, name: undefined }));
              }}
            />
          )}
        </Field>

        <AskChoice asks={template.asks} picks={picks} onChange={setPicks} disabled={busy} canLocate={canLocate} />

        {errors.form ? (
          <ProblemAlert title="Nothing was created">
            <p>{errors.form}</p>
          </ProblemAlert>
        ) : null}

        <div className="flex flex-wrap justify-end gap-3">
          <Button variant="ghost" disabled={busy} onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" writes disabled={busy || chosen === 0}>
            {busy ? "Creating…" : "Create the stream"}
          </Button>
        </div>
      </form>
    </Modal>
  );
}
