import { defineConfig } from "@playwright/test";
import baseConfig from "./playwright.config";

// Stable, <2 minute smoke slice for fast PR feedback: core boot, chat/approval, onboarding,
// settings/provider wiring, KDNA journey persistence and the main shell flows. Full coverage
// stays in `npm run e2e` (`playwright.config.ts`); this config never weakens any assertion.
export default defineConfig({
  ...baseConfig,
  testMatch: [
    "e2e/smoke.spec.ts",
    "e2e/boot.spec.ts",
    "e2e/chat.spec.ts",
    "e2e/approval-card.spec.ts",
    "e2e/composer.spec.ts",
    "e2e/session-shell.spec.ts",
    "e2e/onboarding.spec.ts",
    "e2e/settings.spec.ts",
    "e2e/inbox.spec.ts",
    "e2e/provider-keys.spec.ts",
    "e2e/connector-page.spec.ts",
    "e2e/kdna-journey-persistence.spec.ts",
  ],
});
