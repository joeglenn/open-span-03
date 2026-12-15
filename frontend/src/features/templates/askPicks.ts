import type { CameraTemplateAsk } from "@/lib/api/types";

export type AskPick = { use: boolean; alert: boolean };

/** Every ask on, no alert kept: what a template starts as. */
export function allPicked(asks: readonly CameraTemplateAsk[]): AskPick[] {
  return asks.map(() => ({ use: true, alert: false }));
}

/** The body's `asks` list: the ticked ones by position, with the alerts the user kept. */
export function picksBody(picks: readonly AskPick[]): { index: number; alert: boolean }[] {
  return picks.flatMap((p, index) => (p.use ? [{ index, alert: p.alert }] : []));
}
