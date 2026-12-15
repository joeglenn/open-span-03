/**
 * What a link problem means and what to do about it. The server's `detail` is the sentence for
 * people; this adds the next step per stable code (docs/sources.md, "Coded reasons"). Nothing
 * here reads wording: only the code picks the advice.
 */
import type { LinkProblem } from "./types";

type Advice = { sentence: string; todo: string };

const ADVICE: Record<string, Advice> = {
  resolver_missing: {
    sentence: "This is a web page, and the optional link resolver is not installed on this server.",
    todo: "Install it with pip install 'openspan03[webcams]' (the Docker image has it), or paste the camera's direct stream address instead (rtsp://, or an .m3u8 playlist).",
  },
  resolver_failed: { sentence: "The resolver could not read that page.", todo: "Try again in a moment, or paste the camera's direct stream address." },
  resolver_timeout: { sentence: "Looking up that page took too long.", todo: "Try again; if it keeps happening, paste the direct stream address." },
  resolver_busy: { sentence: "This server is already looking up as many links as it allows.", todo: "Wait a few seconds and check again." },
  resolver_rate_limited: { sentence: "That link was looked up a moment ago.", todo: "Wait a few seconds and check again." },
  unsupported_link: {
    sentence: "That is a web page without a video stream Open-Span-03 knows how to find.",
    todo: "Paste a YouTube Live link, the page of a supported webcam site, or the camera's direct stream address (rtsp://, .m3u8, MJPEG).",
  },
  site_not_allowed: { sentence: "This server is set not to look up links from that site.", todo: "An admin can allow it with OPENSPAN03_RESOLVER_EXTRACTORS, or paste a direct stream address." },
  no_live_format: { sentence: "The page has no live stream Open-Span-03 can read.", todo: "Pick another feed, or paste the direct stream address if you have it." },
  feed_ended: { sentence: "That live broadcast has ended.", todo: "Pick a feed that is live now. Webcams that restart are usually at a new link." },
  feed_scheduled: { sentence: "That broadcast has not started yet.", todo: "Check again when it starts, or add it anyway: it will begin by itself once it is live." },
  feed_not_live: { sentence: "That link is a recording, not a live feed.", todo: "Use a live feed. A recording can be uploaded to the Library instead." },
  feed_private: { sentence: "That feed is private.", todo: "Ask its owner for a public link." },
  feed_removed: { sentence: "That feed was removed or no longer exists.", todo: "Look for the owner's current link." },
  feed_geo_blocked: { sentence: "That feed is not available from this server's country.", todo: "Pick a feed that is available here." },
  feed_login_required: { sentence: "That feed asks for a sign-in or an age check, which Open-Span-03 does not do.", todo: "Pick a feed that needs no sign-in." },
  link_expired: { sentence: "The looked-up video address expired.", todo: "Nothing to do: it is looked up again by itself." },
  blocked: { sentence: "That address is refused by this server's address policy.", todo: "Paste the stream address itself (an RTSP or HLS address). Web pages on local or reserved addresses are not looked up, and this server refuses some addresses outright." },
  unreachable: { sentence: "That address cannot be reached from this server.", todo: "Check the address and that the camera is online, then check again." },
};

const GENERIC: Advice = { sentence: "That link cannot be watched right now.", todo: "Check the link, then try again." };

/** Link reason codes: a camera or feed in trouble, shown like the camera reasons (`health.ts`). */
export const LINK_CODE_LIST: readonly string[] = Object.keys(ADVICE).filter((c) => c !== "unreachable" && c !== "blocked");
export const LINK_CODES: ReadonlySet<string> = new Set(Object.keys(ADVICE));

export function isLinkCode(code: string | null | undefined): boolean {
  return code !== null && code !== undefined && LINK_CODES.has(code);
}

/** The sentence (the server's own `detail`, else ours) and the next step for a problem code. */
export function linkProblemText(problem: Pick<LinkProblem, "code" | "detail">): Advice {
  const advice = ADVICE[problem.code] ?? GENERIC;
  const detail = problem.detail.trim();
  return { sentence: detail === "" ? advice.sentence : detail, todo: advice.todo };
}

/** `link.rate_limited` carries `Retry-After`: the wait in words. */
export function rateLimitedText(retryAfterS: number | undefined): string {
  return retryAfterS === undefined
    ? "Too many link checks just now. Wait a moment and check again."
    : `Too many link checks just now. Check again in ${String(Math.max(1, Math.ceil(retryAfterS)))} s.`;
}

/** "1280 × 720", or null when the check did not read a size. */
export function sizeText(width: number | null, height: number | null): string | null {
  return width && height ? `${String(width)} × ${String(height)}` : null;
}
