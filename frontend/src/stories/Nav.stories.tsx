import type { Meta, StoryObj } from "@storybook/react-vite";

import { MainNav } from "@/app/MainNav";
import { MobileHeader } from "@/app/MobileHeader";
import { Logo } from "@/components/Logo";
import { StatusPill } from "@/components/StatusPill";
import { ThemeToggle } from "@/components/ThemeToggle";

const meta = { title: "Components/Navigation", component: MainNav } satisfies Meta<typeof MainNav>;
export default meta;
type Story = StoryObj<typeof meta>;

export const TopBar: Story = {
  render: () => (
    <div className="flex h-14 items-center gap-6 rounded-lg border border-border px-6">
      <Logo />
      <MainNav className="flex-1" />
      <StatusPill tone="ok">Inference ready</StatusPill>
      <ThemeToggle />
    </div>
  ),
};

export const StatusPills: Story = {
  render: () => (
    <div className="flex flex-wrap gap-3">
      <StatusPill tone="ok">Inference ready</StatusPill>
      <StatusPill tone="warn">Inference warming up</StatusPill>
      <StatusPill tone="down">Inference unavailable</StatusPill>
      <StatusPill tone="idle">Inference not checked</StatusPill>
    </div>
  ),
};

export const PhoneHeader: Story = {
  name: "Phone header (below 1024 px): mark, inference pill, menu button",
  parameters: { viewport: { defaultViewport: "mobile1" } },
  render: () => (
    <div className="w-[360px] rounded-lg border border-border">
      <MobileHeader username="admin" onSignOut={() => undefined} onHelp={() => undefined} />
    </div>
  ),
};

export const PhoneMenuOpen: Story = {
  name: "Phone header: menu sheet open",
  render: () => (
    <div className="w-[360px] rounded-lg border border-border">
      <MobileHeader username="admin" onSignOut={() => undefined} onHelp={() => undefined} defaultOpen />
    </div>
  ),
};
