import { networkInterfaces } from "node:os";
import { join } from "node:path";

import type { Page } from "@playwright/test";

import { expect, expectNoSeriousA11yIssues, signIn, test } from "./fixtures";
import { HlsServer } from "./hlsServer";
import { shotAll } from "./shots";

/*
 * Public webcams and High detail on the REAL backend (./x e2e). The stack has no internet, so
 * nothing here reaches a cam site: a live HLS playlist (no .m3u8 in its path) and a plain web
 * page are served by this runner from real segments `./x e2e` cut from a real clip, and this
 * install's own cam list (webcams.d, written by ./x) points at them. What the stack cannot
 * fake: the optional resolver (yt-dlp) answering for a page of a real site. Whether it is
 * installed, and what it says offline, is whatever the server says; the specs compare the UI to
 * the server's own answer. There is no High detail server either: "not set up" is the state
 * tested, and the setting round trip is the stored one (`detail: high`, `detail_in_effect: standard`).
 * Step answers come from the truth server, not a model. Screenshots: `real-*`.
 */
const MOCK = process.env.E2E_MOCK === "1";
const HLS_DIR = process.env.E2E_HLS_DIR;
const PORT = 18_090;
test.skip(!HLS_DIR, "needs the HLS source ./x e2e cuts from a clip");
test.describe.configure({ mode: "serial" });

let server: HlsServer | null = null;
test.beforeAll(async () => {
  if (!HLS_DIR) return;
  server = new HlsServer(join(process.cwd(), HLS_DIR));
  await server.start(PORT);
});
// The specs after this one (monitors, p5) start from an empty install: remove what these made.
test.afterAll(async ({ browser }) => {
  await server?.stop();
  const page = await browser.newPage();
  try {
    await signIn(page);
    const list = (await (await page.request.get("/api/v1/streams")).json()) as { id: string; name: string }[];
    for (const s of list) {
      if (!s.name.startsWith("E2E ")) continue;
      await page.request.post(`/api/v1/streams/${encodeURIComponent(s.id)}/stop`);
      const r = await page.request.delete(`/api/v1/streams/${encodeURIComponent(s.id)}`);
      expect(r.ok(), `delete ${s.name}: ${String(r.status())} ${await r.text()}`).toBe(true);
    }
  } finally {
    await page.close();
  }
});

/** This container's address on the stack's network (the API reaches the runner there too). */
function ownAddress(): string {
  for (const list of Object.values(networkInterfaces())) {
    for (const a of list ?? []) if (a.family === "IPv4" && !a.internal) return a.address;
  }
  throw new Error("no network address");
}
const LIVE = (): string => `http://${ownAddress()}:${String(PORT)}/live`;
const ABOUT = (): string => `http://${ownAddress()}:${String(PORT)}/about.html`;

type Check = { ok: boolean; link_kind: string | null; title: string | null; width: number | null; problem: { code: string; detail: string; raw: string | null } | null };
async function check(page: Page, uri: string): Promise<{ status: number; body: Check; retryAfter: string | null }> {
  const r = await page.request.post("/api/v1/streams/resolve-check", { data: { uri } });
  return { status: r.status(), body: (await r.json()) as Check, retryAfter: r.headers()["retry-after"] ?? null };
}

async function framesOf(page: Page, id: string): Promise<number> {
  const r = await page.request.get(`/api/v1/streams/${encodeURIComponent(id)}/status`);
  const body = (await r.json()) as { stats: { frames?: number } };
  return body.stats.frames ?? 0;
}

async function streamIdByName(page: Page, name: string): Promise<string> {
  const list = (await (await page.request.get("/api/v1/streams")).json()) as { id: string; name: string }[];
  const found = list.find((s) => s.name === name);
  if (!found) throw new Error(`no stream named ${name}`);
  return found.id;
}

async function addQuestion(page: Page, streamId: string, question: string) {
  const compiled = await page.request.post("/api/v1/asks/compile", { data: { question } });
  const { spec } = (await compiled.json()) as { spec: unknown };
  const made = await page.request.post(`/api/v1/streams/${encodeURIComponent(streamId)}/asks`, { data: { question, spec, enabled: true } });
  expect(made.status()).toBe(201);
}

