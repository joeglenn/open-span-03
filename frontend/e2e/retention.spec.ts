import type { Page } from "@playwright/test";

import { expect, expectNoSeriousA11yIssues, signIn, test } from "./fixtures";
import { addAsks, TRUTH_CLIP, uploadAndWatch } from "./media";
import { dir } from "./shots";

/*
 * Retention and disk use on the REAL backend (docs/operations.md, "Retention"): the history setting
 * on the Watch view's stream settings (saved on the stream, read back from the API, refused out of
 * range), the "keeping everything" note in the camera form, and the System page's disk use per
 * stream once the background figures have been worked out. Desktop and phone (390 px: no sideways
 * scroll). Screenshots (OPENSPAN03_REVIEW_DIR): `real-retention-*`.
 */
test.describe.configure({ mode: "serial" });

const PREFIX = "E2E retention ";
const RTSP = process.env.E2E_RTSP; // the test RTSP server of ./x e2e (the camera is never started here)
let streamId = "";

async function api<T>(page: Page, path: string, init?: { method?: string; data?: unknown }): Promise<T> {
  const response = await page.request.fetch(`/api/v1${path}`, {
    method: init?.method ?? "GET",
    ...(init?.data !== undefined ? { data: init.data } : {}),
  });
  expect(response.ok(), `${init?.method ?? "GET"} ${path}: ${String(response.status())} ${await response.text()}`).toBe(true);
  return (await response.json()) as T;
}

type Usage = { stream_id: string; name: string; retention_days: number | null; frames_bytes: number; database_bytes: number };
type Storage = { usage: { as_of: string; streams: Usage[] } | null; retention: { dry_run: boolean } | null };

/** Axe runs in Chromium: in Firefox it has crashed busy pages (e2e/mobile.spec.ts); Firefox checks the flows and the layout. */
async function a11y(page: Page) {
  if (page.context().browser()?.browserType().name() === "firefox") return;
  await expectNoSeriousA11yIssues(page);
}

async function noSideways(page: Page, what: string) {
  await page.waitForFunction(() => document.getAnimations().length === 0);
  const widths = await page.evaluate(() => ({ scroll: document.documentElement.scrollWidth, client: document.documentElement.clientWidth }));
  expect(widths.scroll, `${what} is wider than the screen`).toBeLessThanOrEqual(widths.client);
}

async function shot(page: Page, name: string, locator?: string) {
  if (!dir) return;
  await page.waitForTimeout(300);
  if (locator) {
    await page.getByTestId(locator).screenshot({ path: `${dir}/${name}.png`, animations: "disabled" });
    return;
  }
  await page.screenshot({ path: `${dir}/${name}.png`, fullPage: true, animations: "disabled" });
}

test.afterAll(async ({ browser }) => {
  const page = await browser.newPage();
  try {
    await signIn(page);
    const list = (await (await page.request.get("/api/v1/streams")).json()) as { id: string; name: string }[];
    for (const s of list) {
      if (!s.name.startsWith(PREFIX)) continue;
      await page.request.post(`/api/v1/streams/${encodeURIComponent(s.id)}/stop`);
      await page.request.delete(`/api/v1/streams/${encodeURIComponent(s.id)}`);
    }
  } finally {
    await page.close();
  }
});

