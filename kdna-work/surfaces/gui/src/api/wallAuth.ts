import type { AccountRegion, WallStatus } from "../api";

declare const __COWORKER_DEV_TOKEN__: string;

const httpBase = (): string =>
  (globalThis as unknown as { __COWORKER_HTTP__?: string }).__COWORKER_HTTP__ ||
  (import.meta as unknown as { env?: { VITE_COWORKER_HTTP?: string } }).env?.VITE_COWORKER_HTTP ||
  "http://127.0.0.1:8765";

const apiToken = (): string =>
  (globalThis as unknown as { __COWORKER_API_TOKEN__?: string }).__COWORKER_API_TOKEN__ ||
  (import.meta as unknown as { env?: { VITE_COWORKER_API_TOKEN?: string } }).env?.VITE_COWORKER_API_TOKEN ||
  (typeof __COWORKER_DEV_TOKEN__ === "string" ? __COWORKER_DEV_TOKEN__ : "");

const authFetch = (path: string, init: RequestInit = {}): Promise<Response> => {
  const headers = new Headers(init.headers);
  const token = apiToken();
  if (token) headers.set("X-Kdna-Work-Token", token);
  return globalThis.fetch(`${httpBase()}${path}`, { ...init, cache: "no-store", headers });
};

export type ExtendedWallIdentityState =
  | NonNullable<WallStatus["identity_state"]>
  | "ACTIVATED_LOCAL";

export interface NativeWallStatus extends Omit<WallStatus, "identity_state"> {
  identity_state?: ExtendedWallIdentityState;
  offline_permanent?: boolean;
  email_masked?: string;
}

export type RegionResolutionSource = "ip" | "cache" | "fallback";

export interface ResolveAuthRegionResponse {
  region: AccountRegion;
  source: RegionResolutionSource;
  country?: string | null;
}

export interface WallAuthOkResult {
  ok: true;
  status?: NativeWallStatus;
  cooldown_seconds?: number;
  target_masked?: string;
  email_masked?: string;
  phone_masked?: string;
}

export interface WallAuthErrorResult {
  ok: false;
  httpStatus: number;
  code: string;
  message?: string;
  challenge_token?: string;
  retry_after?: number;
}

export type WallAuthResult = WallAuthOkResult | WallAuthErrorResult;

export type WallAuthLang = "zh" | "en";

export interface PasswordLoginRequest {
  region: AccountRegion;
  identifier: string;
  password: string;
  lang?: WallAuthLang;
}

export interface RegisterPrecheckRequest {
  region: "domestic";
  email: string;
  password: string;
  marketing_opt_in?: boolean;
  lang?: WallAuthLang;
}

export interface RegisterPhoneOtpSendRequest {
  region: "domestic";
  email: string;
  phone: string;
  lang?: WallAuthLang;
}

export interface RegisterEmailOtpSendRequest {
  region: "overseas";
  email: string;
  password: string;
  marketing_opt_in?: boolean;
  lang?: WallAuthLang;
}

export interface RegisterCompleteRequest {
  region: AccountRegion;
  email: string;
  password: string;
  code: string;
  phone?: string;
  marketing_opt_in?: boolean;
  lang?: WallAuthLang;
}

export interface BindPhoneSendRequest {
  region?: "domestic";
  email?: string;
  password?: string;
  phone: string;
  challenge_token?: string;
  lang?: WallAuthLang;
}

