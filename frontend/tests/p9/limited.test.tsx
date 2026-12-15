import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { describe, expect, it } from "vitest";

import { capacityLine } from "@/features/overview/overview";
import { isOverload, limitedText, limitedTodo, rateNote, sharedNote } from "@/features/watch/limited";
import { WatchApiContext } from "@/features/watch/api-context";
import { createMockWatchApi, type MockScenario } from "@/features/watch/api/mock/mockWatchApi";
import { LivePage } from "@/features/watch/LivePage";
import { FAKE_STATUS, p5Routes } from "@/stories/fixtures/fakeApi";

import { mockApi, renderApp } from "../helpers";

describe("limited_by wording", () => {
  it("says the model is shared, and by how many cameras when that is known", () => {
    expect(limitedTodo("model")).toContain("shared by every running camera");
    expect(sharedNote(3)).toBe("Limited by the model: 3 cameras share it.");
    expect(sharedNote(1)).toBeNull();
  });

  it("has the four sentences, and only the model is an overload", () => {
    expect(limitedText("source")).toBe("The camera sends frames more slowly than the questions ask for.");
    expect(limitedText("cadence")).toBe("Limited by how often the questions are checked.");
    expect(limitedText("scene")).toBe("The picture is not changing, so readings are carried over.");
    expect(limitedText("model")).toBe("The models cannot keep up.");
    expect(limitedText("none")).toBeNull();
    expect(limitedText(undefined)).toBeNull();
    expect(limitedText("something_new")).toBeNull();
    expect(isOverload("model")).toBe(true);
    for (const other of ["source", "cadence", "scene", "none", undefined]) expect(isOverload(other)).toBe(false);
    expect(rateNote("model")).toContain("faster model");
    expect(limitedTodo("none")).toBeNull();
  });

  it("'overloaded' appears nowhere in the sentences of the other causes", () => {
    for (const c of ["source", "cadence", "scene"]) expect(`${limitedText(c) ?? ""} ${limitedTodo(c) ?? ""}`.toLowerCase()).not.toMatch(/overload|cannot keep up/);
  });

  it("Overview: more asked than answered is not called an overload; the server's flag is", () => {
    const base = { demand_hz: 9, capacity_hz: 6.6, endpoints: [], streams: [] };
    expect(capacityLine(base)).not.toMatch(/keep up|overload/i);
    expect(capacityLine({ ...base, overloaded: true })).toContain("The models cannot keep up");
  });
});

async function watch(scenario: MockScenario) {
  const api = createMockWatchApi({ latencyMs: 0, renderFrames: false, scenario });
  const [stream] = await api.listStreams();
  if (!stream) throw new Error("no stream");
  mockApi((_m, url) => (url.endsWith("/system/status") ? { status: 200, body: FAKE_STATUS } : undefined));
  render(
    <WatchApiContext value={api}>
      <MemoryRouter initialEntries={[`/live/${stream.id}`]}>
        <Routes>
          <Route path="/live/:streamId?" element={<LivePage />} />
        </Routes>
      </MemoryRouter>
    </WatchApiContext>,
  );
}

describe("Watch: what limits the readings, beside the figure", () => {
  it.each([
    ["limited-source", "The camera sends frames more slowly"],
    ["limited-scene", "The picture is not changing"],
    ["limited-model", "The models cannot keep up"],
  ] as const)("%s", async (scenario, text) => {
    await watch(scenario);
    const line = await screen.findByTestId("limited-by");
    expect(line).toHaveTextContent(text);
    expect(screen.getByTestId("stage-rates")).toHaveAttribute("title", expect.stringContaining(text));
    // Only the models may say they cannot keep up.
    if (scenario !== "limited-model") expect(document.body.textContent).not.toMatch(/cannot keep up/);
  });

  it("the usual case (limited by the cadence) adds no line, only the tooltip", async () => {
    await watch("default");
    await waitFor(() => {
      expect(screen.getByTestId("stage-rates")).toHaveAttribute("title", expect.stringContaining("how often the questions are checked"));
    });
    expect(screen.queryByTestId("limited-by")).toBeNull();
  });
});

