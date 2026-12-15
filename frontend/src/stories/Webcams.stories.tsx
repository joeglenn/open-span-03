import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";

import { LinkField } from "@/features/webcams/LinkField";
import { PlacesTabs } from "@/features/webcams/PlacesTabs";
import { WatchCamDialog } from "@/features/webcams/WatchCamDialog";
import { WebcamCard } from "@/features/webcams/WebcamCard";
import { WebcamsPage } from "@/features/webcams/WebcamsPage";
import type { LinkCheckState } from "@/features/webcams/useLinkCheck";
import { CHECK_ENDED, CHECK_NO_RESOLVER, CHECK_OK_DIRECT, CHECK_OK_PAGE, CHECK_UNSUPPORTED, SAMPLE_CAMS, webcamRoutes } from "@/stories/fixtures/webcam-data";
import { WithFakeApi } from "@/stories/fixtures/WithFakeApi";

const meta = { title: "Webcams/Public cams", parameters: { layout: "fullscreen" } } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

// A fixed "now" so the local times and the day or night hints do not change between runs.
const NOW = Date.UTC(2026, 11, 10, 18, 30);

function Page({ options }: { options?: Parameters<typeof webcamRoutes>[0] }) {
  const [route] = useState(() => webcamRoutes(options));
  return (
    <WithFakeApi route={route}>
      <WebcamsPage nowMs={NOW} />
    </WithFakeApi>
  );
}

export const Gallery: Story = { name: "Gallery: 11 cams, grouped by kind", render: () => <Page /> };
export const WithProblems: Story = { name: "Gallery with problems in this install's own lists", render: () => <Page options={{ problems: true }} /> };
export const Empty: Story = { render: () => <Page options={{ scenario: "empty" }} /> };
export const Loading: Story = { render: () => <Page options={{ scenario: "loading" }} /> };
export const ErrorState: Story = { name: "Error", render: () => <Page options={{ scenario: "error" }} /> };

export const Card: Story = {
  name: "Card: permits, unclear, restricts, added on this install",
  render: () => (
    <div className="grid max-w-5xl grid-cols-1 gap-4 md:grid-cols-2">
      {["caltrans-us101-moorpark", "cornell-feederwatch-sapsucker", "earthcam-times-square-north", "my-feeder"].map((id) => {
        const cam = SAMPLE_CAMS.find((c) => c.id === id);
        return cam ? <WebcamCard key={id} cam={cam} now={NOW} onWatch={() => undefined} /> : null;
      })}
    </div>
  ),
};

export const Tabs: Story = { render: () => <PlacesTabs /> };

function Dialog({ id, options }: { id: string; options?: Parameters<typeof webcamRoutes>[0] }) {
  const [route] = useState(() => webcamRoutes(options));
  const cam = SAMPLE_CAMS.find((c) => c.id === id) ?? SAMPLE_CAMS[0];
  return <WithFakeApi route={route}>{cam ? <WatchCamDialog cam={cam} takenNames={[]} onClose={() => undefined} /> : null}</WithFakeApi>;
}
export const WatchDialog: Story = { name: "Watch this: choose the questions", render: () => <Dialog id="caltrans-us101-moorpark" /> };
export const WatchDialogEnded: Story = {
  name: "Watch this: the feed has ended",
  render: () => <Dialog id="nasa-iss-live" options={{ check: () => ({ status: 200, body: CHECK_ENDED }) }} />,
};

const STATES: [string, LinkCheckState][] = [
  ["Checking", { kind: "checking" }],
  ["Direct stream", { kind: "result", result: CHECK_OK_DIRECT }],
  ["Page, live", { kind: "result", result: CHECK_OK_PAGE }],
  ["Feed ended", { kind: "result", result: CHECK_ENDED }],
  ["Resolver not installed", { kind: "result", result: CHECK_NO_RESOLVER }],
  ["Not a supported page", { kind: "result", result: CHECK_UNSUPPORTED }],
  ["Too many checks (429)", { kind: "limited", retryAfterS: 17 }],
  ["Check could not run", { kind: "unavailable", message: "Cannot reach the server" }],
  ["Not a valid address", { kind: "invalid", message: "The address starts with rtsp://, rtsps://, http:// or https://." }],
];

export const LinkBoxStates: Story = {
  name: "Paste a link: every state of the preview",
  render: () => (
    <div className="grid max-w-5xl grid-cols-1 gap-8 lg:grid-cols-2">
      {STATES.map(([name, state]) => (
        <div key={name} className="flex flex-col gap-2">
          <p className="text-xs font-medium text-muted">{name}</p>
          <LinkField label="Camera address or link" value="https://www.youtube.com/watch?v=abcdefghijk" onChange={() => undefined} state={state} onCheck={() => undefined} />
        </div>
      ))}
    </div>
  ),
};