export interface BindPhoneCompleteRequest {
  region?: "domestic";
  email?: string;
  password?: string;
  phone: string;
  code: string;
  challenge_token?: string;
  lang?: WallAuthLang;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function readString(obj: Record<string, unknown> | null, key: string): string | undefined {
  const val = obj?.[key];
  return typeof val === "string" && val.length > 0 ? val : undefined;
}

function readNumber(obj: Record<string, unknown> | null, key: string): number | undefined {
  const val = obj?.[key];
  return typeof val === "number" && Number.isFinite(val) ? val : undefined;
}

export function normalizeAuthErrorCode(raw?: string | null): string {
  const trimmed = String(raw || "").trim().toLowerCase();
  if (!trimmed) return "";
  const bare = trimmed.replace(/^(?:reader|work)\.account\./, "").replace(/-/g, "_");
  switch (bare) {
    case "invalid_credentials":
    case "credentials_invalid":
    case "wrong_password":
      return "credentials_invalid";
    case "step_up_required":
    case "captcha_required":
    case "turnstile_required":
      return "step_up_required";
    case "phone_binding_required":
    case "bind_phone_required":
      return "phone_binding_required";
    case "email_taken":
    case "user_exists":
    case "email_already_registered":
      return "email_taken";
    case "phone_taken":
    case "phone_already_bound":
      return "phone_taken";
    case "otp_invalid":
    case "invalid_otp":
    case "code_invalid":
    case "otp_expired":
      return "otp_invalid";
    case "rate_limited":
    case "too_many_requests":
      return "rate_limited";
    case "email_not_confirmed":
    case "email_unverified":
      return "email_not_confirmed";
    case "invalid_email":
    case "email_invalid":
      return "email_invalid";
    case "invalid_phone":
    case "phone_invalid":
      return "phone_invalid";
    case "invalid_password":
    case "password_invalid":
      return "password_invalid";
    case "password_bytes_too_long":
      return "password_bytes_too_long";
    case "password_mismatch":
      return "password_mismatch";
    case "identifier_invalid":
      return "identifier_invalid";
    case "overseas_email_only":
      return "overseas_email_only";
    case "password_signup_required":
      return "password_signup_required";
    case "service_unavailable":
    case "upstream_unavailable":
      return "service_unavailable";
    case "network_temporary":
    case "network_error":
    case "offline":
      return "network_error";
    default:
      return bare;
  }
}

export function isStepUpRequired(result: WallAuthResult | null | undefined): boolean {
  if (!result || result.ok) return false;
  return result.httpStatus === 428 || normalizeAuthErrorCode(result.code) === "step_up_required";
}

export function isPhoneBindingRequired(result: WallAuthResult | null | undefined): boolean {
  if (!result || result.ok) return false;
  return normalizeAuthErrorCode(result.code) === "phone_binding_required";
}

export function isActivatedWallStatus(
  status: NativeWallStatus | WallStatus | null | undefined,
): status is NativeWallStatus & { signed_in: true } {
  if (!status || status.vault_unavailable) return false;
  const extended = status as NativeWallStatus;
  if (extended.identity_state === "ACTIVATED_LOCAL") {
    return status.signed_in !== false && typeof status.enabled === "boolean";
  }
  return status.signed_in === true && typeof status.enabled === "boolean";
}

async function postWallAuth(
  path: string,
  payload: Record<string, unknown>,
  signal?: AbortSignal,
): Promise<WallAuthResult> {
  try {
    const res = await authFetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal,
    });
    let body: Record<string, unknown> | null = null;
    try {
      body = asRecord(await res.json());
    } catch {
      body = null;
    }

    if (res.status === 428) {
      return {
        ok: false,
        httpStatus: 428,
        code: readString(body, "code") || readString(body, "error") || "step_up_required",
        message: readString(body, "message"),
      };
    }

    if (res.status === 403) {
      return {
        ok: false,
        httpStatus: 403,
        code: readString(body, "code") || readString(body, "error") || "forbidden",
        message: readString(body, "message"),
        challenge_token: readString(body, "challenge_token"),
      };
    }

    if (!res.ok || body?.ok === false) {
      return {
        ok: false,
        httpStatus: res.status,
        code:
          readString(body, "code") ||
          readString(body, "error") ||
          (res.status === 429 ? "rate_limited" : res.status >= 500 ? "service_unavailable" : "request_failed"),
        message: readString(body, "message"),
        challenge_token: readString(body, "challenge_token"),
        retry_after: readNumber(body, "retry_after") ?? readNumber(body, "cooldown_seconds"),
      };
    }

