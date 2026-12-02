import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";

vi.mock("../api", () => ({
  WALL_CHANGED: "coworker:wall-changed",
  wallLogin: vi.fn(),
  wallCancel: vi.fn().mockResolvedValue({ ok: true }),
  wallRefresh: vi.fn().mockResolvedValue({ ok: true, signed_in: false }),
  wallStatus: vi.fn(),
  wallOpenBrowser: vi.fn().mockResolvedValue({ ok: true, browser_opened: true }),
}));

vi.mock("../api/wallAuth", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/wallAuth")>();
  return {
    ...actual,
    resolveAuthRegion: vi.fn(),
    wallPasswordLogin: vi.fn(),
    wallRegisterPrecheck: vi.fn(),
    wallRegisterPhoneOtpSend: vi.fn(),
    wallRegisterEmailOtpSend: vi.fn(),
    wallRegisterComplete: vi.fn(),
    wallBindPhoneSend: vi.fn(),
    wallBindPhoneComplete: vi.fn(),
  };
});

import { AccountSignIn } from "./AccountSignIn";
import { wallCancel, wallLogin, wallStatus } from "../api";
import {
  resolveAuthRegion,
  wallBindPhoneComplete,
  wallBindPhoneSend,
  wallPasswordLogin,
  wallRegisterComplete,
  wallRegisterEmailOtpSend,
  wallRegisterPhoneOtpSend,
  wallRegisterPrecheck,
} from "../api/wallAuth";
import i18n, { initI18n } from "../i18n";

initI18n();

const SIGNED_OUT = {
  enabled: true,
  signed_in: false,
  user_id: "",
  email: "",
  access_expires_at: 0,
  access_expired: false,
  offline: false,
};

const ACTIVATED_DOMESTIC = {
  ...SIGNED_OUT,
  signed_in: true,
  identity_state: "ACTIVATED_LOCAL" as const,
  offline_permanent: true,
  region: "domestic" as const,
  user_id: "usr_cn_1",
  email: "u***@example.cn",
};

const ACTIVATED_OVERSEAS = {
  ...SIGNED_OUT,
  signed_in: true,
  identity_state: "ACTIVATED_LOCAL" as const,
  offline_permanent: true,
  region: "overseas" as const,
  user_id: "usr_com_1",
  email: "u***@example.com",
};

