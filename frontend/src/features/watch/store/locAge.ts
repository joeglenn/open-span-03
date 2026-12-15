/**
 * How old a localization may be and still be drawn or shown as driving a count.
 *
 * A beat carries the result of the previous beat's frame, so a result is about one beat gap
 * old. With slow beats (several cameras on one model) that exceeds the 2 s floor. The result
 * is therefore allowed 1.5 x the gap between its frame and the beat that delivered it, never
 * more than the cap (the backend's `max_age_cap_s`, docs/perception.md): a box is never
 * drawn more than 8 s after the frame it was computed on.
 */
export const LOC_AGE_CAP_MS = 8_000;
const GAP_FACTOR = 1.5;

export function allowedLocAgeMs(loc: { t_ms: number; beat_ms: number }, floorMs: number): number {
  const lag = Math.max(0, loc.beat_ms - loc.t_ms);
  return Math.min(LOC_AGE_CAP_MS, Math.max(floorMs, GAP_FACTOR * lag));
}
