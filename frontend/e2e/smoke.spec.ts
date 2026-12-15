import type { Page } from "@playwright/test";

import { ADMIN_PASSWORD, expect, expectNoSeriousA11yIssues, signIn, test } from "./fixtures";

test.describe.configure({ mode: "serial" });

test("first run opens the setup page, which signs the admin in", async ({ page }) => {
  const code = process.env.OPENSPAN03_SETUP_CODE;
  expect(code, "./x e2e passes the setup code in OPENSPAN03_SETUP_CODE").toBeTruthy();

  // No admin yet: the app goes to the setup page by itself.
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Set up Open-Span-03" })).toBeVisible();
  await expect(page).toHaveURL(/\/setup$/);

  await page.getByLabel("Setup code").fill(code ?? "");
  await page.getByLabel("New password").fill(ADMIN_PASSWORD);
  await page.getByLabel("Repeat the password").fill(ADMIN_PASSWORD);
  await page.getByRole("button", { name: "Set password and sign in" }).click();

  await expect(page.getByRole("heading", { level: 1, name: "Overview" })).toBeVisible();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
});

test("login page has no serious accessibility issues", async ({ page }) => {
  await page.goto("/login");
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await expectNoSeriousA11yIssues(page);
});

test("sign in, use the shell, sign out", async ({ page }) => {
  await signIn(page);

  const nav = page.getByRole("navigation", { name: "Main" });
  for (const label of ["Overview", "Live", "Monitors", "Library", "Templates", "Memory", "Events", "System"]) {
    await expect(nav.getByRole("link", { name: label })).toBeVisible();
  }
  await expect(page.getByRole("link", { name: /^Inference .*Open System$/ })).toBeVisible();
  if (process.env.E2E_TRUTH_CLIP) {
    // ./x e2e and ./x e2e-stack: the fast endpoint is the truth server (tests/truth_server.py).
    // The pill's words shorten below 1360 px: its accessible name is the same at every width.
    await expect(page.getByRole("link", { name: /^Inference ready/ })).toBeVisible({ timeout: 15_000 });
  } else {
    // A run without the test media has no inference server: the pill must not claim it is ready.
    await expect(page.getByRole("link", { name: /^Inference ready/ })).toHaveCount(0);
  }

  await nav.getByRole("link", { name: "System" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "System" })).toBeVisible();
  await expect(page.getByRole("rowheader", { name: "fast", exact: true })).toBeVisible();

  // The session survives a reload (HttpOnly cookie, checked with /auth/me).
  await page.reload();
  await expect(page.getByRole("heading", { level: 1, name: "System" })).toBeVisible();

  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.goto("/events");
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
});

/** Opens /ws/ping from the page; resolves with the first message, or the close code. */
async function pingWebSocket(page: Page): Promise<string | number> {
  return page.evaluate(
    () =>
      new Promise<string | number>((resolve) => {
        const ws = new WebSocket(`${location.origin.replace(/^http/, "ws")}/ws/ping`);
        ws.onopen = () => {
          ws.send("ping");
        };
        ws.onmessage = (event) => {
          resolve(String(event.data));
          ws.close();
        };
        ws.onclose = (event) => {
          resolve(event.code);
        };
      }),
  );
}

test("WebSockets need a session: closed with 4401 without one, answered with one", async ({ page }) => {
  await page.goto("/login");
  expect(await pingWebSocket(page)).toBe(4401);
  await signIn(page);
  expect(await pingWebSocket(page)).toBe("pong");
});

test("shell has no serious accessibility issues, in both themes", async ({ page }) => {
  await signIn(page);
  await expectNoSeriousA11yIssues(page);
  await page.getByRole("button", { name: "Switch to light theme" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await expectNoSeriousA11yIssues(page);
});

test("the shell can be driven with the keyboard", async ({ page }) => {
  await signIn(page);
  await page.keyboard.press("Tab");
  const skip = page.getByRole("link", { name: "Skip to content" });
  await expect(skip).toBeFocused();
  await expect(skip).toBeVisible();
  await page.keyboard.press("Tab");
  await page.keyboard.press("Tab");
  const nav = page.getByRole("navigation", { name: "Main" });
  await expect(nav.getByRole("link", { name: "Overview" })).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(nav.getByRole("link", { name: "Live" })).toBeFocused();
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { level: 1, name: "Monitors" })).toBeVisible();
  await expect(page.locator("main")).toBeFocused();
});
