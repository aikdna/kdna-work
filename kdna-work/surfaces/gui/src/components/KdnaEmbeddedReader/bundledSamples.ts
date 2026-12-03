import { isTauri } from "../../tauri";
import { sanitizeReaderFileName, type ExternalReaderOpenInput } from "./kdnaReaderTypes";

export interface BundledSampleMeta {
  slug: string;
  title: string;
  titleEn?: string;
  author?: string;
  version: string;
  license?: string;
  language: string;
  fileName: string;
  sizeBytes?: number;
  sha256?: string;
  featured?: boolean;
  builtIn?: boolean;
  rawBytesUrl?: string;
}

export interface SelectedBundledSample {
  slug: string;
  fileName: string;
  sizeBytes: number;
  sha256: string;
  selectionId?: string;
  bytes?: Uint8Array;
  openInput: ExternalReaderOpenInput;
}

export interface LocalRecentAssetItem {
  itemId: string;
  title: string;
  fileName: string;
  sampleSlug?: string;
  assetId?: string;
  version?: string;
  sha256?: string;
  lastOpenedAt: number;
}

interface SidecarGlobals {
  __COWORKER_HTTP__?: string;
  __COWORKER_API_TOKEN__?: string;
  __TAURI__?: {
    core?: {
      invoke?: <T>(cmd: string, args?: Record<string, unknown>) => Promise<T>;
    };
  };
}

function tauriInvoke<T>(cmd: string, args?: Record<string, unknown>): Promise<T | null> {
  const fn = (globalThis as unknown as SidecarGlobals).__TAURI__?.core?.invoke;
  if (typeof fn !== "function") return Promise.resolve(null);
  return fn<T>(cmd, args).catch(() => null);
}

function resolveHttpBase(): string {
  const base = (globalThis as unknown as SidecarGlobals).__COWORKER_HTTP__;
  if (typeof base === "string" && base.trim()) return base.replace(/\/+$/, "");
  return "http://127.0.0.1:8765";
}

function buildAuthHeaders(): Record<string, string> {
  const token = (globalThis as unknown as SidecarGlobals).__COWORKER_API_TOKEN__;
  return typeof token === "string" && token ? { "X-Kdna-Work-Token": token } : {};
}

function normalizeSampleRow(row: Record<string, unknown>): BundledSampleMeta | null {
  const slug = typeof row.slug === "string" ? row.slug.trim() : "";
  const fileName = sanitizeReaderFileName(
    typeof row.fileName === "string"
      ? row.fileName
      : typeof row.file_name === "string"
        ? row.file_name
        : undefined,
    "",
  );
  if (!slug || !fileName) return null;
  const title =
    (typeof row.title === "string" && row.title.trim()) ||
    (typeof row.titleEn === "string" && row.titleEn.trim()) ||
    slug;
  return {
    slug,
    title,
    titleEn:
      typeof row.titleEn === "string"
        ? row.titleEn
        : typeof row.title_en === "string"
          ? row.title_en
          : undefined,
    author: typeof row.author === "string" ? row.author : undefined,
    version: typeof row.version === "string" && row.version ? row.version : "1.0.2",
    license: typeof row.license === "string" ? row.license : undefined,
    language:
      typeof row.language === "string" && row.language
        ? row.language
        : slug.endsWith("-en")
          ? "en"
          : "zh-CN",
    fileName,
    sizeBytes:
      typeof row.sizeBytes === "number"
        ? row.sizeBytes
        : typeof row.size_bytes === "number"
          ? row.size_bytes
          : undefined,
    sha256: typeof row.sha256 === "string" ? row.sha256 : undefined,
    featured: row.featured === true,
    builtIn: row.builtIn !== false && row.built_in !== false,
    rawBytesUrl:
      typeof row.rawBytesUrl === "string"
        ? row.rawBytesUrl
        : typeof row.raw_bytes_url === "string"
          ? row.raw_bytes_url
          : undefined,
  };
}

