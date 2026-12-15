import type { Page, Route } from "@playwright/test";

import { expect, expectNoSeriousA11yIssues, signIn, test } from "./fixtures";
import { MOCK, TRUTH_CLIP, waitForAnalysis } from "./media";
import { dir, shotAll } from "./shots";

/*
 * Phase 7 on the real backend (./x e2e):
 * - the Demo clips section of the Templates page on the five demo clips, mounted read-only from a directory
 *   (E2E_DEMO_CLIPS=1, see `e2e_demos` in ./x): nothing is fetched from the internet; the
 *   security and wildlife templates run end to end on their real clips to the Watch view;
 * - the Overview's counters against the API's own sums;
 * - the decision trace table on a real run;
 * - states the stack cannot produce, driven by a response the test fakes (`page.route`,
 *   named so in each test) or by the mock Watch API (mock build only).
 * Answers come from the truth server (computed from pixels, not a model): they prove the
 * path, not accuracy. Screenshots are named real-* (real backend and clips) or mock-*.
 */
const DEMOS = process.env.E2E_DEMO_CLIPS === "1";
const NEEDS_DEMOS = "needs the demo clips mounted by ./x e2e (OPENSPAN03_BENCH_DIR/demos or OPENSPAN03_E2E_DEMOS_DIR)";

test.describe.configure({ mode: "serial" });

type ApiTemplate = {
  id: string;
  name: string;
  clip_available: boolean;
  asks: { question: string; expect: { note: string; cell: string | null; measured: boolean } }[];
  clip: { origin: string; generate: string | null; sources: { license: string; license_url: string; license_quote: string; author: string; changes: string; page_url: string }[] } | null;
};

async function apiTemplates(page: Page): Promise<ApiTemplate[]> {
  const response = await page.request.get("/api/v1/templates");
  expect(response.status()).toBe(200);
  return (await response.json()) as ApiTemplate[];
}

function card(page: Page, id: string) {
  return page.locator(`[data-testid="demo-clip-card"][data-template="${id}"]`);
}

/** The Templates page, the Demo clips section opened (it is closed to begin with). */
async function openGallery(page: Page) {
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Templates" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Templates" })).toBeVisible();
  await openDemoClips(page);
}

async function openDemoClips(page: Page) {
  const toggle = page.getByTestId("demo-clips").getByRole("button", { name: "Show the demo clips" });
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await toggle.click();
  await expect(page.getByTestId("demo-clip-card").first()).toBeVisible();
}

async function streamIdOf(page: Page): Promise<{ stream: string; run: string }> {
  await page.waitForURL(/\/live\/[^/?]+\?run=[^&]+$/, { timeout: 30_000 });
  const url = new URL(page.url());
  return { stream: decodeURIComponent(url.pathname.split("/").pop() ?? ""), run: url.searchParams.get("run") ?? "" };
}

/** Watch view with answers arriving: every ask has decisions on its ribbon track, and the cards show an answer. */
async function expectAnswersArriving(page: Page, minDecisions: number) {
  await expect(page.getByRole("heading", { level: 1, name: "Live" })).toBeVisible();
  const tracks = page.getByTestId(/^ribbon-track-/);
  await expect(tracks.first()).toBeVisible({ timeout: 30_000 });
  const count = await tracks.count();
  expect(count).toBeGreaterThan(1);
  for (let i = 0; i < count; i++) {
    await expect
      .poll(async () => Number(await tracks.nth(i).getAttribute("data-decisions")), { timeout: 60_000 })
      .toBeGreaterThanOrEqual(minDecisions);
  }
  // At least one ask card shows an answer chip (a word, not "Waiting").
  await expect(page.locator("[data-answer]").first()).toBeVisible({ timeout: 30_000 });
}

