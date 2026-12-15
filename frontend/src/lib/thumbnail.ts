/**
 * A smaller copy of a picture the API serves: `?max_px=N` bounds the longest side (the server
 * picks the largest standard size not above it, makes it once and caches it). Without it, a
 * 1280x720 frame is decoded for a 240 px row, which is what runs a phone out of memory on a
 * long list. Pictures from other places are returned as they are.
 */
export function withMaxPx(url: string | null | undefined, maxPx: number | undefined): string | null {
  if (url === null || url === undefined) return null;
  if (maxPx === undefined || !url.startsWith("/api/") || url.includes("max_px=")) return url;
  return `${url}${url.includes("?") ? "&" : "?"}max_px=${String(Math.round(maxPx))}`;
}

/** Pixel widths asked for each place a picture is shown (about twice its size on screen, for sharp screens). */
export const THUMB_PX = {
  eventRow: 240,
} as const;
