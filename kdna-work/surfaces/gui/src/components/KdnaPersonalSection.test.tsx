import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { LibraryAssetEntry } from "../api";
import { initI18n } from "../i18n";
import { KdnaPersonalSection } from "./KdnaPersonalSection";
import { markPersonalPending } from "./KdnaPersonalState";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    libraryAssets: vi.fn(),
    libraryPersonalAssets: vi.fn(),
    libraryVisibility: vi.fn(),
    libraryProtectedRead: vi.fn(),
    libraryProtectedReplaceRecovery: vi.fn(),
    libraryUninstall: vi.fn().mockResolvedValue({ ok: true }),
  };
});

import * as api from "../api";

initI18n();
const owner = "sa-" + "a".repeat(32);
const hiddenAsset = "asset:work:aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const visibleAsset = "asset:work:bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";

function protectedEntry(assetId: string, overrides: Partial<LibraryAssetEntry> = {}): LibraryAssetEntry {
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
  vi.mocked(api.libraryPersonalAssets).mockResolvedValue({
    ok: true,
    assets: [
      protectedEntry(hiddenAsset),
      protectedEntry(visibleAsset, { visibility: "visible", label: "可显示的判断" }),
      {
        asset_id: "asset:public",
        version: "1.0.0",
        title: "Public",
        summary: "",
        domain: "",
        language: "zh",
        keywords: [],
        state: "enabled",
        source: "local",
      },
    ],
  });
  vi.mocked(api.libraryVisibility).mockResolvedValue({ ok: true });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function renderSection(sectionOwner = owner) {
  const onOpen = vi.fn();
  const onCreate = vi.fn();
  const onChanged = vi.fn();
  const view = render(
    <KdnaPersonalSection
      active
      ownerId={sectionOwner}
      onOpen={onOpen}
      onCreate={onCreate}
      onChanged={onChanged}
    />,
  );
  return { onOpen, onCreate, onChanged, view };
}

describe("KdnaPersonalSection", () => {
  it("shows only protected entries, including hidden ones, and requires explicit confirmation before uninstalling", async () => {
    const { onOpen } = renderSection();
    const rows = await screen.findAllByTestId("kdna-personal-row");
    expect(rows).toHaveLength(2);
    expect(screen.getByText("可显示的判断")).toBeTruthy();
    expect(screen.getByText("我的第一份判断")).toBeTruthy();
    expect(screen.queryByText("Public")).toBeNull();
    fireEvent.click(screen.getAllByTestId("kdna-personal-open")[0]);
    expect(onOpen).toHaveBeenCalled();

    // Clicking uninstall opens an explicit alertdialog rather than silently deleting.
    fireEvent.click(screen.getAllByTestId("kdna-personal-delete")[0]);
    expect(api.libraryUninstall).not.toHaveBeenCalled();
    expect(screen.getByRole("alertdialog")).toBeTruthy();
    fireEvent.click(screen.getByTestId("kdna-personal-delete-confirm"));
    await waitFor(() =>
      expect(api.libraryUninstall).toHaveBeenCalledWith(hiddenAsset, "1.0.0", {
        confirmProtected: true,
      }),
    );
  });

  it("labels recorded evidence drift without claiming the current file changed", async () => {
    vi.mocked(api.libraryPersonalAssets).mockResolvedValue({
      ok: true,
      assets: [protectedEntry(hiddenAsset, {
        protection: {
          ...protectedEntry(hiddenAsset).protection!,
          inspect: { A: "sha256:old" },
          last_read: { A: "sha256:new", at: "2026-10-20T00:00:00Z", slot_index: 1 },
        },
      })],
    });
    renderSection();
    expect((await screen.findByTestId("kdna-personal-stale")).textContent).toContain("已记录证据不一致");
    expect(screen.queryByText("当前文件已变化")).toBeNull();
  });

  it("confirms before exposing a visible protected asset in the general list", async () => {
    renderSection();
    await screen.findAllByTestId("kdna-personal-row");
    const showButtons = screen.getAllByTestId("kdna-personal-show");
    fireEvent.click(showButtons[0]);
    expect(screen.getByRole("alertdialog").textContent).toContain("通用真实资产列表");
    fireEvent.click(screen.getByTestId("kdna-personal-visible-confirm"));
    await waitFor(() => expect(api.libraryVisibility).toHaveBeenCalledWith({
      asset_id: hiddenAsset,
      version: "1.0.0",
      visibility: "visible",
    }));
  });

  it("keeps an unconfirmed create visible and opens the recovery path", async () => {
    markPersonalPending(owner, hiddenAsset, "1.0.0");
    renderSection();
    const badge = await screen.findByTestId("kdna-personal-unconfirmed");
    expect(badge).toBeTruthy();
    fireEvent.click(badge);
    expect(await screen.findByTestId("kdna-personal-recovery-panel")).toBeTruthy();
  });

  it("keeps an unconfirmed create after an unlogged refresh", async () => {
    markPersonalPending("", hiddenAsset, "1.0.0");
    const first = renderSection("");
    await screen.findAllByTestId("kdna-personal-row");
    first.view.unmount();

    renderSection("");
    expect(await screen.findByTestId("kdna-personal-unconfirmed")).toBeTruthy();
    expect(values.get("kdnawork:kdna-personal-local-owner:v1")).toMatch(/^local:/);
  });

  it("keeps the empty state actionable and opens a real import flow", async () => {
    vi.mocked(api.libraryPersonalAssets).mockResolvedValue({ ok: true, assets: [] });
    const { onCreate } = renderSection();
    expect(await screen.findByTestId("kdna-personal-empty")).toBeTruthy();
    fireEvent.click(screen.getByTestId("kdna-personal-empty-save"));
    expect(onCreate).toHaveBeenCalled();
    // F4-2b2b: the import entry exists, and it is not a fake one — it opens a
    // panel that has no path, no inspected file and no enabled import action
    // until the user actually picks one.
    expect(screen.getByTestId("kdna-personal-import-start")).toBeTruthy();
    fireEvent.click(screen.getByTestId("kdna-personal-import-start"));
    expect(await screen.findByTestId("kdna-personal-import-panel")).toBeTruthy();
    expect(screen.queryByTestId("kdna-personal-import-submit")).toBeNull();
    expect(screen.getByText(/已有加密 \.kdna？用上方的「导入加密资产」/)).toBeTruthy();
  });
});