test("the demo clips on the mounted real clips: five clips, nothing fetched, licences shown", async ({ page }) => {
  test.skip(!DEMOS, NEEDS_DEMOS);
  const outside: string[] = [];
  const posts: string[] = [];
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (!["localhost", "127.0.0.1", new URL(process.env.E2E_BASE_URL ?? "http://localhost:4173").hostname].includes(url.hostname)) outside.push(request.url());
    if (request.method() === "POST" && url.pathname.endsWith("/fetch")) posts.push(request.url());
  });
  await signIn(page);
  await openGallery(page);
  const templates = await apiTemplates(page);
  expect(templates.length).toBe(5);
  await expect(page.getByTestId("demo-clip-card")).toHaveCount(templates.length);
  for (const t of templates) {
    const c = card(page, t.id);
    await expect(c.getByRole("heading", { name: t.name })).toBeVisible();
    // The clips are mounted: every card is ready, and offers Run, never a download.
    await expect(c).toHaveAttribute("data-clip", "ready");
    await expect(c.getByRole("button", { name: /Get clip/ })).toHaveCount(0);
    await expect(c.getByRole("button", { name: /Run/ })).toBeEnabled();
  }
  // The accuracy note is the API's text, unchanged.
  const wildlife = templates.find((t) => t.id === "wildlife");
  const firstExpect = wildlife?.asks[0]?.expect;
  expect(firstExpect?.measured).toBe(true);
  await card(page, "wildlife").getByTestId("expect").locator("summary").click();
  await expect(card(page, "wildlife").getByTestId("expect")).toContainText(firstExpect?.note ?? "never");
  // Attributions: licence line, author, changes and links from clip.sources.
  const security = templates.find((t) => t.id === "security")?.clip?.sources[0];
  const panel = card(page, "security").getByTestId("clip-sources");
  await panel.locator("summary").click();
  await expect(panel).toContainText(security?.license_quote ?? "never");
  await expect(panel).toContainText(security?.author ?? "never");
  await expect(panel).toContainText(security?.changes ?? "never");
  await expect(panel.getByRole("link", { name: new RegExp(security?.license ?? "never") })).toHaveAttribute("href", security?.license_url ?? "never");
  // The recorded (screen) clip is there too, so it needs no record command.
  await expect(card(page, "screen").getByTestId("generate-command")).toHaveCount(0);
  await expectNoSeriousA11yIssues(page);
  await page.getByTestId("demo-clip-card").first().scrollIntoViewIfNeeded();
  await shotAll(page, "real-templates-gallery", true);
  expect(outside, "requests that left the app").toEqual([]);
  expect(posts, "clip downloads started").toEqual([]);
});

test("security template, batch: Run opens the Watch view on its run and answers arrive on the real clip", async ({ page }) => {
  test.skip(!DEMOS || !TRUTH_CLIP, NEEDS_DEMOS);
  test.setTimeout(300_000);
  await signIn(page);
  await openGallery(page);
  const c = card(page, "security");
  await expect(c.getByRole("radio", { name: "Batch" })).toBeChecked();
  await c.getByRole("button", { name: /Run/ }).click();
  const { stream, run } = await streamIdOf(page);
  // The status of the stream names that very run.
  const status = (await (await page.request.get(`/api/v1/streams/${encodeURIComponent(stream)}/status`)).json()) as { run_id: string; mode: string };
  expect(status.run_id).toBe(run);
  expect(status.mode).toBe("batch");
  await expectAnswersArriving(page, 5);
  const named = (await (await page.request.get(`/api/v1/streams/${encodeURIComponent(stream)}`)).json()) as { name: string; kind: string };
  expect(named).toMatchObject({ name: "Entrance camera (demo)", kind: "file" });
  await waitForAnalysis(page, stream, 20_000);
  await page.waitForTimeout(1_500);
  await shotAll(page, "real-template-run-security");
  await expectNoSeriousA11yIssues(page);
});

