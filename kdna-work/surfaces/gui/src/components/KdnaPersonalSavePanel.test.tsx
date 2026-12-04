import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ComponentProps } from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { LibraryAssetEntry, ProtectedCreateResult, ProtectedReadResult, ProtectedReviseResult } from "../api";
import { initI18n } from "../i18n";
import { KdnaPersonalSavePanel } from "./KdnaPersonalSavePanel";
import type { StudioDocument } from "./KdnaStudioTypes";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    libraryAssets: vi.fn(),
    libraryPersonalAssets: vi.fn(),
    libraryProtectedCreate: vi.fn(),
    libraryProtectedRead: vi.fn(),
    libraryProtectedReplaceRecovery: vi.fn(),
    libraryProtectedRevise: vi.fn(),
  };
});
vi.mock("./KdnaRealSave", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./KdnaRealSave")>();
  return { ...actual, newWorkAssetId: () => "asset:work:aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa" };
});

import * as api from "../api";

initI18n();
const owner = "sa-" + "a".repeat(32);
const assetId = "asset:work:aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const code = "ABCD-EFGH-IJKL-MNOP";

const draft: StudioDocument = {
  id: "draft-1",
  title: "Sensitive draft title",
  summary: "Sensitive summary",
  domain: "work",
  relation: "mine",
  stage: "draft",
  version: "0.1",
  updated: "",
  author: "",
  source: "",
  issues: [{
    id: "opening",
    question: "What first?",
    judgment: "Start with evidence.",
    why: "Because.",
    conditions: "internal",
    source: "draft",
  }],
  changes: [],
};

const entry: LibraryAssetEntry = {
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
  },
};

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
  vi.mocked(api.libraryPersonalAssets).mockResolvedValue({ ok: true, assets: [] });
  vi.mocked(api.libraryProtectedRead).mockResolvedValue({
    ok: true,
    status: "catalog_only",
    channel: "protected",
    catalog: [],
    last_read: { A: "sha256:a", at: "2026-10-20T00:00:00Z", source: "protected_read", slot_index: 1 },
  } as ProtectedReadResult);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function renderPanel(props: Partial<ComponentProps<typeof KdnaPersonalSavePanel>> = {}) {
  const onSaved = vi.fn();
  const onClose = vi.fn();
  const onOpenReader = vi.fn();
  const onStateChanged = vi.fn();
  const view = render(
    <KdnaPersonalSavePanel
      draft={draft}
      language="zh"
      ownerId={owner}
      onClose={onClose}
      onSaved={onSaved}
      onOpenReader={onOpenReader}
      onStateChanged={onStateChanged}
      {...props}
    />,
  );
  return { view, onSaved, onClose, onOpenReader, onStateChanged };
}

