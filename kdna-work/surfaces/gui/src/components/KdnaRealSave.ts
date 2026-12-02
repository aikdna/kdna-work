import type {
  LibraryAssetEntry,
  LibraryAuthorCreateResult,
  LibraryAuthorReviseResult,
  RealSaveResult,
} from "../api";
import type { RealSaveReceipt, StudioDocument } from "./KdnaStudioTypes";

/** A stable coordinate for one draft's first real create. Never derived from `draft-N`. */
export function newWorkAssetId(): string {
  const uuid =
    typeof globalThis.crypto?.randomUUID === "function"
      ? globalThis.crypto.randomUUID()
      : "";
  if (uuid) return `asset:work:${uuid}`;
  const fallback = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
  return `asset:work:${fallback}`;
}

/** The default next patch version for a revision of an already-saved asset. */
export function nextRevisionVersion(version: string): string {
  const match = /^(\d+)\.(\d+)\.(\d+)$/.exec(version.trim());
  if (!match) return "1.0.1";
  return `${match[1]}.${match[2]}.${Number(match[3]) + 1}`;
}

/** Numeric comparison for the revision form; the server validates again. */
export function isNewerVersion(next: string, current: string): boolean {
  const parse = (value: string): number[] | null => {
    const parts = value.trim().split(".").map(Number);
    if (!parts.length || parts.some((part) => !Number.isInteger(part) || part < 0)) return null;
    while (parts.length < 3) parts.push(0);
    return parts.slice(0, 3);
  };
  const a = parse(next);
  const b = parse(current);
  if (!a || !b) return false;
  for (let index = 0; index < 3; index += 1) {
    if (a[index] !== b[index]) return a[index] > b[index];
  }
  return false;
}

/** Assign the coordinate once and keep it for every retry of this draft. */
export function ensureWorkAssetId(doc: StudioDocument): StudioDocument {
  return doc.assetId ? doc : { ...doc, assetId: newWorkAssetId() };
}

export function findExistingAsset(
  assets: LibraryAssetEntry[] | undefined,
  assetId: string,
): LibraryAssetEntry | undefined {
  return (assets || []).find((entry) => entry.asset_id === assetId);
}

function stripSha(value: string | null | undefined): string {
  return (value || "").replace(/^sha256:/, "");
}

function detailText(result: { detail?: Record<string, unknown> }): string {
  try {
    return JSON.stringify(result.detail ?? {});
  } catch {
    return "";
  }
}

/**
 * Map the backend's structured author-create response to the UI result.
 * A partial install is exposed with its entry, never collapsed into a generic
 * error or a success.
 */
export function mapAuthorCreateFailure(
  result: LibraryAuthorCreateResult,
): RealSaveResult {
  const text = detailText(result);
  if (result.code === "KDNA_AUTHORING_INSTALL_PARTIAL") {
    return {
      ok: false,
      code: "KDNA_WORK_INSTALL_PARTIAL",
      error: result.error,
      entry: result.entry,
      installed_partial: true,
      rollback: result.rollback,
      detail: result.detail,
    };
  }
  if (
    result.code === "KDNA_AUTHORING_INSTALL_FAILED" &&
    /version collision/i.test(text)
  ) {
    return {
      ok: false,
      code: "KDNA_WORK_VERSION_COLLISION",
      error: result.error,
      detail: result.detail,
    };
  }
  if (/KDNA_CLI_UNAVAILABLE|KDNA_CLI_VERSION_MISMATCH|KDNA_NODE_UNAVAILABLE/.test(text)) {
    return {
      ok: false,
      code: "KDNA_WORK_CLI_UNAVAILABLE",
      error: result.error,
      detail: result.detail,
    };
  }
  if (/SOURCE_CAPABILITY_UNAVAILABLE/.test(text)) {
    return {
      ok: false,
      code: "KDNA_WORK_ATTACHMENTS_UNSUPPORTED",
      error: result.error,
      detail: result.detail,
    };
  }
  return {
    ok: false,
    code: result.code || "KDNA_WORK_SAVE_FAILED",
    error: result.error,
    entry: result.entry,
    detail: result.detail,
  };
}

function revisionNotes(result: LibraryAuthorReviseResult): string[] | undefined {
  if (Array.isArray(result.mapping?.notes)) return [...result.mapping.notes];
  const nested = result.detail?.mapping;
  if (nested && typeof nested === "object") {
    const notes = (nested as { notes?: unknown }).notes;
    if (Array.isArray(notes)) return notes.filter((note): note is string => typeof note === "string");
  }
  return undefined;
}

