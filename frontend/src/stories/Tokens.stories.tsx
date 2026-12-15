import type { Meta, StoryObj } from "@storybook/react-vite";
import type { ReactNode } from "react";

const meta = { title: "Foundations/Tokens", parameters: { layout: "fullscreen" } } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

function Swatch({ name, token, note }: { name: string; token: string; note?: string }) {
  return (
    <div className="flex items-center gap-3">
      <span className="size-10 shrink-0 rounded-md border border-border" style={{ background: `var(${token})` }} />
      <div className="flex min-w-0 flex-col">
        <span className="text-sm font-medium text-text">{name}</span>
        <span className="font-mono text-xs text-muted">
          {token}
          {note ? ` · ${note}` : ""}
        </span>
      </div>
    </div>
  );
}

function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-4">
      <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">{title}</h2>
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">{children}</div>
    </section>
  );
}

export const Colours: Story = {
  render: () => (
    <div className="flex flex-col gap-10">
      <Group title="Surfaces and text">
        <Swatch name="Page" token="--os-surface-0" />
        <Swatch name="Panel" token="--os-surface-1" />
        <Swatch name="Raised" token="--os-surface-2" />
        <Swatch name="Border" token="--os-border" />
        <Swatch name="Input outline" token="--os-border-strong" />
        <Swatch name="Text" token="--os-text" />
        <Swatch name="Muted text" token="--os-text-muted" />
        <Swatch name="Accent" token="--os-accent" />
      </Group>
      <Group title="Answers (base / text)">
        <Swatch name="Yes" token="--os-yes" note="emerald" />
        <Swatch name="No" token="--os-no" note="slate" />
        <Swatch name="Unsure" token="--os-unsure" note="amber" />
        <Swatch name="Alert" token="--os-alert" note="rose" />
        <Swatch name="Yes text" token="--os-yes-fg" />
        <Swatch name="No text" token="--os-no-fg" />
        <Swatch name="Unsure text" token="--os-unsure-fg" />
        <Swatch name="Alert text" token="--os-alert-fg" />
      </Group>
    </div>
  ),
};

export const Type: Story = {
  render: () => (
    <div className="flex max-w-3xl flex-col gap-6">
      <p className="text-2xl font-semibold tracking-tight">Page title · Inter 24 semibold</p>
      <p className="text-base font-semibold">Section title · Inter 16 semibold</p>
      <p className="text-sm text-text">Body · Inter 14. Is someone on the floor? Is anyone in danger?</p>
      <p className="text-sm text-muted">Muted · supporting text, captions and hints.</p>
      <p className="font-mono text-sm tabular-nums">00:22.4 · 5 fps · 2.1 answers/s · JetBrains Mono, tabular</p>
    </div>
  ),
};

export const SpacingRadiusMotion: Story = {
  name: "Spacing, radius, motion",
  render: () => (
    <div className="flex flex-col gap-10">
      <section className="flex flex-col gap-3">
        <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">4 px grid</h2>
        {[1, 2, 3, 4, 6, 8, 12, 16].map((n) => (
          <div key={n} className="flex items-center gap-4">
            <span className="w-16 font-mono text-xs text-muted tabular-nums">{n * 4} px</span>
            <span className="h-3 rounded-md bg-accent" style={{ width: n * 4 }} />
          </div>
        ))}
      </section>
      <section className="flex gap-6">
        <div className="flex size-24 items-center justify-center rounded-md border border-border bg-surface-1 text-xs text-muted">
          control 8
        </div>
        <div className="flex size-24 items-center justify-center rounded-lg border border-border bg-surface-1 text-xs text-muted">
          panel 12
        </div>
      </section>
      <p className="text-sm text-muted">
        Motion: 120 / 160 / 200 ms, ease-out. Off when the system asks for reduced motion.
      </p>
    </div>
  ),
};
