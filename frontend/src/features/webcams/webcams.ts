/** Helpers of the public webcam gallery (docs/webcams.md). Nothing here fetches. */
import type { Webcam } from "./types";

export type TermsStatus = Webcam["terms_status"];

/** The owner's terms in plain words: what the list found, shown with the quote, never colour alone. */
export const TERMS: Record<TermsStatus, { label: string; text: string }> = {
  permits: { label: "Owner permits this use", text: "The owner states open use of this feed." },
  unclear: { label: "Terms unclear", text: "No statement was found that covers use by other software." },
  restricts: { label: "Owner's terms restrict this use", text: "The owner's terms limit automated or software use of this feed." },
};

/** "bird" is "Birds"; unknown categories are shown as they are, capitalised. */
const PLURAL: Record<string, string> = {
  street: "Streets and roads",
  skyline: "Skylines",
  harbour: "Harbours and ports",
  weather: "Weather",
  space: "Space",
  landscape: "Landscapes",
  wildlife: "Wildlife",
  bird: "Birds",
  aquarium: "Aquariums",
  rail: "Rail",
  airport: "Airports",
  beach: "Beaches",
  mountain: "Mountains and snow",
};

export function categoryLabel(category: string): string {
  return PLURAL[category] ?? `${category.charAt(0).toUpperCase()}${category.slice(1)}`;
}

export type Filters = { query: string; category: string | null; terms: TermsStatus | null };

export const NO_FILTERS: Filters = { query: "", category: null, terms: null };

function haystack(cam: Webcam): string {
  return [cam.title, cam.place, cam.category, cam.shows, cam.owner ?? "", ...cam.asks.map((a) => a.question)].join(" ").toLowerCase();
}

export function filterCams(cams: readonly Webcam[], filters: Filters): Webcam[] {
  const words = filters.query.toLowerCase().split(/\s+/).filter(Boolean);
  return cams.filter(
    (cam) =>
      (filters.category === null || cam.category === filters.category) &&
      (filters.terms === null || cam.terms_status === filters.terms) &&
      words.every((w) => haystack(cam).includes(w)),
  );
}

/** Categories in the order of the list, with how many cams each has. */
export function categoriesOf(cams: readonly Webcam[]): { category: string; count: number }[] {
  const counts = new Map<string, number>();
  for (const cam of cams) counts.set(cam.category, (counts.get(cam.category) ?? 0) + 1);
  return [...counts.entries()].map(([category, count]) => ({ category, count })).sort((a, b) => b.count - a.count || a.category.localeCompare(b.category));
}

export type Group = { category: string; cams: Webcam[] };

/** Cams grouped by category, the biggest group first. */
export function groupByCategory(cams: readonly Webcam[]): Group[] {
  const order = categoriesOf(cams).map((c) => c.category);
  return order.map((category) => ({ category, cams: cams.filter((c) => c.category === category) }));
}

/** The time at the camera now ("14:05") and its hour, from its IANA zone; null when none or unknown. */
export function localTimeAt(timezone: string | null | undefined, now: number): { text: string; hour: number } | null {
  if (!timezone) return null;
  try {
    const parts = new Intl.DateTimeFormat("en-GB", { timeZone: timezone, hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).formatToParts(new Date(now));
    const hour = Number(parts.find((p) => p.type === "hour")?.value);
    const minute = parts.find((p) => p.type === "minute")?.value ?? "00";
    if (!Number.isFinite(hour)) return null;
    return { text: `${String(hour).padStart(2, "0")}:${minute}`, hour };
  } catch {
    return null;
  }
}

/** A hint only: the sun is not computed. 06:00 to 18:59 is day, the rest night. */
export function dayNight(hour: number): "day" | "night" {
  return hour >= 6 && hour < 19 ? "day" : "night";
}

/** A name for the new stream: the cam's title, with a number when that name is taken. */
export function freeName(title: string, taken: readonly string[]): string {
  if (!taken.includes(title)) return title;
  for (let n = 2; n < 100; n++) {
    const candidate = `${title} (${String(n)})`;
    if (!taken.includes(candidate)) return candidate;
  }
  return `${title} (${String(Date.now())})`;
}

/** "added on this install" for the cams of this install's own lists. */
export function isLocal(cam: Pick<Webcam, "source">): boolean {
  return cam.source === "local";
}
