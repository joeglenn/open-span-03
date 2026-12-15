/**
 * What holds a stream's reading rate down (`limited_by` of the stream status and of each stream in
 * the system capacity, docs/api.md "System status: capacity"). Only `model` is an overload: a slow
 * camera, a cadence limit or a still picture never is. Older servers send none of it: nothing is
 * computed from demand and capacity.
 */
export type LimitedBy = "source" | "cadence" | "model" | "scene" | "none";

const TEXT: Record<Exclude<LimitedBy, "none">, string> = {
  source: "The camera sends frames more slowly than the questions ask for.",
  cadence: "Limited by how often the questions are checked.",
  scene: "The picture is not changing, so readings are carried over.",
  model: "The models cannot keep up.",
};

const TODO: Partial<Record<LimitedBy, string>> = {
  source: "Nothing to change in Open-Span-03: the camera or its link is slow.",
  cadence: "Raise a question's checking rate if you want more readings.",
  scene: "Nothing to do: a still picture needs no new reading.",
  model:
    "The model is shared by every running camera, so each one gets only a part of it. Fewer questions or streams, a lower checking rate, or a faster model.",
};

/** The sentence for a `limited_by` value, or null for `none` / unknown / missing. */
export function limitedText(limited: string | null | undefined): string | null {
  return limited && limited in TEXT ? TEXT[limited as keyof typeof TEXT] : null;
}

/** Beside a camera that the model limits: how many running cameras share it (null for one). */
export function sharedNote(running: number): string | null {
  return running > 1 ? `Limited by the model: ${String(running)} cameras share it.` : null;
}

/** What to do about it, or null. */
export function limitedTodo(limited: string | null | undefined): string | null {
  return limited ? (TODO[limited as LimitedBy] ?? null) : null;
}

/** "Overloaded" wording is only for the models. */
export function isOverload(limited: string | null | undefined): boolean {
  return limited === "model";
}

/** The note shown beside the readings-per-second figure: the sentence, and the next step when there is one. */
export function rateNote(limited: string | null | undefined): string | null {
  const text = limitedText(limited);
  if (!text) return null;
  const todo = limitedTodo(limited);
  return todo ? `${text} ${todo}` : text;
}
