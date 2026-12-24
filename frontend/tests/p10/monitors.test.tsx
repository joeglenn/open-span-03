/* Monitors: what the form sends, and when the switch stops showing an old click. */
import { act, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Monitor } from "@/lib/api/types";
import { p5Routes, type FakeRoute } from "@/stories/fixtures/fakeApi";
import { SAMPLE_MONITORS, SAMPLE_STREAMS } from "@/stories/fixtures/p5-data";

import { mockApi, renderApp } from "../helpers";

type Call = { method: string; url: string; body: unknown };

function serve(override: FakeRoute) {
  const calls: Call[] = [];
  const base = p5Routes("data");
  mockApi((method, url, body) => {
    calls.push({ method, url, body });
    return override(method, url, body) ?? base(method, url, body);
  });
  return calls;
}

const wait = (ms: number) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });

function yard(enabled: boolean, state: string, runId = "r1"): Monitor {
  const [first] = SAMPLE_MONITORS;
  if (!first) throw new Error("no sample monitor");
  return { ...first, enabled, health: { ...first.health, state, run_id: runId, reason: null, detail: null } };
}

const patches = (calls: Call[], end: string) => calls.filter((c) => c.method === "PATCH" && c.url.endsWith(end)).map((c) => c.body);

async function openForm() {
  fireEvent.click(screen.getByRole("button", { name: /^Edit / }));
  await wait(50);
  return within(screen.getByTestId("monitor-form"));
}

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
});

describe("the camera form and a run started by hand", () => {
  const byHand = () =>
    serve((method, url) => (method === "PATCH" ? { status: 200, body: {} } : url.endsWith("/api/v1/monitors") ? { status: 200, body: [yard(false, "running")] } : undefined));

  it("a rename does not send the switch, so the run goes on", async () => {
    const calls = byHand();
    renderApp("/monitors");
    await wait(50);
    const form = await openForm();
    fireEvent.change(form.getByRole("textbox", { name: "Name" }), { target: { value: "Renamed" } });
    fireEvent.click(form.getByRole("button", { name: "Save" }));
    await wait(100);
    expect(patches(calls, "/monitor")).toHaveLength(1);
    expect(patches(calls, "/monitor")[0]).not.toHaveProperty("enabled");
  });

  it("shows the switch as the row does, says why, and switching it off is sent", async () => {
    const calls = byHand();
    renderApp("/monitors");
    await wait(50);
    expect(screen.getByRole("switch")).toBeChecked();
    const form = await openForm();
    const on = form.getByRole("switch", { name: /Monitor on/ });
    expect(on).toBeChecked();
    expect(on).toHaveAccessibleName(/started by hand/);
    fireEvent.click(on);
    fireEvent.click(form.getByRole("button", { name: "Save" }));
    await wait(100);
    expect(patches(calls, "/monitor")[0]).toMatchObject({ enabled: false });
  });

  it("a changed schedule is followed: the hint says so and the switch is sent as shown", async () => {
    const calls = byHand();
    renderApp("/monitors");
    await wait(50);
    const form = await openForm();
    const [always, windows] = [form.getByRole("radio", { name: "Always" }), form.getByRole("radio", { name: "On days and times" })];
    const [other, stored] = always.matches(":checked") ? [windows, always] : [always, windows];
    fireEvent.click(other);
    expect(form.getByRole("switch", { name: /Monitor on/ })).toHaveAccessibleName(/saving makes it follow the schedule/);
    fireEvent.click(stored);
    expect(form.getByRole("switch", { name: /Monitor on/ })).toHaveAccessibleName(/started by hand; off stops it/);
    fireEvent.click(other);
    fireEvent.click(form.getByRole("button", { name: "Save" }));
    await wait(100);
    expect(patches(calls, "/monitor")[0]).toMatchObject({ enabled: true });
  });

  it("a changed schedule with the switch moved off still stops it", async () => {
    const calls = byHand();
    renderApp("/monitors");
    await wait(50);
    const form = await openForm();
    for (const radio of form.getAllByRole("radio", { name: /^(Always|On days and times)$/ })) if (!radio.matches(":checked")) fireEvent.click(radio);
    fireEvent.click(form.getByRole("switch", { name: /Monitor on/ }));
    fireEvent.click(form.getByRole("button", { name: "Save" }));
    await wait(100);
    expect(patches(calls, "/monitor")[0]).toMatchObject({ enabled: false });
  });

  it("a cadence and a High detail edit do not send the switch", async () => {
    const calls = byHand();
    renderApp("/monitors");
    await wait(50);
    const form = await openForm();
    fireEvent.change(form.getByRole("combobox", { name: "Cadence preset" }), { target: { value: "eco" } });
    fireEvent.click(form.getByRole("switch", { name: /High detail/ }));
    fireEvent.click(form.getByRole("button", { name: "Save" }));
    await wait(100);
    expect(patches(calls, "/monitor")[0]).toMatchObject({ cadence_preset: "eco" });
    expect(patches(calls, "/monitor")[0]).not.toHaveProperty("enabled");
  });
});

