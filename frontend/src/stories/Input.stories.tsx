import type { Meta, StoryObj } from "@storybook/react-vite";

import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";

const meta = { title: "Components/Input", component: Input } satisfies Meta<typeof Input>;
export default meta;
type Story = StoryObj<typeof meta>;

export const Fields: Story = {
  render: () => (
    <div className="flex max-w-sm flex-col gap-6">
      <Field label="Stream name">{(c) => <Input {...c} placeholder="Loading dock" />}</Field>
      <Field label="New password" hint="At least 12 characters.">
        {(c) => <Input {...c} type="password" defaultValue="secret" />}
      </Field>
      <Field label="Setup code" error="That setup code is not right.">
        {(c) => <Input {...c} className="font-mono" defaultValue="abc-123" />}
      </Field>
      <Field label="Disabled">{(c) => <Input {...c} disabled defaultValue="rtsp://camera/stream" />}</Field>
    </div>
  ),
};
