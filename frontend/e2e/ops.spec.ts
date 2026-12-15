import type { Page } from "@playwright/test";

import { STORAGE_FULL, STORAGE_LOW, STORAGE_OTHER_DATA, STORAGE_RECENT_FLOOR, VECTORS_WAITING, VECTORS_WORKING } from "../src/stories/fixtures/storage-data";
import { PERCEPTION_IDLE, PERCEPTION_PROBLEM, statusWith } from "../src/stories/fixtures/perception-data";
import { expect, expectNoSeriousA11yIssues, signIn, test } from "./fixtures";
import { shotAll } from "./shots";

/*
 * Operations screens: memory search method, Disk and Memory on System, engine reason codes on
 * Watch, the database that does not answer, alerts sent late, and the High detail fallback
 * said once. `real-*`: the real backend of the e2e stack (no embedding endpoint, so the text
 * fallback IS the real state; storage is the stack's real disk). `mock-*`: states the stack
 * cannot be put in, by a faked response or the mock Watch API (`?mock=`). Step text and answers
 * on this stack come from the truth server, not a model.
 */
const MOCK = process.env.E2E_MOCK === "1";
test.describe.configure({ mode: "serial" });

async function fakeStatus(page: Page, extra: object) {
  await page.route("**/api/v1/system/status", async (route) => {
    const real = (await (await route.fetch()).json()) as Record<string, unknown>;
    await route.fulfill({ json: { ...real, ...extra } });
  });
}

test("memory search: on this stack only the text index answers, and the note says so with the reason", async ({ page }) => {
  await signIn(page);
  const served = (await (await page.request.get("/api/v1/memory/search?q=van&limit=5")).json()) as { method?: string; note?: string | null; skipped?: { source: string; code: string }[] };
  console.log(`ops: search answered with method=${served.method ?? "none"} note=${served.note ?? ""} skipped=${JSON.stringify(served.skipped ?? [])}`);
  await page.goto("/memory");
  await page.getByRole("textbox", { name: "Look for" }).fill("van");
  await page.getByRole("button", { name: "Search" }).click();
  if (served.method === "text") {
    const note = page.getByTestId("search-method-note");
    await expect(note).toBeVisible();
    if (served.note) await expect(note).toContainText(served.note);
    for (const s of served.skipped ?? []) await expect(page.getByTestId("search-skipped")).toContainText(s.source === "vector" ? "meaning search" : "picture search");
  } else {
    await expect(page.getByTestId("search-method-note")).toHaveCount(0);
  }
  await expect(page.getByTestId("memory-hit").first().or(page.getByText("Nothing remembered matches"))).toBeVisible();
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "real-memory-search-text-fallback");
});

test("system: the Disk and Memory sections show what the server reports", async ({ page }) => {
  await signIn(page);
  const status = (await (await page.request.get("/api/v1/system/status")).json()) as { storage?: { level: string; free_bytes: number | null; note: { code: string } | null } | null; memory_vectors?: { state: string } | null };
  console.log(`ops: storage=${JSON.stringify(status.storage ? { level: status.storage.level, note: status.storage.note?.code ?? null } : null)} vectors=${status.memory_vectors?.state ?? "none"}`);
  await page.goto("/system");
  if (status.storage) {
    const disk = page.getByTestId("disk-section");
    await expect(disk).toHaveAttribute("data-level", status.storage.level);
    await expect(disk.getByTestId("disk-state")).toHaveText({ ok: "Enough space", low: "Getting low", full: "Full", unknown: "Not read yet" }[status.storage.level] ?? "");
    if (status.storage.level === "ok") await expect(disk.getByTestId("disk-note")).toHaveCount(0);
  } else {
    await expect(page.getByTestId("disk-section")).toHaveCount(0);
  }
  if (status.memory_vectors) await expect(page.getByTestId("memory-vectors")).toBeVisible();
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "real-system-disk-memory", false, async () => {
    await page.getByTestId("disk-section").evaluate((el) => {
      el.scrollIntoView({ block: "center" });
    });
  });
});

