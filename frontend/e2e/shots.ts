import { expect, type Page } from "@playwright/test";

/*
 * Review screenshots (docs/design/review-checklist.md): written only when
 * OPENSPAN03_REVIEW_DIR is set, in dark and light at 1440 and 1024 px. `real-*` names are
 * the real backend with real footage; `mock-*` names are states the stack cannot be put
 * in (a response faked by the test, or the mock Watch API). Answers on the e2e stack come
 * from the truth server, not a model: see the README the review run writes next to them.
 */
export const dir = process.env.OPENSPAN03_REVIEW_DIR;

export const COMBOS = [
  ["dark", 1440],
  ["dark", 1024],
  ["light", 1440],
  ["light", 1024],
] as const;

export async function setTheme(page: Page, theme: "dark" | "light") {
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

/** The current screen in every theme and width (no reload: the state stays). */
export async function shotAll(page: Page, name: string, fullPage = false, prepare?: () => Promise<void>) {
  if (!dir) return;
  for (const [theme, width] of COMBOS) {
    await page.setViewportSize({ width, height: width === 1440 ? 900 : 768 });
    await setTheme(page, theme);
    // From the top, so the sticky header does not cover a title.
    await page.evaluate(() => {
      window.scrollTo(0, 0);
    });
    await prepare?.();
    await page.waitForTimeout(400);
    await page.waitForFunction(() => document.getAnimations().length === 0);
    await page.screenshot({ path: `${dir}/${name}-${theme}-${String(width)}.png`, fullPage, animations: "disabled" });
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  await setTheme(page, "dark");
}
