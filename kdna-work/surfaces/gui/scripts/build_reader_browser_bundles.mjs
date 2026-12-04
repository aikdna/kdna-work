#!/usr/bin/env node
/**
 * Standalone reproducible builder for the KDNA Reader browser ESM bundles
 * (`vendor/kdna-reader-browser/{public-read,public-read-protected,public-unlock}.mjs`).
 *
 * Builds purely from the open-source `src/kdna-reader-core/` modules and public
 * npm packages (`@aikdna/kdna-core`, `@aikdna/kdna-read`, `@noble/ciphers`,
 * `@noble/hashes`) using Vite's library ESM bundler — zero private repo access.
 *
 * Usage:
 *   node scripts/build_reader_browser_bundles.mjs --verify
 *   node scripts/build_reader_browser_bundles.mjs --out /tmp/reader-bundles
 *   node scripts/build_reader_browser_bundles.mjs --write
 */

import { createHash } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { verifyReaderRelease } from "./reader-browser-release.mjs";

const SCRIPT_PATH = fileURLToPath(import.meta.url);
const GUI_ROOT = path.resolve(path.dirname(SCRIPT_PATH), "..");
const CORE_DIR = path.join(GUI_ROOT, "src", "kdna-reader-core");
const VENDOR_DIR = path.join(GUI_ROOT, "vendor", "kdna-reader-browser");
const RELEASE_SCRIPT = path.join(GUI_ROOT, "scripts", "reader-browser-release.mjs");

const BUNDLES = [
  {
    name: "public-read.mjs",
    source: [
      `export { PUBLIC_READ_POLICY, createPublicReadHost } from ${JSON.stringify(path.join(CORE_DIR, "read-host.mjs"))};`,
      `export { createPublicReadSource, projectUnlockObservation, readOutcome } from ${JSON.stringify(path.join(CORE_DIR, "read-source.mjs"))};`,
    ].join("\n"),
  },
  {
    name: "public-read-protected.mjs",
    entry: path.join(CORE_DIR, "public-read-protected.mjs"),
  },
  {
    name: "public-unlock.mjs",
    entry: path.join(CORE_DIR, "unlock-source.mjs"),
  },
];

function sha256(bytes) {
  return createHash("sha256").update(bytes).digest("hex");
}

function parseArgs(argv) {
  let mode = "verify";
  let outDir = null;
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--verify") {
      mode = "verify";
    } else if (arg === "--write") {
      mode = "write";
      outDir = VENDOR_DIR;
    } else if (arg === "--out") {
      if (!argv[i + 1]) throw new Error("--out requires a directory path");
      mode = "out";
      outDir = path.resolve(argv[i + 1]);
      i += 1;
    } else if (arg === "--help" || arg === "-h") {
      mode = "help";
    } else {
      throw new Error(`Unknown argument: ${arg}`);
    }
  }
  return { mode, outDir };
}

async function buildBundle(viteBuild, bundle, outDir, scratchDir) {
  const entryPath = bundle.entry
    ? bundle.entry
    : path.join(scratchDir, `entry-${bundle.name}`);
  if (bundle.source) {
    fs.writeFileSync(entryPath, bundle.source, "utf8");
  }
  const stageDir = path.join(scratchDir, `stage-${bundle.name.replace(/\.mjs$/, "")}`);
  fs.mkdirSync(stageDir, { recursive: true });
  await viteBuild({
    root: GUI_ROOT,
    configFile: false,
    logLevel: "silent",
    resolve: {
      conditions: ["browser", "module", "import", "default"],
    },
    build: {
      outDir: stageDir,
      emptyOutDir: true,
      minify: "esbuild",
      sourcemap: false,
      target: "es2022",
      lib: {
        entry: entryPath,
        formats: ["es"],
        fileName: () => bundle.name,
      },
      rollupOptions: {
        output: {
          inlineDynamicImports: true,
          entryFileNames: bundle.name,
        },
      },
    },
  });
  const builtPath = path.join(stageDir, bundle.name);
  const bytes = fs.readFileSync(builtPath);
  const destPath = path.join(outDir, bundle.name);
  fs.writeFileSync(destPath, bytes);
  return { path: bundle.name, bytes: bytes.length, sha256: sha256(bytes) };
}