function extractSamplesFromHttpPayload(payload: unknown): BundledSampleMeta[] {
  if (!payload || typeof payload !== "object") return [];
  const obj = payload as Record<string, unknown>;
  const rawList = Array.isArray(payload)
    ? payload
    : Array.isArray(obj.samples)
      ? obj.samples
      : Array.isArray(obj.editions)
        ? obj.editions
        : obj.editions && typeof obj.editions === "object"
          ? Object.values(obj.editions as Record<string, unknown>)
          : [];
  const out: BundledSampleMeta[] = [];
  for (const item of rawList) {
    if (!item || typeof item !== "object") continue;
    const normalized = normalizeSampleRow(item as Record<string, unknown>);
    if (normalized) out.push(normalized);
  }
  return out;
}

/**
 * List bundled bilingual KDNA Whitepaper v1.0.2 editions.
 * Uses Tauri desktop IPC (`list_bundled_samples`) when running in the native shell,
 * falling back cleanly to `GET /v1/library/encyclopedia` in browser/dev mode.
 */
export async function listBundledSamples(
  options: { fetchImpl?: typeof fetch; httpBase?: string } = {},
): Promise<BundledSampleMeta[]> {
  if (isTauri()) {
    const ipcRows = await tauriInvoke<unknown[]>("list_bundled_samples");
    if (Array.isArray(ipcRows) && ipcRows.length > 0) {
      return ipcRows
        .filter((row): row is Record<string, unknown> => Boolean(row && typeof row === "object"))
        .map(normalizeSampleRow)
        .filter((row): row is BundledSampleMeta => row !== null);
    }
  }

  const fetchFn = options.fetchImpl ?? globalThis.fetch;
  if (typeof fetchFn !== "function") return [];
  const base = (options.httpBase || resolveHttpBase()).replace(/\/+$/, "");
  try {
    const res = await fetchFn(`${base}/v1/library/encyclopedia`, {
      method: "GET",
      headers: buildAuthHeaders(),
    });
    if (!res.ok) return [];
    const data = await res.json();
    return extractSamplesFromHttpPayload(data);
  } catch {
    return [];
  }
}

/**
 * Select and stage a bundled bilingual KDNA Whitepaper v1.0.2 edition for
 * opening in `KdnaReaderHost` / `KdnaReaderTabs`.
 * - In Tauri desktop shell: invokes `select_bundled_sample` (SHA-256 verified,
 *   returning opaque `selectionId`, zero raw OS paths).
 * - In browser/dev mode: fetches raw bytes from the sidecar encyclopedia route
 *   (`GET /v1/library/encyclopedia/raw-bytes?slug=...` or sample `rawBytesUrl`).
 */
