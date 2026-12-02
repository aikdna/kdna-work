/**
 * Non-secret personal-encryption bookkeeping.
 *
 * This store exists only to remember that a protected create is pending and
 * whether the user has confirmed saving the recovery code. It must never hold
 * the recovery code, device key, plaintext, or any wrapped key material.
 */
export type PersonalConfirmRecord = {
  asset_id: string;
  version: string;
  pending_at?: string;
  confirmed_at?: string;
  /** A Keychain account existed but no library entry could be installed. */
  orphan_key?: boolean;
};

export type PersonalConfirmMap = Record<string, PersonalConfirmRecord>;

const PREFIX = "kdnawork:kdna-personal-recovery:v1:";
const LOCAL_OWNER_KEY = "kdnawork:kdna-personal-local-owner:v1";
const MAX_RECORDS = 200;
let memoryLocalOwner = "";

export function personalCoordinate(assetId: string, version: string): string {
  return `${assetId}@${version}`;
}

function storageKey(ownerId: string): string {
  return `${PREFIX}${ownerId}`;
}

function newLocalOwner(): string {
  const id = globalThis.crypto?.randomUUID?.()
    || `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  return `local:${id}`;
}

/**
 * Pending/confirmed bookkeeping must outlive a refresh even before sign-in.
 * The fallback is a random, non-secret installation id in localStorage; it is
 * not an account identity and owns no credentials.
 */
function existingLocalOwner(): string {
  if (memoryLocalOwner) return memoryLocalOwner;
  try {
    const stored = localStorage.getItem(LOCAL_OWNER_KEY);
    if (stored) {
      memoryLocalOwner = stored;
      return stored;
    }
  } catch {
    /* localStorage may be unavailable. */
  }
  return "";
}

function ensureLocalOwner(): string {
  const existing = existingLocalOwner();
  if (existing) return existing;
  const created = newLocalOwner();
  memoryLocalOwner = created;
  try {
    localStorage.setItem(LOCAL_OWNER_KEY, created);
  } catch {
    /* Keep the in-memory id for this session. */
  }
  return created;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

function isText(value: unknown, maximum: number): value is string {
  return typeof value === "string" && value.length > 0 && value.length <= maximum;
}

function validRecord(value: unknown): value is PersonalConfirmRecord {
  if (!isRecord(value)) return false;
  if (!isText(value.asset_id, 200) || !isText(value.version, 80)) return false;
  if (value.pending_at !== undefined && !isText(value.pending_at, 80)) return false;
  if (value.confirmed_at !== undefined && !isText(value.confirmed_at, 80)) return false;
  if (value.orphan_key !== undefined && typeof value.orphan_key !== "boolean") return false;
  return true;
}

export function readPersonalConfirmations(ownerId: string): PersonalConfirmMap {
  const bookkeepingOwner = ownerId || existingLocalOwner();
  if (!bookkeepingOwner) return {};
  try {
    const raw = localStorage.getItem(storageKey(bookkeepingOwner));
    if (raw === null) return {};
    const parsed: unknown = JSON.parse(raw);
    if (!isRecord(parsed)) return {};
    const result: PersonalConfirmMap = {};
    for (const [key, value] of Object.entries(parsed)) {
      if (!validRecord(value) || key !== personalCoordinate(value.asset_id, value.version)) continue;
      result[key] = { ...value };
    }
    return result;
  } catch {
    return {};
  }
}

function prune(map: PersonalConfirmMap): PersonalConfirmMap {
  const rows = Object.entries(map);
  if (rows.length <= MAX_RECORDS) return map;
  rows.sort(([, a], [, b]) =>
    (b.confirmed_at || b.pending_at || "").localeCompare(a.confirmed_at || a.pending_at || ""),
  );
  return Object.fromEntries(rows.slice(0, MAX_RECORDS));
}

function update(
  ownerId: string,
  assetId: string,
  version: string,
  change: (record: PersonalConfirmRecord) => PersonalConfirmRecord,
): void {
  const bookkeepingOwner = ownerId || ensureLocalOwner();
  if (!bookkeepingOwner) return;
  try {
    const map = readPersonalConfirmations(bookkeepingOwner);
    const key = personalCoordinate(assetId, version);
    const current = map[key] || { asset_id: assetId, version };
    map[key] = change(current);
    localStorage.setItem(storageKey(bookkeepingOwner), JSON.stringify(prune(map)));
  } catch {
    /* localStorage may be unavailable; the in-memory UI state still works. */
  }
}

export function markPersonalPending(ownerId: string, assetId: string, version: string): void {
  update(ownerId, assetId, version, record => ({
    ...record,
    pending_at: record.pending_at || new Date().toISOString(),
  }));
}

export function markPersonalConfirmed(ownerId: string, assetId: string, version: string): void {
  update(ownerId, assetId, version, record => ({
    ...record,
    confirmed_at: record.confirmed_at || new Date().toISOString(),
    pending_at: record.pending_at || new Date().toISOString(),
  }));
}

export function markPersonalOrphanKey(ownerId: string, assetId: string, version: string): void {
  update(ownerId, assetId, version, record => ({
    ...record,
    pending_at: record.pending_at || new Date().toISOString(),
    orphan_key: true,
  }));
}

export function isUnconfirmed(record: PersonalConfirmRecord | undefined): boolean {
  return !!record && !record.confirmed_at;
}
