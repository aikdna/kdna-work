import {defineConfig} from "@playwright/test";
import base from "./playwright.config";
import {mkdtempSync, rmSync} from "node:fs";
import {tmpdir} from "node:os";
import path from "node:path";

// Vite's normal dev mode reads a local sidecar token. This test server gets an empty,
// disposable state root and explicit fictional endpoints/token, including in retry traces.
const stateDir = mkdtempSync(path.join(tmpdir(), "kdna-ui-contract-"));
process.once("exit", () => rmSync(stateDir, {recursive: true, force: true}));

// Dedicated hermetic gate. Never silently attach to a different process on the test port.
export default defineConfig({
  ...base,
  testMatch: ["assistant-workspace.spec.ts", "subpages-audit.spec.ts", "rail-mode-stability.spec.ts", "subpage-contract.spec.ts", "project-detail.spec.ts", "project-followup.spec.ts", "employee-layout.spec.ts", "session-intro.spec.ts", "project-home.spec.ts", "layout-interactions.spec.ts", "shared-conversation-shell.spec.ts", "response-dock-overflow.spec.ts", "employee-work-records.spec.ts", "tasks-surface.spec.ts", "hud.spec.ts", "kdna-studio.spec.ts", "kdna-menu.spec.ts", "kdna-workbench.spec.ts", "kdna-journey.spec.ts", "kdna-journey-persistence.spec.ts", "kdna-personal.spec.ts", "work-home-intro.spec.ts"],
  workers: 1,
  // A host can use its installed Chrome without downloading another browser.
  // CI keeps the bundled Chromium default when the override is absent.
  projects: base.projects?.map(project => ({...project, use: {...project.use,
    ...(process.env.KDNA_UI_BROWSER_CHANNEL ? {channel: process.env.KDNA_UI_BROWSER_CHANNEL} : {}),
  }})),
  webServer: {
    ...base.webServer,
    reuseExistingServer: false,
    env: {
      COWORKER_STATE_DIR: stateDir,
      VITE_COWORKER_HTTP: "http://127.0.0.1:1",
      VITE_COWORKER_WS: "ws://127.0.0.1:1",
      VITE_COWORKER_API_TOKEN: "synthetic-ui-contract-only",
    },
  },
});
