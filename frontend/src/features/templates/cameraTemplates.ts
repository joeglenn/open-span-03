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
/** The longest name a stream can have (StreamName on the server; a template name is shorter). */
export const STREAM_NAME_MAX = 200;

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

function seconds(s: number): string {
  if (s >= 120 && s % 60 === 0) return `${String(s / 60)} min`;
  return `${String(s)} s`;
}

/**
 * The real condition of an alert rule: which answer raises it, how long the answer must hold
 * first, and how long it then stays quiet: "when the answer is no, after 2 s, at most once every 2 min".
 */
export function alertCondition(alert: NonNullable<AskSpec["alert"]>): string {
  const parts = [`when the answer is ${alert.on.replaceAll("_", " ")}`];
  if (alert.min_duration_s > 0) parts.push(`after it has held for ${seconds(alert.min_duration_s)}`);
  if (alert.cooldown_s > 0) parts.push(`at most once every ${seconds(alert.cooldown_s)}`);
  return parts.join(", ");
}

/** "Suggests an alert when the answer is no, after it has held for 2 s, at most once every 2 min". */
export function alertLine(spec: AskSpec): string | null {
  return spec.alert ? `Suggests an alert ${alertCondition(spec.alert)}` : null;
}

/** Can a spec carry the suggested alert here: a yes/no ask with a "yes" option. */
export function canSuggestAlert(spec: AskSpec): boolean {
  return spec.kind === "bool" && spec.options.some((o) => o.key === "yes");
}

/** The spec with the alert rule set or taken away. `original`: the rule it had, put back as it was. */
export function withAlert(spec: AskSpec, on: boolean, original?: AskSpec["alert"]): AskSpec {
  return { ...spec, alert: on ? { ...(original ?? SUGGESTED_ALERT) } : null };
}

/**
 * Tick or untick the alert of a draft ask. Unticking keeps the rule aside, so ticking again brings
 * back that rule (its answer, delay and cooldown) and not the defaults.
 */
export function toggleAlert(ask: DraftAsk, on: boolean): DraftAsk {
  if (on) return ask.spec.alert ? ask : { question: ask.question, spec: withAlert(ask.spec, true, ask.savedAlert) };
  return { question: ask.question, spec: withAlert(ask.spec, false), savedAlert: ask.spec.alert ?? ask.savedAlert };
}

/** An alert control is shown for any ask that has a rule, and for a yes/no ask that could have one. */
export function showsAlertControl(spec: AskSpec, savedAlert?: AskSpec["alert"]): boolean {
  return spec.alert !== null || savedAlert != null || canSuggestAlert(spec);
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

/**
 * Where a 422 of "use this template" belongs: the stream's name (the name field is what the request
 * validation names), a changed template (the form line: not the link's fault), or else the link.
 */
export function applyInvalidField(error: ApiError): "name" | "form" | "uri" {
  if (error.problem?.errors?.some((e) => Array.isArray(e.loc) && e.loc.includes("name"))) return "name";
  if (/^the template\b/i.test(error.detail ?? "")) return "form";
  return "uri";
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
      // The same code answers a missing template and a missing stream: the problem's text tells which.
      if (/^stream\b/i.test(detail ?? "")) {
        return { title: "That stream is gone", detail: "It was deleted. Pick another stream, or go back to the list." };
      }
      return { title: "That template is gone", detail: "Someone deleted it. Reload the page to see the current list." };
    case "resource.conflict":
      if (/changed after you opened/i.test(detail ?? "")) {
        return { title: "The template was changed after you opened it", detail: "Nothing was made. Close this and open the template again to see its current questions." };
      }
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

export type DraftAsk = { question: string; spec: AskSpec; savedAlert?: AskSpec["alert"] | undefined };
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
