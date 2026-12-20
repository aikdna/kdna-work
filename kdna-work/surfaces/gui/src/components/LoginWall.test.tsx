// Login-wall & browser-PKCE fallback recovery:
//   · Rescue Mode (view/export/delete local .kdna assets without signing in)
//   · Reader welcome, on-demand account dialog and bilingual switching
//   · Cold/refocus/online session recovery & WALL_CHANGED invalidation
//   · Browser PKCE fallback stall recovery (60s hint, re-arm, cancel, 20s start timeout)
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";

vi.mock("../api", () => ({
  WALL_CHANGED: "coworker:wall-changed",
  wallLogin: vi.fn(),
  wallCancel: vi.fn().mockResolvedValue({ ok: true }),
  wallRescue: vi.fn(),
  wallRescueAssets: vi.fn(),
  wallRescueExport: vi.fn(),
  wallRescueDelete: vi.fn(),
  wallRefresh: vi.fn(),
  wallStatus: vi.fn(),
  wallOpenBrowser: vi.fn().mockResolvedValue({ ok: true, browser_opened: true }),
}));

vi.mock("../api/wallAuth", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/wallAuth")>();
  return {
    ...actual,
    resolveAuthRegion: vi.fn(),
    wallPasswordLogin: vi.fn(),
  };
});

import { LoginWall } from "./LoginWall";
import {
  WALL_CHANGED,
  wallCancel,
  wallLogin,
  wallRefresh,
  wallStatus,
  wallRescue,
  wallRescueAssets,
  wallRescueDelete,
  wallRescueExport,
} from "../api";
import { resolveAuthRegion, wallPasswordLogin } from "../api/wallAuth";
import i18n, { initI18n } from "../i18n";

initI18n(); // zh default — the product's primary voice

const SIGNED_OUT = { enabled: true, signed_in: false, access_expired: false };
const VERIFIED = { ...SIGNED_OUT, signed_in: true, identity_state: "VERIFIED_ONLINE" };
const ACTIVATED = {
  ...SIGNED_OUT,
  signed_in: true,
  identity_state: "ACTIVATED_LOCAL" as const,
  offline_permanent: true,
  region: "overseas" as const,
  user_id: "usr-local-1",
  email: "u***@example.com",
  access_expires_at: 0,
  offline: false,
};

function pausePaint() {
  window.matchMedia = vi.fn().mockReturnValue({ matches: false });
  const frame = vi.fn(() => 1);
  vi.stubGlobal("requestAnimationFrame", frame);
  vi.stubGlobal("cancelAnimationFrame", vi.fn());
  return frame;
}

function openAccountHelp() {
  if (!screen.queryByTestId("work-auth-dialog")) fireEvent.click(screen.getByTestId("auth-entry-login"));
  const help = screen.getByTestId("auth-account-help") as HTMLDetailsElement;
  if (!help.open) fireEvent.click(within(help).getByText("账号帮助"));
}

function startBrowserSignIn() {
  openAccountHelp();
  fireEvent.click(screen.getByTestId("wall-signin-browser"));
}

