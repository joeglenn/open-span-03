import type { Meta, StoryObj } from "@storybook/react-vite";

import { ReadOnlyNotice } from "@/app/ReadOnlyNotice";
import { ReadOnlyContext } from "@/components/ui/read-only";
import { MonitorsPage } from "@/features/monitors/MonitorsPage";
import { WithFakeApi } from "@/stories/fixtures/WithFakeApi";

const meta = { title: "States/Read-only", parameters: { layout: "fullscreen" } } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

export const ReadOnlyMonitors: Story = {
  name: "Read-only sign-in: change buttons off, with a reason",
  render: () => (
    <ReadOnlyContext value>
      <ReadOnlyNotice />
      <WithFakeApi>
        <MonitorsPage />
      </WithFakeApi>
    </ReadOnlyContext>
  ),
};
