import type { Page } from "@playwright/test";

import { expect, expectNoSeriousA11yIssues, signIn, test } from "./fixtures";
import { shotAll } from "./shots";

/*
 * Camera templates, templates of your own, the Demo clips section and the public cams without a
 * picture area, on the REAL backend (./x e2e). A built-in template is used with a link that
 * nothing listens on (an HLS address under a documentation range): the stream is made but not
 * started, so nothing has to answer. Runs in Chromium at desktop width and in Firefox (the
 * owner's phone browser) at 390 and 360 px, where the same flows are walked through and no page
 * or dialog may reach past the screen. What this does not run: a clip of the Demo clips section
 * on the real model (p7.spec.ts does that on the mounted clips).
 */
const LINK = "http://192.0.2.10/e2e-templates/door.m3u8";
const PHONES = [
  { width: 390, height: 844 },
  { width: 360, height: 740 },
] as const;

test.describe.configure({ mode: "serial" });

test.afterAll(async ({ browser }) => {
  const page = await browser.newPage();
  try {
    await signIn(page);
    const streams = (await (await page.request.get("/api/v1/streams")).json()) as { id: string; name: string }[];
    for (const s of streams) {
      if (!s.name.startsWith("E2E ")) continue;
      await page.request.delete(`/api/v1/streams/${encodeURIComponent(s.id)}`);
    }
    const templates = (await (await page.request.get("/api/v1/camera-templates")).json()) as { id: string; name: string; builtin: boolean }[];
    for (const t of templates) {
      if (!t.builtin && t.name.startsWith("E2E ")) await page.request.delete(`/api/v1/camera-templates/${encodeURIComponent(t.id)}`);
    }
  } finally {
    await page.close();
  }
});

async function openTemplates(page: Page) {
  await page.goto("/templates");
  await expect(page.getByRole("heading", { level: 1, name: "Templates" })).toBeVisible();
  await expect(page.getByTestId("camera-template").first()).toBeVisible();
}

function card(page: Page, name: string) {
  return page.getByTestId("camera-template").filter({ has: page.getByRole("heading", { name }) });
}

/** Nothing reaches past the screen: the page, and the open dialog if there is one. */
async function expectFits(page: Page, what: string) {
  const m = await page.evaluate(() => {
    const root = document.documentElement;
    const dialog = document.querySelector("dialog[open]");
    const box = dialog?.getBoundingClientRect();
    return { sideways: root.scrollWidth - root.clientWidth, right: box?.right ?? 0, left: box?.left ?? 0, width: root.clientWidth };
  });
  expect(m.sideways, `${what}: page scrolls sideways`).toBeLessThanOrEqual(0);
  expect(m.right, `${what}: dialog past the right edge`).toBeLessThanOrEqual(m.width);
  expect(m.left, `${what}: dialog past the left edge`).toBeGreaterThanOrEqual(0);
}

async function waitForCheck(page: Page) {
  const dialog = page.getByTestId("use-template");
  // The link check answers (a preview card) or could not run: either way "Create" may go on.
  await expect(dialog.getByRole("button", { name: /Check|Checking/ })).toBeEnabled({ timeout: 20_000 });
  const anyway = dialog.getByRole("checkbox", { name: /Add it anyway/ });
  if (await anyway.isVisible()) await anyway.check();
}

