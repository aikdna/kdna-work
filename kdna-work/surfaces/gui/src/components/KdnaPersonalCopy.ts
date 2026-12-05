import type { LibraryAssetEntry, ProtectedSlot } from "../api";
import { kdnaPersonalEn } from "../locales/kdnaPersonal";

export const PERSONAL_ERROR_CODES = new Set(
  Object.keys(kdnaPersonalEn.errors),
);

export function personalErrorKey(code?: string | null): string {
  return PERSONAL_ERROR_CODES.has(code || "")
    ? `kdnaPersonal.errors.${code}`
    : "kdnaPersonal.errors.KDNA_PROTECTION_UNKNOWN";
}

export function protectedEntry(entry: LibraryAssetEntry | null | undefined): boolean {
  return !!entry?.protected || !!entry?.requires_decryption;
}

export function recoverySlotIndex(
  slots: ProtectedSlot[] | undefined,
  marker?: number,
): number | null {
  if (typeof marker === "number" && marker >= 0) return marker;
  const named = (slots || []).find((row) => row.slot === "recovery");
  return named ? named.index : null;
}

export function passwordSlot(slots: ProtectedSlot[] | undefined): ProtectedSlot | undefined {
  const named = slots?.find(row => row.slot === "password");
  return named ?? (slots?.length === 1 && slots[0].slot === "primary" ? slots[0] : undefined);
}

export function nextPersonalVersion(version: string): string {
  const match = /^(\d+)\.(\d+)\.(\d+)$/.exec(version.trim());
  if (!match) return "1.0.1";
  return `${match[1]}.${match[2]}.${Number(match[3]) + 1}`;
}

export function compareVersion(a: string, b: string): number {
  const parse = (value: string): number[] | null => {
    const parts = value.trim().split(".").map(Number);
    if (!parts.length || parts.some((part) => !Number.isInteger(part) || part < 0)) return null;
    while (parts.length < 3) parts.push(0);
    return parts.slice(0, 3);
  };
  const left = parse(a);
  const right = parse(b);
  if (!left || !right) return a.localeCompare(b);
  for (let index = 0; index < 3; index += 1) {
    if (left[index] !== right[index]) return left[index] - right[index];
  }
  return 0;
}

export function latestVersion(entries: LibraryAssetEntry[]): LibraryAssetEntry | undefined {
  return [...entries].sort((a, b) => compareVersion(b.version, a.version))[0];
}

export function formatPersonalTime(value: string | undefined, language: string): string {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  try {
    return new Intl.DateTimeFormat(language.startsWith("zh") ? "zh-CN" : "en", {
      dateStyle: "medium",
      timeStyle: "short",
    }).format(date);
  } catch {
    return value;
  }
}

export function displayPersonalTitle(
  entry: LibraryAssetEntry,
  neutralTitle: string,
): string {
  return entry.label?.trim() || entry.title?.trim() || neutralTitle;
}

export function readSourceLabel(
  source: string | undefined,
  t: (key: string) => string,
): string {
  if (source === "protected_read" || source === "install_read" || source === "rekey_verify" || source === "import_read") {
    return t("kdnaPersonal.readByRecovery");
  }
  return t("kdnaPersonal.unknown");
}

export function evidenceMismatch(entry: LibraryAssetEntry): boolean {
  const inspect = entry.protection?.inspect?.A;
  const lastRead = entry.protection?.last_read?.A;
  return !!inspect && !!lastRead && inspect !== lastRead;
}
