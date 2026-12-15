import type { Meta, StoryObj } from "@storybook/react-vite";

import { EventsPage } from "@/features/events/EventsPage";
import { sampleEvent } from "@/stories/fixtures/p5-data";
import { WithFakeApi } from "@/stories/fixtures/WithFakeApi";

const meta = { title: "Pages/Events", parameters: { layout: "fullscreen" } } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

const MANY = Array.from({ length: 400 }, (_, i) => sampleEvent(i));

export const Feed: Story = {
  render: () => (
    <WithFakeApi>
      <EventsPage />
    </WithFakeApi>
  ),
};
export const FourHundredEvents: Story = {
  name: "400 events (virtualised)",
  render: () => (
    <WithFakeApi route={(_m, url) => (url.includes("/api/v1/events") ? { status: 200, body: { items: MANY, next_cursor: null } } : undefined)}>
      <EventsPage />
    </WithFakeApi>
  ),
};
export const Empty: Story = {
  render: () => (
    <WithFakeApi scenario="empty">
      <EventsPage />
    </WithFakeApi>
  ),
};
export const Loading: Story = {
  render: () => (
    <WithFakeApi scenario="loading">
      <EventsPage />
    </WithFakeApi>
  ),
};
export const ErrorState: Story = {
  name: "Error",
  render: () => (
    <WithFakeApi scenario="error">
      <EventsPage />
    </WithFakeApi>
  ),
};
export const Paused: Story = {
  name: "Paused (inference down)",
  render: () => (
    <WithFakeApi scenario="paused">
      <EventsPage />
    </WithFakeApi>
  ),
};
