import { useSyncExternalStore } from "react";

/** Where the full header (the nav as one row) fits; below it the header is a menu button. Measured: the row needs about 1000 px. */
export const DESKTOP_QUERY = "(min-width: 1024px)";

/** A CSS media query as state. Without `matchMedia` (tests) it is `fallback`. */
export function useMediaQuery(query: string, fallback: boolean): boolean {
  return useSyncExternalStore(
    (notify) => {
      if (typeof window.matchMedia !== "function") return () => undefined;
      const list = window.matchMedia(query);
      list.addEventListener("change", notify);
      return () => {
        list.removeEventListener("change", notify);
      };
    },
    () => (typeof window.matchMedia === "function" ? window.matchMedia(query).matches : fallback),
    () => fallback,
  );
}
