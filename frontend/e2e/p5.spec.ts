import { createServer as createHttpServer, type Server as HttpServer } from "node:http";
import { createConnection, createServer, type Server, type Socket } from "node:net";
import { networkInterfaces } from "node:os";

import type { Page } from "@playwright/test";

import { expect, expectNoSeriousA11yIssues, signIn, test } from "./fixtures";
import { addAsks, REAL_MEDIA, restartRun, TRUTH_CLIP, uploadAndWatch, waitForAnalysis } from "./media";

/*
 * The Phase 4-5 pages on the real backend (./x e2e): monitors with the test RTSP server
 * looping a real clip, browser capture into a push stream with Chromium's fake webcam
 * fed from a real clip, events and memory on a real clip, settings. Answers come from
 * the truth server (counts of bright blobs, red squares: computed from the pixels).
 *
 * With OPENSPAN03_REVIEW_DIR set, every new screen is shot in dark and light at 1440 and
 * 1024 px: `real-*` on the real backend with real footage, `mock-*` only for states the
 * e2e stack cannot reach (memory notes and cited answers need a deep model).
 */
const dir = process.env.OPENSPAN03_REVIEW_DIR;
const RTSP = process.env.E2E_RTSP;
const RTSP_REAL = process.env.E2E_RTSP_REAL === "1";
const WEBCAM = process.env.E2E_WEBCAM;
const RTSP_USER = "viewer";
const RTSP_PASSWORD = "view-secret"; // the test RTSP server's read-only user (deploy/compose.test.yml)
const PROXY_PORT = 18_554;
const HOOK_PORT = 18_080;
const COMBOS = [
  ["dark", 1440],
  ["dark", 1024],
  ["light", 1440],
  ["light", 1024],
] as const;
const LONG_QUESTION = "Is a delivery van parked in front of the loading dock door?";

test.describe.configure({ mode: "serial" });

// Browser capture needs a secure context: the tests reach the app through a forwarder
// on localhost (a secure context over plain HTTP), like a user on the server itself.
const UPSTREAM = new URL(process.env.E2E_BASE_URL ?? "http://localhost:4173");
const LOCAL_PORT = 14_173;
const forward = UPSTREAM.hostname !== "localhost" && UPSTREAM.hostname !== "127.0.0.1";
if (forward) test.use({ baseURL: `http://localhost:${String(LOCAL_PORT)}` });
let forwarder: CutProxy | null = null;
test.beforeAll(async () => {
  if (!forward) return;
  forwarder = new CutProxy(UPSTREAM.hostname, Number(UPSTREAM.port || 80));
  await forwarder.start(LOCAL_PORT, "127.0.0.1");
});
test.afterAll(async () => {
  await forwarder?.stop();
});

/** This container's address on the stack's network: the API reaches the test's servers there. */
function ownAddress(): string {
  for (const list of Object.values(networkInterfaces())) {
    for (const a of list ?? []) if (a.family === "IPv4" && !a.internal) return a.address;
  }
  throw new Error("no network address");
}

/** A TCP proxy in front of the test camera that the test can cut and restore. */
class CutProxy {
  private server: Server | null = null;
  private readonly sockets = new Set<Socket>();
  constructor(
    private readonly host: string,
    private readonly port: number,
  ) {}

  async start(listenPort: number, address = "0.0.0.0"): Promise<void> {
    const server = createServer((client) => {
      const upstream = createConnection({ host: this.host, port: this.port });
      for (const s of [client, upstream]) {
        this.sockets.add(s);
        s.on("close", () => this.sockets.delete(s));
        s.on("error", () => {
          client.destroy();
          upstream.destroy();
        });
      }
      client.pipe(upstream).pipe(client);
    });
    this.server = server;
    await new Promise<void>((resolve) => server.listen(listenPort, address, resolve));
  }

  async stop(): Promise<void> {
    for (const s of this.sockets) s.destroy();
    this.sockets.clear();
    const server = this.server;
    this.server = null;
    if (server) {
      await new Promise<void>((resolve) => {
        server.close(() => {
          resolve();
        });
      });
    }
  }
}

