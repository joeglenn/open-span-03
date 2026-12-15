import { test, type Page } from "@playwright/test";

import { signIn } from "./fixtures";
import { addAsks, HERON_CLIP, MOCK, REAL_MEDIA, restartRun, TRUTH_CLIP, uploadAndWatch, waitForAnalysis } from "./media";

// Review screenshots for the design gate (docs/design/review-checklist.md). Written
// only when OPENSPAN03_REVIEW_DIR is set; they never go into git.
//
// Names say what the picture shows: `real-*` is the real backend with real footage
// uploaded (the committed camera-trap fixture always; a security clip and a camera-trap
// sequence from the bench with OPENSPAN03_REAL_CLIPS); answers come from whatever the fast
// endpoint is (the truth server in the gate, a real model with OPENSPAN03_E2E_FAST_URL on
// `./x e2e-stack`). `mock-*` is the mock Watch API, only for states the backend cannot be
// put in on demand (empty, paused, offline, error, 2 h of data, tracked boxes without a
// perception service), and only in the mock build of `./x e2e`.
const dir = process.env.OPENSPAN03_REVIEW_DIR;
const WIDTHS = [1440, 1024] as const;
const THEMES = ["dark", "light"] as const;

test.skip(!dir, "set OPENSPAN03_REVIEW_DIR to write review screenshots");
test.describe.configure({ mode: "serial" });

/** Screenshot once colour transitions have finished, so nothing is caught half-way. */
async function shot(page: Page, name: string) {
  await page.waitForFunction(() => document.getAnimations().length === 0);
  await page.screenshot({ path: `${dir ?? "."}/${name}.png` });
}

/** Screenshot of the Watch view once its data is in: the viewport, or the whole page. */
async function watchShot(page: Page, name: string, fullPage = false) {
  // From the top, so the sticky header is not caught mid-page.
  await page.evaluate(() => {
    window.scrollTo(0, 0);
  });
  await page.waitForTimeout(800);
  await page.screenshot({ path: `${dir ?? "."}/${name}.png`, fullPage, animations: "disabled" });
}

async function useTheme(page: Page, theme: (typeof THEMES)[number]) {
  await page.addInitScript((value) => {
    window.localStorage.setItem("openspan03-theme", value);
  }, theme);
}

/** The real streams, made once by the first test, then shot in every theme and width. */
const real: { name: string; id: string }[] = [];

const SECURITY_ASKS = [
  "Is there a person in the frame?",
  "How many people are visible?",
  "Is there a car in the frame?",
  "How many cars are visible?",
  "Is there a bicycle in the frame?",
  "Is anyone running?",
  "Is a door open?",
  "Is it dark outside?",
];

test("real streams: upload real footage and add asks", async ({ page }) => {
  test.skip(!TRUTH_CLIP, "needs the real API of ./x e2e or ./x e2e-stack");
  test.setTimeout(600_000);
  await page.setViewportSize({ width: 1440, height: 900 });
  await signIn(page);
  const heron = await uploadAndWatch(page, HERON_CLIP, "Heron, camera trap");
  await addAsks(page, heron, ["Is there a bird in the frame?", "How many birds are visible?"]);
  real.push({ name: "heron", id: heron });
  if (REAL_MEDIA) {
    const security = await uploadAndWatch(page, `${REAL_MEDIA}/security.mp4`, "Road camera");
    await addAsks(page, security, SECURITY_ASKS);
    real.push({ name: "security-8asks", id: security });
    const wildlife = await uploadAndWatch(page, `${REAL_MEDIA}/wildlife.mov`, "Camera trap, forest");
    await addAsks(page, wildlife, ["Is there an animal in the frame?", "How many animals are visible?"]);
    real.push({ name: "wildlife", id: wildlife });
  }
  // Every ask over the whole clip: analyse each file once more with all its asks.
  for (const stream of real) {
    await waitForAnalysis(page, stream.id, 1);
    await restartRun(page, stream.id);
  }
  for (const stream of real) await waitForAnalysis(page, stream.id, 5_000);
});