beforeEach(async () => {
  await i18n.changeLanguage("zh");
  vi.clearAllMocks();
  localStorage.removeItem("kdna-account-region");
  vi.useFakeTimers();
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: true,
    media: query,
    onchange: null,
    addEventListener() {},
    removeEventListener() {},
    addListener() {},
    removeListener() {},
    dispatchEvent: () => false,
  }));
  (wallStatus as any).mockResolvedValue(SIGNED_OUT);
  (wallRefresh as any).mockResolvedValue({ signed_in: false });
  (wallLogin as any).mockResolvedValue({ ok: true });
  vi.mocked(resolveAuthRegion).mockResolvedValue({
    region: "overseas",
    source: "fallback",
    country: null,
  });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("local library recovery", () => {
  it("shows loading, then a retryable failure without claiming the unread library is empty", async () => {
    vi.mocked(wallRescue).mockResolvedValueOnce(null).mockResolvedValue({
      ...SIGNED_OUT, user_id: "", email: "", access_expires_at: 0, offline: true, identity_state: "RESCUE",
    });
    let settle: (value: any) => void = () => {};
    (wallRescueAssets as any).mockImplementationOnce(
      () => new Promise((resolve) => { settle = resolve; }),
    );
    const onRescueEntered = vi.fn();
    render(<LoginWall onEntered={() => {}} onRescueEntered={onRescueEntered} />);
    fireEvent.click(screen.getByRole("button", { name: "查看或导出本地资产" }));
    await vi.advanceTimersByTimeAsync(1);
    expect(onRescueEntered).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "查看或导出本地资产" }));
    await vi.advanceTimersByTimeAsync(1);
    expect(onRescueEntered).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("status").textContent).toContain("正在读取");
    expect(screen.queryByText("本地资料库中暂无资产。")).toBeNull();
    settle(null);
    await vi.advanceTimersByTimeAsync(1);
    expect(screen.queryByText("本地资料库中暂无资产。")).toBeNull();
    expect(screen.getByRole("alert").textContent).toContain("未能读取");
    (wallRescueAssets as any).mockResolvedValue({ ok: true, assets: [] });
    fireEvent.click(screen.getByRole("button", { name: "重新读取资料库" }));
    await vi.advanceTimersByTimeAsync(1);
    expect(screen.getByText("本地资料库中暂无资产。")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("keeps previously read assets when a post-delete refresh fails", async () => {
    (wallRescue as any).mockResolvedValue({ ok: true });
    (wallRescueAssets as any)
      .mockResolvedValueOnce({
        ok: true,
        assets: [
          { asset_id: "removed", title: "Remove me", version: "1" },
          { asset_id: "kept", title: "Keep me", version: "1" },
        ],
      })
      .mockResolvedValue(null);
    (wallRescueDelete as any).mockResolvedValue({ ok: true });
    render(<LoginWall onEntered={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "查看或导出本地资产" }));
    await vi.advanceTimersByTimeAsync(1);
    fireEvent.click(screen.getAllByRole("button", { name: "删除" })[0]);
    fireEvent.click(screen.getByRole("button", { name: "确认删除" }));
    await vi.advanceTimersByTimeAsync(1);
    expect(screen.getByText("Keep me")).toBeTruthy();
    expect(screen.queryByText("Remove me")).toBeNull();
    expect(screen.getByRole("button", { name: "重新读取资料库" })).toBeTruthy();
  });

  it("confirms and removes only the selected version of a same-title asset", async () => {
    const older = { asset_id: "asset:test", title: "版本测试", version: "1.0.0" };
    const newer = { ...older, version: "1.0.1" };
    vi.mocked(wallRescue).mockResolvedValue({
      ...SIGNED_OUT,
      identity_state: "RESCUE",
      user_id: "",
      email: "",
      access_expires_at: 0,
      offline: true,
    });
    vi.mocked(wallRescueAssets).mockResolvedValueOnce({ ok: true, assets: [older, newer] }).mockResolvedValue(null);
    vi.mocked(wallRescueDelete).mockResolvedValue({ ok: true });
    render(<LoginWall onEntered={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "查看或导出本地资产" }));
    await vi.advanceTimersByTimeAsync(1);
    const [oldRow, newRow] = screen.getAllByRole("article");
    fireEvent.click(within(newRow).getByRole("button", { name: "删除" }));
    expect(within(oldRow).queryByRole("alert")).toBeNull();
    expect(within(newRow).getByRole("alert").textContent).toContain("1.0.1");
    fireEvent.click(within(newRow).getByRole("button", { name: "确认删除" }));
    await vi.advanceTimersByTimeAsync(1);
    expect(wallRescueDelete).toHaveBeenCalledWith("asset:test", "1.0.1");
    expect(screen.getByText("1.0.0")).toBeTruthy();
    expect(screen.queryByText("1.0.1")).toBeNull();
  });

  it("reports a download request on the exact version and lets the failed row retry", async () => {
    const older = { asset_id: "asset:notice", title: "读书会改期通知", version: "1.0.0" };
    const newer = { ...older, version: "1.0.1" };
    vi.mocked(wallRescue).mockResolvedValue({
      ...SIGNED_OUT,
      identity_state: "RESCUE",
      user_id: "",
      email: "",
      access_expires_at: 0,
      offline: true,
    });
    vi.mocked(wallRescueAssets).mockResolvedValue({ ok: true, assets: [older, newer] });
    vi.mocked(wallRescueExport)
      .mockResolvedValueOnce("读书会改期通知-1.0.0.kdna")
      .mockRejectedValueOnce(new Error("download failed"))
      .mockResolvedValueOnce("读书会改期通知-1.0.1.kdna");
    render(<LoginWall onEntered={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "查看或导出本地资产" }));
    await vi.advanceTimersByTimeAsync(1);
    const [oldRow, newRow] = screen.getAllByRole("article").map((row) => within(row));
    fireEvent.click(oldRow.getByRole("button", { name: "导出" }));
    expect(oldRow.getByRole("status").textContent).toContain("正在准备");
    await vi.advanceTimersByTimeAsync(1);
    expect(oldRow.getByRole("status").textContent).toBe("已发起下载 读书会改期通知-1.0.0.kdna。");
    fireEvent.click(newRow.getByRole("button", { name: "导出" }));
    await vi.advanceTimersByTimeAsync(1);
    expect(newRow.getByRole("alert").textContent).toContain("再次点击导出");
    fireEvent.click(newRow.getByRole("button", { name: "导出" }));
    await vi.advanceTimersByTimeAsync(1);
    expect(newRow.getByRole("status").textContent).toBe("已发起下载 读书会改期通知-1.0.1.kdna。");
    expect(newRow.queryByRole("alert")).toBeNull();
    expect(vi.mocked(wallRescueExport).mock.calls).toEqual([[older], [newer], [newer]]);
  });
});

