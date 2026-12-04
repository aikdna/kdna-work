#!/usr/bin/env node
/**
 * Integrity guard for Work's embedded KDNA Reader pure-ESM core.
 *
 * Verifies:
 *   1. `upstream-sync.json` schema and `surfaces/gui/package.json` exact-version lock.
 *   2. Every tracked file exists (regular file, no symlink) and matches its recorded
 *      SHA-256 digest and byte length (blocks silent uncontrolled local drift).
 *   3. Every `verbatim` file has `localSha256 === upstreamSha256` (when recorded)
 *      and empty patches.
 *   4. The byte-frozen RFC-0018 consumer decoder (`kdna-envelope-aead.mjs`) matches
 *      its pinned cryptographic SHA-256 digest.
 *   5. Every `patched` / `extracted` file references registered patch IDs only.
 *   6. Every runtime `.mjs` / `.js` / `.ts` file inside `kdna-reader-core/` is
 *      explicitly accounted for in either `files`, `localModules`, or `.d.{ts,mts}`.
 *   7. Zero generation-style `V<int>` / `-v<int>` naming labels in `kdna-reader-core/`.
 *
 * Self-contained: requires no external private checkout. An optional
 * `--source-dir <path>` flag may be passed during local sync audits to compare
 * `upstreamSha256` digests against a local reader-core source directory.
 *
 * Usage:
 *   node scripts/check_reader_core_sync.mjs
 */

import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const GUI_ROOT = path.join(REPO_ROOT, "kdna-work", "surfaces", "gui");
const CORE_DIR = path.join(GUI_ROOT, "src", "kdna-reader-core");
const MANIFEST_PATH = path.join(CORE_DIR, "upstream-sync.json");
const GUI_PACKAGE_JSON = path.join(GUI_ROOT, "package.json");

const SHA256_RE = /^[0-9a-f]{64}$/;
const GENERATION_LABEL_RE = /\bV[0-9]+\b|-v[0-9]+\b/;

function sha256Of(bytes) {
  return crypto.createHash("sha256").update(bytes).digest("hex");
}

function parseArgs(argv) {
  let sourceDir = null;
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === "--source-dir" || argv[i] === "--upstream-dir") {
      if (!argv[i + 1]) throw new Error(`${argv[i]} requires a path argument`);
      sourceDir = path.resolve(argv[i + 1]);
      i += 1;
    } else {
      throw new Error(`Unknown argument: ${argv[i]}`);
    }
  }
  return { sourceDir };
}

function isDeclarationFile(name) {
  return name.endsWith(".d.ts") || name.endsWith(".d.mts");
}