test("paste a direct HLS link without .m3u8: preview, add it as a camera, frames arrive", async ({ page }) => {
  test.setTimeout(240_000);
  await signIn(page);
  await page.goto("/monitors");
  await page.getByRole("button", { name: /Add a camera/ }).first().click();
  const form = page.getByTestId("monitor-form");
  await form.getByLabel("Name").fill("E2E HLS cam");
  await form.getByLabel("Camera address or link").click();
  await page.keyboard.insertText(LIVE());
  const card = form.getByTestId("link-preview");
  await expect(card).toHaveAttribute("data-state", "ok", { timeout: 60_000 });
  await expect(card.getByTestId("link-kind")).toHaveText("Direct stream");
  expect(await check(page, LIVE())).toMatchObject({ status: 200, body: { ok: true, link_kind: "direct" } });
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "real-webcam-paste-direct-preview");
  await form.getByRole("button", { name: "Add camera" }).click();
  await expect(form).toBeHidden({ timeout: 30_000 });
  const row = page.getByTestId("monitor-row").filter({ hasText: "E2E HLS cam" });
  await expect(row).toBeVisible();
  // A monitor runs once it has a question to ask.
  const id = await streamIdByName(page, "E2E HLS cam");
  await addQuestion(page, id, "Is anything moving in the picture?");
  await expect.poll(() => framesOf(page, id), { timeout: 120_000, intervals: [2_000] }).toBeGreaterThan(0);
  console.log(`webcams: HLS cam frames received ${String(await framesOf(page, id))}; playlist requests ${String(server?.playlistRequests ?? 0)}, segment requests ${String(server?.segmentRequests ?? 0)}`);
  await page.goto(`/live/${encodeURIComponent(id)}`);
  await expect(page.getByTestId("stream-settings")).toBeVisible();
  await expect(page.getByRole("article", { name: "Is anything moving in the picture?" })).toBeVisible();
  await shotAll(page, "real-webcam-watch-hls-frames");
});

test("the gallery lists this install's own cams, labelled, and the broken file in a notice", async ({ page }) => {
  await signIn(page);
  await page.goto("/webcams");
  await expect(page.getByRole("heading", { level: 1, name: "Public cams" })).toBeVisible();
  const cams = (await (await page.request.get("/api/v1/webcams")).json()) as { id: string; source: string }[];
  expect(cams.length).toBeGreaterThanOrEqual(51);
  await expect(page.getByTestId("webcam")).toHaveCount(cams.length);
  const local = page.getByRole("article", { name: "E2E local HLS cam" });
  await expect(local.getByTestId("cam-local")).toHaveText("Added on this install");
  await expect(local.getByTestId("cam-time")).toContainText("there now");
  expect(cams.filter((c) => c.source === "local").map((c) => c.id).sort()).toEqual(["e2e-local-hls", "e2e-local-page"]);
  const notice = page.getByTestId("webcam-problems");
  await expect(notice).toContainText("1 problem");
  await notice.locator("summary").click();
  await expect(notice).toContainText("e2e-broken.json");
  await expect(page.locator("img")).toHaveCount(0);
  // Every shipped cam shows its owner's terms (status in words, the quote, a link) next to one standing disclaimer.
  await expect(page.getByText(/These are other people's cameras\. Each owner's terms apply; check them before you use a feed\./)).toBeVisible();
  const shipped = cams.filter((c) => c.source === "shipped");
  await expect(page.getByTestId("cam-terms-quote")).toHaveCount(shipped.length);
  await expect(page.getByTestId("cam-terms").getByRole("link", { name: /Read their terms/ })).toHaveCount(shipped.length);
  const restricting = page.getByTestId("webcam").and(page.locator('[data-terms="restricts"]')).first();
  await expect(restricting.getByTestId("cam-terms-status")).toHaveText("Owner's terms restrict this use");
  await expect(restricting.getByRole("button", { name: /^Watch this/ })).toBeEnabled();
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "real-webcams-gallery", false, async () => {
    await page.evaluate(() => {
      window.scrollTo(0, 0);
    });
  });
  await page.getByRole("button", { name: /^Birds/ }).click();
  await shotAll(page, "real-webcams-gallery-filtered");
});

