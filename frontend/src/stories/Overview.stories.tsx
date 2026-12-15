import type { Meta, StoryObj } from "@storybook/react-vite";

import { Onboarding, OverviewPage } from "@/features/overview/OverviewPage";
import { WithFakeApi } from "@/stories/fixtures/WithFakeApi";

const meta = { title: "Pages/Overview", parameters: { layout: "fullscreen" } } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

type Scenario = "data" | "empty" | "error" | "paused" | "loading";
const page = (scenario: Scenario) => (
  <WithFakeApi scenario={scenario}>
    <OverviewPage />
  </WithFakeApi>
);

export const Running: Story = { name: "Counters, running streams, recent events", render: () => page("data") };
export const FreshInstall: Story = { name: "Fresh install: three steps", render: () => page("empty") };
export const Loading: Story = { render: () => page("loading") };
export const ErrorState: Story = { name: "Error", render: () => page("error") };
export const Paused: Story = { name: "Paused (inference down)", render: () => page("paused") };
export const Steps: Story = {
  name: "Onboarding steps",
  render: () => (
    <div className="mx-auto max-w-[1440px] p-8">
      <Onboarding status={{ state: "loading" }} />
    </div>
  ),
};