test("the Watch view's history setting: keeping everything is a note, not a marker; a number is saved on the stream", async ({ page }) => {
  test.skip(!TRUTH_CLIP, "needs the real API of ./x e2e or ./x e2e-stack");
  test.setTimeout(180_000);
  await signIn(page);
  streamId = await uploadAndWatch(page, TRUTH_CLIP ?? "", `${PREFIX}clip`);
  const setting = page.getByTestId("retention-setting");
  const field = setting.getByLabel("Keep history for (days)");
  await expect(field).toHaveValue("");
  // no figures yet for this stream: a plain sentence, without a number
  await expect(setting.getByTestId("retention-note")).toHaveText("Keeping everything: the stored history grows for as long as the stream runs.");
  // a choice, not a problem: the Asks heading row shows no settings marker for it
  await expect(page.getByTestId("settings-marker")).toHaveCount(0);
  await a11y(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await setting.scrollIntoViewIfNeeded();
  await shot(page, "real-retention-watch-keeps-everything-1440", "stream-settings");

  // out of range: refused in the page before anything is sent, focus stays on the field
  await field.fill("0");
  await field.press("Enter");
  await expect(setting.getByText(/Whole days from 1 to 36500/)).toBeVisible();
  await expect(field).toBeFocused();
  // and by the server, with its code
  const bad = await page.request.patch(`/api/v1/streams/${encodeURIComponent(streamId)}`, { data: { retention_days: 0 } });
  expect(bad.status()).toBe(422);
  expect(await bad.json()).toMatchObject({ code: "request.invalid" });

  await field.fill("7");
  await setting.getByRole("button", { name: "Save" }).click();
  // from keeping everything to 7 days removes history: a second, explicit step names it first
  const confirm = setting.getByRole("alertdialog", { name: "Remove older history?" });
  await expect(confirm).toBeVisible();
  await expect(confirm).toBeFocused();
  await expect(confirm).toContainText("will be removed: readings, events with their pictures, boxes and heatmaps, frames and scene notes. Each question's latest change is kept; unacknowledged alerts are kept 30 more days, then removed too.");
  await expect(confirm).toContainText(/This cannot be undone\. Removal starts .+; change the setting back before then to keep it\./);
  expect((await api<{ retention_days: number | null }>(page, `/streams/${encodeURIComponent(streamId)}`)).retention_days).toBeNull();
  await shot(page, "real-retention-confirm-1440", "stream-settings");
  await confirm.getByRole("button", { name: "Remove older history" }).click();
  await expect(setting.getByRole("status").filter({ hasText: "Saved." })).toBeVisible();
  // the server's cooling-off: shown next to the setting, and on the stream
  const held = await api<{ retention_days: number | null; retention_hold_until: string | null }>(page, `/streams/${encodeURIComponent(streamId)}`);
  expect(held.retention_hold_until).not.toBeNull();
  await expect.poll(async () => (await api<{ retention_days: number | null }>(page, `/streams/${encodeURIComponent(streamId)}`)).retention_days).toBe(7);
  await expect(setting.getByTestId("retention-note")).toContainText("History older than 7 days is removed");
  await page.reload();
  await expect(page.getByTestId("retention-setting").getByLabel("Keep history for (days)")).toHaveValue("7");
  await expect(page.getByTestId("retention-hold")).toHaveText(/^Removal starts .+; change the setting back before then to keep it\.$/);
  await shot(page, "real-retention-watch-7-days-1440", "stream-settings");

  // back to keeping everything (empty)
  const again = page.getByTestId("retention-setting");
  await again.getByLabel("Keep history for (days)").fill("");
  await again.getByRole("button", { name: "Save" }).click(); // clearing removes nothing: no second step
  await expect(again.getByRole("alertdialog")).toHaveCount(0);
  await expect.poll(async () => (await api<{ retention_days: number | null }>(page, `/streams/${encodeURIComponent(streamId)}`)).retention_days).toBeNull();
  expect((await api<{ retention_hold_until: string | null }>(page, `/streams/${encodeURIComponent(streamId)}`)).retention_hold_until).toBeNull(); // cancelled
});

test("the System page lists the streams by disk use once the figures are worked out", async ({ page }) => {
  test.skip(!TRUTH_CLIP || !streamId, "needs the real API of ./x e2e and the stream of the first test");
  test.setTimeout(180_000);
  await signIn(page);
  // The figures are worked out in the background (a minute after the start, then every
  // OPENSPAN03_STORAGE_USAGE_INTERVAL_S: 15 s on the ./x e2e stack, 30 minutes by default). A stream
  // is in them from the first refresh after it was created, so wait for a refresh newer than the
  // stream of the first test, whenever the stack started: the first refresh can come before any
  // test has made a stream (seen in CI: figures of 14:33:13 with no stream, the first upload at
  // 14:33:15, and the next refresh 30 minutes later). Rows of a run younger than a minute are counted
  // at a later refresh, so on a stack whose only streams are new the first figures can be 0: wait for
  // a refresh that has counted something too (asserted again below).
  const created = Date.parse((await api<{ created_at: string }>(page, `/streams/${encodeURIComponent(streamId)}`)).created_at);
  await expect
    .poll(
      async () => {
        const usage = (await api<{ storage: Storage }>(page, "/system/status")).storage.usage;
        const top = usage?.streams[0];
        return (
          usage !== null &&
          Date.parse(usage.as_of) > created &&
          usage.streams.some((s) => s.stream_id === streamId) &&
          top !== undefined &&
          top.frames_bytes + top.database_bytes > 0
        );
      },
      { timeout: 150_000, intervals: [2000, 5000] },
    )
    .toBe(true);
  const storage = (await api<{ storage: Storage }>(page, "/system/status")).storage;
  const first = storage.usage?.streams[0];
  console.log(`retention e2e: figures ${JSON.stringify({ as_of: storage.usage?.as_of, first })}`);
  if (!first) throw new Error("no stream in the figures");
  expect(first.frames_bytes + first.database_bytes).toBeGreaterThan(0);

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/system");
  const panel = page.getByTestId("storage-use");
  await expect(panel.getByRole("heading", { name: "Disk use per stream" })).toBeVisible();
  const rows = panel.getByTestId("storage-use-row");
  await expect(rows).toHaveCount(storage.usage?.streams.length ?? 0);
  const row = panel.locator(`[data-testid="storage-use-row"][data-stream-id="${first.stream_id}"]`);
  await expect(row).toContainText(first.name);
  await expect(row.getByTestId("storage-use-keeps")).toHaveText(first.retention_days === null ? "everything" : `${String(first.retention_days)} day${first.retention_days === 1 ? "" : "s"}`);
  await expect(panel.getByTestId("storage-use-asof")).toContainText("As of");
  await expect(panel.getByRole("button")).toHaveCount(0); // nothing here deletes anything
  await a11y(page);
  await shot(page, "real-retention-storage-panel-1440", "storage-use");

  await page.setViewportSize({ width: 390, height: 844 });
  await page.reload();
  await expect(page.getByTestId("storage-use")).toBeVisible();
  await noSideways(page, "the System page with disk use per stream");
  await a11y(page);
  await shot(page, "real-retention-storage-panel-390", "storage-use");
});

test("phone: the setting on the Watch view and the camera form's note, without sideways scroll", async ({ page }) => {
  test.skip(!TRUTH_CLIP || !streamId, "needs the stream of the first test");
  test.setTimeout(120_000);
  await signIn(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`/live/${encodeURIComponent(streamId)}`);
  const setting = page.getByTestId("retention-setting");
  await setting.scrollIntoViewIfNeeded();
  await expect(setting.getByLabel("Keep history for (days)")).toBeVisible();
  await noSideways(page, "the Watch view with the history setting");
  await shot(page, "real-retention-watch-390", "stream-settings");

  // keyboard: Enter in the field asks the second step, Tab reaches its button, Enter confirms
  await setting.getByLabel("Keep history for (days)").focus();
  await page.keyboard.type("30");
  await page.keyboard.press("Enter");
  const confirm = setting.getByRole("alertdialog", { name: "Remove older history?" });
  await expect(confirm).toBeFocused();
  await noSideways(page, "the second step on a phone");
  await shot(page, "real-retention-confirm-390", "stream-settings");
  await page.keyboard.press("Tab");
  await expect(confirm.getByRole("button", { name: "Remove older history" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(setting.getByRole("status").filter({ hasText: "Saved." })).toBeVisible();
  await expect.poll(async () => (await api<{ retention_days: number | null }>(page, `/streams/${encodeURIComponent(streamId)}`)).retention_days).toBe(30);
});

for (const [width, label] of [[1440, "desktop"], [390, "phone"]] as const) {
  test(`the camera form (${label}): an honest label, the "keeping everything" note, and a number saved`, async ({ page }) => {
    test.skip(!RTSP, "needs the real API and the test RTSP server of ./x e2e");
    test.setTimeout(120_000);
    await signIn(page);
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 });
    const name = `${PREFIX}camera ${label}`;
    const created = await api<{ id: string }>(page, "/streams", {
      method: "POST",
      data: { name, kind: "rtsp", uri: `rtsp://${RTSP ?? ""}/cam` },
    });
    await page.goto("/monitors");
    const row = page.getByTestId("monitor-row").filter({ has: page.getByRole("heading", { name }) });
    await expect(row.getByTestId("monitor-retention")).toHaveText("Keeps everything");
    await row.getByRole("button", { name: /edit/i }).click();
    const form = page.getByTestId("monitor-form");
    const field = form.getByRole("textbox", { name: "Keep history for (days)" });
    await expect(field).toHaveValue("");
    await expect(form.getByTestId("retention-note")).toContainText("Keeping everything");
    await a11y(page);
    if (width < 600) await noSideways(page, "the camera form");
    await field.scrollIntoViewIfNeeded();
    await shot(page, `real-retention-monitor-form-${String(width)}`, "monitor-form");
    await field.fill("14");
    await expect(form.getByTestId("retention-note")).toContainText("History older than 14 days is removed");
    await form.getByRole("button", { name: /^Save/ }).click();
    const confirm = form.getByRole("alertdialog", { name: "Remove older history?" });
    await expect(confirm).toBeVisible();
    await expect(confirm).toContainText("Each question's latest change is kept; unacknowledged alerts are kept 30 more days, then removed too.");
    await a11y(page);
    if (width < 600) await noSideways(page, "the second step in the camera form");
    await shot(page, `real-retention-monitor-confirm-${String(width)}`, "monitor-form");
    await confirm.getByRole("button", { name: "Remove older history" }).click();
    await expect(form).toBeHidden();
    await expect(row.getByTestId("monitor-retention")).toHaveText("Keeps history 14 days");
    expect((await api<{ retention_days: number | null }>(page, `/streams/${encodeURIComponent(created.id)}`)).retention_days).toBe(14);
  });
}

/*
 * An earlier run of a trimmed stream (the first review's B1), on the real backend: two real runs of an
 * uploaded file. Retention cannot age real data by days inside a test, so the two marks are put on
 * the real answers of GET /runs/{earlier} and GET /streams/{id}/status (the current run): the view
 * must take the earlier run's own mark, never the current run's.
 */
test("an earlier run takes its own retention mark, not the current run's", async ({ page }) => {
  test.skip(!TRUTH_CLIP, "needs E2E_TRUTH_CLIP");
  test.setTimeout(300_000);
  await signIn(page);
  const id = await uploadAndWatch(page, TRUTH_CLIP ?? "", `${PREFIX}earlier run`);
  // a file stream's run ends at the end of the clip
  const ended = async (n: number) => {
    await expect
      .poll(
        async () => (await api<{ ended_at: string | null }[]>(page, `/streams/${encodeURIComponent(id)}/runs`)).filter((r) => r.ended_at !== null).length,
        { timeout: 120_000, intervals: [1000] },
      )
      .toBeGreaterThanOrEqual(n);
  };
  const run = async () => {
    await page.request.post(`/api/v1/streams/${encodeURIComponent(id)}/stop`);
    expect((await page.request.post(`/api/v1/streams/${encodeURIComponent(id)}/start`)).status()).toBe(200);
  };
  await addAsks(page, id, ["Is there a person in the frame?"]);
  await run();
  await ended(1);
  await run();
  await ended(2);
  const runs = await api<{ id: string; started_at: string }[]>(page, `/streams/${encodeURIComponent(id)}/runs`);
  expect(runs.length).toBeGreaterThanOrEqual(2);
  const sorted = [...runs].sort((a, b) => a.started_at.localeCompare(b.started_at));
  const earlier = sorted[0];
  const current = sorted.at(-1);
  if (!earlier || !current) throw new Error("no runs");
  // the current run: trimmed far in (past the end of the earlier run); the earlier run: its own mark
  await page.route(`**/api/v1/streams/${encodeURIComponent(id)}/status`, async (route) => {
    const response = await route.fetch();
    const body = (await response.json()) as Record<string, unknown>;
    await route.fulfill({ response, json: { ...body, kept_from_ms: 500_000_000, kept_from: "2026-12-03T08:00:00Z" } });
  });
  const marks: Record<string, { kept_from_ms: number | null; kept_from: string | null }> = {
    [earlier.id]: { kept_from_ms: 1_000, kept_from: "2026-11-21T08:00:00Z" },
  };
  await page.route(`**/api/v1/runs/${encodeURIComponent(earlier.id)}`, async (route) => {
    const response = await route.fetch();
    const body = (await response.json()) as Record<string, unknown>;
    await route.fulfill({ response, json: { ...body, ...marks[earlier.id] } });
  });
  await page.goto(`/live/${encodeURIComponent(id)}?run=${encodeURIComponent(earlier.id)}&t=2000`);
  await expect(page.getByTestId("historic-note")).toBeVisible({ timeout: 30_000 });
  const note = page.getByTestId("trimmed-note");
  await expect(note).toContainText("History before");
  await expect(note).toContainText("Nov 21");
  await expect(note).not.toContainText("Dec 3");
  // the earlier run is playable where it was opened (not clamped past its end by the current mark)
  await expect(page.getByTestId("timecode")).toContainText("0:02");
  // without a mark of its own: no note at all, whatever the current run's mark
  marks[earlier.id] = { kept_from_ms: null, kept_from: null };
  await page.reload();
  await expect(page.getByTestId("historic-note")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId("trimmed-note")).toHaveCount(0);
  await a11y(page);
});
