import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import i18n, { initI18n } from "../i18n";
import { announceDevicesChanged, WALL_CHANGED } from "../api";
import * as accountApi from "../api";
import {
  connectMobileRelay,
  requestLocalPairingCode,
  requestRelayPairingCode,
  type MobileDevicesSnapshot,
} from "../api/mobileDevices";
import { MobilePairingPanel, type MobilePairingApi } from "./MobilePairingPanel";
import { encodeQrSvg } from "./qrSvg";

initI18n();

// A single-pixel PNG is enough to test the accepted transport and display. It is not a scannable pairing code.
const pairingImage = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO9Z1uoAAAAASUVORK5CYII=";

function mockCurrentAccount(overrides: Partial<accountApi.WallStatus> = {}) {
  return vi.spyOn(accountApi, "wallStatus").mockResolvedValue({
    enabled: false, auth_available: true, cloud_signin_enabled: true, signed_in: true,
    user_id: "fixture-account", email: "p***@example.com", email_masked: "p***@example.com",
    access_expires_at: 0, access_expired: false, offline: false,
    ...overrides,
  });
}

function makeSnapshot(overrides: Partial<MobileDevicesSnapshot> = {}): MobileDevicesSnapshot {
  return {
    ok: true,
    devices: [
      {
        device_id: "dev-iphone-1",
        display_name: "测试 iPhone",
        platform: "ios",
        state: "active",
        created_at: "2026-11-30T10:00:00Z",
      },
    ],
    pending_pairings: [
      {
        pairing_id: "pair-req-9",
        state: "pending",
        device_name: "新手机 iPhone 16",
        platform: "ios",
        origin: "relay",
        submitted_at: "2026-11-30T10:05:00Z",
      },
    ],
    relay: {
      configured: true,
      relay_state: "connected",
      queued: 0,
    },
    edge: {
      edge_mode: "sealed",
      suite: "x25519-hkdf-sha256-chacha20poly1305",
      ring: {
        identity_fingerprint: "SHA256:9f86d081884c7d659a2feaa0",
      },
    },
    ...overrides,
  };
}

function makeMockApi(
  snapshot: MobileDevicesSnapshot = makeSnapshot(),
  overrides: Partial<MobilePairingApi> = {},
): MobilePairingApi {
  return {
    getSnapshot: vi.fn(async () => snapshot),
    requestRelayCode: vi.fn(async () => ({
      ok: true,
      pairing_id: "pair-relay-1",
      code: "482910",
      expires_in: 300,
      account_id: "pairing-test-account",
      relay_url: "https://relay.example.invalid",
      origin: "relay" as const,
    })),
    requestLocalCode: vi.fn(async () => ({
      ok: true,
      pairing_id: "pair-local-1",
      code: "739104",
      expires_in: 300,
      origin: "local" as const,
    })),
    connectRelay: vi.fn(async () => ({ ok: true, connected: true })),
    decidePairing: vi.fn(async (pairingId) => ({ ok: true, pairing_id: pairingId })),
    revokeDevice: vi.fn(async () => ({ ok: true })),
    ...overrides,
  };
}

