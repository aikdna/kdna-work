import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import i18n, { initI18n } from "../i18n";
import type { LibraryAssetEntry, TaskDetailResult } from "../api";
import type { ProtectedTaskAuthorizationRequest } from "../api/protectedTask";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    getTasks: vi.fn(),
    getTaskDetail: vi.fn(),
    libraryAssets: vi.fn(),
    libraryNativeRead: vi.fn(),
  };
});

vi.mock("../api/protectedTask", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/protectedTask")>();
  return {
    ...actual,
    listProtectedPersonalAssets: vi.fn(),
    readProtectedTaskCatalog: vi.fn(),
  };
});

import * as api from "../api";
import * as protectedApi from "../api/protectedTask";
import { ProtectedTaskAuthModal } from "./ProtectedTaskAuthModal";
import { TaskDetailView } from "./TaskDetailView";
import { TaskJudgmentPicker } from "./TaskJudgmentPicker";
import { TaskJudgmentReadScope } from "./TaskJudgmentReadScope";
import { WorkJudgmentControl } from "./WorkJudgmentControl";

initI18n();

const SHA_A = "sha256:" + "a".repeat(64);
const ASSET_ID = "asset:work:11111111-2222-4333-8444-555555555555";

function makeProtectedAsset(overrides: Partial<LibraryAssetEntry> = {}): LibraryAssetEntry {
  return {
    asset_id: ASSET_ID,
    version: "1.0.0",
    title: "Personal judgment",
    label: "我的核心投资原则",
    summary: "Encrypted personal judgment.",
    domain: "",
    language: "zh",
    keywords: [],
    state: "enabled",
    source: "work-protected",
    protected: true,
    requires_decryption: true,
    visibility: "hidden",
    asset_sha256: SHA_A,
    protection: {
      kind: "password",
      slots: [
        { index: 0, slot: "device", kdf_profile: "scrypt-sha256" },
        { index: 1, slot: "recovery", kdf_profile: "scrypt-sha256" },
      ],
      has_recovery: true,
      recovery_slot_index: 1,
      key_ref: { account: `${ASSET_ID}@1.0.0:slot0` },
    },
    ...overrides,
  };
}

