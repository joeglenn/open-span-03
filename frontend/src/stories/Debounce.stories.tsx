import type { Meta, StoryObj } from "@storybook/react-vite";

import { AskCard } from "@/components/ask-card/AskCard";
import { AdvancedDrawer } from "@/features/watch/AdvancedDrawer";
import { defaultHysteresis } from "@/features/watch/spec";

import { boolSpec } from "../../tests/watch/fixtures";

const meta = { title: "Watch/Yes-no debounce", parameters: { layout: "fullscreen" } } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

const noop = () => undefined;
const card = { question: "Is there a person at the gate?", index: 1, sparkline: [0.2, 0.9, 0.9, 0.1], rate: 2, target: "person", enabled: true, onToggle: noop, onEdit: noop, onDelete: noop };

export const NoClearReading: Story = {
  name: "Ask card: no clear reading for 14 s (the unknown state)",
  render: () => (
    <div className="flex max-w-md flex-col gap-3">
      <AskCard {...card} answer={{ tone: "no", text: "No", confidence: 0.92 }} />
      <AskCard {...card} answer={{ tone: "no", text: "No", confidence: 0.4 }} noReadingS={14} />
      <AskCard {...card} index={2} answer={{ tone: "yes", text: "Yes", confidence: 0.9 }} noReadingS={95} />
    </div>
  ),
};

export const DrawerNew: Story = {
  name: "Ask drawer: new ask (seconds, responsive)",
  render: () => <AdvancedDrawer open onOpenChange={noop} title="New ask: Advanced" question="Is there a person at the gate?" spec={boolSpec()} onSave={() => Promise.resolve()} />,
};

export const DrawerStrict: Story = {
  name: "Ask drawer: strict, raw numbers open by default in the browser",
  render: () => <AdvancedDrawer open onOpenChange={noop} title="Edit ask" question="Is there a person at the gate?" spec={boolSpec({ aggregate: { ...defaultHysteresis(), sensitivity: "strict", exit_s: 8 } })} onSave={() => Promise.resolve()} />,
};

export const DrawerCounting: Story = {
  name: "Ask drawer: an ask that exits by count (edited before)",
  render: () => (
    <AdvancedDrawer
      open
      onOpenChange={noop}
      title="Edit ask"
      question="Is there a person at the gate?"
      spec={boolSpec({ aggregate: { type: "hysteresis", enter_p: 0.7, exit_p: 0.4, enter_beats: 2, exit_beats: 5, exit_s: null, stale_s: 10, sensitivity: "responsive", latch: false } })}
      onSave={() => Promise.resolve()}
    />
  ),
};
