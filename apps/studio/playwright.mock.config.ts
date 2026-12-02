/**
 * `npm run e2e:mock` (WEB-13, CI-03): the same demo spec against the mock build, with no backend and no LLM.
 * `npm run build:mock` must have produced `dist-mock/` first.
 */
import { defineConfig } from "@playwright/test";
import { baseConfig } from "./playwright.config.ts";

const PORT = 4174;

export default defineConfig({
  ...baseConfig,
  metadata: { mock: true },
  globalSetup: "./e2e/global-setup.mock.ts",
  use: { ...baseConfig.use, baseURL: `http://localhost:${PORT}` },
  webServer: {
    // `-s` answers every unknown path with index.html, as the router needs
    command: `npx serve -s dist-mock -l ${PORT} --no-clipboard`,
    url: `http://localhost:${PORT}`,
    reuseExistingServer: false,
    timeout: 60_000,
  },
});
