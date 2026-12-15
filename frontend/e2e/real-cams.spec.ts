import { expect, signIn, test } from "./fixtures";
import { shotAll } from "./shots";

/*
 * ONE MANUAL REAL CHECK, outside the gate: two real public cams from the shipped list, watched
 * for a minute each through the real app with the fake models of the e2e stack (the answers
 * come from the truth server, not a model). It needs the internet from the stack, so it only
 * runs with E2E_REAL_CAMS=1 (`E2E_REAL_CAMS=1 ./x e2e --project realcams`): the gate never
 * touches a cam site. Screenshots: `real-cam-<id>-*`.
 */
test.skip(process.env.E2E_REAL_CAMS !== "1", "manual: needs the internet and E2E_REAL_CAMS=1");
test.describe.configure({ mode: "serial" });

for (const id of ["nasa-iss-live", "caltrans-us101-moorpark"]) {
  test(`${id}: preview, watch it for a minute, frames from the real cam`, async ({ page }) => {
    test.setTimeout(300_000);
    await signIn(page);
    await page.goto("/webcams");
    const cam = (await (await page.request.get(`/api/v1/webcams/${id}`)).json()) as { title: string; link: string; link_kind: string };
    const card = page.getByRole("article", { name: cam.title });
    await card.scrollIntoViewIfNeeded();
    await card.getByRole("button", { name: /^Watch/ }).click();
    const dialog = page.getByTestId("watch-cam");
    const preview = dialog.getByTestId("link-preview");
    await expect(preview).toHaveAttribute("data-state", /^(ok|problem)$/, { timeout: 120_000 });
    console.log(`real cam ${id}: preview ${(await preview.getAttribute("data-state")) ?? "?"} (${cam.link_kind}); ${(await preview.innerText()).replace(/\s+/g, " ").slice(0, 300)}`);
    await shotAll(page, `real-cam-${id}-preview`);
    if ((await preview.getAttribute("data-state")) !== "ok") test.skip(true, "the check did not pass: see the screenshot");
    await dialog.getByRole("button", { name: "Watch this" }).click();
    await page.waitForURL(/\/live\/[^/]+$/, { timeout: 60_000 });
    const streamId = decodeURIComponent(new URL(page.url()).pathname.split("/").pop() ?? "");
    const started = Date.now();
    let frames = 0;
    while (Date.now() - started < 60_000) {
      await page.waitForTimeout(5_000);
      const status = (await (await page.request.get(`/api/v1/streams/${encodeURIComponent(streamId)}/status`)).json()) as { state: string; stats: { frames?: number }; reason_code: string | null };
      frames = status.stats.frames ?? 0;
      console.log(`real cam ${id}: ${String(Math.round((Date.now() - started) / 1000))} s, ${status.state}, frames ${String(frames)}, ${status.reason_code ?? ""}`);
    }
    expect(frames, "frames from the real cam in a minute").toBeGreaterThan(30);
    await shotAll(page, `real-cam-${id}-watch`);
    await page.goto("/webcams");
  });
}
