import type { Page } from "@playwright/test";

import { expect, signIn, test } from "./fixtures";
import { PERCEPTION_PROBLEM, statusWith } from "../src/stories/fixtures/perception-data";
import { sampleEvent } from "../src/stories/fixtures/p5-data";
import { dir } from "./shots";

/*
 * Settings (appearance, tokens, webhooks, models), Memory search and System at phone widths in
 * Firefox, dark (the second review: these pages were not looked at on a phone). At 390x844
 * and 360x740, on the real backend:
 *   - the page never scrolls sideways, also with a token's secret shown, the webhook form open
 *     and a search answered;
 *   - no button, link or field sticks out of the screen or is cut off by a box that hides
 *     its overflow, and no button, link or table cell is out of sight to the right inside a box that scrolls;
 *   - a form that fails to save keeps what was typed.
 * Screenshots (full page, dark) are `phone-<page>-<width>-dark.png` when OPENSPAN03_REVIEW_DIR is set.
 */
test.describe.configure({ mode: "default" });

const SIZES = [
  { width: 390, height: 844 },
  { width: 360, height: 740 },
] as const;

async function dark(page: Page) {
  await page.evaluate(() => {
    document.documentElement.dataset.theme = "dark";
    window.localStorage.setItem("openspan03-theme", "dark");
  });
}

/** Sideways overflow of the page and the controls that are cut off or outside the screen. */
async function layout(page: Page) {
  await page.waitForFunction(() => document.getAnimations().length === 0);
  return await page.evaluate(() => {
    const root = document.documentElement;
    const clipped: string[] = [];
    const unseen: string[] = [];
    const label = (el: Element) =>
      `${el.tagName.toLowerCase()}[${(el.getAttribute("aria-label") ?? el.textContent).trim().slice(0, 30)}]`;
    for (const el of document.querySelectorAll<HTMLElement>("button, a[href], input:not([type=hidden]), select, textarea, summary, td, th")) {
      if (el.closest("dialog:not([open])") || el.classList.contains("sr-only")) continue;
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0 || getComputedStyle(el).visibility === "hidden") continue;
      // The nearest box that scrolls or hides sideways overflow decides what the person sees.
      let box: HTMLElement | null = null;
      let hides = false;
      for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
        const ox = getComputedStyle(p).overflowX;
        if (ox === "auto" || ox === "scroll") {
          box = p;
          break;
        }
        if (ox === "hidden" || ox === "clip") {
          box = p;
          hides = true;
          break;
        }
      }
      const edge = box ? box.getBoundingClientRect() : { left: 0, right: window.innerWidth };
      if (r.right > edge.right + 1 || r.left < edge.left - 1) {
        // A control that is there but cannot be seen, or can only be reached by sideways scrolling
        // inside a box nobody is told about: a person on a phone does not find it.
        (hides || !box ? clipped : unseen).push(`${label(el)} (${String(Math.round(r.left))}..${String(Math.round(r.right))} of ${String(Math.round(edge.right))})`);
      }
    }
    return { sideways: root.scrollWidth - root.clientWidth, clipped, unseen };
  });
}

async function check(page: Page, what: string) {
  const m = await layout(page);
  expect.soft(m.sideways, `${what}: page scrolls sideways`).toBeLessThanOrEqual(0);
  expect.soft(m.clipped, `${what}: controls cut off`).toEqual([]);
  expect.soft(m.unseen, `${what}: buttons, links and table cells out of sight to the right in a box that scrolls sideways`).toEqual([]);
}

async function shot(page: Page, name: string, width: number) {
  if (!dir) return;
  await dark(page);
  await page.evaluate(() => {
    window.scrollTo(0, 0);
  });
  await page.waitForTimeout(250);
  await page.waitForFunction(() => document.getAnimations().length === 0);
  await page.screenshot({ path: `${dir}/phone-${name}-${String(width)}-dark.png`, fullPage: true, animations: "disabled" });
}