function main() {
  const { sourceDir } = parseArgs(process.argv.slice(2));
  const errors = [];

  if (!fs.existsSync(MANIFEST_PATH)) {
    console.error(`FAIL  Missing manifest: ${MANIFEST_PATH}`);
    process.exit(1);
  }

  const manifestRaw = fs.readFileSync(MANIFEST_PATH, "utf8");
  if (/\/Users\/|[A-Za-z]:\\Users\\|github\.com/i.test(manifestRaw)) {
    errors.push("upstream-sync.json must not contain local user paths or repository URLs");
  }
  const manifest = JSON.parse(manifestRaw);
  if (manifest.schema !== "kdna-work.reader-core-sync/1") {
    errors.push(`Invalid manifest schema: ${String(manifest.schema)}`);
  }
  if (manifest.upstream?.commit !== undefined || manifest.upstream?.shortCommit !== undefined) {
    errors.push("upstream-sync.json must not embed private repository commit hashes");
  }

  // 1. Check pinned package versions in surfaces/gui/package.json
  const pinnedPackages = manifest.pinnedPackages || manifest.upstream?.pinnedPackages || {};
  const guiPkg = JSON.parse(fs.readFileSync(GUI_PACKAGE_JSON, "utf8"));
  const deps = { ...(guiPkg.dependencies || {}), ...(guiPkg.devDependencies || {}) };
  for (const [pkgName, expectedVersion] of Object.entries(pinnedPackages)) {
    if (deps[pkgName] !== expectedVersion) {
      errors.push(
        `package.json version drift for ${pkgName}: expected exact "${expectedVersion}", got ${JSON.stringify(deps[pkgName])}`,
      );
    }
  }

  // 2. Validate patch registry & file manifest entries
  const patchRegistry = manifest.patchRegistry || {};
  const files = Array.isArray(manifest.files) ? manifest.files : [];
  if (files.length === 0) {
    errors.push("manifest.files must be non-empty");
  }

  const trackedPaths = new Set();
  let verbatimCount = 0;
  let patchedCount = 0;
  let extractedCount = 0;

  for (const entry of files) {
    const rel = entry?.localPath;
    if (typeof rel !== "string" || !rel || rel.includes("..") || path.isAbsolute(rel)) {
      errors.push(`Invalid localPath entry: ${JSON.stringify(rel)}`);
      continue;
    }
    if (trackedPaths.has(rel)) {
      errors.push(`Duplicate localPath in manifest: ${rel}`);
      continue;
    }
    trackedPaths.add(rel);

    if (!["verbatim", "patched", "extracted"].includes(entry.mode)) {
      errors.push(`${rel}: invalid mode ${JSON.stringify(entry.mode)}`);
    }
    if (!SHA256_RE.test(String(entry.localSha256 || ""))) {
      errors.push(`${rel}: invalid localSha256`);
    }
    if (entry.upstreamSha256 !== undefined && !SHA256_RE.test(String(entry.upstreamSha256))) {
      errors.push(`${rel}: invalid upstreamSha256`);
    }

    const fullPath = path.join(CORE_DIR, rel);
    if (!fs.existsSync(fullPath)) {
      errors.push(`${rel}: missing on disk`);
      continue;
    }
    const stat = fs.lstatSync(fullPath);
    if (!stat.isFile() || stat.isSymbolicLink()) {
      errors.push(`${rel}: must be a regular file (symlinks rejected)`);
      continue;
    }
    const bytes = fs.readFileSync(fullPath);
    const actualSha = sha256Of(bytes);
    if (actualSha !== entry.localSha256) {
      errors.push(
        `${rel}: SHA-256 drift detected (disk=${actualSha}, manifest=${entry.localSha256})`,
      );
    }
    if (typeof entry.bytes === "number" && bytes.length !== entry.bytes) {
      errors.push(`${rel}: byte-length drift (disk=${bytes.length}, manifest=${entry.bytes})`);
    }

    const patches = Array.isArray(entry.patches) ? entry.patches : [];
    if (entry.mode === "verbatim") {
      verbatimCount += 1;
      if (entry.upstreamSha256 && entry.localSha256 !== entry.upstreamSha256) {
        errors.push(`${rel}: verbatim entry has localSha256 !== upstreamSha256`);
      }
      if (patches.length !== 0) {
        errors.push(`${rel}: verbatim entry must not declare patches`);
      }
    } else {
      if (entry.mode === "patched") patchedCount += 1;
      if (entry.mode === "extracted") extractedCount += 1;
      if (patches.length === 0) {
        errors.push(`${rel}: ${entry.mode} entry must declare at least one registered patch ID`);
      }
      for (const patchId of patches) {
        if (!Object.hasOwn(patchRegistry, patchId)) {
          errors.push(`${rel}: unregistered patch ID "${patchId}"`);
        }
      }
    }

    if (sourceDir && entry.upstreamPath) {
      const upFull = path.join(sourceDir, entry.upstreamPath);
      if (!fs.existsSync(upFull)) {
        errors.push(`${rel}: source file missing at ${upFull}`);
      } else if (entry.upstreamSha256) {
        const upActual = sha256Of(fs.readFileSync(upFull));
        if (upActual !== entry.upstreamSha256) {
          errors.push(
            `${rel}: source SHA-256 changed (${entry.upstreamPath}: disk=${upActual}, manifest=${entry.upstreamSha256})`,
          );
        }
      }
    }
  }

  // 3. Frozen RFC-0018 consumer decoder pin check
  const frozen = manifest.frozenEnvelopeModule;
  if (!frozen?.path || !SHA256_RE.test(String(frozen?.sha256 || ""))) {
    errors.push("frozenEnvelopeModule pin is missing or invalid");
  } else {
    const frozenFull = path.join(CORE_DIR, frozen.path);
    if (!fs.existsSync(frozenFull)) {
      errors.push(`frozenEnvelopeModule missing: ${frozen.path}`);
    } else {
      const actualFrozenSha = sha256Of(fs.readFileSync(frozenFull));
      if (actualFrozenSha !== frozen.sha256) {
        errors.push(
          `frozenEnvelopeModule ${frozen.path} drifted: expected ${frozen.sha256}, got ${actualFrozenSha}`,
        );
      }
    }
  }

  // 4. Optional auto-scoped upstream stylesheet integrity check
  const cssPin = manifest.upstreamStylesheet;
  if (cssPin) {
    const cssRel = cssPin.path;
    if (typeof cssRel !== "string" || !cssRel || cssRel.includes("..") || path.isAbsolute(cssRel)) {
      errors.push(`Invalid upstreamStylesheet.path: ${JSON.stringify(cssRel)}`);
    } else if (!SHA256_RE.test(String(cssPin.sha256 || ""))) {
      errors.push("upstreamStylesheet.sha256 is invalid");
    } else {
      const cssFull = path.join(GUI_ROOT, cssRel);
      if (!fs.existsSync(cssFull)) {
        errors.push(`upstreamStylesheet missing on disk: ${cssRel}`);
      } else {
        const cssBytes = fs.readFileSync(cssFull);
        const cssSha = sha256Of(cssBytes);
        if (cssSha !== cssPin.sha256) {
          errors.push(`upstreamStylesheet SHA-256 drift (disk=${cssSha}, manifest=${cssPin.sha256})`);
        }
        if (typeof cssPin.bytes === "number" && cssBytes.length !== cssPin.bytes) {
          errors.push(`upstreamStylesheet byte-length drift (disk=${cssBytes.length}, manifest=${cssPin.bytes})`);
        }
        const cssLines = cssBytes.toString("utf8").split("\n");
        for (let idx = 0; idx < cssLines.length; idx += 1) {
          if (GENERATION_LABEL_RE.test(cssLines[idx])) {
            errors.push(`Naming gate violation in ${cssRel}:${idx + 1}: ${cssLines[idx].trim().slice(0, 120)}`);
          }
        }
      }
    }
  }

  // 5. Exhaustive directory coverage + Naming Integrity Gate (0 generation V+digits / -vN hits)
  const localModules = new Set(Array.isArray(manifest.localModules) ? manifest.localModules : []);
  const diskEntries = fs.readdirSync(CORE_DIR, { withFileTypes: true });
  for (const dirent of diskEntries) {
    if (dirent.isDirectory()) {
      errors.push(`Unexpected subdirectory inside kdna-reader-core/: ${dirent.name}`);
      continue;
    }
    const name = dirent.name;
    const accounted =
      trackedPaths.has(name) || localModules.has(name) || isDeclarationFile(name);
    if (!accounted) {
      errors.push(`Unaccounted file in kdna-reader-core/: ${name}`);
    }
    const text = fs.readFileSync(path.join(CORE_DIR, name), "utf8");
    const lines = text.split("\n");
    for (let idx = 0; idx < lines.length; idx += 1) {
      if (GENERATION_LABEL_RE.test(lines[idx])) {
        errors.push(`Naming gate violation in ${name}:${idx + 1}: ${lines[idx].trim().slice(0, 120)}`);
      }
    }
  }

  if (errors.length > 0) {
    console.error("reader-core sync check FAILED:");
    for (const err of errors) console.error(`  - ${err}`);
    process.exit(1);
  }

  const label = manifest.upstream?.release
    ? `release ${manifest.upstream.release}`
    : manifest.upstream?.shortCommit
      ? `pin ${manifest.upstream.shortCommit}`
      : "self-contained pin";
  console.log(
    `reader-core sync check PASSED (${files.length} tracked: ${verbatimCount} verbatim, ${patchedCount} patched, ${extractedCount} extracted; ${label}; frozen RFC-0018 pin verified; naming gate 0 hits${sourceDir ? "; source directory verified" : ""})`,
  );
}

main();