test("wildlife template, live: runs in real time; Run again opens the running one; a new copy is a new stream", async ({ page }) => {
  test.skip(!DEMOS || !TRUTH_CLIP, NEEDS_DEMOS);
  test.setTimeout(300_000);
  await signIn(page);
  await openGallery(page);
  const c = card(page, "wildlife");
  await c.getByText("Live", { exact: true }).click();
  await expect(c.getByRole("radio", { name: "Live" })).toBeChecked();
  await c.getByRole("button", { name: /Run/ }).click();
  const first = await streamIdOf(page);
  const status = (await (await page.request.get(`/api/v1/streams/${encodeURIComponent(first.stream)}/status`)).json()) as { mode: string };
  expect(status.mode).toBe("live");
  await expectAnswersArriving(page, 3);
  await shotAll(page, "real-template-run-wildlife");

  // Still running (a 40 s clip in real time): Run again opens that run, no new one.
  await openGallery(page);
  await card(page, "wildlife").getByRole("button", { name: /Run/ }).click();
  const again = await streamIdOf(page);
  expect(again).toEqual(first);
  const runs = (await (await page.request.get(`/api/v1/streams/${encodeURIComponent(first.stream)}/runs`)).json()) as unknown[];
  expect(runs).toHaveLength(1);

  // A new copy is a new stream with the template's own asks.
  await openGallery(page);
  const wild = card(page, "wildlife");
  await wild.getByRole("checkbox", { name: /new copy/ }).check();
  await wild.getByText("Batch", { exact: true }).click();
  await wild.getByRole("button", { name: /Run/ }).click();
  const copy = await streamIdOf(page);
  expect(copy.stream).not.toBe(first.stream);
  const list = (await (await page.request.get("/api/v1/streams")).json()) as { id: string; name: string }[];
  expect(list.find((s) => s.id === copy.stream)?.name).toMatch(/^Wildlife camera trap \(demo 2\)/);
  await expectAnswersArriving(page, 3);
});

test("the decision trace shows the covered mass and the readout route of real readings", async ({ page }) => {
  test.skip(!DEMOS || !TRUTH_CLIP, NEEDS_DEMOS);
  test.setTimeout(120_000);
  await signIn(page);
  // The wildlife photos change every 1.5 s, so its newest readings are real model calls
  // (a still scene gives carried beats, which have no route).
  const streams = (await (await page.request.get("/api/v1/streams")).json()) as { id: string; name: string }[];
  const stream = streams.find((s) => s.name === "Wildlife camera trap (demo)");
  expect(stream, "the wildlife template's stream").toBeTruthy();
  const id = encodeURIComponent(stream?.id ?? "");
  await waitForAnalysis(page, stream?.id ?? "", Number.MAX_SAFE_INTEGER, 90_000);
  await page.goto(`/live/${id}`);
  const first = page.getByRole("article").first();
  await first.waitFor();
  const askId = await page.evaluate(async (sid) => {
    const asks = (await (await fetch(`/api/v1/streams/${sid}/asks`)).json()) as { id: string; question: string }[];
    return asks[0]?.id ?? "";
  }, id);
  const question = (await first.getAttribute("aria-label")) ?? "";
  await first.getByRole("button", { name: `More for “${question}”` }).click();
  await page.getByRole("menuitem", { name: /Edit in Advanced/ }).click();
  const trace = page.getByTestId("decision-trace");
  await expect(trace).toBeVisible();
  expect(await trace.getByRole("columnheader").allTextContents()).toEqual(expect.arrayContaining(["Covered", "Route"]));
  const rows = trace.getByRole("row");
  await expect.poll(async () => rows.count(), { timeout: 30_000 }).toBeGreaterThan(1);
  // What the API serves for the same window.
  const status = (await (await page.request.get(`/api/v1/streams/${id}/status`)).json()) as { run_id: string; head_ms: number };
  const api = (await (
    await page.request.get(`/api/v1/runs/${status.run_id}/decisions/rows?ask_id=${askId}&from_ms=${String(Math.max(0, status.head_ms - 10_000))}&limit=200`)
  ).json()) as { items: { carried: boolean; covered_mass: number | null; readout_route: string | null }[] };
  const model = api.items.filter((d) => !d.carried);
  expect(model.length, "model readings in the last 10 s").toBeGreaterThan(0);
  const routes = new Set(model.map((d) => d.readout_route).filter(Boolean));
  expect(routes.size, "the API names a readout route").toBeGreaterThan(0);
  const shown = (await rows.allTextContents()).slice(1);
  const cells = await Promise.all(
    Array.from({ length: shown.length }, async (_, i) => rows.nth(i + 1).getByRole("cell").allTextContents()),
  );
  const readings = cells.filter((c) => c[1] !== "carried");
  expect(readings.length).toBeGreaterThan(0);
  for (const [, , , covered, route] of readings) {
    expect(routes.has(route ?? ""), `route ${route ?? ""} is one the API serves`).toBe(true);
    if (model.some((d) => d.covered_mass !== null)) expect(covered).toMatch(/^\d\.\d\d$/);
  }
  await expectNoSeriousA11yIssues(page);
  // The trace is at the end of the drawer: scroll it into view for every shot.
  await shotAll(page, "real-decision-trace", false, async () => {
    await trace.scrollIntoViewIfNeeded();
  });
});

