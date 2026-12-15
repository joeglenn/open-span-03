/*
 * The one browser capture of this tab: a webcam or shared screen feeding a push stream.
 * It lives outside any page, so it keeps sending while the user moves around the app;
 * the header shows it and can stop it.
 */
import { useSyncExternalStore } from "react";

import { canvasGrabber, PushClient } from "./pushClient";

export type CaptureKind = "webcam" | "screen";

export type CaptureSession = {
  kind: CaptureKind;
  streamId: string;
  streamName: string;
  media: MediaStream;
  client: PushClient;
  /** The hidden element the frames are drawn from. */
  video: HTMLVideoElement;
};

/** Why capture cannot start here, in words; null when it can. */
export function captureUnavailable(kind: CaptureKind): string | null {
  if (typeof window === "undefined") return "No browser.";
  if (!window.isSecureContext) {
    return "The browser only shares a camera or the screen with pages served over HTTPS or from localhost. Open Open-Span-03 at an https:// address (or on this machine at http://localhost), then try again.";
  }
  const devices = navigator.mediaDevices as MediaDevices | undefined;
  if (kind === "webcam" && typeof devices?.getUserMedia !== "function") return "This browser cannot use a camera.";
  if (kind === "screen" && typeof devices?.getDisplayMedia !== "function") return "This browser cannot share the screen.";
  return null;
}

/** Ask the browser for the camera or the screen (needs a user gesture). */
export async function acquireMedia(kind: CaptureKind): Promise<MediaStream> {
  const video = { frameRate: { ideal: 15, max: 30 }, width: { ideal: 1280 }, height: { ideal: 720 } };
  return kind === "webcam"
    ? navigator.mediaDevices.getUserMedia({ video, audio: false })
    : navigator.mediaDevices.getDisplayMedia({ video: { frameRate: { ideal: 5, max: 15 } }, audio: false });
}

/** Plain words for a getUserMedia / getDisplayMedia failure. */
export function describeMediaError(error: unknown, kind: CaptureKind): string {
  const name = error instanceof DOMException ? error.name : "";
  switch (name) {
    case "NotAllowedError":
      return kind === "webcam"
        ? "The browser was not allowed to use the camera. Allow it in the address bar's site settings, then try again."
        : "Screen sharing was cancelled or not allowed.";
    case "NotFoundError":
      return "No camera was found on this device.";
    case "NotReadableError":
      return "The camera is in use by another program, or the system refused it.";
    case "OverconstrainedError":
      return "The camera cannot deliver a usable picture size.";
    default:
      return kind === "webcam" ? "The camera could not be started." : "The screen could not be shared.";
  }
}

let current: CaptureSession | null = null;
const listeners = new Set<() => void>();

function notify(): void {
  listeners.forEach((listener) => {
    listener();
  });
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function getCapture(): CaptureSession | null {
  return current;
}

/** Start sending `media` into the push stream `streamId` (stops any capture already running). */
export function startCapture(kind: CaptureKind, streamId: string, streamName: string, media: MediaStream): CaptureSession {
  stopCapture();
  const video = document.createElement("video");
  video.muted = true;
  video.playsInline = true;
  video.srcObject = media;
  void video.play().catch(() => undefined);
  const client = new PushClient({ streamId, grab: canvasGrabber(video) });
  const session: CaptureSession = { kind, streamId, streamName, media, client, video };
  // The user ends sharing from the browser's own bar: stop sending, keep the session so
  // the page can say why it stopped.
  for (const track of media.getVideoTracks()) {
    track.addEventListener("ended", () => {
      if (current === session) client.stop("ended");
    });
  }
  current = session;
  client.start();
  notify();
  return session;
}

/** Stop the capture: the camera light goes off and the socket closes. */
export function stopCapture(): void {
  const session = current;
  if (!session) return;
  current = null;
  session.client.stop();
  for (const track of session.media.getTracks()) track.stop();
  session.video.srcObject = null;
  notify();
}

export function useCapture(): CaptureSession | null {
  return useSyncExternalStore(subscribe, getCapture, () => null);
}
