/** "0.4 s behind" / "1.2 s behind"; clocks a little apart can make it negative: "now". */
export function latencyText(ms: number): string {
  if (ms < 50) return "now";
  return ms < 10_000 ? `${(ms / 1000).toFixed(1)} s behind` : `${Math.round(ms / 1000)} s behind`;
}