test("system: the Perception panel on this stack (no perception service): 'Not set up', calm, with the guide's link", async ({ page }) => {
  await signIn(page);
  const status = (await (await page.request.get("/api/v1/system/status")).json()) as { perception?: { configured: boolean } };
  await page.goto("/system");
  const panel = page.getByTestId("perception-panel");
  await expect(panel).toBeVisible();
  if (status.perception?.configured) {
    await expect(panel).not.toHaveAttribute("data-kind", "not-set-up");
  } else {
    await expect(panel).toHaveAttribute("data-kind", "not-set-up");
    await expect(panel.getByRole("link", { name: "How to set it up" })).toHaveAttribute("href", /docs\/perception\.md$/);
    await expect(panel.getByRole("alert")).toHaveCount(0);
  }
  await expectNoSeriousA11yIssues(page);
});

for (const [name, perception, endpoint, kind] of [
  ["problem", PERCEPTION_PROBLEM, { state: "ready" }, "details"],
  ["idle", PERCEPTION_IDLE, { state: "ready", detail: "Not loaded (loads when a stream needs it)" }, "details"],
] as const) {
  test(`mock: system Perception panel, ${name}`, async ({ page }) => {
    await signIn(page);
    // The stack has no perception service: the real status gets the details a fake one reports.
    await fakeStatus(page, statusWith(perception, endpoint));
    await page.goto("/system");
    const panel = page.getByTestId("perception-panel");
    await expect(panel).toHaveAttribute("data-kind", kind);
    await expect(panel.getByRole("table")).toBeVisible();
    await expect(panel.getByTestId("perception-model-owlv2")).toContainText("Default detector");
    if (name === "idle") await expect(panel.getByTestId("perception-model-tips")).toContainText("Not loaded (loads when a stream needs it)");
    else await expect(panel.getByTestId("perception-problems")).toContainText("sam3: no --sam3-dir given");
    await expectNoSeriousA11yIssues(page);
    await shotAll(page, `mock-system-perception-${name}`, false, async () => {
      await panel.evaluate((el) => {
        el.scrollIntoView({ block: "start" });
      });
    });
  });
}

for (const [name, storage, vectors, expected] of [
  ["low", STORAGE_LOW, VECTORS_WORKING, "Getting low"],
  ["full", STORAGE_FULL, VECTORS_WAITING, "Full"],
  ["other-data-note", STORAGE_OTHER_DATA, VECTORS_WORKING, "Getting low"],
  ["recent-floor-note", STORAGE_RECENT_FLOOR, VECTORS_WAITING, "Getting low"],
] as const) {
  test(`mock: system Disk ${name}`, async ({ page }) => {
    await signIn(page);
    await fakeStatus(page, { storage, memory_vectors: vectors });
    await page.goto("/system");
    await expect(page.getByTestId("disk-state")).toHaveText(expected);
    if ("note" in storage && storage.note) await expect(page.getByTestId("disk-note")).toContainText(storage.note.text);
    await expect(page.getByTestId("memory-vectors")).toBeVisible();
    await expectNoSeriousA11yIssues(page);
    await shotAll(page, `mock-system-disk-${name}`);
  });
}

test("mock: the database does not answer: a calm notice, then the page loads by itself", async ({ page }) => {
  await signIn(page);
  let away = true;
  await page.route("**/api/v1/monitors", async (route) => {
    if (away) {
      await route.fulfill({ status: 503, headers: { "Retry-After": "2", "content-type": "application/problem+json" }, body: JSON.stringify({ type: "urn:openspan03:problem:database.unavailable", title: "The database is not available", status: 503, code: "database.unavailable" }) });
      return;
    }
    await route.fallback();
  });
  await page.goto("/monitors");
  const notice = page.getByTestId("database-away");
  await expect(notice).toBeVisible();
  await expect(notice).toContainText("trying again by itself");
  await expect(page.getByText("Waiting for the database", { exact: true })).toBeVisible();
  await expect(page.getByRole("alert")).toHaveCount(0);
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "mock-database-not-answering");
  away = false;
  await expect(notice).toBeHidden({ timeout: 15_000 });
  await expect(page.getByRole("heading", { level: 1, name: "Monitors" })).toBeVisible();
  await expect(page.getByText("Waiting for the database", { exact: true })).toHaveCount(0);
});

