import { useId } from "react";

import { READ_ONLY_REASON, useReadOnly } from "@/components/ui/read-only";
import { cn } from "@/lib/utils";

import {
  noteSentence,
  PICTURE_DOCS,
  pictureItems,
  pictureOptions,
  pictureValue,
  type DetailInEffect,
  type FrameSize,
  type PictureNote,
} from "./pictureSize";

/**
 * 'Picture size' beside High detail: one radio per step, each with one plain sentence. It says
 * what a start would really use when that differs (the install's cap, a camera that is smaller)
 * and, for a size the model cannot use at the image tokens in effect, to turn on High detail.
 * It always says when a change applies: from the stream's next start.
 */
export function PictureSizeChoice({
  setting,
  onChange,
  frameSize,
  notes,
  inEffect,
  detail = "standard",
  runningAt,
  cameraSide,
  busy = false,
  error,
}: {
  /** The stream's own choice (`frame_max_side`); null: the install default. */
  setting: number | null | undefined;
  onChange: (next: number | null) => void;
  /** `frame_size` of the system status; undefined while it loads. */
  frameSize: FrameSize | undefined;
  /** `frame_side_notes` of the stream or of its running status. */
  notes?: readonly string[] | undefined;
  /** The size a start would use now (or the run uses). */
  inEffect?: number | undefined;
  /** What the image tokens are: High detail in effect, or standard. */
  detail?: DetailInEffect;
  /** The size the stream is running at now, when it differs from `inEffect` (a change waiting for the next start). */
  runningAt?: number | undefined;
  /** The camera's own picture size, when its latest run was smaller than the size chosen (note `source_smaller`). */
  cameraSide?: number | undefined;
  busy?: boolean;
  error?: string | null | undefined;
}) {
  const name = useId();
  const readOnly = useReadOnly();
  const value = pictureValue(setting, frameSize);
  const options = pictureOptions(frameSize, setting ?? null);
  const limit = frameSize?.limit ?? 1920;
  const items = pictureItems({ notes, error });
  const shown = items.filter((i) => i.kind === "note").map((i) => i.id.slice("picture-".length) as PictureNote);
  const pending = runningAt !== undefined && inEffect !== undefined && runningAt !== inEffect;
  return (
    <fieldset className="flex min-w-0 flex-col gap-2" data-testid="picture-size">
      <legend className="text-sm font-medium text-text">Picture size</legend>
      <p id={`${name}-help`} className="text-xs text-muted">
        How many pixels the model is handed. High detail is separate: it sets how much of them the model can read.
      </p>
      <div className="flex flex-col gap-1.5" role="radiogroup" aria-describedby={`${name}-help`}>
        {options.map((o) => (
          <label
            key={String(o.value)}
            className={cn(
              "flex cursor-pointer items-start gap-3 rounded-md border border-border px-3 py-2 text-sm",
              "has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-focus",
              value === o.value && "border-accent bg-surface-2",
              readOnly && "cursor-not-allowed opacity-70",
              busy && "opacity-70",
            )}
            title={readOnly ? READ_ONLY_REASON : undefined}
          >
            <input
              type="radio"
              name={name}
              className="mt-1 size-4 shrink-0 accent-[var(--color-accent)]"
              checked={value === o.value}
              disabled={readOnly}
              aria-busy={busy || undefined}
              onChange={() => {
                if (!busy) onChange(o.value); // never disabled while saving: a disabled control drops focus
              }}
            />
            <span className="flex min-w-0 flex-col gap-0.5">
              <span className="font-medium text-text">{o.label}</span>
              <span className="text-xs text-muted">{o.sentence}</span>
            </span>
          </label>
        ))}
      </div>
      {shown.map((n) => (
        <p key={n} role="note" className="text-xs text-unsure-fg" data-testid={`picture-note-${n}`} data-settings-item="note">
          {noteSentence(n, { inEffect: (n === "source_smaller" ? (cameraSide ?? runningAt ?? inEffect) : inEffect) ?? 448, limit, detail })}
        </p>
      ))}
      <p className="text-xs text-muted" data-testid="picture-applies">
        {pending
          ? `Running at ${String(runningAt)} px now; ${String(inEffect)} px starts with the next start of this stream.`
          : "A change applies from the next start of this stream."}{" "}
        See {PICTURE_DOCS}.
      </p>
      {items.some((i) => i.id === "picture-error") ? (
        <p role="alert" className="text-xs text-alert-fg" data-settings-item="problem">
          {error}
        </p>
      ) : null}
    </fieldset>
  );
}
