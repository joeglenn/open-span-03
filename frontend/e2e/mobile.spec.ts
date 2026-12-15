import type { BrowserType, Page } from "@playwright/test";

import { expect, expectNoSeriousA11yIssues, signIn, test } from "./fixtures";
import { HERON_CLIP, TRUTH_CLIP, uploadAndWatch } from "./media";
import { dir } from "./shots";
import { CHECK_ENDED, SAMPLE_CAMS, webcamRoutes } from "../src/stories/fixtures/webcam-data";
import { FAKE_STATUS } from "../src/stories/fixtures/fakeApi";
import { STORAGE_OTHER_DATA, VECTORS_WORKING } from "../src/stories/fixtures/storage-data";

/*
 * The phone header (Firefox project `mobile-firefox`, the browser the owner uses on his
 * phone): below 1024 px the nav is a menu button and a sheet. At 390x844 and 360x740 the
 * header must never be wider than the screen on any page of the nav, and every page is
 * checked for horizontal overflow. Axe has no serious or critical violations with the menu
 * closed and open. Screenshots are `real-*-mobile-390-<theme>.png` (the real backend; the
 * answers on this stack come from the truth server, not a model).
 */
test.describe.configure({ mode: "serial" });

const SIZES = [
  { width: 390, height: 844 },
  { width: 360, height: 740 },
  { width: 320, height: 640 },
] as const;

const PAGES = [
  { label: "Overview", heading: "Overview", shot: "overview" },
  { label: "Monitors", heading: "Monitors", shot: "monitors" },
  { label: "Library", heading: "Library", shot: "library" },
  { label: "Templates", heading: "Templates", shot: "templates" },
  { label: "Memory", heading: "Memory", shot: "memory" },
  { label: "Events", heading: "Events", shot: "events" },
  { label: "System", heading: "System", shot: "system" },
] as const;

async function openMenu(page: Page) {
  await page.getByRole("button", { name: "Menu", exact: true }).click();
  await expect(page.getByTestId("mobile-menu")).toHaveAttribute("open", "");
}

/** Follow a nav link through the sheet; the sheet closes by itself. */
async function go(page: Page, label: string) {
  await openMenu(page);
  await page.getByTestId("mobile-menu").getByRole("navigation", { name: "Main" }).getByRole("link", { name: label }).click();
  await expect(page.getByTestId("mobile-menu")).not.toHaveAttribute("open", "");
}

async function overflow(page: Page) {
  // Settled = nothing still moving to its place. An indicator that pulses for as long as
  // something is live never ends, and the screenshot stills it (animations: "disabled").
  await page.waitForFunction(() => document.getAnimations().every((a) => a.effect?.getComputedTiming().iterations === Infinity));
  return await page.evaluate(() => {
    const root = document.documentElement;
    const header = document.querySelector("header");
    const offenders = [...document.querySelectorAll<HTMLElement>("body *")]
      .filter((el) => el.getBoundingClientRect().right > root.clientWidth - 20 && el.getBoundingClientRect().width > 0)
      .filter((el) => !el.closest("dialog:not([open])"))
      // Not what a clipping ancestor (overflow hidden, auto or scroll) already holds inside the screen.
      .filter((el) => {
        for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
          if (["hidden", "auto", "scroll", "clip"].includes(getComputedStyle(p).overflowX) && p.getBoundingClientRect().right <= root.clientWidth + 1) return false;
        }
        return true;
      })
      .concat([...document.querySelectorAll<HTMLElement>("body *")].filter((el) => el.scrollWidth > el.clientWidth + 1 && !["auto", "scroll", "hidden"].includes(getComputedStyle(el).overflowX) && el.clientWidth > 0))
      .sort((a, b) => b.getBoundingClientRect().right - a.getBoundingClientRect().right).slice(0, 8)
      .map((el) => `${String(Math.round(el.getBoundingClientRect().right))}:${el.tagName.toLowerCase()}${el.dataset.testid ? `[${el.dataset.testid}]` : ""}.${(el.getAttribute("class") ?? "").split(" ").slice(0, 3).join(".")}`);
    for (const i of document.querySelectorAll("input")) {
      if (i.scrollWidth > i.clientWidth + 1) offenders.push(`input[${i.type}] w=${String(Math.round(i.getBoundingClientRect().width))} sw=${String(i.scrollWidth)} ox=${getComputedStyle(i).overflowX} parent=${i.parentElement?.className ?? ""}`);
    }
    offenders.push(`root ${String(root.scrollWidth)}/${String(root.clientWidth)}/${String(window.innerWidth)}`);
    return {
      page: root.scrollWidth - root.clientWidth,
      header: header ? header.scrollWidth - header.clientWidth : 0,
      headerRight: header ? Math.max(0, ...[...header.querySelectorAll("*")].map((el) => el.getBoundingClientRect().right)) - root.clientWidth : 0,
      offenders,
    };
  });
}