describe("the switch after a click", () => {
  it("shows the list again once the click has settled, also when the camera comes back as it was", async () => {
    let server = yard(true, "scheduled");
    serve((method, url) => {
      if (method === "PATCH") {
        server = yard(false, "off");
        return { status: 200, body: server };
      }
      return url.endsWith("/api/v1/monitors") ? { status: 200, body: [server] } : undefined;
    });
    renderApp("/monitors");
    await wait(50);
    fireEvent.click(screen.getByRole("switch"));
    await wait(50);
    expect(screen.getByRole("switch")).not.toBeChecked();
    server = yard(true, "scheduled"); // switched on again from another tab
    await wait(5_100);
    expect(screen.getByRole("switch")).toBeChecked();
  });

  it("does not jump back while a poll overlaps the click, and returns when the request fails", async () => {
    serve((method, url) => (method === "PATCH" ? { status: 500, body: {} } : url.endsWith("/api/v1/monitors") ? { status: 200, body: [yard(true, "scheduled")] } : undefined));
    renderApp("/monitors");
    await wait(50);
    const answered = globalThis.fetch;
    vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
      if (init?.method === "PATCH") await new Promise((r) => setTimeout(r, 12_000));
      return answered(url, init);
    });
    fireEvent.click(screen.getByRole("switch"));
    for (let i = 0; i < 11; i++) {
      await wait(1_000);
      expect(screen.getByRole("switch")).not.toBeChecked();
    }
    await wait(2_000);
    expect(screen.getByRole("switch")).toBeChecked();
    vi.unstubAllGlobals();
  });
});

describe("High detail in a form opened before the streams have loaded", () => {
  function slowStreams() {
    const log = { ready: false };
    const calls = serve((method, url) => {
      if (method === "PATCH") return { status: 200, body: {} };
      if (url.endsWith("/api/v1/monitors")) return { status: 200, body: [yard(true, "running")] };
      if (url.endsWith("/api/v1/streams")) return log.ready ? { status: 200, body: SAMPLE_STREAMS.map((s) => ({ ...s, detail: "high" })) } : { status: 500, body: {} };
      return undefined;
    });
    return { log, calls };
  }

  it("shows the setting once it is known, and saving without touching it does not send it", async () => {
    const { log, calls } = slowStreams();
    renderApp("/monitors");
    await wait(50);
    const form = await openForm();
    log.ready = true;
    await wait(5_100);
    expect(form.getByRole("switch", { name: /High detail/ })).toBeChecked();
    fireEvent.change(form.getByRole("textbox", { name: "Name" }), { target: { value: "Renamed" } });
    fireEvent.click(form.getByRole("button", { name: "Save" }));
    await wait(100);
    expect(patches(calls, "/s-yard")).toEqual([{ name: "Renamed" }]);
  });

  it("sends what the user chose, and saving before it is known sends nothing", async () => {
    const { log, calls } = slowStreams();
    renderApp("/monitors");
    await wait(50);
    fireEvent.click((await openForm()).getByRole("button", { name: "Save" }));
    await wait(100);
    expect(patches(calls, "/s-yard")).toEqual([]);
    log.ready = true;
    await wait(5_100);
    const form = await openForm();
    fireEvent.click(form.getByRole("switch", { name: /High detail/ }));
    fireEvent.click(form.getByRole("button", { name: "Save" }));
    await wait(100);
    expect(patches(calls, "/s-yard")).toEqual([{ detail: "standard" }]);
  });
});