describe("ProtectedTaskAuthModal", () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    await i18n.changeLanguage("zh");
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("shows encrypted asset, judgments, outbound model, zero-plaintext promise, and requires disclosure check", () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    render(
      <ProtectedTaskAuthModal
        open
        asset={makeProtectedAsset()}
        selectedJudgments={[{ judgment_id: "rule-alpha", focus: "先验边界再执行" }]}
        targetProvider="openai"
        targetModel="gpt-4o"
        onConfirm={onConfirm}
        onCancel={onCancel}
      />,
    );

    expect(screen.getByTestId("protected-auth-asset-title").textContent).toContain("我的核心投资原则");
    expect(screen.getByTestId("protected-auth-judgments").textContent).toContain("先验边界再执行");
    expect(screen.getByTestId("protected-auth-judgments").textContent).toContain("rule-alpha");
    expect(screen.getByTestId("protected-auth-target-badge").textContent).toBe("openai / gpt-4o");
    expect(screen.getByTestId("protected-auth-zero-plaintext").textContent).toContain("明文仅用于本次请求，不写入任务记录或磁盘日志");

    const confirmBtn = screen.getByTestId("protected-auth-confirm") as HTMLButtonElement;
    expect(confirmBtn.disabled).toBe(true);

    fireEvent.click(screen.getByTestId("protected-auth-disclosure-checkbox"));
    expect(confirmBtn.disabled).toBe(false);

    fireEvent.click(confirmBtn);
    expect(onConfirm).toHaveBeenCalledTimes(1);
    expect(onConfirm).toHaveBeenCalledWith({
      authorized: true,
      disclosure_acknowledged: true,
      asset_id: ASSET_ID,
      asset_version: "1.0.0",
      asset_sha256: SHA_A,
      selected_judgment_ids: ["rule-alpha"],
      target_provider: "openai",
      target_model: "gpt-4o",
      unlock_method: "device_key",
    });
  });

  it("blocks confirmation when target model is missing", () => {
    render(
      <ProtectedTaskAuthModal
        open
        asset={makeProtectedAsset()}
        selectedJudgments={[{ judgment_id: "rule-alpha" }]}
        targetProvider=""
        targetModel=""
        onConfirm={vi.fn()}
        onCancel={vi.fn()}
      />,
    );

    expect(screen.getByTestId("protected-auth-target-missing")).toBeTruthy();
    fireEvent.click(screen.getByTestId("protected-auth-disclosure-checkbox"));
    expect((screen.getByTestId("protected-auth-confirm") as HTMLButtonElement).disabled).toBe(true);
  });

  it("keeps recovery code strictly in memory without touching storage and clears on cancel", () => {
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    const assetNoDevice = makeProtectedAsset({
      protection: {
        kind: "password",
        slots: [{ index: 1, slot: "recovery", kdf_profile: "scrypt-sha256" }],
        has_recovery: true,
        recovery_slot_index: 1,
        key_ref: null,
      },
    });
    render(
      <ProtectedTaskAuthModal
        open
        asset={assetNoDevice}
        selectedJudgments={[{ judgment_id: "rule-alpha" }]}
        targetProvider="anthropic"
        targetModel="claude-3-7-sonnet"
        onConfirm={onConfirm}
        onCancel={onCancel}
      />,
    );

    fireEvent.click(screen.getByTestId("protected-auth-disclosure-checkbox"));
    const confirmBtn = screen.getByTestId("protected-auth-confirm") as HTMLButtonElement;
    expect(confirmBtn.disabled).toBe(true);

    const code = "ABCD-EFGH-IJKL-MNOP";
    fireEvent.change(screen.getByTestId("protected-auth-secret-input"), { target: { value: code } });
    expect(confirmBtn.disabled).toBe(false);

    fireEvent.click(confirmBtn);
    expect(onConfirm).toHaveBeenCalledWith(expect.objectContaining({
      unlock_method: "recovery_code",
      recovery_code: code,
      slot_index: 1,
      target_provider: "anthropic",
      target_model: "claude-3-7-sonnet",
    }));
    expect(setItem).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId("protected-auth-cancel"));
    expect(onCancel).toHaveBeenCalledTimes(1);
  });

  it("renders bilingual English copy and clear error messages", async () => {
    await i18n.changeLanguage("en");
    render(
      <ProtectedTaskAuthModal
        open
        asset={makeProtectedAsset()}
        selectedJudgments={[{ judgment_id: "rule-alpha" }]}
        targetProvider="openai"
        targetModel="gpt-4o"
        errorCode="KDNA_TASK_PROTECTED_TARGET_MISMATCH"
        onConfirm={vi.fn()}
        onCancel={vi.fn()}
      />,
    );

    expect(screen.getByTestId("protected-auth-title").textContent).toContain("Single-Task Encrypted Authorization");
    expect(screen.getByTestId("protected-auth-zero-plaintext").textContent).toContain("never written to task records");
    expect(screen.getByTestId("protected-auth-error").textContent).toContain("provider or model changed");
  });
});

