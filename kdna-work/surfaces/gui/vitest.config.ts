import fs from "node:fs";
import path from "node:path";
import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

const pkgVersion = (() => {
  try {
    const pkg = JSON.parse(fs.readFileSync(path.resolve(__dirname, "package.json"), "utf8"));
    return typeof pkg?.version === "string" ? pkg.version.trim() : "";
  } catch {
    return "";
  }
})();

// Standalone test config (kept separate from vite.config.ts so the production `vite build` is
// untouched). Reused by later frontend phases — add new `*.test.tsx` files under src/.
export default defineConfig({
  plugins: [react()],
  define: {
    __KDNAWORK_APP_VERSION__: JSON.stringify(pkgVersion),
  },
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{ts,tsx}"],
    setupFiles: ["src/test/setup.ts"],
    // Shared-runner resource declaration (test-isolation §T1): the gui job shares
    // the 8-core macOS runner with the backend (pytest) and visual (playwright/
    // build) jobs. Vitest's default `threads` pool spawns one worker per core and
    // runs files in parallel, oversubscribing the machine and starving the 1000ms
    // findBy*/waitFor budget of the deepest async component tests (KdnaCreateForm,
    // PacksView, PersonaView) — a load-only timeout flake, green locally, red under
    // runner load. Bound the footprint to a single serial worker so the gui tests
    // get a deterministic CPU slice instead of 8-way contention. This is a resource
    // declaration, NOT a timeout bump: the default async-util timeout is untouched.
    fileParallelism: false,
    maxWorkers: 1,
    minWorkers: 1,
  },
});
