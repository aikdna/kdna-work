import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  isUnconfirmed,
  markPersonalConfirmed,
  markPersonalOrphanKey,
  markPersonalPending,
  personalCoordinate,
  readPersonalConfirmations,
} from "./KdnaPersonalState";

const OWNER = "sa-" + "a".repeat(32);
const ASSET = "asset:work:11111111-1111-4111-8111-111111111111";

let values: Map<string, string>;
let storage: Storage;

beforeEach(() => {
  values = new Map();
  storage = {
    getItem: vi.fn((name: string) => values.get(name) ?? null),
    setItem: vi.fn((name: string, value: string) => { values.set(name, String(value)); }),
    removeItem: vi.fn((name: string) => { values.delete(name); }),
    clear: vi.fn(() => values.clear()),
    key: index => [...values.keys()][index] ?? null,
    get length() { return values.size; },
  };
  vi.stubGlobal("localStorage", storage);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("personal recovery confirmation bookkeeping", () => {
  it("records pending, confirmation and orphan state without any key material", () => {
    markPersonalPending(OWNER, ASSET, "1.0.0");
    let records = readPersonalConfirmations(OWNER);
    expect(records[personalCoordinate(ASSET, "1.0.0")]).toMatchObject({ asset_id: ASSET, version: "1.0.0" });
    expect(isUnconfirmed(records[personalCoordinate(ASSET, "1.0.0")])).toBe(true);
    markPersonalConfirmed(OWNER, ASSET, "1.0.0");
    records = readPersonalConfirmations(OWNER);
    expect(records[personalCoordinate(ASSET, "1.0.0")].confirmed_at).toBeTruthy();
    expect(isUnconfirmed(records[personalCoordinate(ASSET, "1.0.0")])).toBe(false);
    markPersonalOrphanKey(OWNER, ASSET, "1.1.0");
    expect(readPersonalConfirmations(OWNER)[personalCoordinate(ASSET, "1.1.0")].orphan_key).toBe(true);

    const raw = [...values.values()].join("\n");
    expect(raw).not.toMatch(/recovery_code|wrapped_key|device_key|password/i);
    expect(raw).not.toContain("ABCD-EFGH");
  });

  it("is account-scoped and ignores corrupt records", () => {
    markPersonalPending(OWNER, ASSET, "1.0.0");
    expect(readPersonalConfirmations("sa-" + "b".repeat(32))).toEqual({});
    values.set("kdnawork:kdna-personal-recovery:v1:" + OWNER, "{not-json");
    expect(readPersonalConfirmations(OWNER)).toEqual({});
  });

  it("persists unlogged bookkeeping across a fresh module load", async () => {
    markPersonalPending("", ASSET, "1.0.0");
    const localOwner = values.get("kdnawork:kdna-personal-local-owner:v1");
    expect(localOwner).toMatch(/^local:/);
    const record = readPersonalConfirmations("")[personalCoordinate(ASSET, "1.0.0")];
    expect(record).toMatchObject({ asset_id: ASSET, version: "1.0.0" });
    expect(isUnconfirmed(record)).toBe(true);
    expect(values.get(`kdnawork:kdna-personal-recovery:v1:${localOwner}`)).not.toContain("ABCD-EFGH");

    vi.resetModules();
    const fresh = await import("./KdnaPersonalState");
    const freshRecord = fresh.readPersonalConfirmations("")[personalCoordinate(ASSET, "1.0.0")];
    expect(fresh.isUnconfirmed(freshRecord)).toBe(true);
    expect(fresh.readPersonalConfirmations(OWNER)).toEqual({});
  });
});
