import path from "node:path";
import { fileURLToPath } from "node:url";

// The Tailwind PostCSS plugin resolves its **own config file relative to `process.cwd()`** (not
// relative to this file, and not relative to Vite's `root`). Started from another directory it
// therefore found no `tailwind.config.js`, fell back to the default config and emitted **base
// resets only — no utility classes at all**: every `flex`/`gap`/`rounded-tokcard`/`bg-panel` in the
// app went missing, which is what made a page look structurally broken while the built bundle (run
// from this directory) was correct. The acceptance harness starts children with cwd = repo root, so
// this was reachable by anyone doing GUI acceptance — the WG-10 correction note has the numbers.
// Pinning the path here makes the pipeline independent of the caller's cwd.
const HERE = path.dirname(fileURLToPath(import.meta.url));

export default {
  plugins: {
    tailwindcss: { config: path.join(HERE, "tailwind.config.js") },
    autoprefixer: {},
  },
};