describe("TaskJudgmentPicker with allowProtected", () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    await i18n.changeLanguage("zh");
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("requires explicit unlock + modal authorization and invalidates when target model changes", async () => {
    const protectedAsset = makeProtectedAsset();
    vi.mocked(api.libraryAssets).mockResolvedValue({ ok: true, assets: [] });
    vi.mocked(protectedApi.listProtectedPersonalAssets).mockResolvedValue({
      ok: true,
      assets: [protectedAsset],
    });
    vi.mocked(protectedApi.readProtectedTaskCatalog).mockResolvedValue({
      ok: true,
      protected: true,
      catalog: [{ judgment_id: "rule-alpha", focus: "先验边界再执行" }],
    });

    const onAuth = vi.fn<(auth: ProtectedTaskAuthorizationRequest | null) => void>();
    const { rerender } = render(
      <TaskJudgmentPicker
        maxJudgmentIds={4}
        testPrefix="prot"
        allowProtected
        targetProvider="openai"
        targetModel="gpt-4o"
        onProtectedAuthorizationChange={onAuth}
        onChange={() => {}}
      >
        {(choice) => <output data-testid="picker-choice">{choice ? JSON.stringify(choice) : ""}</output>}
      </TaskJudgmentPicker>,
    );

    fireEvent.click(screen.getByTestId("prot-mode-selected"));
    const assetBtn = await screen.findByTestId(`prot-asset-${ASSET_ID}@1.0.0`);
    expect(screen.getByTestId(`prot-asset-lock-${ASSET_ID}@1.0.0`).textContent).toContain("个人加密");

    // Clicking the asset does NOT silently decrypt
    fireEvent.click(assetBtn);
    expect(protectedApi.readProtectedTaskCatalog).not.toHaveBeenCalled();
    expect(screen.getByTestId("prot-protected-unlock-panel")).toBeTruthy();

    // Explicit catalog unlock
    fireEvent.click(screen.getByTestId("prot-protected-unlock-device"));
    const checkbox = await screen.findByTestId("prot-judgment-rule-alpha");
    fireEvent.click(checkbox);

    // Still fail-closed until modal confirmation completes
    expect(screen.getByTestId("picker-choice").textContent).toBe("");

    fireEvent.click(screen.getByTestId("prot-protected-authorize"));
    fireEvent.click(screen.getByTestId("protected-auth-disclosure-checkbox"));
    fireEvent.click(screen.getByTestId("protected-auth-confirm"));

    await waitFor(() => {
      expect(screen.getByTestId("prot-protected-authorized-banner").textContent).toContain("openai / gpt-4o");
    });
    expect(JSON.parse(screen.getByTestId("picker-choice").textContent || "")).toEqual({
      asset_id: ASSET_ID,
      asset_version: "1.0.0",
      judgment_ids: ["rule-alpha"],
    });
    expect(onAuth).toHaveBeenLastCalledWith(expect.objectContaining({
      authorized: true,
      disclosure_acknowledged: true,
      target_provider: "openai",
      target_model: "gpt-4o",
    }));

    // Switching target model MUST immediately invalidate the single-task authorization
    rerender(
      <TaskJudgmentPicker
        maxJudgmentIds={4}
        testPrefix="prot"
        allowProtected
        targetProvider="anthropic"
        targetModel="claude-3-7-sonnet"
        onProtectedAuthorizationChange={onAuth}
        onChange={() => {}}
      >
        {(choice) => <output data-testid="picker-choice">{choice ? JSON.stringify(choice) : ""}</output>}
      </TaskJudgmentPicker>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("picker-choice").textContent).toBe("");
    });
    expect(onAuth).toHaveBeenLastCalledWith(null);
  });
});