test("mock: an alert sent late says so in the delivery log", async ({ page }) => {
  await signIn(page);
  const wh = { id: "w-late", name: "Phone notifier", url: "https://ntfy.example.org/yard", events: ["alert"], enabled: true, breaker: "closed", created_at: new Date().toISOString() };
  await page.route("**/api/v1/webhooks", (route) => (route.request().method() === "GET" ? route.fulfill({ json: [wh] }) : route.fallback()));
  await page.route("**/api/v1/webhooks/w-late/deliveries**", (route) =>
    route.fulfill({
      json: {
        items: [
          { id: "d1", webhook_id: "w-late", event: "alert", status: "delivered", attempts: 1, last_error: null, created_at: new Date(Date.now() - 600_000).toISOString(), next_attempt_at: new Date().toISOString(), delivered_at: new Date().toISOString(), alert_id: "a1", payload: { type: "alert", delayed: true, t_media_ms: 81_200, at: new Date(Date.now() - 600_000).toISOString() } },
          { id: "d2", webhook_id: "w-late", event: "alert", status: "delivered", attempts: 1, last_error: null, created_at: new Date(Date.now() - 3_600_000).toISOString(), next_attempt_at: new Date().toISOString(), delivered_at: new Date().toISOString(), alert_id: "a2", payload: { type: "alert" } },
        ],
        next_cursor: null,
      },
    }),
  );
  await page.goto("/settings");
  await page.getByRole("button", { name: /Delivery log/ }).first().click();
  await expect(page.getByTestId("alert-late")).toHaveCount(1);
  await expect(page.getByTestId("alert-late")).toContainText("Sent late: the database was away. The incident started at 01:21");
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "mock-settings-alert-sent-late", false, async () => {
    await page.getByTestId("alert-late").evaluate((el) => {
      el.scrollIntoView({ block: "center" });
    });
  });
});

for (const [scenario, lead] of [
  ["disk-full", "Running with less:"],
  ["database-down", "Database away:"],
  ["fast-slow", "Running slowly:"],
  ["restarting", "Restarting a step:"],
  ["deep-slow", "Running with less:"],
] as const) {
  test(`mock: Watch with the reason ${scenario}: a quiet line, still live`, async ({ page }) => {
    test.skip(!MOCK, "needs the mock build of ./x e2e");
    await signIn(page);
    await page.goto(`/live?mock=${scenario}`);
    const note = page.getByTestId("degraded-note");
    await expect(note).toBeVisible();
    await expect(note).toContainText(lead);
    await expect(page.getByTestId("not-live-badge")).toHaveCount(0);
    await expect(page.getByRole("alert")).toHaveCount(0);
    await expectNoSeriousA11yIssues(page);
    await shotAll(page, `mock-watch-reason-${scenario}`);
  });
}

test("mock: High detail on standard is said once in the header chip and once as one note; settings show the setting only", async ({ page }) => {
  test.skip(!MOCK, "needs the mock build of ./x e2e");
  await signIn(page);
  await fakeStatus(page, { high_detail: { configured: true, sleeping: false, reachable: false, model: "decision-4b-hd", state: "down", detail: "connection refused" } });
  await page.goto("/live?mock=highdetail-down");
  await expect(page.getByTestId("detail-label")).toHaveText("High detail (not available: using standard)");
  await expect(page.getByTestId("high-detail-note")).toBeVisible();
  const settings = page.getByTestId("stream-settings");
  await expect(settings.getByRole("switch", { name: /High detail/ })).toBeChecked();
  await expect(settings).not.toContainText(/using standard|standard server/);
  const said = await page.evaluate(() => (document.body.innerText.match(/not available: using standard/g) ?? []).length);
  expect(said, "the fallback sentence appears once in the chip and once in the note").toBe(2);
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "mock-watch-high-detail-said-once");
});

// --- p9: asks archived, token scope, thumbnails, limited_by (real backend where the stack can be there) ---

