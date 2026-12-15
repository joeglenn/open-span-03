import type { Meta, StoryObj } from "@storybook/react-vite";
import { Radio } from "lucide-react";

import { ProblemAlert } from "@/components/ProblemAlert";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";

const meta = { title: "Components/States" } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

export const Empty: Story = {
  render: () => (
    <EmptyState
      icon={Radio}
      title="Nothing is being watched yet"
      action={<Button>Add a stream</Button>}
    >
      Add a camera, a video file or your screen, then ask questions about it in plain English.
    </EmptyState>
  ),
};

export const Loading: Story = { render: () => <LoadingState label="Loading system status" /> };

export const ErrorStory: Story = {
  name: "Error",
  render: () => (
    <ErrorState title="Cannot reach Open-Span-03" onRetry={() => undefined}>
      The server did not answer. Check that it is running, then try again.
    </ErrorState>
  ),
};

export const FormProblem: Story = {
  render: () => (
    <div className="max-w-sm">
      <ProblemAlert title="Too many attempts">Try again in 27 s.</ProblemAlert>
    </div>
  ),
};