    const statusObj = asRecord(body?.status) as NativeWallStatus | null;
    return {
      ok: true,
      status: statusObj ?? undefined,
      cooldown_seconds:
        readNumber(body, "cooldown_seconds") ??
        readNumber(body, "cooldownSeconds") ??
        readNumber(body, "retry_after"),
      target_masked:
        readString(body, "target_masked") ??
        readString(body, "targetMasked") ??
        readString(body, "phone_masked") ??
        readString(body, "email_masked"),
      email_masked: readString(body, "email_masked"),
      phone_masked: readString(body, "phone_masked"),
    };
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      return { ok: false, httpStatus: 0, code: "aborted" };
    }
    return { ok: false, httpStatus: 0, code: "network_error" };
  }
}

export async function resolveAuthRegion(options?: {
  signal?: AbortSignal;
  lang?: WallAuthLang;
}): Promise<ResolveAuthRegionResponse | null> {
  try {
    const query = options?.lang ? `?lang=${encodeURIComponent(options.lang)}` : "";
    const res = await authFetch(`/v1/wall/resolve-region${query}`, {
      method: "GET",
      signal: options?.signal,
    });
    if (!res.ok) return null;
    const body = asRecord(await res.json());
    const region = body?.region;
    if (region !== "domestic" && region !== "overseas") return null;
    const rawSource = body?.source;
    const source: RegionResolutionSource =
      rawSource === "ip" || rawSource === "cache" || rawSource === "fallback"
        ? rawSource
        : "fallback";
    const country = typeof body?.country === "string" ? body.country : null;
    return { region, source, country };
  } catch {
    return null;
  }
}

export async function wallPasswordLogin(
  req: PasswordLoginRequest,
  signal?: AbortSignal,
): Promise<WallAuthResult> {
  const body: Record<string, unknown> = {
    region: req.region,
    identifier: req.identifier,
    password: req.password,
  };
  if (req.lang) body.lang = req.lang;
  return postWallAuth("/v1/wall/password-login", body, signal);
}

export async function wallRegisterPrecheck(
  req: RegisterPrecheckRequest,
  signal?: AbortSignal,
): Promise<WallAuthResult> {
  const body: Record<string, unknown> = {
    region: "domestic",
    email: req.email,
    password: req.password,
  };
  if (typeof req.marketing_opt_in === "boolean") {
    body.marketing_opt_in = req.marketing_opt_in;
  }
  if (req.lang) body.lang = req.lang;
  return postWallAuth("/v1/wall/register/precheck", body, signal);
}

export async function wallRegisterPhoneOtpSend(
  req: RegisterPhoneOtpSendRequest,
  signal?: AbortSignal,
): Promise<WallAuthResult> {
  const body: Record<string, unknown> = {
    region: "domestic",
    email: req.email,
    phone: req.phone,
  };
  if (req.lang) body.lang = req.lang;
  return postWallAuth("/v1/wall/register/phone-otp/send", body, signal);
}

export async function wallRegisterEmailOtpSend(
  req: RegisterEmailOtpSendRequest,
  signal?: AbortSignal,
): Promise<WallAuthResult> {
  const body: Record<string, unknown> = {
    region: "overseas",
    email: req.email,
    password: req.password,
  };
  if (typeof req.marketing_opt_in === "boolean") {
    body.marketing_opt_in = req.marketing_opt_in;
  }
  if (req.lang) body.lang = req.lang;
  return postWallAuth("/v1/wall/register/email-otp/send", body, signal);
}

export async function wallRegisterComplete(
  req: RegisterCompleteRequest,
  signal?: AbortSignal,
): Promise<WallAuthResult> {
  const body: Record<string, unknown> = {
    region: req.region,
    email: req.email,
    password: req.password,
    code: req.code,
  };
  if (req.phone) body.phone = req.phone;
  if (typeof req.marketing_opt_in === "boolean") {
    body.marketing_opt_in = req.marketing_opt_in;
  }
  if (req.lang) body.lang = req.lang;
  return postWallAuth("/v1/wall/register/complete", body, signal);
}

export async function wallBindPhoneSend(
  req: BindPhoneSendRequest,
  signal?: AbortSignal,
): Promise<WallAuthResult> {
  const body: Record<string, unknown> = {
    region: "domestic",
    phone: req.phone,
  };
  if (req.email) body.email = req.email;
  if (req.password) body.password = req.password;
  if (req.challenge_token) body.challenge_token = req.challenge_token;
  if (req.lang) body.lang = req.lang;
  return postWallAuth("/v1/wall/bind-phone/send", body, signal);
}