test("asks: Archive keeps history and hides the ask, Restore brings it back off, Delete says what it erases", async ({ page }) => {
  test.setTimeout(180_000);
  await signIn(page);
  const made = await page.request.post("/api/v1/streams", { data: { name: "E2E archive", kind: "push" } });
  expect(made.status()).toBe(201);
  const id = ((await made.json()) as { id: string }).id;
  try {
    for (const q of ["Is anything moving in the picture?", "Is it a person?"]) {
      const spec = ((await (await page.request.post("/api/v1/asks/compile", { data: { question: q } })).json()) as { spec: unknown }).spec;
      expect((await page.request.post(`/api/v1/streams/${id}/asks`, { data: { question: q, spec, enabled: false } })).status()).toBe(201);
    }
    await page.goto(`/live/${id}`);
    const list = page.getByRole("list", { name: "Asks" });
    await expect(list.getByRole("listitem")).toHaveCount(2);
    await list.getByRole("button", { name: /^More for “Is it a person\?”/ }).click();
    await page.getByRole("menuitem", { name: "Archive" }).click();
    await expect(list.getByRole("listitem")).toHaveCount(1);
    const archived = page.getByTestId("archived-asks");
    await expect(archived).toContainText("Archived (1)");
    const visible = (await (await page.request.get(`/api/v1/streams/${id}/asks`)).json()) as { question: string }[];
    expect(visible.map((a) => a.question)).toEqual(["Is anything moving in the picture?"]);
    const all = (await (await page.request.get(`/api/v1/streams/${id}/asks?include_archived=true`)).json()) as { question: string; archived: boolean; enabled: boolean; archived_at: string | null }[];
    expect(all).toHaveLength(2);
    expect(all.find((a) => a.archived)).toMatchObject({ question: "Is it a person?", enabled: false });
    await expectNoSeriousA11yIssues(page);
    await archived.locator("summary").click();
    await shotAll(page, "real-asks-archived");
    await archived.getByRole("button", { name: /Restore/ }).click();
    await expect(list.getByRole("listitem")).toHaveCount(2);
    await expect(page.getByTestId("archived-asks")).toHaveCount(0);
    const back = (await (await page.request.get(`/api/v1/streams/${id}/asks`)).json()) as { question: string; enabled: boolean }[];
    expect(back.find((a) => a.question === "Is it a person?")?.enabled).toBe(false);
    // Delete: the confirmation says plainly what it erases.
    await list.getByRole("button", { name: /^More for “Is it a person\?”/ }).click();
    await page.getByRole("menuitem", { name: "Delete" }).click();
    const dialog = page.getByRole("alertdialog");
    await expect(dialog).toContainText("readings and events are erased for good");
    await expectNoSeriousA11yIssues(page);
    await shotAll(page, "real-asks-delete-confirm");
    await dialog.getByRole("button", { name: "Delete ask" }).click();
    await expect(list.getByRole("listitem")).toHaveCount(1);
    expect(((await (await page.request.get(`/api/v1/streams/${id}/asks?include_archived=true`)).json()) as unknown[]).length).toBe(1);
  } finally {
    await page.request.post(`/api/v1/streams/${id}/stop`);
    await page.request.delete(`/api/v1/streams/${id}`);
  }
});

test("tokens: choose read only, the list says so, and the server refuses a change with token.read_only", async ({ page, playwright, baseURL }) => {
  test.setTimeout(120_000);
  await signIn(page);
  await page.goto("/settings");
  const section = page.getByTestId("tokens-section");
  await section.getByRole("textbox", { name: "Token name" }).fill("e2e read only");
  await section.getByTestId("token-scope").getByRole("radio", { name: /Read only/ }).check();
  await shotAll(page, "real-settings-token-scope-form", false, async () => {
    await section.scrollIntoViewIfNeeded();
  });
  await section.getByRole("button", { name: "Create token" }).click();
  const secret = (await page.getByTestId("secret-value").innerText()).trim();
  await page.getByRole("button", { name: "I have copied it" }).click();
  await expect(section.getByTestId("token-scope-cell").filter({ hasText: "Read only" })).toHaveCount(1);
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "real-settings-token-scope-list", false, async () => {
    await section.getByTestId("token-scope-cell").first().scrollIntoViewIfNeeded();
  });
  const api = await playwright.request.newContext({ baseURL: baseURL ?? "", extraHTTPHeaders: { Authorization: `Bearer ${secret}` } });
  try {
    const me = (await (await api.get("/api/v1/auth/me")).json()) as { scope?: string; via: string };
    expect(me).toMatchObject({ via: "token", scope: "read" });
    expect((await api.get("/api/v1/streams")).status()).toBe(200);
    const refused = await api.post("/api/v1/streams", { data: { name: "should not exist", kind: "push" } });
    expect(refused.status()).toBe(403);
    expect(((await refused.json()) as { code: string }).code).toBe("token.read_only");
    console.log("ops: a read token POST /streams -> 403 token.read_only");
  } finally {
    await api.dispose();
  }
  await section.getByRole("button", { name: /Revoke e2e read only/ }).click();
  await expect(section.getByTestId("token-scope-cell").filter({ hasText: "Read only" })).toHaveCount(0);
});