describe("account handoff safety", () => {
  it("offers optional product update emails while keeping local use first", () => {
    render(<LoginWall onEntered={() => {}} onSkipLocal={() => {}} />);
    const local = screen.getByTestId("auth-entry-skip-local");
    const signup = screen.getByTestId("auth-entry-signup");
    const login = screen.getByTestId("auth-entry-login");

    expect(within(local.parentElement!).getAllByRole("button")).toEqual([local, signup, login]);
    expect(signup.classList.contains("is-primary")).toBe(true);
    expect(screen.getByTestId("welcome-account-note").textContent).toContain("下载软件更新也无需登录");
    expect(screen.getByTestId("welcome-registration-note").textContent).toContain("可选接收产品更新邮件");

    fireEvent.click(signup);
    const dialog = screen.getByRole("dialog", { name: "免费注册" });
    expect(within(dialog).getByText("AIKDNA ID")).toBeTruthy();
    expect(within(dialog).getByRole("checkbox", { name: /接收产品更新邮件/ })).toHaveProperty("checked", false);
  });

  it("presents a clean local-first welcome without dormant cloud-gated chrome when cloudSignInEnabled is false", async () => {
    await i18n.changeLanguage("en");
    render(<LoginWall onEntered={() => {}} onSkipLocal={() => {}} cloudSignInEnabled={false} />);
    const local = screen.getByTestId("auth-entry-skip-local");

    expect(within(local.parentElement!).getAllByRole("button")).toEqual([local]);
    expect(local.classList.contains("is-primary")).toBe(true);
    expect(screen.queryByTestId("auth-entry-signup")).toBeNull();
    expect(screen.queryByTestId("auth-entry-login")).toBeNull();
    expect(screen.getByTestId("welcome-account-note").textContent).toContain("Download software updates without signing in");
    expect(screen.queryByTestId("welcome-cloud-gated-note")).toBeNull();
    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.queryByText(/Sign-up and sign-in are unavailable/i)).toBeNull();
    expect(screen.queryByTestId("welcome-registration-note")).toBeNull();
    expect(screen.queryByTestId("welcome-connect-phone")).toBeNull();
  });

  it("uses normal password sign-in when the user chooses Connect phone", async () => {
    const entered = vi.fn();
    vi.mocked(wallPasswordLogin).mockResolvedValueOnce({ ok: true, status: ACTIVATED });
    render(<LoginWall onEntered={entered} />);
    const connect = screen.getByTestId("welcome-connect-phone");
    fireEvent.click(within(connect).getByText("连接手机"));
    expect(within(connect).getByText(/扫码登录暂不可用/)).toBeTruthy();
    expect(screen.queryByRole("img", { name: /二维码/ })).toBeNull();
    fireEvent.click(within(connect).getByRole("button", { name: "使用同一个账号登录 Work" }));
    const dialog = screen.getByRole("dialog", { name: "登录" });
    fireEvent.change(within(dialog).getByTestId("auth-login-identifier"), { target: { value: "owner@example.com" } });
    fireEvent.change(within(dialog).getByTestId("auth-login-password"), { target: { value: "PassWord123" } });
    fireEvent.click(within(dialog).getByTestId("wall-signin"));
    await vi.advanceTimersByTimeAsync(1);
    expect(entered).toHaveBeenCalledWith(ACTIVATED, "phone");
  });

  it("holds account fields until an entry is chosen and returns to the welcome after closing", async () => {
    render(<LoginWall onEntered={() => {}} />);
    expect(screen.getByRole("heading", { level: 1 }).textContent).toContain("你的思考、判断与品味，");
    expect(screen.queryByTestId("work-auth-dialog")).toBeNull();
    expect(screen.queryByTestId("auth-email")).toBeNull();
    expect(screen.queryByText(/一次免费激活/)).toBeNull();
    expect(screen.getByRole("button", { name: "查看或导出本地资产" })).toBeTruthy();
    fireEvent.click(screen.getByTestId("auth-entry-signup"));
    expect(screen.getByRole("dialog", { name: "免费注册" })).toBeTruthy();
    expect(screen.getByTestId("auth-email")).toBeTruthy();
    expect(screen.queryByTestId("auth-otp-code")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "关闭账号窗口" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    openAccountHelp();
    expect(screen.getByRole("link", { name: "忘记密码？" }).getAttribute("href")).toContain("/zh/reset-password");
    fireEvent.change(screen.getByLabelText("语言"), { target: { value: "en" } });
    expect(screen.getByRole("dialog", { name: "Sign in" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Forgot password?" }).getAttribute("href")).toContain("/reset-password?lang=en");
    fireEvent.click(screen.getByRole("button", { name: "Close account window" }));
    expect(screen.getByRole("button", { name: "View or export local assets" })).toBeTruthy();
    expect(screen.getByTestId("auth-entry-signup").textContent).toBe("Sign up for free");
    expect(screen.getByTestId("auth-entry-login").textContent).toBe("Sign in");
  });

  it("enters directly via native in-app password login without jumping to a browser", async () => {
    const entered = vi.fn();
    vi.mocked(wallPasswordLogin).mockResolvedValueOnce({ ok: true, status: ACTIVATED });
    render(<LoginWall onEntered={entered} />);
    await vi.advanceTimersByTimeAsync(1);
    fireEvent.click(screen.getByTestId("auth-entry-login"));
    fireEvent.change(screen.getByTestId("auth-login-identifier"), { target: { value: "owner@example.com" } });
    fireEvent.change(screen.getByTestId("auth-login-password"), { target: { value: "PassWord123" } });
    fireEvent.click(screen.getByTestId("wall-signin"));
    await vi.advanceTimersByTimeAsync(1);
    expect(entered).toHaveBeenCalledTimes(1);
    expect(entered).toHaveBeenCalledWith(ACTIVATED);
    expect(wallLogin).not.toHaveBeenCalled();
  });

  it("enters after a verified browser callback without delivering an animation frame", async () => {
    const frame = pausePaint();
    const entered = vi.fn();
    render(<LoginWall onEntered={entered} />);
    await vi.advanceTimersByTimeAsync(1);
    startBrowserSignIn();
    await vi.advanceTimersByTimeAsync(1);
    (wallStatus as any).mockResolvedValue(VERIFIED);
    await vi.advanceTimersByTimeAsync(1_200);
    expect(entered).toHaveBeenCalledTimes(1);
    expect(entered).toHaveBeenCalledWith(VERIFIED);
    await vi.advanceTimersByTimeAsync(160_000);
    expect(entered).toHaveBeenCalledTimes(1);
    expect(frame).not.toHaveBeenCalled();
  });

  it("rechecks a pending browser sign-in on the first refocus after an unread status", async () => {
    pausePaint();
    const entered = vi.fn();
    render(<LoginWall onEntered={entered} />);
    await vi.advanceTimersByTimeAsync(1);
    startBrowserSignIn();
    await vi.advanceTimersByTimeAsync(1);
    (wallStatus as any).mockResolvedValueOnce(null).mockResolvedValue(VERIFIED);
    fireEvent(window, new Event("focus"));
    await vi.advanceTimersByTimeAsync(1);
    expect(entered).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "取消登录" })).toBeTruthy();
    fireEvent(window, new Event("focus"));
    await vi.advanceTimersByTimeAsync(1);
    expect(entered).toHaveBeenCalledWith(VERIFIED);
    await vi.advanceTimersByTimeAsync(2_400);
    expect(entered).toHaveBeenCalledTimes(1);
  });

  it("opens a cold, already verified session even while a silent refresh and paint are unavailable", async () => {
    pausePaint();
    const entered = vi.fn();
    (wallStatus as any).mockResolvedValue(ACTIVATED);
    (wallRefresh as any).mockReturnValue(new Promise(() => {}));
    render(<LoginWall onEntered={entered} />);
    await vi.advanceTimersByTimeAsync(1);
    expect(entered).toHaveBeenCalledTimes(1);
    expect(entered).toHaveBeenCalledWith(ACTIVATED);
  });

  it("recovers an unread cold session on refocus while the silent refresh is still pending", async () => {
    pausePaint();
    const entered = vi.fn();
    (wallStatus as any).mockResolvedValueOnce(null).mockResolvedValue(VERIFIED);
    (wallRefresh as any).mockReturnValue(new Promise(() => {}));
    render(<LoginWall onEntered={entered} />);
    await vi.advanceTimersByTimeAsync(1);
    expect(wallRefresh).toHaveBeenCalledTimes(1);
    expect(entered).not.toHaveBeenCalled();
    fireEvent(window, new Event("focus"));
    await vi.advanceTimersByTimeAsync(1);
    expect(entered).toHaveBeenCalledWith(VERIFIED);
  });

  it("invalidates an in-flight cold status at the sign-out boundary", async () => {
    pausePaint();
    const entered = vi.fn();
    let settle = (_result: typeof VERIFIED) => {};
    (wallStatus as any).mockImplementationOnce(
      () => new Promise((resolve) => { settle = resolve; }),
    );
    render(<LoginWall onEntered={entered} />);
    fireEvent(window, new Event(WALL_CHANGED));
    settle(VERIFIED);
    await vi.advanceTimersByTimeAsync(1);
    expect(entered).not.toHaveBeenCalled();
    expect(screen.getByTestId("login-wall")).toBeTruthy();
  });

  it("keeps a cold reopen on the wall after a session is revoked", async () => {
    pausePaint();
    const entered = vi.fn();
    (wallStatus as any).mockResolvedValue({ ...SIGNED_OUT, identity_state: "EXPIRED" });
    render(<LoginWall onEntered={entered} />);
    await vi.advanceTimersByTimeAsync(1);
    fireEvent(window, new Event("focus"));
    await vi.advanceTimersByTimeAsync(2_400);
    expect(entered).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.click(screen.getByTestId("auth-entry-login"));
    expect((screen.getByTestId("wall-signin") as HTMLButtonElement).disabled).toBe(false);
  });

  it("asks for validation on reconnect and reads the restored sidecar session", async () => {
    pausePaint();
    const entered = vi.fn();
    let finishReconnect = () => {};
    vi.mocked(wallRefresh).mockImplementation(async (reason) =>
      reason === "reconnect"
        ? new Promise((resolve) => { finishReconnect = () => resolve({ ok: true }); })
        : { ok: true },
    );
    render(<LoginWall onEntered={entered} />);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(wallRefresh).toHaveBeenCalledTimes(1);
    expect(entered).not.toHaveBeenCalled();
    fireEvent(window, new Event("online"));
    fireEvent(window, new Event("online"));
    expect(wallRefresh).toHaveBeenCalledTimes(2);
    expect(entered).not.toHaveBeenCalled();
    (wallStatus as any).mockResolvedValue(VERIFIED);
    finishReconnect();
    await vi.advanceTimersByTimeAsync(1);
    expect(wallRefresh).toHaveBeenCalledWith("reconnect");
    expect(entered).toHaveBeenCalledOnce();
    expect(entered).toHaveBeenCalledWith(VERIFIED);
  });

  it("passes explicit account region and interface language to the backend on browser fallback", async () => {
    render(<LoginWall onEntered={() => {}} />);
    await vi.advanceTimersByTimeAsync(1);
    fireEvent.click(screen.getByTestId("auth-entry-login"));
    fireEvent.click(screen.getByTestId("auth-switch-region"));
    startBrowserSignIn();
    await vi.advanceTimersByTimeAsync(1);
    expect(wallLogin).toHaveBeenCalledWith("domestic", "zh");
  });

  it("cancels the current browser attempt and ignores a late status result", async () => {
    pausePaint();
    const entered = vi.fn();
    let resolve: (value: any) => void = () => {};
    render(<LoginWall onEntered={entered} />);
    await vi.advanceTimersByTimeAsync(1);
    (wallLogin as any).mockResolvedValue({
      ok: true,
      attempt_id: "synthetic-attempt",
      authorize_url: "https://account.aikdna.com/app/authorize?state=synthetic",
    });
    startBrowserSignIn();
    await vi.advanceTimersByTimeAsync(1);
    (wallStatus as any).mockImplementationOnce(() => new Promise((r) => { resolve = r; }));
    await vi.advanceTimersByTimeAsync(1200);
    fireEvent.click(screen.getByRole("button", { name: "取消登录" }));
    resolve({ ...SIGNED_OUT, signed_in: true });
    fireEvent(window, new Event("focus"));
    await vi.advanceTimersByTimeAsync(1);
    expect(wallCancel).toHaveBeenCalledWith("synthetic-attempt");
    expect(entered).not.toHaveBeenCalled();
    expect((screen.getByTestId("wall-signin-browser") as HTMLButtonElement).disabled).toBe(false);
  });

  it("recovers a stalled browser login request after its bounded deadline", async () => {
    (wallLogin as any).mockReturnValue(new Promise(() => {}));
    render(<LoginWall onEntered={() => {}} />);
    startBrowserSignIn();
    await vi.advanceTimersByTimeAsync(20_001);
    expect(screen.getByRole("alert").textContent).toContain("无法启动登录");
    expect((screen.getByTestId("wall-signin-browser") as HTMLButtonElement).disabled).toBe(false);
    expect(wallCancel).toHaveBeenCalled();
  });
});