async function setThemeDirect(page: Page, theme: "dark" | "light") {
  await page.evaluate((value) => {
    document.documentElement.dataset.theme = value;
    window.localStorage.setItem("openspan03-theme", value);
  }, theme);
}

async function shot(page: Page, name: string, prefix = "real", focusTestId?: string) {
  if (!dir) return;
  for (const theme of ["dark", "light"] as const) {
    await setThemeDirect(page, theme);
    await page.evaluate(() => {
      window.scrollTo(0, 0);
    });
    // A screen whose subject sits below the fold is shown scrolled to it.
    if (focusTestId) {
      await page.getByTestId(focusTestId).first().evaluate((el) => {
        el.scrollIntoView({ block: "center" });
      });
    }
    await page.waitForTimeout(250);
    await page.waitForFunction(() => document.getAnimations().every((a) => a.effect?.getComputedTiming().iterations === Infinity));
    await page.screenshot({ path: `${dir}/${prefix}-${name}-mobile-390-${theme}.png`, animations: "disabled" });
  }
  await setThemeDirect(page, "dark");
}

/*
 * The flaky "320x640" test of the gates was this: the sign-in form is usable while the page's first
 * GET /auth/me is still on its way. When that check answered 401 after a quick sign-in (a busy
 * machine, a slow link), the page threw the user back to the empty form, with no message. Here the
 * first check is asked at once (no session yet: 401) and its answer is held back for 2.5 s, which makes
 * the order certain on every run instead of one run in a few dozen.
 */
test("a slow first session check does not undo a quick sign-in", async ({ page }) => {
  let held = false;
  await page.route("**/api/v1/auth/me", async (route) => {
    if (held) {
      await route.continue();
      return;
    }
    held = true;
    const answered = await route.fetch(); // asked now: there is no session yet, so 401
    await new Promise((resolve) => setTimeout(resolve, 2_500));
    await route.fulfill({ response: answered });
  });
  await signIn(page);
  await page.waitForTimeout(3_500); // the held answer has arrived by now
  await expect(page.getByRole("heading", { level: 1, name: "Overview" })).toBeVisible();
  await expect(page.getByRole("heading", { level: 1, name: "Sign in" })).toHaveCount(0);
});

test("sign in, and a stream to look at", async ({ page }) => {
  await signIn(page);
  // A real clip as a stream, so the Watch view has something on it.
  await uploadAndWatch(page, TRUTH_CLIP ?? HERON_CLIP, "mobile-check");
});

