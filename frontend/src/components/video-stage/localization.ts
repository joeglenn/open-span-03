/*
 * From a beat's `loc` item to what the stage draws (docs/perception.md, "Localization in
 * the app"): tracked boxes labelled and coloured per track id, plain boxes with the
 * target's name otherwise, no heatmap for a 1 x 1 grid, and a stale mark when the result
 * belongs to an earlier frame than the one shown.
 */
import type { Box, TrackBox } from "@/features/watch/api/types";

/** One box as drawn: where, its words, its colour (null: the stage accent). */
export type DrawBox = { box: Box; label: string; color: string | null; trackId: number | null };

/**
 * Track colours, picked for the always-dark stage (dark label text on each fill reads at
 * 4.5:1 or more). The rose and amber of the answer palette are left out so a box never
 * looks like an alert or an "unsure". Colour is never alone: every label carries the id.
 */
export const TRACK_COLORS = ["#4FD1C5", "#7DB9F5", "#C3A6F7", "#F49AC1", "#A3E37A", "#F7B267", "#6FE3E8", "#E3D46F"] as const;

/** The same colour for the same id, every time. */
export function trackColor(id: number): string {
  const n = TRACK_COLORS.length;
  return TRACK_COLORS[((Math.trunc(id) % n) + n) % n] ?? TRACK_COLORS[0];
}

/** A grid that carries no heatmap: the server sends 1 x 1 (zero) when none was computed. */
export function isNoHeatmap(w: number, h: number): boolean {
  return w * h <= 1;
}

/** The boxes of one localization: one per track when tracked, else the plain boxes. */
export function drawBoxes(
  item: { boxes?: Box[] | null; tracks?: TrackBox[] | null },
  target: string,
): DrawBox[] {
  const tracks = item.tracks ?? [];
  if (tracks.length) {
    return tracks.map((t) => ({ box: t.box, label: `#${String(t.id)} ${target}`.trim(), color: trackColor(t.id), trackId: t.id }));
  }
  return (item.boxes ?? []).map((box) => ({ box, label: target, color: null, trackId: null }));
}

/** "0.4 s" for a stale tag. */
export function ageText(ms: number): string {
  return `${(Math.max(0, ms) / 1000).toFixed(1)} s`;
}
