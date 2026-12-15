/* How the overlay toggle chips share one row. */

/** Room for the "More (n)" button. */
const MORE_PX = 96;
const GAP_PX = 8;
/** Chips shown before anything is measured (and in tests, where nothing has a size). */
const DEFAULT_INLINE = 3;

/**
 * How many chips, of the measured `widths` in order, fit on one row of `available` px;
 * when not all of them fit, room is kept for the "More" button. At least one is shown.
 */
export function fitChips(widths: number[], available: number): number {
  const n = widths.length;
  if (available <= 0 || widths.every((w) => w <= 0)) return Math.min(n, DEFAULT_INLINE);
  const total = widths.reduce((sum, w) => sum + w, 0) + GAP_PX * Math.max(0, n - 1);
  if (total <= available) return n;
  let used = MORE_PX;
  let k = 0;
  for (const w of widths) {
    if (used + w + GAP_PX > available) break;
    used += w + GAP_PX;
    k += 1;
  }
  return Math.max(1, k);
}