test("the Overview adds up what the API says, and links to what runs and what happened", async ({ page }) => {
  test.skip(!DEMOS || !TRUTH_CLIP, NEEDS_DEMOS);
  test.setTimeout(240_000);
  await signIn(page);
  const streams = (await (await page.request.get("/api/v1/streams")).json()) as { id: string; name: string }[];
  // Let everything finish (the wildlife clip plays in real time), then the numbers stand still.
  for (const s of streams) await waitForAnalysis(page, s.id, Number.MAX_SAFE_INTEGER, 120_000);
  const expected = await page.evaluate(async () => {
    const ids = ((await (await fetch("/api/v1/streams")).json()) as { id: string }[]).map((s) => s.id);
    let frames = 0;
    let decisions = 0;
    let events = 0;
    for (const id of ids) {
      const runs = (await (await fetch(`/api/v1/streams/${id}/runs`)).json()) as { stats: Record<string, number> }[];
      for (const r of runs) {
        frames += r.stats.frames ?? 0;
        decisions += r.stats.answers ?? 0;
        events += r.stats.events ?? 0;
      }
    }
    return { frames, decisions, events, streams: ids.length };
  });
  expect(expected.frames).toBeGreaterThan(0);
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Overview" }).click();
  const digits = (text: string | null) => Number((text ?? "").replace(/[^0-9]/g, ""));
  const number = async (id: string) => digits(await page.getByTestId(id).locator("dd").first().textContent());
  await expect.poll(async () => number("counter-frames"), { timeout: 20_000 }).toBe(expected.frames);
  expect(await number("counter-decisions")).toBe(expected.decisions);
  expect(await number("counter-events")).toBe(expected.events);
  await expect(page.getByTestId("counter-streams")).toContainText(`of ${String(expected.streams)}`);
  await expect(page.getByTestId("counter-cost")).toContainText("$0");
  await expect(page.getByTestId("overview-endpoints").getByRole("listitem")).toHaveCount(4);
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "real-overview-data", true);
  // Recent events (when the run raised any) link to the moment.
  if (expected.events > 0) {
    const first = page.getByTestId("recent-event").first();
    await expect(first).toBeVisible();
    await first.getByRole("link").click();
    await page.waitForURL(/\/live\/.+\?run=.+&t=\d+/);
  }
});

test("a template that cannot run (the 409 is injected by the test) is a designed message, not a dead end", async ({ page }) => {
  test.skip(!DEMOS, NEEDS_DEMOS);
  await signIn(page);
  await page.route("**/api/v1/templates/security/run", (route: Route) =>
    route.fulfill({
      status: 409,
      contentType: "application/problem+json",
      json: { type: "urn:openspan03:problem:template.clip_missing", title: "The demo clip is not on this server yet", status: 409, code: "template.clip_missing", detail: "fetch it first" },
    }),
  );
  await openGallery(page);
  await card(page, "security").getByRole("button", { name: /Run/ }).click();
  await expect(card(page, "security").getByRole("alert")).toContainText("The clip is not on this server yet");
  await expect(page).toHaveURL(/\/templates$/);
  await expect(page.getByTestId("demo-clip-card").first()).toBeVisible(); // still on the demo clips
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "mock-templates-run-refused");
  await page.unrouteAll();
});

