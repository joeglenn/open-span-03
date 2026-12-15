import type { Meta, StoryObj } from "@storybook/react-vite";
import { useEffect, useState } from "react";

import { VideoStage, type PreviewFrame } from "@/components/video-stage/VideoStage";
import { CaptureButtons, CaptureStatus } from "@/features/live/CaptureControls";
import type { PushState } from "@/features/live/pushClient";
import { drawScene } from "@/features/watch/api/mock/scene";

const meta = { title: "Live/Preview stage and capture" } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

/** A preview frame as the socket would deliver it (drawn scene, 448 x 252: scaled up on the stage). */
function useFrame(latencyMs: number): PreviewFrame | null {
  const [frame, setFrame] = useState<PreviewFrame | null>(null);
  useEffect(() => {
    let t = 30_000;
    const tick = () => {
      const canvas = document.createElement("canvas");
      canvas.width = 448;
      canvas.height = 252;
      const ctx = canvas.getContext("2d");
      if (!ctx) return;
      drawScene(ctx, t, []);
      setFrame({ image: canvas, width: 448, height: 252, tMs: t, wallMs: Date.now() - latencyMs });
      t += 200;
    };
    tick();
    const id = window.setInterval(tick, 200);
    return () => {
      window.clearInterval(id);
    };
  }, [latencyMs]);
  return frame;
}

function Preview({ latencyMs }: { latencyMs: number }) {
  const frame = useFrame(latencyMs);
  return (
    <div className="max-w-4xl">
      <VideoStage source={{ kind: "preview", frame }} timeMs={frame?.tMs ?? 0} playing answersPerSecond={2} latencyMs={latencyMs} layers={[]} opacity={0.6} />
    </div>
  );
}

export const LivePreview: Story = { name: "Live preview (0.4 s behind)", render: () => <Preview latencyMs={400} /> };
export const LaggingPreview: Story = { name: "Live preview lagging (12 s)", render: () => <Preview latencyMs={12_000} /> };
export const WaitingForFrames: Story = {
  name: "Waiting for the first frame",
  render: () => (
    <div className="max-w-4xl">
      <VideoStage source={{ kind: "preview", frame: null }} timeMs={0} playing answersPerSecond={0} layers={[]} opacity={0.6} emptyText="Waiting for the camera's first frame." />
    </div>
  ),
};

const BASE: PushState = {
  connection: "open",
  closeReason: null,
  retryAt: null,
  watching: true,
  limits: { max_bytes: 2_000_000, max_fps: 10, burst: 10, max_width: 1920, max_height: 1080, idle_timeout_s: 60 },
  sent: 412,
  acked: 410,
  rejected: 0,
  lastRejection: null,
  streamState: "running",
  streamReason: null,
};

const STATES: { name: string; state: PushState }[] = [
  { name: "Sending", state: BASE },
  { name: "Connected, stream not started", state: { ...BASE, watching: false, acked: 0, sent: 3, rejected: 3, lastRejection: { reason: "not_watching", detail: null } } },
  { name: "A frame refused", state: { ...BASE, rejected: 1, lastRejection: { reason: "too_large", detail: null } } },
  { name: "Reconnecting", state: { ...BASE, connection: "reconnecting", retryAt: Date.now() + 4_000 } },
  { name: "Second producer", state: { ...BASE, connection: "closed", closeReason: "second_producer" } },
  { name: "Idle timeout", state: { ...BASE, connection: "closed", closeReason: "idle" } },
  { name: "Sharing ended", state: { ...BASE, connection: "closed", closeReason: "ended" } },
];

export const CaptureStates: Story = {
  name: "Capture states",
  render: () => (
    <div className="flex max-w-2xl flex-col gap-6">
      {STATES.map(({ name, state }) => (
        <section key={name} aria-label={name} className="rounded-lg border border-border bg-surface-1 p-4">
          <CaptureStatus kind="webcam" state={state} onRetry={() => undefined} onStop={() => undefined} />
        </section>
      ))}
    </div>
  ),
};

export const CaptureStart: Story = {
  name: "Use webcam / Share screen",
  render: () => <CaptureButtons onCapture={() => undefined} />,
};