export async function selectBundledSample(
  slug: string,
  options: { fetchImpl?: typeof fetch; httpBase?: string } = {},
): Promise<SelectedBundledSample | null> {
  const cleanSlug = typeof slug === "string" ? slug.trim() : "";
  if (!cleanSlug) return null;

  if (isTauri()) {
    const claimed = await tauriInvoke<{
      selectionId?: string;
      fileName?: string;
      sizeBytes?: number;
      sha256?: string;
    }>("select_bundled_sample", { slug: cleanSlug });
    if (claimed && typeof claimed.selectionId === "string" && claimed.selectionId) {
      const fileName = sanitizeReaderFileName(claimed.fileName, `${cleanSlug}.kdna`);
      const sizeBytes = typeof claimed.sizeBytes === "number" ? claimed.sizeBytes : 0;
      const sha256 = typeof claimed.sha256 === "string" ? claimed.sha256 : "";
      const isEn = cleanSlug.endsWith("-en") || cleanSlug === "en" || /\.en\.kdna$/i.test(fileName);
      const displayTitle = isEn ? "KDNA Whitepaper" : "KDNA 白皮书";
      return {
        slug: cleanSlug,
        fileName,
        sizeBytes,
        sha256,
        selectionId: claimed.selectionId,
        openInput: {
          kind: "selection",
          selectionId: claimed.selectionId,
          fileName,
          title: displayTitle,
          builtIn: true,
          sizeBytes,
          sha256: sha256 || undefined,
        },
      };
    }
  }

  const fetchFn = options.fetchImpl ?? globalThis.fetch;
  if (typeof fetchFn !== "function") return null;
  const base = (options.httpBase || resolveHttpBase()).replace(/\/+$/, "");
  const headers = buildAuthHeaders();

  const samples = await listBundledSamples(options);
  const matched = samples.find(
    (item) => item.slug === cleanSlug || item.language === cleanSlug,
  );
  const langParam =
    matched?.language || (cleanSlug.endsWith("-en") || cleanSlug === "en" ? "en" : "zh-CN");
  const candidateUrls: string[] = [];
  if (matched?.rawBytesUrl) {
    candidateUrls.push(
      matched.rawBytesUrl.startsWith("http")
        ? matched.rawBytesUrl
        : `${base}${matched.rawBytesUrl.startsWith("/") ? "" : "/"}${matched.rawBytesUrl}`,
    );
  }
  candidateUrls.push(
    `${base}/v1/library/encyclopedia/raw-bytes?slug=${encodeURIComponent(cleanSlug)}&lang=${encodeURIComponent(langParam)}`,
    `${base}/v1/library/encyclopedia/${encodeURIComponent(cleanSlug)}/raw-bytes`,
  );

  for (const url of candidateUrls) {
    try {
      const res = await fetchFn(url, { method: "GET", headers });
      if (!res.ok) continue;
      const buf = await res.arrayBuffer();
      if (!buf.byteLength) continue;
      const bytes = new Uint8Array(buf);
      const fileName = sanitizeReaderFileName(
        matched?.fileName,
        langParam === "en"
          ? "kdna-whitepaper-1.0.2.en.kdna"
          : "kdna-whitepaper-1.0.2.zh-CN.kdna",
      );
      const sha256 =
        matched?.sha256 || res.headers?.get?.("x-kdna-sha256") || "";
      const displayTitle =
        (langParam === "en" ? matched?.titleEn || matched?.title : matched?.title) ||
        (langParam === "en" ? "KDNA Whitepaper" : "KDNA 白皮书");
      return {
        slug: matched?.slug || cleanSlug,
        fileName,
        sizeBytes: bytes.byteLength,
        sha256,
        bytes,
        openInput: {
          kind: "bytes",
          fileName,
          bytes,
          title: displayTitle,
          builtIn: true,
          sha256: sha256 || undefined,
        },
      };
    } catch {
      // Try next candidate route.
    }
  }
  return null;
}

/** List sanitized desktop recent-assets persisted in `recent-assets/index.json` (Tauri IPC). */
export async function listLocalRecentAssets(): Promise<LocalRecentAssetItem[]> {
  if (!isTauri()) return [];
  const rows = await tauriInvoke<LocalRecentAssetItem[]>("list_recent_kdna_assets");
  return Array.isArray(rows) ? rows : [];
}

/** Record an opened asset in desktop `recent-assets/index.json` (sanitized, zero paths). */
export async function recordLocalRecentAsset(input: {
  title: string;
  fileName: string;
  sampleSlug?: string;
  assetId?: string;
  version?: string;
  sha256?: string;
}): Promise<LocalRecentAssetItem | null> {
  if (!isTauri()) return null;
  return tauriInvoke<LocalRecentAssetItem>("record_recent_kdna_asset", {
    title: input.title,
    fileName: sanitizeReaderFileName(input.fileName),
    sampleSlug: input.sampleSlug ?? null,
    assetId: input.assetId ?? null,
    version: input.version ?? null,
    sha256: input.sha256 ?? null,
  });
}

/** Remove an entry from desktop `recent-assets/index.json`. */
export async function removeLocalRecentAsset(itemId: string): Promise<boolean> {
  if (!isTauri() || !itemId) return false;
  const ok = await tauriInvoke<boolean>("remove_recent_kdna_asset", { itemId });
  return ok === true;
}
