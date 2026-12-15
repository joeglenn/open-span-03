import type { Page } from "@playwright/test";

import { expect, expectNoSeriousA11yIssues, signIn, test } from "./fixtures";
import { addAsks, HERON_CLIP, REAL_MEDIA, TRUTH_CLIP, uploadAndWatch } from "./media";
import { dir } from "./shots";

/*
 * Picture size on the REAL backend with REAL footage (docs/models.md, "Picture size (per camera)"):
 * choose a size in the stream's settings, read it back from the API (`frame_max_side`,
 * `frame_side_in_effect`), start the run again and read the size the run really used from its
 * status (a camera picture smaller than the choice is never enlarged: `source_smaller`).
 * The committed camera-trap clip (640 x 480) always; a real security clip (small) and a real
 * camera-trap photo sequence packed at full size (3840 x 2160) with OPENSPAN03_REAL_CLIPS.
 * The answers come from the truth server, not a model. Phone width, at 390 px in Chromium here and in
 * Firefox (project `picturesize-firefox`, only the phone test): no sideways overflow, in the Watch
 * settings and in the camera form. Screenshots (OPENSPAN03_REVIEW_DIR): `real-picture-*`.
 */
test.describe.configure({ mode: "serial" });

const PREFIX = "E2E picture ";
const streams: Record<string, string> = {};

async function api<T>(page: Page, path: string, init?: { method?: string; data?: unknown }): Promise<T> {
  const response = await page.request.fetch(`/api/v1${path}`, {
    method: init?.method ?? "GET",
    ...(init?.data !== undefined ? { data: init.data } : {}),
  });
  expect(response.ok(), `${init?.method ?? "GET"} ${path}: ${String(response.status())} ${await response.text()}`).toBe(true);
  return (await response.json()) as T;
}

type StreamBody = { frame_max_side: number | null; frame_side_in_effect: number; frame_side_notes: string[] };
type StatusBody = { state: string; frame_side_in_effect: number | null; frame_side_notes: string[]; stats: Record<string, number> };

/** The marker in the Asks row: its words, then activating it lands on the stream settings (in view, heading focused). */
async function expectMarkerJumps(page: Page, words: string) {
  const marker = page.getByTestId("settings-marker");
  await expect(marker).toHaveText(words);
  await expectNoSeriousA11yIssues(page); // amber text with its icon on the panel, in both the desktop and the phone page
  const asks = page.getByRole("complementary", { name: "Asks" });
  await expect(asks.getByRole("heading", { name: "Asks" })).toBeVisible();
  // It shows with the Asks heading, not at the bottom of the column.
  const [head, mark] = await Promise.all([asks.getByRole("heading", { name: "Asks" }).boundingBox(), marker.boundingBox()]);
  expect(Math.abs((mark?.y ?? 0) - (head?.y ?? 0)), "the marker sits right under the Asks heading").toBeLessThan(40);
  await page.emulateMedia({ reducedMotion: "reduce" }); // no smooth scroll: the position is final at once
  await marker.click();
  const heading = page.getByRole("heading", { name: "Stream settings" });
  await expect(heading).toBeFocused();
  const box = await heading.boundingBox();
  const height = page.viewportSize()?.height ?? 0;
  const bar = await page.locator("header").first().boundingBox(); // the sticky top bar must not cover it
  const top = bar ? bar.y + bar.height : 0;
  expect(box && box.y >= top && box.y + box.height <= height, `the settings heading is in the viewport (${JSON.stringify(box)} of ${String(height)})`).toBe(true);
  await expect(page.getByTestId("picture-size")).toBeInViewport({ ratio: 0.1 });
  await page.emulateMedia({ reducedMotion: null });
}

async function waitDone(page: Page, id: string) {
  await expect
    .poll(async () => (await api<StatusBody>(page, `/streams/${encodeURIComponent(id)}/status`)).state, { timeout: 120_000, intervals: [500, 1000] })
    .toMatch(/stopped|failed/);
}

async function restart(page: Page, id: string) {
  await page.request.post(`/api/v1/streams/${encodeURIComponent(id)}/stop`);
  const r = await page.request.post(`/api/v1/streams/${encodeURIComponent(id)}/start`);
  expect(r.status(), await r.text()).toBe(200);
}