async function setTheme(page: Page, theme: "dark" | "light") {
  const other = theme === "dark" ? "light" : "dark";
  const toggle = page.getByRole("button", { name: `Switch to ${theme} theme` });
  if ((await page.locator("dialog[open]").count()) > 0) {
    // A modal makes the page inert: set the theme the way the toggle does.
    await page.evaluate((value) => {
      document.documentElement.dataset.theme = value;
      window.localStorage.setItem("openspan03-theme", value);
    }, theme);
    return;
  }
  if (await toggle.isVisible()) await toggle.click();
  await expect(page.getByRole("button", { name: `Switch to ${other} theme` })).toBeVisible();
}

/** The current screen in every theme and width (no reload: live state stays). */
async function shotAll(page: Page, name: string, fullPage = false) {
  if (!dir) return;
  for (const [theme, width] of COMBOS) {
    await page.setViewportSize({ width, height: width === 1440 ? 900 : 768 });
    await setTheme(page, theme);
    // A full-page shot from the top, so the sticky header is not caught mid-page.
    if (fullPage) {
      await page.evaluate(() => {
        window.scrollTo(0, 0);
      });
    }
    await page.waitForTimeout(400);
    await page.waitForFunction(() => document.getAnimations().length === 0);
    await page.screenshot({ path: `${dir}/${name}-${theme}-${String(width)}.png`, fullPage, animations: "disabled" });
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  await setTheme(page, "dark");
}

function monitorRow(page: Page, name: string) {
  return page.getByTestId("monitor-row").filter({ has: page.getByRole("heading", { name }) });
}

test("monitors: an RTSP camera fed by a real clip runs, degrades when cut and recovers", async ({ page }) => {
  test.skip(!RTSP, "needs the test RTSP server of ./x e2e");
  test.setTimeout(420_000);
  const [host, port] = (RTSP ?? "rtsp:8554").split(":");
  const proxy = new CutProxy(host ?? "rtsp", Number(port ?? 8554));
  await proxy.start(PROXY_PORT);
  try {
    await page.setViewportSize({ width: 1440, height: 900 });
    await signIn(page);
    await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Monitors" }).click();
    await expect(page.getByText("No monitors yet")).toBeVisible();
    await expectNoSeriousA11yIssues(page);
    await shotAll(page, "real-monitors-empty");

    // The server's URL policy, shown at the field.
    await page.getByRole("button", { name: "Add a camera" }).first().click();
    const form = page.getByTestId("monitor-form");
    await form.getByRole("textbox", { name: "Name" }).fill("Yard (RTSP)");
    await form.getByRole("textbox", { name: /Camera address/ }).fill("rtsp://169.254.169.254/cam");
    await form.getByRole("switch", { name: /Monitor on/ }).uncheck();
    await form.getByRole("button", { name: "Add camera" }).click();
    await expect(form.locator("p[id$=\"-error\"]").getByText(/not allowed/)).toBeVisible();
    await expect(form.getByTestId("link-preview")).toHaveAttribute("data-state", "invalid");
    await expect(form.getByRole("textbox", { name: /Camera address/ })).toHaveAttribute("aria-invalid", "true");
    await expectNoSeriousA11yIssues(page);
    await shotAll(page, "real-monitors-add-refused");

    await form.getByRole("textbox", { name: /Camera address/ }).fill(`rtsp://${RTSP_USER}:${RTSP_PASSWORD}@${ownAddress()}:${String(PROXY_PORT)}/cam`);
    await form.getByRole("button", { name: "Add camera" }).click();
    await expect(form).toBeHidden();
    const row = monitorRow(page, "Yard (RTSP)");
    await expect(row.getByTestId("monitor-health")).toHaveText("Off");
    // The URL is write-only: nowhere on the page, and not in the edit form.
    await expect(page.getByText(RTSP_PASSWORD)).toHaveCount(0);
    const href = await row.getByRole("link", { name: /in Watch/ }).getAttribute("href");
    const streamId = decodeURIComponent(href?.split("/").pop() ?? "");
    await addAsks(page, streamId, ["How many cars are visible?", LONG_QUESTION]);

    await row.getByRole("switch").check();
    // Running, or "Running with less" (the e2e stack has no deep or perception endpoint).
    await expect(row.getByTestId("monitor-health")).toHaveText(/^Running/, { timeout: 90_000 });
    await expect(row.getByTestId("monitor-facts")).toContainText("last frame", { timeout: 30_000 });
    await expectNoSeriousA11yIssues(page);
    await shotAll(page, "real-monitors-running");

    // Live stage: frames from /ws/preview with the latency badge and the analysis rate.
    await row.getByRole("link", { name: /in Watch/ }).click();
    const stage = page.getByTestId("video-stage");
    await expect(stage).toHaveAttribute("data-source", "preview", { timeout: 30_000 });
    await expect(page.getByTestId("preview-canvas")).toHaveAttribute("data-t-ms", /\d+/);
    const t0 = Number(await page.getByTestId("preview-canvas").getAttribute("data-t-ms"));
    await expect.poll(async () => Number(await page.getByTestId("preview-canvas").getAttribute("data-t-ms")), { timeout: 20_000 }).toBeGreaterThan(t0);
    await expect(page.getByTestId("latency-badge")).toContainText(/behind|now/);
    await expect(page.getByTestId("stage-rates")).toContainText("5 fps analysis");
    await expect(page.getByRole("button", { name: "Live", exact: true })).toBeVisible();
    await page.waitForTimeout(3_000);
    await expectNoSeriousA11yIssues(page);
    await shotAll(page, `real-watch-camera-live${RTSP_REAL ? "" : "-generated-feed"}`);

    // Cut the feed: degraded with the reason and an outage; restore: running again.
    await page.goto("/monitors");
    const again = monitorRow(page, "Yard (RTSP)");
    await proxy.stop();
    await expect(again.getByTestId("monitor-health")).toHaveText("Degraded", { timeout: 90_000 });
    await expect(again.getByTestId("monitor-facts")).toContainText("outage");
    // The cause is the server's own: a stable code on the row, the sentence for people on
    // the badge line, the scrubbed error behind Details (when the server has one), and no
    // wording is matched anywhere in the page.
    const code = await again.getAttribute("data-reason");
    expect(["stalled", "unreachable"], `reason code ${String(code)}`).toContain(code);
    const apiHealth = (await (await page.request.get("/api/v1/monitors")).json()) as { name: string; health: { reason: string | null; detail: string | null; raw: string | null; notes: { code: string; text: string }[] } }[];
    const served = apiHealth.find((m) => m.name === "Yard (RTSP)")?.health;
    expect(served?.reason).toBe(code);
    expect(served?.detail).toBe(code === "stalled" ? "The camera stopped sending frames." : "The camera cannot be reached.");
    await expect(again.getByTestId("monitor-detail")).toHaveText(served?.detail ?? "");
    if (served?.raw) {
      const details = again.locator("details");
      await expect(details).not.toHaveAttribute("open", "");
      await expect(again.getByTestId("monitor-raw")).toBeHidden();
      await details.locator("summary").click();
      // The address and pointers in the text change with each retry: compare its shape, and
      // that the credentials were scrubbed (the URL shows `viewer:***`).
      const shown = (await again.getByTestId("monitor-raw").textContent()) ?? "";
      expect(shown).toMatch(/Connection to tcp:\/\/.+ failed|Connection refused|timed out|connection closed|closed the connection|reset by peer/i);
      expect(shown).not.toMatch(/viewer:(?!\*\*\*)[^@\s]+@/);
    } else {
      await expect(again.locator("details")).toHaveCount(0);
    }
    for (const note of served?.notes ?? []) await expect(again.getByTestId("monitor-notes")).toContainText(note.text);
    await shotAll(page, "real-monitors-degraded");
    // The same camera in trouble with the Details disclosure open (the scrubbed error behind the sentence).
    if (served?.raw) await again.locator("details").evaluate((d: HTMLDetailsElement) => { d.open = true; });
    await shotAll(page, "real-monitors-degraded-details-open");
    await proxy.start(PROXY_PORT);
    await expect(again.getByTestId("monitor-health")).toHaveText(/^Running/, { timeout: 150_000 });

    // The schedule editor (cancelled: the monitor keeps running always).
    await again.getByRole("button", { name: "Edit Yard (RTSP)" }).click();
    const edit = page.getByTestId("monitor-form");
    await expect(edit.getByRole("textbox", { name: /Replace the camera address/ })).toHaveValue("");
    await edit.getByRole("radio", { name: "On days and times" }).check();
    await edit.getByRole("button", { name: "Add a window" }).click();
    await edit.getByRole("button", { name: "Sat", exact: true }).last().click();
    await expectNoSeriousA11yIssues(page);
    await shotAll(page, "real-monitors-schedule-editor");
    await edit.getByRole("button", { name: "Cancel" }).click();

    // Switched off: the stream stops.
    await again.getByRole("switch").uncheck();
    await expect(again.getByTestId("monitor-health")).toHaveText("Off", { timeout: 30_000 });
  } finally {
    await proxy.stop();
  }
});

/** Click "Use webcam" in the capture panel; returns the panel. */
async function useWebcam(page: Page) {
  const panel = page.getByTestId("capture-panel");
  await panel.getByRole("button", { name: "Use webcam" }).click();
  return panel;
}

test("push: the fake webcam (a real clip) sends real frames that are analysed and previewed", async ({ page }) => {
  test.skip(!WEBCAM, "needs the fake webcam made by ./x e2e from a real clip (OPENSPAN03_REAL_CLIPS)");
  test.setTimeout(300_000);
  await page.setViewportSize({ width: 1440, height: 900 });
  await signIn(page);
  await page.goto("/live");
  expect(await page.evaluate(() => window.isSecureContext)).toBe(true);
  await page.getByRole("button", { name: "Use webcam" }).first().click();
  await page.waitForURL(/\/live\/[^/?]+$/);
  const streamId = decodeURIComponent(new URL(page.url()).pathname.split("/").pop() ?? "");
  const panel = page.getByTestId("capture-panel");
  await expect(panel.getByTestId("capture-state")).toHaveAttribute("data-connection", "open", { timeout: 20_000 });
  await expect(page.getByTestId("capture-indicator")).toBeVisible();

  await page.getByRole("textbox", { name: "Ask anything about this stream" }).fill("How many cars are visible?");
  await page.getByRole("button", { name: "Preview" }).click();
  await page.getByRole("button", { name: "Save ask" }).click();
  const start = panel.getByRole("button", { name: /Start analysing/ });
  if (await start.isVisible()) await start.click();
  await expect(panel.getByRole("button", { name: /Stop analysing/ })).toBeVisible({ timeout: 30_000 });

  // Frames sent by the app's own capture code are acknowledged and analysed.
  await expect.poll(async () => Number((await panel.getByTestId("capture-counts").textContent())?.match(/(\d+) analysed/)?.[1] ?? 0), { timeout: 60_000 }).toBeGreaterThan(10);
  await expect(page.getByTestId("video-stage")).toHaveAttribute("data-source", "preview", { timeout: 30_000 });
  await expect(page.getByTestId("latency-badge")).toBeVisible();
  await expect(page.getByTestId("stage-rates")).toContainText("5 fps analysis");
  const track = page.getByTestId(/^ribbon-track-/).first();
  await expect.poll(async () => Number(await track.getAttribute("data-decisions")), { timeout: 30_000 }).toBeGreaterThan(5);
  await page.waitForTimeout(2_000);
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "real-watch-push-webcam");

  // A second producer on the same stream is refused (4409) and says so.
  const second = await page.context().newPage();
  await second.setViewportSize({ width: 1440, height: 900 });
  await second.goto(`/live/${encodeURIComponent(streamId)}`);
  const otherPanel = await useWebcam(second);
  await expect(otherPanel.getByTestId("capture-state")).toHaveAttribute("data-close-reason", "second_producer", { timeout: 20_000 });
  await expect(otherPanel).toContainText("only one may send at a time");
  await shotAll(second, "real-watch-push-second-producer");
  await second.close();
  const before = Number((await panel.getByTestId("capture-counts").textContent())?.match(/(\d+) analysed/)?.[1] ?? 0);
  await expect.poll(async () => Number((await panel.getByTestId("capture-counts").textContent())?.match(/(\d+) analysed/)?.[1] ?? 0)).toBeGreaterThan(before);

  await panel.getByRole("button", { name: "Stop capture" }).click();
  await expect(page.getByTestId("capture-indicator")).toBeHidden();
  await panel.getByRole("button", { name: /Stop analysing/ }).click();
  await expect(panel.getByRole("button", { name: /Start analysing/ })).toBeVisible({ timeout: 20_000 });
});