describe("browser fallback stall recovery", () => {
  it("shows the waiting status and an explicit way to cancel browser sign-in", async () => {
    render(<LoginWall onEntered={() => {}} />);
    startBrowserSignIn();
    await vi.advanceTimersByTimeAsync(1);
    expect(screen.getByTestId("auth-browser-pending").textContent).toContain("在浏览器中完成登录");
    expect(screen.getByRole("button", { name: "取消登录" })).toBeTruthy();
  });

  it("keeps the wait screen focused on the current attempt before retry becomes available", async () => {
    render(<LoginWall onEntered={() => {}} />);
    startBrowserSignIn();
    await vi.advanceTimersByTimeAsync(5_000);
    expect(screen.queryByTestId("wall-signin-browser")).toBeNull();
    expect(screen.queryByTestId("auth-login-password")).toBeNull();
    expect(screen.queryByTestId("wall-slow-hint")).toBeNull();
  });

  it("re-arms the browser fallback button with a hint after 60s", async () => {
    render(<LoginWall onEntered={() => {}} />);
    startBrowserSignIn();
    await vi.advanceTimersByTimeAsync(61_000);
    expect((screen.getByTestId("wall-signin-browser") as HTMLButtonElement).disabled).toBe(false);
    expect(screen.getByTestId("wall-slow-hint")).toBeTruthy();
  });

  it("a late browser completion still enters after the hint appeared", async () => {
    const entered = vi.fn();
    render(<LoginWall onEntered={entered} />);
    startBrowserSignIn();
    await vi.advanceTimersByTimeAsync(61_000);
    expect(screen.getByTestId("wall-slow-hint")).toBeTruthy();
    (wallStatus as any).mockResolvedValue({ ...SIGNED_OUT, signed_in: true });
    await vi.advanceTimersByTimeAsync(2_400); // two poll ticks
    expect(entered).toHaveBeenCalledTimes(1);
  });

  it("clicking again restarts the browser flow and hides the hint", async () => {
    render(<LoginWall onEntered={() => {}} />);
    startBrowserSignIn();
    await vi.advanceTimersByTimeAsync(61_000);
    fireEvent.click(screen.getByTestId("wall-signin-browser"));
    expect(wallLogin).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(1);
    expect(screen.queryByTestId("wall-slow-hint")).toBeNull();
    expect(screen.queryByTestId("wall-signin-browser")).toBeNull();
  });
});
