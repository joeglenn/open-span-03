import { expect, signIn, test } from "./fixtures";

// On a plain-HTTP address that is not localhost the browser refuses camera and screen
// capture: the app explains that instead of failing (the deployed app's HTTPS address
// is a secure context; the LAN address over HTTP is not).
test("browser capture explains that it needs HTTPS or localhost", async ({ page }) => {
  await signIn(page);
  await page.goto("/live");
  expect(await page.evaluate(() => window.isSecureContext)).toBe(false);
  await page.getByRole("button", { name: "Use webcam" }).first().click();
  await expect(page.getByTestId("capture-unavailable").first()).toContainText("HTTPS or from localhost");
  await page.getByRole("button", { name: "Share screen" }).first().click();
  await expect(page.getByTestId("capture-unavailable").first()).toContainText("https://");
});
