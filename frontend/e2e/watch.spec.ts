import { expect, expectNoSeriousA11yIssues, signIn, test } from "./fixtures";
import { shotAll } from "./shots";
import { addAsks, HERON_CLIP, MOCK, REAL_MEDIA, restartRun, TRUTH_CLIP, uploadAndWatch, waitForAnalysis } from "./media";

// The Watch view on the real API: `./x e2e` (dev images) and `./x e2e-stack` (production
// images behind Caddy) both put the truth server (backend/tests/truth_server.py) behind
// the fast endpoint and generate a clip (E2E_TRUTH_CLIP: a red square from 2 s to 6 s,
// white boxes); the real-clip tests upload the committed camera-trap fixture and, with
// OPENSPAN03_REAL_CLIPS, real bench footage (E2E_REAL_MEDIA). The mock tests force states
// of the mock Watch API with `?mock=`; only `./x e2e` builds it (E2E_MOCK=1), and the
// production images are checked not to have it.

test.describe.configure({ mode: "serial" });

const NEEDS_MOCK = "needs the mock build of ./x e2e (production images have no mock)";

test("upload the truth clip, add an ask: preview, the media is served, the ribbon fills, the event is listed", async ({ page }) => {
  test.skip(!TRUTH_CLIP, "needs the truth server and clip of ./x e2e or ./x e2e-stack");
  test.setTimeout(90_000);
  await signIn(page);
  await uploadAndWatch(page, TRUTH_CLIP ?? "");
  await expect(page.getByText("No asks yet")).toBeVisible();
  const stage = page.getByTestId("video-stage");
  const video = stage.locator("video");
  await expect(video).toHaveCount(1);
  // The test browser has no decoder for this MPEG-4 file, so check what it is served:
  // the uploaded file, by byte range, behind the session.
  const src = await video.evaluate((v) => (v as HTMLVideoElement).currentSrc || (v as HTMLVideoElement).src);
  expect(src).toMatch(/\/api\/v1\/streams\/[^/]+\/media$/);
  const media = await page.request.get(src, { headers: { Range: "bytes=0-1023" } });
  expect(media.status()).toBe(206);
  expect(media.headers()["content-type"]).toBe("video/mp4");
  expect((await media.body()).length).toBe(1024);

  const question = "Is there a red square in the frame?";
  await page.getByRole("textbox", { name: "Ask anything about this stream" }).fill(question);
  await page.getByRole("button", { name: "Preview" }).click();
  await expect(page.getByTestId("ask-preview-line")).toHaveText("Yes/No · checks 2x/s · cannot locate 'red square' (no perception service)");
  await page.getByRole("button", { name: "Save ask" }).click();

  const card = page.getByRole("article", { name: question });
  await expect(card).toBeVisible();
  const track = page.getByTestId(/^ribbon-track-/).filter({ hasText: question });
  await expect
    .poll(async () => Number(await track.getAttribute("data-decisions")), { timeout: 30_000 })
    .toBeGreaterThan(5);
  const events = page.getByRole("list", { name: "Events, newest first" });
  await expect(events.getByRole("button", { name: /Is there a red square in the frame\? changed, now yes/i })).toBeVisible({
    timeout: 30_000,
  });
  // A file the browser cannot play shows the frames the analysis used instead.
  await expect(stage).toHaveAttribute("data-source", "frames-fallback");
  await expect(stage.locator("img")).toHaveJSProperty("complete", true);
  // A file is not live footage: no LIVE badge.
  await expect(page.getByTestId("live-badge")).toHaveCount(0);
  await expectNoSeriousA11yIssues(page);
});

test("a real camera-trap clip uploads, plays and fills the ribbon", async ({ page }) => {
  test.skip(!TRUTH_CLIP, "needs the real API of ./x e2e or ./x e2e-stack");
  test.setTimeout(90_000);
  await signIn(page);
  await uploadAndWatch(page, HERON_CLIP);
  const video = page.getByTestId("video-stage").locator("video");
  await expect
    .poll(async () => video.evaluate((v) => [(v as HTMLVideoElement).readyState >= 2, (v as HTMLVideoElement).videoWidth]), {
      timeout: 15_000,
    })
    .toEqual([true, 640]);
  await video.evaluate(async (v) => {
    const el = v as HTMLVideoElement;
    el.muted = true;
    await el.play();
  });
  await expect.poll(async () => video.evaluate((v) => (v as HTMLVideoElement).currentTime), { timeout: 10_000 }).toBeGreaterThan(0.5);
  await expect(page.getByTestId("video-stage")).toHaveAttribute("data-source", "video");

  const question = "Is there an animal in the frame?";
  await page.getByRole("textbox", { name: "Ask anything about this stream" }).fill(question);
  await page.getByRole("button", { name: "Preview" }).click();
  await expect(page.getByTestId("ask-preview-line")).toContainText("Yes/No");
  await page.getByRole("button", { name: "Save ask" }).click();
  const track = page.getByTestId(/^ribbon-track-/).filter({ hasText: question });
  await expect
    .poll(async () => Number(await track.getAttribute("data-decisions")), { timeout: 30_000 })
    .toBeGreaterThan(5);
});

