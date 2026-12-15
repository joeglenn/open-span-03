import type { Meta, StoryObj } from "@storybook/react-vite";

import { SystemPage } from "@/app/SystemPage";
import {
  PERCEPTION_DOWN_EARLIER,
  PERCEPTION_DOWN_NEVER,
  PERCEPTION_IDLE,
  PERCEPTION_LOADED,
  PERCEPTION_NOT_SET_UP,
  PERCEPTION_PROBLEM,
  PERCEPTION_SPARSE,
  PERCEPTION_STATUS_ONLY,
  statusWith,
} from "@/stories/fixtures/perception-data";
import { WithFakeApi } from "@/stories/fixtures/WithFakeApi";
import { NOT_LOADED } from "@/features/system/perception";

const meta = { title: "System/Perception panel", parameters: { layout: "fullscreen" } } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

function System({ body }: { body: object }) {
  return (
    <WithFakeApi route={(m, url) => (m === "GET" && url.endsWith("/system/status") ? { status: 200, body } : undefined)}>
      <SystemPage />
    </WithFakeApi>
  );
}

export const Loaded: Story = { name: "Everything loaded", render: () => <System body={statusWith(PERCEPTION_LOADED)} /> };
export const Idle: Story = {
  name: "Idle: not loaded, loads when a stream needs it",
  render: () => <System body={statusWith(PERCEPTION_IDLE, { state: "ready", detail: NOT_LOADED })} />,
};
export const Problems: Story = { name: "A detector could not be set up", render: () => <System body={statusWith(PERCEPTION_PROBLEM)} /> };
export const Partial: Story = { name: "Partial: the service reports little", render: () => <System body={statusWith(PERCEPTION_SPARSE)} /> };
export const StatusOnly: Story = { name: "Partial: the service sent no details", render: () => <System body={statusWith(PERCEPTION_STATUS_ONLY)} /> };
export const DownEarlier: Story = {
  name: "Down: the last reading, greyed, with its age",
  render: () => <System body={statusWith(PERCEPTION_DOWN_EARLIER, { state: "down", detail: "perception: cannot reach the endpoint" })} />,
};
export const DownNever: Story = { name: "Down: never read", render: () => <System body={statusWith(PERCEPTION_DOWN_NEVER, { state: "down" })} /> };
export const Warming: Story = {
  name: "Warming up: no reading yet",
  render: () => <System body={statusWith({ ...PERCEPTION_DOWN_NEVER, state: "warming" }, { state: "warming" })} />,
};
export const NotSetUp: Story = { name: "Not set up (optional)", render: () => <System body={statusWith(PERCEPTION_NOT_SET_UP)} /> };
export const Loading: Story = {
  name: "Loading the status",
  render: () => (
    <WithFakeApi route={(m, url) => (m === "GET" && url.endsWith("/system/status") ? { status: 200, body: {}, delayMs: 3_600_000 } : undefined)}>
      <SystemPage />
    </WithFakeApi>
  ),
};