describe("System: per-stream limits", () => {
  it("lists each stream's cause, and the overload line only when the server says overloaded", async () => {
    const base = p5Routes("data");
    const capacity = {
      demand_hz: 9,
      capacity_hz: 6.6,
      endpoints: [{ name: "fast", demand_hz: 9, capacity_hz: 6.6 }],
      streams: [
        { stream_id: "a", name: "Dock", state: "running", demand_hz: 3, answers_hz: 1, effective_hz: 1, limited_by: "source", source_hz: 0.8, carried_hz: 0, overloaded: false, share: 0.3 },
        { stream_id: "b", name: "Lobby", state: "running", demand_hz: 6, answers_hz: 2, effective_hz: 2, limited_by: "model", source_hz: 5, carried_hz: 0, overloaded: true, share: 0.7 },
      ],
      overloaded: true,
    };
    mockApi((m, url, b) => (url.endsWith("/system/status") ? { status: 200, body: { ...FAKE_STATUS, capacity } } : base(m, url, b)));
    renderApp("/system");
    const box = await screen.findByTestId("stream-limits");
    expect(box).toHaveTextContent("Dock: The camera sends frames more slowly");
    expect(box).toHaveTextContent("Lobby: The models cannot keep up.");
    expect(box).toHaveTextContent("Limited by the model: 2 cameras share it.");
    expect(screen.getByTestId("overloaded")).toHaveTextContent("faster model");
  });

  it("not overloaded: no overload line", async () => {
    const base = p5Routes("data");
    const capacity = { demand_hz: 9, capacity_hz: 6.6, endpoints: [{ name: "fast", demand_hz: 9, capacity_hz: 6.6 }], streams: [], overloaded: false };
    mockApi((m, url, b) => (url.endsWith("/system/status") ? { status: 200, body: { ...FAKE_STATUS, capacity } } : base(m, url, b)));
    renderApp("/system");
    await screen.findByTestId("capacity-rows");
    expect(screen.queryByTestId("overloaded")).toBeNull();
  });

  it("says in one sentence that the deep model is busy, from the server's own counters", async () => {
    const base = p5Routes("data");
    const note =
      "The deep model was busy 43 % of the last minute (17 confirmations and 4 notes a minute) on the same graphics card, so the cameras' readings take longer meanwhile.";
    const capacity = {
      demand_hz: 9,
      capacity_hz: 6.6,
      endpoints: [{ name: "fast", demand_hz: 9, capacity_hz: 6.6 }],
      streams: [],
      overloaded: true,
      background: { deep_busy_share: 0.43, confirmations_per_min: 17, notes_per_min: 4.4, other_per_min: 0, note },
    };
    mockApi((m, url, b) => (url.endsWith("/system/status") ? { status: 200, body: { ...FAKE_STATUS, capacity } } : base(m, url, b)));
    renderApp("/system");
    expect(await screen.findByTestId("background-load")).toHaveTextContent(note);
  });

  it("no background sentence when the server sends none", async () => {
    const base = p5Routes("data");
    const capacity = {
      demand_hz: 9,
      capacity_hz: 6.6,
      endpoints: [{ name: "fast", demand_hz: 9, capacity_hz: 6.6 }],
      streams: [],
      overloaded: true,
      background: { deep_busy_share: 0.05, confirmations_per_min: 1, notes_per_min: 0, other_per_min: 0, note: null },
    };
    mockApi((m, url, b) => (url.endsWith("/system/status") ? { status: 200, body: { ...FAKE_STATUS, capacity } } : base(m, url, b)));
    renderApp("/system");
    await screen.findByTestId("overloaded");
    expect(screen.queryByTestId("background-load")).toBeNull();
  });
});
