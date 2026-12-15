/* High detail: the System rows, the Watch view (switch, fallback note), the stream list; and the unknown note on Overview. */
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { WatchApiContext } from "@/features/watch/api-context";
import { createMockWatchApi, type MockScenario } from "@/features/watch/api/mock/mockWatchApi";
import type { WatchApi } from "@/features/watch/api/WatchApi";
import { LivePage } from "@/features/watch/LivePage";
import { FAKE_STATUS, p5Routes } from "@/stories/fixtures/fakeApi";
import { SAMPLE_MONITORS, SAMPLE_STREAMS } from "@/stories/fixtures/p5-data";

import { mockApi, renderApp } from "../helpers";

const HD = (over: object) => ({ configured: true, sleeping: false, reachable: true, model: "decision-4b-hd", image_tokens: null, ...over });
const withStatus = (high_detail: object | undefined, capacity?: object) => ({ ...FAKE_STATUS, ...(high_detail ? { high_detail } : {}), ...(capacity ? { capacity } : {}) });

function system(body: object) {
  const base = p5Routes("data");
  mockApi((m, url, b) => (url.endsWith("/system/status") ? { status: 200, body } : base(m, url, b)));
}

describe("System page: the High detail server", () => {
  it.each([
    ["not set up", undefined, "Not set up"],
    ["asleep", HD({ sleeping: true }), "Asleep (normal)"],
    ["ready", HD({}), "Ready"],
    ["not answering", HD({ reachable: false, detail: "connection refused" }), "Not answering"],
  ])("shows %s on its own row", async (_name, hd, label) => {
    system(withStatus(hd));
    renderApp("/system");
    const row = await screen.findByTestId("high-detail-server");
    expect(within(row).getByTestId("high-detail-state")).toHaveTextContent(label);
    // Never a row of the endpoints table, never in the header's inference pill.
    expect(within(screen.getByRole("table")).queryByText("fast_hd")).toBeNull();
  });

  it("only 'not answering' is red; not set up and asleep are normal", async () => {
    system(withStatus(HD({ sleeping: true })));
    renderApp("/system");
    const row = await screen.findByTestId("high-detail-server");
    expect(row.querySelector("[data-tone]")?.getAttribute("data-tone")).toBe("idle");
  });

  it("keeps the header pill on the fast endpoint: a down High detail server does not turn it red", async () => {
    system(withStatus(HD({ reachable: false })));
    renderApp("/system");
    await screen.findByTestId("high-detail-server");
    expect(screen.getByRole("link", { name: /Inference ready/ })).toBeInTheDocument();
  });

  it("labels the fast_hd capacity row next to the standard one", async () => {
    system(withStatus(HD({}), { demand_hz: 3, capacity_hz: 6.6, endpoints: [{ name: "fast", demand_hz: 3, capacity_hz: 6.6 }, { name: "fast_hd", demand_hz: 1, capacity_hz: 3.8 }], streams: [] }));
    renderApp("/system");
    const hd = await screen.findByTestId("capacity-fast_hd");
    expect(hd).toHaveTextContent("High detail (fast_hd)");
    expect(hd).toHaveTextContent("3.8");
    expect(screen.getByTestId("capacity-fast")).toHaveTextContent("Standard detail (fast)");
  });
});

function at(api: WatchApi, path: string, high: object | undefined, ui: ReactNode = <LivePage />) {
  mockApi((_m, url) => (url.endsWith("/system/status") ? { status: 200, body: withStatus(high) } : undefined));
  return render(
    <WatchApiContext value={api}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/live/:streamId?" element={ui} />
        </Routes>
      </MemoryRouter>
    </WatchApiContext>,
  );
}

async function demo(scenario: MockScenario) {
  const api = createMockWatchApi({ latencyMs: 0, renderFrames: false, scenario });
  const [stream] = await api.listStreams();
  if (!stream) throw new Error("no demo stream");
  return { api, stream };
}

