import type { Meta, StoryObj } from "@storybook/react-vite";
import { useMemo, useState } from "react";

import { ReadOnlyContext } from "@/components/ui/read-only";
import { PictureSizeChoice } from "@/features/picturesize/PictureSizeChoice";
import { createMockWatchApi, type MockScenario } from "@/features/watch/api/mock/mockWatchApi";
import { WatchApiContext } from "@/features/watch/api-context";
import { LivePage } from "@/features/watch/LivePage";

const meta = { title: "Watch/Picture size", parameters: { layout: "fullscreen" } } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

const SIZE = { default: 448, limit: 1920, steps: [448, 672, 896, 1280, 1920] };

function Choice({
  start = null,
  ...rest
}: { start?: number | null } & Partial<Omit<Parameters<typeof PictureSizeChoice>[0], "setting" | "onChange">>) {
  const [setting, setSetting] = useState<number | null>(start);
  return (
    <div className="max-w-xl rounded-lg border border-border bg-surface-1 p-4">
      <PictureSizeChoice setting={setting} onChange={setSetting} frameSize={SIZE} {...rest} />
    </div>
  );
}

export const Standard: Story = { name: "Choice: standard (448)", render: () => <Choice /> };
export const Larger: Story = { name: "Choice: 896, in effect", render: () => <Choice start={896} inEffect={896} /> };
export const BeyondStandardDetail: Story = {
  name: "Choice: 1280 at standard detail (the model cannot use it: turn on High detail)",
  render: () => <Choice start={1280} inEffect={1280} notes={["beyond_model_input"]} />,
};
export const Capped: Story = {
  name: "Choice: above the install's cap (runs at the cap)",
  render: () => <Choice start={1920} inEffect={896} notes={["capped_by_operator"]} frameSize={{ ...SIZE, limit: 896 }} />,
};
export const CameraSmaller: Story = {
  name: "Choice: the camera's picture is smaller",
  render: () => <Choice start={896} inEffect={896} runningAt={640} notes={["source_smaller"]} />,
};
export const WaitingForNextStart: Story = {
  name: "Choice: changed while running (starts next time)",
  render: () => <Choice start={896} inEffect={896} runningAt={448} />,
};
export const ReadOnly: Story = {
  name: "Choice: read-only sign-in",
  render: () => (
    <ReadOnlyContext value>
      <Choice start={896} inEffect={896} />
    </ReadOnlyContext>
  ),
};
export const Refused: Story = { name: "Choice: the change was refused", render: () => <Choice start={896} error="Not allowed. Sign in again." /> };

function Live({ scenario }: { scenario: MockScenario }) {
  const api = useMemo(() => createMockWatchApi({ scenario }), [scenario]);
  return (
    <WatchApiContext value={api}>
      <LivePage />
    </WatchApiContext>
  );
}
export const WatchPicture: Story = { name: "Watch: picture size 896 (chip in the header)", render: () => <Live scenario="picture" /> };
export const WatchBeyond: Story = { name: "Watch: 1280 at standard detail", render: () => <Live scenario="picture-beyond" /> };
export const WatchCapped: Story = { name: "Watch: capped by the install", render: () => <Live scenario="picture-capped" /> };
export const WatchCameraSmaller: Story = { name: "Watch: the camera's picture is smaller", render: () => <Live scenario="picture-camera" /> };