for (const [file, label, questions] of [
  ["security.mp4", "security camera (H.264)", ["Is there a person in the frame?", "How many cars are visible?"]],
  ["wildlife.mov", "camera-trap sequence (MPEG-4)", ["Is there an animal in the frame?", "How many animals are visible?"]],
] as const) {
  test(`real bench footage, ${label}: uploads, is analysed, and shows its frames`, async ({ page }) => {
    test.skip(!REAL_MEDIA, "set OPENSPAN03_REAL_CLIPS to the bench directory");
    test.setTimeout(240_000);
    await signIn(page);
    const streamId = await uploadAndWatch(page, `${REAL_MEDIA ?? ""}/${file}`);
    await addAsks(page, streamId, [...questions]);
    await restartRun(page, streamId);
    await waitForAnalysis(page, streamId, 4_000);
    await page.reload();
    // A few decisions per ask (the camera-trap sequence is 6 s of three held photos, and
    // a count ask checks once a second).
    for (const q of questions) {
      const track = page.getByTestId(/^ribbon-track-/).filter({ hasText: q });
      await expect.poll(async () => Number(await track.getAttribute("data-decisions")), { timeout: 30_000 }).toBeGreaterThanOrEqual(3);
    }
    // The stage shows a picture: the video when the browser can decode it, else the
    // analysis frames (Chromium builds without H.264 or MPEG-4 part 2 decoders).
    const stage = page.getByTestId("video-stage");
    await expect
      .poll(
        async () =>
          stage.evaluate((el) => {
            const video = el.querySelector("video");
            const img = el.querySelector("img");
            if (el.getAttribute("data-source") === "frames-fallback") return Boolean(img?.complete && img.naturalWidth > 0);
            return Boolean(video && video.readyState >= 2 && video.videoWidth > 0);
          }),
        { timeout: 15_000 },
      )
      .toBe(true);
  });
}

test("a production build ignores ?mock=: the page shows the real API", async ({ page }) => {
  test.skip(MOCK, "checks the production images of ./x e2e-stack");
  await signIn(page);
  await page.goto("/live?mock=default");
  await expect(page.getByRole("heading", { level: 1, name: "Live" })).toBeVisible();
  // The real streams of this stack (uploaded above), not the mock's demo stream.
  const picker = page.getByLabel("Stream", { exact: true });
  await expect(picker).toBeVisible({ timeout: 15_000 });
  await expect(picker.locator("option", { hasText: "camera_trap_heron" })).toHaveCount(1);
  await expect(picker.locator("option", { hasText: "Street corner (demo)" })).toHaveCount(0);
  await expect(page.getByTestId("mock-banner")).toHaveCount(0);
  await expect(page.getByRole("article", { name: "Are the street lights on?" })).toHaveCount(0);
});

