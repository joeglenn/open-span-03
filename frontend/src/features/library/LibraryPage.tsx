import { FileVideo, Library, Trash2, Upload } from "lucide-react";
import { useCallback, useId, useRef, useState, type SyntheticEvent } from "react";
import { Link, useNavigate } from "react-router";

import { Page, PageHeader } from "@/app/PageHeader";
import { RefreshNotice } from "@/app/PageStatus";
import { sectionFor } from "@/app/sections";
import { OnboardingEmpty } from "@/components/OnboardingEmpty";
import { ErrorState, LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { VideoFileField } from "@/components/VideoFileField";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { useWatchApi } from "@/features/watch/api-context";
import type { Stream, Upload as UploadRecord } from "@/features/watch/api/types";
import { ApiError } from "@/lib/api/client";
import { describeError, problemLine } from "@/lib/api/messages";
import { useApi } from "@/lib/api/useApi";

const KIND_LABEL: Record<Stream["kind"], string> = {
  file: "Video file",
  rtsp: "Camera",
  http: "Camera",
  push: "Browser",
  demo: "Demo",
};

function formatDate(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

/** Upload a video file to make a stream; list streams and their runs. */
export function LibraryPage() {
  const section = sectionFor("/library");
  const api = useWatchApi();
  const navigate = useNavigate();
  const load = useCallback((signal: AbortSignal) => api.listStreams(signal), [api]);
  const streams = useApi(load);
  const fileRef = useRef<HTMLInputElement>(null);
  const nameRef = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  // The file that already went up while creating the stream failed: the next try reuses it.
  const [uploaded, setUploaded] = useState<{ upload: UploadRecord; file: File } | null>(null);
  const [errors, setErrors] = useState<{ file?: string; name?: string; form?: string }>({});
  const [pendingDelete, setPendingDelete] = useState<Stream | null>(null);
  const formId = useId();

  const createFrom = async (upload: UploadRecord, source: File, streamName: string) => {
    try {
      return await api.createStream({ name: streamName, kind: "file", upload_id: upload.id });
    } catch (err) {
      // The server threw the upload away meanwhile (unattached uploads expire): send the file again.
      if (!(err instanceof ApiError && err.status === 404)) throw err;
      const again = await api.upload(source);
      setUploaded({ upload: again, file: source });
      return api.createStream({ name: streamName, kind: "file", upload_id: again.id });
    }
  };

  const discard = async () => {
    if (!uploaded) return;
    const id = uploaded.upload.id;
    setUploaded(null);
    setErrors({});
    await api.discardUpload(id).catch(() => undefined); // gone or in use: nothing more to do here
  };

  const submit = async (e: SyntheticEvent) => {
    e.preventDefault();
    if (!file) {
      setErrors({ file: "Choose a video file." });
      fileRef.current?.focus();
      return;
    }
    const streamName = name.trim() || file.name.replace(/\.[^.]+$/, "");
    // Stream names are unique: say so before uploading the file for nothing.
    const taken = (list: Stream[]) => list.some((s) => s.name === streamName);
    const nameTaken = () => {
      setErrors({ name: `A stream named “${streamName}” exists already. Enter another name.` });
      nameRef.current?.focus();
    };
    if (streams.state === "ready" && taken(streams.data)) {
      nameTaken();
      return;
    }
    setBusy(true);
    setErrors({});
    try {
      let upload = uploaded?.file === file ? uploaded.upload : null;
      if (!upload) {
        upload = await api.upload(file);
        setUploaded({ upload, file });
      }
      const stream = await createFrom(upload, file, streamName);
      // The upload answer says whether a browser can play it; the Watch page tells so once.
      await navigate(`/live/${encodeURIComponent(stream.id)}`, { state: upload.browser_playable === false ? { notPlayable: { codec: upload.video_codec ?? null } } : null });
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) nameTaken();
      else {
        setErrors({ form: problemLine(err) });
      }
      setBusy(false);
    }
  };

  const remove = async (stream: Stream) => {
    try {
      await api.deleteStream(stream.id);
      streams.reload();
    } catch (err) {
      setErrors({ form: problemLine(err) });
    }
  };

  return (
    <Page>
      <PageHeader title={section.label} summary={section.summary} />
      <section aria-labelledby={`${formId}-title`} className="flex flex-col gap-4 rounded-lg border border-border bg-surface-1 p-6">
        <div className="flex flex-col gap-1">
          <h2 id={`${formId}-title`} className="text-base font-semibold text-text">
            Watch a video file
          </h2>
          <p className="text-sm text-muted">The file becomes a stream; ask questions about it on the Live page.</p>
        </div>
        <form
          className="grid grid-cols-1 items-start gap-4 md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto]"
          onSubmit={(e) => {
            void submit(e);
          }}
          noValidate
        >
          <VideoFileField
            error={errors.file}
            inputRef={fileRef}
            onFile={(f) => {
              setFile(f);
              setErrors({});
              if (uploaded && uploaded.file !== f) void discard(); // another file: the old copy is not wanted
            }}
          />
          <Field label="Name" error={errors.name} hint="Optional; the file name otherwise">
            {(control) => (
              <Input
                {...control}
                ref={nameRef}
                value={name}
                maxLength={200}
                onChange={(e) => {
                  setName(e.target.value);
                  if (errors.name) setErrors({});
                }}
              />
            )}
          </Field>
          <Button writes type="submit" className="md:mt-7" disabled={busy}>
            <Upload aria-hidden="true" />
            {busy ? "Uploading…" : "Upload and watch"}
          </Button>
        </form>
        {errors.form ? (
          <p role="alert" className="text-sm text-alert-fg">
            {errors.form}
          </p>
        ) : null}
        {uploaded && !busy ? (
          <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-muted">
            <span>
              {uploaded.upload.filename} is uploaded but no stream was made from it. Press “Upload and watch” to try
              again without sending it again.
            </span>
            <Button
              writes
              type="button"
              size="sm"
              variant="ghost"
              onClick={() => {
                void discard();
              }}
            >
              Discard the upload
            </Button>
          </p>
        ) : null}
      </section>

      <section aria-labelledby={`${formId}-streams`} className="flex flex-col gap-4">
        <h2 id={`${formId}-streams`} className="text-base font-semibold text-text">
          Streams and runs
        </h2>
        <RefreshNotice of={streams} />
        {streams.state === "loading" ? <LoadingState label="Loading the library" /> : null}
        {streams.state === "error" ? (
          <ErrorState title={describeError(streams.error).title} onRetry={streams.reload}>
            {describeError(streams.error).detail}
          </ErrorState>
        ) : null}
        {streams.state === "ready" && streams.data.length === 0 ? (
          <OnboardingEmpty icon={Library} title={section.empty.title}>
            {section.empty.body} Upload a video above, or run one of the demo clips.
          </OnboardingEmpty>
        ) : null}
        {streams.state === "ready" && streams.data.length > 0 ? (
          <div data-scroll-x className="[contain:paint] overflow-x-auto rounded-lg border border-border bg-surface-1">
            <table className="w-full text-left text-sm">
              <thead className="border-b border-border text-xs tracking-wide text-muted uppercase">
                <tr>
                  <th scope="col" className="px-4 py-3 font-medium">
                    Name
                  </th>
                  <th scope="col" className="px-4 py-3 font-medium">
                    Source
                  </th>
                  <th scope="col" className="px-4 py-3 font-medium">
                    Added
                  </th>
                  <th scope="col" className="px-4 py-3 font-medium">
                    <span className="sr-only">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {streams.data.map((s) => (
                  <tr key={s.id}>
                    <th scope="row" className="max-w-80 px-4 py-3 font-medium text-text">
                      <span className="flex items-center gap-2">
                        <FileVideo aria-hidden="true" className="size-4 shrink-0 text-muted" />
                        <span className="truncate" title={s.name}>
                          {s.name}
                        </span>
                      </span>
                    </th>
                    <td className="px-4 py-3 text-muted">{KIND_LABEL[s.kind]}</td>
                    <td className="px-4 py-3 font-mono text-xs text-muted tabular-nums">{formatDate(s.created_at)}</td>
                    <td className="px-4 py-3">
                      <span className="flex justify-end gap-2">
                        <Button asChild size="sm" variant="secondary">
                          <Link to={`/live/${encodeURIComponent(s.id)}`}>Watch</Link>
                        </Button>
                        <Button writes
                          size="icon-sm"
                          variant="ghost"
                          aria-label={`Delete ${s.name}`}
                          title="Delete"
                          onClick={() => {
                            setPendingDelete(s);
                          }}
                        >
                          <Trash2 aria-hidden="true" />
                        </Button>
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </section>
      <Modal
        open={pendingDelete !== null}
        onClose={() => {
          setPendingDelete(null);
        }}
        role="alertdialog"
        labelledBy={`${formId}-delete`}
        describedBy={`${formId}-delete-desc`}
        className="m-auto w-[min(28rem,calc(100vw-2rem))] rounded-lg border border-border bg-surface-1"
      >
        <div className="flex flex-col gap-4 p-6">
          <h2 id={`${formId}-delete`} className="text-base font-semibold break-words">
            Delete “{pendingDelete?.name}”?
          </h2>
          <p id={`${formId}-delete-desc`} className="text-sm text-muted">
            The stream goes with its asks, and <strong className="font-semibold text-text">all its history is erased for good</strong>: runs, readings, events, saved frames and the uploaded file. Nothing brings them back.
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
            <Button
              variant="danger"
              onClick={() => {
                if (pendingDelete) void remove(pendingDelete);
                setPendingDelete(null);
              }}
            >
              Delete stream
            </Button>
          </div>
        </div>
      </Modal>
    </Page>
  );
}
