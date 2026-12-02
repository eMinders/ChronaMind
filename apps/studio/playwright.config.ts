/**
 * `npm run e2e:live` (WEB-12): the demo script, journeys J1–J5, in Chromium against the live stack.
 *
 * Prerequisites: `uv run --project apps/api python tools/demo/up.py` and `npm run dev` (Studio on :5173). The global
 * setup re-seeds Layla, so the spec can run again and again. `npm run e2e:mock` runs the same spec against the mock
 * build instead (`playwright.mock.config.ts`).
 */
import { defineConfig, devices } from "@playwright/test";

export const baseConfig = defineConfig({
  testDir: "./e2e",
  testMatch: "demo.spec.ts",
  outputDir: "./test-results",
  // one demo story is one browser session: the journeys share the account J1 creates
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 180_000,
  expect: { timeout: 10_000 },
  reporter: [["list"]],
  use: {
    ...devices["Desktop Chrome"],
    // kept only when a test fails: trace, screenshot and video in test-results/
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "retain-on-failure",
  },
});

export default defineConfig({
  ...baseConfig,
  globalSetup: "./e2e/global-setup.ts",
  use: { ...baseConfig.use, baseURL: "http://localhost:5173" },
});