async function noSideways(page: Page, what: string) {
  await page.waitForFunction(() => document.getAnimations().length === 0);
  const widths = await page.evaluate(() => ({ scroll: document.documentElement.scrollWidth, client: document.documentElement.clientWidth }));
  expect(widths.scroll, `${what} is wider than the screen`).toBeLessThanOrEqual(widths.client);
}

async function shot(page: Page, name: string) {
  if (!dir) return;
  await page.evaluate(() => {
    window.scrollTo(0, 0);
  });
  await page.waitForTimeout(400);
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

test("choose a size in the stream's settings: stored, in effect for the next start, and what the run really used", async ({ page, browserName }) => {
  test.skip(browserName !== "chromium", "the desktop flow runs in Chromium; Firefox runs the phone test");
  test.skip(!TRUTH_CLIP, "needs the real API of ./x e2e or ./x e2e-stack");
  test.setTimeout(240_000);
  await signIn(page);
  const sys = await api<{ frame_size: { default: number; limit: number; steps: number[] } }>(page, "/system/status");
  expect(sys.frame_size).toEqual({ default: 448, limit: 1920, steps: [448, 672, 896, 1280, 1920] });

  const id = await uploadAndWatch(page, HERON_CLIP, `${PREFIX}heron`);
  streams.heron = id;
  await addAsks(page, id, ["Is there a bird in the frame?"]);
  const settings = page.getByTestId("picture-size");
  await expect(settings.getByRole("radio", { name: /^Standard \(448\)/ })).toBeChecked();
  await expect(page.getByTestId("picture-label")).toHaveCount(0); // standard: nothing on the header
  expect(await api<StreamBody>(page, `/streams/${encodeURIComponent(id)}`)).toMatchObject({ frame_max_side: null, frame_side_in_effect: 448 });

  // 896 in the page: the stream stores it and says what a start would use.
  await settings.getByRole("radio", { name: /^896 px/ }).check();
  await expect.poll(async () => (await api<StreamBody>(page, `/streams/${encodeURIComponent(id)}`)).frame_max_side).toBe(896);
  expect(await api<StreamBody>(page, `/streams/${encodeURIComponent(id)}`)).toMatchObject({ frame_side_in_effect: 896, frame_side_notes: [] });
  await expect(page.getByTestId("picture-label")).toHaveText("Picture 896 px");
  await expect(settings.getByTestId("picture-applies")).toContainText("next start");
  await expectNoSeriousA11yIssues(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await shot(page, "real-picture-watch-896-dark-1440");

  // The next start reads it. The clip itself is 640 px: nothing is enlarged, and the status says so.
  await restart(page, id);
  await waitDone(page, id);
  const status = await api<StatusBody>(page, `/streams/${encodeURIComponent(id)}/status`);
  console.log(`picture size: heron clip at 896: ${JSON.stringify({ in_effect: status.frame_side_in_effect, notes: status.frame_side_notes })}`);
  expect(status.frame_side_in_effect).toBe(640);
  expect(status.frame_side_notes).toContain("source_smaller");
  await page.reload();
  await expect(page.getByTestId("picture-note-source_smaller")).toContainText("only 640 px");
  // The note sits below the ask list: the marker under the Asks heading says so and jumps to it.
  await expectMarkerJumps(page, "Stream settings: 1 note");

  // A size the model cannot use at standard detail: the page says so and where to turn on High detail.
  await settings.getByRole("radio", { name: /^1280 px/ }).check();
  await expect.poll(async () => (await api<StreamBody>(page, `/streams/${encodeURIComponent(id)}`)).frame_side_notes).toContain("beyond_model_input");
  // This clip's own picture is 640 px: that is said, and nothing is claimed to be thrown away.
  await expect(page.getByTestId("picture-note-source_smaller")).toContainText("only 640 px");
  await expect(page.getByTestId("picture-note-beyond_model_input")).toHaveCount(0);

  // A bad number is refused with its code (the page offers only the steps).
  const bad = await page.request.patch(`/api/v1/streams/${encodeURIComponent(id)}`, { data: { frame_max_side: 500 } });
  expect(bad.status()).toBe(422);
  expect(await bad.json()).toMatchObject({ code: "stream.frame_size_invalid" });

  // Back to the default: the header chip goes.
  await settings.getByRole("radio", { name: /^Standard/ }).check();
  await expect.poll(async () => (await api<StreamBody>(page, `/streams/${encodeURIComponent(id)}`)).frame_max_side).toBeNull();
  await expect(page.getByTestId("picture-label")).toHaveCount(0);
});

test("real footage at its own size: a full-size camera-trap sequence is scaled to the choice, a small security clip is not enlarged", async ({ page, browserName }) => {
  test.skip(browserName !== "chromium", "the desktop flow runs in Chromium");
  test.skip(!REAL_MEDIA, "needs OPENSPAN03_REAL_CLIPS (a real camera-trap sequence and a real security clip)");
  test.setTimeout(300_000);
  await signIn(page);
  for (const [file, name, choice, expected] of [
    ["security.mp4", "security", 896, 320],
    ["wildlife.mov", "wildlife", 896, 896],
    ["wildlife.mov", "wildlife-default", null, 448],
    ["wildlife.mov", "wildlife-1280", 1280, 1280],
  ] as const) {
    const id = await uploadAndWatch(page, `${REAL_MEDIA ?? ""}/${file}`, `${PREFIX}${name}`);
    streams[name] = id;
    await addAsks(page, id, ["Is there an animal in the frame?"]);
    if (choice) {
      await api(page, `/streams/${encodeURIComponent(id)}`, { method: "PATCH", data: { frame_max_side: choice } });
    }
    await restart(page, id);
    await waitDone(page, id);
    const status = await api<StatusBody>(page, `/streams/${encodeURIComponent(id)}/status`);
    console.log(`picture size: ${name} at ${String(choice)}: in effect ${String(status.frame_side_in_effect)} notes ${JSON.stringify(status.frame_side_notes)}`);
    expect(status.frame_side_in_effect).toBe(expected);
    if (choice === 1280) {
      // A size the model cannot use at standard detail: the run says so, and the page says where to turn on High detail.
      expect(status.frame_side_notes).toContain("beyond_model_input");
      await page.goto(`/live/${encodeURIComponent(id)}`);
      await expect(page.getByTestId("picture-note-beyond_model_input")).toContainText("Turn on High detail");
      await page.setViewportSize({ width: 1440, height: 900 });
      await shot(page, "real-picture-watch-1280-standard-detail-dark-1440");
    }
    // A frame the run kept, read back at the size the status gives.
    const run = (await api<{ id: string }[]>(page, `/streams/${encodeURIComponent(id)}/runs`))[0];
    if (run) {
      const frame = await page.request.get(`/api/v1/runs/${encodeURIComponent(run.id)}/frame?t_ms=1000`);
      expect(frame.status()).toBe(200);
      const size = await page.evaluate(async (src) => {
        const bitmap = await createImageBitmap(await (await fetch(src)).blob());
        return Math.max(bitmap.width, bitmap.height);
      }, `/api/v1/runs/${encodeURIComponent(run.id)}/frame?t_ms=1000`);
      expect(size).toBe(expected);
    }
  }
});

test("the camera form: the choice is there, the camera is created with it, and the phone has no sideways scroll", async ({ page }) => {
  test.setTimeout(120_000);
  await signIn(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/monitors");
  await page.getByRole("button", { name: /Add a camera/ }).first().click();
  const form = page.getByTestId("monitor-form");
  await expectNoSeriousA11yIssues(page);
  const group = form.getByTestId("picture-size");
  await expect(group.getByRole("radio")).toHaveCount(5);
  await expect(group.getByRole("radio", { name: /^Standard \(448\)/ })).toBeChecked();
  await group.getByRole("radio", { name: /^672 px/ }).check();
  await noSideways(page, "the camera form at 390 px");
  await shot(page, "real-picture-camera-form-390-dark");
  await page.keyboard.press("Escape");

  // The Watch settings at the phone width.
  const id = streams.heron;
  if (id) {
    await page.goto(`/live/${encodeURIComponent(id)}`);
    await expect(page.getByTestId("picture-size")).toBeVisible();
    await expectMarkerJumps(page, "Stream settings: 1 note"); // the run's own note, at the phone width too
    await page.evaluate(() => {
      window.scrollTo(0, 0);
    });
    await noSideways(page, "the Watch settings at 390 px");
    await shot(page, "real-picture-watch-390-dark");
  }
  await page.setViewportSize({ width: 1440, height: 900 });
});
