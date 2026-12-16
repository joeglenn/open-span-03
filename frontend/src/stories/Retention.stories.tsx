import type { Meta, StoryObj } from "@storybook/react-vite";

import { RemovalConfirm } from "@/features/storage/RemovalConfirm";
import { removalNotice } from "@/features/storage/retention";
import { RetentionSetting } from "@/features/storage/RetentionSetting";
import { USAGE } from "@/stories/fixtures/storage-data";

const meta = { title: "Stream settings/History kept", parameters: { layout: "padded" } } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

const save = () => Promise.resolve();
const refuse = () => Promise.reject(new Error("Invalid request. retention_days must be from 1 to 36500"));

export const KeepsEverythingMeasured: Story = {
  name: "Empty: keeping everything, with the measured growth",
  render: () => <RetentionSetting value={null} usage={USAGE.streams[0]} onSave={save} />,
};
export const KeepsEverythingNotMeasured: Story = {
  name: "Empty: keeping everything, before a rate is measured",
  render: () => <RetentionSetting value={null} usage={USAGE.streams[3]} onSave={save} />,
};
export const KeepsSevenDays: Story = {
  name: "Set: seven days",
  render: () => <RetentionSetting value={7} usage={USAGE.streams[2]} onSave={save} />,
};
export const Refused: Story = {
  name: "A save the server refuses (type a number and save)",
  render: () => <RetentionSetting value={3} onSave={refuse} />,
};
export const CoolingOff: Story = {
  name: "Shortened: removal starts after the cooling-off",
  render: () => <RetentionSetting value={7} holdUntil="2099-01-01T08:00:00Z" usage={USAGE.streams[2]} onSave={save} />,
};
export const ConfirmShorter: Story = {
  name: "The second step before a shorter setting (type 2 and save)",
  render: () => <RetentionSetting value={30} usage={USAGE.streams[1]} onSave={save} />,
};
export const ConfirmStep: Story = {
  name: "The second step, as shown",
  render: () => (
    <RemovalConfirm notice={removalNotice(2, new Date("2026-12-10T12:00:00Z"), 24, 30)} onConfirm={() => undefined} onCancel={() => undefined} />
  ),
};
