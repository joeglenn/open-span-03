/** Pure helpers of the camera templates: wording for problems, limits, how a spec reads. */
import type { AskSpec } from "@/features/watch/api/types";
import { previewLine } from "@/features/watch/spec";
import { ApiError } from "@/lib/api/client";
import type { Ask } from "@/features/watch/api/types";
import type { CameraTemplate, CameraTemplateAsk } from "@/lib/api/types";

/** The server's limits (backend/src/openspan03/domain/camera_templates.py). */
export const MAX_TEMPLATE_ASKS = 12;
export const NAME_MAX = 80;
export const DESCRIPTION_MAX = 500;
export const QUESTION_MAX = 500;

/** The alert a template can suggest for a yes/no ask: when it turns yes, at most every two minutes. */
export const SUGGESTED_ALERT = { on: "yes", min_duration_s: 2, cooldown_s: 120 } as const;

/** The generated spec type and the Watch view's AskSpec describe the same JSON. */
export function watchSpec(ask: CameraTemplateAsk): AskSpec {
  return ask.spec as unknown as AskSpec;
}

/**
 * What an ask does in the compiler's words ("Yes/No · checks 2x/s · locates 'person'"). Without the
 * optional perception service nothing is located, so that part is left out of every line; the page
 * says it once (`PerceptionNote`).
 */
export function askLine(ask: CameraTemplateAsk, canLocate = true): string {
  return previewLine(watchSpec(ask), canLocate);
}

/** Does any ask of these templates name something to locate (so a missing perception service matters)? */
export function locatesAnything(templates: readonly CameraTemplate[]): boolean {
  return templates.some((t) => t.asks.some((a) => Boolean(watchSpec(a).target)));
}

/** "Alert when the answer turns yes (suggested)". */
export function alertLine(spec: AskSpec): string | null {
  if (!spec.alert) return null;
  const on = spec.alert.on === "yes" ? "yes" : spec.alert.on.replaceAll("_", " ");
  return `Suggests an alert when the answer is ${on}`;
}

/** Can a spec carry the suggested alert here: a yes/no ask with a "yes" option. */
export function canSuggestAlert(spec: AskSpec): boolean {
  return spec.kind === "bool" && spec.options.some((o) => o.key === "yes");
}

/** The spec with the alert rule set or taken away. */
export function withAlert(spec: AskSpec, on: boolean): AskSpec {
  return { ...spec, alert: on ? { ...SUGGESTED_ALERT } : null };
}

/** The spec with its heatmap switched on or off (boxes only when off). */
export function withHeatmap(spec: AskSpec, on: boolean): AskSpec {
  return { ...spec, localize: { ...(spec.localize ?? {}), heatmap: on } };
}

export function heatmapOn(spec: AskSpec): boolean {
  return spec.localize?.heatmap ?? true;
}

export function questionCount(count: number): string {
  return `${String(count)} ${count === 1 ? "question" : "questions"}`;
}

export type TemplateProblem = { title: string; detail?: string | undefined; field?: "name" | "uri" | undefined };

/**
 * Plain words for what the template routes refuse (docs/templates.md). The server's own text
 * is kept as the detail; the codes that need a different title get one.
 */
export function describeTemplateProblem(error: unknown): TemplateProblem | null {
  if (!(error instanceof ApiError)) return null;
  const detail = error.detail;
  switch (error.code) {
    case "limit.asks":
      return { title: "That is more questions than the stream can hold", detail: `${detail ?? ""} Nothing was added: leave some out, or delete asks you do not use.`.trim() };
    case "limit.streams":
      return { title: "This install has as many streams as it allows", detail: `${detail ?? ""} Nothing was created.`.trim() };
    case "limit.camera_templates":
      return { title: "You have as many templates as this install allows", detail: `${detail ?? ""} Delete one you do not use.`.trim() };
    case "camera_template.builtin":
      return { title: "Built-in templates cannot be changed", detail: "Duplicate it to a template of your own, then edit that." };
    case "template.not_found":
    case "resource.not_found":
      return { title: "That template is gone", detail: "Someone deleted it. Reload the page to see the current list." };
    case "resource.conflict":
      return { title: "That name is taken", detail, field: "name" };
    default:
      return null;
  }
}

/** The name a copy gets: "Front door / entrance (copy)", then "(copy 2)" while a name is taken. */
export function copyName(name: string, taken: readonly string[]): string {
  const key = (s: string) => s.trim().replace(/\s+/g, " ").toLowerCase();
  const used = new Set(taken.map(key));
  const base = name.length > NAME_MAX - 9 ? name.slice(0, NAME_MAX - 9).trimEnd() : name;
  let candidate = `${base} (copy)`;
  for (let n = 2; used.has(key(candidate)) && n < 100; n++) candidate = `${base} (copy ${String(n)})`;
  return candidate;
}

/** The asks of a template as the editor holds them: question and spec. */
export function draftAsks(template: Pick<CameraTemplate, "asks">): { question: string; spec: AskSpec }[] {
  return template.asks.map((a) => ({ question: a.question, spec: structuredClone(watchSpec(a)) }));
}

export type DraftAsk = { question: string; spec: AskSpec };
export type TemplateDraft = { name: string; description: string; asks: DraftAsk[] };

/** The asks a stream has now, as a template draft (archived and uncompiled asks are left out). */
export function draftFromAsks(streamName: string, asks: readonly Ask[]): { draft: TemplateDraft; cut: number } {
  const usable = asks.filter((a) => a.spec !== null && !a.archived);
  return {
    draft: {
      name: `Asks of ${streamName}`.slice(0, NAME_MAX),
      description: "",
      asks: usable.slice(0, MAX_TEMPLATE_ASKS).flatMap((a) => (a.spec ? [{ question: a.question, spec: structuredClone(a.spec) }] : [])),
    },
    cut: Math.max(0, usable.length - MAX_TEMPLATE_ASKS),
  };
}
