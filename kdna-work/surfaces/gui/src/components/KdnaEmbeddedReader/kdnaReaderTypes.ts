import type { LibraryAssetEntry } from "../../api";
import type { AssetTaskRerunPayload } from "../../api/kdnaFeedback";
import type { AssetView, JudgmentView, ReaderPageId, WholeView } from "../../kdna-reader-core";

export interface StartTaskJudgmentOptions {
  judgmentIds?: string[];
  sectionId?: string;
  focusTitle?: string;
  assetId?: string;
  assetVersion?: string;
  assetEntry?: LibraryAssetEntry;
}

export type ExternalReaderOpenInput =
  | {
      kind: "selection";
      selectionId: string;
      fileName: string;
      sizeBytes?: number;
      sha256?: string;
      sourcePath?: string;
    }
  | {
      kind: "bytes";
      fileName: string;
      bytes: Uint8Array;
      sha256?: string;
      sourcePath?: string;
    };

export type ReaderSourceDescriptor =
  | {
      kind: "library-public";
      entry: LibraryAssetEntry;
    }
  | {
      kind: "library-protected";
      entry: LibraryAssetEntry;
    }
  | ExternalReaderOpenInput;

export interface ReaderTabItem {
  tabId: string;
  tabKey: string;
  title: string;
  fileName: string;
  version?: string;
  assetId?: string;
  sha256?: string;
  protected?: boolean;
  descriptor: ReaderSourceDescriptor;
  activeEntry: "asset" | "judgment";
  activePage: ReaderPageId;
  activeJudgmentId: string | null;
  scrollY: number;
  issueQuery: string;
  unlocked: boolean;
  openedAt: number;
}

export interface RecentShelfItem {
  key: string;
  kind: "library-public" | "library-protected" | "local";
  title: string;
  fileName: string;
  assetId?: string;
  version?: string;
  sha256?: string;
  protected?: boolean;
  openedAt: number;
}

export interface ReaderRevisionContext {
  asset: AssetView;
  whole: WholeView | null;
  currentJudgment: JudgmentView | null;
  libraryEntry?: LibraryAssetEntry;
}

export interface WorkReaderActionHandlers {
  onStartTaskWithJudgment?: (
    asset: { path: string; name: string },
    options?: StartTaskJudgmentOptions,
  ) => void;
  onReviseAsset?: (context: ReaderRevisionContext) => void;
  onSavePublicToVault?: (context: ReaderRevisionContext) => void;
  onImportedToVault?: (entry: LibraryAssetEntry) => void;
  onRerunTask?: (payload: AssetTaskRerunPayload) => void;
}

const SHELF_STORAGE_KEY = "kdnawork:embedded-reader-shelf";
const MAX_SHELF_ITEMS = 24;

/** Strip every path separator so host filesystem paths never leak into localStorage or UI. */
export function sanitizeReaderFileName(raw: string | undefined | null, fallback = "asset.kdna"): string {
  if (typeof raw !== "string") return fallback;
  const trimmed = raw.trim();
  if (!trimmed) return fallback;
  const parts = trimmed.split(/[\\/]/).filter((part) => part.length > 0 && part !== "." && part !== "..");
  const base = parts.length ? parts[parts.length - 1] : fallback;
  return base.replace(/[\0\r\n]/g, "").slice(0, 180) || fallback;
}

/** Derive a path-free shelf/tab title using the same basename stripping rule as filenames. */
export function sanitizeReaderTitle(raw: string | undefined | null, fallbackFileName = "asset.kdna"): string {
  const fallback = sanitizeReaderFileName(fallbackFileName).replace(/\.kdna$/i, "") || "asset";
  if (typeof raw !== "string") return fallback;
  const trimmed = raw.trim();
  if (!trimmed) return fallback;
  const parts = trimmed.split(/[\\/]/).filter((part) => part.length > 0 && part !== "." && part !== "..");
  const base = parts.length ? parts[parts.length - 1] : fallback;
  return base.replace(/[\0\r\n]/g, "").trim().slice(0, 180) || fallback;
}