/** The real clip of the events and memory tests, analysed once. */
let clipStream = "";

test("events: a real clip's state changes, filtered, acknowledged, traced back to the moment", async ({ page }) => {
  test.skip(!TRUTH_CLIP || !REAL_MEDIA, "needs the real API and OPENSPAN03_REAL_CLIPS");
  test.setTimeout(420_000);
  await page.setViewportSize({ width: 1440, height: 900 });
  await signIn(page);
  clipStream = await uploadAndWatch(page, `${REAL_MEDIA ?? ""}/general.mp4`, "Street (real clip)");
  await addAsks(page, clipStream, ["How many cars are visible?", LONG_QUESTION]);
  await waitForAnalysis(page, clipStream, 1);
  await restartRun(page, clipStream);
  await waitForAnalysis(page, clipStream, Number.MAX_SAFE_INTEGER, 300_000);

  // Watch follow-ups on a finished file run: no LIVE button, full labels, analysis rate.
  await page.goto(`/live/${encodeURIComponent(clipStream)}`);
  await page.getByTestId(/^ribbon-track-/).first().waitFor();
  await expect(page.getByRole("button", { name: "Live", exact: true })).toHaveCount(0);
  const label = page.getByRole("list", { name: "Ribbon tracks" }).getByText(LONG_QUESTION);
  await expect(label).toHaveAttribute("title", LONG_QUESTION);
  const [scrollW, clientW, lines] = await label.evaluate((el) => [el.scrollWidth, el.clientWidth, Math.round(el.getBoundingClientRect().height / 13)]);
  expect(scrollW).toBeLessThanOrEqual(clientW + 1);
  expect(lines).toBeGreaterThanOrEqual(1);
  await expect(page.getByTestId("stage-rates")).toContainText("5 fps analysis");
  await page.waitForTimeout(1_500);
  await shotAll(page, "real-watch-file-followups");

  await page.goto("/events");
  const rows = page.getByTestId("event-row");
  await expect(rows.first()).toBeVisible({ timeout: 30_000 });
  const count = await rows.count();
  expect(count).toBeGreaterThan(2);
  // Thumbnails from frame_url (the frame the event started on).
  await expect(rows.getByRole("img").first()).toBeVisible();
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "real-events-feed");

  await page.getByRole("combobox", { name: "Stream" }).selectOption({ label: "Street (real clip)" });
  await expect(page).toHaveURL(/stream=/);
  await rows.first().getByRole("button", { name: /Acknowledge/ }).click();
  await expect(rows.first()).toHaveAttribute("data-acknowledged", "true");
  await page.getByRole("combobox", { name: "Acknowledged" }).selectOption("false");
  await expect(rows.first()).toHaveAttribute("data-acknowledged", "false");
  await page.getByRole("combobox", { name: "Kind" }).selectOption("alert");
  await expect(page.getByText("No events match these filters")).toBeVisible();
  await shotAll(page, "real-events-no-match");
  await page.getByRole("button", { name: "Clear the filters" }).click();

  // The trace opens the run paused at the event's moment.
  const trace = rows.first().getByRole("link", { name: /Decision trace/ });
  const target = (await trace.getAttribute("href")) ?? "";
  const tMs = Number(new URL(target, "http://x").searchParams.get("t"));
  await trace.click();
  await page.waitForURL(/\/live\/.+\?run=.+&t=\d+/);
  await page.getByTestId(/^ribbon-track-/).first().waitFor();
  const shown = await page.getByTestId("timecode").textContent();
  const [m, s] = (shown ?? "00:00").replace("Time ", "").split(":").map(Number);
  expect(Math.abs(((m ?? 0) * 60 + (s ?? 0)) * 1000 - tMs)).toBeLessThan(1_500);
  await expect(page.getByRole("button", { name: "Live", exact: true })).toHaveCount(0);

  // New events while the feed is open are announced.
  await page.goto(`/events?stream=${encodeURIComponent(clipStream)}`);
  await rows.first().waitFor();
  await restartRun(page, clipStream);
  await expect(page.getByTestId("feed-announcer")).toHaveText(/new event/, { timeout: 60_000 });
});