test("gallery states the stack cannot hold (the list is faked by the test): clip missing, downloading, failed, recorded locally", async ({ page }) => {
  // The download spinner turns for as long as a download runs; with reduced motion it
  // stands still (also what that setting promises), so axe and the screenshots can settle.
  await page.emulateMedia({ reducedMotion: "reduce" });
  await signIn(page);
  const real = await apiTemplates(page);
  const fake = real.map((t, i) => {
    const total = (t.clip as unknown as { download_bytes: number } | null)?.download_bytes ?? 0;
    if (i === 0) return { ...t, clip_available: false, fetch: { template_id: t.id, state: "idle", bytes_done: 0, bytes_total: total, error: null } };
    if (i === 1) return { ...t, clip_available: false, fetch: { template_id: t.id, state: "downloading", bytes_done: Math.round(total * 0.4), bytes_total: total, error: null } };
    if (i === 2) return { ...t, clip_available: false, fetch: { template_id: t.id, state: "failed", bytes_done: 0, bytes_total: total, error: "https://example.org/part: sha256 does not match the manifest; the file was removed" } };
    if (t.clip?.origin === "generated") return { ...t, clip_available: false, fetch: { template_id: t.id, state: "idle", bytes_done: 0, bytes_total: 0, error: null } };
    return t;
  });
  let polls = 0;
  await page.route("**/api/v1/templates", (route) => route.fulfill({ json: fake }));
  await page.route(`**/api/v1/templates/${real[1]?.id ?? "x"}/fetch`, (route) => {
    polls += 1;
    const total = (real[1]?.clip as unknown as { download_bytes: number } | null)?.download_bytes ?? 0;
    return route.fulfill({ json: { template_id: real[1]?.id, state: "downloading", bytes_done: Math.min(total, Math.round(total * 0.4) + polls * 1_000_000), bytes_total: total, error: null } });
  });
  await page.goto("/templates#demo-clips");
  const cards = page.getByTestId("demo-clip-card");
  await expect(cards.nth(0)).toHaveAttribute("data-clip", "missing");
  await expect(cards.nth(1)).toHaveAttribute("data-clip", "fetching");
  await expect(cards.nth(2)).toHaveAttribute("data-clip", "failed");
  await expect(cards.nth(2).getByRole("alert")).toContainText("did not match its checksum");
  await expect(cards.nth(0).getByRole("button", { name: /Get clip/ })).toBeEnabled();
  // The bytes move once a second.
  const bar = cards.nth(1).getByRole("progressbar");
  const before = await bar.getAttribute("aria-valuenow");
  await expect.poll(async () => bar.getAttribute("aria-valuenow"), { timeout: 8_000 }).not.toBe(before);
  const recorded = cards.filter({ has: page.getByTestId("generate-command") });
  await expect(recorded).toHaveCount(1);
  await expect(recorded.getByTestId("generate-command")).toContainText("record-screen");
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "mock-templates-states", true);
  // Leaving the page stops the polling.
  await page.goto("/");
  const seen = polls;
  await page.waitForTimeout(2_500);
  expect(polls).toBe(seen);
  await page.unrouteAll();
});

test("a camera that is down shows its own cause on the badge and model notes apart (monitors faked by the test)", async ({ page }) => {
  await signIn(page);
  const health = {
    state: "degraded",
    reason: "unreachable",
    detail: "The camera cannot be reached.",
    raw: "[tcp @ 0x55] Connection to tcp://lot.example:554 failed: no first frame for 20 s",
    notes: [
      { code: "deep_not_configured", text: "The deep endpoint is not configured: state changes are not confirmed." },
      { code: "perception_not_configured", text: "The perception service is not configured: no heatmaps or boxes." },
    ],
    in_schedule: true,
    next_change: null,
    run_id: null,
    last_frame_age_s: null,
    reconnects: 0,
    source_outages: 1,
    restarts: 1,
    retry_in_s: null,
    effective_hz: 0,
    demand_hz: 2,
  };
  await page.route("**/api/v1/monitors", (route) =>
    route.fulfill({ json: [{ stream_id: "s-lot", name: "Parking lot", kind: "rtsp", enabled: true, schedule: { mode: "always", timezone: "UTC", windows: [] }, cadence_preset: "balanced", cadence_preset_applied: false, cadence_preset_note: "Stored only.", retention_days: null, health }] }),
  );
  await page.goto("/monitors");
  const row = page.getByTestId("monitor-row");
  await expect(row.getByTestId("monitor-health")).toHaveText("Degraded");
  await expect(row).toHaveAttribute("data-reason", "unreachable");
  await expect(row.locator("[data-tone]").first()).toHaveAttribute("title", "The camera cannot be reached.");
  await expect(row.getByTestId("monitor-detail")).toHaveText("The camera cannot be reached.");
  await expect(row.getByTestId("monitor-notes")).toContainText("The deep endpoint is not configured");
  await expect(row.getByTestId("monitor-notes")).toContainText("The perception service is not configured");
  // The scrubbed error is behind Details, closed until asked for.
  await expect(row.locator("details")).not.toHaveAttribute("open", "");
  await expect(row.getByTestId("monitor-raw")).toBeHidden();
  await row.locator("summary").click();
  await expect(row.getByTestId("monitor-raw")).toContainText("Connection to tcp://lot.example:554 failed");
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "mock-monitors-cause-and-notes");
  await page.unrouteAll();
});

