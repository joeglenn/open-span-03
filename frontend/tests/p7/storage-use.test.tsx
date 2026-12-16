import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import {
  growthText,
  keepingNote,
  keepsLine,
  parseRetention,
  retentionPassLine,
  retentionSummary,
  trimmedNote,
  usageOf,
  type StreamStorage,
} from "@/features/storage/retention";
import { FAKE_STATUS, p5Routes } from "@/stories/fixtures/fakeApi";
import { RETENTION_GRACE, RETENTION_PASSES, STORAGE_USAGE_PENDING, STORAGE_WITH_USAGE, USAGE } from "@/stories/fixtures/storage-data";

import { mockApi, renderApp } from "../helpers";

const [GATE, , , PORCH] = USAGE.streams as [StreamStorage, StreamStorage, StreamStorage, StreamStorage];

function system(storage: object, extra: (m: string, url: string, b: unknown) => unknown = () => undefined) {
  const base = p5Routes("data");
  mockApi((m, url, b) => {
    const own = extra(m, url, b);
    if (own) return own as { status: number; body?: unknown };
    return url.endsWith("/system/status") ? { status: 200, body: { ...FAKE_STATUS, storage } } : base(m, url, b);
  });
}

describe("retention words", () => {
  it("reads the setting: empty keeps everything, whole days 1 to 36500", () => {
    expect(parseRetention("")).toEqual({ value: null, error: null });
    expect(parseRetention(" 7 ")).toEqual({ value: 7, error: null });
    expect(parseRetention("0").error).toMatch(/Whole days/);
    expect(parseRetention("1.5").error).toMatch(/Whole days/);
    expect(parseRetention("36501").error).toMatch(/Whole days/);
  });
  it("keeping everything: a number once it is measured, a plain sentence before", () => {
    expect(keepingNote(null, GATE)).toBe("Keeping everything: about 410 MB a day at the current rate.");
    expect(keepingNote(null, PORCH)).toBe("Keeping everything: the stored history grows for as long as the stream runs.");
    expect(keepingNote(null, undefined)).toMatch(/grows for as long/);
    expect(keepingNote(7, GATE)).toBeNull();
    expect(keepsLine(1)).toBe("History older than 1 day is removed, oldest first, while the stream keeps running.");
    expect(keepsLine(null)).toBeNull();
  });
  it("the Monitors line covers all of the history, not decisions", () => {
    expect(retentionSummary(30, undefined)).toBe("Keeps history 30 days");
    expect(retentionSummary(null, GATE)).toBe("Keeps everything (about 410 MB a day)");
    expect(retentionSummary(null, undefined)).toBe("Keeps everything");
  });
  it("growth, the retention passes and a trimmed run in words", () => {
    expect(growthText(GATE)).toBe("410 MB a day (last 24 hours)");
    expect(growthText({ ...PORCH, per_day_bytes: 5_000_000, measured_hours: 3.5 })).toBe("5.0 MB a day (last 3.5 hours)");
    expect(growthText(PORCH)).toBe("not measured yet");
    expect(retentionPassLine(RETENTION_PASSES)).toMatch(/^Removed by retention since the app started: 2100000 decisions/);
    expect(retentionPassLine(RETENTION_GRACE)).toMatch(/only reports for now until .*: it would remove 20000 events/);
    expect(retentionPassLine({ ...RETENTION_PASSES, removed: {} })).toBe("Retention has had nothing to remove since the app started.");
    expect(retentionPassLine(null)).toBeNull();
    expect(trimmedNote("2026-12-03T08:00:00Z", 7)).toMatch(/^History before .* was removed by retention \(this stream keeps 7 days\)\.$/);
    expect(trimmedNote(null, 7)).toBeNull();
    expect(usageOf({ storage: STORAGE_WITH_USAGE }, "s-shed")?.name).toBe("Shed");
    expect(usageOf(null, "s-shed")).toBeUndefined();
  });
});

describe("System page: disk use per stream", () => {
  it("lists streams by disk use with their retention, growth and oldest data, and the totals", async () => {
    system(STORAGE_WITH_USAGE);
    renderApp("/system");
    const panel = await screen.findByTestId("storage-use");
    expect(within(panel).getByRole("heading", { name: "Disk use per stream" })).toBeInTheDocument();
    const rows = within(panel).getAllByTestId("storage-use-row");
    expect(rows.map((r) => r.getAttribute("data-stream-id"))).toEqual(["s-gate", "s-yard", "s-shed", "s-porch"]);
    const [gate, yard, , porch] = rows as [HTMLElement, HTMLElement, HTMLElement, HTMLElement];
    expect(within(gate).getByTestId("storage-use-keeps")).toHaveTextContent("everything");
    expect(within(gate).getByTestId("storage-use-growth")).toHaveTextContent("410 MB a day (last 24 hours)");
    expect(within(yard).getByTestId("storage-use-keeps")).toHaveTextContent("30 days");
    expect(within(porch).getByTestId("storage-use-growth")).toHaveTextContent("not measured yet");
    expect(within(panel).getByTestId("storage-use-totals")).toHaveTextContent("180 GB");
    expect(within(panel).getByTestId("storage-use-asof")).toHaveTextContent(/^As of /);
    expect(within(panel).getByTestId("storage-use-retention")).toHaveTextContent("Removed by retention");
    expect(within(panel).queryByRole("button")).toBeNull(); // nothing here deletes anything
  });
  it("before the first refresh: a sentence, and the grace period of the retention passes", async () => {
    system(STORAGE_USAGE_PENDING);
    renderApp("/system");
    const panel = await screen.findByTestId("storage-use");
    expect(within(panel).getByTestId("storage-use-pending")).toHaveTextContent("worked out in the background");
    expect(within(panel).getByTestId("storage-use-retention")).toHaveTextContent("Nothing is removed yet");
  });
});

describe("Monitors: the retention setting covers all of the history", () => {
  it("the list says what each camera keeps, with the growth when it keeps everything", async () => {
    system(STORAGE_WITH_USAGE);
    renderApp("/monitors");
    const rows = await screen.findAllByTestId("monitor-row");
    const texts = rows.map((r) => within(r).getByTestId("monitor-retention").textContent);
    expect(texts).toContain("Keeps history 30 days");
    expect(texts).toContain("Keeps everything (about 410 MB a day)");
    expect(texts.join(" ")).not.toMatch(/decisions/);
  });
  it("the form's field has an honest label and a calm note when it is empty", async () => {
    const user = userEvent.setup();
    system(STORAGE_WITH_USAGE);
    renderApp("/monitors");
    const rows = await screen.findAllByTestId("monitor-row");
    const gate = rows.find((r) => within(r).queryByText("Gate"));
    if (!gate) throw new Error("no Gate row");
    await user.click(within(gate).getByRole("button", { name: /edit/i }));
    const form = await screen.findByTestId("monitor-form");
    const field = within(form).getByLabelText("Keep history for (days)");
    expect(field).toHaveValue("");
    expect(within(form).getByTestId("retention-note")).toHaveTextContent("Keeping everything: about 410 MB a day at the current rate.");
    await user.type(field, "14");
    expect(within(form).getByTestId("retention-note")).toHaveTextContent("History older than 14 days is removed");
    await user.clear(field);
    await user.type(field, "x");
    expect(within(form).queryByTestId("retention-note")).toBeNull();
  });
});
