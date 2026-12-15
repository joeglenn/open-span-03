import type { Meta, StoryObj } from "@storybook/react-vite";
import { useMemo, useState, type ReactNode } from "react";

import type { OverlayLayer } from "@/components/video-stage/OverlayCanvas";
import { drawBoxes, isNoHeatmap } from "@/components/video-stage/localization";
import { OverlayControls } from "@/components/video-stage/OverlayControls";
import { VideoStage } from "@/components/video-stage/VideoStage";
import { heuristicCompile } from "@/features/watch/api/mock/compile";
import { drawScene } from "@/features/watch/api/mock/scene";
import { localizationAt, seedOf, type ScriptAsk } from "@/features/watch/api/mock/script";
import { StageBanner } from "@/features/watch/WatchView";

function scriptAsk(question: string): ScriptAsk {
  return { id: "a1", spec: heuristicCompile(question), createdAt: -20_000, enabled: true, seed: seedOf(question) };
}

const PERSON = scriptAsk("Is there a person?");
const PEOPLE = scriptAsk("How many people?");
const T = 22_400;

function frameAt(t: number, ask: ScriptAsk): string {
  const canvas = document.createElement("canvas");
  canvas.width = 640;
  canvas.height = 360;
  const ctx = canvas.getContext("2d");
  if (!ctx) return "";
  drawScene(ctx, t, [ask]);
  return canvas.toDataURL("image/jpeg", 0.85);
}

function Stage({
  overlay = true,
  banner,
  ask = PERSON,
  staleMs = 0,
  toggles = 1,
}: {
  overlay?: boolean;
  banner?: ReactNode;
  ask?: ScriptAsk;
  /** Draw the localization as if it belonged to a frame this much older. */
  staleMs?: number;
  /** How many overlay toggles the toolbar shows (the rest are other asks). */
  toggles?: number;
}) {
  const url = useMemo(() => frameAt(T, ask), [ask]);
  const [opacity, setOpacity] = useState(0.6);
  const [on, setOn] = useState(overlay);
  const loc = localizationAt(ask, T - staleMs);
  const target = ask.spec.target ?? "";
  const layers: OverlayLayer[] =
    on && loc
      ? [
          {
            id: "a1",
            label: target,
            heatmap: isNoHeatmap(loc.w, loc.h) ? null : { w: loc.w, h: loc.h, grid: loc.grid },
            boxes: drawBoxes(loc, target),
            stale: staleMs > 0 ? { ageMs: staleMs } : null,
            source: "detector",
          },
        ]
      : [];
  const others = ["vehicle", "street lights", "dog", "bicycle", "bags left behind", "camera", "food"];
  return (
    <div className="flex max-w-4xl flex-col gap-3">
      <VideoStage
        source={{ kind: "frames", frameUrl: () => url }}
        timeMs={T}
        playing={false}
        answersPerSecond={2.1}
        layers={layers}
        opacity={opacity}
        banner={banner}
      />
      <OverlayControls
        toggles={[
          { id: "a1", label: `1 · ${target}`, on },
          ...others.slice(0, toggles - 1).map((label, i) => ({ id: `o${String(i)}`, label: `${String(i + 2)} · ${label}`, on: false })),
        ]}
        onToggle={(id, value) => {
          if (id === "a1") setOn(value);
        }}
        opacity={opacity}
        onOpacity={setOpacity}
        sources={layers.length ? ["detector"] : []}
      />
    </div>
  );
}

const meta = { title: "Watch/VideoStage" } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

export const WithHeatmapAndBoxes: Story = { render: () => <Stage /> };
/** A count ask: every object has its own number and colour, the same across beats. */
export const TrackedObjects: Story = { render: () => <Stage ask={PEOPLE} /> };
/** The result belongs to an earlier frame than the one shown: dashed, with its age. */
export const StaleBoxes: Story = { render: () => <Stage ask={PEOPLE} staleMs={600} /> };
/** Eight asks that locate something: the toggles stay on one row, the rest in "More". */
export const EightOverlayToggles: Story = { render: () => <Stage toggles={8} /> };
export const OverlayOff: Story = { render: () => <Stage overlay={false} /> };
export const NoPicture: Story = {
  render: () => (
    <div className="max-w-4xl">
      <VideoStage source={{ kind: "none" }} timeMs={0} playing={false} answersPerSecond={0} layers={[]} opacity={0.6} />
    </div>
  ),
};
export const Paused: Story = {
  render: () => (
    <Stage
      banner={
        <StageBanner tone="paused" title="Inference is unavailable">
          The stream is still recorded; answers resume when the decision model is back.
        </StageBanner>
      }
    />
  ),
};
export const Offline: Story = {
  render: () => (
    <Stage
      banner={
        <StageBanner tone="offline" title="Offline">
          Lost the connection to Open-Span-03. Showing the last answers; reconnecting in about 4 s.
        </StageBanner>
      }
    />
  ),
};
