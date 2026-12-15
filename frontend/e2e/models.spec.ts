import { addAsks, TRUTH_CLIP, uploadAndWatch, waitForAnalysis } from "./media";
import { expect, expectNoSeriousA11yIssues, signIn, test } from "./fixtures";
import { dir, setTheme } from "./shots";

/*
 * Settings > Models on the real backend. The fast model of this stack is the truth server (a
 * stand-in, not a model), reached through OPENSPAN03_FAST_URL: the test calls it from the page,
 * saves its address over the environment's, sees a stream run on the saved value, and goes back
 * to the environment. Screenshots (OPENSPAN03_REVIEW_DIR): answers come from the stand-in, so they
 * are layout evidence only.
 */
test.describe.configure({ mode: "serial" });

const card = (page: import("@playwright/test").Page, role: string) =>
  page.locator(`[data-testid="provider-card"][data-role="${role}"]`);

test("test the fast server, save its address, run a stream on it, go back to the environment", async ({ page }) => {
  test.skip(!TRUTH_CLIP, "needs the truth server and clip of ./x e2e or ./x e2e-stack");
  test.setTimeout(180_000);
  await signIn(page);
  await page.getByRole("link", { name: "Settings" }).click();
  await page.getByRole("navigation", { name: "Settings sections" }).getByRole("link", { name: "Models" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
  await expect(page.getByTestId("provider-card")).toHaveCount(5);

  const fast = card(page, "fast");
  await expect(fast.getByTestId("source")).toContainText("environment");
  await expect(fast.getByTestId("state-chip")).toHaveText("Ready", { timeout: 30_000 });
  const stand = await fast.getByLabel("Address").inputValue();
  expect(stand).toMatch(/^http:\/\//);

  // A wrong address fails in words, with a code and one sentence, and saves nothing.
  const deep = card(page, "deep");
  await deep.getByLabel("Address").fill("http://127.0.0.1:1");
  await deep.getByRole("button", { name: "Test" }).click();
  await expect(deep.getByTestId("test-failure")).toContainText("unreachable", { timeout: 30_000 });
  await expect(deep.getByTestId("test-failure")).toContainText("Nothing answered at this address");
  await deep.getByLabel("Address").fill("");

  // The stand-in server: the test call reaches it and a picture is accepted.
  await fast.getByLabel("Address").fill(`${stand}/v1/`);
  await fast.getByRole("button", { name: "Test" }).click();
  const result = fast.getByTestId("test-result");
  await expect(result).toHaveAttribute("data-ok", "true", { timeout: 90_000 });
  await expect(result).toContainText("The server accepted a picture");
  await expect(result.getByTestId("test-kind")).toContainText("untested, unsupported");
  await expectNoSeriousA11yIssues(page);
  if (dir) {
    await setTheme(page, "dark");
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.screenshot({ path: `${dir}/real-models-1440-dark.png`, fullPage: true });
  }

  // Save: it is used at once and kept across a reload.
  await fast.getByRole("button", { name: "Save" }).click();
  await expect(fast.getByTestId("saved-note")).toBeVisible();
  await expect(fast.getByTestId("source")).toContainText("Saved here");
  await expect(fast.getByLabel("Address")).toHaveValue(stand);
  await page.reload();
  await expect(card(page, "fast").getByTestId("source")).toContainText("Saved here");

  // A stream runs on the saved provider.
  await uploadAndWatch(page, TRUTH_CLIP ?? "", "models e2e clip");
  const streamId = decodeURIComponent(new URL(page.url()).pathname.split("/").pop() ?? "");
  await addAsks(page, streamId, ["Is there a red square in the frame?"]);
  await waitForAnalysis(page, streamId, 4000);
  const run = await page.evaluate(async (id) => {
    const r = await fetch(`/api/v1/streams/${encodeURIComponent(id)}/status`);
    return (await r.json()) as { state: string; head_ms: number };
  }, streamId);
  expect(run.state).not.toBe("failed");
  expect(run.head_ms).toBeGreaterThanOrEqual(4000);

  // Back to the environment.
  await page.goto("/settings/models");
  await card(page, "fast").getByRole("button", { name: "Reset to environment" }).click();
  await expect(card(page, "fast").getByTestId("source")).toContainText("environment");
});

test("a read-only token sees the providers without any key and cannot change them", async ({ page, request }) => {
  test.skip(!TRUTH_CLIP, "needs the real API of ./x e2e or ./x e2e-stack");
  await signIn(page);
  const created = await page.request.post("/api/v1/tokens", { data: { name: "models e2e read-only", scope: "read" } });
  expect(created.status()).toBe(201);
  const made = (await created.json()) as { token: string; id: string };
  const token = made.token;
  const headers = { Authorization: `Bearer ${token}` };
  const listed = await request.get("/api/v1/providers", { headers });
  expect(listed.status()).toBe(200);
  expect(JSON.stringify(await listed.json())).not.toMatch(/"key"/);
  const put = await request.put("/api/v1/providers/deep", { headers, data: { url: "http://127.0.0.1:1" } });
  expect(put.status()).toBe(403);
  const test_ = await request.post("/api/v1/providers/deep/test", { headers, data: { url: "http://127.0.0.1:1" } });
  expect(test_.status()).toBe(403);
  // Leave nothing behind: the other specs expect a stack without tokens.
  const removed = await page.request.delete(`/api/v1/tokens/${made.id}`);
  expect(removed.status()).toBe(204);
});