for (const size of SIZES) {
  test(`${String(size.width)}x${String(size.height)}: the header fits on every page, the menu works, axe is clean`, async ({ page }) => {
    await signIn(page);
    await page.setViewportSize(size);
    const report: string[] = [];
    for (const target of PAGES) {
      await go(page, target.label);
      await expect(page.getByRole("heading", { level: 1, name: target.heading })).toBeVisible();
      const m = await overflow(page);
      // The header is strict; the page's own overflow is listed with what sticks out.
      expect(m.header, `${target.label}: header scrollWidth`).toBeLessThanOrEqual(0);
      expect(m.headerRight, `${target.label}: header content right edge`).toBeLessThanOrEqual(0);
      expect(await page.evaluate(() => document.querySelector("header")?.scrollWidth ?? 0)).toBeLessThanOrEqual(size.width);
      if (m.page > 0) report.push(`${target.label}: ${String(m.page)} px wider (${m.offenders.join(", ")})`);
      expect.soft(m.page, `${target.label}: page overflow ${m.offenders.join(", ")}`).toBeLessThanOrEqual(0);
      await expectNoSeriousA11yIssues(page);
      if (size.width === 390) await shot(page, target.shot);
    }
    expect.soft(report).toEqual([]);

    // The Watch view of the stream made above.
    await go(page, "Live");
    await page.getByRole("combobox").first().selectOption({ label: "mobile-check" }).catch(() => undefined);
    await expect(page.getByRole("heading", { level: 1, name: "Live" })).toBeVisible();
    await page.waitForTimeout(1_500);
    const live = await overflow(page);
    expect(live.header).toBeLessThanOrEqual(0);
    expect.soft(live.page, `Live: page overflow ${live.offenders.join(", ")}`).toBeLessThanOrEqual(0);
    if (size.width === 390) await shot(page, "live");

    // Settings is opened from the sheet, not the nav.
    await openMenu(page);
    await page.getByTestId("mobile-menu").getByRole("link", { name: "Settings" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
    const settings = await overflow(page);
    expect(settings.header).toBeLessThanOrEqual(0);
    expect.soft(settings.page, `Settings: page overflow ${settings.offenders.join(", ")}`).toBeLessThanOrEqual(0);
    if (size.width === 390) await shot(page, "settings");
  });
}

test("390x844: header closed, menu open (both themes), Escape and the backdrop close it, keyboard reaches everything", async ({ page }) => {
  await signIn(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByTestId("mobile-header")).toBeVisible();
  // No nav row at this width.
  await expect(page.getByRole("navigation", { name: "Main" })).toHaveCount(0);
  await shot(page, "header-closed");

  const button = page.getByRole("button", { name: "Menu", exact: true });
  await expect(button).toHaveAttribute("aria-expanded", "false");
  await button.click();
  await expect(button).toHaveAttribute("aria-expanded", "true");
  const sheet = page.getByTestId("mobile-menu");
  await expect(sheet.getByRole("link", { name: "Overview" })).toHaveAttribute("aria-current", "page");
  // 44 px touch targets.
  for (const el of await sheet.getByRole("link").all()) {
    expect((await el.boundingBox())?.height ?? 0).toBeGreaterThanOrEqual(43.5);
  }
  expect((await button.boundingBox())?.width ?? 0).toBeGreaterThanOrEqual(43.5);
  await expectNoSeriousA11yIssues(page);
  for (const theme of ["dark", "light"] as const) {
    await setThemeDirect(page, theme);
    await page.waitForTimeout(250);
    await expectNoSeriousA11yIssues(page);
    if (dir) await page.screenshot({ path: `${dir}/real-menu-open-mobile-390-${theme}.png`, animations: "disabled" });
  }
  await setThemeDirect(page, "dark");

  await page.keyboard.press("Escape");
  await expect(sheet).not.toHaveAttribute("open", "");
  await expect(button).toBeFocused();
  await button.click();
  // A tap on the backdrop (left of the sheet).
  await page.mouse.click(10, 400);
  await expect(sheet).not.toHaveAttribute("open", "");

  // The theme switch from the sheet, then the shortcuts list.
  await openMenu(page);
  await sheet.getByRole("button", { name: /Switch to light theme/ }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await sheet.getByRole("button", { name: /Switch to dark theme/ }).click();
  await sheet.getByRole("button", { name: "Keyboard shortcuts" }).click();
  await expect(page.getByTestId("shortcuts-dialog")).toHaveAttribute("open", "");
  await page.keyboard.press("Escape");

  // At 1024 the desktop header is back, with the nav as one row.
  await page.setViewportSize({ width: 1024, height: 768 });
  await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
  await expect(page.getByTestId("mobile-header")).toHaveCount(0);
  const wide = await overflow(page);
  expect(wide.header).toBeLessThanOrEqual(0);
});

// Public cams and High detail at phone width: the gallery, the Watch dialog with a problem, the
// add form with a pasted link, and the System page with the High detail row, on a fake API
// (the gallery needs no real cam; the real-backend run is webcams.spec.ts in Chromium).
async function phoneCams(engine: BrowserType, size: (typeof SIZES)[number], axe: boolean, baseURL: string | undefined) {
  const browser = await engine.launch();
  const context = await browser.newContext({ baseURL: baseURL ?? "", viewport: size });
  const page = await context.newPage();
  const accessible = async () => {
    if (axe) await expectNoSeriousA11yIssues(page);
  };
  try {
      await signIn(page);
      const fake = webcamRoutes({ problems: true, check: (uri) => (uri.includes("ended") ? { status: 200, body: CHECK_ENDED } : { status: 200, body: { ok: true, link_kind: "resolved", title: "NASA: ISS live views of Earth", live: true, width: 1920, height: 1080, extractor: "Youtube", resolved_at: null, problem: null } }) });
      await page.route("**/api/v1/webcams**", async (route) => {
        const r = route.request();
        const reply = fake(r.method(), r.url(), undefined);
        if (!reply) return route.fallback();
        return route.fulfill({ status: reply.status, headers: { "content-type": "application/json" }, body: JSON.stringify(reply.body ?? {}) });
      });
      await page.route("**/api/v1/streams/resolve-check", async (route) => {
        const reply = fake("POST", route.request().url(), route.request().postDataJSON() as unknown);
        if (!reply) return route.fallback();
        return route.fulfill({ status: reply.status, headers: { "content-type": "application/json" }, body: JSON.stringify(reply.body ?? {}) });
      });
      await page.route("**/api/v1/system/status", (route) =>
        route.fulfill({
          status: 200,
          headers: { "content-type": "application/json" },
          body: JSON.stringify({
            ...FAKE_STATUS,
            high_detail: { configured: true, sleeping: true, reachable: true, model: "decision-4b-hd", state: "ready" },
            capacity: { demand_hz: 3, capacity_hz: 6.6, endpoints: [{ name: "fast", demand_hz: 3, capacity_hz: 6.6 }, { name: "fast_hd", demand_hz: 1, capacity_hz: 3.8 }], streams: [] },
          }),
        }),
      );
      const fits = async (label: string) => {
        await page.waitForTimeout(400);
        const m = await overflow(page);
        expect(m.header, `${label}: header`).toBeLessThanOrEqual(0);
        expect.soft(m.page, `${label}: page overflow ${m.offenders.join(", ")}`).toBeLessThanOrEqual(0);
      };
      await page.goto("/webcams");
      await expect(page.getByRole("heading", { level: 1, name: "Public cams" })).toBeVisible();
      await expect(page.getByTestId("webcam").first()).toBeVisible();
      await fits("/webcams");
      await accessible();
      if (size.width === 390) await shot(page, "webcams-gallery", "mock");
      await page.getByRole("article", { name: SAMPLE_CAMS[2]?.title ?? "" }).getByRole("button", { name: /^Watch/ }).click();
      const dialog = page.getByTestId("watch-cam");
      await expect(dialog.getByTestId("link-preview")).toBeVisible();
      await fits("watch dialog");
      await accessible();
      if (size.width === 390) await shot(page, "webcams-watch-dialog", "mock");
      await page.keyboard.press("Escape");
      await page.goto("/monitors");
      await page.getByRole("button", { name: /Add a camera/ }).first().click();
      const form = page.getByTestId("monitor-form");
      await form.getByLabel("Camera address or link").click();
      await page.keyboard.insertText("https://www.youtube.com/watch?v=ended");
      await expect(form.getByTestId("link-problem")).toBeVisible();
      await fits("add a camera");
      await accessible();
      if (size.width === 390) await shot(page, "webcams-paste-problem", "mock");
      await page.keyboard.press("Escape");
      await page.goto("/system");
      await expect(page.getByTestId("high-detail-server")).toBeVisible();
      await fits("/system");
      await accessible();
      if (size.width === 390) await shot(page, "system-high-detail", "mock");
  } finally {
    await context.close();
    await browser.close();
  }
}

// Firefox, the owner's phone browser: layout at 320, 360 and 390. Axe runs in Chromium at 390
// (axe in Firefox has crashed the page on busy screens).
test.describe("public cams and High detail on a phone", () => {
  test.describe.configure({ mode: "default" });
  for (const size of SIZES) {
    test(`${String(size.width)}x${String(size.height)}: gallery, watch dialog, paste a link and the High detail row fit the screen (Firefox)`, async ({ playwright, baseURL }) => {
      await phoneCams(playwright.firefox, size, false, baseURL);
    });
  }
  test("390x844: the same screens have no serious axe issues (Chromium)", async ({ playwright, baseURL }) => {
    await phoneCams(playwright.chromium, SIZES[0], true, baseURL);
  });
});

// Operations screens at phone width: Disk and Memory on System, the search method note, the
// database that does not answer, an alert sent late, engine reasons and the High detail
// fallback on Watch. A fake API for what the stack cannot be put in; Firefox for layout at
// 390, 360 and 320; axe in Chromium at 390.
async function phoneOps(engine: BrowserType, size: (typeof SIZES)[number], axe: boolean, baseURL: string | undefined) {
  const browser = await engine.launch();
  const context = await browser.newContext({ baseURL: baseURL ?? "", viewport: size });
  const page = await context.newPage();
  const accessible = async () => {
    if (axe) await expectNoSeriousA11yIssues(page);
  };
  const fits = async (label: string) => {
    await page.waitForTimeout(400);
    const m = await overflow(page);
    expect(m.header, `${label}: header`).toBeLessThanOrEqual(0);
    expect.soft(m.page, `${label}: page overflow ${m.offenders.join(", ")}`).toBeLessThanOrEqual(0);
  };
  const json = (body: unknown, status = 200) => ({ status, headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
  try {
    await signIn(page);
    await page.route("**/api/v1/system/status", async (route) => {
      const real = (await (await route.fetch()).json()) as Record<string, unknown>;
      await route.fulfill(json({ ...real, storage: STORAGE_OTHER_DATA, memory_vectors: VECTORS_WORKING }));
    });
    await page.goto("/system");
    await expect(page.getByTestId("disk-note")).toBeVisible();
    await fits("/system disk");
    await accessible();
    if (size.width === 390) await shot(page, "system-disk-note", "mock");
    await page.route("**/api/v1/memory/search**", (route) =>
      route.fulfill(json({ query: "van", items: [], method: "text", note: "Matching on words only: the embedding service is not answering, so notes are not matched by meaning.", skipped: [{ source: "vector", code: "unavailable", detail: null }, { source: "image", code: "unavailable", detail: null }] })),
    );
    await page.goto("/memory");
    await page.getByRole("textbox", { name: "Look for" }).fill("van");
    await page.getByRole("button", { name: "Search" }).click();
    await expect(page.getByTestId("search-method-note")).toBeVisible();
    await fits("/memory search note");
    await accessible();
    if (size.width === 390) await shot(page, "memory-search-text-fallback", "mock");
    await page.route("**/api/v1/monitors", (route) =>
      route.fulfill({ ...json({ type: "urn:openspan03:problem:database.unavailable", title: "The database is not available", status: 503, code: "database.unavailable" }, 503), headers: { "content-type": "application/problem+json", "Retry-After": "60" } }),
    );
    await page.goto("/monitors");
    await expect(page.getByTestId("database-away")).toBeVisible();
    await fits("/monitors database away");
    await accessible();
    if (size.width === 390) await shot(page, "database-not-answering", "mock");
    await page.unroute("**/api/v1/monitors");
    const wh = { id: "w-late", name: "Phone notifier", url: "https://ntfy.example.org/yard", events: ["alert"], enabled: true, breaker: "closed", created_at: new Date().toISOString() };
    await page.route("**/api/v1/webhooks", (route) => (route.request().method() === "GET" ? route.fulfill(json([wh])) : route.fallback()));
    await page.route("**/api/v1/webhooks/w-late/deliveries**", (route) =>
      route.fulfill(json({ items: [{ id: "d1", webhook_id: "w-late", event: "alert", status: "delivered", attempts: 1, last_error: null, created_at: new Date(Date.now() - 600_000).toISOString(), next_attempt_at: new Date().toISOString(), delivered_at: new Date().toISOString(), alert_id: "a1", payload: { type: "alert", delayed: true, t_media_ms: 81_200, at: new Date(Date.now() - 600_000).toISOString() } }], next_cursor: null })),
    );
    await page.goto("/settings");
    await page.getByRole("button", { name: /Delivery log/ }).first().click();
    await expect(page.getByTestId("alert-late")).toBeVisible();
    await fits("/settings late alert");
    await accessible();
    if (size.width === 390) await shot(page, "settings-alert-sent-late", "mock", "alert-late");
    // The token scope choice (real data) and a read-only sign-in (faked scope).
    await page.unroute("**/api/v1/webhooks");
    await page.goto("/settings");
    await expect(page.getByTestId("token-scope")).toBeVisible();
    await page.getByTestId("token-scope").scrollIntoViewIfNeeded();
    await fits("/settings token scope");
    await accessible();
    if (size.width === 390) await shot(page, "settings-token-scope", "real", "token-scope");
    await page.route("**/api/v1/auth/me", async (route) => {
      const real = (await (await route.fetch()).json()) as Record<string, unknown>;
      await route.fulfill(json({ ...real, scope: "read" }));
    });
    await page.goto("/monitors");
    await expect(page.getByTestId("read-only")).toBeVisible();
    await fits("/monitors read-only");
    await accessible();
    if (size.width === 390) await shot(page, "read-only-monitors", "mock");
    await page.unroute("**/api/v1/auth/me");
    if (process.env.E2E_MOCK === "1") {
      for (const scenario of ["limited-model", "database-down", "highdetail-down"]) {
        await page.goto(`/live?mock=${scenario}`);
        await expect(page.getByTestId(scenario === "limited-model" ? "limited-by" : "degraded-note")).toBeVisible();
        await fits(`/live ${scenario}`);
        await accessible();
        if (size.width === 390) await shot(page, `watch-${scenario}`, "mock");
      }
    }
  } finally {
    await context.close();
    await browser.close();
  }
}

test.describe("operations screens on a phone", () => {
  test.describe.configure({ mode: "default" });
  for (const size of SIZES) {
    test(`${String(size.width)}x${String(size.height)}: disk, search note, database away, late alert, engine reasons fit the screen (Firefox)`, async ({ playwright, baseURL }) => {
      await phoneOps(playwright.firefox, size, false, baseURL);
    });
  }
  test("390x844: the same screens have no serious axe issues (Chromium)", async ({ playwright, baseURL }) => {
    await phoneOps(playwright.chromium, SIZES[0], true, baseURL);
  });
});