test("memory.busy: a 429 (injected by the test) is 'busy, try again'; Try again asks the real backend", async ({ page }) => {
  await signIn(page);
  await page.goto("/memory");
  let busyCalls = 0;
  await page.route("**/api/v1/memory/ask", (route) => {
    busyCalls += 1;
    return route.fulfill({
      status: 429,
      contentType: "application/problem+json",
      headers: { "Retry-After": "3" },
      json: { type: "urn:openspan03:problem:memory.busy", title: "Busy", status: 429, code: "memory.busy" },
    });
  });
  const panel = page.getByTestId("ask-panel");
  await panel.getByRole("textbox", { name: "Question about the past" }).fill("Who came to the door?");
  await panel.getByRole("button", { name: "Ask" }).click();
  const busy = panel.getByTestId("ask-busy");
  await expect(busy).toContainText("Busy answering other questions");
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "mock-memory-busy");
  // Try again goes out as a second request; now let the real backend answer it.
  await page.unroute("**/api/v1/memory/ask");
  await busy.getByRole("button", { name: "Try again" }).click();
  expect(busyCalls).toBe(1);
  await expect(panel.getByTestId("ask-result")).toHaveAttribute("data-phase", /no_evidence|done/, { timeout: 60_000 });
  await expect(panel.getByTestId("ask-busy")).toHaveCount(0);
});

test("the ribbon says 'Cannot tell' for abstained beats (mock Watch API: the stack's truth server never abstains)", async ({ page }) => {
  test.skip(!MOCK, "needs the mock Watch API of ./x e2e");
  await signIn(page);
  await page.goto("/live?mock=long");
  const canvas = page.getByTestId("ribbon-canvas");
  await canvas.waitFor();
  const box = await canvas.boundingBox();
  if (!box) throw new Error("no ribbon");
  let found = false;
  for (let i = 1; i < 120 && !found; i++) {
    await page.mouse.move(box.x + (box.width * i) / 120, box.y + 24);
    found = (await page.getByRole("tooltip").filter({ hasText: "Cannot tell" }).count()) > 0;
  }
  expect(found, "a 'Cannot tell' cell somewhere along the ribbon").toBe(true);
  // The tooltip needs the pointer to stay: one shot, dark, 1440 (shotAll moves the pointer to switch themes).
  if (dir) await page.screenshot({ path: `${dir}/mock-ribbon-cannot-tell-tooltip-dark-1440.png`, animations: "disabled" });
});

test("? lists the shortcuts, Escape closes it, and the Watch keys are in it", async ({ page }) => {
  await signIn(page);
  await page.keyboard.press("?");
  const dialog = page.getByRole("dialog", { name: "Keyboard shortcuts" });
  await expect(dialog).toBeVisible();
  for (const label of ["Space", "Shift + 1 … 9", "Shift + ←", "Home"]) await expect(dialog.getByText(label, { exact: true })).toBeVisible();
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "real-shortcuts-dialog");
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  // Typing a ? into a field does not open it.
  await page.goto("/memory");
  await page.getByRole("textbox", { name: "Look for" }).fill("what?");
  await expect(dialog).toBeHidden();
});

test("the gallery works with the keyboard alone", async ({ page }) => {
  test.skip(!DEMOS, NEEDS_DEMOS);
  await signIn(page);
  await openGallery(page);
  const run = card(page, "traffic").getByRole("button", { name: /Run/ });
  await run.focus();
  await expect(run).toBeFocused();
  // Back to the mode choice with Shift+Tab, switch with the arrow keys.
  await page.keyboard.press("Shift+Tab");
  await page.keyboard.press("Shift+Tab");
  const batch = card(page, "traffic").getByRole("radio", { name: "Batch" });
  await expect(batch).toBeFocused();
  await page.keyboard.press("ArrowRight");
  await expect(card(page, "traffic").getByRole("radio", { name: "Live" })).toBeChecked();
});