describe("KdnaPersonalSavePanel", () => {
  it("creates, verifies and confirms a one-time recovery code without persisting it", async () => {
    vi.mocked(api.libraryProtectedCreate).mockResolvedValue({
      ok: true,
      asset_id: assetId,
      version: "1.0.0",
      entry,
      slots: entry.protection!.slots,
      recovery_code: code,
    } as ProtectedCreateResult);
    const log = vi.spyOn(console, "log").mockImplementation(() => undefined);
    const { onSaved, onStateChanged } = renderPanel();
    expect(screen.getByTestId("kdna-personal-recovery-loss").textContent)
      .toBe("恢复码只显示一次；丢失后只能用本机设备钥重置，设备钥和恢复码都丢失则无法恢复。");
    fireEvent.change(screen.getByTestId("kdna-personal-label"), { target: { value: "我的第一份判断" } });
    fireEvent.click(screen.getByTestId("kdna-personal-submit"));

    expect(await screen.findByTestId("kdna-recovery-panel")).toBeTruthy();
    expect(screen.getByTestId("kdna-recovery-code").textContent).toBe(code);
    expect(api.libraryProtectedRead).toHaveBeenCalledWith(expect.objectContaining({
      asset_id: assetId,
      version: "1.0.0",
      recovery_code: code,
      slot_index: 1,
    }));
    const pending = values.get(`kdnawork:kdna-personal-recovery:v1:${owner}`)!;
    expect(pending).toContain(assetId);
    expect(pending).not.toContain(code);
    expect(pending).not.toMatch(/recovery_code|wrapped_key|device_key|salt|kdf_params/i);

    await waitFor(() => expect((screen.getByTestId("kdna-recovery-confirm") as HTMLButtonElement).disabled).toBe(true));
    fireEvent.click(screen.getByTestId("kdna-recovery-saved"));
    await waitFor(() => expect((screen.getByTestId("kdna-recovery-confirm") as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByTestId("kdna-recovery-confirm"));
    expect(onSaved).toHaveBeenCalledWith(
      expect.objectContaining({ asset_id: assetId, version: "1.0.0", label: "我的第一份判断" }),
      entry,
    );
    expect(onStateChanged).toHaveBeenCalled();
    expect(values.get(`kdnawork:kdna-personal-recovery:v1:${owner}`)).not.toContain(code);
    expect(log).not.toHaveBeenCalled();
    expect(screen.queryByTestId("kdna-recovery-code")).toBeNull();
    expect(screen.getByTestId("kdna-personal-save-panel").getAttribute("data-recovery-held")).toBe("false");
  });

  it("records the non-secret pending coordinate before the create request resolves", async () => {
    let resolve!: (value: ProtectedCreateResult) => void;
    vi.mocked(api.libraryProtectedCreate).mockImplementation(() => new Promise((done) => { resolve = done; }));
    renderPanel();
    fireEvent.click(screen.getByTestId("kdna-personal-submit"));
    await waitFor(() => expect(api.libraryProtectedCreate).toHaveBeenCalled());
    const raw = values.get(`kdnawork:kdna-personal-recovery:v1:${owner}`)!;
    expect(raw).toContain(assetId);
    expect(raw).toContain('"version":"1.0.0"');
    expect(raw).not.toContain(code);
    resolve({
      ok: true,
      asset_id: assetId,
      version: "1.0.0",
      entry,
      slots: entry.protection!.slots,
      recovery_code: code,
    } as ProtectedCreateResult);
    await screen.findByTestId("kdna-recovery-panel");
  });

  it("marks a pending create before the request and warns before closing an unconfirmed code", async () => {
    vi.mocked(api.libraryProtectedCreate).mockResolvedValue({
      ok: true,
      asset_id: assetId,
      version: "1.0.0",
      entry,
      slots: entry.protection!.slots,
      recovery_code: code,
    } as ProtectedCreateResult);
    const { onClose } = renderPanel();
    fireEvent.click(screen.getByTestId("kdna-personal-submit"));
    await screen.findByTestId("kdna-recovery-panel");
    expect(api.libraryProtectedCreate).toHaveBeenCalled();
    fixturePendingContains(assetId);
    fireEvent.click(screen.getByRole("button", { name: "稍后查看" }));
    expect(screen.getByRole("alertdialog")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "仍然关闭" }));
    expect(onClose).toHaveBeenCalled();
    expect(values.get(`kdnawork:kdna-personal-recovery:v1:${owner}`)).not.toContain(code);
  });

  it("does not claim success when the recovery code verification fails", async () => {
    vi.mocked(api.libraryProtectedCreate).mockResolvedValue({
      ok: true,
      asset_id: assetId,
      version: "1.0.0",
      entry,
      slots: entry.protection!.slots,
      recovery_code: code,
    } as ProtectedCreateResult);
    vi.mocked(api.libraryProtectedRead).mockResolvedValue({
      ok: false,
      code: "KDNA_PROTECTION_AUTHENTICATION_FAILED",
      error: "bad code",
    } as ProtectedReadResult);
    renderPanel();
    fireEvent.click(screen.getByTestId("kdna-personal-submit"));
    await screen.findByTestId("kdna-recovery-panel");
    fireEvent.click(screen.getByTestId("kdna-recovery-saved"));
    await waitFor(() => expect((screen.getByTestId("kdna-recovery-confirm") as HTMLButtonElement).disabled).toBe(true));
    expect(screen.getByText("恢复码验证失败，请检查后再试。")).toBeTruthy();
    expect(screen.queryByTestId("kdna-personal-save-receipt")).toBeNull();
  });

  it("offers a new asset id instead of looping after an orphan device-key account", async () => {
    vi.mocked(api.libraryProtectedCreate).mockResolvedValue({
      ok: false,
      code: "KDNA_PROTECTION_KEY_ACCOUNT_EXISTS",
      error: "a device key already exists for this asset version",
    } as ProtectedCreateResult);
    renderPanel();
    fireEvent.click(screen.getByTestId("kdna-personal-submit"));
    expect((await screen.findByTestId("kdna-personal-error")).getAttribute("data-code")).toBe("KDNA_PROTECTION_KEY_ACCOUNT_EXISTS");
    expect(screen.getByTestId("kdna-personal-new-id")).toBeTruthy();
    expect(screen.getByText(/不会自动清理或重复使用/)).toBeTruthy();
  });

  it("requires the recovery code for a two-slot revision and never stores it", async () => {
    vi.mocked(api.libraryProtectedRevise).mockResolvedValue({
      ok: true,
      asset_id: assetId,
      base_version: "1.0.0",
      version: "1.0.1",
      entry: { ...entry, version: "1.0.1" },
    } as ProtectedReviseResult);
    const receipt = { asset_id: assetId, version: "1.0.0", label: "我的第一份判断" };
    const { onSaved } = renderPanel({ existing: receipt, existingEntry: entry });
    expect((screen.getByTestId("kdna-personal-revise-submit") as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByTestId("kdna-personal-revise-code"), { target: { value: code } });
    fireEvent.click(screen.getByTestId("kdna-personal-revise-submit"));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(api.libraryProtectedRevise).toHaveBeenCalledWith(expect.objectContaining({
      asset_id: assetId,
      base_version: "1.0.0",
      recovery_code: code,
      draft: expect.objectContaining({ version: "1.0.1" }),
    }));
    expect(values.get(`kdnawork:kdna-personal-recovery:v1:${owner}`)).not.toContain(code);
  });

  it("displays explicit offline password warning right above the encryption confirm button", () => {
    renderPanel();
    const warning = screen.getByTestId("kdna-offline-password-warning");
    expect(warning.textContent).toContain("密码仅用于本地加密，AIKDNA 永不保存也无法找回，请妥善记录。");
  });
});

function fixturePendingContains(asset: string) {
  expect(values.get(`kdnawork:kdna-personal-recovery:v1:${owner}`)).toContain(asset);
}
