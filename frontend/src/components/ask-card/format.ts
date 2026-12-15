/** "14 s", "1 min 20 s": how long there was no clear reading. */
export function formatNoReading(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${String(s)} s`;
  return `${String(Math.floor(s / 60))} min${s % 60 ? ` ${String(s % 60)} s` : ""}`;
}
