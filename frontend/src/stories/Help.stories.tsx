import type { Meta, StoryObj } from "@storybook/react-vite";
import { Brain, BellRing } from "lucide-react";

import { OnboardingEmpty } from "@/components/OnboardingEmpty";
import { Button } from "@/components/ui/button";
import { ShortcutsDialog } from "@/features/help/ShortcutsDialog";

const meta = { title: "Help/Shortcuts and onboarding", parameters: { layout: "fullscreen" } } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

export const ShortcutsList: Story = {
  name: "Keyboard shortcuts dialog (from the shared table)",
  render: () => <ShortcutsDialog open onClose={() => undefined} />,
};

export const EmptyWithTemplate: Story = {
  name: "Onboarding empty state",
  render: () => (
    <div className="mx-auto max-w-3xl p-8">
      <OnboardingEmpty icon={BellRing} title="No events">
        When an answer flips, for example from no to yes, the event lands here with its frame. Run a demo clip and its first
        events appear here as answers change.
      </OnboardingEmpty>
    </div>
  ),
};

export const EmptyWithFirstStep: Story = {
  name: "Onboarding empty state with the page's own first step",
  render: () => (
    <div className="mx-auto max-w-3xl p-8">
      <OnboardingEmpty icon={Brain} title="Nothing remembered yet" first={<Button>Open the Library</Button>}>
        While it watches, Open-Span-03 keeps short notes and keyframes. Search them here.
      </OnboardingEmpty>
    </div>
  ),
};
