/** Media time as m:ss.d (or h:mm:ss.d past an hour), for timecodes in mono tabular figures. */
export function formatTimecode(ms: number, tenths = true): string {
  const safe = Math.max(0, ms);
  const totalS = Math.floor(safe / 1000);
  const h = Math.floor(totalS / 3600);
  const m = Math.floor((totalS % 3600) / 60);
  const s = totalS % 60;
  const d = Math.floor((safe % 1000) / 100);
  const mm = h > 0 ? String(m).padStart(2, "0") : String(m).padStart(2, "0");
  const base = `${h > 0 ? `${h}:` : ""}${mm}:${String(s).padStart(2, "0")}`;
  return tenths ? `${base}.${d}` : base;
}

/** Spoken form for screen readers: "1 minute 22 seconds". */
export function spokenTime(ms: number): string {
  const totalS = Math.floor(Math.max(0, ms) / 1000);
  const h = Math.floor(totalS / 3600);
  const m = Math.floor((totalS % 3600) / 60);
  const s = totalS % 60;
  const parts: string[] = [];
  if (h) parts.push(`${h} hour${h === 1 ? "" : "s"}`);
  if (m) parts.push(`${m} minute${m === 1 ? "" : "s"}`);
  parts.push(`${s} second${s === 1 ? "" : "s"}`);
  return parts.join(" ");
}
