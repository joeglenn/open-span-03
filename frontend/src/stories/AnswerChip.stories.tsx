import type { Meta, StoryObj } from "@storybook/react-vite";

import { AnswerChip } from "@/components/AnswerChip";

const meta = {
  title: "Components/AnswerChip",
  component: AnswerChip,
  args: { answer: "yes", confidence: 0.91 },
} satisfies Meta<typeof AnswerChip>;
export default meta;
type Story = StoryObj<typeof meta>;

export const Yes: Story = { args: { answer: "yes", confidence: 0.91 } };
export const No: Story = { args: { answer: "no", confidence: 0.88 } };
export const Unsure: Story = { args: { answer: "unsure", confidence: 0.52 } };
export const Alert: Story = { args: { answer: "alert", confidence: 0.84 } };

export const InContext: Story = {
  render: () => (
    <ul className="flex max-w-md flex-col divide-y divide-border rounded-lg border border-border bg-surface-1">
      {(
        [
          ["Is someone on the floor?", "yes", 0.91, undefined],
          ["Is anyone in danger?", "alert", 0.84, undefined],
          ["Is the door open?", "no", 0.95, undefined],
          ["Is the forklift moving?", "unsure", 0.51, undefined],
          ["How many people?", "yes", undefined, "2"],
        ] as const
      ).map(([question, answer, confidence, value]) => (
        <li key={question} className="flex items-center justify-between gap-4 px-4 py-3">
          <span className="truncate text-sm text-text">{question}</span>
          <AnswerChip answer={answer} confidence={confidence} value={value} />
        </li>
      ))}
    </ul>
  ),
};

export const Small: Story = {
  render: () => (
    <div className="flex gap-2">
      <AnswerChip size="sm" answer="yes" />
      <AnswerChip size="sm" answer="no" />
      <AnswerChip size="sm" answer="unsure" />
      <AnswerChip size="sm" answer="alert" />
    </div>
  ),
};
