import type { Meta, StoryObj } from "@storybook/react-vite";
import type { ReactNode } from "react";

import { AddToStreamDialog } from "@/features/templates/AddToStreamDialog";
import { DeleteTemplateDialog } from "@/features/templates/CameraTemplatesSection";
import { DemoClipCard } from "@/features/templates/DemoClipCard";
import { DemoClipsSection } from "@/features/templates/DemoClipsSection";
import { draftAsks } from "@/features/templates/cameraTemplates";
import { TemplateEditorDialog } from "@/features/templates/TemplateEditorDialog";
import { UseTemplateDialog } from "@/features/templates/UseTemplateDialog";
import { ClipSources } from "@/features/templates/ClipSources";
import { TemplatesPage } from "@/features/templates/TemplatesPage";
import { fakeProblem, type FakeRoute } from "@/stories/fixtures/fakeApi";
import { SAMPLE_CAMERA_TEMPLATES } from "@/stories/fixtures/camera-templates-data";
import { downloading, SAMPLE_TEMPLATES } from "@/stories/fixtures/p7-data";
import { WithFakeApi } from "@/stories/fixtures/WithFakeApi";

const meta = { title: "Pages/Templates", parameters: { layout: "fullscreen" } } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

const [wildlife, security, screen] = SAMPLE_TEMPLATES;
if (!wildlife || !security || !screen) throw new Error("sample templates");

const [frontDoor, , , , ownTemplate] = SAMPLE_CAMERA_TEMPLATES;
if (!frontDoor || !ownTemplate) throw new Error("sample camera templates");

function page(route?: FakeRoute, scenario?: "data" | "empty" | "error" | "paused" | "loading") {
  return (
    <WithFakeApi {...(scenario ? { scenario } : {})} {...(route ? { route } : {})}>
      <TemplatesPage />
    </WithFakeApi>
  );
}

/** The demo clips section, open, against the canned API with this route on top. */
function clips(route?: FakeRoute) {
  return (
    <WithFakeApi {...(route ? { route } : {})}>
      <div className="mx-auto max-w-[1440px] p-8">
        <DemoClipsSection defaultOpen />
      </div>
    </WithFakeApi>
  );
}

export const Gallery: Story = {
  name: "Templates: four built in and one of your own, demo clips closed",
  render: () => page(),
};

function dialog(children: ReactNode) {
  return (
    <WithFakeApi>
      <div className="min-h-screen">{children}</div>
    </WithFakeApi>
  );
}

export const UseDialog: Story = {
  name: "Use this template: link, name, questions",
  render: () => dialog(<UseTemplateDialog template={frontDoor} onClose={() => undefined} />),
};
export const AddToStream: Story = {
  name: "Add to a stream",
  render: () => dialog(<AddToStreamDialog template={frontDoor} onClose={() => undefined} />),
};
export const NewTemplate: Story = {
  name: "Editor: a new template",
  render: () => dialog(<TemplateEditorDialog initial={{ name: "", description: "", asks: [] }} onClose={() => undefined} onSaved={() => undefined} />),
};
export const EditTemplate: Story = {
  name: "Editor: a template of your own",
  render: () =>
    dialog(
      <TemplateEditorDialog
        existing={ownTemplate}
        initial={{ name: ownTemplate.name, description: ownTemplate.description, asks: draftAsks(ownTemplate) }}
        onClose={() => undefined}
        onSaved={() => undefined}
      />,
    ),
};
export const DeleteConfirm: Story = {
  name: "Delete a template (asks first)",
  render: () => dialog(<DeleteTemplateDialog template={ownTemplate} onClose={() => undefined} onDeleted={() => undefined} />),
};

export const DemoClips: Story = {
  name: "Demo clips: clip missing, ready, recorded locally",
  render: () => (
    <WithFakeApi>
      <div className="mx-auto max-w-[1440px] p-8">
        <DemoClipsSection defaultOpen />
      </div>
    </WithFakeApi>
  ),
};
export const Empty: Story = { name: "Empty (no templates)", render: () => page(undefined, "empty") };
export const Loading: Story = { render: () => page(undefined, "loading") };
export const ErrorState: Story = { name: "Error", render: () => page(undefined, "error") };
export const Paused: Story = { name: "Paused (inference down)", render: () => page(undefined, "paused") };

export const Downloading: Story = {
  name: "Downloading (bytes polled once a second)",
  render: () => {
    let reads = 0;
    return clips((method, url) => {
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
    clips((method, url) =>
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
    clips((method, url) =>
      method === "POST" && url.endsWith("/run")
        ? { status: 409, body: fakeProblem(409, "template.clip_missing", "The demo clip is not on this server yet", "run the fetch for security first") }
        : undefined,
    ),
};

export const RecordCommand: Story = {
  name: "Recorded clip: the command from the problem",
  render: () =>
    clips((method, url) =>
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
        <DemoClipCard template={security} onChanged={() => undefined} />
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