beforeEach(async () => {
  await i18n.changeLanguage("zh");
  vi.resetAllMocks();
  localStorage.clear();
  vi.useFakeTimers();
  vi.mocked(wallStatus).mockResolvedValue(SIGNED_OUT);
  vi.mocked(wallCancel).mockResolvedValue({ ok: true });
  vi.mocked(wallLogin).mockResolvedValue({
    ok: true,
    attempt_id: "pkce-attempt-1",
    authorize_url: "https://account.aikdna.com/app/authorize?state=abc",
  });
  vi.mocked(resolveAuthRegion).mockResolvedValue({
    region: "overseas",
    source: "ip",
    country: "US",
  });
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("auto IP region resolution and one-click switching", () => {
  it("silently resolves domestic (.cn) region on mount from IP", async () => {
    vi.mocked(resolveAuthRegion).mockResolvedValueOnce({
      region: "domestic",
      source: "ip",
      country: "CN",
    });
    render(<AccountSignIn onSignedIn={vi.fn()} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(resolveAuthRegion).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("auth-region-bar").textContent).toContain("中国内地服务（.cn）");
    expect(screen.getByTestId("wall-signin").textContent).toContain("下一步：手机号绑定");
  });

  it("silently resolves overseas (.com) region on mount from IP", async () => {
    vi.mocked(resolveAuthRegion).mockResolvedValueOnce({
      region: "overseas",
      source: "ip",
      country: "US",
    });
    render(<AccountSignIn onSignedIn={vi.fn()} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(screen.getByTestId("auth-region-bar").textContent).toContain("国际服务（.com）");
    expect(screen.getByTestId("wall-signin").textContent).toContain("发送 6 位邮箱验证码");
  });

  it("lets the user switch regions with one click and preserves manual choice over a late IP response", async () => {
    let settleRegion!: (val: { region: "overseas"; source: "ip"; country: string }) => void;
    vi.mocked(resolveAuthRegion).mockImplementationOnce(
      () => new Promise((resolve) => { settleRegion = resolve; }),
    );
    render(<AccountSignIn onSignedIn={vi.fn()} />);
    fireEvent.click(screen.getByTestId("auth-switch-region"));
    expect(screen.getByTestId("auth-region-bar").textContent).toContain("中国内地服务（.cn）");
    expect(localStorage.getItem("kdna-account-region")).toBe("domestic");

    settleRegion({ region: "overseas", source: "ip", country: "US" });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(screen.getByTestId("auth-region-bar").textContent).toContain("中国内地服务（.cn）");
  });
});

describe("domestic (.cn) single-OTP phone registration flow", () => {
  beforeEach(() => {
    vi.mocked(resolveAuthRegion).mockResolvedValue({
      region: "domestic",
      source: "ip",
      country: "CN",
    });
  });

  it("validates step 1, prechecks, sends SMS with cooldown, and completes registration", async () => {
    const onSignedIn = vi.fn();
    vi.mocked(wallRegisterPrecheck).mockResolvedValueOnce({ ok: true });
    vi.mocked(wallRegisterPhoneOtpSend).mockResolvedValueOnce({
      ok: true,
      cooldown_seconds: 60,
      phone_masked: "138****8000",
    });
    vi.mocked(wallRegisterComplete).mockResolvedValueOnce({
      ok: true,
      status: ACTIVATED_DOMESTIC,
    });

    render(<AccountSignIn onSignedIn={onSignedIn} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    // Opt-in defaults to unchecked
    expect((screen.getByTestId("auth-opt-in") as HTMLInputElement).checked).toBe(false);

    // Client-side password rule check (8–32 chars)
    fireEvent.change(screen.getByTestId("auth-email"), { target: { value: "cn@example.com" } });
    fireEvent.change(screen.getByTestId("auth-password"), { target: { value: "short" } });
    fireEvent.change(screen.getByTestId("auth-password-confirm"), { target: { value: "short" } });
    fireEvent.click(screen.getByTestId("wall-signin"));
    expect(screen.getByTestId("auth-error").textContent).toContain("8–32");
    expect(wallRegisterPrecheck).not.toHaveBeenCalled();

    // Valid step 1 → precheck
    fireEvent.change(screen.getByTestId("auth-password"), { target: { value: "StrongPass123" } });
    fireEvent.change(screen.getByTestId("auth-password-confirm"), { target: { value: "StrongPass123" } });
    fireEvent.click(screen.getByTestId("wall-signin"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    expect(wallRegisterPrecheck).toHaveBeenCalledWith({
      region: "domestic",
      email: "cn@example.com",
      password: "StrongPass123",
      marketing_opt_in: false,
      lang: "zh",
    });

    // Step 2: +86 phone + SMS send with cooldown
    expect(screen.getByTestId("auth-phone")).toBeTruthy();
    fireEvent.change(screen.getByTestId("auth-phone"), { target: { value: "13800138000" } });
    fireEvent.click(screen.getByTestId("auth-send-sms"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    expect(wallRegisterPhoneOtpSend).toHaveBeenCalledWith({
      region: "domestic",
      email: "cn@example.com",
      phone: "13800138000",
      lang: "zh",
    });
    expect(screen.getByRole("status").textContent).toContain("138****8000");
    const smsBtn = screen.getByTestId("auth-send-sms") as HTMLButtonElement;
    expect(smsBtn.disabled).toBe(true);
    expect(smsBtn.textContent).toContain("60 秒后重发");

    // Advance cooldown 2 seconds
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(smsBtn.textContent).toContain("58 秒后重发");

    // Enter 6-digit SMS code and complete registration
    fireEvent.change(screen.getByTestId("auth-otp-code"), { target: { value: "123456" } });
    fireEvent.click(screen.getByTestId("wall-signin"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    expect(wallRegisterComplete).toHaveBeenCalledWith({
      region: "domestic",
      email: "cn@example.com",
      password: "StrongPass123",
      phone: "13800138000",
      code: "123456",
      marketing_opt_in: false,
      lang: "zh",
    });
    expect(onSignedIn).toHaveBeenCalledWith(ACTIVATED_DOMESTIC);
  });

  it("offers one-click jump to password login when email is already registered", async () => {
    vi.mocked(wallRegisterPrecheck).mockResolvedValueOnce({
      ok: false,
      httpStatus: 409,
      code: "email_taken",
    });
    render(<AccountSignIn onSignedIn={vi.fn()} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    fireEvent.change(screen.getByTestId("auth-email"), { target: { value: "taken@example.cn" } });
    fireEvent.change(screen.getByTestId("auth-password"), { target: { value: "StrongPass123" } });
    fireEvent.change(screen.getByTestId("auth-password-confirm"), { target: { value: "StrongPass123" } });
    fireEvent.click(screen.getByTestId("wall-signin"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    fireEvent.click(screen.getByTestId("auth-error-switch-login"));
    expect((screen.getByTestId("auth-login-identifier") as HTMLInputElement).value).toBe("taken@example.cn");
  });
});

describe("overseas (.com) single-OTP email registration flow", () => {
  it("keeps the signup screen when email registration needs browser verification", async () => {
    vi.mocked(wallRegisterEmailOtpSend).mockResolvedValueOnce({
      ok: false,
      httpStatus: 428,
      code: "step_up_required",
    });
    render(<AccountSignIn onSignedIn={vi.fn()} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    fireEvent.change(screen.getByTestId("auth-email"), { target: { value: "user@example.com" } });
    fireEvent.change(screen.getByTestId("auth-password"), { target: { value: "OverseasPass1" } });
    fireEvent.change(screen.getByTestId("auth-password-confirm"), { target: { value: "OverseasPass1" } });
    fireEvent.click(screen.getByTestId("wall-signin"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    expect(screen.getByTestId("auth-stepup-banner")).toBeTruthy();
    expect(wallLogin).toHaveBeenCalledWith("overseas", "zh", "signup");
  });

  it("sends email OTP, enforces resend cooldown, and completes registration", async () => {
    const onSignedIn = vi.fn();
    vi.mocked(wallRegisterEmailOtpSend).mockResolvedValueOnce({
      ok: true,
      cooldown_seconds: 45,
      email_masked: "u***@example.com",
    });
    vi.mocked(wallRegisterComplete).mockResolvedValueOnce({
      ok: true,
      status: ACTIVATED_OVERSEAS,
    });

    render(<AccountSignIn onSignedIn={onSignedIn} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    fireEvent.change(screen.getByTestId("auth-email"), { target: { value: "user@example.com" } });
    fireEvent.change(screen.getByTestId("auth-password"), { target: { value: "OverseasPass1" } });
    fireEvent.change(screen.getByTestId("auth-password-confirm"), { target: { value: "OverseasPass1" } });
    fireEvent.click(screen.getByTestId("auth-opt-in"));
    fireEvent.click(screen.getByTestId("wall-signin"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    expect(wallRegisterEmailOtpSend).toHaveBeenCalledWith({
      region: "overseas",
      email: "user@example.com",
      password: "OverseasPass1",
      marketing_opt_in: true,
      lang: "zh",
    });

    const resendBtn = screen.getByTestId("auth-resend-email-otp") as HTMLButtonElement;
    expect(resendBtn.disabled).toBe(true);
    expect(resendBtn.textContent).toContain("45 秒后重发");

    fireEvent.change(screen.getByTestId("auth-otp-code"), { target: { value: "654321" } });
    fireEvent.click(screen.getByTestId("wall-signin"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    expect(wallRegisterComplete).toHaveBeenCalledWith({
      region: "overseas",
      email: "user@example.com",
      password: "OverseasPass1",
      code: "654321",
      phone: undefined,
      marketing_opt_in: true,
      lang: "zh",
    });
    expect(onSignedIn).toHaveBeenCalledWith(ACTIVATED_OVERSEAS);
  });

  it("forwards lang='en' on region probe and overseas email OTP registration so English users receive English emails", async () => {
    await i18n.changeLanguage("en");
    const onSignedIn = vi.fn();
    vi.mocked(wallRegisterEmailOtpSend).mockResolvedValueOnce({
      ok: true,
      cooldown_seconds: 45,
      email_masked: "e***@example.com",
    });
    vi.mocked(wallRegisterComplete).mockResolvedValueOnce({
      ok: true,
      status: ACTIVATED_OVERSEAS,
    });

    render(<AccountSignIn onSignedIn={onSignedIn} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    expect(resolveAuthRegion).toHaveBeenCalledWith(expect.objectContaining({ lang: "en" }));

    fireEvent.change(screen.getByTestId("auth-email"), { target: { value: "en-user@example.com" } });
    fireEvent.change(screen.getByTestId("auth-password"), { target: { value: "EnglishPass1" } });
    fireEvent.change(screen.getByTestId("auth-password-confirm"), { target: { value: "EnglishPass1" } });
    fireEvent.click(screen.getByTestId("wall-signin"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    expect(wallRegisterEmailOtpSend).toHaveBeenCalledWith({
      region: "overseas",
      email: "en-user@example.com",
      password: "EnglishPass1",
      marketing_opt_in: false,
      lang: "en",
    });

    fireEvent.change(screen.getByTestId("auth-otp-code"), { target: { value: "112233" } });
    fireEvent.click(screen.getByTestId("wall-signin"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    expect(wallRegisterComplete).toHaveBeenCalledWith({
      region: "overseas",
      email: "en-user@example.com",
      password: "EnglishPass1",
      code: "112233",
      phone: undefined,
      marketing_opt_in: false,
      lang: "en",
    });
    expect(onSignedIn).toHaveBeenCalledWith(ACTIVATED_OVERSEAS);
  });
});

describe("zero-OTP password login, cross-region retry, 403 bind-phone, and 428 PKCE fallback", () => {
  it("signs in directly with email and password without opening a browser", async () => {
    const onSignedIn = vi.fn();
    vi.mocked(wallPasswordLogin).mockResolvedValueOnce({
      ok: true,
      status: ACTIVATED_OVERSEAS,
    });

    render(<AccountSignIn onSignedIn={onSignedIn} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    fireEvent.click(screen.getByTestId("auth-tab-login"));
    fireEvent.change(screen.getByTestId("auth-login-identifier"), { target: { value: "user@example.com" } });
    fireEvent.change(screen.getByTestId("auth-login-password"), { target: { value: "MySecret123" } });
    fireEvent.click(screen.getByTestId("wall-signin"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    expect(wallPasswordLogin).toHaveBeenCalledWith({
      region: "overseas",
      identifier: "user@example.com",
      password: "MySecret123",
      lang: "zh",
    });
    expect(wallLogin).not.toHaveBeenCalled();
    expect(onSignedIn).toHaveBeenCalledWith(ACTIVATED_OVERSEAS);
  });

  it("offers one-click cross-region switch and retries login on invalid credentials", async () => {
    const onSignedIn = vi.fn();
    vi.mocked(wallPasswordLogin)
      .mockResolvedValueOnce({
        ok: false,
        httpStatus: 401,
        code: "invalid_credentials",
      })
      .mockResolvedValueOnce({
        ok: true,
        status: ACTIVATED_DOMESTIC,
      });

    render(<AccountSignIn onSignedIn={onSignedIn} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    fireEvent.click(screen.getByTestId("auth-tab-login"));
    fireEvent.change(screen.getByTestId("auth-login-identifier"), { target: { value: "cn@example.com" } });
    fireEvent.change(screen.getByTestId("auth-login-password"), { target: { value: "MySecret123" } });
    fireEvent.click(screen.getByTestId("wall-signin"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    const retryBtn = screen.getByTestId("auth-switch-region-retry");
    expect(retryBtn.textContent).toContain("账号注册于中国内地服务？切换并重试");
    fireEvent.click(retryBtn);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    expect(wallPasswordLogin).toHaveBeenNthCalledWith(2, {
      region: "domestic",
      identifier: "cn@example.com",
      password: "MySecret123",
      lang: "zh",
    });
    expect(onSignedIn).toHaveBeenCalledWith(ACTIVATED_DOMESTIC);
  });

  it("transitions seamlessly into +86 phone binding on 403 phone_binding_required and finishes sign-in", async () => {
    const onSignedIn = vi.fn();
    vi.mocked(resolveAuthRegion).mockResolvedValueOnce({
      region: "domestic",
      source: "ip",
      country: "CN",
    });
    vi.mocked(wallPasswordLogin).mockResolvedValueOnce({
      ok: false,
      httpStatus: 403,
      code: "phone_binding_required",
      challenge_token: "bind-tok-77",
    });
    vi.mocked(wallBindPhoneSend).mockResolvedValueOnce({
      ok: true,
      cooldown_seconds: 60,
      phone_masked: "139****9000",
    });
    vi.mocked(wallBindPhoneComplete).mockResolvedValueOnce({
      ok: true,
      status: ACTIVATED_DOMESTIC,
    });

    render(<AccountSignIn onSignedIn={onSignedIn} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    fireEvent.click(screen.getByTestId("auth-tab-login"));
    fireEvent.change(screen.getByTestId("auth-login-identifier"), { target: { value: "legacy@example.cn" } });
    fireEvent.change(screen.getByTestId("auth-login-password"), { target: { value: "LegacyPass1" } });
    fireEvent.click(screen.getByTestId("wall-signin"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    expect(screen.getByTestId("auth-bind-phone-form")).toBeTruthy();
    fireEvent.change(screen.getByTestId("auth-bind-phone"), { target: { value: "13900139000" } });
    fireEvent.click(screen.getByTestId("auth-bind-send-sms"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    expect(wallBindPhoneSend).toHaveBeenCalledWith({
      region: "domestic",
      email: "legacy@example.cn",
      password: "LegacyPass1",
      phone: "13900139000",
      challenge_token: "bind-tok-77",
      lang: "zh",
    });

    fireEvent.change(screen.getByTestId("auth-bind-code"), { target: { value: "888666" } });
    fireEvent.click(screen.getByTestId("wall-signin"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    expect(wallBindPhoneComplete).toHaveBeenCalledWith({
      region: "domestic",
      email: "legacy@example.cn",
      password: "LegacyPass1",
      phone: "13900139000",
      code: "888666",
      challenge_token: "bind-tok-77",
      lang: "zh",
    });
    expect(onSignedIn).toHaveBeenCalledWith(ACTIVATED_DOMESTIC);
  });

  it("automatically falls back to browser PKCE and polls status on 428 step_up_required", async () => {
    const onSignedIn = vi.fn();
    vi.mocked(wallPasswordLogin).mockResolvedValueOnce({
      ok: false,
      httpStatus: 428,
      code: "step_up_required",
    });

    render(<AccountSignIn onSignedIn={onSignedIn} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    fireEvent.click(screen.getByTestId("auth-tab-login"));
    fireEvent.change(screen.getByTestId("auth-login-identifier"), { target: { value: "user@example.com" } });
    fireEvent.change(screen.getByTestId("auth-login-password"), { target: { value: "MySecret123" } });
    fireEvent.click(screen.getByTestId("wall-signin"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    expect(screen.getByTestId("auth-stepup-banner")).toBeTruthy();
    expect(wallLogin).toHaveBeenCalledWith("overseas", "zh");
    expect(screen.getByTestId("auth-browser-pending")).toBeTruthy();

    vi.mocked(wallStatus).mockResolvedValue(ACTIVATED_OVERSEAS as any);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1200);
    });
    expect(onSignedIn).toHaveBeenCalledWith(ACTIVATED_OVERSEAS);
  });

  it("supports cancelling a manually initiated browser PKCE fallback", async () => {
    render(<AccountSignIn onSignedIn={vi.fn()} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    fireEvent.click(screen.getByTestId("wall-signin-browser"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(wallLogin).toHaveBeenCalledWith("overseas", "zh");
    expect(screen.getByTestId("auth-browser-pending")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "取消登录" }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(wallCancel).toHaveBeenCalledWith("pkce-attempt-1");
    expect(screen.queryByTestId("auth-browser-pending")).toBeNull();
  });
});
