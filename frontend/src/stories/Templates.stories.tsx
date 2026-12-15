import type { Meta, StoryObj } from "@storybook/react-vite";

import { TemplateCard } from "@/features/templates/TemplateCard";
import { ClipSources } from "@/features/templates/ClipSources";
import { TemplatesPage } from "@/features/templates/TemplatesPage";
import { fakeProblem, type FakeRoute } from "@/stories/fixtures/fakeApi";
import { downloading, SAMPLE_TEMPLATES } from "@/stories/fixtures/p7-data";
import { WithFakeApi } from "@/stories/fixtures/WithFakeApi";

const meta = { title: "Pages/Templates", parameters: { layout: "fullscreen" } } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

const [wildlife, security, screen] = SAMPLE_TEMPLATES;
if (!wildlife || !security || !screen) throw new Error("sample templates");

function page(route?: FakeRoute, scenario?: "data" | "empty" | "error" | "paused" | "loading") {
  return (
    <WithFakeApi {...(scenario ? { scenario } : {})} {...(route ? { route } : {})}>
      <TemplatesPage />
    </WithFakeApi>
  );
}

export const Gallery: Story = {
  name: "Gallery: clip missing, ready, recorded locally",
  render: () => page(),
};
export const Empty: Story = { render: () => page(undefined, "empty") };
export const Loading: Story = { render: () => page(undefined, "loading") };
export const ErrorState: Story = { name: "Error", render: () => page(undefined, "error") };
export const Paused: Story = { name: "Paused (inference down)", render: () => page(undefined, "paused") };

export const Downloading: Story = {
  name: "Downloading (bytes polled once a second)",
  render: () => {
    let reads = 0;
    return page((method, url) => {
      if (method === "GET" && url.endsWith("/api/v1/templates")) {
        return { status: 200, body: [downloading(wildlife, 18_000_000), security, screen] };
      }
      if (method === "GET" && url.endsWith("/templates/wildlife/fetch")) {
        reads += 1;
        return { status: 200, body: { ...wildlife.fetch, state: "downloading", bytes_done: Math.min(62_700_000, 18_000_000 + reads * 6_000_000) } };
      }
      return undefined;
    });
  },
};

export const Failed: Story = {
  name: "Download failed (checksum)",
  render: () =>
    page((method, url) =>
      method === "GET" && url.endsWith("/api/v1/templates")
        ? {
            status: 200,
            body: [
              { ...wildlife, fetch: { ...wildlife.fetch, state: "failed", error: "https://example.org/a.jpg: sha256 does not match the manifest; the file was removed" } },
              security,
              screen,
            ],
          }
        : undefined,
    ),
};

export const RunRefused: Story = {
  name: "Run refused (clip missing)",
  render: () =>
    page((method, url) =>
      method === "POST" && url.endsWith("/run")
        ? { status: 409, body: fakeProblem(409, "template.clip_missing", "The demo clip is not on this server yet", "run the fetch for security first") }
        : undefined,
    ),
};

export const RecordCommand: Story = {
  name: "Recorded clip: the command from the problem",
  render: () =>
    page((method, url) =>
      method === "POST" && url.endsWith("/templates/screen/fetch")
        ? { status: 409, body: fakeProblem(409, "template.clip_not_downloadable", "This demo clip is recorded locally, not downloaded", "record it with: demos/record-screen /data/demos") }
        : undefined,
    ),
};

export const OneCard: Story = {
  name: "Card: clip ready",
  render: () => (
    <WithFakeApi>
      <div className="mx-auto max-w-xl p-6">
        <TemplateCard template={security} onChanged={() => undefined} />
      </div>
    </WithFakeApi>
  ),
};

export const Attributions: Story = {
  name: "Clip source and licence",
  render: () => (
    <div className="mx-auto max-w-xl p-6">
      <ClipSources clip={security.clip} templateName={security.name} />
    </div>
  ),
};
