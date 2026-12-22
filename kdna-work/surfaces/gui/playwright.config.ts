import os from "node:os";
import { defineConfig, devices } from "@playwright/test";

// E2E harness for the GUI. Tests are hermetic: every /v1 request and the event WebSocket are mocked
// at the network layer (see e2e/fixtures.ts), so they run without the Python backend and never
// mutate real state — safe for CI and for asserting regressions in the interaction flows.
const PORT = 5199;
// Production preview serves static chunks with little CPU overhead, so the local default of
// 50% cores (4 on an 8-core machine) leaves capacity idle; 75% cut the full suite's wall time
// by ~25% in profiling without changing results. CI stays on Playwright's conservative 2.
const workers = process.env.CI ? 2 : Math.max(2, Math.min(8, Math.floor(os.availableParallelism() * 0.75)));

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  workers,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? "line" : [["list"]],
  use: {
    baseURL: `http://localhost:${PORT}`,
    trace: "on-first-retry",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: {
    // Build once and serve the production bundle on a dedicated port (never collides with a
    // running `npm run dev` on 5173). Production chunks avoid Vite's per-page module waterfall
    // in dev mode, which is the other main source of startup time across the suite.
    command: `npx --no-install vite build && npx --no-install vite preview --port ${PORT} --strictPort`,
    url: `http://localhost:${PORT}`,
    reuseExistingServer: !process.env.CI,
    timeout: 120_000,
  },
});