for (const size of SIZES) {
  test.describe(`${String(size.width)}x${String(size.height)}`, () => {
    test.beforeEach(async ({ page }) => {
      await page.setViewportSize(size);
      await signIn(page);
      await dark(page);
    });

    test("Settings: appearance, tokens, webhooks", async ({ page }) => {
      await page.goto("/settings");
      await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
      await expect(page.getByTestId("tokens-section")).toBeVisible();
      await check(page, "Settings");
      await shot(page, "settings", size.width);

      // A token's secret is long and shown once.
      const tokens = page.getByTestId("tokens-section");
      await tokens.getByRole("textbox", { name: "Token name" }).fill("phone check token with a rather long name to see how it wraps");
      await tokens.getByRole("button", { name: "Create token" }).click();
      await expect(page.getByTestId("secret-reveal")).toBeVisible();
      await check(page, "Settings with a token secret shown");
      await shot(page, "settings-token-secret", size.width);
      await page.getByRole("button", { name: "I have copied it" }).click();
      // The stack is shared with the other specs (p5 expects an empty token list).
      await tokens.getByRole("button", { name: /^Revoke phone check token/ }).click();
      await expect(page.getByText("No API tokens")).toBeVisible();
    });

    test("Settings: a token that is refused keeps its name", async ({ page }) => {
      await page.route("**/api/v1/tokens", async (route) => {
        if (route.request().method() !== "POST") return route.fallback();
        return route.fulfill({
          status: 409,
          contentType: "application/problem+json",
          body: JSON.stringify({ type: "urn:openspan03:problem:resource.conflict", title: "Conflict", status: 409, code: "resource.conflict", detail: "20 tokens exist already; delete one first" }),
        });
      });
      await page.goto("/settings");
      const tokens = page.getByTestId("tokens-section");
      const name = tokens.getByRole("textbox", { name: "Token name" });
      await name.fill("keep me");
      await tokens.getByRole("button", { name: "Create token" }).click();
      await expect(tokens.getByText(/20 tokens exist already/)).toBeVisible();
      await expect(name).toHaveValue("keep me");
      await check(page, "Settings, token refused");
    });

    test("Settings: the webhook form, and a refused address keeps what was typed", async ({ page }) => {
      await page.goto("/settings");
      await page.getByRole("button", { name: "Add a webhook" }).click();
      const form = page.getByRole("dialog");
      await expect(form).toBeVisible();
      const longPath = "a".repeat(180);
      await form.getByLabel("Name").fill("phone check hook");
      await form.getByLabel("Address").fill(`http://127.0.0.1:9/${longPath}`);
      await check(page, "Webhook form with a long address");
      await shot(page, "webhook-form", size.width);
      await form.getByRole("button", { name: /^(Add|Save)/ }).last().click();
      await expect(form.getByRole("alert").or(form.locator("[id$='-error']")).first()).toBeVisible();
      await expect(form.getByLabel("Name")).toHaveValue("phone check hook");
      await expect(form.getByLabel("Address")).toHaveValue(`http://127.0.0.1:9/${longPath}`);
      await check(page, "Webhook form after a refused address");
      await shot(page, "webhook-form-error", size.width);
    });

    test("Settings: a webhook in the list (a long address, the row's buttons)", async ({ page }) => {
      // The stack has no receiver a webhook could be saved for, so the list is answered here (shape of docs/api.md).
      const hook = {
        id: "w-phone",
        name: "Phone notifier for the loading dock and the north gate",
        url: `https://ntfy.example.org/${"yard-".repeat(30)}`,
        events: ["alert"],
        enabled: true,
        breaker: "closed",
        created_at: new Date().toISOString(),
      };
      await page.route("**/api/v1/webhooks", async (route) => {
        if (route.request().method() !== "GET") return route.fallback();
        return route.fulfill({ json: [hook] });
      });
      await page.goto("/settings");
      await expect(page.getByTestId("webhook-row")).toBeVisible();
      await check(page, "Settings with a webhook");
      await shot(page, "settings-webhook-row", size.width);
    });

    test("Settings > Models", async ({ page }) => {
      await page.goto("/settings/models");
      await expect(page.getByTestId("provider-card")).toHaveCount(5);
      await check(page, "Models");
      await shot(page, "models", size.width);
    });

    test("Memory: search and ask", async ({ page }) => {
      await page.goto("/memory");
      await expect(page.getByRole("heading", { level: 1, name: "Memory" })).toBeVisible();
      await check(page, "Memory");
      await shot(page, "memory", size.width);
      await page.getByPlaceholder("red van at the loading dock").fill("a person in a long red coat carrying several shopping bags across the car park");
      await page.getByRole("button", { name: "Search", exact: true }).click();
      await expect(page.getByTestId("memory-hit").or(page.getByText("Nothing remembered matches")).first()).toBeVisible({ timeout: 30_000 });
      await check(page, "Memory after a search");
      await shot(page, "memory-searched", size.width);
    });

    test("System: the Perception panel (a service that reports models and a problem)", async ({ page }) => {
      // The e2e stack has no perception service: the real status is answered with the details of a fake one
      // (shape of docs/api.md, and of the test suite's fake node).
      await page.route("**/api/v1/system/status", async (route) => {
        const real = (await (await route.fetch()).json()) as Record<string, unknown>;
        await route.fulfill({ json: { ...real, ...statusWith(PERCEPTION_PROBLEM, { state: "ready" }) } });
      });
      await page.goto("/system");
      const panel = page.getByTestId("perception-panel");
      await expect(panel.getByRole("heading", { name: "Perception" })).toBeVisible();
      await expect(panel.getByTestId("perception-model-owlv2")).toContainText("Default detector");
      await expect(panel.getByTestId("perception-problems")).toContainText("sam3: no --sam3-dir given");
      await panel.scrollIntoViewIfNeeded();
      await check(page, "System with the Perception panel");
      await shot(page, "system-perception", size.width);
    });

    test("System", async ({ page }) => {
      await page.goto("/system");
      await expect(page.getByRole("heading", { level: 1, name: "System" })).toBeVisible();
      await page.waitForTimeout(1_500);
      await check(page, "System");
      await shot(page, "system", size.width);
    });
  });
}