test("Watch this on a local cam: preview, one question of two, stream, question, frames", async ({ page }) => {
  test.setTimeout(240_000);
  await signIn(page);
  await page.goto("/webcams");
  await page.getByRole("article", { name: "E2E local HLS cam" }).getByRole("button", { name: /^Watch/ }).click();
  const dialog = page.getByTestId("watch-cam");
  await expect(dialog.getByTestId("link-preview")).toHaveAttribute("data-state", "ok", { timeout: 60_000 });
  const questions = dialog.getByTestId("watch-cam-questions");
  await expect(questions).toContainText("2 of 2");
  await questions.getByLabel("Is it a person?").uncheck();
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "real-webcams-watch-dialog");
  await dialog.getByRole("button", { name: "Watch this" }).click();
  await page.waitForURL(/\/live\/[^/]+$/, { timeout: 60_000 });
  const id = decodeURIComponent(new URL(page.url()).pathname.split("/").pop() ?? "");
  await expect(page.getByRole("article", { name: "Is anything moving in the picture?" })).toBeVisible();
  await expect(page.getByRole("article", { name: "Is it a person?" })).toHaveCount(0);
  await expect.poll(() => framesOf(page, id), { timeout: 120_000, intervals: [2_000] }).toBeGreaterThan(0);
  await shotAll(page, "real-webcams-watch-this-result");
});

test("a page with no video: the sentence and what to do, on the card and in the add form", async ({ page }) => {
  test.setTimeout(120_000);
  await signIn(page);
  const served = await check(page, ABOUT());
  expect(served.status).toBe(200);
  expect(served.body.ok, "a plain page is not watchable").toBe(false);
  const problem = served.body.problem;
  if (!problem) throw new Error("no problem on a page without video");
  console.log(`webcams: a plain page gives ${problem.code}: ${problem.detail}`);
  await page.goto("/webcams");
  await page.getByRole("article", { name: "E2E local web page" }).getByRole("button", { name: /^Watch/ }).click();
  const dialog = page.getByTestId("watch-cam");
  const card = dialog.getByTestId("link-preview");
  await expect(card).toHaveAttribute("data-state", "problem", { timeout: 60_000 });
  await expect(card).toHaveAttribute("data-code", problem.code);
  await expect(card.getByTestId("link-problem")).toHaveText(problem.detail);
  await expect(card.getByTestId("link-todo")).not.toBeEmpty();
  await expect(dialog.getByRole("button", { name: "Watch this" })).toBeDisabled();
  await shotAll(page, "real-webcams-watch-dialog-problem");
  await page.keyboard.press("Escape");
  // The same link in the add form: not added without the tick.
  await page.goto("/monitors");
  await page.getByRole("button", { name: /Add a camera/ }).first().click();
  const form = page.getByTestId("monitor-form");
  await form.getByLabel("Name").fill("E2E page cam");
  await form.getByLabel("Camera address or link").click();
  await page.keyboard.insertText(ABOUT());
  await expect(form.getByTestId("link-preview")).toHaveAttribute("data-state", "problem", { timeout: 60_000 });
  await form.getByRole("button", { name: "Add camera" }).click();
  await expect(form.getByText(/Fix the link, or tick/)).toBeVisible();
  await shotAll(page, "real-webcam-paste-problem");
  await page.keyboard.press("Escape");
  const names = ((await (await page.request.get("/api/v1/streams")).json()) as { name: string }[]).map((s) => s.name);
  expect(names).not.toContain("E2E page cam");
});

test("a real YouTube link: whatever the server and the network make of it is what the card says (works offline too)", async ({ page }) => {
  test.setTimeout(180_000);
  await signIn(page);
  const url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ";
  await page.goto("/monitors");
  await page.getByRole("button", { name: /Add a camera/ }).first().click();
  const form = page.getByTestId("monitor-form");
  await form.getByLabel("Camera address or link").click();
  await page.keyboard.insertText(url);
  const card = form.getByTestId("link-preview");
  await expect(card).toHaveAttribute("data-state", /^(ok|problem|unavailable)$/, { timeout: 120_000 });
  // Not a second request: the server answers a repeated lookup of one link with "looked up a
  // moment ago". Whatever this stack's resolver and network make of the link, the card shows the
  // server's own code and sentence, with a next step, in plain words.
  const state = await card.getAttribute("data-state");
  const code = await card.getAttribute("data-code");
  const sentence = state === "problem" ? await card.getByTestId("link-problem").innerText() : "";
  console.log(`webcams: the stack's resolver, for a real YouTube link: ${state ?? "?"} ${code ?? ""} ${sentence}`);
  if (state === "problem") {
    expect(code ?? "").toMatch(/^(resolver_|feed_|unsupported_link|site_not_allowed|no_live_format|link_expired|blocked|unreachable)/);
    expect(sentence.length).toBeGreaterThan(10);
    expect(sentence).not.toContain(code ?? "~");
    await expect(card.getByTestId("link-todo")).not.toBeEmpty();
  }
  await shotAll(page, "real-webcam-paste-youtube-offline");
});