export async function wallBindPhoneComplete(
  req: BindPhoneCompleteRequest,
  signal?: AbortSignal,
): Promise<WallAuthResult> {
  const body: Record<string, unknown> = {
    region: "domestic",
    phone: req.phone,
    code: req.code,
  };
  if (req.email) body.email = req.email;
  if (req.password) body.password = req.password;
  if (req.challenge_token) body.challenge_token = req.challenge_token;
  if (req.lang) body.lang = req.lang;
  return postWallAuth("/v1/wall/bind-phone/complete", body, signal);
}

// ---- Reader-aligned client-side input validators --------------------------

export function isValidEmailInput(raw: string): boolean {
  const s = String(raw || "").trim();
  return (
    s.length >= 3 &&
    s.length <= 320 &&
    /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(s) &&
    !/[\u0000-\u001f\u007f]/.test(s)
  );
}

export function normalizeCnPhoneInput(raw: string): string {
  let s = String(raw || "").trim().replace(/[\s()-]+/g, "");
  if (s.startsWith("+86")) s = s.slice(3);
  else if (s.startsWith("0086")) s = s.slice(4);
  return /^1[3-9]\d{9}$/.test(s) ? s : "";
}

export function utf8ByteLength(str: string): number {
  if (typeof TextEncoder === "function") {
    return new TextEncoder().encode(str).length;
  }
  return encodeURIComponent(str).replace(/%[0-9A-F]{2}/gi, "x").length;
}

export function validateSignupPassword(
  raw: string,
): "" | "password_invalid" | "password_bytes_too_long" {
  if (typeof raw !== "string") return "password_invalid";
  const chars = [...raw].length;
  if (chars < 8 || chars > 32 || /[\u0000-\u001f\u007f]/.test(raw)) {
    return "password_invalid";
  }
  if (utf8ByteLength(raw) > 72) {
    return "password_bytes_too_long";
  }
  return "";
}

export function maskCnPhone(phone: string): string {
  const normalized = normalizeCnPhoneInput(phone);
  if (!normalized) return phone;
  return `${normalized.slice(0, 3)}****${normalized.slice(-4)}`;
}

// ---- Bilingual Reader-aligned copy (zero edits to locales/*) --------------

export interface WallAuthCopy {
  badge: string;
  modeAriaLabel: string;
  signupTab: string;
  loginTab: string;
  leadSignupDomestic: string;
  leadSignupOverseas: string;
  leadLogin: string;
  leadBindPhone: string;
  activatedBadge: string;
  activatedOfflineNote: string;
  emailLabel: string;
  emailPlaceholder: string;
  loginIdDomesticLabel: string;
  loginIdDomesticPlaceholder: string;
  passwordSetLabel: string;
  passwordSetPlaceholder: string;
  passwordConfirmLabel: string;
  passwordConfirmPlaceholder: string;
  passwordLabel: string;
  passwordLoginPlaceholder: string;
  showPassword: string;
  hidePassword: string;
  optInLabel: string;
  nextBindPhone: string;
  checkingEmail: string;
  sendEmailOtp: string;
  sendingCode: string;
  step2CnPhoneMeta: string;
  step2EmailOtpMeta: (target: string) => string;
  backToEmailPassword: string;
  phoneLabel: string;
  phonePlaceholder: string;
  bindPhoneLabel: string;
  bindPhonePlaceholder: string;
  sendSmsCode: string;
  resendSmsCode: string;
  resendEmailCode: string;
  resendCooldown: (seconds: number) => string;
  smsSentHint: (target: string) => string;
  smsCodeLabel: string;
  emailCodeLabel: string;
  otpPlaceholder: string;
  completingSignup: string;
  completeSignup: string;
  verifyingCode: string;
  verifyEmailComplete: string;
  loggingIn: string;
  loginSubmit: string;
  bindPhoneMeta: string;
  bindPhoneBack: string;
  bindPhoneHint: string;
  bindingPhone: string;
  bindPhoneComplete: string;
  regionCurrentDomestic: string;
  regionCurrentOverseas: string;
  switchToOverseas: string;
  switchToDomestic: string;
  useBrowserSignIn: string;
  stepUpSignupNotice: string;
  stepUpLoginNotice: string;
  stepUpSignupAction: string;
  stepUpLoginAction: string;
  emailTakenAction: string;
  phoneTakenAction: string;
  retryDomesticAction: string;
  retryOverseasAction: string;
  overseasEmailSwitchAction: string;
  errors: Record<string, string>;
  defaultError: string;
}

