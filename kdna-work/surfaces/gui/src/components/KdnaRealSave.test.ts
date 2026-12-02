import { describe, expect, it } from "vitest";
import type { LibraryAssetEntry, LibraryAuthorCreateResult } from "../api";
import {
  ensureWorkAssetId,
  entryFromReceipt,
  findExistingAsset,
  isNewerVersion,
  mapAuthorCreateFailure,
  mapAuthorCreateSuccess,
  mapRevisionFailure,
  mapRevisionSuccess,
  newWorkAssetId,
  nextRevisionVersion,
  receiptFromResult,
} from "./KdnaRealSave";
import type { StudioDocument } from "./KdnaStudioTypes";

const doc: StudioDocument = {
  id: "draft-1",
  title: "判断",
  summary: "",
  domain: "",
  relation: "mine",
  stage: "draft",
  version: "0.1",
  updated: "",
  author: "",
  source: "",
  issues: [],
  changes: [],
};

const entry: LibraryAssetEntry = {
  asset_id: "asset:work:abc",
  version: "1.0.0",
  title: "判断",
  summary: "",
  domain: "",
  language: "zh",
  keywords: [],
  state: "enabled",
  source: "work-authoring",
  file: "assets/asset.work.abc@1.0.0.kdna",
  asset_sha256: "sha256:deadbeef",
};

