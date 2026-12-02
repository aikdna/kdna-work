import { defineConfig, devices } from "@playwright/test";
import { loadLiveEnvironment } from "./e2e-live/environment.ts";

// LIVE smoke config — only an explicit isolated launcher environment is accepted.
// Deliberately separate from playwright.config.ts (testDir ./e2e), so `npm run e2e` and CI never
// pick these up. No launcher or no authorized model means NOT_RUN, never silent skip.
// Nondeterministic and costs a few model tokens per run — a confidence smoke, not an assertion gate.
const environment = loadLiveEnvironment();

export default defineConfig({
  testDir: "./e2e-live",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [["list"]],
  // Model + tool execution take real time.
  timeout: 180_000,
  use: {
    baseURL: environment.frontend,
    trace: "on-first-retry",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  // Only the explicit launcher owns services. Never start/reuse a user server here.
});