describe("TaskDetailView, TaskJudgmentReadScope & WorkJudgmentControl protected receipt", () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    await i18n.changeLanguage("zh");
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  const protectedJudgment = {
    mode: "selected",
    legacy: false,
    explicit: true,
    protected: true,
    selection: { asset_id: ASSET_ID, asset_version: "1.0.0", judgment_ids: ["rule-alpha"] },
    asset: {
      asset_id: ASSET_ID,
      version: "1.0.0",
      title: "Personal judgment",
      state: "enabled",
      asset_sha256: SHA_A,
    },
    read: {
      channel: "protected",
      kind: "protected_read",
      status: "ready",
      snapshot_id: "section-snapshot:1",
      receipt: { receipt_id: "retained-receipt:1" },
      body_judgment_ids: ["rule-alpha"],
      asset_sha256: SHA_A,
    },
    hashes: {
      content_sha256: SHA_A,
      prepared_block_sha256: SHA_A,
      bytes: 952,
      format: "kdna-task-judgment-human/1",
    },
    protected_authorization: {
      authorization_receipt_id: "protected-auth:9999",
      authorized: true,
      disclosure_acknowledged: true,
      authorized_at: "2026-11-30T00:00:00Z",
      protected_asset_sha256: SHA_A,
      selected_judgment_ids: ["rule-alpha"],
      target_provider: "openai",
      target_model: "gpt-4o",
      unlock_method: "device_key",
      plaintext_persisted: false as const,
    },
    attempts: [],
  };

  it("renders the sanitized cryptographic receipt badge on TaskDetailView without passive catalog decryption", async () => {
    vi.mocked(api.getTaskDetail).mockResolvedValue({
      ok: true,
      task: {
        task_id: "t-prot-detail-1",
        text: "审校私人方案",
        state: "answered",
        source: "desktop",
        created_at: "2026-11-30T00:00:00Z",
        session_id: "__task__t-prot-detail-1",
        judgment: protectedJudgment,
      },
    } as unknown as TaskDetailResult);

    render(<TaskDetailView taskId="t-prot-detail-1" onBack={vi.fn()} onOpenBody={vi.fn()} />);

    const badge = await screen.findByTestId("task-detail-protected-badge");
    expect(badge.textContent).toContain("已按单次任务授权 · 零明文落盘");
    expect(screen.getByTestId("task-detail-protected-target").textContent).toBe("openai / gpt-4o");
    expect(screen.getByTestId("task-detail-protected-receipt-id").textContent).toBe("protected-auth:9999");
    expect(screen.getByTestId("task-detail-protected-plaintext").textContent).toContain("零明文落盘");
    expect(screen.getByTestId("task-judgment-protected-scope-note")).toBeTruthy();
    expect(api.libraryNativeRead).not.toHaveBeenCalled();
  });

  it("skips passive native catalog lookup in TaskJudgmentReadScope for protected receipts", () => {
    render(<TaskJudgmentReadScope judgment={protectedJudgment} />);
    expect(api.libraryNativeRead).not.toHaveBeenCalled();
    expect(screen.getByTestId("task-judgment-protected-scope-note").textContent).toContain("不落盘任何解密明文");
  });

  it("shows the single-task authorized receipt pill in WorkJudgmentControl", () => {
    render(
      <WorkJudgmentControl
        editable={false}
        receipt={protectedJudgment}
        onDraft={vi.fn()}
      />,
    );
    expect(screen.getByTestId("work-judgment-protected-badge").textContent).toContain("已按单次任务授权 · 零明文落盘");
  });

  it("wipes in-memory credentials and revokes protected draft when targetModel changes after dialog close or receipt arrives (P1-2)", () => {
    const onDraft = vi.fn();
    const protectedAsset = makeProtectedAsset();
    const initialDraft = {
      choice: {
        asset_id: ASSET_ID,
        asset_version: "1.0.0",
        judgment_ids: ["rule-alpha"],
      },
      asset: protectedAsset,
      protectedAuthorization: {
        authorized: true as const,
        disclosure_acknowledged: true as const,
        asset_id: ASSET_ID,
        asset_version: "1.0.0",
        asset_sha256: SHA_A,
        selected_judgment_ids: ["rule-alpha"],
        target_provider: "openai",
        target_model: "gpt-4o",
        unlock_method: "recovery_code" as const,
        recovery_code: "SECRET-RC-MEMORY-ONLY",
      },
    };

    const { rerender } = render(
      <WorkJudgmentControl
        editable
        draft={initialDraft}
        targetProvider="openai"
        targetModel="gpt-4o"
        onDraft={onDraft}
      />,
    );
    expect(screen.getByTestId("work-judgment-protected-badge")).toBeTruthy();

    // Switching model in Composer AFTER closing picker must immediately revoke badge & wipe credentials.
    rerender(
      <WorkJudgmentControl
        editable
        draft={initialDraft}
        targetProvider="anthropic"
        targetModel="claude-sonnet-4"
        onDraft={onDraft}
      />,
    );
    expect(screen.queryByTestId("work-judgment-protected-badge")).toBeNull();
    expect(onDraft).toHaveBeenCalledWith(undefined);

    // When a turn starts and receipt arrives, any remaining protectedAuthorization on draft is scrubbed.
    onDraft.mockClear();
    const { rerender: rerender2 } = render(
      <WorkJudgmentControl
        editable
        draft={initialDraft}
        targetProvider="openai"
        targetModel="gpt-4o"
        onDraft={onDraft}
      />,
    );
    rerender2(
      <WorkJudgmentControl
        editable={false}
        draft={initialDraft}
        receipt={protectedJudgment}
        targetProvider="openai"
        targetModel="gpt-4o"
        onDraft={onDraft}
      />,
    );
    expect(onDraft).toHaveBeenCalledWith(
      expect.not.objectContaining({ protectedAuthorization: expect.anything() }),
    );
  });

  it("uses authoritative server /preview target & device_key_available and intercepts /verify failures inside modal (P1-4)", async () => {
    const protectedAsset = makeProtectedAsset();
    vi.mocked(api.libraryAssets).mockResolvedValue({ ok: true, assets: [] });
    vi.mocked(protectedApi.listProtectedPersonalAssets).mockResolvedValue({
      ok: true,
      assets: [protectedAsset],
    });
    vi.mocked(protectedApi.readProtectedTaskCatalog).mockResolvedValue({
      ok: true,
      protected: true,
      catalog: [{ judgment_id: "rule-alpha", focus: "先验边界再执行" }],
    });
    const onPreview = vi.fn().mockResolvedValue({
      ok: true,
      target_provider: "anthropic",
      target_model: "claude-sonnet-4",
      unlock: {
        device_key_available: false,
        has_recovery: true,
        recovery_slot_index: 1,
        slots: [],
      },
    });
    const onVerify = vi
      .fn()
      .mockResolvedValueOnce({
        ok: false,
        code: "KDNA_PROTECTION_AUTHENTICATION_FAILED",
        error: "wrong code",
      })
      .mockResolvedValueOnce({ ok: true, verified: true });

    const onAuth = vi.fn();
    render(
      <TaskJudgmentPicker
        maxJudgmentIds={4}
        testPrefix="p14"
        allowProtected
        targetModel="claude-sonnet-4"
        onPreviewProtectedAuthorization={onPreview}
        onVerifyProtectedAuthorization={onVerify}
        onProtectedAuthorizationChange={onAuth}
        onChange={() => {}}
      >
        {(choice) => <output data-testid="p14-choice">{choice ? JSON.stringify(choice) : ""}</output>}
      </TaskJudgmentPicker>,
    );

    fireEvent.click(screen.getByTestId("p14-mode-selected"));
    fireEvent.click(await screen.findByTestId(`p14-asset-${ASSET_ID}@1.0.0`));
    fireEvent.click(await screen.findByTestId("p14-protected-unlock-device"));
    fireEvent.click(await screen.findByTestId("p14-judgment-rule-alpha"));
    fireEvent.click(await screen.findByTestId("p14-protected-authorize"));

    // Preview overrides bare-model guess ("openai") with authoritative server target ("anthropic / claude-sonnet-4").
    await waitFor(() => {
      expect(onPreview).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId("protected-auth-target-badge").textContent).toBe(
        "anthropic / claude-sonnet-4",
      );
    });

    // Server reported device_key_available=false -> recovery_code input is required.
    fireEvent.click(screen.getByTestId("protected-auth-disclosure-checkbox"));
    fireEvent.change(screen.getByTestId("protected-auth-secret-input"), {
      target: { value: "WRONG-CODE" },
    });
    fireEvent.click(screen.getByTestId("protected-auth-confirm"));

    // First verify fails -> intercepted right inside modal, modal stays open and error is displayed.
    await waitFor(() => {
      expect(onVerify).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId("protected-auth-error").textContent).toContain("恢复码或口令不正确");
    });
    expect(onAuth).not.toHaveBeenCalledWith(expect.objectContaining({ authorized: true }));

    // Corrected code passes verify -> modal closes and authorization matches authoritative target.
    fireEvent.change(screen.getByTestId("protected-auth-secret-input"), {
      target: { value: "RIGHT-CODE-1234" },
    });
    fireEvent.click(screen.getByTestId("protected-auth-confirm"));

    await waitFor(() => {
      expect(onVerify).toHaveBeenCalledTimes(2);
      expect(screen.getByTestId("p14-protected-authorized-banner").textContent).toContain(
        "anthropic / claude-sonnet-4",
      );
    });
  });

  it("forwards scope='session_turn' and Composer-selected model to /preview and /verify in WorkJudgmentControl", async () => {
    const protectedAsset = makeProtectedAsset();
    vi.mocked(api.getTasks).mockResolvedValue({ ok: true, tasks: [], max_judgment_ids: 4 } as never);
    vi.mocked(api.libraryAssets).mockResolvedValue({ ok: true, assets: [] });
    vi.mocked(protectedApi.listProtectedPersonalAssets).mockResolvedValue({
      ok: true,
      assets: [protectedAsset],
    });
    vi.mocked(protectedApi.readProtectedTaskCatalog).mockResolvedValue({
      ok: true,
      protected: true,
      catalog: [{ judgment_id: "rule-alpha", focus: "先验边界再执行" }],
    });
    const calls: Array<{ url: string; body: Record<string, unknown> }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {};
        calls.push({ url, body });
        if (url.endsWith("/v1/tasks/protected-authorization/preview")) {
          return {
            ok: true,
            json: async () => ({
              ok: true,
              scope: "session_turn",
              target_provider: "anthropic",
              target_model: "claude-sonnet-4-20250514",
              unlock: {
                device_key_available: true,
                has_recovery: true,
                recovery_slot_index: 1,
                slots: [],
              },
            }),
          } as Response;
        }
        return {
          ok: true,
          json: async () => ({ ok: true, verified: true, scope: "session_turn" }),
        } as Response;
      }),
    );

    const onDraft = vi.fn();
    try {
      render(
        <WorkJudgmentControl
          editable
          allowProtected
          targetModel="anthropic:claude-sonnet-4-20250514"
          onDraft={onDraft}
        />,
      );

      fireEvent.click(screen.getByTestId("work-judgment-choose"));
      fireEvent.click(await screen.findByTestId("work-select-mode-selected"));
      fireEvent.click(await screen.findByTestId(`work-select-asset-${ASSET_ID}@1.0.0`));
      fireEvent.click(await screen.findByTestId("work-select-protected-unlock-device"));
      fireEvent.click(await screen.findByTestId("work-select-judgment-rule-alpha"));
      fireEvent.click(await screen.findByTestId("work-select-protected-authorize"));

      await waitFor(() => {
        expect(calls.some((c) => c.url.endsWith("/v1/tasks/protected-authorization/preview"))).toBe(true);
      });
      const previewCall = calls.find((c) => c.url.endsWith("/v1/tasks/protected-authorization/preview"));
      expect(previewCall?.body).toMatchObject({
        scope: "session_turn",
        target_provider: "anthropic",
        target_model: "claude-sonnet-4-20250514",
      });

      fireEvent.click(screen.getByTestId("protected-auth-disclosure-checkbox"));
      fireEvent.click(screen.getByTestId("protected-auth-confirm"));

      await waitFor(() => {
        expect(calls.some((c) => c.url.endsWith("/v1/tasks/protected-authorization/verify"))).toBe(true);
      });
      const verifyCall = calls.find((c) => c.url.endsWith("/v1/tasks/protected-authorization/verify"));
      expect(verifyCall?.body).toMatchObject({
        scope: "session_turn",
        target_provider: "anthropic",
        target_model: "claude-sonnet-4-20250514",
      });
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("traps Tab and Shift+Tab focus strictly inside the nested ProtectedTaskAuthModal (P2-1)", () => {
    const asset = makeProtectedAsset();
    render(
      <div>
        <button type="button" data-testid="outer-parent-btn">Outer Parent</button>
        <ProtectedTaskAuthModal
          open
          asset={asset}
          selectedJudgments={[{ judgment_id: "rule-alpha", focus: "先验边界再执行" }]}
          targetProvider="openai"
          targetModel="gpt-5"
          deviceKeyAvailable
          hasRecovery
          recoverySlotIndex={1}
          onConfirm={vi.fn()}
          onCancel={vi.fn()}
        />
      </div>,
    );

    const dialog = screen.getByTestId("protected-auth-modal");
    const focusables = Array.from(
      dialog.querySelectorAll<HTMLElement>(
        'button, a[href], input, textarea, select, [tabindex]:not([tabindex="-1"])',
      ),
    ).filter((el) => el.tabIndex >= 0 && !el.hidden && !el.hasAttribute("disabled"));
    expect(focusables.length).toBeGreaterThanOrEqual(2);

    const first = focusables[0];
    const last = focusables[focusables.length - 1];

    // Tab from the last focusable wraps to the first inside the modal (never leaks to outer-parent-btn).
    last.focus();
    expect(document.activeElement).toBe(last);
    fireEvent.keyDown(window, { key: "Tab" });
    expect(document.activeElement).toBe(first);
    expect(dialog.contains(document.activeElement)).toBe(true);

    // Shift+Tab from the first wraps to the last inside the modal.
    first.focus();
    fireEvent.keyDown(window, { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(last);
    expect(dialog.contains(document.activeElement)).toBe(true);
  });
});