const ZH_COPY: WallAuthCopy = {
  badge: "AIKDNA ID",
  modeAriaLabel: "认证方式",
  signupTab: "免费注册",
  loginTab: "登录",
  leadSignupDomestic: "先填写邮箱和密码，下一步用短信验证码绑定手机号。",
  leadSignupOverseas: "先填写邮箱和密码，下一步输入邮件里的验证码。",
  leadLogin: "使用你的 AIKDNA ID 登录。",
  leadBindPhone: "绑定中国大陆手机号（短信验证）即可完成登录。",
  activatedBadge: "AIKDNA ID 已激活",
  activatedOfflineNote: "本机已完成激活，支持离线永久使用。",
  emailLabel: "电子邮箱",
  emailPlaceholder: "name@example.com",
  loginIdDomesticLabel: "电子邮箱或已绑手机号",
  loginIdDomesticPlaceholder: "name@example.com 或 11 位手机号",
  passwordSetLabel: "设置密码",
  passwordSetPlaceholder: "8–32 位字符",
  passwordConfirmLabel: "确认密码",
  passwordConfirmPlaceholder: "再次输入密码",
  passwordLabel: "密码",
  passwordLoginPlaceholder: "输入 AIKDNA ID 密码",
  showPassword: "显示密码",
  hidePassword: "隐藏密码",
  optInLabel: "接收产品更新邮件（可选，可随时退订）",
  nextBindPhone: "下一步：手机号绑定",
  checkingEmail: "正在校验邮箱…",
  sendEmailOtp: "发送 6 位邮箱验证码",
  sendingCode: "正在发送验证码…",
  step2CnPhoneMeta: "第 2/2 步 · 手机号绑定（短信验证）",
  step2EmailOtpMeta: (target) => `第 2/2 步 · 6 位验证码已发送至 ${target}`,
  backToEmailPassword: "返回修改邮箱密码",
  phoneLabel: "手机号",
  phonePlaceholder: "11 位手机号",
  bindPhoneLabel: "中国大陆手机号（+86 手机号绑定）",
  bindPhonePlaceholder: "11 位中国大陆手机号",
  sendSmsCode: "获取短信验证码",
  resendSmsCode: "重新获取验证码",
  resendEmailCode: "重新发送验证码",
  resendCooldown: (seconds) => `${seconds} 秒后重发`,
  smsSentHint: (target) => `短信验证码已发送至 ${target}`,
  smsCodeLabel: "6 位短信验证码",
  emailCodeLabel: "6 位数字验证码",
  otpPlaceholder: "000000",
  completingSignup: "正在完成注册…",
  completeSignup: "完成注册并进入 Work",
  verifyingCode: "正在核验验证码…",
  verifyEmailComplete: "验证邮箱并进入 Work",
  loggingIn: "正在登录…",
  loginSubmit: "登录并进入 Work",
  bindPhoneMeta: "手机号绑定 · 短信验证",
  bindPhoneBack: "返回切换账号",
  bindPhoneHint: "绑定中国大陆手机号（短信验证）即可完成登录。",
  bindingPhone: "正在绑定并登录…",
  bindPhoneComplete: "完成手机号绑定并登录",
  regionCurrentDomestic: "当前服务区：中国内地服务（.cn）",
  regionCurrentOverseas: "当前服务区：国际服务（.com）",
  switchToOverseas: "切换到国际服务",
  switchToDomestic: "切换到中国内地服务",
  useBrowserSignIn: "改用浏览器登录",
  stepUpSignupNotice: "此操作需要人机验证，请在浏览器中完成验证并继续注册。",
  stepUpLoginNotice: "此操作需要人机验证，请在浏览器中完成验证和登录。",
  stepUpSignupAction: "在浏览器中继续注册",
  stepUpLoginAction: "在浏览器中继续登录",
  emailTakenAction: "该邮箱已注册，点此直接密码登录",
  phoneTakenAction: "该手机号已绑定，点此用手机号密码登录",
  retryDomesticAction: "账号注册于中国内地服务？切换并重试",
  retryOverseasAction: "账号注册于国际服务？切换并重试",
  overseasEmailSwitchAction: "国际服务不支持手机号登录，点此切换并用邮箱登录",
  errors: {
    email_invalid: "请输入有效的电子邮箱地址。",
    phone_invalid: "请输入有效的 11 位中国大陆手机号。",
    identifier_invalid: "请输入有效的电子邮箱或 11 位中国大陆手机号。",
    overseas_email_only: "国际服务仅支持电子邮箱登录，请输入注册时的邮箱。",
    password_invalid: "请输入 8–32 位密码。",
    password_bytes_too_long: "含中文或特殊符号的密码过长，请适当缩短后重试。",
    password_mismatch: "两次输入的密码不一致，请核对后重试。",
    credentials_invalid: "账号或密码不正确，请核对后重试。",
    email_taken: "该邮箱已注册 AIKDNA ID，请切换至“登录”。",
    phone_taken: "该手机号已绑定其他 AIKDNA ID，请更换手机号或直接用该手机号密码登录。",
    otp_invalid: "验证码有误或已过期，请核对后重试。",
    rate_limited: "操作过于频繁，请稍后重试。",
    email_not_confirmed: "该邮箱尚未完成验证，请通过免费注册重新获取邮箱验证码。",
    phone_binding_required: "请先完成手机号绑定（中国大陆短信验证），再继续登录。",
    password_signup_required: "请设置密码并完成验证码核验以完成注册。",
    network_error: "暂时无法连接账号服务，请检查网络后重试。",
    service_unavailable: "账号服务暂时不可用，请稍后重试。",
    step_up_required: "此操作需要人机验证。",
  },
  defaultError: "账号操作未完成，请重试。",
};