for (const theme of THEMES) {
  for (const width of WIDTHS) {
    test(`screens, ${theme}, ${String(width)}`, async ({ page }) => {
      test.setTimeout(300_000);
      await useTheme(page, theme);
      await page.setViewportSize({ width, height: width === 1440 ? 900 : 768 });
      const suffix = `${theme}-${String(width)}`;

      await page.goto("/login");
      await page.getByRole("heading", { name: "Sign in" }).waitFor();
      await shot(page, `real-login-${suffix}`);

      await page.goto("/setup");
      await page.getByRole("heading", { name: "Set up Open-Span-03" }).waitFor();
      await page.getByRole("button", { name: "Set password and sign in" }).click();
      await shot(page, `real-setup-errors-${suffix}`);

      await signIn(page);
      await page.getByRole("link", { name: /^Inference .*Open System$/ }).waitFor();

      await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "System" }).click();
      await page.getByRole("rowheader", { name: "fast", exact: true }).waitFor();
      await shot(page, `real-shell-system-${suffix}`);

      await page.keyboard.press("Tab");
      await page.keyboard.press("Tab");
      await page.keyboard.press("Tab");
      await shot(page, `real-shell-focus-${suffix}`);

      // Real footage on the real backend.
      for (const stream of real) {
        await page.goto(`/live/${encodeURIComponent(stream.id)}`);
        await page.getByRole("article").first().waitFor({ timeout: 20_000 });
        await page.getByTestId(/^ribbon-track-/).first().waitFor();
        await page.waitForTimeout(2_500);
        await watchShot(page, `real-watch-${stream.name}-${suffix}`);
        if (stream.name === "security-8asks") await watchShot(page, `real-watch-${stream.name}-fullpage-${suffix}`, true);
      }
      const first = real[0];
      if (first) {
        await page.goto(`/live/${encodeURIComponent(first.id)}`);
        await page.getByRole("textbox", { name: "Ask anything about this stream" }).fill("How many herons are standing in the water?");
        await page.keyboard.press("Enter");
        await page.getByTestId("ask-preview-line").waitFor();
        await watchShot(page, `real-watch-preview-${suffix}`);
        await page.getByRole("button", { name: "Advanced…" }).click();
        await page.getByRole("dialog", { name: "New ask: Advanced" }).waitFor();
        await watchShot(page, `real-watch-advanced-${suffix}`);
        await page.keyboard.press("Escape");
      }

      await page.goto("/library");
      await page.getByRole("heading", { level: 1, name: "Library" }).waitFor();
      await page.waitForTimeout(800);
      await watchShot(page, `real-library-${suffix}`);

      if (MOCK) {
        // States the backend cannot be put in on demand, on the mock Watch API.
        await page.goto("/live?mock=default");
        await page.getByRole("article", { name: "Is there a person?" }).waitFor();
        await page.waitForTimeout(3000);
        await watchShot(page, `mock-watch-tracked-boxes-${suffix}`);

        for (const [scenario, ready] of [
          ["empty", page.getByText("Nothing is being watched yet")],
          ["paused", page.getByText("Inference is unavailable")],
          ["offline", page.getByTestId("banner-offline")],
          ["error", page.getByRole("button", { name: "Try again" })],
        ] as const) {
          await page.goto(`/live?mock=${scenario}`);
          await ready.waitFor({ timeout: 10_000 });
          await watchShot(page, `mock-watch-${scenario}-${suffix}`);
        }

        await page.goto("/live?mock=long&window=7200");
        await page.getByTestId(/^ribbon-track-/).nth(7).waitFor({ timeout: 15_000 });
        await page.getByRole("button", { name: "Show the whole run" }).click();
        await page.waitForTimeout(1500);
        await watchShot(page, `mock-watch-ribbon-2h-${suffix}`);
      }

      await page.getByRole("button", { name: "Sign out" }).click();
      await page.getByRole("heading", { name: "Sign in" }).waitFor();
    });
  }
}