describe("MobilePairingPanel", () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    await i18n.changeLanguage("zh");
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("enforces h2 (no h1), zero role=textbox inputs, never says 已连接, and shows stable fingerprint", async () => {
    const api = makeMockApi();
    const { container } = render(<MobilePairingPanel api={api} />);

    expect(await screen.findByTestId("desktop-identity-fingerprint")).toBeTruthy();
    expect(screen.getByTestId("desktop-identity-fingerprint").textContent).toBe(
      "SHA256:9f86d081884c7d659a2feaa0",
    );

    // SettingsView.structure.test.tsx: NEVER render h1
    expect(screen.queryByRole("heading", { level: 1 })).toBeNull();
    expect(screen.getByRole("heading", { level: 2 })).toBeTruthy();

    // PhoneConnections.test.tsx: NEVER render role="textbox" and NEVER claim "已连接"
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(container.textContent || "").not.toContain("已连接");
    expect(screen.getByText("已配对")).toBeTruthy();
  });

  it("hides scary plain-mode warning when relay is not configured, and shows it only when a configured relay runs in plain mode", async () => {
    const unwiredApi = makeMockApi(
      makeSnapshot({
        edge: { edge_mode: "plain" },
        relay: { configured: false, relay_state: "offline", queued: 0 },
      }),
    );

    render(<MobilePairingPanel api={unwiredApi} />);

    expect(await screen.findByTestId("desktop-fingerprint-pending")).toBeTruthy();
    expect(screen.queryByTestId("desktop-edge-plain-notice")).toBeNull();
    expect(screen.queryByTestId("desktop-identity-fingerprint")).toBeNull();

    cleanup();

    const wiredPlainApi = makeMockApi(
      makeSnapshot({
        edge: { edge_mode: "plain" },
        relay: { configured: true, relay_state: "offline", queued: 0 },
      }),
    );

    render(<MobilePairingPanel api={wiredPlainApi} />);

    expect(await screen.findByTestId("desktop-edge-plain-notice")).toBeTruthy();
    expect(screen.queryByTestId("desktop-identity-fingerprint")).toBeNull();
  });

  it("reframes panel as Companion Edge sealed/1 with zero Private Beta strings and hides sign-in card when cloud identity is disabled", async () => {
    const fetchSpy = vi.fn(async () => ({
      ok: true,
      status: 200,
      json: async () => ({
        enabled: false,
        auth_available: true,
        cloud_signin_enabled: false,
        signed_in: false,
        user_id: "",
        email: "",
        access_expires_at: 0,
        access_expired: false,
        offline: false,
      }),
    }) as Response);
    vi.stubGlobal("fetch", fetchSpy);
    try {
      const api = makeMockApi(
        makeSnapshot({
          relay: { configured: true, relay_state: "offline", queued: 0 },
        }),
      );
      const { container } = render(
        <MobilePairingPanel
          api={api}
          cloudIdentityEnabled={false}
          onOpenAccountSettings={vi.fn()}
        />,
      );
      expect(await screen.findByTestId("desktop-identity-fingerprint")).toBeTruthy();
      expect(screen.getByRole("heading", { level: 2 }).textContent).toBe(
        "伴侣设备配对与审批（Companion Edge · sealed/1）",
      );
      expect(screen.queryByTestId("mobile-relay-signin-card")).toBeNull();
      expect(screen.queryByText("登录 AIKDNA ID")).toBeNull();
      expect(container.textContent || "").not.toContain("内测");
      expect(container.textContent || "").not.toContain("aikdna iOS");
      expect(container.textContent || "").not.toContain("Private Beta");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("generates pairing code preferring relay and falling back to local code without textbox inputs", async () => {
    const api = makeMockApi(makeSnapshot(), {
      requestRelayCode: vi.fn(async () => ({
        ok: false,
        origin: "relay" as const,
        error_code: "unwired",
        error: "云中继未配置",
      })),
    });

    const { container } = render(<MobilePairingPanel api={api} />);
    await screen.findByTestId("mobile-generate-code-btn");

    fireEvent.click(screen.getByTestId("mobile-generate-code-btn"));

    const codeEl = await screen.findByTestId("mobile-pairing-code");
    expect(codeEl.tagName).toBe("CODE");
    expect(codeEl.textContent).toBe("739104");
    expect(api.requestRelayCode).toHaveBeenCalledTimes(1);
    expect(api.requestLocalCode).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("mobile-pairing-fallback-note")).toBeTruthy();
    expect(screen.queryByTestId("mobile-pairing-account-id")).toBeNull();
    expect(screen.queryByTestId("mobile-pairing-relay-url")).toBeNull();
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(container.textContent || "").not.toContain("已连接");
  });

  it("shows the relay address and account from the issued invitation", async () => {
    const api = makeMockApi();
    render(<MobilePairingPanel api={api} />);
    await screen.findByTestId("desktop-identity-fingerprint");
    fireEvent.click(screen.getByTestId("mobile-generate-code-btn"));

    expect((await screen.findByTestId("mobile-pairing-relay-url")).textContent)
      .toBe("https://relay.example.invalid");
    expect(screen.getByTestId("mobile-pairing-account-id").textContent)
      .toBe("pairing-test-account");
    expect(screen.getByTestId("mobile-pairing-id").textContent).toBe("pair-relay-1");
    expect(api.requestLocalCode).not.toHaveBeenCalled();
  });

  it("does not issue a local fallback for account-bound pairing", async () => {
    mockCurrentAccount();
    const api = makeMockApi(makeSnapshot(), {
      requestRelayCode: vi.fn(async () => ({
        ok: false, origin: "relay" as const, error_code: "pairing_account_verification_required",
      })),
    });
    render(<MobilePairingPanel api={api} cloudIdentityEnabled />);
    fireEvent.click(await screen.findByTestId("mobile-generate-code-btn"));
    await screen.findByText("暂时无法核验手机与电脑的 AIKDNA ID。请稍后再试。");
    expect(api.requestLocalCode).not.toHaveBeenCalled();
    expect(screen.queryByTestId("mobile-pairing-code")).toBeNull();
  });

  it.each([
    ["legacy code only", {}],
    ["an external image", { pairing_qr_image: "https://relay.example.invalid/pair.png" }],
    ["an unbound image", { pairing_id: undefined, pairing_qr_image: pairingImage }],
    ["an expired image", { expires_at: "2025-01-01T00:00:00Z", pairing_qr_image: pairingImage }],
  ])("keeps the current account and hides manual inputs with %s", async (_reason, payload) => {
    mockCurrentAccount();
    const api = makeMockApi(makeSnapshot({ requires_verified_account: true }), {
      requestRelayCode: vi.fn(async () => ({
        ok: true, origin: "relay" as const, code: "482910", pairing_id: "pair-relay-1",
        relay_url: "https://relay.example.invalid", expires_at: new Date(Date.now() + 30_000).toISOString(),
        ...payload,
      })),
    });
    render(<MobilePairingPanel api={api} />);
    fireEvent.click(await screen.findByRole("button", { name: "使用同一账号配对" }));
    expect((await screen.findByTestId("mobile-pairing-action-error")).textContent).toContain("暂时无法提供手机配对二维码");
    expect(screen.getByTestId("mobile-pairing-account").textContent).toContain("p***@example.com");
    expect(screen.queryByTestId("mobile-pairing-qr")).toBeNull();
    expect(screen.queryByTestId("mobile-pairing-code")).toBeNull();
    expect(screen.queryByTestId("desktop-identity-fingerprint")).toBeNull();
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(api.requestLocalCode).not.toHaveBeenCalled();
  });

  it("removes a relay-issued image after expiry or an account change", async () => {
    mockCurrentAccount();
    const deadline = Date.now() + 30_000;
    const api = makeMockApi(makeSnapshot({ requires_verified_account: true }), {
      requestRelayCode: vi.fn(async () => ({
        ok: true, origin: "relay" as const, pairing_id: "pair-relay-1",
        pairing_qr_image: pairingImage, expires_at: new Date(deadline).toISOString(),
      })),
    });
    render(<MobilePairingPanel api={api} />);
    fireEvent.click(await screen.findByRole("button", { name: "使用同一账号配对" }));
    expect((await screen.findByRole("img", { name: "手机配对二维码" })).getAttribute("src")).toBe(pairingImage);
    expect(screen.queryByTestId("mobile-pairing-code")).toBeNull();
    const clock = vi.spyOn(Date, "now").mockReturnValue(deadline + 1);
    expect(await screen.findByText("已过期，请重新生成", undefined, { timeout: 2_000 })).toBeTruthy();
    expect(screen.queryByTestId("mobile-pairing-qr")).toBeNull();
    clock.mockRestore();
    fireEvent.click(screen.getByRole("button", { name: "使用同一账号配对" }));
    await screen.findByRole("img", { name: "手机配对二维码" });
    fireEvent(window, new Event(WALL_CHANGED));
    expect(screen.queryByTestId("mobile-pairing-qr")).toBeNull();
  });

  it("shows only the current account’s devices and unpairs without signing the computer out", async () => {
    mockCurrentAccount({ offline: true });
    const one = { ...makeSnapshot().devices[0], account_id: "fixture-account" };
    const unrelated = { ...one, device_id: "not-our-phone", display_name: "其他账号设备", account_id: "other-account" };
    const snapshot = makeSnapshot({ requires_verified_account: true, devices: [one, unrelated] });
    const api = makeMockApi(snapshot, {
      getSnapshot: vi.fn().mockResolvedValueOnce(snapshot).mockResolvedValue({
        ...snapshot, devices: [{ ...one, state: "revoked" }, unrelated],
      }),
    });
    render(<MobilePairingPanel api={api} />);
    fireEvent.click(await screen.findByRole("button", { name: "解除配对" }));
    expect(screen.getByText(/Work 会保持登录，你可以继续使用本地文件和资产/)).toBeTruthy();
    expect(screen.queryByText("其他账号设备")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "确认解除配对" }));
    expect(await screen.findByText("这台电脑已解除与该手机的配对。")).toBeTruthy();
    expect(await screen.findByText("已解除配对")).toBeTruthy();
    expect(screen.getByTestId("mobile-pairing-account").textContent).toContain("p***@example.com");
    expect(api.revokeDevice).toHaveBeenCalledExactlyOnceWith(one.device_id);
  });

  it("keeps a successful QR-only relay response without a legacy six-digit code", async () => {
    const payload = { ok: true, pairing_id: "pair-relay-1", expires_at: "2030-01-01T00:00:00Z", pairing_qr_image: pairingImage };
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(payload))));
    try {
      const reply = await requestRelayPairingCode();
      expect(reply).toMatchObject({ ...payload, origin: "relay" });
      expect(reply.code).toBeUndefined();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("retries the verification message using the approved pairing", async () => {
    const api = makeMockApi(makeSnapshot(), {
      decidePairing: vi.fn<MobilePairingApi["decidePairing"]>()
        .mockResolvedValueOnce({ ok: true, identity_notice: "pending" })
        .mockResolvedValueOnce({ ok: true, identity_notice: "sent" }),
    });
    render(<MobilePairingPanel api={api} />);
    fireEvent.click(await screen.findByTestId("mobile-approve-pair-req-9"));
    const retry = await screen.findByRole("button", { name: "重发核对消息" });
    await waitFor(() => expect((retry as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(retry);

    expect((await screen.findByTestId("mobile-pairing-action-notice")).textContent)
      .toContain("请在手机上核对这台电脑的指纹");
    expect(api.decidePairing).toHaveBeenNthCalledWith(2, "pair-req-9", { approve: true });
    expect(screen.queryByRole("button", { name: "重发核对消息" })).toBeNull();
  });

  it("approves pending pairing, denies pending pairing, and revokes a paired device", async () => {
    const api = makeMockApi();
    const onChanged = vi.fn();
    render(<MobilePairingPanel api={api} onChanged={onChanged} />);

    // Approve pending pairing
    fireEvent.click(await screen.findByTestId("mobile-approve-pair-req-9"));
    await waitFor(() =>
      expect(api.decidePairing).toHaveBeenCalledWith("pair-req-9", { approve: true }),
    );
    expect(onChanged).toHaveBeenCalledTimes(1);

    // Revoke paired device with confirmation
    fireEvent.click(screen.getByTestId("mobile-revoke-dev-iphone-1"));
    fireEvent.click(screen.getByTestId("mobile-revoke-confirm-dev-iphone-1"));
    await waitFor(() => expect(api.revokeDevice).toHaveBeenCalledWith("dev-iphone-1"));
    expect(onChanged).toHaveBeenCalledTimes(2);
  });

  it("invalidates in-flight response on WALL_CHANGED so an old account cannot repopulate", async () => {
    let finishOld!: (val: MobileDevicesSnapshot) => void;
    const api = makeMockApi(makeSnapshot(), {
      getSnapshot: vi.fn(() => new Promise<MobileDevicesSnapshot>((r) => { finishOld = r; })),
    });

    render(<MobilePairingPanel api={api} />);
    fireEvent(window, new Event(WALL_CHANGED));

    await act(async () => {
      finishOld(
        makeSnapshot({
          devices: [
            {
              device_id: "old-dev",
              display_name: "旧账号手机",
              platform: "ios",
              state: "active",
            },
          ],
        }),
      );
    });

    expect(screen.queryByText("旧账号手机")).toBeNull();
    expect(screen.getByTestId("mobile-pairing-read-error")).toBeTruthy();
  });

  it("treats RelayHub.state() === 'live' as relay ready with zero h1, zero textbox, and zero 已连接", async () => {
    const api = makeMockApi(
      makeSnapshot({
        relay: {
          configured: true,
          relay_state: "live",
          queued: 0,
        },
      }),
    );

    const { container } = render(<MobilePairingPanel api={api} />);
    const relayRow = await screen.findByTestId("mobile-relay-status");
    expect(relayRow.textContent || "").toContain("中继就绪");
    expect(screen.queryByTestId("mobile-relay-connect-btn")).toBeNull();
    expect(screen.queryByRole("heading", { level: 1 })).toBeNull();
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(container.textContent || "").not.toContain("已连接");
  });

  it("shows human-readable trust error instead of HTTP 200 when connectMobileRelay fails trust anchor check", async () => {
    const fetchSpy = vi.fn(async () => ({
      ok: true,
      status: 200,
      text: async () =>
        JSON.stringify({
          ok: false,
          connected: true,
          trust: { ok: false },
        }),
    }) as Response);
    vi.stubGlobal("fetch", fetchSpy);
    try {
      const parsed = await connectMobileRelay();
      expect(parsed.ok).toBe(false);
      expect(parsed.code).toBe("relay_trust_failed");
      expect(parsed.error).toBeUndefined();

      const api = makeMockApi(
        makeSnapshot({
          relay: { configured: true, relay_state: "offline", queued: 0 },
        }),
        { connectRelay: vi.fn(async () => parsed) },
      );

      const { container } = render(<MobilePairingPanel api={api} />);
      fireEvent.click(await screen.findByTestId("mobile-relay-connect-btn"));
      const err = await screen.findByTestId("mobile-pairing-action-error");
      expect(err.textContent || "").toContain("信任锚点");
      expect(err.textContent || "").not.toContain("HTTP 200");
      expect(container.textContent || "").not.toContain("已连接");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("refreshes snapshot live when DEVICES_CHANGED event is dispatched", async () => {
    const getSnapshot = vi
      .fn()
      .mockResolvedValueOnce(makeSnapshot({ pending_pairings: [] }))
      .mockResolvedValueOnce(makeSnapshot());
    const api = makeMockApi(makeSnapshot(), { getSnapshot });

    render(<MobilePairingPanel api={api} />);
    expect(await screen.findByTestId("mobile-pending-empty")).toBeTruthy();

    act(() => {
      announceDevicesChanged();
    });

    expect(await screen.findByTestId("mobile-pending-pair-req-9")).toBeTruthy();
    expect(getSnapshot).toHaveBeenCalledTimes(2);
  });

  it("never exposes failure error code as PairingCodeResponse.code on relay or local pairing errors", async () => {
    const fetchSpy = vi
      .fn()
      .mockResolvedValueOnce({
        ok: false,
        status: 503,
        text: async () =>
          JSON.stringify({
            ok: false,
            code: "unwired",
            error: "云中继未配置",
          }),
      } as Response)
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        text: async () =>
          JSON.stringify({
            ok: false,
            code: "unreachable",
            error: "中继服务不可达",
          }),
      } as Response)
      .mockResolvedValueOnce({
        ok: false,
        status: 500,
        text: async () =>
          JSON.stringify({
            ok: false,
            code: "local_unavailable",
            error: "本机配对暂不可用",
          }),
      } as Response)
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        text: async () =>
          JSON.stringify({
            ok: true,
            pairing_id: "pair-ok-1",
            code: "482910",
            expires_in: 300,
          }),
      } as Response);
    vi.stubGlobal("fetch", fetchSpy);
    try {
      const unwiredRes = await requestRelayPairingCode();
      expect(unwiredRes.ok).toBe(false);
      expect(unwiredRes.code).toBeUndefined();
      expect(unwiredRes.error_code).toBe("unwired");
      expect(unwiredRes.error).toBe("云中继未配置");

      const unreachableRes = await requestRelayPairingCode();
      expect(unreachableRes.ok).toBe(false);
      expect(unreachableRes.code).toBeUndefined();
      expect(unreachableRes.error_code).toBe("unreachable");

      const localErrRes = await requestLocalPairingCode();
      expect(localErrRes.ok).toBe(false);
      expect(localErrRes.code).toBeUndefined();
      expect(localErrRes.error_code).toBe("local_unavailable");

      const okRes = await requestRelayPairingCode();
      expect(okRes.ok).toBe(true);
      expect(okRes.code).toBe("482910");
      expect(okRes.error_code).toBeUndefined();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("renders local SVG QR and kdna-pair://invite URI when Path A LAN pairing_uri is returned", async () => {
    const inviteUri = "kdna-pair://invite?p=eyJhY2NvdW50X2lkIjoibG9jYWwiLCJjb2RlIjoiNzM5MTA0IiwiZGVza3RvcF90bHNfc3BraV9zaGEyNTYiOiJBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBIiwiZGVza3RvcF91cmwiOiJodHRwczovLzE5Mi4xNjguMS4xMDo4Nzg5IiwicGFpcmluZ19pZCI6InBhaXItbG9jYWwtMSJ9";
    const desktopUrl = "https://192.168.1.10:8789";
    const spkiPin = "A".repeat(43);

    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
      ok: true,
      pairing_id: "0123456789abcdef0123456789abcdef",
      code: "739104",
      expires_in: 300,
      pairing_uri: inviteUri,
      desktop_url: desktopUrl,
      desktop_tls_spki_sha256: spkiPin,
    }))));
    let normalized;
    try {
      normalized = await requestLocalPairingCode();
      expect(normalized.pairing_uri).toBe(inviteUri);
      expect(normalized.desktop_url).toBe(desktopUrl);
      expect(normalized.desktop_tls_spki_sha256).toBe(spkiPin);
    } finally {
      vi.unstubAllGlobals();
    }

    const api = makeMockApi(makeSnapshot(), {
      requestRelayCode: vi.fn(async () => ({
        ok: false,
        origin: "relay" as const,
        error_code: "unwired",
      })),
      requestLocalCode: vi.fn(async () => normalized!),
    });

    const { container } = render(<MobilePairingPanel api={api} />);
    fireEvent.click(await screen.findByTestId("mobile-generate-code-btn"));

    const qrBox = await screen.findByTestId("mobile-pairing-bundle-qr");
    expect(qrBox).toBeTruthy();
    const svg = screen.getByTestId("mobile-pairing-local-qr");
    expect(svg.tagName.toLowerCase()).toBe("svg");
    expect(svg.querySelector("path")?.getAttribute("d")).toBeTruthy();
    expect(screen.getByTestId("mobile-pairing-uri").textContent).toBe(inviteUri);
    expect(screen.getByTestId("mobile-pairing-desktop-url").textContent).toBe(desktopUrl);
    expect(screen.queryByRole("heading", { level: 1 })).toBeNull();
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(container.textContent || "").not.toContain("已连接");
  });

  it("draws row-6 and col-6 ISO/IEC 18004 alignment patterns for Version 7, 10, and 15 pairing URIs", () => {
    const parseDarkModules = (qr: NonNullable<ReturnType<typeof encodeQrSvg>>) => {
      const dark = new Set<string>();
      const re = /M(\d+),(\d+)h1v1h-1z/g;
      let match: RegExpExecArray | null;
      while ((match = re.exec(qr.path)) !== null) {
        const c = Number(match[1]) - qr.quietZone;
        const r = Number(match[2]) - qr.quietZone;
        dark.add(`${r},${c}`);
      }
      return dark;
    };

    const expectAlignment5x5 = (dark: Set<string>, centerR: number, centerC: number) => {
      for (let dr = -2; dr <= 2; dr += 1) {
        for (let dc = -2; dc <= 2; dc += 1) {
          const expectedDark = Math.max(Math.abs(dr), Math.abs(dc)) !== 1;
          expect(
            dark.has(`${centerR + dr},${centerC + dc}`),
            `alignment (${centerR},${centerC}) offset (${dr},${dc})`,
          ).toBe(expectedDark);
        }
      }
    };

    const cases: Array<{ label: string; text: string; expectedVersion: number; rowCol6Centers: number[] }> = [
      {
        label: "v7 boundary (150B)",
        text: "kdna-pair://invite?p=" + "B".repeat(129),
        expectedVersion: 7,
        rowCol6Centers: [22],
      },
      {
        label: "v10 realistic Contract B URI (261B)",
        text: "kdna-pair://invite?p=eyJhY2NvdW50X2lkIjoibG9jYWwiLCJjb2RlIjoiNzM5MTA0IiwiZGVza3RvcF90bHNfc3BraV9zaGEyNTYiOiJBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBIiwiZGVza3RvcF91cmwiOiJodHRwczovLzE5Mi4xNjguMS4xMDo4Nzg5IiwicGFpcmluZ19pZCI6InBhaXItbG9jYWwtMSJ9",
        expectedVersion: 10,
        rowCol6Centers: [28],
      },
      {
        label: "v15 full Contract B URI (504B)",
        text: "kdna-pair://invite?p=" + "A".repeat(483),
        expectedVersion: 15,
        rowCol6Centers: [26, 48],
      },
    ];

    for (const tc of cases) {
      const qr = encodeQrSvg(tc.text);
      expect(qr, tc.label).not.toBeNull();
      const version = (qr!.size - 17) / 4;
      expect(version, tc.label).toBe(tc.expectedVersion);
      const dark = parseDarkModules(qr!);

      // Verify every non-finder alignment pattern sitting on row 6 or col 6 is drawn intact
      for (const pos of tc.rowCol6Centers) {
        expectAlignment5x5(dark, 6, pos);
        expectAlignment5x5(dark, pos, 6);
      }

      // Verify the three corner finder centers stay intact (finder overlap skipped)
      expect(dark.has("3,3")).toBe(true);
      expect(dark.has(`3,${qr!.size - 4}`)).toBe(true);
      expect(dark.has(`${qr!.size - 4},3`)).toBe(true);
      // Finder separator cells remain light
      expect(dark.has("7,7")).toBe(false);
    }
  });
});
