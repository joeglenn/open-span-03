import { expect, type Page } from "@playwright/test";

/*
 * What the Watch e2e runs on (set by ./x e2e and ./x e2e-stack):
 * - E2E_MOCK=1: the build has the mock Watch API (`?mock=`); only `./x e2e` builds it.
 *   Production images (`./x e2e-stack`) must not have it.
 * - E2E_TRUTH_CLIP: the generated truth clip; the fast endpoint is the truth server.
 * - E2E_REAL_MEDIA: a directory with real bench footage (security.mp4, wildlife.mov),
 *   present when OPENSPAN03_REAL_CLIPS was set.
 */
export const MOCK = process.env.E2E_MOCK === "1";
export const TRUTH_CLIP = process.env.E2E_TRUTH_CLIP;
export const REAL_MEDIA = process.env.E2E_REAL_MEDIA;
/** The committed real camera-trap clip (VP9, CDLA-Permissive; demos/ATTRIBUTIONS.md). */
export const HERON_CLIP = "../backend/tests/fixtures/camera_trap_heron.webm";

/**
 * Upload a file through the Library and land on its Watch view; returns the stream id.
 * Stream names are unique: pass `name` when the same file may already be a stream.
 */
export async function uploadAndWatch(page: Page, file: string, name?: string): Promise<string> {
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Library" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Library" })).toBeVisible();
  await page.getByLabel("Video file", { exact: true }).setInputFiles(file);
  if (name) await page.getByRole("textbox", { name: "Name" }).fill(name);
  await page.getByRole("button", { name: "Upload and watch" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Live" })).toBeVisible({ timeout: 60_000 });
  await page.waitForURL(/\/live\/[^/]+$/);
  return decodeURIComponent(new URL(page.url()).pathname.split("/").pop() ?? "");
}

/**
 * Add asks to a stream through the API from inside the page (same origin, session
 * cookie): compile each question with the stream's frame, then save it.
 */
export async function addAsks(page: Page, streamId: string, questions: string[]): Promise<void> {
  const failures = await page.evaluate(
    async ({ streamId, questions }) => {
      const bad: string[] = [];
      for (const question of questions) {
        const headers = { "Content-Type": "application/json" };
        const compiled = await fetch("/api/v1/asks/compile", { method: "POST", headers, body: JSON.stringify({ question, stream_id: streamId }) });
        if (!compiled.ok) {
          bad.push(`${question}: compile ${String(compiled.status)}`);
          continue;
        }
        const { spec } = (await compiled.json()) as { spec: unknown };
        const saved = await fetch(`/api/v1/streams/${encodeURIComponent(streamId)}/asks`, {
          method: "POST",
          headers,
          body: JSON.stringify({ question, spec, enabled: true }),
        });
        if (!saved.ok) bad.push(`${question}: save ${String(saved.status)}`);
      }
      return bad;
    },
    { streamId, questions },
  );
  expect(failures).toEqual([]);
}

/**
 * Analyse the file again from the start with all its asks (stop the run if it is still
 * going, then start a new one). Asks added one by one each resume the run where it was,
 * so on a short clip the later asks would otherwise see little or nothing of it.
 */
export async function restartRun(page: Page, streamId: string): Promise<void> {
  const status = await page.evaluate(async (id) => {
    const base = `/api/v1/streams/${encodeURIComponent(id)}`;
    await fetch(`${base}/stop`, { method: "POST" });
    const r = await fetch(`${base}/start`, { method: "POST" });
    return r.status;
  }, streamId);
  expect(status).toBe(200);
}

/** Wait until the run of a file stream has analysed at least `ms` of media (or ended). */
export async function waitForAnalysis(page: Page, streamId: string, ms: number, timeout = 240_000): Promise<void> {
  await expect
    .poll(
      async () =>
        page.evaluate(async (id) => {
          const r = await fetch(`/api/v1/streams/${encodeURIComponent(id)}/status`);
          const s = (await r.json()) as { head_ms: number; state: string };
          return s.state === "stopped" || s.state === "failed" ? Number.POSITIVE_INFINITY : s.head_ms;
        }, streamId),
      { timeout, intervals: [1_000, 2_000] },
    )
    .toBeGreaterThanOrEqual(ms);
}
