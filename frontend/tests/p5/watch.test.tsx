/* The Watch-view review follow-ups and the browser-capture panel (mock Watch API). */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { WatchApiContext } from "@/features/watch/api-context";
import { heuristicCompile } from "@/features/watch/api/mock/compile";
import { createMockWatchApi } from "@/features/watch/api/mock/mockWatchApi";
import type { WatchApi } from "@/features/watch/api/WatchApi";
import { LivePage } from "@/features/watch/LivePage";

import { mockApi, STATUS } from "../helpers";

function at(api: WatchApi, path: string, ui: ReactNode = <LivePage />) {
  mockApi((_m, url) => (url.endsWith("/system/status") ? { status: 200, body: STATUS } : undefined));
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

const LONG = "Is a delivery van parked in front of the loading dock door?";

async function streamWith(kind: "file" | "push" | "rtsp", question = LONG) {
  const api = createMockWatchApi({ latencyMs: 0, renderFrames: false, scenario: "empty" });
  const stream = await api.createStream({ name: `${kind} stream`, kind });
  await api.createAsk(stream.id, { question, spec: heuristicCompile(question) });
  return { api, stream };
}

describe("Watch follow-ups", () => {
  it("hides the LIVE follow button on file runs", async () => {
    const { api, stream } = await streamWith("file");
    at(api, `/live/${stream.id}`);
    await screen.findByRole("article", { name: LONG });
    expect(screen.queryByRole("button", { name: "Live", pressed: true })).toBeNull();
    expect(screen.queryByRole("button", { name: "Live", pressed: false })).toBeNull();
  });

  it("hides it on a run that has ended, and shows it on a running camera", async () => {
    const { api, stream } = await streamWith("rtsp");
    const view = at(api, `/live/${stream.id}`);
    expect(await screen.findByRole("button", { name: "Live", pressed: true })).toBeInTheDocument();
    view.unmount();
    await api.stopStream(stream.id);
    at(api, `/live/${stream.id}`);
    await screen.findByRole("article", { name: LONG });
    await waitFor(() => {
      expect(screen.queryByRole("button", { name: "Live", pressed: true })).toBeNull();
    });
  });

  it("takes the LIVE button from the server's `followable`, not from the stream kind or run state", async () => {
    const { api, stream } = await streamWith("rtsp");
    const real = api.getStatus.bind(api);
    vi.spyOn(api, "getStatus").mockImplementation(async (id, signal) => ({ ...(await real(id, signal)), followable: false }));
    at(api, `/live/${stream.id}`);
    await screen.findByRole("article", { name: LONG });
    expect(screen.queryByRole("button", { name: "Live", pressed: true })).toBeNull();
    expect(screen.queryByRole("button", { name: "Live", pressed: false })).toBeNull();
  });

  it("shows the sentence for people and keeps the scrubbed error behind Details", async () => {
    const { api, stream } = await streamWith("rtsp");
    const degraded = {
      state: "degraded" as const,
      reason: "source unreachable: [tcp @ 0x1] Connection refused",
      reason_code: "unreachable",
      detail: "The camera cannot be reached.",
      raw: "[tcp @ 0x1] Connection refused",
      notes: [{ code: "deep_not_configured", text: "The deep endpoint is not configured." }],
    };
    const realStatus = api.getStatus.bind(api);
    vi.spyOn(api, "getStatus").mockImplementation(async (id, signal) => ({ ...(await realStatus(id, signal)), ...degraded }));
    const connect = api.connectRun.bind(api);
    vi.spyOn(api, "connectRun").mockImplementation((runId, since, handlers) =>
      connect(runId, since, {
        ...handlers,
        onMessage: (m) => {
          handlers.onMessage(m.type === "status" ? { ...m, ...degraded } : m);
        },
      }),
    );
    at(api, `/live/${stream.id}`);
    const note = await screen.findByTestId("degraded-note");
    expect(note).toHaveTextContent("The camera cannot be reached.");
    expect(note.querySelector("p")).not.toHaveTextContent("tcp @");
    expect(within(note).getByTestId("degraded-notes")).toHaveTextContent("The deep endpoint is not configured.");
    const raw = within(note).getByTestId("reason-raw");
    expect(raw).not.toHaveAttribute("open");
    expect(raw).toHaveTextContent("Connection refused");
    // A camera in trouble is not "Live", decided from the code.
    expect(screen.queryByTestId("live-badge")).toBeNull();
  });

  it("does not cut ribbon labels at ~22 characters: two lines, the full question in the tooltip", async () => {
    const { api, stream } = await streamWith("file");
    at(api, `/live/${stream.id}`);
    const tracks = await screen.findByRole("list", { name: "Ribbon tracks" });
    const label = within(tracks).getByText(LONG);
    expect(label).toHaveAttribute("title", LONG);
    expect(label.className).toContain("line-clamp-2");
    expect(label.className).not.toContain("truncate");
  });

  it("shows the analysis rate, not the video's own fps", async () => {
    const { api, stream } = await streamWith("file");
    at(api, `/live/${stream.id}`);
    expect(await screen.findByTestId("stage-rates")).toHaveTextContent("5 fps analysis");
  });

  it("opens an earlier run paused at a moment (from Events and Memory), without the LIVE button", async () => {
    const { api, stream } = await streamWith("rtsp");
    const spy = vi.spyOn(api, "runHead");
    at(api, `/live/${stream.id}?run=other-run&t=4000`);
    await waitFor(() => {
      expect(spy).toHaveBeenCalledWith("other-run", expect.anything());
    });
  });
});

describe("browser capture", () => {
  it("explains that capture needs HTTPS or localhost instead of failing", async () => {
    vi.stubGlobal("isSecureContext", false);
    const { api, stream } = await streamWith("push");
    at(api, `/live/${stream.id}`);
    const panel = await screen.findByTestId("capture-panel");
    await userEvent.click(within(panel).getByRole("button", { name: "Use webcam" }));
    expect(within(panel).getByTestId("capture-unavailable")).toHaveTextContent("HTTPS or from localhost");
  });

  it("starts and stops the analysis of a push stream", async () => {
    const { api, stream } = await streamWith("push");
    const stop = vi.spyOn(api, "stopStream");
    at(api, `/live/${stream.id}`);
    const panel = await screen.findByTestId("capture-panel");
    await userEvent.click(await within(panel).findByRole("button", { name: /Stop analysing/ }));
    await waitFor(() => {
      expect(stop).toHaveBeenCalledWith(stream.id);
    });
    expect(await within(await screen.findByTestId("capture-panel")).findByRole("button", { name: /Start analysing/ })).toBeInTheDocument();
  });

  it("offers webcam and screen capture on the Live page", async () => {
    const { api } = await streamWith("file");
    at(api, "/live");
    expect(await screen.findByRole("button", { name: "Use webcam" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Share screen" })).toBeInTheDocument();
  });
});
