import type { Meta, StoryObj } from "@storybook/react-vite";
import { useMemo, useState } from "react";

import { SystemPage } from "@/app/SystemPage";
import { HighDetailSwitch } from "@/features/detail/HighDetailSwitch";
import { createMockWatchApi, type MockScenario } from "@/features/watch/api/mock/mockWatchApi";
import { WatchApiContext } from "@/features/watch/api-context";
import { LivePage } from "@/features/watch/LivePage";
import { FAKE_STATUS } from "@/stories/fixtures/fakeApi";
import { WithFakeApi } from "@/stories/fixtures/WithFakeApi";

const meta = { title: "Watch/High detail", parameters: { layout: "fullscreen" } } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

const READY = { configured: true, sleeping: false, reachable: true, model: "decision-4b-hd", state: "ready" as const };

function Switch({ configured, on, error }: { configured: boolean; on: boolean; error?: string }) {
  const [checked, setChecked] = useState(on);
  return (
    <div className="max-w-xl rounded-lg border border-border bg-surface-1 p-4">
      <HighDetailSwitch checked={checked} onChange={setChecked} highDetail={configured ? READY : { configured: false, sleeping: false, state: "unknown" }} error={error ?? null} />
    </div>
  );
}

export const NotSetUp: Story = { name: "Switch: not set up on this install (disabled, not hidden)", render: () => <Switch configured={false} on={false} /> };
export const NotSetUpButHigh: Story = { name: "Switch: set to high where it is not set up", render: () => <Switch configured={false} on /> };
export const Off: Story = { name: "Switch: set up, off", render: () => <Switch configured on={false} /> };
export const OnInEffect: Story = { name: "Switch: on and in effect", render: () => <Switch configured on /> };
export const OnUsingStandard: Story = { name: "Switch: on, but using standard (server down)", render: () => <Switch configured on /> };
export const Refused: Story = { name: "Switch: the change was refused", render: () => <Switch configured on error="Not allowed. Sign in again." /> };

function System({ hd, capacity }: { hd?: object; capacity?: boolean }) {
  return (
    <WithFakeApi
      route={(m, url) =>
        m === "GET" && url.endsWith("/system/status")
          ? {
              status: 200,
              body: {
                ...FAKE_STATUS,
                ...(hd ? { high_detail: hd } : {}),
                ...(capacity
                  ? { capacity: { demand_hz: 3, capacity_hz: 6.6, endpoints: [{ name: "fast", demand_hz: 3, capacity_hz: 6.6 }, { name: "fast_hd", demand_hz: 1, capacity_hz: 3.8 }], streams: [] } }
                  : {}),
              },
            }
          : undefined
      }
    >
      <SystemPage />
    </WithFakeApi>
  );
}
export const SystemNotSetUp: Story = { name: "System: High detail server not set up", render: () => <System /> };
export const SystemAsleep: Story = { name: "System: asleep (normal) with the fast_hd row", render: () => <System hd={{ ...READY, sleeping: true }} capacity /> };
export const SystemReady: Story = { name: "System: ready", render: () => <System hd={READY} capacity /> };
export const SystemDown: Story = { name: "System: not answering", render: () => <System hd={{ ...READY, reachable: false, state: "down", detail: "connection refused" }} /> };

function Live({ scenario }: { scenario: MockScenario }) {
  const api = useMemo(() => createMockWatchApi({ scenario }), [scenario]);
  return (
    <WatchApiContext value={api}>
      <LivePage />
    </WatchApiContext>
  );
}
export const WatchHighDetail: Story = { name: "Watch: High detail in effect", render: () => <Live scenario="highdetail" /> };
export const WatchFallback: Story = { name: "Watch: High detail server down, still running on standard", render: () => <Live scenario="highdetail-down" /> };
export const WatchPageLink: Story = { name: "Watch: a public webcam (page link, title, looked up again)", render: () => <Live scenario="webcam" /> };
