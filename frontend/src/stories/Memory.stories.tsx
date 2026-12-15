import type { Meta, StoryObj } from "@storybook/react-vite";

import { MemoryPage } from "@/features/memory/MemoryPage";
import { SearchNote } from "@/features/memory/SearchNote";
import { fakeProblem } from "@/stories/fixtures/fakeApi";
import { WithFakeApi } from "@/stories/fixtures/WithFakeApi";

const meta = { title: "Pages/Memory", parameters: { layout: "fullscreen" } } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

const ANSWER = [
  "event: citations",
  `data: ${JSON.stringify({
    mode: "model",
    citations: [
      { n: 1, note_id: "n-0", stream_id: "s-yard", run_id: "r-1", level: 0, wall_start: "2026-12-09T13:00:00Z", wall_end: "2026-12-09T13:00:00Z", start_ms: 30000, end_ms: 30000, keyframe_url: null, text: "A red van backs up to the loading dock; two people unload boxes.", keyframe_sent: false },
      { n: 2, note_id: "n-1", stream_id: "s-yard", run_id: "r-1", level: 0, wall_start: "2026-12-09T13:01:00Z", wall_end: "2026-12-09T13:01:00Z", start_ms: 90000, end_ms: 90000, keyframe_url: null, text: "The van leaves the yard through the gate.", keyframe_sent: false },
    ],
  })}`,
  "",
  "event: chunk",
  `data: ${JSON.stringify({ text: "The red van arrived at about 13:00 and backed up to the dock [1]; it left through the gate a minute later [2]." })}`,
  "",
  "event: done",
  "data: {}",
  "",
  "",
].join("\n");

/** Start a search and an ask once the page is up (the story shows the results). */
function Filled({ ask }: { ask: "answer" | "none" }) {
  return (
    <div
      ref={(el) => {
        if (!el) return;
        window.setTimeout(() => {
          const inputs = el.querySelectorAll("input");
          const descriptor = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value");
          inputs.forEach((input, i) => {
            // React tracks the value through the prototype's setter, so call that one.
            // eslint-disable-next-line @typescript-eslint/unbound-method
            Reflect.apply(descriptor?.set ?? (() => undefined), input, [
              i === 0 ? "red van" : ask === "answer" ? "When did the van come?" : "Was there a giraffe?",
            ]);
            input.dispatchEvent(new Event("input", { bubbles: true }));
          });
          el.querySelectorAll("form").forEach((form) => {
            form.requestSubmit();
          });
        }, 300);
      }}
    >
      <MemoryPage />
    </div>
  );
}

export const Start: Story = {
  name: "Before a search",
  render: () => (
    <WithFakeApi>
      <MemoryPage />
    </WithFakeApi>
  ),
};
export const ResultsAndAnswer: Story = {
  name: "Results and a cited answer",
  render: () => (
    <WithFakeApi route={(m, u) => (m === "POST" && u.endsWith("/memory/ask") ? { status: 200, text: ANSWER, headers: { "Content-Type": "text/event-stream" } } : undefined)}>
      <Filled ask="answer" />
    </WithFakeApi>
  ),
};
export const NoEvidence: Story = {
  name: "No evidence",
  render: () => (
    <WithFakeApi
      scenario="empty"
      route={(m, u) => (m === "POST" && u.endsWith("/memory/ask") ? { status: 404, body: fakeProblem(404, "memory.no_evidence", "No evidence") } : undefined)}
    >
      <Filled ask="none" />
    </WithFakeApi>
  ),
};
export const Busy: Story = {
  name: "Busy (429 memory.busy)",
  render: () => (
    <WithFakeApi
      scenario="empty"
      route={(m, u) => (m === "POST" && u.endsWith("/memory/ask") ? { status: 429, body: fakeProblem(429, "memory.busy", "Busy") } : undefined)}
    >
      <Filled ask="none" />
    </WithFakeApi>
  ),
};
export const Paused: Story = {
  name: "Paused (inference down)",
  render: () => (
    <WithFakeApi scenario="paused">
      <MemoryPage />
    </WithFakeApi>
  ),
};
export const ErrorState: Story = {
  name: "Error",
  render: () => (
    <WithFakeApi scenario="error">
      <Filled ask="none" />
    </WithFakeApi>
  ),
};

const FALLBACK = {
  query: "red van",
  items: [],
  method: "text" as const,
  note: "Matching on words only: the embedding service is not answering, so notes are not matched by meaning.",
  skipped: [
    { source: "vector" as const, code: "unavailable" as const, detail: null },
    { source: "image" as const, code: "not_configured" as const, detail: null },
  ],
};
export const SearchTextFallback: Story = {
  name: "Search note: only the text index answered (with the reasons)",
  render: () => (
    <div className="max-w-3xl p-6">
      <SearchNote data={FALLBACK} />
    </div>
  ),
};
export const SearchTextFallbackTimeout: Story = {
  name: "Search note: a source timed out",
  render: () => (
    <div className="max-w-3xl p-6">
      <SearchNote data={{ ...FALLBACK, note: null, skipped: [{ source: "vector", code: "timeout", detail: "no answer in 5 s" }] }} />
    </div>
  ),
};
