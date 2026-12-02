import { beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { initI18n } from "../i18n";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    libraryProtectedInspect: vi.fn(),
    libraryProtectedImport: vi.fn(),
  };
});
vi.mock("../tauri", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../tauri")>();
  return { ...actual, pickAssetFile: vi.fn() };
});

import * as api from "../api";
import * as tauri from "../tauri";
import { KdnaPersonalImportPanel } from "./KdnaPersonalImportPanel";

initI18n();

const inspected = {
  ok: true,
  protected: true,
  manifest: { asset_id: "asset:imported", version: "1.0.0" },
  slots: [
    { index: 0, slot: "device", kdf_profile: "kdna.envelope.aead/0.1.0" },
    { index: 1, slot: "recovery", kdf_profile: "kdna.envelope.aead/0.1.0" },
  ],
  has_recovery: true,
};

const entry = {
  asset_id: "asset:imported",
  version: "1.0.0",
  title: "个人加密资产",
  summary: "",
  domain: "",
  state: "enabled",
  added_at: "",
  file: "assets/x.kdna",
  protected: true,
};

function renderPanel() {
  const onImported = vi.fn();
  const onOpenReader = vi.fn();
  const onClose = vi.fn();
  render(<KdnaPersonalImportPanel onImported={onImported} onOpenReader={onOpenReader} onClose={onClose} />);
  return { onImported, onOpenReader, onClose };
}

describe("personal import panel", () => {
  beforeEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it("inspects, imports once with the recovery slot, then clears the code", async () => {
    (tauri.pickAssetFile as any).mockResolvedValue("/tmp/chosen.kdna");
    (api.libraryProtectedInspect as any).mockResolvedValue(inspected);
    (api.libraryProtectedImport as any).mockResolvedValue({
      ok: true, asset_id: "asset:imported", version: "1.0.0", entry,
    });
    const { onImported } = renderPanel();

    fireEvent.click(screen.getByTestId("kdna-personal-import-pick"));
    await waitFor(() => expect(api.libraryProtectedInspect).toHaveBeenCalledWith("/tmp/chosen.kdna"));
    const submit = (await screen.findByTestId("kdna-personal-import-submit")) as HTMLButtonElement;
    expect(submit.disabled).toBe(true);

    fireEvent.change(screen.getByTestId("kdna-personal-import-code"), { target: { value: "RECOVERY-CODE" } });
    fireEvent.change(screen.getByTestId("kdna-personal-import-label"), { target: { value: "本机标签" } });
    expect(submit.disabled).toBe(false);
    fireEvent.click(submit);

    await waitFor(() => expect(api.libraryProtectedImport).toHaveBeenCalledTimes(1));
    const sent = (api.libraryProtectedImport as any).mock.calls[0][0];
    expect(sent).toEqual({
      path: "/tmp/chosen.kdna",
      recovery_code: "RECOVERY-CODE",
      slot_index: 1,
      label: "本机标签",
    });

    await screen.findByTestId("kdna-personal-import-receipt");
    expect(onImported).toHaveBeenCalledTimes(1);
    // The code is gone from the tree the moment the import succeeds.
    expect(document.body.textContent).not.toContain("RECOVERY-CODE");
  });

  it("shows the mapped error and offers no import when the file is not protected", async () => {
    (tauri.pickAssetFile as any).mockResolvedValue("/tmp/plain.kdna");
    (api.libraryProtectedInspect as any).mockResolvedValue({
      ok: false, code: "KDNA_PROTECTION_NOT_PROTECTED",
    });
    renderPanel();

    fireEvent.click(screen.getByTestId("kdna-personal-import-pick"));
    await screen.findByTestId("kdna-personal-import-error");
    expect(screen.queryByTestId("kdna-personal-import-submit")).toBeNull();
    expect(api.libraryProtectedImport).not.toHaveBeenCalled();
  });

  it("does nothing when the picker is cancelled", async () => {
    (tauri.pickAssetFile as any).mockResolvedValue(null);
    renderPanel();

    fireEvent.click(screen.getByTestId("kdna-personal-import-pick"));
    await waitFor(() => expect(tauri.pickAssetFile).toHaveBeenCalledTimes(1));
    expect(api.libraryProtectedInspect).not.toHaveBeenCalled();
    expect(screen.queryByTestId("kdna-personal-import-submit")).toBeNull();
  });

  it("refuses a file without a recovery slot even when a code is typed", async () => {
    (tauri.pickAssetFile as any).mockResolvedValue("/tmp/device-only.kdna");
    (api.libraryProtectedInspect as any).mockResolvedValue({
      ok: true,
      manifest: { asset_id: "asset:imported", version: "1.0.0" },
      slots: [{ index: 0, slot: "device", kdf_profile: "kdna.envelope.aead/0.1.0" }],
      has_recovery: false,
    });
    renderPanel();

    fireEvent.click(screen.getByTestId("kdna-personal-import-pick"));
    await screen.findByTestId("kdna-personal-import-slots");
    fireEvent.change(screen.getByTestId("kdna-personal-import-code"), { target: { value: "CODE" } });
    const submit = screen.getByTestId("kdna-personal-import-submit") as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
  });

  it("allows single-slot external password .kdna to re-wrap into the dual-slot vault", async () => {
    (tauri.pickAssetFile as any).mockResolvedValue("/tmp/single-password.kdna");
    (api.libraryProtectedInspect as any).mockResolvedValue({
      ok: true,
      protected: true,
      manifest: { asset_id: "asset:external-pwd", version: "1.0.0" },
      slots: [{ index: 0, slot: "password", kdf_profile: "scrypt-sha256" }],
      has_recovery: false,
    });
    (api.libraryProtectedImport as any).mockResolvedValue({
      ok: true,
      asset_id: "asset:external-pwd",
      version: "1.0.0",
      recovery_code: "NEW-VAULT-RECOVERY-CODE",
      rewrapped: true,
      entry,
    });
    const { onImported } = renderPanel();

    fireEvent.click(screen.getByTestId("kdna-personal-import-pick"));
    await screen.findByTestId("kdna-personal-import-rewrap-note");

    fireEvent.change(screen.getByTestId("kdna-personal-import-code"), { target: { value: "EXT-PWD-123" } });
    const submit = screen.getByTestId("kdna-personal-import-submit") as HTMLButtonElement;
    expect(submit.disabled).toBe(false);
    fireEvent.click(submit);

    await waitFor(() => expect(api.libraryProtectedImport).toHaveBeenCalledTimes(1));
    expect((api.libraryProtectedImport as any).mock.calls[0][0]).toEqual({
      path: "/tmp/single-password.kdna",
      password: "EXT-PWD-123",
      slot_index: 0,
      label: undefined,
      rewrap_to_vault: true,
    });
    expect(await screen.findByTestId("kdna-personal-import-rewrap-recovery")).toBeTruthy();
    expect(document.body.textContent).toContain("NEW-VAULT-RECOVERY-CODE");
    expect(document.body.textContent).not.toContain("EXT-PWD-123");
    expect(onImported).toHaveBeenCalledTimes(1);
  });
});