describe("Watch view: High detail", () => {
  it("puts the Asks section before the stream settings in the document", async () => {
    const { api, stream } = await demo("highdetail");
    at(api, `/live/${stream.id}`, HD({}));
    const settings = await screen.findByTestId("stream-settings");
    const asks = await screen.findByRole("heading", { level: 2, name: "Asks" });
    expect(asks.compareDocumentPosition(settings) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const section = asks.closest("section");
    expect(section?.compareDocumentPosition(settings)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    expect(section?.contains(settings)).toBe(false);
  });

  it("a stream set to high but on standard says so; the switch is disabled without a server", async () => {
    const { api, stream } = await demo("highdetail-down");
    at(api, `/live/${stream.id}`, undefined);
    const label = await screen.findByTestId("detail-label");
    expect(label).toHaveTextContent("High detail (not available: using standard)");
    const settings = await screen.findByTestId("stream-settings");
    expect(within(settings).getByRole("switch", { name: /High detail/ })).toBeChecked();
    // Said once in the header chip and once in the one quiet note: the settings show the setting only.
    const note = await screen.findByTestId("high-detail-note");
    expect(settings).not.toHaveTextContent(/using standard|standard server/);
    expect(screen.queryByTestId("high-detail-using-standard")).toBeNull();
    expect(screen.queryByTestId("degraded-notes")).toBeNull();
    expect(note).toHaveTextContent("using standard");
    const said = document.body.textContent.match(/not available: using standard/g) ?? [];
    expect(said).toHaveLength(2);
  });

  it("degraded ONLY because the High detail server is down is a quiet note: still running, not a failing camera", async () => {
    const { api, stream } = await demo("highdetail-down");
    at(api, `/live/${stream.id}`, HD({ reachable: false }));
    const note = await screen.findByTestId("degraded-note");
    expect(note).toHaveAttribute("data-reason", "high_detail_unavailable");
    expect(within(note).getByTestId("high-detail-note")).toHaveTextContent("High detail (not available: using standard). Still running");
    expect(note).not.toHaveTextContent("Running with less");
    // Details holds the scrubbed error; the stream is still live, not "Not live".
    expect(within(note).getByTestId("reason-raw")).not.toHaveAttribute("open");
    await waitFor(() => { expect(screen.queryByTestId("not-live-badge")).toBeNull(); });
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("switching High detail on a running stream patches the stream, with no restart", async () => {
    const { api, stream } = await demo("highdetail");
    const patches: object[] = [];
    const real = api.updateStream.bind(api);
    api.updateStream = async (id, patch) => {
      patches.push(patch);
      return real(id, patch);
    };
    at(api, `/live/${stream.id}`, HD({}));
    const settings = await screen.findByTestId("stream-settings");
    const sw = within(settings).getByRole("switch", { name: /High detail/ });
    await waitFor(() => { expect(sw).toBeEnabled(); });
    expect(sw).toBeChecked();
    await userEvent.click(sw);
    await waitFor(() => { expect(patches).toEqual([{ detail: "standard" }]); });
    expect(sw).not.toBeChecked();
  });

  it("a refused change puts the switch back and says why at the switch", async () => {
    const { api, stream } = await demo("highdetail");
    api.updateStream = () => Promise.reject(new Error("boom"));
    at(api, `/live/${stream.id}`, HD({}));
    const settings = await screen.findByTestId("stream-settings");
    const sw = within(settings).getByRole("switch", { name: /High detail/ });
    await waitFor(() => { expect(sw).toBeEnabled(); });
    await userEvent.click(sw);
    expect(await within(settings).findByRole("alert")).toBeInTheDocument();
    expect(sw).toBeChecked();
  });

  it("lists High detail in the stream picker", async () => {
    const { api, stream } = await demo("highdetail");
    await api.createStream({ name: "Second", kind: "rtsp" });
    at(api, `/live/${stream.id}`, HD({}));
    const picker = await screen.findByLabelText("Stream");
    expect(within(picker).getByRole("option", { name: /Street corner \(demo\) · High detail/ })).toBeInTheDocument();
  });

  it("shows a page link's title and that its address is looked up again by itself", async () => {
    const { api, stream } = await demo("webcam");
    at(api, `/live/${stream.id}`, undefined);
    const line = await screen.findByTestId("link-title-line");
    expect(line).toHaveTextContent("NASA: ISS live views of Earth");
    expect(line).toHaveTextContent("looked up again by itself");
  });
});

describe("Monitors: link and detail", () => {
  it("shows the link's title and the looked-up note, and a quiet 'standard detail' state when only High detail is down", async () => {
    const base = p5Routes("data");
    const monitors = SAMPLE_MONITORS.map((m, i) =>
      i === 0
        ? { ...m, link_kind: "resolved", link_title: "Harbour live", health: { ...m.health, state: "degraded", reason: "high_detail_unavailable", detail: "The High detail server is not answering; running on the standard server.", raw: null, notes: [] } }
        : m,
    );
    const streams = SAMPLE_STREAMS.map((s, i) => (i === 0 ? { ...s, id: monitors[0]?.stream_id ?? s.id, detail: "high", detail_in_effect: "standard" } : s));
    mockApi((m, url, b) => (url.endsWith("/api/v1/monitors") ? { status: 200, body: monitors } : url.endsWith("/api/v1/streams") ? { status: 200, body: streams } : base(m, url, b)));
    renderApp("/monitors");
    const rows = await screen.findAllByTestId("monitor-row");
    const row = rows[0] ?? document.body;
    expect(within(row).getByTestId("monitor-link-title")).toHaveTextContent("Harbour live · page link, looked up again by itself");
    await waitFor(() => { expect(within(row).getByTestId("monitor-detail-setting")).toHaveTextContent("High detail (not available: using standard)"); });
    expect(within(row).getByTestId("monitor-health")).toHaveTextContent("Running (standard detail)");
    expect(within(row).getByTestId("monitor-detail").className).toContain("text-muted");
    expect(within(row).getByTestId("monitor-health").closest("[data-tone]")?.getAttribute("data-tone")).toBe("ok");
  });
});

describe("Overview: the unknown state", () => {
  it("says for how long there was no clear reading, from the event's own times", async () => {
    const base = p5Routes("data");
    mockApi((m, url, b) =>
      url.includes("/api/v1/events")
        ? { status: 200, body: { items: [{ id: "e1", kind: "state_change", to_state: "unknown", from_state: "off", start_ms: 20_000, end_ms: 34_000, at: "2026-12-10T12:00:00Z", ask_id: "a1", question: "Is there a person?", run_id: "r1", stream_id: "s1", stream_name: "Gate", acknowledged: false, confirmed: null, frame_id: null, frame_url: null }], next_cursor: null } }
        : base(m, url, b),
    );
    renderApp("/");
    const note = await screen.findByTestId("no-reading-note");
    expect(note).toHaveTextContent("no clear reading for 14 s");
    const row = note.closest<HTMLElement>("[data-testid=recent-event]") ?? note;
    expect(row).toHaveTextContent("No clear reading");
    expect(row).not.toHaveTextContent("Unsure");
  });
});

describe("Watch: a page link's title arrives after the stream connected", () => {
  it("reads the stream list again, so the title and 'looked up again' line appear without a reload", async () => {
    const { api, stream } = await demo("webcam");
    const real = api.listStreams.bind(api);
    let reads = 0;
    api.listStreams = async (signal) => {
      reads += 1;
      const list = await real(signal);
      // The first read is from before the first connection: no title yet.
      return reads === 1 ? list.map((s) => ({ ...s, link_title: null, link_kind: null })) : list;
    };
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      at(api, `/live/${stream.id}`, undefined);
      await screen.findByTestId("run-bar");
      expect(screen.queryByTestId("link-title-line")).toBeNull();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10_500);
      });
      expect(await screen.findByTestId("link-title-line")).toHaveTextContent("NASA: ISS live views of Earth");
      expect(reads).toBeGreaterThanOrEqual(2);
    } finally {
      vi.useRealTimers();
    }
  });
});
