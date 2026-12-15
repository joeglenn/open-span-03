import { useSyncExternalStore } from "react";

const QUERY = "(prefers-reduced-motion: reduce)";

function subscribe(notify: () => void): () => void {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return () => undefined;
  const mq = window.matchMedia(QUERY);
  mq.addEventListener("change", notify);
  return () => {
    mq.removeEventListener("change", notify);
  };
}

function get(): boolean {
  return typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia(QUERY).matches;
}

/** True when the user asked for less motion: no smooth scrolling, no animated follow. */
export function useReducedMotion(): boolean {
  return useSyncExternalStore(subscribe, get, () => false);
}
