import type { Meta, StoryObj } from "@storybook/react-vite";

import { NoModelNotice } from "@/app/NoModelNotice";
import { ReadOnlyContext } from "@/components/ui/read-only";
import { ModelsPage } from "@/features/models/ModelsPage";
import { MonitorsPage } from "@/features/monitors/MonitorsPage";
import { FAKE_STATUS } from "@/stories/fixtures/fakeApi";
import { GOOD_TEST, initialProviders, providersFake } from "@/stories/fixtures/providerData";
import { WithFakeApi } from "@/stories/fixtures/WithFakeApi";
import type { ProviderTest } from "@/features/models/types";

const meta = { title: "Pages/Settings Models", parameters: { layout: "fullscreen" } } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

const ENV_FAST = { source: "environment", configured: true, url: "http://192.0.2.10:8101", state: "ready", environment_url: "http://192.0.2.10:8101" } as const;

function page(providers = initialProviders(), tester?: (role: string) => ProviderTest, readOnly = false) {
  const fake = providersFake(providers, tester);
  return (
    <ReadOnlyContext value={readOnly}>
      <WithFakeApi route={fake.route}>
        <ModelsPage />
      </WithFakeApi>
    </ReadOnlyContext>
  );
}

export const FirstRun: Story = { name: "First run: nothing set up", render: () => page() };
export const FromEnvironment: Story = {
  name: "An install configured by environment (fast ready, deep down)",
  render: () =>
    page(
      initialProviders({
        fast: ENV_FAST,
        deep: { source: "environment", configured: true, url: "http://192.0.2.10:8102", state: "down", detail: "cannot reach the endpoint (connection refused or unreachable)", environment_url: "http://192.0.2.10:8102" },
      }),
    ),
};
export const SavedWithKey: Story = {
  name: "Saved here, with a key (never shown), model name set",
  render: () =>
    page(initialProviders({ fast: { ...ENV_FAST, source: "saved", has_key: true, model: "decision-4b", reported_model: "decision-4b" }, embed: { source: "saved", configured: true, url: "http://192.0.2.10:8104", state: "ready", has_key: false } })),
};
export const TestFails: Story = {
  name: "Press Test: the key is needed",
  render: () =>
    page(initialProviders({ fast: ENV_FAST }), (role) => ({
      ...GOOD_TEST,
      role: role as ProviderTest["role"],
      ok: false,
      code: "key_needed",
      advice: "The server asks for a key: paste the key (API key) it was started with.",
      checks: [{ id: "reach", status: "fail", text: "The server answered HTTP 401." }],
      models: [],
    })),
};
export const TestPasses: Story = { name: "Press Test: it works", render: () => page(initialProviders({ fast: ENV_FAST })) };
export const ReadOnly: Story = { name: "Read-only sign-in: no keys, nothing to change", render: () => page(initialProviders({ fast: { ...ENV_FAST, has_key: true } }), undefined, true) };

export const BannerNoModel: Story = {
  name: "Banner and Monitors empty state while no model is set",
  render: () => (
    <WithFakeApi
      scenario="empty"
      route={(method, url) =>
        method === "GET" && url.endsWith("/system/status")
          ? { status: 200, body: { ...FAKE_STATUS, endpoints: FAKE_STATUS.endpoints.map((e) => (e.name === "fast" ? { ...e, configured: false, state: "unknown" } : e)) } }
          : undefined
      }
    >
      <NoModelNotice />
      <MonitorsPage />
    </WithFakeApi>
  ),
};