test("the 429: past the preview limit the box says how long to wait", async ({ page }) => {
  test.setTimeout(180_000);
  await signIn(page);
  // The limit is a sliding window of 60 s per install, and the link checks of the tests before this one
  // are still in it: the first 429 can come with a Retry-After of 1 s, and the form's own check a second
  // later is then allowed (seen in CI: 429 with Retry-After 1, the form's check 1.0 s later a 200).
  // Waiting out one old entry at a time refills the window at the old checks' spacing, so with checks
  // spread over the minute it never holds 30 s (seen: Retry-After 3 for 2 min). So on a short 429, let
  // the whole window empty once, then fill it in one burst: the next 429 then holds for about 60 s.
  let limited: { retryAfter: string | null } | null = null;
  let emptied = false;
  const deadline = Date.now() + 120_000;
  for (let i = 0; Date.now() < deadline; i++) {
    const r = await check(page, `http://${ownAddress()}:${String(PORT)}/live?i=${String(i)}`);
    if (r.status !== 429) continue;
    limited = { retryAfter: r.retryAfter };
    if (Number(r.retryAfter ?? "0") >= 30 || emptied) break;
    await page.waitForTimeout(61_000); // every entry ages out; the burst that follows fills the window
    emptied = true;
  }
  expect(limited, "the preview limit is reached").not.toBeNull();
  expect(limited?.retryAfter, "Retry-After is sent").toMatch(/^\d+$/);
  expect(Number(limited?.retryAfter), "the limit holds for at least 30 s more").toBeGreaterThanOrEqual(30);
  await page.goto("/monitors");
  await page.getByRole("button", { name: /Add a camera/ }).first().click();
  const form = page.getByTestId("monitor-form");
  await form.getByLabel("Camera address or link").click();
  await page.keyboard.insertText(LIVE());
  await expect(form.getByTestId("link-limited")).toContainText(/Check again in \d+ s/);
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "real-webcam-paste-rate-limited");
});

test("High detail: not set up on this stack; the setting round trip is the stored one", async ({ page }) => {
  test.setTimeout(180_000);
  await signIn(page);
  // System page: its own row, never red, out of the header pill.
  await page.goto("/system");
  const row = page.getByTestId("high-detail-server");
  await expect(row.getByTestId("high-detail-state")).toHaveText("Not set up");
  await expect(page.getByRole("link", { name: /Inference/ })).not.toContainText("High");
  await shotAll(page, "real-system-high-detail-not-set-up");
  // The create form shows the switch, disabled, with the reason.
  await page.goto("/monitors");
  await page.getByRole("button", { name: /Add a camera/ }).first().click();
  const hd = page.getByTestId("monitor-form").getByTestId("high-detail");
  await expect(hd.getByRole("switch")).toBeDisabled();
  await expect(hd).toContainText("Not set up on this install");
  await shotAll(page, "real-add-camera-high-detail-disabled");
  await page.keyboard.press("Escape");
  // The API accepts the setting everywhere and says what it means here.
  const id = await streamIdByName(page, "E2E HLS cam");
  const set = await page.request.patch(`/api/v1/streams/${encodeURIComponent(id)}`, { data: { detail: "high" } });
  expect(set.status()).toBe(200);
  expect(await set.json()).toMatchObject({ detail: "high", detail_in_effect: "standard" });
  await page.goto(`/live/${encodeURIComponent(id)}`);
  await expect(page.getByTestId("detail-label")).toHaveText("High detail (not available: using standard)");
  const settings = page.getByTestId("stream-settings");
  const sw = settings.getByRole("switch", { name: /High detail/ });
  await expect(sw).toBeChecked();
  await expect(settings.getByTestId("high-detail-not-set-up")).toContainText("Setting up a second fast server");
  const status = (await (await page.request.get(`/api/v1/streams/${encodeURIComponent(id)}/status`)).json()) as { image_detail: string; image_detail_in_effect: string; state: string; reason_code: string | null };
  console.log(`webcams: status of a stream set to high with no server: ${JSON.stringify(status)}`);
  expect(status).toMatchObject({ image_detail: "high", image_detail_in_effect: "standard" });
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "real-watch-high-detail-using-standard");
  // Switch it off in the page: the stored setting follows, and the label goes.
  await sw.uncheck();
  await expect.poll(async () => ((await (await page.request.get(`/api/v1/streams/${encodeURIComponent(id)}`)).json()) as { detail: string }).detail).toBe("standard");
  await page.reload();
  await expect(page.getByTestId("detail-label")).toHaveCount(0);
});

