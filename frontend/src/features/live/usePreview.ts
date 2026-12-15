import { useEffect, useMemo, useState, useSyncExternalStore } from "react";

import type { PreviewFrame } from "@/components/video-stage/VideoStage";

import { bitmapDecoder, PreviewClient, type PreviewState } from "./previewClient";

/** How often the latency badge is refreshed between frames (it grows when frames stop). */
const LATENCY_TICK_MS = 500;

export type LivePreview = {
  frame: PreviewFrame | null;
  /** Now minus the shown frame's `wall_ms`; null without a frame. */
  latencyMs: number | null;
  connection: PreviewState<ImageBitmap>["connection"];
  client: PreviewClient | null;
};

const idle = (): (() => void) => () => undefined;
const nothing = (): null => null;

/** The preview socket of `runId` while `enabled` (a live run being followed). */
export function usePreview(runId: string | null, enabled: boolean): LivePreview {
  const client = useMemo(
    () =>
      runId && enabled && typeof WebSocket !== "undefined"
        ? new PreviewClient<ImageBitmap>({
            runId,
            decode: bitmapDecoder,
            release: (image) => {
              image.close();
            },
          })
        : null,
    [runId, enabled],
  );
  useEffect(() => {
    if (!client) return;
    client.start();
    return () => {
      client.stop();
    };
  }, [client]);
  const state = useSyncExternalStore(client?.subscribe ?? idle, client?.getSnapshot ?? nothing, nothing);

  const [now, setNow] = useState(() => Date.now());
  const raw = state?.frame ?? null;
  useEffect(() => {
    if (!raw) return;
    const id = window.setInterval(() => {
      setNow(Date.now());
    }, LATENCY_TICK_MS);
    return () => {
      window.clearInterval(id);
    };
  }, [raw]);

  const frame = useMemo<PreviewFrame | null>(
    () => (raw ? { image: raw.image, width: raw.width, height: raw.height, tMs: raw.tMs, wallMs: raw.wallMs } : null),
    [raw],
  );
  return {
    frame,
    // The tick lags a new frame by up to half a second: count from its arrival at least.
    latencyMs: raw ? Math.max(0, Math.max(now, raw.receivedAt) - raw.wallMs) : null,
    connection: state?.connection ?? "connecting",
    client,
  };
}
