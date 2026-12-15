import type { SettingsItem } from "@/features/detail/highDetail";

/** "Stream settings: 1 note", "…: 2 notes", "…: 1 problem", "…: 1 problem, 2 notes". Nothing when there is nothing. */
export function settingsMarkerLabel(items: readonly SettingsItem[]): string | null {
  const problems = items.filter((i) => i.kind === "problem").length;
  const notes = items.length - problems;
  if (items.length === 0) return null;
  const part = (n: number, word: string) => `${String(n)} ${word}${n === 1 ? "" : "s"}`;
  const said = [problems ? part(problems, "problem") : null, notes ? part(notes, "note") : null].filter(Boolean).join(", ");
  return `Stream settings: ${said}`;
}
