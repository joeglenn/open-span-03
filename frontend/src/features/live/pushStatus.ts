import type { StatusTone } from "@/components/StatusPill";

import type { PushCloseReason, PushState } from "./pushClient";

export const CLOSED_TEXT: Record<PushCloseReason, string> = {
  session: "Your session ended. Sign in again, then start the capture again.",
  forbidden: "The server refused this page's address. Open Open-Span-03 at its own address.",
  not_found: "This stream no longer exists.",
  not_push: "This stream does not take frames from the browser.",
  second_producer:
    "Another tab or device is already sending to this stream; only one may send at a time. Stop it there, then try again.",
  idle: "Stopped: nothing was sent for a minute (a tab in the background sends nothing). Try again to carry on.",
  ended: "The camera or the screen share was turned off.",
};

export const REJECTION_TEXT: Record<string, string> = {
  too_large: "A frame was larger than the server takes; the next ones are sent smaller.",
  too_fast: "Frames came faster than the server takes; sending slows down.",
  not_jpeg: "A frame was not a complete JPEG.",
  bad_dimensions: "A frame's size was outside what the server takes.",
};

/** One line about the capture's state, with a tone for the dot. */
export function pushStatus(state: PushState): { tone: StatusTone; text: string } {
  if (state.connection === "closed") {
    return { tone: state.closeReason === "ended" ? "idle" : "down", text: state.closeReason ? CLOSED_TEXT[state.closeReason] : "Stopped." };
  }
  if (state.connection === "connecting") return { tone: "idle", text: "Connecting…" };
  if (state.connection === "reconnecting") {
    const s = state.retryAt ? Math.max(0, Math.ceil((state.retryAt - Date.now()) / 1000)) : 0;
    return { tone: "warn", text: s > 0 ? `Connection lost; reconnecting in about ${s} s.` : "Connection lost; reconnecting." };
  }
  if (!state.watching) {
    return { tone: "warn", text: "Connected. Frames are analysed once the stream is started." };
  }
  return { tone: "ok", text: `Sending ${state.limits ? Math.min(5, state.limits.max_fps) : 5} frames a second.` };
}