for (const size of [...SIZES, { width: 320, height: 640 }]) {
  test(`${String(size.width)}x${String(size.height)}: Events rows show the question, stream and time, with 44 px buttons`, async ({ page }) => {
    await page.route("**/api/v1/events?**", (route) =>
      route.fulfill({
        status: 200,
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          items: [
            { ...sampleEvent(1), from_state: "off", to_state: "on" },
            { ...sampleEvent(2), kind: "state_change", from_state: "unknown", to_state: "a_delivery_van_with_open_doors", question: "What stands in front of the loading dock at the moment?", stream_name: "Loading dock behind the main building", confirmed: false },
            { ...sampleEvent(3), kind: "alert", acknowledged: false },
            { ...sampleEvent(4), acknowledged: true },
            { ...sampleEvent(5), kind: "state_change", from_state: "yes", to_state: "unknown", acknowledged: false },
          ],
          next_cursor: null,
        }),
      }),
    );
    await signIn(page);
    await dark(page);
    await page.setViewportSize(size);
    await page.goto("/events");
    const rows = page.getByTestId("event-row");
    await expect(rows).toHaveCount(5);
    await check(page, "events");
    const measured = await rows.evaluateAll((all) =>
      all.map((row) => {
        const box = row.getBoundingClientRect();
        return {
          inside: [...row.querySelectorAll("*")].every((el) => {
            const r = el.getBoundingClientRect();
            return el.classList.contains("sr-only") || r.width === 0 || (r.top >= box.top && r.bottom <= box.bottom && r.right <= box.right);
          }),
          text: [...row.querySelectorAll("[data-event-text]")].map((el) => Math.round(el.getBoundingClientRect().width)),
          targets: [...row.querySelectorAll("a, button")].map((el) => Math.round(el.getBoundingClientRect().height)),
        };
      }),
    );
    for (const row of measured) {
      expect(row.inside).toBe(true);
      expect(row.text.length).toBe(3);
      for (const width of row.text) expect(width).toBeGreaterThanOrEqual(60);
      for (const height of row.targets) expect(height).toBeGreaterThanOrEqual(44);
    }
    await expect(rows.nth(2).getByRole("button", { name: /^Acknowledge / })).toBeVisible();
    await expect(rows.nth(2).getByRole("link", { name: /^Decision trace of / })).toBeVisible();
    await page.getByTestId("feed-scroller").scrollIntoViewIfNeeded();
    if (dir) await page.screenshot({ path: `${dir}/phone-events-${String(size.width)}-dark.png`, fullPage: true, animations: "disabled" });
  });
}
