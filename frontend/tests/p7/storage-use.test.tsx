import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import {
  growthText,
  holdNote,
  removalNotice,
  retentionCell,
  shortens,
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

describe("the confirmation and the cooling-off in words", () => {
  it("only a smaller value, or a number where it kept everything, removes history", () => {
    expect(shortens(30, 2)).toBe(true);
    expect(shortens(null, 7)).toBe(true);
    expect(shortens(7, 30)).toBe(false);
    expect(shortens(7, null)).toBe(false);
    expect(shortens(7, 7)).toBe(false);
  });
  it("names the date, what goes, what stays and when it starts", () => {
    const n = removalNotice(1, new Date("2026-12-10T12:00:00Z"), 24, 30);
    expect(n.title).toBe("Remove older history?");
    expect(n.lines[0]).toMatch(/^This stream's history from before .+ will be removed: readings, events with their pictures, boxes and heatmaps, frames and scene notes\. Each question's latest change is kept; unacknowledged alerts are kept 30 more days, then removed too\.$/);
    expect(removalNotice(1, new Date(), 24, 45).lines[0]).toMatch(/unacknowledged alerts are kept 45 more days, then removed too\.$/);
    expect(removalNotice(1, new Date(), 24, 0).lines[0]).toMatch(/Each question's latest change is kept; unacknowledged alerts go with the rest\.$/);
    expect(n.lines[1]).toMatch(/^This cannot be undone\. Removal starts .+; change the setting back before then to keep it\. After that, history older than 1 day keeps being removed as it ages\.$/);
    expect(removalNotice(3, new Date(), 0).lines[1]).toMatch(/Removal starts within minutes\./);
    expect(n.confirm).toBe("Remove older history");
  });
  it("the cooling-off next to the setting and in the panel", () => {
    const now = new Date("2026-12-10T12:00:00Z");
    expect(holdNote("2026-12-11T12:00:00Z", now)).toMatch(/^Removal starts .+; change the setting back before then to keep it\.$/);
    expect(holdNote("2026-12-09T12:00:00Z", now)).toBeNull();
    expect(holdNote(null, now)).toBeNull();
    expect(retentionCell(2, "2026-12-11T12:00:00Z", now)).toMatch(/^2 days \(removal starts .+\)$/);
    expect(retentionCell(2, null, now)).toBe("2 days");
  });
  it("the dry-run setting has no end; a clock jump pauses removal", () => {
    expect(retentionPassLine({ ...RETENTION_GRACE, dry_run_setting: true })).toMatch(/^Retention only reports for now: it would remove/);
    expect(retentionPassLine({ ...RETENTION_PASSES, paused_until: "2026-12-11T12:00:00Z" })).toMatch(/^Retention is paused until .+: the clock jumped forward/);
  });
  it("a stream whose retention failed in the last pass is said in every mode", () => {
    const failed = { failures: 2, last_failure: "stream s-yard: OperationalError", last_failure_at: "2026-12-10T07:55:00Z" };
    const sentence = /Retention failed 2 times in the last pass \(the rest of the pass went on\): stream s-yard: OperationalError \(.+\)\. The log says more\.$/;
    expect(retentionPassLine({ ...RETENTION_PASSES, ...failed })).toMatch(/^Removed by retention since the app started: .+\. Retention failed/);
    expect(retentionPassLine({ ...RETENTION_PASSES, ...failed })).toMatch(sentence);
    expect(retentionPassLine({ ...RETENTION_GRACE, ...failed })).toMatch(/^Retention only reports for now until .+\. Nothing is removed yet\. Retention failed/);
    expect(retentionPassLine({ ...RETENTION_GRACE, ...failed })).toMatch(sentence);
    expect(retentionPassLine({ ...RETENTION_PASSES, ...failed, paused_until: "2026-12-11T12:00:00Z" })).toMatch(sentence);
    expect(retentionPassLine({ ...RETENTION_PASSES, ...failed, failures: 1 })).toMatch(/Retention failed once in the last pass/);
    // a clean pass since: the count is 0, nothing is said
    expect(retentionPassLine({ ...RETENTION_PASSES, ...failed, failures: 0 })).not.toMatch(/failed/);
  });
  it("a failed plan is its own sentence, never 'one stream failed', in every mode", () => {
    const plan = { plan_failure: "RuntimeError: the newest-data lookup timed out", last_failure: "the plan: RuntimeError: the newest-data lookup timed out", last_failure_at: "2026-12-10T07:55:00Z" };
    const sentence = "Retention did not run on the last pass: RuntimeError: the newest-data lookup timed out; nothing was removed by retention. The log says more.";
    for (const mode of [
      RETENTION_PASSES,
      RETENTION_GRACE,
      { ...RETENTION_GRACE, dry_run_setting: true },
      { ...RETENTION_PASSES, paused_until: "2026-12-11T12:00:00Z" },
    ]) {
      const line = retentionPassLine({ ...mode, ...plan }) ?? "";
      expect(line.startsWith(sentence)).toBe(true);
      expect(line).not.toMatch(/stream|the others went on|Retention failed/);
    }
    expect(retentionPassLine({ ...RETENTION_PASSES, ...plan, plan_failure: null })).not.toMatch(/did not run/);
  });
  it("the first day of the time limit on unacknowledged alerts: kept until then, with the count", () => {
    const grace = { unacked_extra_days: 30, unacked_grace_until: "2099-12-11T06:00:00Z", unacked_would_remove: 4 };
    const line = retentionPassLine({ ...RETENTION_PASSES, ...grace }) ?? "";
    expect(line).toMatch(/Unacknowledged alerts older than their stream's setting plus 30 days are new to removal: they are kept until .+: 4 would be removed now\. Acknowledging one does not keep it; a longer setting does\./);
    expect(retentionPassLine({ ...RETENTION_PASSES, ...grace, unacked_would_remove: 0 })).not.toMatch(/would be removed now/);
    expect(retentionPassLine({ ...RETENTION_PASSES, ...grace, unacked_grace_until: "2020-01-01T00:00:00Z" })).not.toMatch(/Unacknowledged/);
    expect(retentionPassLine({ ...RETENTION_PASSES, ...grace, unacked_grace_until: null })).not.toMatch(/Unacknowledged/);
  });
  it("a failed hourly frame pass is said, and gone after a clean one", () => {
    const age = { passes: 3, runs: 0, frames_deleted: 0, bytes_freed: 0, last_at: null, last_failure: "RuntimeError: boom", last_failure_at: "2026-12-10T07:00:00Z" };
    expect(retentionPassLine(RETENTION_PASSES, age)).toMatch(/\. The hourly frame pass failed \(.+\): RuntimeError: boom\. The log says more\.$/);
    expect(retentionPassLine(RETENTION_PASSES, { ...age, last_failure: null, last_failure_at: null })).not.toMatch(/hourly/);
    expect(retentionPassLine(null, age)).toMatch(/^The hourly frame pass failed/);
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

  async function editRow(name: string) {
    const user = userEvent.setup();
    const rows = await screen.findAllByTestId("monitor-row");
    const row = rows.find((r) => within(r).queryByText(name));
    if (!row) throw new Error(`no ${name} row`);
    await user.click(within(row).getByRole("button", { name: /edit/i }));
    return { user, form: await screen.findByTestId("monitor-form") };
  }

  it("a number where it kept everything needs the second step before it is sent", async () => {
    const sent: unknown[] = [];
    system(STORAGE_WITH_USAGE, (m, url, b) => {
      if (m === "PATCH" && url.endsWith("/monitor")) sent.push(b);
      return undefined;
    });
    renderApp("/monitors");
    const { user, form } = await editRow("Gate");
    await user.type(within(form).getByLabelText("Keep history for (days)"), "14");
    await user.click(within(form).getByRole("button", { name: /^Save/ }));
    const confirm = await within(form).findByRole("alertdialog", { name: "Remove older history?" });
    expect(confirm).toHaveTextContent(/history from before .* will be removed: readings, events with their pictures, boxes and heatmaps, frames and scene notes\. Each question's latest change is kept; unacknowledged alerts are kept 30 more days, then removed too\./);
    expect(confirm).toHaveTextContent(/This cannot be undone\. Removal starts .*; change the setting back before then to keep it\./);
    expect(sent).toEqual([]);
    await user.click(within(confirm).getByRole("button", { name: "Remove older history" }));
    await waitFor(() => {
      expect(sent).toHaveLength(1);
    });
    expect(sent[0]).toMatchObject({ retention_days: 14 });
  });

  it("a save for another reason does not send the retention again (a stale form cannot undo a change)", async () => {
    const sent: Record<string, unknown>[] = [];
    system(STORAGE_WITH_USAGE, (m, url, b) => {
      if (m === "PATCH" && url.endsWith("/monitor")) sent.push(b as Record<string, unknown>);
      return undefined;
    });
    renderApp("/monitors");
    const { user, form } = await editRow("Yard camera");
    await user.click(within(form).getByLabelText(/Monitor on/));
    await user.click(within(form).getByRole("button", { name: /^Save/ }));
    await waitFor(() => {
      expect(sent).toHaveLength(1);
    });
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(sent[0]).not.toHaveProperty("retention_days");
  });
});
