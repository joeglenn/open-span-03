import { existsSync, writeFileSync } from "node:fs";

import { expect, type Page } from "@playwright/test";

import { expectNoSeriousA11yIssues, signIn, test } from "./fixtures";
import { addAsks, HERON_CLIP, REAL_MEDIA, restartRun, TRUTH_CLIP, uploadAndWatch, waitForAnalysis } from "./media";

/*
 * Screenshots for the README (docs/img/README.md says how each was made). Written only when
 * OPENSPAN03_REVIEW_DIR is set, as `readme-*.png`, dark theme, 1440 px wide. The backend is the real
 * one with real footage; on `./x e2e` the answers come from the stack's truth server, not from a model.
 * Run: OPENSPAN03_REVIEW_DIR=<dir> ./x e2e --project readme (truth server), or the same on
 * `./x e2e-stack` with OPENSPAN03_E2E_FAST_URL, _DEEP_URL, _PERCEPTION_URL, _EMBED_URL and _INFERENCE_KEY_FILE
 * (real models; heatmaps, boxes and notes need them). OPENSPAN03_E2E_GENERAL_CLIP=gen007.mp4
 * picks the highway clip. The "models" test shows the stack's own address: run it on the truth stack only.
 * The three "sample" tests (people, animals, an object in a state) need the real models and the demo
 * clips (OPENSPAN03_REAL_CLIPS/demos/{security,wildlife,robot}-v1.mp4); they are skipped without them.
 * OPENSPAN03_SAMPLE_AT picks the moments, e.g. "people=84;animals=6,7.5;state=20,23" (seconds into the clip;
 * several moments make one picture each, from the same run).
 */
const dir = process.env.OPENSPAN03_REVIEW_DIR;
test.skip(!dir, "set OPENSPAN03_REVIEW_DIR to write the README screenshots");
test.describe.configure({ mode: "serial" });

const STREAM_NAME = "Highway at dusk";
const ASKS = ["Are there cars in the frame?", "How many cars are visible?", "Is there a truck in the frame?", "Are the street lights on?"];
let streamId = "";

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    window.localStorage.setItem("openspan03-theme", "dark");
  });
  await page.setViewportSize({ width: 1440, height: 900 });
});

async function shot(page: Page, name: string) {
  await page.evaluate(() => {
    window.scrollTo(0, 0);
  });
  await page.waitForTimeout(600);
  await page.waitForFunction(() => document.getAnimations().every((a) => a.effect?.getComputedTiming().iterations === Infinity));
  await page.screenshot({ path: `${dir ?? "."}/readme-${name}.png`, animations: "disabled" });
}

test("a stream with real footage and its asks", async ({ page }) => {
  test.skip(!TRUTH_CLIP, "needs the real API of ./x e2e");
  test.setTimeout(600_000);
  await signIn(page);
  streamId = await uploadAndWatch(page, REAL_MEDIA ? `${REAL_MEDIA}/general.mp4` : HERON_CLIP, STREAM_NAME);
  await addAsks(page, streamId, REAL_MEDIA ? ASKS : ["Is there a bird in the frame?", "How many birds are visible?"]);
  await waitForAnalysis(page, streamId, 1);
  await restartRun(page, streamId);
  await waitForAnalysis(page, streamId, 80_000);
});

