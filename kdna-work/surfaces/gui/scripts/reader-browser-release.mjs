import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const script = fileURLToPath(import.meta.url);
const gui = path.resolve(path.dirname(script), "..");
const release = path.join(gui, "vendor/kdna-reader-browser");
const reader = path.join(gui, "src/kdna-reader-core");
const sourceSha256 = "01ce86ea3cc13548a17595867fc43749c7688b34d35738908863c99b1046c23a";
const ordinary = "public-read.mjs";
const protectedRead = "public-read-protected.mjs";
const unlock = "public-unlock.mjs";
const libraryNames = [ordinary, protectedRead, unlock];
const namespace = "work-reader-release/";
const hostModule = "\0work-reader-host";
const protectedModule = "\0work-reader-protected";
const workerEntry = path.join(reader, "public-read-worker.mjs");
const workHost = path.join(reader, "read-host.mjs");
const releaseImports = new Map([
  [workHost, hostModule],
  [path.join(reader, protectedRead), protectedModule],
  [path.join(reader, "unlock-source.mjs"), namespace + unlock],
]);

function sha256(bytes) {
  return createHash("sha256").update(bytes).digest("hex");
}

function manifestAsset(root, entry) {
  const filename = path.resolve(root, entry.path);
  const relative = path.relative(root, filename);
  if (!relative || relative === ".." || relative.startsWith(".." + path.sep) ||
      path.isAbsolute(relative) || !fs.lstatSync(filename).isFile()) {
    throw new Error("Invalid Reader release file: " + entry.path);
  }
  const source = fs.readFileSync(filename);
  if (source.length !== entry.bytes || sha256(source) !== entry.sha256) {
    throw new Error("Reader release hash or length mismatch: " + entry.path);
  }
  return { name: entry.path, source };
}

export function verifyReaderRelease(root = release) {
  const sourceBytes = fs.readFileSync(path.join(root, "source.json"));
  if (sha256(sourceBytes) !== sourceSha256) throw new Error("Reader release source record hash mismatch");
  const source = JSON.parse(sourceBytes);
  const { dependencies } = JSON.parse(fs.readFileSync(path.join(gui, "package.json")));
  for (const name of ["@aikdna/kdna-core", "@aikdna/kdna-read"]) {
    const pinned = source.publicSdk.find((unit) => unit.name === name);
    if (!pinned || pinned.version !== dependencies[name]) {
      throw new Error("Reader SDK coordinate mismatch: " + name);
    }
  }
  const manifestBytes = fs.readFileSync(path.join(root, "manifest.json"));
  if (sha256(manifestBytes) !== source.publishedManifestSha256) {
    throw new Error("Reader published manifest hash mismatch");
  }
  const manifest = JSON.parse(manifestBytes);
  if (manifest.format !== "kdna-reader-public-browser/2" ||
      JSON.stringify(manifest.files.map((entry) => entry.path)) !== JSON.stringify(libraryNames)) {
    throw new Error("Reader release manifest must bind the three browser libraries");
  }
  return [
    ...manifest.files.map((entry) => manifestAsset(root, entry)),
    ...source.notices.map((entry) => manifestAsset(root, entry)),
    { name: "manifest.json", source: manifestBytes },
    { name: "source.json", source: sourceBytes },
  ];
}

export function readerReleaseOutputPath(id) {
  if (libraryNames.some((name) => id === namespace + name)) return "./kdna-reader/" + id.slice(namespace.length);
  return id;
}

export function workReadHostFacade(code, specifier = namespace + ordinary) {
  // The published ESM exposes the host and policy, while Work also exports the pinned selection tuple.
  const tuple = code.match(/^export const PUBLIC_READ_TUPLE=Object\.freeze\(\{[^\n]+\}\);$/m);
  if (!tuple) throw new Error("Work public read tuple is missing");
  return "export { createPublicReadHost, PUBLIC_READ_POLICY } from " + JSON.stringify(specifier) + ";\n" + tuple[0] + "\n";
}

export function workProtectedFacade(read = namespace + ordinary, protectedSdk = namespace + protectedRead) {
  // Reader's paired protected SDK requires the validator pool initialized by public-read.mjs in this realm.
  return "import " + JSON.stringify(read) + ";\n" +
    "import { bindProtectedShared, protectedBrowserSdk } from " + JSON.stringify(protectedSdk) + ";\n" +
    "bindProtectedShared();\nexport { bindProtectedShared, protectedBrowserSdk };\n";
}

export function readerWorkerFromChunk(code, reference) {
  const start = 'new Worker(new URL("./public-read-worker.mjs", import.meta.url), {';
  const offset = code.indexOf(start);
  if (offset < 0 || code.indexOf(start, offset + start.length) >= 0) {
    throw new Error("Work Reader worker entry changed");
  }
  return code.replace(start, "new Worker(import.meta.ROLLUP_FILE_URL_" + reference + ", {");
}

export function readerReleaseAssets() {
  let assetsDir = "assets";
  let files = [];
  let worker;
  return {
    name: "work-reader-published-release",
    enforce: "pre",
    configResolved(config) { assetsDir = config.build.assetsDir; },
    buildStart() {
      files = verifyReaderRelease();
      this.addWatchFile(workHost);
      for (const file of files) this.addWatchFile(path.join(release, file.name));
      worker = this.emitFile({ type: "chunk", id: workerEntry, name: "work-kdna-reader-worker" });
    },
    resolveId(source, importer) {
      if (source === hostModule || source === protectedModule) return source;
      if (libraryNames.some((name) => source === namespace + name)) {
        return { id: source, external: true, moduleSideEffects: source === namespace + ordinary };
      }
      if (!importer || !source.startsWith(".")) return;
      const candidate = path.resolve(path.dirname(importer.split("?", 1)[0]), source);
      const replacement = releaseImports.get(candidate);
      if (replacement === namespace + unlock) return { id: replacement, external: true, moduleSideEffects: false };
      return replacement;
    },
    load(id) {
      if (id === hostModule) return workReadHostFacade(fs.readFileSync(workHost, "utf8"));
      if (id === protectedModule) return workProtectedFacade();
    },
    transform(code, id) {
      if (path.resolve(id.split("?", 1)[0]) === path.join(reader, "readerSources.ts")) {
        return readerWorkerFromChunk(code, worker);
      }
    },
    generateBundle() {
      for (const { name, source } of files) {
        this.emitFile({ type: "asset", fileName: path.posix.join(assetsDir, "kdna-reader", name), source });
      }
    },
  };
}

if (process.argv[1] && path.resolve(process.argv[1]) === script) {
  if (process.argv[2] !== "--verify") throw new Error("Use --verify to check the pinned Reader browser release");
  const files = verifyReaderRelease();
  console.log(JSON.stringify(files.map(({ name, source }) => ({ name, bytes: source.length, sha256: sha256(source) }))));
}
