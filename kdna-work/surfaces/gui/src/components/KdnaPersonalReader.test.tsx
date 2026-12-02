import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { LibraryAssetEntry, ProtectedReadResult } from "../api";
import { initI18n } from "../i18n";
import { KdnaRealReader } from "./KdnaRealLibrary";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    libraryAssets: vi.fn(),
    libraryNativeRead: vi.fn(),
    libraryProtectedRead: vi.fn(),
    libraryStatus: vi.fn(),
  };
});

import * as api from "../api";

initI18n();
const assetId = "asset:work:aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";

function protectedEntry(overrides: Partial<LibraryAssetEntry> = {}): LibraryAssetEntry {
  return {
    asset_id: assetId,
    version: "1.0.0",
    title: "个人加密资产",
    summary: "加密保存的个人判断",
    domain: "",
    language: "zh",
    keywords: [],
    state: "enabled",
    source: "work-protected",
    protected: true,
    requires_decryption: true,
    visibility: "hidden",
    label: "我的第一份判断",
    asset_sha256: "sha256:a",
    protection: {
      kind: "password",
      slots: [
        { index: 0, slot: "device", kdf_profile: "scrypt-sha256" },
        { index: 1, slot: "recovery", kdf_profile: "scrypt-sha256" },
      ],
      has_recovery: true,
      recovery_slot_index: 1,
      key_ref: { account: "private-account" },
      inspect: { A: "sha256:a", at: "2026-10-20T00:00:00Z" },
      last_read: { A: "sha256:a", at: "2026-10-20T00:00:00Z", slot_index: 1, source: "protected_read" },
    },
    ...overrides,
  };
}

const catalog = (): ProtectedReadResult => ({
  ok: true,
  protected: true,
  channel: "protected",
  status: "catalog_only",
  asset: { asset_id: assetId, asset_version: "1.0.0" },
  snapshot_id: "snapshot:test",
  budget: { required_bytes: "10", actual_bytes: "10" },
  diagnostics: [],
  catalog: [{ judgment_id: "j:one", focus: "First judgment" }],
  envelope: {
    digests: { A: { observed: "sha256:a" } },
    content: { catalog: [{ judgment_id: "j:one", focus: "First judgment" }] },
  },
  last_read: { A: "sha256:a", at: "2026-10-20T00:00:00Z", source: "protected_read", slot_index: 1 },
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("protected personal reader", () => {
  it("starts locked and unlocks with the device key without exposing a code", async () => {
    vi.mocked(api.libraryProtectedRead).mockResolvedValue(catalog());
    render(<KdnaRealReader entry={protectedEntry()} onBack={() => undefined} />);
    expect(screen.getByTestId("kdna-personal-unlock")).toBeTruthy();
    expect(screen.queryByTestId("kdna-personal-unlock-code")).toBeNull();
    fireEvent.click(screen.getByTestId("kdna-personal-device-unlock"));
    await waitFor(() => expect(api.libraryProtectedRead).toHaveBeenCalledWith(expect.objectContaining({
      asset_id: assetId,
      version: "1.0.0",
      mode: "catalog",
    })));
    expect(await screen.findByText("First judgment")).toBeTruthy();
    expect(screen.queryByTestId("kdna-personal-unlock")).toBeNull();
  });

  it("unlocks with a recovery code and keeps it only in memory", async () => {
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    vi.mocked(api.libraryProtectedRead).mockResolvedValue(catalog());
    render(<KdnaRealReader entry={protectedEntry({
      protection: {
        ...protectedEntry().protection!,
        key_ref: null,
      },
    })} onBack={() => undefined} />);
    const code = "ABCD-EFGH-IJKL-MNOP";
    fireEvent.change(screen.getByTestId("kdna-personal-unlock-code"), { target: { value: code } });
    fireEvent.click(screen.getByTestId("kdna-personal-unlock-submit"));
    await waitFor(() => expect(api.libraryProtectedRead).toHaveBeenCalledWith(expect.objectContaining({
      recovery_code: code,
      slot_index: 1,
    })));
    expect(await screen.findByText("First judgment")).toBeTruthy();
    expect(setItem).not.toHaveBeenCalled();
  });

  it("reports a wrong code without claiming success", async () => {
    vi.mocked(api.libraryProtectedRead).mockResolvedValue({
      ok: false,
      code: "KDNA_PROTECTION_AUTHENTICATION_FAILED",
      error: "the supplied key or recovery code does not open this judgment",
    } as ProtectedReadResult);
    render(<KdnaRealReader entry={protectedEntry({
      protection: { ...protectedEntry().protection!, key_ref: null },
    })} onBack={() => undefined} />);
    fireEvent.change(screen.getByTestId("kdna-personal-unlock-code"), { target: { value: "wrong" } });
    fireEvent.click(screen.getByTestId("kdna-personal-unlock-submit"));
    expect(await screen.findByTestId("kdna-personal-read-failure")).toBeTruthy();
    expect(screen.getByText("恢复码不正确，或这个槽不能打开这份判断。")).toBeTruthy();
    expect(screen.queryByText("First judgment")).toBeNull();
  });

  it("uses recorded-evidence wording for stale evidence, and only claims a changed file after a failed read", async () => {
    vi.mocked(api.libraryProtectedRead).mockResolvedValue({
      ok: false,
      code: "KDNA_PROTECTION_ASSET_CHANGED",
      error: "the protected file changed before it could be opened",
    } as ProtectedReadResult);
    render(<KdnaRealReader entry={protectedEntry({
      protection: {
        ...protectedEntry().protection!,
        inspect: { A: "sha256:old" },
        last_read: { A: "sha256:new", at: "2026-10-20T00:00:00Z", slot_index: 1 },
      },
    })} onBack={() => undefined} />);
    expect(screen.getByTestId("kdna-personal-reader-stale")).toBeTruthy();
    expect(screen.getByText("已记录证据不一致")).toBeTruthy();
    expect(screen.queryByText("当前文件已变化")).toBeNull();
    fireEvent.click(screen.getByTestId("kdna-personal-device-unlock"));
    expect(await screen.findByText("当前文件已变化，无法用旧证据打开。")).toBeTruthy();
  });

  it("offers revision only when a source draft is available", async () => {
    vi.mocked(api.libraryProtectedRead).mockResolvedValue(catalog());
    const { rerender } = render(<KdnaRealReader entry={protectedEntry()} onBack={() => undefined} />);
    fireEvent.click(screen.getByTestId("kdna-personal-device-unlock"));
    await screen.findByText("First judgment");
    expect(screen.queryByTestId("kdna-personal-revise-open")).toBeNull();
    expect(screen.getByText(/没有可编辑的来源草稿/)).toBeTruthy();
    rerender(<KdnaRealReader entry={protectedEntry()} onBack={() => undefined} onRequestRevision={() => undefined} />);
    expect(screen.getByTestId("kdna-personal-revise-open")).toBeTruthy();
  });
});
