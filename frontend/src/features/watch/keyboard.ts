/** Watch view shortcuts: the keys come from the shared table (lib/shortcuts.ts). */
import { matchShortcut, ownsKey, type ShortcutId } from "@/lib/shortcuts";

export { ownsKey };

export type WatchCommand =
  | { type: "toggle-play" }
  | { type: "seek"; deltaMs: number }
  | { type: "zoom"; factor: number }
  | { type: "toggle-ask"; index: number };

export const SEEK_STEP_MS = 5_000;

/**
 * The command for a key press. Turning an ask on or off stops and resumes the stream's
 * pipeline, so it takes Shift with a digit (`code` Digit1-9, whatever the layout prints);
 * a bare digit does nothing (review finding L9: one stray key press restarted a live run).
 */
export function commandFor(
  key: string,
  mods: { ctrl: boolean; meta: boolean; alt: boolean; shift?: boolean },
  code = "",
): WatchCommand | null {
  const hit = matchShortcut("watch", { key, code, ...mods });
  if (!hit) return null;
  const id: ShortcutId = hit.shortcut.id;
  switch (id) {
    case "play-pause":
      return { type: "toggle-play" };
    case "seek-back":
      return { type: "seek", deltaMs: -SEEK_STEP_MS };
    case "seek-forward":
      return { type: "seek", deltaMs: SEEK_STEP_MS };
    case "zoom-out":
      return { type: "zoom", factor: 2 };
    case "zoom-in":
      return { type: "zoom", factor: 0.5 };
    case "toggle-ask":
      return hit.digit === null ? null : { type: "toggle-ask", index: hit.digit - 1 };
    default:
      return null;
  }
}
