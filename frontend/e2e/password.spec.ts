import { shotAll } from "./shots";
import { expect, signIn, test, ADMIN_PASSWORD } from "./fixtures";

/*
 * Password change on the real backend, with a second browser context as the "other session"
 * and an API token: a wrong current password stays signed in; a successful change keeps this
 * session and the API tokens and signs out every other session. The password is put back at
 * the end (the other specs sign in with it).
 */
test.describe.configure({ mode: "serial" });

const NEXT = "e2e only: a different calm room";

test("password change: wrong current stays signed in; success ends other sessions, keeps tokens", async ({ browser, baseURL }) => {
  test.setTimeout(180_000);
  const here = await browser.newContext({ baseURL: baseURL ?? "" });
  const other = await browser.newContext({ baseURL: baseURL ?? "" });
  const fresh = await browser.newContext({ baseURL: baseURL ?? "" });
  const page = await here.newPage();
  const otherPage = await other.newPage();
  const status = async (ctx: typeof here, path: string, headers: Record<string, string> = {}) => (await ctx.request.get(path, { headers })).status();
  let tokenId = "";
  try {
    await signIn(page);
    await signIn(otherPage);
    expect(await status(other, "/api/v1/auth/me")).toBe(200);

    // An API token made while both sessions are valid.
    const made = await page.evaluate(async () => {
      const r = await fetch("/api/v1/tokens", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name: "password e2e" }) });
      return { status: r.status, body: (await r.json()) as { id: string; token: string } };
    });
    expect(made.status).toBe(201);
    tokenId = made.body.id;
    const bearer = { Authorization: `Bearer ${made.body.token}` };
    expect(await status(fresh, "/api/v1/auth/me", bearer)).toBe(200);

    // Settings: a wrong current password is shown at its field and the session stays.
    await page.goto("/settings");
    const form = page.getByRole("form", { name: "Change password" });
    await form.getByLabel("Current password").fill("not the password at all");
    await form.getByLabel("New password", { exact: true }).fill(NEXT);
    await form.getByLabel("Repeat the new password").fill(NEXT);
    await form.getByRole("button", { name: "Change password" }).click();
    await expect(form.getByText("That is not your current password.")).toBeVisible();
    await shotAll(page, "real-settings-password-wrong-current", true);
    expect(await status(here, "/api/v1/auth/me")).toBe(200);
    await page.reload();
    await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();

    // The server's rule, at the new-password field.
    await form.getByLabel("Current password").fill(ADMIN_PASSWORD);
    await form.getByLabel("New password", { exact: true }).fill("short");
    await form.getByLabel("Repeat the new password").fill("short");
    await form.getByRole("button", { name: "Change password" }).click();
    await expect(form.getByText(/must have \d+ to \d+ characters/i)).toBeVisible();
    await shotAll(page, "real-settings-password-rule", true);

    // Success.
    await form.getByLabel("Current password").fill(ADMIN_PASSWORD);
    await form.getByLabel("New password", { exact: true }).fill(NEXT);
    await form.getByLabel("Repeat the new password").fill(NEXT);
    await form.getByRole("button", { name: "Change password" }).click();
    await expect(page.getByTestId("password-changed")).toContainText("Other sessions were signed out; API tokens stay valid");
    await shotAll(page, "real-settings-password-changed", true);
    // This session, the token: valid. The other browser session: ended.
    expect(await status(here, "/api/v1/auth/me")).toBe(200);
    expect(await status(fresh, "/api/v1/auth/me", bearer)).toBe(200);
    expect(await status(other, "/api/v1/auth/me")).toBe(401);
    await otherPage.goto("/events");
    await expect(otherPage).toHaveURL(/\/login/);
    // A token cannot change the password (403).
    const viaToken = await fresh.request.post("/api/v1/auth/password", { headers: bearer, data: { current_password: NEXT, new_password: ADMIN_PASSWORD } });
    expect(viaToken.status()).toBe(403);
    // The old password no longer signs in, the new one does.
    const old = await fresh.request.post("/api/v1/auth/login", { data: { username: "admin", password: ADMIN_PASSWORD } });
    expect(old.status()).toBe(401);
    const fresh2 = await fresh.request.post("/api/v1/auth/login", { data: { username: "admin", password: NEXT } });
    expect(fresh2.status()).toBe(200);

    // Put it back.
    await form.getByLabel("Current password").fill(NEXT);
    await form.getByLabel("New password", { exact: true }).fill(ADMIN_PASSWORD);
    await form.getByLabel("Repeat the new password").fill(ADMIN_PASSWORD);
    await form.getByRole("button", { name: "Change password" }).click();
    await expect(page.getByTestId("password-changed")).toBeVisible();
  } finally {
    if (tokenId) await page.request.delete(`/api/v1/tokens/${encodeURIComponent(tokenId)}`).catch(() => undefined);
    await here.close();
    await other.close();
    await fresh.close();
  }
});
