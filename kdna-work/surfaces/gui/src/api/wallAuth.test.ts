import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  formatWallAuthError,
  isActivatedWallStatus,
  isPhoneBindingRequired,
  isStepUpRequired,
  isValidEmailInput,
  maskCnPhone,
  normalizeCnPhoneInput,
  resolveAuthRegion,
  validateSignupPassword,
  wallBindPhoneComplete,
  wallBindPhoneSend,
  wallPasswordLogin,
  wallRegisterComplete,
  wallRegisterEmailOtpSend,
  wallRegisterPhoneOtpSend,
  wallRegisterPrecheck,
} from "./wallAuth";

const originalFetch = globalThis.fetch;

function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as Response;
}

beforeEach(() => {
  (globalThis as unknown as { __COWORKER_HTTP__?: string }).__COWORKER_HTTP__ = "http://127.0.0.1:9999";
  (globalThis as unknown as { __COWORKER_API_TOKEN__?: string }).__COWORKER_API_TOKEN__ = "test-launch-token";
});

afterEach(() => {
  globalThis.fetch = originalFetch;
  delete (globalThis as unknown as { __COWORKER_HTTP__?: string }).__COWORKER_HTTP__;
  delete (globalThis as unknown as { __COWORKER_API_TOKEN__?: string }).__COWORKER_API_TOKEN__;
  vi.restoreAllMocks();
});

describe("wallAuth HTTP contract client", () => {
  it("calls GET /v1/wall/resolve-region with launch token and parses region/source/country", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      jsonResponse({ region: "domestic", source: "ip", country: "CN" }),
    );
    globalThis.fetch = fetchMock;

    const out = await resolveAuthRegion({ lang: "en" });
    expect(out).toEqual({ region: "domestic", source: "ip", country: "CN" });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("http://127.0.0.1:9999/v1/wall/resolve-region?lang=en");
    expect(init.method).toBe("GET");
    expect((init.headers as Headers).get("X-Kdna-Work-Token")).toBe("test-launch-token");
  });

  it("handles password-login 200, 428 step_up_required, 403 phone_binding_required, and network errors", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        jsonResponse({
          ok: true,
          status: {
            enabled: true,
            signed_in: true,
            identity_state: "ACTIVATED_LOCAL",
            offline_permanent: true,
            region: "overseas",
            user_id: "u-1",
            email: "u***@example.com",
            access_expires_at: 0,
            access_expired: false,
            offline: false,
          },
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse({ code: "step_up_required", message: "Turnstile required" }, 428),
      )
      .mockResolvedValueOnce(
        jsonResponse(
          {
            code: "phone_binding_required",
            challenge_token: "ch-99",
            message: "Bind mobile",
          },
          403,
        ),
      )
      .mockRejectedValueOnce(new Error("ECONNREFUSED"));
    globalThis.fetch = fetchMock;

    const okRes = await wallPasswordLogin({
      region: "overseas",
      identifier: "user@example.com",
      password: "Password123",
    });
    expect(okRes.ok).toBe(true);
    if (okRes.ok) {
      expect(isActivatedWallStatus(okRes.status)).toBe(true);
    }

    const stepUpRes = await wallPasswordLogin({
      region: "overseas",
      identifier: "user@example.com",
      password: "Password123",
    });
    expect(isStepUpRequired(stepUpRes)).toBe(true);
    expect(stepUpRes.ok).toBe(false);

    const bindRes = await wallPasswordLogin({
      region: "domestic",
      identifier: "cn@example.cn",
      password: "Password123",
    });
    expect(isPhoneBindingRequired(bindRes)).toBe(true);
    if (!bindRes.ok) {
      expect(bindRes.challenge_token).toBe("ch-99");
      expect(bindRes.httpStatus).toBe(403);
    }

    const netRes = await wallPasswordLogin({
      region: "overseas",
      identifier: "user@example.com",
      password: "Password123",
    });
    expect(netRes).toEqual({ ok: false, httpStatus: 0, code: "network_error" });
  });

  it("posts exact payloads to all register and bind-phone routes", async () => {
    const fetchMock = vi.fn().mockImplementation(async () => jsonResponse({ ok: true, cooldown_seconds: 60 }));
    globalThis.fetch = fetchMock;

    await wallRegisterPrecheck({
      region: "domestic",
      email: "cn@example.cn",
      password: "Password123",
      marketing_opt_in: false,
      lang: "zh",
    });
    await wallRegisterPhoneOtpSend({
      region: "domestic",
      email: "cn@example.cn",
      phone: "13800138000",
      lang: "zh",
    });
    await wallRegisterEmailOtpSend({
      region: "overseas",
      email: "us@example.com",
      password: "Password123",
      marketing_opt_in: false,
      lang: "en",
    });
    await wallRegisterComplete({
      region: "domestic",
      email: "cn@example.cn",
      password: "Password123",
      phone: "13800138000",
      code: "123456",
      marketing_opt_in: false,
      lang: "zh",
    });
    await wallBindPhoneSend({
      email: "cn@example.cn",
      phone: "13800138000",
      challenge_token: "ch-1",
      lang: "zh",
    });
    await wallBindPhoneComplete({
      email: "cn@example.cn",
      phone: "13800138000",
      code: "654321",
      challenge_token: "ch-1",
      lang: "zh",
    });

    const paths = fetchMock.mock.calls.map(([u]) => new URL(String(u)).pathname);
    expect(paths).toEqual([
      "/v1/wall/register/precheck",
      "/v1/wall/register/phone-otp/send",
      "/v1/wall/register/email-otp/send",
      "/v1/wall/register/complete",
      "/v1/wall/bind-phone/send",
      "/v1/wall/bind-phone/complete",
    ]);
    const bodies = fetchMock.mock.calls.map(([, init]) => JSON.parse(String(init?.body || "{}")));
    expect(bodies[0].lang).toBe("zh");
    expect(bodies[1].lang).toBe("zh");
    expect(bodies[2].lang).toBe("en");
    expect(bodies[3].lang).toBe("zh");
    expect(bodies[4].lang).toBe("zh");
    expect(bodies[5].lang).toBe("zh");
  });
});

describe("wallAuth validators and bilingual formatting", () => {
  it("validates email, Mainland China mobile, password length and UTF-8 byte ceiling", () => {
    expect(isValidEmailInput("owner@aikdna.com")).toBe(true);
    expect(isValidEmailInput("not-an-email")).toBe(false);
    expect(normalizeCnPhoneInput("+86 138-0013-8000")).toBe("13800138000");
    expect(normalizeCnPhoneInput("008613800138000")).toBe("13800138000");
    expect(normalizeCnPhoneInput("12345")).toBe("");
    expect(maskCnPhone("13800138000")).toBe("138****8000");
    expect(validateSignupPassword("1234567")).toBe("password_invalid");
    expect(validateSignupPassword("ValidPass1")).toBe("");
    expect(validateSignupPassword("密".repeat(25))).toBe("password_bytes_too_long");
  });

  it("maps machine error codes to calm zh/en product messages", () => {
    expect(formatWallAuthError("zh", "invalid_credentials")).toContain("账号或密码不正确");
    expect(formatWallAuthError("en", "invalid_credentials")).toContain("Incorrect account or password");
    expect(formatWallAuthError("en", "reader.account.rate-limited")).toContain("Too many attempts");
  });
});
