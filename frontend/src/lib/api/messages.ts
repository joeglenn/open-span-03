import { ApiError } from "./client";

/** The calm title for a database that is not answering (components/states.tsx shows it without alarm). */
export const DATABASE_AWAY_TITLE = "The database is not answering";

export type UserMessage = { title: string; detail?: string };

/** Plain words for an API failure. `context` tunes the wording per screen. */
export function describeError(error: unknown, context: "login" | "setup" | "general" = "general"): UserMessage {
  if (!(error instanceof ApiError)) {
    return { title: "Something went wrong", detail: "Reload the page and try again." };
  }
  switch (error.code) {
    case "token.read_only":
      return { title: "This sign-in is read-only", detail: "It can look at everything but not change anything. Use a token or sign-in that can change things." };
    case "database.unavailable":
      return { title: DATABASE_AWAY_TITLE, detail: "Open-Span-03 is trying again by itself. This page fills in when the database answers." };
    case "network.unreachable":
      return {
        title: "Cannot reach Open-Span-03",
        detail: "The server did not answer. Check that it is running, then try again.",
      };
    case "auth.invalid_credentials":
      return context === "setup"
        ? { title: "That setup code is not right", detail: "Copy it again from the setup-code file or the server log." }
        : { title: "Wrong username or password" };
    case "auth.rate_limited":
      return {
        title: "Too many attempts",
        detail:
          error.retryAfterS === undefined
            ? "Wait a moment, then try again."
            : `Try again in ${formatWait(error.retryAfterS)}.`,
      };
    case "resource.conflict":
      return context === "setup"
        ? { title: "Setup is already done", detail: "Sign in with the admin password instead." }
        : { title: error.title, ...(error.detail ? { detail: error.detail } : {}) };
    case "request.invalid":
      return { title: "Check the form", detail: validationDetail(error) };
    case "auth.required":
      return { title: "Your session ended", detail: "Sign in again to continue." };
    case "auth.forbidden":
      return {
        title: "Not allowed",
        detail: error.detail ?? "This needs a browser session: sign in with the admin password, not an API token.",
      };
    case "upload.busy":
      return {
        title: "Two uploads are already running",
        detail:
          error.retryAfterS === undefined
            ? "Wait for one to finish, then try again."
            : `Wait for one to finish; try again in ${formatWait(error.retryAfterS)}.`,
      };
    case "upload.too_large":
      return { title: "The file is too large", detail: error.detail ?? "Cut it into shorter parts and upload those." };
    case "upload.unsupported_type":
      return { title: "This is not a video Open-Span-03 can read", detail: "Use an MP4, WebM or MOV file." };
    case "upload.no_space":
      return { title: "The server's disk is full", detail: "Delete old streams in the Library, then try again." };
    case "media.malformed_range":
      return { title: "The video could not be read", detail: "The browser asked for a part of the file the server did not understand (malformed Range). Reload the page." };
    case "media.range_not_satisfiable":
      return { title: "The video could not be read", detail: "The browser asked for a part of the file beyond its end (Range not satisfiable). The file may have changed; reload the page." };
    case "memory.busy":
      return { title: "Busy answering other questions", detail: "Try again in a few seconds." };
    case "memory.no_evidence":
      return { title: "Nothing in memory answers this", detail: "No note or keyframe matches the question." };
    case "provider.fast_missing":
      return { title: "No fast model is connected", detail: "Add its address under Settings > Models, then start the stream again." };
    case "inference.unavailable":
      return { title: "Inference is unavailable", detail: error.detail ?? "The model server did not answer. Open System for its state." };
    default:
      return {
        title: error.title,
        ...(error.detail ? { detail: error.detail } : {}),
      };
  }
}

/** One line for a failed form: the title, then the detail when there is one. */
export function problemLine(error: unknown): string {
  const message = describeError(error);
  return message.detail ? `${message.title}. ${message.detail}` : message.title;
}

export function formatWait(seconds: number): string {
  const s = Math.max(0, Math.ceil(seconds));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  const rest = s % 60;
  return rest ? `${m} min ${rest} s` : `${m} min`;
}

function validationDetail(error: ApiError): string {
  const first = error.problem?.errors?.[0];
  const msg = first && typeof first.msg === "string" ? first.msg : undefined;
  return msg ?? error.detail ?? "Some values are not valid.";
}

/**
 * The server's validation messages per body field (`errors[].loc` = ["body", field, ...]),
 * so a form can show each one at its field. A problem with only a `detail` (the URL
 * policy's refusals) goes to the first of `fields` it names, else under "".
 */
export function fieldErrors(error: unknown, fields: readonly string[] = []): Record<string, string> {
  if (!(error instanceof ApiError) || error.code !== "request.invalid") return {};
  const out: Record<string, string> = {};
  for (const item of error.problem?.errors ?? []) {
    const entry = item as { loc?: unknown; msg?: unknown };
    const loc = Array.isArray(entry.loc) ? entry.loc.map(String) : [];
    const field = loc[0] === "body" ? (loc[1] ?? "") : (loc[0] ?? "");
    const msg = typeof entry.msg === "string" ? entry.msg.replace(/^Value error, /, "") : "";
    if (msg && !(field in out)) out[field] = msg;
  }
  if (!Object.keys(out).length && error.detail) {
    const detail = error.detail;
    const named = fields.find((f) => new RegExp(`\\b${f}\\b`, "i").test(detail));
    out[named ?? ""] = `${detail.charAt(0).toUpperCase()}${detail.slice(1)}.`.replace(/\.\.$/, ".");
  }
  return out;
}