// The flows below run in Chromium; the phone widths at the end run in Firefox.
test.describe("desktop", () => {
  test.skip(({ browserName }) => browserName === "firefox", "the desktop flows run in Chromium");

  test("the Templates page: four built-in templates, your own list, the Demo clips closed and apart", async ({ page }) => {
    await signIn(page);
    await openTemplates(page);
    await expect(page.locator('[data-testid="camera-template"][data-builtin="true"]')).toHaveCount(4);
    for (const name of ["Front door / entrance", "Driveway / parking", "Yard / wildlife feeder", "Shop or office interior"]) {
      await expect(card(page, name)).toBeVisible();
    }
    const door = card(page, "Front door / entrance");
    await expect(door.getByRole("button", { name: /Edit/ })).toHaveCount(0);
    await expect(door.getByRole("button", { name: /Delete/ })).toHaveCount(0);
    await expect(door.getByRole("button", { name: /Duplicate to edit/ })).toBeVisible();
    // The demo clips are a small closed section below, not the main thing.
    const clips = page.getByTestId("demo-clips");
    await expect(clips.getByRole("button", { name: "Show the demo clips" })).toHaveAttribute("aria-expanded", "false");
    await expect(page.getByTestId("demo-clip-card")).toHaveCount(0);
    const [templatesBox, clipsBox] = await Promise.all([door.boundingBox(), clips.boundingBox()]);
    expect(clipsBox?.y ?? 0).toBeGreaterThan(templatesBox?.y ?? 0);
    await expectNoSeriousA11yIssues(page);
    await shotAll(page, "real-camera-templates", true);
    await clips.getByRole("button", { name: "Show the demo clips" }).click();
    await expect(page.getByTestId("demo-clip-card")).toHaveCount(5);
    await expectNoSeriousA11yIssues(page);
    await shotAll(page, "real-demo-clips-section", true);
  });

  test("use a built-in template with your own link: one stream with its asks, not started", async ({ page }) => {
    await signIn(page);
    await openTemplates(page);
    const open = card(page, "Front door / entrance").getByRole("button", { name: /Use this template/ });
    await open.click();
    const dialog = page.getByTestId("use-template");
    await expect(dialog).toBeVisible();
    await expect(dialog.getByText("Questions to add (3 of 3)")).toBeVisible();
    // Focus moved into the dialog, and Escape gives it back to the button that opened it.
    await expect(dialog.locator(":focus")).toHaveCount(1);
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
    await expect(open).toBeFocused();
    await open.click();
    await dialog.getByRole("button", { name: "Create the stream" }).click();
    await expect(dialog.getByText("Paste the link of your camera.")).toBeVisible();
    await expect(dialog.getByLabel("Camera address or link")).toBeFocused();
    await dialog.getByLabel("Camera address or link").fill("ftp://cam.example/x");
    await dialog.getByLabel("Name of the stream").fill("E2E door");
    await dialog.getByRole("button", { name: "Create the stream" }).click();
    await expect(dialog.getByText(/starts with rtsp:\/\//)).toBeVisible();
    await dialog.getByLabel("Camera address or link").fill(LINK);
    await waitForCheck(page);
    await expectNoSeriousA11yIssues(page);
    await shotAll(page, "real-use-template-dialog");
    await dialog.getByRole("checkbox", { name: /How many people are in view/ }).uncheck(); // leave one out
    await dialog.getByRole("button", { name: "Create the stream" }).click();
    await page.waitForURL(/\/live\/[^/?]+$/, { timeout: 20_000 });
    const id = decodeURIComponent(new URL(page.url()).pathname.split("/").pop() ?? "");
    // The stream and its two asks are there, and nothing was started.
    const asks = (await (await page.request.get(`/api/v1/streams/${id}/asks`)).json()) as { question: string; spec: { alert: unknown } }[];
    expect(asks.map((a) => a.question)).toEqual(["Is a person at the door?", "Is a package on the ground near the door?"]);
    expect(asks[0]?.spec.alert, "the suggested alert is off unless ticked").toBeNull();
    const status = (await (await page.request.get(`/api/v1/streams/${id}/status`)).json()) as { state: string };
    expect(status.state).toBe("idle");
    await expect(page.getByRole("button", { name: /Start analysing/ })).toBeVisible();
    await expect(page.getByRole("heading", { level: 2, name: "Asks" })).toBeVisible();
  });

  test("a taken stream name stays on the form and creates nothing", async ({ page }) => {
    await signIn(page);
    await openTemplates(page);
    await card(page, "Driveway / parking").getByRole("button", { name: /Use this template/ }).click();
    const dialog = page.getByTestId("use-template");
    await dialog.getByLabel("Camera address or link").fill(LINK);
    await dialog.getByLabel("Name of the stream").fill("E2E door");
    await waitForCheck(page);
    await dialog.getByRole("button", { name: "Create the stream" }).click();
    await expect(dialog.getByText(/A stream with this name exists already/)).toBeVisible();
    await expect(dialog.getByLabel("Name of the stream")).toBeFocused();
    const streams = (await (await page.request.get("/api/v1/streams")).json()) as { name: string }[];
    expect(streams.filter((s) => s.name === "E2E door")).toHaveLength(1);
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
  });

  test("save a stream's asks as a template from the Asks menu, then edit, duplicate and delete templates", async ({ page }) => {
    await signIn(page);
    const streams = (await (await page.request.get("/api/v1/streams")).json()) as { id: string; name: string }[];
    const stream = streams.find((s) => s.name === "E2E door");
    expect(stream, "the stream of the previous test").toBeTruthy();
    await page.goto(`/live/${stream?.id ?? ""}`);
    await page.getByRole("button", { name: "More about the asks" }).click();
    await page.getByRole("menuitem", { name: /Save these asks as a template/ }).click();
    const editor = page.getByTestId("template-editor");
    await expect(editor.getByLabel("Name")).toHaveValue("Asks of E2E door");
    await expect(editor.getByTestId("editor-ask")).toHaveCount(2);
    await editor.getByLabel("Name").fill("E2E my door");
    await expectNoSeriousA11yIssues(page);
    await shotAll(page, "real-template-editor");
    await editor.getByRole("button", { name: /^Save the template/ }).click();
    await expect(page.getByTestId("saved-template")).toContainText("Saved as the template “E2E my door”");
    // On the Templates page: it is there, and the same name cannot be used twice.
    await openTemplates(page);
    await expect(card(page, "E2E my door")).toBeVisible();
    await card(page, "Front door / entrance").getByRole("button", { name: /Duplicate to edit/ }).click();
    await expect(editor.getByLabel("Name")).toHaveValue("Front door / entrance (copy)");
    await editor.getByLabel("Name").fill("e2e MY door");
    await editor.getByRole("button", { name: /^Save the template/ }).click();
    await expect(editor.getByText(/A template with this name exists already/)).toBeVisible();
    await expect(editor.getByLabel("Name")).toBeFocused();
    await editor.getByLabel("Name").fill("E2E front door copy");
    await editor.getByRole("button", { name: /^Save the template/ }).click();
    await expect(editor).toHaveCount(0);
    await expect(card(page, "E2E front door copy")).toBeVisible();
    // Edit: rename, add a question compiled from plain words, remove one.
    await card(page, "E2E front door copy").getByRole("button", { name: /^Edit/ }).click();
    await editor.getByRole("textbox", { name: "Add a question" }).fill("Is a bicycle leaning on the wall?");
    await editor.getByRole("textbox", { name: "Add a question" }).press("Enter");
    await editor.getByRole("button", { name: "Add to the template" }).click();
    await expect(editor.getByTestId("editor-ask")).toHaveCount(4);
    await editor.getByRole("button", { name: /Remove “Is a package on the ground near the door\?”/ }).click();
    await editor.getByLabel("Name").fill("E2E front door edited");
    await editor.getByRole("button", { name: "Save changes" }).click();
    await expect(editor).toHaveCount(0);
    const edited = card(page, "E2E front door edited");
    await expect(edited.getByText("Is a bicycle leaning on the wall?")).toBeVisible();
    await expect(edited.getByText("Is a package on the ground near the door?")).toHaveCount(0);
    // Delete asks first.
    await edited.getByRole("button", { name: /^Delete/ }).click();
    const confirm = page.getByTestId("delete-template");
    await confirm.getByRole("button", { name: "Keep it" }).click();
    await expect(edited).toBeVisible();
    await edited.getByRole("button", { name: /^Delete/ }).click();
    await confirm.getByRole("button", { name: "Delete template" }).click();
    await expect(edited).toHaveCount(0);
    const list = (await (await page.request.get("/api/v1/camera-templates")).json()) as { name: string; builtin: boolean }[];
    expect(list.filter((t) => t.builtin)).toHaveLength(4);
    expect(list.map((t) => t.name)).toContain("E2E my door");
    expect(list.map((t) => t.name)).not.toContain("E2E front door edited");
    // A built-in one cannot be changed through the API either.
    const refused = await page.request.patch("/api/v1/camera-templates/front-door", { data: { name: "Mine" } });
    expect(refused.status()).toBe(403);
  });

  test("add a template to a stream that exists: the same wording is left out", async ({ page }) => {
    await signIn(page);
    await openTemplates(page);
    await card(page, "E2E my door").getByRole("button", { name: /Add to a stream/ }).click();
    const dialog = page.getByTestId("add-to-stream");
    await dialog.getByRole("combobox", { name: "Stream" }).selectOption({ label: "E2E door" });
    await expectNoSeriousA11yIssues(page);
    await dialog.getByRole("button", { name: "Add the questions" }).click();
    const result = dialog.getByTestId("add-to-stream-result");
    await expect(result).toContainText("Nothing new to add.");
    await expect(result).toContainText("2 questions left out because the stream already asks them");
    await dialog.getByRole("button", { name: "Close" }).click();
    await expect(dialog).toHaveCount(0);
  });

  test("the public cams have no picture area and no placeholder", async ({ page }) => {
    await signIn(page);
    await page.goto("/webcams");
    await expect(page.getByRole("heading", { level: 1, name: "Public cams" })).toBeVisible();
    await expect(page.getByTestId("webcam").first()).toBeVisible();
    await expect(page.getByTestId("cam-placeholder")).toHaveCount(0);
    await expect(page.getByText(/No preview/)).toHaveCount(0);
    await expect(page.locator("main img")).toHaveCount(0);
    const first = page.getByTestId("webcam").first();
    await expect(first.getByRole("button", { name: /Watch this/ })).toBeVisible();
    await expect(first.getByTestId("cam-terms")).toBeVisible();
    await expectNoSeriousA11yIssues(page);
    await shotAll(page, "real-webcams-no-placeholder", false);
  });
});

test.describe("at phone width", () => {
  for (const size of PHONES) {
    test(`${String(size.width)} px: templates, the dialogs, the editor and the public cams fit the screen`, async ({ page }, info) => {
      test.skip(!info.project.name.includes("firefox"), "the phone widths run in Firefox");
      await page.setViewportSize(size);
      await signIn(page);
      await openTemplates(page);
      await expectFits(page, "Templates");
      await card(page, "Yard / wildlife feeder").getByRole("button", { name: /Use this template/ }).click();
      await expect(page.getByTestId("use-template")).toBeVisible();
      await expectFits(page, "Use this template");
      await page.keyboard.press("Escape");
      await card(page, "Yard / wildlife feeder").getByRole("button", { name: /Duplicate to edit/ }).click();
      await expect(page.getByTestId("template-editor")).toBeVisible();
      await expectFits(page, "Template editor");
      await page.keyboard.press("Escape");
      await page.getByTestId("demo-clips").getByRole("button", { name: /demo clips/ }).click();
      await expect(page.getByTestId("demo-clip-card").first()).toBeVisible();
      await expectFits(page, "Demo clips");
      await page.goto("/webcams");
      await expect(page.getByTestId("webcam").first()).toBeVisible();
      await expectFits(page, "Public cams");
    });
  }
});
