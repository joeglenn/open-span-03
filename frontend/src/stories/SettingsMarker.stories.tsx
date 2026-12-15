import type { Meta, StoryObj } from "@storybook/react-vite";

import { SettingsMarker } from "@/features/watch/SettingsMarker";

const meta = { title: "Watch/Stream settings marker", parameters: { layout: "padded" } } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

/** The Asks heading with the marker on its own line under it, at the width of the right-hand column. */
function Row({ items }: { items: { id: string; kind: "note" | "problem" }[] }) {
  return (
    <div className="flex max-w-[400px] flex-col gap-1.5 rounded-lg border border-border bg-surface-1 p-4">
      <div className="flex items-baseline justify-between gap-3">
        <h2 className="text-base font-semibold text-text">Asks</h2>
        <span className="text-xs text-muted">
          <kbd className="font-sans">Shift</kbd>+1–9 turn an ask on or off
        </span>
      </div>
      <SettingsMarker items={items} onActivate={() => undefined} />
    </div>
  );
}

export const OneNote: Story = { name: "One note", render: () => <Row items={[{ id: "picture-beyond_model_input", kind: "note" }]} /> };
export const TwoNotes: Story = {
  name: "Two notes",
  render: () => (
    <Row
      items={[
        { id: "high-detail-down", kind: "note" },
        { id: "picture-source_smaller", kind: "note" },
      ]}
    />
  ),
};
export const OneProblem: Story = { name: "One problem (a change that was refused)", render: () => <Row items={[{ id: "picture-error", kind: "problem" }]} /> };
export const ProblemAndNote: Story = {
  name: "A problem and a note",
  render: () => (
    <Row
      items={[
        { id: "picture-error", kind: "problem" },
        { id: "high-detail-down", kind: "note" },
      ]}
    />
  ),
};
export const None: Story = { name: "Nothing to say: no marker", render: () => <Row items={[]} /> };
