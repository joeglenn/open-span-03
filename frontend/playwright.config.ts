import { defineConfig, devices } from "@playwright/test";

// Runs inside Playwright's official image against the e2e compose stack (`./x e2e`).
//
// The `p5` project (monitors, live, events, memory, settings) gets a fake webcam fed from
// a real clip (E2E_WEBCAM, an MJPEG file made by ./x e2e from the bench); its tests reach
// the app on localhost, a secure context (e2e/p5.spec.ts). The `smoke` project uses the
// stack's plain-HTTP address, so the "needs HTTPS" note is tested there.
const webcam = process.env.E2E_WEBCAM;
const base = process.env.E2E_BASE_URL ?? "http://localhost:4173";
const captureArgs = [
  "--use-fake-ui-for-media-stream",
  "--use-fake-device-for-media-stream",
  ...(webcam ? [`--use-file-for-fake-video-capture=${webcam}`] : []),
];

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  forbidOnly: true,
  retries: 0,
  reporter: [["list"]],
  outputDir: "test-results",
  use: {
    baseURL: base,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [
    // smoke runs first (first-run setup), then the Watch view; `./x e2e-stack` runs both
    // against the production stack, so the Watch view is checked under the real CSP too.
    { name: "smoke", testMatch: /(smoke|smoke2|watch|watch-capture)\.spec\.ts/, use: { ...devices["Desktop Chrome"] } },
    {
      name: "review",
      testMatch: /review\.spec\.ts/,
      dependencies: ["smoke"],
      use: { ...devices["Desktop Chrome"] },
    },
    // README screenshots (only with OPENSPAN03_REVIEW_DIR; docs/img/README.md).
    {
      name: "readme",
      testMatch: /readme-shots\.spec\.ts/,
      dependencies: ["smoke"],
      use: { ...devices["Desktop Chrome"] },
    },
    // Settings > Models on the real backend (the stand-in fast server), and at phone widths in Firefox.
    { name: "models", testMatch: /models\.spec\.ts/, dependencies: ["smoke"], use: { ...devices["Desktop Chrome"] } },
    {
      name: "models-firefox",
      testMatch: /models-mobile\.spec\.ts/,
      dependencies: ["smoke"],
      use: { ...devices["Desktop Firefox"] },
    },
    {
      name: "p7",
      testMatch: /p7\.spec\.ts/,
      dependencies: ["smoke"],
      use: { ...devices["Desktop Chrome"] },
    },
    // The phone header, in Firefox (the owner's browser) at 390x844 and 360x740; Playwright's
    // image carries Firefox already, nothing is installed for it.
    {
      name: "mobile-firefox",
      testMatch: /mobile\.spec\.ts/,
      dependencies: ["smoke"],
      use: { ...devices["Desktop Firefox"] },
    },
    // Camera templates, templates of your own, the Demo clips section, public cams without a picture
    // area: the flows in Chromium, the phone widths (390 and 360 px) in Firefox. The template trial
    // (template-trial.spec.ts) runs here too; it skips without real model servers.
    {
      name: "templates",
      testMatch: /(camera-templates|template-trial)\.spec\.ts/,
      dependencies: ["smoke"],
      use: { ...devices["Desktop Chrome"] },
    },
    {
      name: "templates-firefox",
      testMatch: /camera-templates\.spec\.ts/,
      dependencies: ["smoke"],
      use: { ...devices["Desktop Firefox"] },
    },
    // Settings (tokens, webhooks, models), Memory search and System at 390 and 360 px, dark, in Firefox.
    {
      name: "phone-pages",
      testMatch: /phone-pages\.spec\.ts/,
      dependencies: ["smoke"],
      use: { ...devices["Desktop Firefox"] },
    },
    // Public webcams and High detail on the real backend: a local HLS source, this install's own
    // cam list; no internet. After p8 (which changes and restores the admin password).
    {
      name: "webcams",
      testMatch: /webcams\.spec\.ts/,
      dependencies: ["smoke"],
      use: { ...devices["Desktop Chrome"] },
    },
    // Memory search method, Disk and Memory, engine reasons, the database that does not answer,
    // alerts sent late (real backend where the stack can be in the state, faked where not).
    {
      name: "ops",
      testMatch: /ops\.spec\.ts/,
      dependencies: ["smoke"],
      use: { ...devices["Desktop Chrome"] },
    },
    // Picture size on the real backend with real footage; the phone width again in Firefox
    // (the owner's browser): its test runs there, the desktop flow skips itself.
    {
      name: "picturesize",
      testMatch: /picture-size\.spec\.ts/,
      dependencies: ["smoke"],
      use: { ...devices["Desktop Chrome"] },
    },
    {
      name: "picturesize-firefox",
      testMatch: /picture-size\.spec\.ts/,
      dependencies: ["smoke"],
      use: { ...devices["Desktop Firefox"] },
    },
    // Retention and disk use on the real backend: the Watch view's setting, the camera form's
    // note and the System page's disk use per stream, at desktop and phone width.
    {
      name: "retention",
      testMatch: /retention\.spec\.ts/,
      dependencies: ["smoke"],
      use: { ...devices["Desktop Chrome"] },
    },
    {
      name: "retention-firefox",
      testMatch: /retention\.spec\.ts/,
      dependencies: ["smoke"],
      use: { ...devices["Desktop Firefox"] },
    },
    // Manual, outside the gate: two real public cams through the real app (needs the internet and
    // E2E_REAL_CAMS=1; without it every test skips).
    {
      name: "realcams",
      testMatch: /real-cams\.spec\.ts/,
      dependencies: ["smoke"],
      use: { ...devices["Desktop Chrome"] },
    },
    {
      name: "p5",
      testMatch: /p5\.spec\.ts/,
      dependencies: ["smoke"],
      use: { ...devices["Desktop Chrome"], launchOptions: { args: captureArgs } },
    },
    // The password change: last, because the test changes the admin password (and puts it back).
    {
      name: "p8",
      testMatch: /password\.spec\.ts/,
      dependencies: ["smoke"],
      use: { ...devices["Desktop Chrome"] },
    },
  ],
});