export function descriptorTabKey(descriptor: ReaderSourceDescriptor): string {
  if (descriptor.kind === "library-public" || descriptor.kind === "library-protected") {
    return `lib:${descriptor.entry.asset_id}@${descriptor.entry.version}`;
  }
  if (descriptor.kind === "selection") {
    return descriptor.sha256 ? `sha:${descriptor.sha256}` : `sel:${descriptor.selectionId}`;
  }
  return descriptor.sha256
    ? `sha:${descriptor.sha256}`
    : `bytes:${sanitizeReaderFileName(descriptor.fileName)}:${descriptor.bytes.byteLength}`;
}

export function descriptorInitialTitle(descriptor: ReaderSourceDescriptor, neutralProtectedTitle: string): string {
  if (descriptor.kind === "library-protected") {
    return descriptor.entry.label?.trim() || descriptor.entry.title?.trim() || neutralProtectedTitle;
  }
  if (descriptor.kind === "library-public") {
    return descriptor.entry.title?.trim() || descriptor.entry.asset_id;
  }
  return sanitizeReaderFileName(descriptor.fileName).replace(/\.kdna$/i, "");
}

export function descriptorFileName(descriptor: ReaderSourceDescriptor): string {
  if (descriptor.kind === "library-public" || descriptor.kind === "library-protected") {
    return sanitizeReaderFileName(
      descriptor.entry.file || `${descriptor.entry.asset_id}-${descriptor.entry.version}.kdna`,
    );
  }
  return sanitizeReaderFileName(descriptor.fileName);
}

export function readRecentShelf(): RecentShelfItem[] {
  try {
    const raw = globalThis.localStorage?.getItem(SHELF_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    const out: RecentShelfItem[] = [];
    for (const item of parsed) {
      if (!item || typeof item !== "object") continue;
      const row = item as Record<string, unknown>;
      if (typeof row.key !== "string" || !row.key) continue;
      const kind =
        row.kind === "library-public" || row.kind === "library-protected" || row.kind === "local"
          ? row.kind
          : "local";
      const fileName = sanitizeReaderFileName(
        typeof row.fileName === "string" ? row.fileName : undefined,
      );
      const title = sanitizeReaderTitle(
        typeof row.title === "string" ? row.title : undefined,
        fileName,
      );
      out.push({
        key: row.key,
        kind,
        title,
        fileName,
        assetId: typeof row.assetId === "string" ? row.assetId : undefined,
        version: typeof row.version === "string" ? row.version : undefined,
        sha256: typeof row.sha256 === "string" ? row.sha256 : undefined,
        protected: row.protected === true,
        openedAt: typeof row.openedAt === "number" && Number.isFinite(row.openedAt) ? row.openedAt : 0,
      });
    }
    return out.slice(0, MAX_SHELF_ITEMS);
  } catch {
    return [];
  }
}

export function writeRecentShelf(items: RecentShelfItem[]): void {
  try {
    const safe = items.slice(0, MAX_SHELF_ITEMS).map((item) => {
      const fileName = sanitizeReaderFileName(item.fileName);
      return {
        key: item.key,
        kind: item.kind,
        title: sanitizeReaderTitle(item.title, fileName),
        fileName,
        ...(item.assetId ? { assetId: item.assetId } : {}),
        ...(item.version ? { version: item.version } : {}),
        ...(item.sha256 ? { sha256: item.sha256 } : {}),
        ...(item.protected ? { protected: true } : {}),
        openedAt: item.openedAt,
      };
    });
    globalThis.localStorage?.setItem(SHELF_STORAGE_KEY, JSON.stringify(safe));
  } catch {
    // Ignore private-mode / quota storage failures.
  }
}

export function recordRecentShelf(item: Omit<RecentShelfItem, "openedAt">): RecentShelfItem[] {
  const existing = readRecentShelf();
  const fileName = sanitizeReaderFileName(item.fileName);
  const sanitized: RecentShelfItem = {
    ...item,
    title: sanitizeReaderTitle(item.title, fileName),
    fileName,
    openedAt: Date.now(),
  };
  const next = [sanitized, ...existing.filter((entry) => entry.key !== sanitized.key)].slice(
    0,
    MAX_SHELF_ITEMS,
  );
  writeRecentShelf(next);
  return next;
}

export function removeRecentShelf(key: string): RecentShelfItem[] {
  const next = readRecentShelf().filter((entry) => entry.key !== key);
  writeRecentShelf(next);
  return next;
}