describe("KdnaRealSave helpers", () => {
  it("generates a unique real coordinate and keeps it once assigned", () => {
    const first = newWorkAssetId();
    const second = newWorkAssetId();
    expect(first).toMatch(/^asset:work:[A-Za-z0-9-]+$/);
    expect(second).not.toBe(first);
    const assigned = ensureWorkAssetId(doc);
    expect(assigned.assetId).toBeTruthy();
    expect(ensureWorkAssetId(assigned).assetId).toBe(assigned.assetId);
  });

  it("finds an existing real asset without guessing a version", () => {
    expect(findExistingAsset([entry], entry.asset_id)?.version).toBe("1.0.0");
    expect(findExistingAsset([entry], "asset:work:other")).toBeUndefined();
    expect(findExistingAsset(undefined, entry.asset_id)).toBeUndefined();
  });

  it("maps a partial install with its entry exposed", () => {
    const result: LibraryAuthorCreateResult = {
      ok: false,
      code: "KDNA_AUTHORING_INSTALL_PARTIAL",
      entry,
      installed_partial: true,
      rollback: { ok: false },
    };
    const mapped = mapAuthorCreateFailure(result);
    expect(mapped.code).toBe("KDNA_WORK_INSTALL_PARTIAL");
    expect(mapped.installed_partial).toBe(true);
    expect(mapped.entry).toEqual(entry);
  });

  it("distinguishes version collision, CLI, and attachment failures", () => {
    expect(
      mapAuthorCreateFailure({
        ok: false,
        code: "KDNA_AUTHORING_INSTALL_FAILED",
        detail: { install: { error: "version collision: asset@1.0.0" } },
      }).code,
    ).toBe("KDNA_WORK_VERSION_COLLISION");
    expect(
      mapAuthorCreateFailure({
        ok: false,
        code: "KDNA_AUTHORING_CREATE_FAILED",
        detail: { create: { error: "KDNA_CLI_UNAVAILABLE" } },
      }).code,
    ).toBe("KDNA_WORK_CLI_UNAVAILABLE");
    expect(
      mapAuthorCreateFailure({
        ok: false,
        code: "KDNA_AUTHORING_CREATE_FAILED",
        detail: { create: { result: { diagnostic: { code: "SOURCE_CAPABILITY_UNAVAILABLE" } } } },
      }).code,
    ).toBe("KDNA_WORK_ATTACHMENTS_UNSUPPORTED");
  });

  it("computes the next patch version for a revision", () => {
    expect(nextRevisionVersion("1.0.0")).toBe("1.0.1");
    expect(nextRevisionVersion("1.0.9")).toBe("1.0.10");
    expect(nextRevisionVersion("2.3.4")).toBe("2.3.5");
    expect(nextRevisionVersion("")).toBe("1.0.1");
    expect(isNewerVersion("1.0.1", "1.0.0")).toBe(true);
    expect(isNewerVersion("1.1", "1.0.9")).toBe(true);
    expect(isNewerVersion("1.0.0", "1.0.0")).toBe(false);
    expect(isNewerVersion("0.9.9", "1.0.0")).toBe(false);
  });

  it("maps revision success and failure codes", () => {
    const success = mapRevisionSuccess({
      ok: true,
      asset_id: "asset:work:abc",
      base_version: "1.0.0",
      version: "1.0.1",
      entry: { ...entry, version: "1.0.1" },
      created: { sha256: "c".repeat(64) },
      library_root: "/tmp/lib",
      mapping: { notes: ["method_preserved:feeling"] },
    });
    expect(success.ok).toBe(true);
    expect(success.base_version).toBe("1.0.0");
    expect(success.sha256).toBe("c".repeat(64));
    const receipt = receiptFromResult(success, "判断");
    expect(receipt?.revision_from).toBe("1.0.0");
    expect(receipt?.mapping_notes).toEqual(["method_preserved:feeling"]);
    expect(
      mapRevisionFailure({
        ok: false,
        code: "KDNA_REVISION_EXPECTED_A_MISMATCH",
      }).code,
    ).toBe("KDNA_WORK_REVISION_BASE_MISMATCH");
    expect(
      mapRevisionFailure({
        ok: false,
        code: "KDNA_REVISION_SOURCE_OPEN_FAILED",
      }).code,
    ).toBe("KDNA_WORK_REVISION_SOURCE_OPEN_FAILED");
    expect(
      mapRevisionFailure({
        ok: false,
        code: "KDNA_REVISION_SOURCE_PACK_FAILED",
      }).code,
    ).toBe("KDNA_WORK_REVISION_PACK_FAILED");
    expect(
      mapRevisionFailure({
        ok: false,
        code: "KDNA_REVISION_VERSION_NOT_NEW",
      }).code,
    ).toBe("KDNA_WORK_REVISION_VERSION_NOT_NEW");
    expect(
      mapRevisionFailure({
        ok: false,
        code: "KDNA_REVISION_INSTALL_FAILED",
        detail: { install: { error: "version collision: asset@1.0.1" } },
      }).code,
    ).toBe("KDNA_WORK_VERSION_COLLISION");
    const partial = mapRevisionFailure({
      ok: false,
      code: "KDNA_REVISION_INSTALL_PARTIAL",
      entry,
      installed_partial: true,
    });
    expect(partial.code).toBe("KDNA_WORK_INSTALL_PARTIAL");
    expect(partial.installed_partial).toBe(true);
    const noChanges = mapRevisionFailure({
      ok: false,
      code: "KDNA_REVISION_NO_CHANGES",
      mapping: { notes: ["scope_preserved:a", "method_preserved:feeling"] },
    });
    expect(noChanges.code).toBe("KDNA_WORK_REVISION_NO_CHANGES");
    expect(noChanges.mappingNotes).toEqual(["scope_preserved:a", "method_preserved:feeling"]);
    // The HTTP route returns the mapping inside detail, not at the top level.
    const nestedNoChanges = mapRevisionFailure({
      ok: false,
      code: "KDNA_REVISION_NO_CHANGES",
      detail: { mapping: { notes: ["scope_preserved:opening"] } },
    });
    expect(nestedNoChanges.mappingNotes).toEqual(["scope_preserved:opening"]);
    const changed = mapRevisionFailure({
      ok: false,
      code: "KDNA_REVISION_ORIGINAL_CHANGED",
      rollback: { ok: true },
    });
    expect(changed.code).toBe("KDNA_WORK_REVISION_ORIGINAL_CHANGED");
    expect(changed.installed_partial).toBe(false);
  });

  it("requires a real library entry for success", () => {
    expect(mapAuthorCreateSuccess({ ok: true }).code).toBe("KDNA_WORK_ENTRY_MISSING");
    const mapped = mapAuthorCreateSuccess({
      ok: true,
      entry,
      created: { sha256: "deadbeef" },
      library_root: "/tmp/lib",
    });
    expect(mapped.ok).toBe(true);
    expect(mapped.sha256).toBe("deadbeef");
    const receipt = receiptFromResult(mapped, "判断");
    expect(receipt).toMatchObject({
      asset_id: entry.asset_id,
      version: "1.0.0",
      title: "判断",
      file: entry.file,
      sha256: "deadbeef",
      library_root: "/tmp/lib",
    });
    expect(entryFromReceipt(receipt!, doc).asset_sha256).toBe("sha256:deadbeef");
  });
});
