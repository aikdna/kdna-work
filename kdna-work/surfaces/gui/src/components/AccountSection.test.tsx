// Settings ▸ Account — AIKDNA ID activation & native sign-in status:
//   · loading / service-not-live / signed-out / signed-in (or ACTIVATED_LOCAL)
//     are four DISTINCT honest states
//   · ACTIVATED_LOCAL and offline_permanent display calm "AIKDNA ID 已激活"
//     with region, masked email, and sign-out — NEVER a 7-day expiry scare banner
//   · sign-out revokes the wall session and announces WALL_CHANGED
//   · the red line is visible: core features never locked, at any tier
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

vi.mock("../api", () => ({
  wallStatus: vi.fn(),
  wallLogin: vi.fn(),
  wallCancel: vi.fn().mockResolvedValue({ ok: true }),
  wallRescue: vi.fn(),
  wallRescueAssets: vi.fn(),
  wallRescueExport: vi.fn(),
  wallRescueDelete: vi.fn(),
  wallLogout: vi.fn(),
  wallOpenBrowser: vi.fn().mockResolvedValue({ ok: true, browser_opened: true }),
  announceWallChanged: vi.fn(),
  WALL_CHANGED: "coworker:wall-changed",
}));

vi.mock("../api/wallAuth", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/wallAuth")>();
  return {
    ...actual,
    resolveAuthRegion: vi.fn().mockResolvedValue({
      region: "overseas",
      source: "fallback",
      country: null,
    }),
  };
});

import { AccountSection } from "./AccountSection";
import { announceWallChanged, WALL_CHANGED, wallLogin, wallLogout, wallStatus } from "../api";
import i18n, { initI18n } from "../i18n";

initI18n(); // zh default — the product's primary voice

beforeEach(async () => {
  await i18n.changeLanguage("zh");
  vi.clearAllMocks();
});
afterEach(cleanup);

describe("loading state", () => {
  it("shows an honest loading card before status resolves", () => {
    (wallStatus as any).mockReturnValue(new Promise(() => {})); // never settles
    render(<AccountSection />);
    expect(screen.getByTestId("account-loading")).toBeTruthy();
  });
});

describe("failed status reads remain distinct from a disabled wall", () => {
  it.each(["null", "rejected", "vault"])(
    "offers retry for a %s read without claiming the service is disabled",
    async (failure) => {
      if (failure === "rejected") vi.mocked(wallStatus).mockRejectedValueOnce(new Error("offline"));
      else
        vi.mocked(wallStatus).mockResolvedValueOnce(
          failure === "vault"
            ? ({ enabled: true, signed_in: false, vault_unavailable: true } as any)
            : null,
        );
      vi.mocked(wallStatus).mockResolvedValue({ enabled: true, signed_in: false } as any);
      render(<AccountSection />);
      await screen.findByTestId("account-read-error");
      expect(screen.queryByTestId("account-service-down")).toBeNull();
      expect(screen.queryByTestId("account-wall")).toBeNull();
      expect(screen.queryByTestId("account-signin")).toBeNull();
      fireEvent.click(screen.getByTestId("account-read-error-retry"));
      await screen.findByTestId("account-signin");
      expect(screen.queryByTestId("account-read-error")).toBeNull();
    },
  );

  it("renders no sign-in form when the wall is disabled", async () => {
    (wallStatus as any).mockResolvedValue({ enabled: false, signed_in: false });
    render(<AccountSection />);
    const down = await screen.findByTestId("account-service-down");
    expect(down.textContent).toContain("当前环境未启用账号登录");
    expect(screen.queryByTestId("account-signin")).toBeNull();
  });
});

describe("signed-out wall (wall live)", () => {
  beforeEach(() => {
    (wallStatus as any).mockResolvedValue({
      enabled: true,
      signed_in: false,
      user_id: "",
      email: "",
      access_expires_at: 0,
      access_expired: false,
      offline: false,
    });
  });

  it("offers native in-app sign-in and explains which functionality is free", async () => {
    render(<AccountSection />);
    await screen.findByTestId("account-wall");
    expect(screen.getByTestId("account-signin")).toBeTruthy();
    expect(screen.getByTestId("auth-tab-signup")).toBeTruthy();
    expect(screen.getByTestId("auth-tab-login")).toBeTruthy();
    expect(screen.queryByText(/一次免费激活/)).toBeNull();
    expect(screen.getByTestId("account-core-note").textContent).toContain("免登录使用");
    expect(screen.getByTestId("account-core-note").textContent).toContain("不捆绑免费模型额度");
    expect(screen.getByTestId("account-core-note").textContent).not.toContain("无需订阅");
  });

  it("starts the browser PKCE fallback on click and maps a failed start to wall copy", async () => {
    (wallLogin as any).mockResolvedValue({ ok: false, error: "offline" });
    render(<AccountSection />);
    await screen.findByTestId("account-wall");
    fireEvent.click(screen.getByTestId("account-signin-browser"));
    await waitFor(() =>
      expect(screen.getByRole("alert").textContent).toContain("无法启动登录"),
    );
    expect(wallLogin).toHaveBeenCalledTimes(1);
  });
});

