import { existsSync, mkdirSync, writeFileSync } from "node:fs";

import { expect, signIn, test } from "./fixtures";
import { REAL_MEDIA, restartRun, uploadAndWatch, waitForAnalysis } from "./media";

/*
 * The trial of docs/templates.md ("What was tried on real pictures"), a manual run: a built-in camera
 * template applied to a real demo clip with the real models, and the decisions of the run written to a
 * JSON log (docs/benchmarks/data/template-trial-*.json; bench/template-trial/summarize.py prints the table).
 *
 *   OPENSPAN03_REAL_CLIPS=<bench dir with demos/{security,wildlife}-v1*.mp4> OPENSPAN03_E2E_FAST_URL=... \
 *   OPENSPAN03_REVIEW_DIR=<an output dir> ./x e2e-stack --project=templates --no-deps e2e/smoke.spec.ts e2e/template-trial.spec.ts
 *
 * (hold the GPU lock while it runs; the model servers are the real ones, see docs/img/README.md; smoke.spec.ts
 * signs the admin in first). Skipped without real model servers and the clips; the gate never runs it for real.
 */
const out = process.env.OPENSPAN03_REVIEW_DIR ?? ".";
const CASES = [
  { file: "sample-people.mp4", clip: "security-v1.mp4", template: "front-door", name: "Trial front door", seconds: 90 },
  { file: "sample-animals.mp4", clip: "wildlife-v1-h264.mp4", template: "yard", name: "Trial yard", seconds: 40 },
] as const;

for (const c of CASES) {
  test(`trial: ${c.template} on ${c.clip}`, async ({ page }) => {
    test.setTimeout(900_000);
    const file = REAL_MEDIA ? `${REAL_MEDIA}/${c.file}` : "";
    test.skip(!process.env.E2E_REAL_MODELS, "needs real model servers (./x e2e-stack with OPENSPAN03_E2E_FAST_URL)");
    test.skip(!file || !existsSync(file), `needs ${c.clip} from OPENSPAN03_REAL_CLIPS/demos`);
    await signIn(page);
    const id = await uploadAndWatch(page, file, c.name);
    const applied = await page.evaluate(
      async ({ id, template }) => {
        const r = await fetch(`/api/v1/camera-templates/${template}/apply`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ stream_id: id }),
        });
        return r.status;
      },
      { id, template: c.template },
    );
    expect(applied).toBe(201);
    await restartRun(page, id);
    await waitForAnalysis(page, id, c.seconds * 1000 - 500, 800_000);
    const log = await page.evaluate(async (sid) => {
      const get = async (path: string): Promise<unknown> => (await fetch(path)).json();
      const runs = (await get(`/api/v1/streams/${encodeURIComponent(sid)}/runs`)) as { id: string }[];
      const run = runs[0]?.id ?? "";
      const asks = (await get(`/api/v1/streams/${encodeURIComponent(sid)}/asks`)) as { id: string; question: string }[];
      const decisions = await get(`/api/v1/runs/${run}/decisions?max_points=2000`);
      return { run, asks: asks.map((a) => ({ id: a.id, question: a.question })), decisions };
    }, id);
    mkdirSync(out, { recursive: true });
    writeFileSync(`${out}/template-trial-${c.template}.json`, JSON.stringify({ template: c.template, clip: c.clip, ...log }));
  });
}
