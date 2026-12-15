/** Pure helpers of the Demo clips section (once the templates gallery): wording for problems, accuracy notes, sizes. */
import type { AskSpec } from "@/features/watch/api/types";
import { previewLine } from "@/features/watch/spec";
import { ApiError } from "@/lib/api/client";
import type { Template, TemplateAsk, TemplateExpect, TemplateFetch } from "@/lib/api/types";

/** Poll the fetch state this often while a download runs. */
export const FETCH_POLL_MS = 1_000;

const ACTIVE = new Set<TemplateFetch["state"]>(["queued", "downloading", "building"]);

/** A fetch that is under way (the page polls it until it is not). */
export function fetchActive(fetch: TemplateFetch): boolean {
  return ACTIVE.has(fetch.state);
}

/** "37.3 MB", "850 kB", "0 B": decimal units, one decimal from MB up. */
export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  if (bytes >= 1e9) return `${(bytes / 1e9).toFixed(1)} GB`;
  if (bytes >= 1e6) return `${(bytes / 1e6).toFixed(1)} MB`;
  if (bytes >= 1e3) return `${Math.round(bytes / 1e3)} kB`;
  return `${Math.round(bytes)} B`;
}

/** Download progress 0..1, or null while the total is not known. */
export function fetchFraction(fetch: TemplateFetch): number | null {
  if (fetch.bytes_total <= 0) return null;
  return Math.min(1, Math.max(0, fetch.bytes_done / fetch.bytes_total));
}

/** "12 s", "1 min 30 s" for a clip length. */
export function clipLength(seconds: number): string {
  const s = Math.round(seconds);
  return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min${s % 60 ? ` ${s % 60} s` : ""}`;
}

/** What an ask does in the compiler's words ("Yes/No · checks 1x/s · locates 'person'"), or "". */
export function askLine(ask: TemplateAsk): string {
  // The generated schema type and the Watch view's AskSpec describe the same JSON.
  return ask.spec ? previewLine(ask.spec as unknown as AskSpec) : "";
}

export type ExpectView = {
  measured: boolean;
  /** "wildlife choice: qwen3.5-2b 61 %, decision-4b@it512 68.6 % (105 labels)"; null when not measured. */
  figures: string | null;
  /** The same figures as a plain sentence, when they have the known shape (cell, per-run %, label count). */
  sentence: string | null;
  /** The API's note, unchanged. */
  note: string;
};

/**
 * The benchmark note of an ask. Numbers come from the API as given (a % per measured run,
 * the label count); nothing is computed, rounded or added.
 */
/** "decision-4b@it512" is "decision-4b at 512 image tokens"; other run names stay as the API gives them. */
function runName(run: string): string {
  const m = /^(.+)@it(\d+)$/.exec(run);
  return m ? `${m[1] ?? run} at ${m[2] ?? ""} image tokens` : run;
}

/** "Measured on 105 labelled examples (wildlife choice): qwen3.5-2b was right 61 % of the time; decision-4b at 512 image tokens 68.6 %." */
function sentenceOf(expect: TemplateExpect): string {
  const runs = Object.entries(expect.accuracy);
  const [firstRun, firstValue] = runs[0] ?? ["", 0];
  const rest = runs.slice(1).map(([run, value]) => `${runName(run)} ${String(value)} %`);
  const labels = expect.n === 1 ? "1 labelled example" : `${String(expect.n)} labelled examples`;
  const first = `${runName(firstRun)} was right ${String(firstValue)} % of the time`;
  return `Measured on ${labels} (${expect.cell ?? ""}): ${[first, ...rest].join("; ")}.`;
}

export function expectView(expect: TemplateExpect): ExpectView {
  const runs = Object.entries(expect.accuracy).map(([run, value]) => `${run} ${String(value)} %`);
  const head = expect.cell ? `${expect.cell}: ` : "";
  const n = expect.n === null ? "" : ` (${String(expect.n)} labels)`;
  const figures = expect.measured && runs.length ? `${head}${runs.join(", ")}${n}` : null;
  return { measured: expect.measured, figures, sentence: figures && expect.cell && expect.n !== null ? sentenceOf(expect) : null, note: expect.note };
}

export type TemplateMessage = {
  title: string;
  detail?: string | undefined;
  /** A shell command the user can copy (the record command of a generated clip). */
  command?: string | undefined;
  /** The fetch can be tried again. */
  retry?: boolean;
};

const COMMAND = /(demos\/record-screen[^\n`]*)/;

/**
 * Plain words for the template problem codes (docs/api.md). `detail` is the server's own
 * text (which clip part, which step) and is kept as given.
 */
export function describeTemplateProblem(error: unknown): TemplateMessage | null {
  if (!(error instanceof ApiError)) return null;
  const detail = error.detail;
  switch (error.code) {
    case "template.clip_missing":
      return { title: "The clip is not on this server yet", detail: "Get the clip first, then run the template.", retry: true };
    case "template.clip_not_downloadable":
      return {
        title: "This clip is recorded on your machine, not downloaded",
        detail: "Record it once with the command below; it is picked up by itself.",
        command: detail?.match(COMMAND)?.[1]?.trim() ?? detail,
      };
    case "template.fetch_failed":
      return { title: "The clip could not be fetched", detail, retry: true };
    case "template.checksum_mismatch":
      return {
        title: "The download did not match its checksum",
        detail: `It was discarded, so a damaged clip is never used. ${detail ?? ""}`.trim(),
        retry: true,
      };
    case "template.download_too_large":
      return {
        title: "The download was larger than expected",
        detail: `It was stopped and removed. ${detail ?? ""}`.trim(),
        retry: true,
      };
    case "template.not_found":
      return { title: "This template is not on the server any more", detail: "Reload the page to see the current list." };
    default:
      return null;
  }
}

/**
 * The message for a fetch that ended `failed`. The status carries only the server's text
 * (no problem code), so the two special cases are recognised by their wording.
 */
export function describeFailedFetch(fetch: TemplateFetch): TemplateMessage {
  const text = fetch.error ?? "";
  const code = text.includes("sha256 does not match")
    ? "template.checksum_mismatch"
    : text.includes("more than the expected")
      ? "template.download_too_large"
      : "template.fetch_failed";
  const message = describeTemplateProblem(
    new ApiError({ status: 502, code, title: "", ...(text ? { detail: text } : {}) }),
  );
  return message ?? { title: "The clip could not be fetched", detail: text || undefined, retry: true };
}

/** Where the clip comes from, for the card's state line. */
export function clipState(template: Template, fetch: TemplateFetch): "none" | "ready" | "fetching" | "failed" | "missing" | "recorded" {
  if (!template.clip) return "none";
  if (template.clip_available || fetch.state === "done") return "ready";
  if (fetchActive(fetch)) return "fetching";
  if (fetch.state === "failed") return "failed";
  return template.clip.origin === "generated" ? "recorded" : "missing";
}