// States the real stack cannot be put in: faked responses (`mock-*` screenshots). The system
// status says a High detail server exists in each state; the Watch page runs on the mock API.
const HD_STATES = [
  ["asleep", { configured: true, sleeping: true, reachable: true, model: "decision-4b-hd", state: "ready" }],
  ["ready", { configured: true, sleeping: false, reachable: true, model: "decision-4b-hd", state: "ready" }],
  ["down", { configured: true, sleeping: false, reachable: false, model: "decision-4b-hd", state: "down", detail: "connection refused" }],
] as const;

test("mock: the High detail server's states on the System page and the Watch view fallbacks", async ({ page }) => {
  test.skip(!MOCK, "needs the mock build of ./x e2e");
  test.setTimeout(180_000);
  await signIn(page);
  for (const [name, hd] of HD_STATES) {
    await page.route("**/api/v1/system/status", async (route) => {
      const real = (await (await route.fetch()).json()) as Record<string, unknown>;
      await route.fulfill({
        json: {
          ...real,
          high_detail: hd,
          capacity: { demand_hz: 3, capacity_hz: 6.6, endpoints: [{ name: "fast", demand_hz: 3, capacity_hz: 6.6 }, { name: "fast_hd", demand_hz: 1, capacity_hz: name === "down" ? null : 3.8 }], streams: [] },
        },
      });
    });
    await page.goto("/system");
    await expect(page.getByTestId("high-detail-server").getByTestId("high-detail-state")).toHaveText({ asleep: "Asleep (normal)", ready: "Ready", down: "Not answering" }[name]);
    await expect(page.getByTestId("capacity-fast_hd")).toContainText("High detail (fast_hd)");
    // Only a configured server that does not answer is red; the header pill is not touched.
    await expect(page.getByRole("link", { name: /Inference ready/ })).toBeVisible();
    await expectNoSeriousA11yIssues(page);
    await shotAll(page, `mock-system-high-detail-${name}`);
    if (name === "ready") {
      await page.goto("/live?mock=highdetail");
      await expect(page.getByTestId("detail-label")).toHaveText("High detail");
      await shotAll(page, "mock-watch-high-detail-in-effect");
    }
    if (name === "down") {
      await page.goto("/live?mock=highdetail-down");
      await expect(page.getByTestId("high-detail-note")).toContainText("Still running");
      await expect(page.getByTestId("not-live-badge")).toHaveCount(0);
      await expectNoSeriousA11yIssues(page);
      await shotAll(page, "mock-watch-high-detail-fallback-quiet-note");
    }
    await page.unroute("**/api/v1/system/status");
  }
  await page.goto("/live?mock=webcam");
  await expect(page.getByTestId("link-title-line")).toContainText("looked up again by itself");
  await shotAll(page, "mock-watch-public-webcam-link");
});

test("mock: Overview says how long there was no clear reading", async ({ page }) => {
  await signIn(page);
  await page.route("**/api/v1/events**", async (route) => {
    await route.fulfill({
      json: {
        items: [
          { id: "e1", kind: "state_change", to_state: "unknown", from_state: "off", start_ms: 20_000, end_ms: 34_000, at: new Date().toISOString(), ask_id: "a1", question: "Is there a person at the gate?", run_id: "r1", stream_id: "s1", stream_name: "Gate camera", acknowledged: false, confirmed: null, frame_id: null, frame_url: null },
          { id: "e2", kind: "state_change", to_state: "unknown", from_state: "on", start_ms: 90_000, end_ms: null, at: new Date().toISOString(), ask_id: "a2", question: "Is a van parked?", run_id: "r1", stream_id: "s1", stream_name: "Gate camera", acknowledged: false, confirmed: null, frame_id: null, frame_url: null },
        ],
        next_cursor: null,
      },
    });
  });
  await page.goto("/");
  const notes = page.getByTestId("no-reading-note");
  await expect(notes.first()).toHaveText(/no clear reading for 14 s/);
  await expect(notes.nth(1)).toContainText("not over yet");
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "mock-overview-no-clear-reading");
});