test("memory: search and ask the past on the real clip", async ({ page }) => {
  test.skip(!clipStream, "needs the analysed real clip of the events test");
  test.setTimeout(180_000);
  await page.setViewportSize({ width: 1440, height: 900 });
  await signIn(page);
  await page.goto("/memory");
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "real-memory-start");
  await page.getByRole("textbox", { name: "Look for" }).fill("cars on the street");
  await page.getByRole("button", { name: "Search" }).click();
  // Notes are written by the deep model, which the e2e stack does not have: the real
  // backend answers with no notes, and the page says so.
  await expect(page.getByTestId("memory-hit").first().or(page.getByText("Nothing remembered matches"))).toBeVisible({ timeout: 30_000 });
  const panel = page.getByTestId("ask-panel");
  await panel.getByRole("textbox", { name: "Question about the past" }).fill("When did the last car pass?");
  await panel.getByRole("button", { name: "Ask" }).click();
  await expect(panel.getByTestId("ask-result")).toHaveAttribute("data-phase", /done|no_evidence/, { timeout: 60_000 });
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "real-memory-no-evidence");

  if (dir) {
    // Mock: results and a cited answer need notes, i.e. a deep model (not on the e2e stack).
    const note = (i: number, text: string) => ({
      note: { id: `n${String(i)}`, stream_id: clipStream, run_id: null, level: 0, text, entities: [], start_ms: 4000 * i, end_ms: 4000 * i, wall_start: new Date().toISOString(), wall_end: new Date().toISOString(), keyframe_url: null, trigger: "periodic", sources: 0, created_at: new Date().toISOString() },
      score: 0.03, ranks: {}, evidence: true, text_coverage: 0.8, vector_distance: null, image_distance: null,
    });
    await page.route("**/api/v1/memory/search?**", (route) =>
      route.fulfill({ json: { query: "cars", items: [note(1, "Two cars pass the crossing from left to right."), note(2, "A white van stops at the kerb."), note(3, "The street is empty; a cyclist rides by.")] } }),
    );
    const cite = { n: 1, note_id: "n1", stream_id: clipStream, run_id: null, level: 0, wall_start: new Date().toISOString(), wall_end: new Date().toISOString(), start_ms: 4000, end_ms: 4000, keyframe_url: null, text: "Two cars pass the crossing from left to right.", keyframe_sent: false };
    const sse = `event: citations\ndata: ${JSON.stringify({ mode: "model", citations: [cite] })}\n\nevent: chunk\ndata: ${JSON.stringify({ text: "Two cars passed the crossing early in the clip [1]." })}\n\nevent: done\ndata: {}\n\n`;
    await page.route("**/api/v1/memory/ask", (route) => route.fulfill({ status: 200, headers: { "Content-Type": "text/event-stream" }, body: sse }));
    await page.getByRole("button", { name: "Search" }).click();
    await page.getByTestId("memory-hit").first().waitFor();
    await panel.getByRole("button", { name: "Clear" }).click();
    await panel.getByRole("textbox", { name: "Question about the past" }).fill("When did cars pass?");
    await panel.getByRole("button", { name: "Ask" }).click();
    await expect(panel.getByTestId("ask-result")).toHaveAttribute("data-phase", "done");
    await shotAll(page, "mock-memory-results-and-answer");
    await page.unrouteAll();
  }
});