describe("signed-in and locally activated identity", () => {
  it.each([null, { ok: false }, { ok: true, vault_unavailable: true }])(
    "preserves the current account and drafts when sign-out fails (%j)",
    async (result) => {
      vi.mocked(wallStatus).mockResolvedValue({
        enabled: true,
        signed_in: true,
        email: "kept@synthetic.test",
      } as any);
      vi.mocked(wallLogout).mockResolvedValue(result as any);
      render(<AccountSection />);
      fireEvent.click(await screen.findByTestId("account-signout"));
      await waitFor(() => expect(wallLogout).toHaveBeenCalledOnce());
      expect(announceWallChanged).not.toHaveBeenCalled();
      expect(screen.getByText("kept@synthetic.test")).toBeTruthy();
      expect(screen.getByRole("alert").textContent).toContain("退出");
    },
  );

  it("retains known identity on a failed refresh without claiming its session is live, then retries", async () => {
    vi.mocked(wallStatus).mockResolvedValue({
      enabled: true,
      signed_in: true,
      email: "known@synthetic.test",
    } as any);
    render(<AccountSection />);
    await screen.findByTestId("account-signed-in-badge");
    vi.mocked(wallStatus).mockResolvedValueOnce(null);
    await act(async () => {
      window.dispatchEvent(new Event(WALL_CHANGED));
    });
    await screen.findByTestId("account-read-error");
    expect(screen.getByText("known@synthetic.test")).toBeTruthy();
    expect(screen.queryByTestId("account-signed-in-badge")).toBeNull();
    expect(screen.queryByTestId("account-service-down")).toBeNull();
    fireEvent.click(screen.getByTestId("account-read-error-retry"));
    await screen.findByTestId("account-signed-in-badge");
    expect(screen.queryByTestId("account-read-error")).toBeNull();
  });

  it("shows the session email, a live badge and the red line; sign-out revokes the wall", async () => {
    (wallStatus as any).mockResolvedValue({
      enabled: true,
      signed_in: true,
      user_id: "u1",
      email: "owner@kdnawork.test",
      access_expires_at: 0,
      access_expired: false,
      offline: false,
    });
    render(<AccountSection />);
    const identity = await screen.findByTestId("account-identity");
    expect(identity.textContent).toContain("owner@kdnawork.test");
    expect(screen.getByTestId("account-signed-in-badge").textContent).toContain("会话在线");
    expect(screen.queryByText(/最多可离线使用 7 天/)).toBeNull();
    expect(screen.getByTestId("account-core-note").textContent).toContain("免登录使用");
    expect(screen.getByTestId("account-core-note").textContent).toContain("不捆绑免费模型额度");
    expect(screen.getByTestId("account-core-note").textContent).not.toContain("无需订阅");

    (wallLogout as any).mockResolvedValue({ ok: true });
    fireEvent.click(screen.getByTestId("account-signout"));
    await waitFor(() => expect(wallLogout).toHaveBeenCalledTimes(1));
    expect(announceWallChanged).toHaveBeenCalledWith(true);
  });

  it("calmly displays AIKDNA ID activated, region, and masked email for ACTIVATED_LOCAL with offline_permanent", async () => {
    vi.mocked(wallStatus).mockResolvedValue({
      enabled: true,
      signed_in: true,
      identity_state: "ACTIVATED_LOCAL",
      offline_permanent: true,
      region: "domestic",
      user_id: "usr_cn_42",
      email: "z***g@example.cn",
      access_expires_at: 0,
      access_expired: false,
      offline: true,
    } as any);
    render(<AccountSection />);
    expect((await screen.findByTestId("account-signed-in-badge")).textContent).toBe("AIKDNA ID 已激活");
    expect(screen.getByTestId("account-region").textContent).toContain("中国大陆");
    expect(screen.getByTestId("account-email-display").textContent).toBe("z***g@example.cn");
    expect(screen.getByTestId("account-offline-note").textContent).toContain("离线永久使用");
    expect(screen.getByTestId("account-signout")).toBeTruthy();
    expect(screen.queryByText(i18n.t("account.sessionGrace"))).toBeNull();
    expect(screen.queryByText(i18n.t("account.sessionGraceNote"))).toBeNull();
  });

  it("never shows the retired 7-day offline grace countdown banner even for legacy GRACE status", async () => {
    vi.mocked(wallStatus).mockResolvedValue({
      enabled: true,
      signed_in: true,
      identity_state: "GRACE",
      offline: true,
      access_expires_at: 0,
      access_expired: true,
      user_id: "local-account",
      email: "a***b@example.com",
    });
    render(<AccountSection />);
    expect((await screen.findByTestId("account-signed-in-badge")).textContent).toBe("AIKDNA ID 已激活");
    expect(screen.queryByText(i18n.t("account.sessionGrace"))).toBeNull();
    expect(screen.queryByText(i18n.t("account.sessionGraceNote"))).toBeNull();
    expect(screen.queryByText(/7 天/)).toBeNull();
  });
});