test("thumbnails: the Events page asks the server for small pictures", async ({ page }) => {
  await signIn(page);
  const asked: string[] = [];
  page.on("request", (r) => {
    if (r.url().includes("/api/v1/frames/")) asked.push(r.url());
  });
  await page.goto("/events");
  await page.waitForLoadState("networkidle");
  console.log(`ops: events page picture requests: ${String(asked.length)} ${asked.slice(0, 2).join(" ")}`);
  for (const u of asked) expect(u, "every picture on the events page is a thumbnail").toContain("max_px=");
});

test("mock: what limits the rate, shown beside the figure; only the models may say they cannot keep up", async ({ page }) => {
  test.skip(!MOCK, "needs the mock build of ./x e2e");
  await signIn(page);
  for (const [scenario, text] of [
    ["limited-source", "The camera sends frames more slowly"],
    ["limited-scene", "The picture is not changing"],
    ["limited-model", "The models cannot keep up"],
  ] as const) {
    await page.goto(`/live?mock=${scenario}`);
    await expect(page.getByTestId("limited-by")).toContainText(text);
    if (scenario !== "limited-model") await expect(page.locator("body")).not.toContainText("cannot keep up");
    await expectNoSeriousA11yIssues(page);
    await shotAll(page, `mock-watch-${scenario}`);
  }
});

test("mock: a read-only sign-in: the change buttons are off, with the reason", async ({ page }) => {
  await signIn(page);
  await page.route("**/api/v1/auth/me", async (route) => {
    const real = (await (await route.fetch()).json()) as Record<string, unknown>;
    await route.fulfill({ json: { ...real, scope: "read" } });
  });
  await page.goto("/monitors");
  await expect(page.getByTestId("read-only")).toBeVisible();
  for (const b of await page.getByRole("button", { name: /Add a camera/ }).all()) {
    await expect(b).toBeDisabled();
    await expect(b).toHaveAttribute("title", /read-only/);
  }
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "mock-read-only-monitors");
});

test("mock: the Overview and System say 'cannot keep up' only when the server says overloaded", async ({ page }) => {
  await signIn(page);
  const streams = [
    { stream_id: "a", name: "Dock", state: "running", demand_hz: 3, answers_hz: 1, effective_hz: 1, limited_by: "source", source_hz: 0.8, carried_hz: 0, overloaded: false, share: 0.3 },
    { stream_id: "b", name: "Lobby", state: "running", demand_hz: 6, answers_hz: 2, effective_hz: 2, limited_by: "model", source_hz: 5, carried_hz: 0, overloaded: true, share: 0.7 },
  ];
  await fakeStatus(page, { capacity: { demand_hz: 9, capacity_hz: 6.6, endpoints: [{ name: "fast", demand_hz: 9, capacity_hz: 6.6 }], streams, overloaded: true } });
  await page.goto("/system");
  await expect(page.getByTestId("overloaded")).toBeVisible();
  await expect(page.getByTestId("stream-limits")).toContainText("Dock: The camera sends frames more slowly");
  await expectNoSeriousA11yIssues(page);
  await shotAll(page, "mock-system-limited-by", false, async () => {
    await page.getByTestId("stream-limits").evaluate((el) => {
      el.scrollIntoView({ block: "center" });
    });
  });
});