test("watch view", async ({ page }) => {
  test.setTimeout(180_000);
  await signIn(page);
  // Heatmaps and boxes are drawn from the beats the page receives while a run goes: analyse the file once more,
  // wait until the run has a few seconds behind it, then park the video inside them.
  await restartRun(page, streamId);
  await page.goto(`/live/${encodeURIComponent(streamId)}`);
  await page.getByRole("article").first().waitFor({ timeout: 20_000 });
  await page.getByTestId(/^ribbon-track-/).first().waitFor();
  await waitForAnalysis(page, streamId, 9_000);
  await page.evaluate(() => {
    const v = document.querySelector("video");
    if (v) {
      v.pause();
      v.currentTime = 1.6;
    }
  });
  await page.waitForTimeout(1_200);
  await page.evaluate(() => {
    window.scrollTo(0, 0);
  });
  // From the top of the page down to the end of the first control of the stream settings (High detail),
  // so the picture shows the video, the asks with their answers, the ribbon and the events, not the
  // whole settings column (1440 x about 1150 px).
  const bottom = await page.evaluate(() => {
    const first = document.querySelector('[data-testid="stream-settings"]')?.children[1];
    return first ? first.getBoundingClientRect().bottom + window.scrollY + 16 : null;
  });
  if (bottom === null) throw new Error("no stream settings on the page");
  await page.screenshot({
    path: `${dir ?? "."}/readme-watch.png`,
    fullPage: true,
    animations: "disabled",
    clip: { x: 0, y: 0, width: 1440, height: Math.ceil(bottom) },
  });
});

test("adding an ask", async ({ page }) => {
  test.setTimeout(120_000);
  await signIn(page);
  await page.goto(`/live/${encodeURIComponent(streamId)}`);
  await page.getByRole("textbox", { name: "Ask anything about this stream" }).fill("Is a white van in the left lane?");
  await page.keyboard.press("Enter");
  await page.getByTestId("ask-preview-line").waitFor();
  // The asks column and the preview under it, cut from a whole-page picture.
  await page.evaluate(() => {
    window.scrollTo(0, 0);
  });
  await page.waitForTimeout(600);
  const first = await page.getByRole("article").first().boundingBox();
  const line = await page.getByTestId("ask-preview-line").boundingBox();
  if (!first || !line) throw new Error("no asks column");
  const top = Math.max(0, first.y - 56);
  await page.screenshot({
    path: `${dir ?? "."}/readme-ask-preview.png`,
    fullPage: true,
    animations: "disabled",
    clip: { x: 990, y: top, width: 450, height: line.y + line.height + 72 - top },
  });
  await page.getByRole("button", { name: "Advanced…" }).click();
  await page.getByRole("dialog", { name: "New ask: Advanced" }).waitFor();
  await shot(page, "ask-advanced");
});

test("memory", async ({ page }) => {
  test.setTimeout(120_000);
  await signIn(page);
  await page.goto("/memory");
  await page.getByRole("textbox", { name: "Look for" }).fill("headlights");
  await page.getByRole("button", { name: "Search" }).click();
  const noted = await page.getByTestId("memory-hit").first().waitFor({ timeout: 10_000 }).then(() => true, () => false);
  test.skip(!noted, "no notes on this stack: they need a deep model");
  const panel = page.getByTestId("ask-panel");
  await panel.getByRole("textbox", { name: "Question about the past" }).fill("Were the car headlights on?");
  await panel.getByRole("button", { name: "Ask" }).click();
  await expect(panel.getByTestId("ask-result")).toHaveAttribute("data-phase", /done|no_evidence/, { timeout: 90_000 });
  await page.waitForTimeout(1_000);
  await shot(page, "memory");
});

test("system", async ({ page }) => {
  test.setTimeout(120_000);
  await signIn(page);
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "System" }).click();
  await page.getByRole("rowheader", { name: "fast", exact: true }).waitFor();
  await page.waitForTimeout(1_500);
  // The endpoints and the Perception panel, 1440 x 1260 from the top of the page (taller than the other pictures).
  await expect(page.getByTestId("perception-panel")).toBeVisible();
  await page.evaluate(() => {
    window.scrollTo(0, 0);
  });
  await page.waitForTimeout(600);
  await page.screenshot({ path: `${dir ?? "."}/readme-system.png`, fullPage: true, animations: "disabled", clip: { x: 0, y: 0, width: 1440, height: 1260 } });
});

