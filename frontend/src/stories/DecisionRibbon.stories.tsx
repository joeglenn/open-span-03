import type { Meta, StoryObj } from "@storybook/react-vite";
import { useMemo, useState } from "react";

import type { View } from "@/components/decision-ribbon/binning";
import { DecisionRibbon, type RibbonEvent, type RibbonTrack } from "@/components/decision-ribbon/DecisionRibbon";
import { heuristicCompile } from "@/features/watch/api/mock/compile";
import { BEAT_MS, decisionAt, eventsIn, seedOf, type ScriptAsk } from "@/features/watch/api/mock/script";
import { Track } from "@/features/watch/store/track";

const QUESTIONS = [
  "Is there a person?",
  "Are the street lights on?",
  "How many people?",
  "Which vehicle is passing?",
  "Is the street crowded?",
  "Looking at the camera?",
  "Is she holding food?",
  "How many animals?",
];

function build(count: number, durationMs: number) {
  const asks: ScriptAsk[] = QUESTIONS.slice(0, count).map((q, i) => ({
    id: `a${i}`,
    spec: heuristicCompile(q),
    createdAt: 0,
    enabled: i !== 5,
    seed: seedOf(q),
  }));
  const tracks: RibbonTrack[] = asks.map((a, i) => {
    const track = new Track(durationMs / BEAT_MS + 1);
    for (let t = 0; t <= durationMs; t += BEAT_MS) {
      const d = decisionAt(a, t);
      track.insert(t, d.answer, d.confidence, d.carried);
    }
    return { id: a.id, label: QUESTIONS[i] ?? "", spec: a.spec, track, history: undefined, enabled: a.enabled };
  });
  const events: RibbonEvent[] = asks.flatMap((a) =>
    eventsIn(a, -1, durationMs).map((e) => ({ id: e.id, askId: e.ask_id, t: e.t_ms, kind: e.kind, label: e.to ?? "" })),
  );
  return { tracks, events };
}

function Ribbon({ count, durationMs, span }: { count: number; durationMs: number; span: number }) {
  const data = useMemo(() => build(count, durationMs), [count, durationMs]);
  const [view, setView] = useState<View>({ start: Math.max(0, durationMs - span), end: Math.max(durationMs, span) });
  const [playhead, setPlayhead] = useState(durationMs - Math.min(span, durationMs) / 3);
  const [live, setLive] = useState(false);
  return (
    <DecisionRibbon
      tracks={data.tracks}
      events={data.events}
      version={0}
      view={view}
      onViewChange={setView}
      playhead={playhead}
      onScrub={(t) => {
        setPlayhead(t);
        setLive(false);
      }}
      head={durationMs}
      live={live}
      onLive={() => {
        setLive(true);
        setPlayhead(durationMs);
      }}
    />
  );
}

const meta = { title: "Watch/DecisionRibbon" } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

export const OneMinute: Story = { render: () => <Ribbon count={4} durationMs={90_000} span={60_000} /> };
export const ZoomedIn: Story = { render: () => <Ribbon count={4} durationMs={90_000} span={8_000} /> };
export const TwoHoursEightAsks: Story = {
  name: "2 h, 8 asks, zoomed out",
  render: () => <Ribbon count={8} durationMs={2 * 3600_000} span={2 * 3600_000} />,
};
export const Empty: Story = { render: () => <Ribbon count={0} durationMs={0} span={60_000} /> };
