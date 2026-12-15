import type { Meta, StoryObj } from "@storybook/react-vite";

import { PasswordSection } from "@/features/settings/PasswordSection";
import { SecretReveal } from "@/features/settings/SecretReveal";
import { SettingsPage } from "@/features/settings/SettingsPage";
import { fakeProblem } from "@/stories/fixtures/fakeApi";
import { WithFakeApi } from "@/stories/fixtures/WithFakeApi";

const meta = { title: "Pages/Settings", parameters: { layout: "fullscreen" } } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

export const WithData: Story = {
  name: "Tokens, webhooks, dead letters",
  render: () => (
    <WithFakeApi>
      <SettingsPage />
    </WithFakeApi>
  ),
};
export const Empty: Story = {
  render: () => (
    <WithFakeApi scenario="empty">
      <SettingsPage />
    </WithFakeApi>
  ),
};
export const TokenSession: Story = {
  name: "Opened with an API token (403)",
  render: () => (
    <WithFakeApi route={(_m, u) => (u.endsWith("/api/v1/tokens") ? { status: 403, body: fakeProblem(403, "auth.forbidden", "Forbidden") } : undefined)}>
      <SettingsPage />
    </WithFakeApi>
  ),
};
export const Loading: Story = {
  render: () => (
    <WithFakeApi scenario="loading">
      <SettingsPage />
    </WithFakeApi>
  ),
};
export const ErrorState: Story = {
  name: "Error",
  render: () => (
    <WithFakeApi scenario="error">
      <SettingsPage />
    </WithFakeApi>
  ),
};
export const SecretOnce: Story = {
  name: "A secret shown once",
  render: () => (
    <SecretReveal open title="Token “home automation”" secret="osp_3fA9_tJ8bq2LwV0yXc7nM4pR1sK6dH5gF" onClose={() => undefined}>
      It does not expire; revoke it here when it is no longer needed.
    </SecretReveal>
  ),
};

export const PasswordForm: Story = {
  name: "Password change (the server answers 401 for a wrong current password)",
  render: () => (
    <WithFakeApi route={(m, u) => (m === "POST" && u.endsWith("/api/v1/auth/password") ? { status: 401, body: fakeProblem(401, "auth.invalid_credentials", "Invalid credentials") } : undefined)}>
      <div className="p-6">
        <PasswordSection />
      </div>
    </WithFakeApi>
  ),
};
