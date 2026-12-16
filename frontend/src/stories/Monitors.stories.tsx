import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";

import { MonitorForm } from "@/features/monitors/MonitorForm";
import { MonitorsPage } from "@/features/monitors/MonitorsPage";
import { draftOf, validateSchedule, type ScheduleDraft } from "@/features/monitors/schedule";
import { ScheduleEditor } from "@/features/monitors/ScheduleEditor";
import { FAKE_STATUS, fakeProblem } from "@/stories/fixtures/fakeApi";
import { STORAGE_WITH_USAGE, USAGE } from "@/stories/fixtures/storage-data";
import { MIXED_REASON_MONITOR, SAMPLE_MONITORS } from "@/stories/fixtures/p5-data";
import { WithFakeApi } from "@/stories/fixtures/WithFakeApi";

const meta = { title: "Pages/Monitors", parameters: { layout: "fullscreen" } } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

export const WithCameras: Story = {
  name: "Cameras: running, degraded, waiting, off",
  render: () => (
    <WithFakeApi>
      <MonitorsPage />
    </WithFakeApi>
  ),
};
export const CameraDownModelsMissing: Story = {
  name: "Camera down, model endpoints not configured (cause and notes apart)",
  render: () => (
    <WithFakeApi
      route={(method, url) =>
        method === "GET" && url.endsWith("/api/v1/monitors") ? { status: 200, body: [MIXED_REASON_MONITOR, ...SAMPLE_MONITORS] } : undefined
      }
    >
      <MonitorsPage />
    </WithFakeApi>
  ),
};
export const WithDiskUse: Story = {
  name: "Cameras with their disk use (keeps everything: about X a day)",
  render: () => (
    <WithFakeApi
      route={(method, url) =>
        method === "GET" && url.endsWith("/system/status") ? { status: 200, body: { ...FAKE_STATUS, storage: STORAGE_WITH_USAGE } } : undefined
      }
    >
      <MonitorsPage />
    </WithFakeApi>
  ),
};
export const Empty: Story = {
  render: () => (
    <WithFakeApi scenario="empty">
      <MonitorsPage />
    </WithFakeApi>
  ),
};
export const Loading: Story = {
  render: () => (
    <WithFakeApi scenario="loading">
      <MonitorsPage />
    </WithFakeApi>
  ),
};
export const ErrorState: Story = {
  name: "Error",
  render: () => (
    <WithFakeApi scenario="error">
      <MonitorsPage />
    </WithFakeApi>
  ),
};
export const Paused: Story = {
  name: "Paused (inference down)",
  render: () => (
    <WithFakeApi scenario="paused">
      <MonitorsPage />
    </WithFakeApi>
  ),
};

export const AddCamera: Story = {
  name: "Add a camera (URL refused by the server)",
  render: () => (
    <WithFakeApi
      route={(method) =>
        method === "POST"
          ? { status: 422, body: fakeProblem(422, "request.invalid", "Invalid", "the uri is not allowed: link-local address") }
          : undefined
      }
    >
      <MonitorForm open monitor={null} takenNames={[]} onClose={() => undefined} onSaved={() => undefined} />
    </WithFakeApi>
  ),
};

export const EditKeepsEverything: Story = {
  name: "Edit a monitor that keeps everything (the growth a day under the field)",
  render: () => (
    <WithFakeApi>
      <MonitorForm
        open
        monitor={SAMPLE_MONITORS[1] ?? null}
        takenNames={[]}
        usage={USAGE.streams[0]}
        onClose={() => undefined}
        onSaved={() => undefined}
      />
    </WithFakeApi>
  ),
};

export const EditMonitor: Story = {
  name: "Edit a monitor (URL write-only)",
  render: () => (
    <WithFakeApi>
      <MonitorForm open monitor={SAMPLE_MONITORS[1] ?? null} takenNames={[]} onClose={() => undefined} onSaved={() => undefined} />
    </WithFakeApi>
  ),
};

function Schedule({ invalid }: { invalid: boolean }) {
  const [draft, setDraft] = useState<ScheduleDraft>(() => {
    const base = draftOf(SAMPLE_MONITORS[1]?.schedule, "Europe/Berlin");
    return invalid ? { ...base, windows: [...base.windows, { days: [], start: "08:00", end: "08:00" }] } : base;
  });
  return (
    <div className="max-w-2xl">
      <ScheduleEditor value={draft} onChange={setDraft} errors={invalid ? validateSchedule(draft) : { windows: {} }} />
    </div>
  );
}

export const ScheduleWindows: Story = { name: "Schedule editor", render: () => <Schedule invalid={false} /> };
export const ScheduleErrors: Story = { name: "Schedule editor with errors", render: () => <Schedule invalid /> };