test("keyboard: Shift+1-9 toggle asks, bare digits do not, brackets zoom, space pauses", async ({ page }) => {
  test.skip(!MOCK, NEEDS_MOCK);
  await signIn(page);
  await page.goto("/live?mock=default");
  await expect(page.getByTestId("mock-banner")).toBeVisible();
  const first = page.getByRole("article", { name: "Is there a person?" });
  await expect(first).toBeVisible();
  await page.keyboard.press("1");
  await page.waitForTimeout(300);
  await expect(first.getByText("Off", { exact: true })).toHaveCount(0);
  await page.keyboard.press("Shift+Digit1");
  await expect(first.getByText("Off", { exact: true })).toBeVisible();
  await page.keyboard.press("Shift+Digit1");
  await expect(first.getByText("Off", { exact: true })).toHaveCount(0);

  const range = page.getByTestId("ribbon-range");
  const before = await range.textContent();
  await page.keyboard.press("]");
  await expect(range).not.toHaveText(before ?? "");
  const zoomedIn = await range.textContent();
  await page.keyboard.press("[");
  await expect(range).not.toHaveText(zoomedIn ?? "");

  await page.keyboard.press(" ");
  await expect(page.getByTestId("video-stage").getByText("Paused", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Live" }).click();
  // The mock stream is a live source; the badge also needs the real fast endpoint ready.
  await expect(page.getByTestId("live-badge")).toBeVisible({ timeout: 20_000 });
});

test("the Advanced drawer edits every field and checks the cadence", async ({ page }) => {
  test.skip(!MOCK, NEEDS_MOCK);
  await signIn(page);
  await page.goto("/live?mock=default");
  await page.getByRole("textbox", { name: "Ask anything about this stream" }).fill("How many animals?");
  await page.keyboard.press("Enter");
  await page.getByRole("button", { name: "Advanced…" }).click();
  const drawer = page.getByRole("dialog", { name: "New ask: Advanced" });
  await expect(drawer).toBeVisible();
  await drawer.getByLabel("Checks per second").fill("9");
  await drawer.getByRole("button", { name: "Save ask" }).click();
  await expect(drawer.getByText("Use 0.2 to 5 checks per second.")).toBeVisible();
  await expectNoSeriousA11yIssues(page);
  await drawer.getByLabel("Checks per second").fill("0.5");
  await drawer.getByRole("button", { name: "Save ask" }).click();
  await expect(drawer).toBeHidden();
  await expect(page.getByRole("article", { name: "How many animals?" })).toBeVisible();
});

test("the unknown state (mock): 'no clear reading for N s' on the card, not an error", async ({ page }) => {
  test.skip(!MOCK, NEEDS_MOCK);
  await signIn(page);
  await page.goto("/live?mock=unknown");
  const chip = page.getByTestId("no-reading").first();
  await expect(chip).toBeVisible({ timeout: 20_000 });
  await expect(chip).toHaveText(/^No clear reading for \d+ s$/);
  await expect(page.getByRole("alert")).toHaveCount(0);
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "mock-watch-unknown-state");
});

test("the ask drawer's debounce settings (mock): sensitivity, exit delay, raw numbers", async ({ page }) => {
  test.skip(!MOCK, NEEDS_MOCK);
  await signIn(page);
  await page.goto("/live?mock=default");
  await page.getByRole("textbox", { name: "Ask anything about this stream" }).fill("Is there a person?");
  await page.keyboard.press("Enter");
  await page.getByRole("button", { name: "Advanced…" }).click();
  const drawer = page.getByRole("dialog", { name: "New ask: Advanced" });
  const settings = drawer.getByTestId("debounce-settings");
  await expect(settings.getByLabel("Sensitivity")).toHaveValue("responsive");
  await expect(settings.getByLabel("Switch off after (seconds)")).toHaveValue("4.5");
  await expect(settings.getByLabel("No clear reading after (seconds)")).toHaveValue("10");
  await settings.getByText("The raw numbers").click();
  await expect(settings.getByText(/Beat counts are not sent/)).toBeVisible();
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "mock-ask-drawer-debounce");
});

test("library (mock): upload a file and watch it", async ({ page }) => {
  test.skip(!MOCK, NEEDS_MOCK);
  await signIn(page);
  await page.goto("/live?mock=default");
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Library" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Library" })).toBeVisible();
  await page.getByLabel("Video file", { exact: true }).setInputFiles({ name: "loading dock.mp4", mimeType: "video/mp4", buffer: Buffer.from("not a real video") });
  await page.getByRole("button", { name: "Upload and watch" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Live" })).toBeVisible();
  await expect(page.getByText("No asks yet")).toBeVisible();
  await expectNoSeriousA11yIssues(page);
});

