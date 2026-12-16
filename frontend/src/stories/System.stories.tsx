import type { Meta, StoryObj } from "@storybook/react-vite";

import { SystemPage } from "@/app/SystemPage";
import { FAKE_STATUS } from "@/stories/fixtures/fakeApi";
import {
  STORAGE_FULL,
  STORAGE_LOW,
  STORAGE_OK,
  STORAGE_OTHER_DATA,
  STORAGE_RECENT_FLOOR,
  STORAGE_USAGE_PENDING,
  STORAGE_COOLING,
  STORAGE_WITH_USAGE,
  VECTORS_IDLE,
  VECTORS_OFF,
  VECTORS_WAITING,
  VECTORS_WORKING,
} from "@/stories/fixtures/storage-data";
import { WithFakeApi } from "@/stories/fixtures/WithFakeApi";

const meta = { title: "System/Disk and memory", parameters: { layout: "fullscreen" } } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

function System({ storage, vectors }: { storage?: object; vectors?: object }) {
  return (
    <WithFakeApi
      route={(m, url) =>
        m === "GET" && url.endsWith("/system/status")
          ? { status: 200, body: { ...FAKE_STATUS, ...(storage ? { storage } : {}), ...(vectors ? { memory_vectors: vectors } : {}) } }
          : undefined
      }
    >
      <SystemPage />
    </WithFakeApi>
  );
}

export const DiskOk: Story = { name: "Disk: ok, calm", render: () => <System storage={STORAGE_OK} vectors={VECTORS_IDLE} /> };
export const DiskLow: Story = { name: "Disk: low (a warning before it is full)", render: () => <System storage={STORAGE_LOW} vectors={VECTORS_IDLE} /> };
export const DiskFull: Story = { name: "Disk: full", render: () => <System storage={STORAGE_FULL} vectors={VECTORS_IDLE} /> };
export const DiskOtherData: Story = { name: "Disk: something else fills it (note)", render: () => <System storage={STORAGE_OTHER_DATA} vectors={VECTORS_IDLE} /> };
export const DiskRecentFloor: Story = { name: "Disk: the recent floor held the cleanup (note)", render: () => <System storage={STORAGE_RECENT_FLOOR} vectors={VECTORS_IDLE} /> };
export const VectorsWorking: Story = { name: "Memory: vectors after a model change", render: () => <System storage={STORAGE_OK} vectors={VECTORS_WORKING} /> };
export const VectorsWaiting: Story = { name: "Memory: waiting for the embedding model", render: () => <System storage={STORAGE_OK} vectors={VECTORS_WAITING} /> };
export const VectorsOff: Story = { name: "Memory: vectors off", render: () => <System storage={STORAGE_OK} vectors={VECTORS_OFF} /> };
export const StorageUse: Story = {
  name: "Disk use per stream: streams by size, retention, growth, oldest data",
  render: () => <System storage={STORAGE_WITH_USAGE} vectors={VECTORS_IDLE} />,
};
export const StorageUseCoolingOff: Story = {
  name: "Disk use per stream: a shortened setting in its cooling-off",
  render: () => <System storage={STORAGE_COOLING} vectors={VECTORS_IDLE} />,
};
export const StorageUsePending: Story = {
  name: "Disk use per stream: before the first refresh, retention in its grace period",
  render: () => <System storage={STORAGE_USAGE_PENDING} vectors={VECTORS_IDLE} />,
};
