/**
 * Picture size (docs/models.md, "Picture size (per camera)"): the longest side, in pixels, of the
 * frames a stream hands to the model. A choice per stream, `null` meaning the install default.
 * Image tokens (High detail) are a separate choice: tokens set how much of the picture the model
 * can read, the picture size sets how many pixels it is handed.
 */
import type { SettingsItem } from "@/features/detail/highDetail";
import type { SystemStatus } from "@/lib/api/types";

export type FrameSize = NonNullable<SystemStatus["frame_size"]>;
export type DetailInEffect = "standard" | "high";
export type PictureNote = "capped_by_operator" | "source_smaller" | "beyond_model_input";

export const PICTURE_STEPS = [448, 672, 896, 1280, 1920] as const;
export const PICTURE_DOCS = "docs/models.md, “Picture size (per camera)”";

/** What the app knows when the system status has not arrived (or is an older server's). */
export const DEFAULT_FRAME_SIZE: FrameSize = { default: 448, limit: 1920, steps: [...PICTURE_STEPS] };

/**
 * One plain sentence per step. The model is not slower at a larger picture (idle GPU, 2026-12-11,
 * docs/models.md): a larger picture costs disk and work for the machine that runs the app. The disk
 * factors are the measured ones of the 1080p traffic clip (2.0, 3.1, 5.1, 8.5 times the 448 px frame).
 * The app host's CPU and the bandwidth from the camera were not measured, and the text says so.
 */
const SENTENCES: Readonly<Record<number, string>> = {
  448: "The default. Light on disk; a small or distant thing can be only a few pixels.",
  672: "A little sharper for small or distant things, and about all that standard detail can read. The model is not slower; about twice the disk, and more work for the machine that runs the app (not measured).",
  896: "Sharper for small or distant things (wildlife counts: 54 % exact at 448, about 70 % at 896). The model is not slower; about three times the disk, and more work for the machine that runs the app (not measured).",
  1280: "Only pays with High detail: standard detail reads about 700 px of it. The model is not slower; about five times the disk, and more work for the machine that runs the app (not measured).",
  1920: "For cameras larger than 1280 px, with High detail. The model is not slower; about eight and a half times the disk, and the most work for the machine that runs the app and the most bandwidth from the camera (not measured).",
};

export function stepSentence(step: number, defaultSide = 448): string {
  if (step === defaultSide && step !== 448) return "What this install uses unless a camera says otherwise.";
  return SENTENCES[step] ?? "A custom size set on the server.";
}

export type PictureOption = { value: number | null; label: string; sentence: string };

/** The choices on offer: the install default first (as `null`), then every other step the install allows. */
export function pictureOptions(size: FrameSize | undefined, current: number | null): PictureOption[] {
  const s = size ?? DEFAULT_FRAME_SIZE;
  const out: PictureOption[] = [{ value: null, label: `Standard (${String(s.default)})`, sentence: stepSentence(s.default) }];
  const steps = s.steps.filter((n) => n !== s.default && (n <= s.limit || n === current));
  for (const n of steps) out.push({ value: n, label: `${String(n)} px`, sentence: stepSentence(n, s.default) });
  return out;
}

/** The radio that is on: a stored choice equal to the default is the same as none. */
export function pictureValue(setting: number | null | undefined, size: FrameSize | undefined): number | null {
  const s = size ?? DEFAULT_FRAME_SIZE;
  return setting == null || setting === s.default ? null : setting;
}

/** How wide a picture the model can read at the image tokens in effect (a wide, 16:9 picture; docs/models.md). */
export function modelReads(detail: DetailInEffect): number {
  return detail === "high" ? 960 : 700;
}

export function noteSentence(note: PictureNote, p: { inEffect: number; limit: number; detail: DetailInEffect }): string {
  switch (note) {
    case "capped_by_operator":
      return `This install caps the picture size at ${String(p.limit)} px, so this stream runs at ${String(p.inEffect)} px.`;
    case "source_smaller":
      return `The camera's own picture is only ${String(p.inEffect)} px, so that is what the model gets: nothing is enlarged.`;
    case "beyond_model_input":
      return p.detail === "high"
        ? `High detail reads about ${String(modelReads("high"))} px of a wide picture, so more than half of this size is thrown away. Choose 896 or 1280.`
        : `Standard detail reads about ${String(modelReads("standard"))} px of a wide picture, so more than half of this size is thrown away. Turn on High detail with it, or choose 896 or less.`;
  }
}

const NOTES: readonly PictureNote[] = ["capped_by_operator", "source_smaller", "beyond_model_input"];
export function pictureNotes(codes: readonly string[] | undefined): PictureNote[] {
  return NOTES.filter((n) => codes?.includes(n));
}

/**
 * The Picture size things that count for the marker on the Asks heading: each amber note shown
 * (capped, camera smaller, beyond what the model reads) and a failed save. "A change applies from the
 * next start" and "Running at N px now" are not counted: they follow the user's own change.
 * The choice renders from this list.
 */
export function pictureItems(p: { notes: readonly string[] | undefined; error?: string | null | undefined }): SettingsItem[] {
  const out: SettingsItem[] = pictureNotes(p.notes).map((n) => ({ id: `picture-${n}`, kind: "note" as const }));
  if (p.error) out.push({ id: "picture-error", kind: "problem" });
  return out;
}

/**
 * The chip on the Watch header: nothing at the standard size. Otherwise the size in effect, and
 * that it was capped or is the camera's own when so.
 */
export function pictureLabel(inEffect: number | undefined, defaultSide: number, notes: readonly string[] | undefined): string | null {
  if (inEffect === undefined || inEffect === defaultSide) return null;
  const capped = notes?.includes("capped_by_operator") ?? false;
  return `Picture ${String(inEffect)} px${capped ? " (capped)" : ""}`;
}