export function mapRevisionFailure(
  result: LibraryAuthorReviseResult,
): RealSaveResult {
  const text = detailText(result);
  const notes = revisionNotes(result);
  if (result.code === "KDNA_REVISION_INSTALL_PARTIAL") {
    return {
      ok: false,
      code: "KDNA_WORK_INSTALL_PARTIAL",
      error: result.error,
      entry: result.entry,
      installed_partial: true,
      rollback: result.rollback,
      mappingNotes: notes,
      detail: result.detail,
    };
  }
  if (
    result.code === "KDNA_REVISION_INSTALL_FAILED" &&
    /version collision/i.test(text)
  ) {
    return {
      ok: false,
      code: "KDNA_WORK_VERSION_COLLISION",
      error: result.error,
      mappingNotes: notes,
      detail: result.detail,
    };
  }
  if (/KDNA_CLI_UNAVAILABLE|KDNA_CLI_VERSION_MISMATCH|KDNA_NODE_UNAVAILABLE/.test(text)) {
    return {
      ok: false,
      code: "KDNA_WORK_CLI_UNAVAILABLE",
      error: result.error,
      mappingNotes: notes,
      detail: result.detail,
    };
  }
  switch (result.code) {
    case "KDNA_REVISION_EXPECTED_A_MISMATCH":
      return {
        ok: false,
        code: "KDNA_WORK_REVISION_BASE_MISMATCH",
        error: result.error,
        mappingNotes: notes,
        detail: result.detail,
      };
    case "KDNA_REVISION_SOURCE_OPEN_FAILED":
      return {
        ok: false,
        code: "KDNA_WORK_REVISION_SOURCE_OPEN_FAILED",
        error: result.error,
        mappingNotes: notes,
        detail: result.detail,
      };
    case "KDNA_REVISION_SOURCE_PACK_FAILED":
      return {
        ok: false,
        code: "KDNA_WORK_REVISION_PACK_FAILED",
        error: result.error,
        mappingNotes: notes,
        detail: result.detail,
      };
    case "KDNA_REVISION_VERSION_NOT_NEW":
      return {
        ok: false,
        code: "KDNA_WORK_REVISION_VERSION_NOT_NEW",
        error: result.error,
        mappingNotes: notes,
        detail: result.detail,
      };
    case "KDNA_REVISION_NO_CHANGES":
      return {
        ok: false,
        code: "KDNA_WORK_REVISION_NO_CHANGES",
        error: result.error,
        mappingNotes: notes,
        detail: result.detail,
      };
    case "KDNA_REVISION_ORIGINAL_CHANGED":
      return {
        ok: false,
        code: "KDNA_WORK_REVISION_ORIGINAL_CHANGED",
        error: result.error,
        installed_partial: false,
        rollback: result.rollback,
        mappingNotes: notes,
        detail: result.detail,
      };
    case "KDNA_REVISION_INSTALL_MISMATCH":
      return {
        ok: false,
        code: "KDNA_WORK_INSTALL_MISMATCH",
        error: result.error,
        rollback: result.rollback,
        mappingNotes: notes,
        detail: result.detail,
      };
    default:
      return {
        ok: false,
        code: result.code || "KDNA_WORK_REVISION_FAILED",
        error: result.error,
        entry: result.entry,
        mappingNotes: notes,
        detail: result.detail,
      };
  }
}

export function mapRevisionSuccess(
  result: LibraryAuthorReviseResult,
): RealSaveResult {
  if (!result.entry) {
    return {
      ok: false,
      code: "KDNA_WORK_ENTRY_MISSING",
      error: "author-revise returned no library entry",
      detail: result.detail,
    };
  }
  const entry = result.entry;
  return {
    ok: true,
    entry,
    asset_id: result.asset_id || entry.asset_id,
    base_version: result.base_version,
    version: result.version || entry.version,
    file: result.file || entry.file || "",
    sha256: result.created?.sha256 || stripSha(entry.asset_sha256 || entry.sha256),
    library_root: result.library_root,
    mappingNotes: Array.isArray(result.mapping?.notes) ? [...result.mapping.notes] : undefined,
  };
}

export function mapAuthorCreateSuccess(
  result: LibraryAuthorCreateResult,
): RealSaveResult {
  if (!result.entry) {
    return {
      ok: false,
      code: "KDNA_WORK_ENTRY_MISSING",
      error: "author-create returned no library entry",
      detail: result.detail,
    };
  }
  const entry = result.entry;
  return {
    ok: true,
    entry,
    asset_id: result.asset_id || entry.asset_id,
    version: result.version || entry.version,
    file: result.file || entry.file || "",
    sha256: result.created?.sha256 || stripSha(entry.asset_sha256 || entry.sha256),
    library_root: result.library_root,
  };
}

export function receiptFromResult(
  result: RealSaveResult,
  title: string,
): RealSaveReceipt | null {
  if (!result.ok || !result.asset_id || !result.version) return null;
  return {
    asset_id: result.asset_id,
    version: result.version,
    title,
    file: result.file || "",
    sha256: result.sha256 || "",
    library_root: result.library_root,
    ...(result.base_version ? { revision_from: result.base_version } : {}),
    ...(result.mappingNotes && result.mappingNotes.length > 0
      ? { mapping_notes: [...result.mappingNotes] }
      : {}),
    saved_at: new Date().toISOString(),
  };
}

/** An identity-only entry for reopening the real reader from a persisted receipt. */
export function entryFromReceipt(
  receipt: RealSaveReceipt,
  doc: StudioDocument,
): LibraryAssetEntry {
  return {
    asset_id: receipt.asset_id,
    version: receipt.version,
    title: receipt.title,
    summary: doc.summary || "",
    domain: doc.domain || "",
    language: "",
    keywords: [],
    state: "enabled",
    source: "work-authoring",
    file: receipt.file,
    asset_sha256: receipt.sha256 ? `sha256:${receipt.sha256}` : undefined,
  };
}