// The Templates page (docs/templates.md): on a stack with the perception service it has no note about a missing one.
// One template of the user's own with a neutral name sits among the four built-in ones. No link is typed anywhere.
test("templates page", async ({ page }) => {
  test.setTimeout(120_000);
  await signIn(page);
  const made = await page.request.post("/api/v1/camera-templates", {
    data: { name: "Back garden", description: "A camera over the lawn and the shed.", asks: [{ question: "Is the shed door open?" }, { question: "Is a cat on the lawn?" }] },
  });
  expect(made.ok()).toBe(true);
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Templates" }).click();
  await expect(page.getByTestId("camera-template")).toHaveCount(5);
  await expect(page.getByTestId("perception-note")).toHaveCount(0);
  await page.evaluate(() => {
    window.scrollTo(0, 0);
  });
  await page.waitForTimeout(800);
  await page.screenshot({ path: `${dir ?? "."}/readme-templates.png`, fullPage: true, animations: "disabled", clip: { x: 0, y: 0, width: 1440, height: 1200 } });
});

// Not run on the stack with a real model: the address of the model server is on this page.
test("models", async ({ page }) => {
  test.setTimeout(180_000);
  await signIn(page);
  await page.goto("/settings/models");
  await expect(page.getByTestId("provider-card")).toHaveCount(5);
  await expect(page.getByTestId("provider-card").first().getByTestId("state-chip")).toHaveText("Ready", { timeout: 30_000 });
  await expectNoSeriousA11yIssues(page);
  await page.evaluate(() => {
    window.scrollTo(0, 0);
  });
  await page.waitForTimeout(600);
  await page.screenshot({ path: `${dir ?? "."}/readme-models.png`, fullPage: true, animations: "disabled", clip: { x: 0, y: 0, width: 1440, height: 1218 } });
});

/*
 * Sample pictures: one real clip of a demo template, some of the template's own asks (spec and all, from
 * GET /templates), one run with the real models, the video parked at a moment and the video with
 * its overlays plus the ask cards cut from the page (Playwright's clip, nothing edited afterwards).
 * The stream settings and the new-ask box are hidden by the test (display none on the element) so the asks sit
 * next to the video; nothing else on the page is changed. The moment is chosen by looking (see docs/img/README.md).
 */
const SAMPLES = [
  {
    kind: "people",
    file: "sample-people.mp4",
    stream: "Entrance camera",
    template: "security",
    questions: ["Is anyone in the entrance hall?", "Has someone come in through the doors?"],
    at: [68],
  },
  {
    kind: "animals",
    file: "sample-animals.mp4",
    stream: "Wildlife camera trap",
    template: "wildlife",
    questions: ["Has a deer visited?", "Which animal is in view?", "How many animals are visible?"],
    at: [8.5],
  },
  {
    kind: "state",
    file: "sample-state.mp4",
    stream: "Robot arm",
    template: "robot",
    questions: ["Where is the marker?", "Has the marker been put in the cup?", "Is the robot arm moving?"],
    at: [10],
  },
] as const;

/** The moments of one sample: OPENSPAN03_SAMPLE_AT ("people=84;animals=6,7.5") or the default. */
function momentsOf(kind: string, fallback: readonly number[]): number[] {
  for (const part of (process.env.OPENSPAN03_SAMPLE_AT ?? "").split(";")) {
    const [name, list] = part.split("=");
    if (name?.trim() === kind && list) return list.split(",").map(Number).filter((n) => Number.isFinite(n));
  }
  return [...fallback];
}

/** Save the template's own asks (question and spec as shipped) on a stream. */
async function addTemplateAsks(page: Page, streamId: string, templateId: string, questions: readonly string[]): Promise<void> {
  const failures = await page.evaluate(
    async ({ streamId, templateId, questions }) => {
      const bad: string[] = [];
      const all = (await (await fetch("/api/v1/templates")).json()) as { id: string; asks: { question: string; spec: unknown }[] }[];
      const asks = all.find((t) => t.id === templateId)?.asks ?? [];
      for (const question of questions) {
        const ask = asks.find((a) => a.question === question);
        if (!ask?.spec) {
          bad.push(`${question}: not in template ${templateId}`);
          continue;
        }
        const saved = await fetch(`/api/v1/streams/${encodeURIComponent(streamId)}/asks`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ question, spec: ask.spec, enabled: true }),
        });
        if (!saved.ok) bad.push(`${question}: save ${String(saved.status)}`);
      }
      return bad;
    },
    { streamId, templateId, questions },
  );
  expect(failures).toEqual([]);
}

