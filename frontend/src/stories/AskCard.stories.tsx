import type { Meta, StoryObj } from "@storybook/react-vite";

import { AskCard } from "@/components/ask-card/AskCard";

const noop = () => undefined;
const spark = Array.from({ length: 40 }, (_, i) => (i > 22 ? 0.85 + 0.1 * Math.sin(i) : 0.15 + 0.08 * Math.cos(i)));

const meta = {
  title: "Watch/AskCard",
  component: AskCard,
  args: {
    question: "Is there a person?",
    index: 1,
    answer: { tone: "yes", text: "Yes", confidence: 0.91 },
    sparkline: spark,
    rate: 2.1,
    target: "person",
    enabled: true,
    onToggle: noop,
    onEdit: noop,
    onDelete: noop,
  },
  decorators: [
    (Story) => (
      <div className="max-w-md">
        <Story />
      </div>
    ),
  ],
} satisfies Meta<typeof AskCard>;
export default meta;
type Story = StoryObj<typeof meta>;

export const Yes: Story = {};
export const No: Story = {
  args: { question: "Are the street lights on?", answer: { tone: "no", text: "No", confidence: 0.88 }, target: "street lights" },
};
export const Unsure: Story = {
  args: { question: "Is she holding food?", answer: { tone: "unsure", text: "Unsure", confidence: 0.48 }, target: "food" },
};
export const Alert: Story = {
  args: { question: "Is the street crowded?", answer: { tone: "alert", text: "Yes", confidence: 0.84 }, target: "street" },
};
export const Count: Story = {
  args: { question: "How many animals?", answer: { tone: "yes", text: "3", confidence: 0.77 }, rate: 1, target: "animal" },
};
export const Choice: Story = {
  args: { question: "Which vehicle is passing?", answer: { tone: "yes", text: "Motorbike", confidence: 0.82 }, rate: 1, target: "vehicle" },
};
export const Waiting: Story = { args: { answer: null, sparkline: [], rate: 0 } };
export const Off: Story = { args: { enabled: false } };
export const LongQuestion: Story = {
  args: {
    question: "Is the person at the front desk looking at the camera while holding a paper cup of coffee in their left hand?",
    target: "person at the front desk",
  },
};

export const UseCases: Story = {
  render: () => (
    <ol className="flex flex-col gap-3">
      {(
        [
          ["Looking at the camera?", "yes", "Yes", 0.93, "camera"],
          ["What is below?", "yes", "Forest", 0.88, null],
          ["Which vehicle is passing?", "yes", "Tricycle", 0.79, "vehicle"],
          ["Is she holding food?", "no", "No", 0.9, "food"],
          ["Is there a person?", "yes", "Yes", 0.97, "person"],
          ["Are the street lights on?", "yes", "Yes", 0.86, "street lights"],
          ["How many people?", "yes", "2", 0.81, "person"],
          ["Both hands on the keyboard?", "unsure", "Unsure", 0.51, "hands"],
          ["Is the street crowded?", "no", "No", 0.74, "street"],
          ["How many animals?", "no", "0", 0.92, "animal"],
        ] as const
      ).map(([question, tone, text, confidence, target], i) => (
        <li key={question}>
          <AskCard
            question={question}
            index={i + 1}
            answer={{ tone, text, confidence }}
            sparkline={spark.map((v, j) => (j * (i + 3)) % 7 > 3 ? v : 1 - v)}
            rate={i % 3 === 0 ? 2 : 1}
            target={target}
            enabled
            onToggle={noop}
            onEdit={noop}
            onDelete={noop}
          />
        </li>
      ))}
    </ol>
  ),
};