test("8 asks: the ribbon stays above the fold and the overlay chips stay on one row", async ({ page }) => {
  test.skip(!MOCK, NEEDS_MOCK);
  await signIn(page);
  for (const [width, height] of [
    [1440, 900],
    [1024, 768],
  ] as const) {
    await page.setViewportSize({ width, height });
    await page.goto("/live?mock=long");
    const tracks = page.getByTestId(/^ribbon-track-/);
    await expect(tracks).toHaveCount(8, { timeout: 15_000 });
    // The ribbon starts on screen, above the events, with the 8 asks beside it.
    const ribbon = page.getByRole("heading", { name: "Decision ribbon" });
    const events = page.getByRole("heading", { name: "Events" });
    const r = await ribbon.boundingBox();
    const e = await events.boundingBox();
    expect(r && r.y + r.height).toBeLessThan(height);
    expect(r && e && r.y < e.y).toBe(true);
    // Overlay toggles: one row (same top for all), the rest behind "More".
    const chips = page.getByRole("list", { name: "Show overlay for" }).getByRole("listitem");
    const tops = new Set(await chips.evaluateAll((els) => els.map((el) => Math.round(el.getBoundingClientRect().top))));
    expect(tops.size).toBe(1);
    await expect(page.getByRole("button", { name: /more overlays/ })).toBeVisible();
  }
});

for (const scenario of ["default", "empty", "paused", "offline", "error"] as const) {
  test(`watch view (${scenario}) has no serious accessibility issues, in both themes`, async ({ page }) => {
    test.skip(!MOCK, NEEDS_MOCK);
    await signIn(page);
    await page.goto(`/live?mock=${scenario}`);
    const ready = {
      default: page.getByRole("article", { name: "Is there a person?" }),
      empty: page.getByText("Nothing is being watched yet"),
      paused: page.getByText("Inference is unavailable"),
      offline: page.getByTestId("banner-offline"),
      error: page.getByRole("button", { name: "Try again" }),
    }[scenario];
    await expect(ready).toBeVisible({ timeout: 10_000 });
    await expectNoSeriousA11yIssues(page);
    await page.getByRole("button", { name: "Switch to light theme" }).click();
    await expectNoSeriousA11yIssues(page);
  });
}

test("ribbon stays smooth with 2 h of data for 8 asks", async ({ page }) => {
  test.skip(!MOCK, NEEDS_MOCK);
  test.setTimeout(120_000);
  await page.setViewportSize({ width: 1440, height: 900 });
  await signIn(page);
  await page.goto("/live?mock=long&window=7200");
  const tracks = page.getByTestId(/^ribbon-track-/);
  await expect(tracks).toHaveCount(8, { timeout: 15_000 });
  await expect
    .poll(async () => Number(await tracks.first().getAttribute("data-decisions")), { timeout: 20_000 })
    .toBeGreaterThan(35_000); // full: the oldest 1/64 drops out in one go
  await page.getByRole("button", { name: "Show the whole run" }).click();
  await expect(page.getByTestId("ribbon-range")).toHaveText(/^00:00 – 2:00:/);

  // Hover across the ribbon: every move redraws a frame (hover line and tooltip).
  const canvas = page.getByTestId("ribbon-canvas");
  const box = await canvas.boundingBox();
  if (!box) throw new Error("no ribbon");
  for (let i = 0; i < 150; i++) {
    await page.mouse.move(box.x + 2 + ((box.width - 4) * i) / 150, box.y + box.height / 2);
  }
  // Zoom in and out around the pointer, a few frames each.
  for (let i = 0; i < 20; i++) await page.mouse.wheel(0, i < 10 ? -120 : 120);
  await page.waitForTimeout(300);
  const stats = await canvas.evaluate((el) => Object.fromEntries(Object.entries((el as HTMLCanvasElement).dataset)));
  console.log(
    `ribbon-perf draw (2 h x 5 Hz x 8 asks, ${Math.round(box.width)} px): all frames p95 ${stats.frameP95} ms, max ${stats.frameMax} ms (${stats.frames} frames); ` +
      `frames that rebinned p95 ${stats.fullP95} ms, max ${stats.fullMax} ms (${stats.fulls} frames), of which binning p95 ${stats.binP95} ms, max ${stats.binMax} ms`,
  );
  expect(Number(stats.frames)).toBeGreaterThan(50);
  expect(Number(stats.fulls)).toBeGreaterThan(10);
  // 8 ms per frame on the main thread is the budget (above it, binning moves to a worker).
  // Wall-clock budgets only hold on a quiet machine, so they are enforced with
  // OPENSPAN03_PERF_STRICT=1 (`OPENSPAN03_PERF_STRICT=1 ./x e2e -g "ribbon stays smooth"`).
  // Without it the test still fails on a gross regression.
  const strict = process.env.OPENSPAN03_PERF_STRICT === "1";
  expect(Number(stats.frameP95)).toBeLessThan(strict ? 8 : 40);
  expect(Number(stats.fullP95)).toBeLessThan(strict ? 16 : 80);
});