for (const sample of SAMPLES) {
  test(`sample: ${sample.kind}`, async ({ page }) => {
    const file = REAL_MEDIA ? `${REAL_MEDIA}/${sample.file}` : "";
    test.skip(!process.env.E2E_REAL_MODELS, "needs real model servers (./x e2e-stack with OPENSPAN03_E2E_FAST_URL)");
    test.skip(!file || !existsSync(file), `needs ${sample.file} from OPENSPAN03_REAL_CLIPS/demos`);
    test.setTimeout(900_000);
    await signIn(page);
    const id = await uploadAndWatch(page, file, `${sample.stream} (sample)`);
    await addTemplateAsks(page, id, sample.template, sample.questions);
    await restartRun(page, id);
    await page.goto(`/live/${encodeURIComponent(id)}`);
    await page.getByRole("article").first().waitFor({ timeout: 20_000 });
    await page.getByTestId(/^ribbon-track-/).first().waitFor();
    test.skip((await page.getByTestId("video-stage").getAttribute("data-source")) === "frames-fallback", "this browser cannot play the clip (MPEG-4 part 2): make an H.264 copy, see docs/img/README.md");
    // The page draws boxes and heatmaps from the beats it receives while the run goes (it keeps the last 64 results
    // of each ask): so, as for the watch view above, park the video at the moment while the run is a few seconds
    // past it, never after the run has ended.
    for (const at of [...momentsOf(sample.kind, sample.at)].sort((a, b) => a - b)) {
      await waitForAnalysis(page, id, at * 1000 + 3_000, 800_000);
      const state = await page.evaluate(async (sid) => ((await (await fetch(`/api/v1/streams/${encodeURIComponent(sid)}/status`)).json()) as { state: string }).state, id);
      if (state !== "running") throw new Error(`the run is ${state} at ${String(at)} s: overlays are only drawn while it goes`);
      await page.evaluate((t) => {
        const v = document.querySelector("video");
        if (v) {
          v.pause();
          v.currentTime = t;
        }
      }, at);
      await page.waitForTimeout(2_000);
      // The stream settings and the box for a new ask are hidden (the page's CSP refuses a style rule, so set it on the element).
      await page.evaluate(() => {
        const panel = document.querySelector<HTMLElement>('[data-testid="stream-settings"]');
        if (panel) panel.style.display = "none";
        const box = document.querySelector<HTMLElement>('input[placeholder^="Ask anything"]')?.closest("form");
        if (box) box.style.display = "none";
        window.scrollTo(0, 0);
      });
      await page.waitForTimeout(500);
      const title = await page.getByRole("heading", { level: 1, name: "Live" }).boundingBox();
      const stage = await page.getByTestId("video-stage").boundingBox();
      if (!title || !stage) throw new Error("no watch layout");
      const top = Math.max(0, title.y - 12);
      // The same size for every sample: from the title row down to just under the overlay chips and the last ask card,
      // above the decision ribbon.
      const bottom = top + 612;
      const lastCard = await page.getByRole("article").last().boundingBox();
      if (!lastCard || lastCard.y + lastCard.height > bottom - 4) throw new Error("the ask cards do not fit the picture");
      const several = momentsOf(sample.kind, sample.at).length > 1;
      const name = `readme-sample-${sample.kind}${several ? `-${String(at)}s` : ""}`;
      await page.screenshot({ path: `${dir ?? "."}/${name}.png`, fullPage: true, animations: "disabled", clip: { x: 0, y: top, width: 1440, height: bottom - top } });
      const cards = await page.getByRole("article").allInnerTexts();
      writeFileSync(`${dir ?? "."}/${name}.txt`, `${sample.kind} at ${String(at)} s\nclip box ${JSON.stringify({ top, bottom, stage, lastCard })}\n${cards.join("\n---\n")}\n`);
    }
  });
}
