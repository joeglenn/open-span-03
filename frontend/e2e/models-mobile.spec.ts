import type { Page } from "@playwright/test";

import { TRUTH_CLIP } from "./media";
import { expect, signIn, test } from "./fixtures";
import { dir } from "./shots";

/*
 * Settings > Models at phone widths in Firefox (the browser the owner uses on his phone): no
 * sideways scroll at 390 and 360 px, also with the suggestions open and a test result shown.
 */
test.describe.configure({ mode: "serial" });

const SIZES = [
  { width: 390, height: 844 },
  { width: 360, height: 740 },
] as const;

async function sideways(page: Page): Promise<{ scrollWidth: number; clientWidth: number }> {
  await page.waitForFunction(() => document.getAnimations().length === 0);
  return await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
}

for (const size of SIZES) {
  test(`Models page at ${String(size.width)} px: nothing scrolls sideways`, async ({ page }) => {
    test.skip(!TRUTH_CLIP, "needs the real API of ./x e2e or ./x e2e-stack");
    test.setTimeout(120_000);
    await page.setViewportSize(size);
    await signIn(page);
    await page.goto("/settings/models");
    await expect(page.getByTestId("provider-card")).toHaveCount(5);
    let m = await sideways(page);
    expect(m.scrollWidth, "page as loaded").toBeLessThanOrEqual(m.clientWidth);

    for (const d of await page.locator("details").all()) await d.locator("summary").click();
    m = await sideways(page);
    expect(m.scrollWidth, "every 'How to serve it' open").toBeLessThanOrEqual(m.clientWidth);

    const fast = page.locator('[data-testid="provider-card"][data-role="fast"]');
    await fast.getByRole("button", { name: "Test" }).click();
    await expect(fast.getByTestId("test-result")).toBeVisible({ timeout: 90_000 });
    m = await sideways(page);
    expect(m.scrollWidth, "with a test result").toBeLessThanOrEqual(m.clientWidth);

    if (dir && size.width === 390) {
      await page.evaluate(() => {
        document.documentElement.dataset.theme = "dark";
        window.localStorage.setItem("openspan03-theme", "dark");
      });
      await page.screenshot({ path: `${dir}/real-models-390-dark.png`, fullPage: true });
    }
  });
}
