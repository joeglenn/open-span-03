import type { Meta, StoryObj } from "@storybook/react-vite";
import { useMemo } from "react";

import { AddAsk } from "@/features/watch/AddAsk";
import { AdvancedDrawer } from "@/features/watch/AdvancedDrawer";
import { WatchApiContext } from "@/features/watch/api-context";
import { heuristicCompile } from "@/features/watch/api/mock/compile";
import { createMockWatchApi, type MockScenario } from "@/features/watch/api/mock/mockWatchApi";
import { EventList } from "@/features/watch/EventList";
import { LivePage } from "@/features/watch/LivePage";

function Live({ scenario }: { scenario: MockScenario }) {
  const api = useMemo(() => createMockWatchApi({ scenario }), [scenario]);
  return (
    <WatchApiContext value={api}>
      <LivePage />
    </WatchApiContext>
  );
}

const meta = { title: "Watch/Live page", parameters: { layout: "fullscreen" } } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

export const WithData: Story = { render: () => <Live scenario="default" /> };
export const Empty: Story = { render: () => <Live scenario="empty" /> };
export const Paused: Story = { render: () => <Live scenario="paused" /> };
export const Offline: Story = { render: () => <Live scenario="offline" /> };
export const ErrorState: Story = { name: "Error", render: () => <Live scenario="error" /> };
export const UnknownState: Story = { name: "Unknown: no clear reading for 16 s", render: () => <Live scenario="unknown" /> };
export const ReasonDiskFull: Story = { name: "Reason: disk full (note, still live)", render: () => <Live scenario="disk-full" /> };
export const ReasonDatabaseDown: Story = { name: "Reason: database away (long detail, whole)", render: () => <Live scenario="database-down" /> };
export const ReasonFastSlow: Story = { name: "Reason: decision model slow", render: () => <Live scenario="fast-slow" /> };
export const ReasonRestarting: Story = { name: "Reason: a stage is restarting", render: () => <Live scenario="restarting" /> };
export const ReasonDeepSlow: Story = { name: "Reason: deep model slow (changes unconfirmed)", render: () => <Live scenario="deep-slow" /> };
export const LimitedBySource: Story = { name: "Rate: the camera is slow (limited_by source)", render: () => <Live scenario="limited-source" /> };
export const LimitedByScene: Story = { name: "Rate: a still picture, readings carried (limited_by scene)", render: () => <Live scenario="limited-scene" /> };
export const LimitedByModel: Story = { name: "Rate: the models cannot keep up (limited_by model)", render: () => <Live scenario="limited-model" /> };
export const TwoHours: Story = { name: "2 h of data, 8 asks", render: () => <Live scenario="long" /> };

export const AddAskPreview: Story = {
  render: () => {
    const api = createMockWatchApi({ scenario: "empty" });
    return (
      <WatchApiContext value={api}>
        <div className="max-w-md">
          <AddAsk streamId="s" onSave={() => Promise.resolve()} onAdvanced={() => undefined} />
        </div>
      </WatchApiContext>
    );
  },
};

export const AdvancedDrawerOpen: Story = {
  render: () => (
    <AdvancedDrawer
      open
      onOpenChange={() => undefined}
      title="New ask: Advanced"
      question="Which vehicle is passing?"
      spec={heuristicCompile("Which vehicle is passing?")}
      onSave={() => Promise.resolve()}
    />
  ),
};

export const Events: Story = {
  render: () => (
    <div className="max-w-md">
      <EventList
        asks={[
          { id: "a1", stream_id: "s", question: "Is there a person?", spec: heuristicCompile("Is there a person?"), enabled: true, position: 0, created_at: "" },
          { id: "a2", stream_id: "s", question: "Which vehicle is passing?", spec: heuristicCompile("Which vehicle is passing?"), enabled: true, position: 1, created_at: "" },
        ]}
        events={[
          { id: "e1", ask_id: "a1", kind: "state_change", to: "on", t_ms: 13_000 },
          { id: "e2", ask_id: "a2", kind: "state_change", to: "motorbike", t_ms: 18_000 },
          { id: "e3", ask_id: "a2", kind: "alert", to: "tricycle", t_ms: 26_400 },
        ]}
        onSeek={() => undefined}
      />
    </div>
  ),
};