test("settings: tokens once, the 403 with a token, webhooks with a real receiver", async ({ page, browser }) => {
  test.setTimeout(180_000);
  const received: string[] = [];
  const receiver: HttpServer = createHttpServer((req, res) => {
    received.push(String(req.headers["x-openspan03-signature"] ?? ""));
    res.writeHead(200).end("ok");
  });
  await new Promise<void>((resolve) => receiver.listen(HOOK_PORT, "0.0.0.0", resolve));
  try {
    await page.setViewportSize({ width: 1440, height: 900 });
    await signIn(page);
    await page.getByRole("link", { name: "Settings" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
    await expect(page.getByText("No API tokens")).toBeVisible();
    await expect(page.getByText("No webhooks")).toBeVisible();
    await expectNoSeriousA11yIssues(page);
    await shotAll(page, "real-settings-empty", true);

    const tokens = page.getByTestId("tokens-section");
    await tokens.getByRole("textbox", { name: "Token name" }).fill("e2e script");
    await tokens.getByRole("button", { name: /Create token/ }).click();
    const reveal = page.getByTestId("secret-reveal");
    const token = (await reveal.getByTestId("secret-value").textContent()) ?? "";
    expect(token).toMatch(/^osp_/);
    await shotAll(page, "real-settings-token-once");
    await reveal.getByRole("button", { name: "I have copied it" }).click();
    await expect(page.getByText(token)).toHaveCount(0);
    await expect(tokens.getByRole("rowheader", { name: "e2e script" })).toBeVisible();

    // The same page opened with the token: token management needs a browser session.
    const withToken = await browser.newContext({ extraHTTPHeaders: { Authorization: `Bearer ${token}` } });
    const tokenPage = await withToken.newPage();
    await tokenPage.setViewportSize({ width: 1440, height: 900 });
    await tokenPage.goto("/settings");
    await expect(tokenPage.getByText("Sign in with the password to manage tokens")).toBeVisible({ timeout: 20_000 });
    await shotAll(tokenPage, "real-settings-token-403");
    await withToken.close();

    // A webhook to a receiver in this container: secret once, test delivery, log.
    await page.getByRole("button", { name: "Add a webhook" }).click();
    const form = page.getByTestId("webhook-form");
    await form.getByRole("textbox", { name: "Name" }).fill("Test receiver");
    await form.getByRole("textbox", { name: "Address" }).fill("http://169.254.169.254/hook");
    await form.getByRole("button", { name: "Add webhook" }).click();
    await expect(form.getByText(/not allowed|refused|link-local/i)).toBeVisible();
    await form.getByRole("textbox", { name: "Address" }).fill(`http://${ownAddress()}:${String(HOOK_PORT)}/hook`);
    await form.getByRole("button", { name: "Add webhook" }).click();
    await expect(page.getByTestId("secret-reveal").getByTestId("secret-value")).toHaveText(/\S{16,}/);
    await page.getByRole("button", { name: "I have copied it" }).click();
    const hook = page.getByTestId("webhook-row").filter({ hasText: "Test receiver" });
    await hook.getByRole("button", { name: /Send test/ }).click();
    await expect(hook.getByTestId("webhook-test-result")).toContainText("Delivered: HTTP 200");
    expect(received.length).toBeGreaterThan(0);
    await hook.getByRole("button", { name: /Delivery log/ }).click();
    await expect(hook.getByTestId("deliveries")).toBeVisible();
    await expect(page.getByTestId("dead-letters")).toContainText("No dead letters");
    await expectNoSeriousA11yIssues(page);
    await shotAll(page, "real-settings-webhook", true);
    await hook.getByRole("button", { name: /Rotate secret/ }).click();
    await expect(page.getByTestId("secret-reveal")).toBeVisible();
    await page.getByRole("button", { name: "I have copied it" }).click();
  } finally {
    await new Promise<void>((resolve) => {
      receiver.close(() => {
        resolve();
      });
    });
  }
});

test("keyboard: the new pages work without a mouse", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await signIn(page);
  await page.goto("/monitors");
  await page.getByRole("heading", { level: 1, name: "Monitors" }).waitFor();
  // Tab to "Add a camera", open it with Enter, close with Escape: focus comes back.
  const add = page.getByRole("button", { name: "Add a camera" }).first();
  for (let i = 0; i < 30 && !(await add.evaluate((el) => el === document.activeElement)); i += 1) await page.keyboard.press("Tab");
  await expect(add).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("monitor-form")).toBeVisible();
  await expect(page.getByTestId("monitor-form").getByRole("textbox", { name: "Name" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("monitor-form")).toBeHidden();
  await expect(add).toBeFocused();

  await page.goto("/memory");
  await page.getByRole("textbox", { name: "Look for" }).focus();
  await page.keyboard.type("car");
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("memory-hit").first().or(page.getByText("Nothing remembered matches"))).toBeVisible({ timeout: 30_000 });
});
