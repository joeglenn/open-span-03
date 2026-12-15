import { expect, expectNoSeriousA11yIssues, signIn, test } from "./fixtures";
import { shotAll } from "./shots";

/*
 * A fresh install, on the real backend, before any other spec has made a stream (this file
 * runs right after smoke.spec.ts, in the same project): the Overview's three steps and the
 * onboarding empty states of Library, Monitors, Events and Memory.
 */
test.describe.configure({ mode: "serial" });

test("a fresh install: the Overview onboards in three steps", async ({ page }) => {
  await signIn(page);
  const steps = page.getByTestId("onboarding-step");
  await expect(steps).toHaveCount(3);
  await expect(steps.nth(0).getByRole("link", { name: "Open System" })).toHaveAttribute("href", "/system");
  await expect(steps.nth(1).getByRole("link", { name: "Open the demo clips" })).toHaveAttribute("href", "/templates#demo-clips");
  await expect(steps.nth(2).getByRole("link", { name: "Upload a video" })).toHaveAttribute("href", "/library");
  // Step 1 says what the real fast endpoint is doing.
  await expect(steps.nth(0).getByText(/Fast endpoint: /)).toBeVisible();
  await expect(page.getByTestId("overview-endpoints")).toBeVisible();
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "real-overview-fresh", true);
  // Step 2 leads to the gallery.
  await steps.nth(1).getByRole("link", { name: "Open the demo clips" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Templates" })).toBeVisible();
});

for (const [path, title, shot] of [
  ["/library", "The library is empty", "real-library-empty"],
  ["/monitors", "No monitors yet", "real-monitors-empty"],
  ["/events", "No events", "real-events-empty"],
  ["/memory", "Search what was seen", "real-memory-empty"],
] as const) {
  test(`${path}: the onboarding empty state names what appears and offers a demo clip`, async ({ page }) => {
    await signIn(page);
    await page.goto(path);
    const empty = page.getByTestId("onboarding-empty");
    await expect(empty.getByText(title)).toBeVisible();
    await expect(empty.getByRole("link", { name: "Try a demo clip" })).toHaveAttribute("href", "/templates#demo-clips");
    await expectNoSeriousA11yIssues(page);
    await shotAll(page, shot);
  });
}
