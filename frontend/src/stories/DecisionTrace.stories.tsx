import type { Meta, StoryObj } from "@storybook/react-vite";

import { DecisionTrace } from "@/features/watch/DecisionTrace";

import { fakeProblem } from "./fixtures/fakeApi";
import { WithFakeApi } from "./fixtures/WithFakeApi";

const row = (t: number, answer: string | null, confidence: number, covered: number | null, route: string | null, carried = false) => ({
  wall_time: new Date(Date.UTC(2026, 11, 9, 14, 0, 0) + t).toISOString(),
  ask_id: "a1",
  t_ms: t,
  answer,
  confidence,
  state: answer,
  carried,
  probs: answer ? { [answer]: confidence } : {},
  latency_ms: 38 + (t % 7),
  covered_mass: covered,
  readout_route: route,
});

const rows = [
  row(60_000, "yes", 0.91, 0.97, "first_token"),
  row(60_200, "yes", 0.88, 0.95, "first_token"),
  row(60_400, null, 0.41, 0.32, "first_token"),
  row(60_600, "yes", 0.88, 0.95, null, true),
  row(60_800, "no", 0.74, 0.81, "scan"),
];

const meta = {
  title: "Watch/Decision trace",
  component: DecisionTrace,
  args: { runId: "r1", askId: "a1", headMs: 61_000 },
  decorators: [(Story) => <div className="w-[480px]"><Story /></div>],
} satisfies Meta<typeof DecisionTrace>;
export default meta;
type Story = StoryObj<typeof meta>;

export const Rows: Story = {
  render: (args) => (
    <WithFakeApi route={(m, u) => (m === "GET" && u.includes("/decisions/rows") ? { status: 200, body: { items: rows, next_cursor: null } } : undefined)}>
      <DecisionTrace {...args} />
    </WithFakeApi>
  ),
};
export const Empty: Story = {
  render: (args) => (
    <WithFakeApi route={(m, u) => (m === "GET" && u.includes("/decisions/rows") ? { status: 200, body: { items: [], next_cursor: null } } : undefined)}>
      <DecisionTrace {...args} />
    </WithFakeApi>
  ),
};
export const Failed: Story = {
  render: (args) => (
    <WithFakeApi route={(m, u) => (m === "GET" && u.includes("/decisions/rows") ? { status: 404, body: fakeProblem(404, "run.not_found", "Run not found") } : undefined)}>
      <DecisionTrace {...args} />
    </WithFakeApi>
  ),
};