const EN_COPY: WallAuthCopy = {
  badge: "AIKDNA ID",
  modeAriaLabel: "Authentication mode",
  signupTab: "Free Sign Up",
  loginTab: "Sign in",
  leadSignupDomestic: "Enter your email and password, then verify your mobile number by SMS.",
  leadSignupOverseas: "Enter your email and password, then enter the code sent to your email.",
  leadLogin: "Sign in with your AIKDNA ID.",
  leadBindPhone: "Bind a Mainland China mobile number (via SMS verification) to finish signing in.",
  activatedBadge: "AIKDNA ID activated",
  activatedOfflineNote: "Activated on this device for permanent offline use.",
  emailLabel: "Email address",
  emailPlaceholder: "name@example.com",
  loginIdDomesticLabel: "Email or bound Mainland mobile number",
  loginIdDomesticPlaceholder: "name@example.com or 11-digit mobile number",
  passwordSetLabel: "Set password",
  passwordSetPlaceholder: "8–32 characters",
  passwordConfirmLabel: "Confirm password",
  passwordConfirmPlaceholder: "Re-enter password",
  passwordLabel: "Password",
  passwordLoginPlaceholder: "Enter your AIKDNA ID password",
  showPassword: "Show password",
  hidePassword: "Hide password",
  optInLabel: "Receive product update emails (optional, unsubscribe anytime)",
  nextBindPhone: "Next: Mobile number binding",
  checkingEmail: "Checking email…",
  sendEmailOtp: "Send 6-digit email code",
  sendingCode: "Sending verification code…",
  step2CnPhoneMeta: "Step 2/2 · Mobile number binding (SMS verification)",
  step2EmailOtpMeta: (target) => `Step 2/2 · 6-digit code sent to ${target}`,
  backToEmailPassword: "Back to email & password",
  phoneLabel: "Mobile number",
  phonePlaceholder: "11-digit mobile number",
  bindPhoneLabel: "Mainland China mobile (+86 mobile binding)",
  bindPhonePlaceholder: "11-digit Mainland mobile number",
  sendSmsCode: "Send SMS code",
  resendSmsCode: "Resend SMS code",
  resendEmailCode: "Resend code",
  resendCooldown: (seconds) => `Resend in ${seconds}s`,
  smsSentHint: (target) => `SMS code sent to ${target}`,
  smsCodeLabel: "6-digit SMS code",
  emailCodeLabel: "6-digit verification code",
  otpPlaceholder: "000000",
  completingSignup: "Completing sign-up…",
  completeSignup: "Complete sign-up & open Work",
  verifyingCode: "Verifying code…",
  verifyEmailComplete: "Verify email & open Work",
  loggingIn: "Signing in…",
  loginSubmit: "Sign in & open Work",
  bindPhoneMeta: "Mobile number binding · SMS verification",
  bindPhoneBack: "Switch account",
  bindPhoneHint: "Bind a Mainland China mobile number (via SMS verification) to finish signing in.",
  bindingPhone: "Binding & signing in…",
  bindPhoneComplete: "Complete mobile binding & sign in",
  regionCurrentDomestic: "Service region: Mainland China (.cn)",
  regionCurrentOverseas: "Service region: Global (.com)",
  switchToOverseas: "Switch to global service",
  switchToDomestic: "Switch to Mainland China service",
  useBrowserSignIn: "Sign in in browser instead",
  stepUpSignupNotice: "Human verification is required. Continue verification and sign-up in your browser.",
  stepUpLoginNotice: "Human verification is required. Complete verification and sign in in your browser.",
  stepUpSignupAction: "Continue registration in browser",
  stepUpLoginAction: "Continue sign-in in browser",
  emailTakenAction: "Already registered? Click to sign in with password",
  phoneTakenAction: "Already bound? Click to sign in with mobile & password",
  retryDomesticAction: "Registered in Mainland China? Switch & retry",
  retryOverseasAction: "Registered on global service? Switch & retry",
  overseasEmailSwitchAction: "Global service uses email sign-in — switch & enter your email",
  errors: {
    email_invalid: "Please enter a valid email address.",
    phone_invalid: "Please enter a valid 11-digit Mainland China mobile number.",
    identifier_invalid: "Please enter a valid email address or 11-digit Mainland mobile number.",
    overseas_email_only: "Global service only supports email sign-in. Enter the email you registered with.",
    password_invalid: "Enter a password of 8–32 characters.",
    password_bytes_too_long: "Password is too long when using non-ASCII characters or symbols. Please shorten it and try again.",
    password_mismatch: "Passwords do not match. Please check and try again.",
    credentials_invalid: "Incorrect account or password. Please check and try again.",
    email_taken: "This email is already registered with AIKDNA ID. Please switch to Sign in.",
    phone_taken: "This mobile number is already bound to another AIKDNA ID. Use another number or sign in with password.",
    otp_invalid: "The verification code is invalid or expired. Please check and try again.",
    rate_limited: "Too many attempts. Please wait a moment and try again.",
    email_not_confirmed: "This email is not yet verified. Please request a verification code via Free Sign Up.",
    phone_binding_required: "Please complete mobile number binding (via Mainland SMS verification) before signing in.",
    password_signup_required: "Please set a password and complete verification to finish signing up.",
    network_error: "Unable to reach the account service. Check your connection and try again.",
    service_unavailable: "The account service is temporarily unavailable. Please try again later.",
    step_up_required: "Human verification is required.",
  },
  defaultError: "Account action could not be completed. Please try again.",
};

export function getWallAuthCopy(lang: "zh" | "en"): WallAuthCopy {
  return lang === "en" ? EN_COPY : ZH_COPY;
}

export function formatWallAuthError(
  lang: "zh" | "en",
  code: string,
  fallbackMessage?: string,
): string {
  const copy = getWallAuthCopy(lang);
  const normalized = normalizeAuthErrorCode(code);
  if (normalized && Object.prototype.hasOwnProperty.call(copy.errors, normalized)) {
    return copy.errors[normalized];
  }
  if (fallbackMessage && fallbackMessage.trim()) {
    return fallbackMessage.trim();
  }
  return copy.defaultError;
}
