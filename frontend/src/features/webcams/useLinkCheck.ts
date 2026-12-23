import { useCallback, useEffect, useRef, useState } from "react";

import { api, ApiError } from "@/lib/api/client";
import { describeError } from "@/lib/api/messages";

import type { ResolveCheck } from "./types";

export type LinkCheckState =
  | { kind: "idle" }
  | { kind: "checking" }
  | { kind: "result"; result: ResolveCheck }
  | { kind: "limited"; retryAfterS: number | undefined }
  | { kind: "invalid"; message: string }
  /** The check could not run (the server or the network): adding is still allowed, with a warning. */
  | { kind: "unavailable"; message: string };

const NO_ENTRY: { forLink: string; state: LinkCheckState } = { forLink: "", state: { kind: "idle" } };
const LINK_SCHEME = /^(rtsps?|https?):\/\/\S+$/i;

/** Is this worth sending to the server at all? (Scheme and no spaces; the server judges the rest.) */
export function looksLikeLink(text: string): boolean {
  return LINK_SCHEME.test(text.trim());
}

export const DEBOUNCE_MS = 800;

/**
 * Checks a pasted link with `POST /streams/resolve-check`: on paste or on Check at once, after a
 * pause while typing. A newer link cancels the older request; an answer for a link that is no
 * longer in the box is never shown. The 429 (`link.rate_limited`) is its own state with the wait.
 */
export function useLinkCheck(uri: string, options: { debounceMs?: number } = {}) {
  const debounceMs = options.debounceMs ?? DEBOUNCE_MS;
  const link = uri.trim();
  const [entry, setEntry] = useState(NO_ENTRY);
  const controller = useRef<AbortController | null>(null);
  const current = useRef(link);
  const pending = useRef<{ forLink: string; promise: Promise<LinkCheckState> } | null>(null);
  useEffect(() => {
    current.current = link;
  }, [link]);

  const run = useCallback((target: string): Promise<LinkCheckState> => {
    controller.current?.abort();
    const abort = new AbortController();
    controller.current = abort;
    setEntry({ forLink: target, state: { kind: "checking" } });
    const promise = api
      .post("/api/v1/streams/resolve-check", { body: { uri: target }, signal: abort.signal })
      .then((result): LinkCheckState => ({ kind: "result", result }))
      .catch((error: unknown): LinkCheckState => {
        if (error instanceof ApiError && error.code === "link.rate_limited") return { kind: "limited", retryAfterS: error.retryAfterS };
        if (error instanceof ApiError && error.status === 422) {
          const m = describeError(error);
          return { kind: "invalid", message: m.detail ?? m.title };
        }
        const m = describeError(error);
        return { kind: "unavailable", message: m.detail ? `${m.title}. ${m.detail}` : m.title };
      })
      .then((state) => {
        // Kept also while the box holds another link (`state` below filters by link): it may come back.
        if (!abort.signal.aborted) setEntry({ forLink: target, state });
        // Stopped with no newer check: forgotten, so that the same link is checked again.
        else if (controller.current === abort) setEntry(NO_ENTRY);
        return state;
      });
    pending.current = { forLink: target, promise };
    return promise;
  }, []);

  const checkNow = useCallback((): Promise<LinkCheckState> => {
    if (!looksLikeLink(current.current)) return Promise.resolve({ kind: "idle" });
    return run(current.current);
  }, [run]);

  // Typing: forget an answer for another link, check after a pause.
  useEffect(() => {
    if (!looksLikeLink(link)) {
      // Nothing to check: stop what is in flight (the state shown is idle for any other link).
      controller.current?.abort();
      pending.current = null;
      return;
    }
    if (entry.forLink === link) return;
    const timer = window.setTimeout(() => {
      void run(link);
    }, debounceMs);
    return () => {
      window.clearTimeout(timer);
    };
  }, [link, debounceMs, run, entry.forLink]);

  useEffect(
    () => () => {
      controller.current?.abort();
    },
    [],
  );

  /** The state for the link in the box now, running the check first when there is none yet. */
  const ensure = useCallback(async (): Promise<LinkCheckState> => {
    const now = current.current;
    if (!looksLikeLink(now)) return { kind: "idle" };
    if (pending.current?.forLink === now) return pending.current.promise;
    return run(now);
  }, [run]);

  const state: LinkCheckState = entry.forLink === link ? entry.state : { kind: "idle" };
  return { state, checkNow, ensure };
}
