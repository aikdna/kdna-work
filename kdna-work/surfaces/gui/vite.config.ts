import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { readerReleaseAssets, readerReleaseOutputPath } from "./scripts/reader-browser-release.mjs";

// `base: "./"` makes built asset URLs relative, so the bundle loads from the `tauri://`
// origin in the desktop shell (absolute `/assets` 404s there); a server-hosted build is
// unaffected. Dev runs on a fixed port (1420) with strictPort so the Tauri webview always
// loads the vite instance Tauri itself spawns (a drifting port would make the window load a
// stale/other server). `tauri.conf.json` devUrl must match this.
export default defineConfig(({ command }) => {
  const bundleReaderRelease = command === "build";
  let appVersion = "";
  try {
    const pkg = JSON.parse(fs.readFileSync(path.resolve(__dirname, "package.json"), "utf8"));
    if (typeof pkg?.version === "string") appVersion = pkg.version.trim();
  } catch {
    appVersion = "";
  }
  let devToken = "";
  if (command === "serve") {
    const state =
      process.env.COWORKER_STATE_DIR ||
      (process.platform === "win32"
        ? path.join(process.env.APPDATA || os.homedir(), "coworker")
        : path.join(os.homedir(), ".config", "coworker"));
    try {
      devToken = fs.readFileSync(path.join(state, "sidecar-8765.token"), "utf8").trim();
    } catch {
      // The Tauri dev shell injects its in-memory token at runtime. Plain browser dev
      // shows the normal startup retry until the standalone server/token file exists.
    }
  }
  return {
    base: "./",
    ...(command === "serve" && process.env.KDNWORK_LOCAL_VITE_CACHE
      ? { cacheDir: process.env.KDNWORK_LOCAL_VITE_CACHE }
      : {}),
    plugins: [react(), ...(bundleReaderRelease ? [readerReleaseAssets()] : [])],
    server: { port: 1420, strictPort: true },
    define: {
      __COWORKER_DEV_TOKEN__: JSON.stringify(devToken),
      __KDNAWORK_APP_VERSION__: JSON.stringify(appVersion),
    },
    build: {
      rollupOptions: {
        output: {
          ...(bundleReaderRelease ? { paths: readerReleaseOutputPath } : {}),
          manualChunks: {
            "vendor-react": ["react", "react-dom"],
            "vendor-markdown": ["react-markdown", "remark-gfm"],
            "vendor-i18n": ["i18next", "react-i18next"],
            "vendor-icons": ["simple-icons"],
          },
        },
      },
    },
    // Tauri CLI looks for these; harmless for the browser build.
    clearScreen: false,
    envPrefix: ["VITE_", "TAURI_"],
  };
});