function collectInputDigests() {
  const inputFiles = [
    "read-source.mjs",
    "read-host.mjs",
    "protected-read-host.mjs",
    "read-view-model.mjs",
    "current-view-model.mjs",
    "labels.mjs",
    "unlock-source.mjs",
    "unlock-adapter.mjs",
    "kdna-envelope-aead.mjs",
    "public-read-protected.mjs",
  ];
  return inputFiles.map((name) => {
    const full = path.join(CORE_DIR, name);
    const bytes = fs.readFileSync(full);
    return {
      path: `src/kdna-reader-core/${name}`,
      bytes: bytes.length,
      sha256: sha256(bytes),
    };
  });
}

async function main() {
  const { mode, outDir } = parseArgs(process.argv.slice(2));
  if (mode === "help") {
    console.log(
      "Usage: node scripts/build_reader_browser_bundles.mjs [--verify | --out <dir> | --write]",
    );
    return;
  }
  if (mode === "verify") {
    const verified = verifyReaderRelease();
    console.log(
      JSON.stringify({
        ok: true,
        mode: "verify",
        files: verified.map(({ name, source }) => ({
          name,
          bytes: source.length,
          sha256: sha256(source),
        })),
      }),
    );
    return;
  }

  const { build: viteBuild, version: viteVersion } = await import("vite");
  const pkg = JSON.parse(fs.readFileSync(path.join(GUI_ROOT, "package.json"), "utf8"));
  fs.mkdirSync(outDir, { recursive: true });
  const scratchDir = fs.mkdtempSync(path.join(os.tmpdir(), "kdna-reader-bundles-"));
  try {
    const files = [];
    for (const bundle of BUNDLES) {
      files.push(await buildBundle(viteBuild, bundle, outDir, scratchDir));
    }
    const manifest = {
      format: "kdna-reader-public-browser/2",
      algorithm: `vite-${viteVersion || "local"}-esm-sha256/1`,
      inputs: collectInputDigests(),
      files,
      excludes: ["manifest self", "evidence", "test", "dev", "node host", "private inputs"],
    };
    const manifestText = `${JSON.stringify(manifest, null, 2)}\n`;
    const manifestPath = path.join(outDir, "manifest.json");
    fs.writeFileSync(manifestPath, manifestText, "utf8");
    const manifestSha = sha256(Buffer.from(manifestText, "utf8"));

    if (mode === "write") {
      const sourcePath = path.join(VENDOR_DIR, "source.json");
      const sourceObj = JSON.parse(fs.readFileSync(sourcePath, "utf8"));
      sourceObj.publishedManifestSha256 = manifestSha;
      sourceObj.publicSdk = [
        {
          name: "@aikdna/kdna-core",
          version: pkg.dependencies?.["@aikdna/kdna-core"] || "0.37.12",
          registry: `https://registry.npmjs.org/@aikdna/kdna-core/-/kdna-core-${pkg.dependencies?.["@aikdna/kdna-core"] || "0.37.12"}.tgz`,
        },
        {
          name: "@aikdna/kdna-read",
          version: pkg.dependencies?.["@aikdna/kdna-read"] || "0.13.6",
          registry: `https://registry.npmjs.org/@aikdna/kdna-read/-/kdna-read-${pkg.dependencies?.["@aikdna/kdna-read"] || "0.13.6"}.tgz`,
        },
      ];
      const sourceText = `${JSON.stringify(sourceObj, null, 2)}\n`;
      fs.writeFileSync(sourcePath, sourceText, "utf8");
      const newSourceSha = sha256(Buffer.from(sourceText, "utf8"));
      const releaseSrc = fs.readFileSync(RELEASE_SCRIPT, "utf8");
      const updatedRelease = releaseSrc.replace(
        /const sourceSha256 = "[0-9a-f]{64}";/,
        `const sourceSha256 = "${newSourceSha}";`,
      );
      fs.writeFileSync(RELEASE_SCRIPT, updatedRelease, "utf8");
    }

    console.log(
      JSON.stringify({
        ok: true,
        mode,
        outDir,
        manifestSha256: manifestSha,
        files,
      }),
    );
  } finally {
    fs.rmSync(scratchDir, { recursive: true, force: true });
  }
}

main().catch((err) => {
  console.error(err instanceof Error ? err.stack || err.message : String(err));
  process.exit(1);
});
