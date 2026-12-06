import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import {
  WALL_CHANGED,
  wallCancel,
  wallLogin,
  wallRefresh,
  wallStatus,
  type AccountRegion,
  type WallAttempt,
  type WallStatus,
} from "../api";
import {
  formatWallAuthError,
  getWallAuthCopy,
  isActivatedWallStatus,
  isPhoneBindingRequired,
  isStepUpRequired,
  isValidEmailInput,
  maskCnPhone,
  normalizeAuthErrorCode,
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
  type NativeWallStatus,
  type RegionResolutionSource,
  type WallAuthResult,
} from "../api/wallAuth";
import { setLanguage } from "../i18n";
import { AccountBrowserLink } from "./AccountBrowserLink";
import { Spinner } from "./AutomationQuickstart";
import "./AccountSignIn.css";

type AuthMode = "signup" | "login";
type AuthStep = "step1" | "cn_phone" | "email_otp" | "bind_phone";

const REGION_STORAGE_KEY = "kdna-account-region";

function readSavedRegion(): AccountRegion | null {
  try {
    const saved = localStorage.getItem(REGION_STORAGE_KEY);
    return saved === "domestic" || saved === "overseas" ? saved : null;
  } catch {
    return null;
  }
}

function writeSavedRegion(region: AccountRegion): void {
  try {
    localStorage.setItem(REGION_STORAGE_KEY, region);
  } catch {
    /* session selection still works when storage is restricted */
  }
}

function checkOnReturn(check: () => void) {
  const visible = () => {
    if (!document.hidden) check();
  };
  window.addEventListener("focus", check);
  document.addEventListener("visibilitychange", visible);
  return () => {
    window.removeEventListener("focus", check);
    document.removeEventListener("visibilitychange", visible);
  };
}

function PasswordEyeIcon({ revealed }: { revealed: boolean }) {
  if (revealed) {
    return (
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <path d="M1.5 12C3.2 8.1 7.3 5.2 12 5.2s8.8 2.9 10.5 6.8c-1.7 3.9-5.8 6.8-10.5 6.8S3.2 15.9 1.5 12z" />
        <circle cx="12" cy="12" r="3" />
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M3 3l18 18" />
      <path d="M10.58 10.58a2 2 0 0 0 2.84 2.84" />
      <path d="M9.88 5.3A10.4 10.4 0 0 1 12 5.2c4.7 0 8.8 2.9 10.5 6.8a11.6 11.6 0 0 1-3.95 4.88" />
      <path d="M6.61 6.66A11.7 11.7 0 0 0 1.5 12c1.7 3.9 5.8 6.8 10.5 6.8 1.78 0 3.46-.39 4.97-1.08" />
    </svg>
  );
}

/** Native AIKDNA ID registration & sign-in (aligned with KDNA Reader) with
 *  automatic 428 / manual browser PKCE fallback and cancellable session polling. */
export function AccountSignIn({
  onSignedIn,
  testId = "wall-signin",
  disabled = false,
  recoverExistingSession = false,
  initialMode = "signup",
  cloudSignInEnabled = true,
  accountBase,
  accountUrls,
  renderEntry,
  onDialogClosed,
}: {
  onSignedIn: (status: WallStatus) => void;
  testId?: string;
  disabled?: boolean;
  recoverExistingSession?: boolean;
  initialMode?: AuthMode;
  cloudSignInEnabled?: boolean;
  accountBase?: string;
  accountUrls?: { domestic?: string; overseas?: string };
  renderEntry?: (open: (mode: AuthMode) => void) => ReactNode;
  onDialogClosed?: () => void;
}) {
  const { t, i18n } = useTranslation();
  const lang: "zh" | "en" = i18n.language === "en" ? "en" : "zh";
  const copy = getWallAuthCopy(lang);
  const uid = useId();
  const [resolvedAccountBase, setResolvedAccountBase] = useState(accountBase || "");
  const [resolvedAccountUrls, setResolvedAccountUrls] = useState<{ domestic?: string; overseas?: string }>(
    accountUrls || {},
  );

  // ---- region state (auto IP resolution + one-click manual switch) ----------
  const [region, setRegion] = useState<AccountRegion>(() => readSavedRegion() ?? "overseas");
  const [regionSource, setRegionSource] = useState<RegionResolutionSource | "manual" | "pending">("pending");
  const manualRegionRef = useRef(false);

  // ---- native form state ----------------------------------------------------
  const [mode, setMode] = useState<AuthMode>(initialMode);
  const [step, setStep] = useState<AuthStep>("step1");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [passwordConfirm, setPasswordConfirm] = useState("");
  const [optIn, setOptIn] = useState(false);
  const [loginIdentifier, setLoginIdentifier] = useState("");
  const [loginPassword, setLoginPassword] = useState("");
  const [phone, setPhone] = useState("");
  const [otpCode, setOtpCode] = useState("");
  const [codeSent, setCodeSent] = useState(false);
  const [maskedTarget, setMaskedTarget] = useState("");
  const [challengeToken, setChallengeToken] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [showPasswordConfirm, setShowPasswordConfirm] = useState(false);
  const [showLoginPassword, setShowLoginPassword] = useState(false);
  const [cooldownSeconds, setCooldownSeconds] = useState(0);
  const [sending, setSending] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [errorCode, setErrorCode] = useState("");
  const [errorMessage, setErrorMessage] = useState("");
  const [stepUpRequired, setStepUpRequired] = useState(false);

  // ---- browser PKCE fallback state ------------------------------------------
  const [attempt, setAttempt] = useState<WallAttempt | null>(null);
  const [startingBrowser, setStartingBrowser] = useState(false);
  const [slow, setSlow] = useState(false);
  const [browserError, setBrowserError] = useState("");
  const [dialogRequested, setDialogRequested] = useState(false);
  const dialogRef = useRef<HTMLDialogElement>(null);

  const generation = useRef(0);
  const alive = useRef(false);
  const hasPendingAttemptRef = useRef(false);
  hasPendingAttemptRef.current = Boolean(attempt) || startingBrowser;
  const callback = useRef(onSignedIn);
  callback.current = onSignedIn;

  const emailRef = useRef<HTMLInputElement>(null);
  const passwordRef = useRef<HTMLInputElement>(null);
  const passwordConfirmRef = useRef<HTMLInputElement>(null);
  const phoneRef = useRef<HTMLInputElement>(null);
  const otpRef = useRef<HTMLInputElement>(null);
  const loginIdRef = useRef<HTMLInputElement>(null);
  const loginPwRef = useRef<HTMLInputElement>(null);

  const waitingBrowser = startingBrowser || Boolean(attempt);
  const busy = sending || submitting;
  const controlsDisabled = disabled || busy;
  const showDialog = Boolean(renderEntry) && (dialogRequested || waitingBrowser);
  const waitingInDialog = Boolean(renderEntry) && waitingBrowser;

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!showDialog || !dialog || dialog.open) return;
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
  }, [showDialog]);

  useEffect(() => {
    if (!showDialog || waitingBrowser || step !== "step1") return;
    (mode === "login" ? loginIdRef : emailRef).current?.focus();
  }, [mode, showDialog, step, waitingBrowser]);

  // ---- cooldown timer -------------------------------------------------------
  const cooldownActive = cooldownSeconds > 0;
  useEffect(() => {
    if (!cooldownActive) return;
    const timer = setInterval(() => {
      setCooldownSeconds((prev) => (prev > 1 ? prev - 1 : 0));
    }, 1000);
    return () => clearInterval(timer);
  }, [cooldownActive]);

  const startCooldown = useCallback((seconds?: number) => {
    const clamped = Math.max(0, Math.min(600, Math.floor(Number(seconds) || 0)));
    setCooldownSeconds(clamped);
  }, []);

  const clearErrors = useCallback(() => {
    setErrorCode("");
    setErrorMessage("");
    setBrowserError("");
  }, []);

  const clearSecrets = useCallback(() => {
    setPassword("");
    setPasswordConfirm("");
    setLoginPassword("");
    setOtpCode("");
    setChallengeToken("");
    setShowPassword(false);
    setShowPasswordConfirm(false);
    setShowLoginPassword(false);
  }, []);

  const initialLangRef = useRef<"zh" | "en">(lang);
  const regionProbeStartedRef = useRef(false);
  const shouldProbeRegion = cloudSignInEnabled && !disabled && (!renderEntry || showDialog);

  // ---- silent IP region auto-detection (only once auth dialog is open & enabled) --
  useEffect(() => {
    if (!shouldProbeRegion) {
      if (!cloudSignInEnabled) {
        setRegionSource((prev) => (prev === "pending" ? "fallback" : prev));
      }
      return;
    }
    if (regionProbeStartedRef.current) return;
    regionProbeStartedRef.current = true;
    const controller = new AbortController();
    let cancelled = false;
    let settled = false;
    void resolveAuthRegion({ signal: controller.signal, lang: initialLangRef.current }).then((result) => {
      settled = true;
      if (cancelled || !result) {
        if (!cancelled) setRegionSource((prev) => (prev === "pending" ? "fallback" : prev));
        return;
      }
      if (manualRegionRef.current || hasPendingAttemptRef.current) return;
      const saved = readSavedRegion();
      if (result.source === "ip" || result.source === "cache" || !saved) {
        setRegion(result.region);
        setRegionSource(result.source);
      } else {
        setRegionSource("fallback");
      }
    });
    return () => {
      cancelled = true;
      controller.abort();
      if (!settled) {
        regionProbeStartedRef.current = false;
      }
    };
  }, [shouldProbeRegion, cloudSignInEnabled]);

  // ---- cold session / pending browser attempt recovery ----------------------
  useEffect(() => {
    alive.current = true;
    const version = generation.current;
    const current = () => alive.current && version === generation.current;
    let reading = false;
    let recovered = false;
    const restore = async () => {
      if (!current() || reading || recovered) return;
      reading = true;
      try {
        const status = (await wallStatus().catch(() => null)) as NativeWallStatus | null;
        if (!current()) return;
        if (status?.account_base) setResolvedAccountBase(status.account_base);
        if (status?.account_urls) setResolvedAccountUrls(status.account_urls);
        if (recoverExistingSession && isActivatedWallStatus(status)) {
          recovered = true;
          callback.current(status as WallStatus);
        } else if (status?.attempt) {
          recovered = true;
          setAttempt(status.attempt);
          setRegion(status.attempt.region);
        }
      } finally {
        reading = false;
      }
    };
    void restore().then(async () => {
      if (!recoverExistingSession || !cloudSignInEnabled || !current() || recovered) return;
      await wallRefresh().catch(() => null);
      await restore();
    });
    const stopWatching = recoverExistingSession ? checkOnReturn(() => void restore()) : undefined;
    let reconnecting = false;
    const reconnect = async () => {
      if (!current() || !cloudSignInEnabled || recovered || reconnecting) return;
      reconnecting = true;
      try {
        await wallRefresh("reconnect").catch(() => null);
        await restore();
      } finally {
        reconnecting = false;
      }
    };
    const timer = recoverExistingSession ? setInterval(() => void restore(), 10_000) : undefined;
    const invalidate = () => {
      generation.current++;
    };
    if (recoverExistingSession) {
      window.addEventListener("online", reconnect);
      window.addEventListener(WALL_CHANGED, invalidate);
    }
    return () => {
      alive.current = false;
      generation.current++;
      stopWatching?.();
      clearInterval(timer);
      if (recoverExistingSession) {
        window.removeEventListener("online", reconnect);
        window.removeEventListener(WALL_CHANGED, invalidate);
      }
    };
  }, [recoverExistingSession, cloudSignInEnabled]);

  // ---- browser PKCE fallback lifecycle (428 step-up or user opt-in) ---------
  const cancelBrowserSignIn = useCallback(async () => {
    const version = ++generation.current;
    setStartingBrowser(false);
    setSlow(false);
    const previous = attempt;
    setAttempt(null);
    const result = await wallCancel(previous?.attempt_id).catch(() => null);
    if (alive.current && version === generation.current && !result?.ok) {
      setBrowserError(t("wall.cancelFailed"));
    }
  }, [attempt, t]);

  const startBrowserSignIn = useCallback(
    async (targetRegion: AccountRegion = region, targetMode: AuthMode = "login") => {
      const version = ++generation.current;
      setStartingBrowser(true);
      setSlow(false);
      setBrowserError("");
      setAttempt(null);
      const timeout = setTimeout(() => {
        if (alive.current && version === generation.current) {
          generation.current++;
          setStartingBrowser(false);
          setBrowserError(t("wall.startFailed"));
          void wallCancel().catch(() => {});
        }
      }, 20_000);
      try {
        const out = await (targetRegion === "overseas" && targetMode === "signup"
          ? wallLogin(targetRegion, lang, "signup")
          : wallLogin(targetRegion, lang));
        if (!alive.current || version !== generation.current) return;
        if (!out?.ok) {
          setStartingBrowser(false);
          setBrowserError(t("wall.startFailed"));
          return;
        }
        setAttempt({
          attempt_id: out.attempt_id || "",
          region: targetRegion,
          lang,
          authorize_url: out.authorize_url || "",
          expires_at: Date.now() / 1000 + 600,
        });
        setStartingBrowser(false);
      } catch {
        if (alive.current && version === generation.current) {
          setStartingBrowser(false);
          setBrowserError(t("wall.startFailed"));
        }
      } finally {
        clearTimeout(timeout);
      }
    },
    [lang, region, t],
  );

  useEffect(() => {
    if (!waitingBrowser) {
      setSlow(false);
      return;
    }
    const timer = setTimeout(() => setSlow(true), 60_000);
    return () => clearTimeout(timer);
  }, [waitingBrowser, attempt?.attempt_id]);

  useEffect(() => {
    if (!attempt) return;
    const version = generation.current;
    let reading = false;
    let done = false;
    const current = () => !done && alive.current && version === generation.current;
    const check = async () => {
      if (reading || !current()) return;
      reading = true;
      try {
        const s = (await wallStatus()) as NativeWallStatus | null;
        if (!current()) return;
        if (isActivatedWallStatus(s)) {
          done = true;
          setAttempt(null);
          setStepUpRequired(false);
          clearSecrets();
          callback.current(s as WallStatus);
        } else if (
          s &&
          !s.vault_unavailable &&
          Object.prototype.hasOwnProperty.call(s, "attempt") &&
          !s.attempt
        ) {
          done = true;
          setAttempt(null);
          setBrowserError(t("wall.attemptEnded"));
        }
      } catch {
        /* preserve a pending flow through a transient status read */
      } finally {
        reading = false;
      }
    };
    const timer = setInterval(() => void check(), 1200);
    const stopWatching = checkOnReturn(() => void check());
    return () => {
      done = true;
      clearInterval(timer);
      stopWatching();
    };
  }, [attempt, clearSecrets, t]);

  // ---- common completion / step-up helpers ----------------------------------
  const finishNativeAuth = useCallback(
    async (resultStatus?: NativeWallStatus) => {
      if (isActivatedWallStatus(resultStatus)) {
        clearSecrets();
        setStepUpRequired(false);
        clearErrors();
        callback.current(resultStatus as WallStatus);
        return;
      }
      const latest = (await wallStatus().catch(() => null)) as NativeWallStatus | null;
      if (!alive.current) return;
      if (isActivatedWallStatus(latest)) {
        clearSecrets();
        setStepUpRequired(false);
        clearErrors();
        callback.current(latest as WallStatus);
        return;
      }
      if (resultStatus?.signed_in === true && !resultStatus.vault_unavailable) {
        clearSecrets();
        setStepUpRequired(false);
        clearErrors();
        callback.current({
          ...resultStatus,
          enabled: typeof resultStatus.enabled === "boolean" ? resultStatus.enabled : true,
        } as WallStatus);
        return;
      }
      setErrorCode("network_error");
      setErrorMessage("");
    },
    [clearErrors, clearSecrets],
  );

  const handleNativeFailure = useCallback(
    (result: WallAuthResult, activeRegion: AccountRegion) => {
      if (result.ok) return;
      if (result.code === "aborted") return;
      if (isStepUpRequired(result)) {
        setStepUpRequired(true);
        setErrorCode("");
        setErrorMessage("");
        void startBrowserSignIn(activeRegion, mode);
        return;
      }
      setStepUpRequired(false);
      setErrorCode(normalizeAuthErrorCode(result.code) || "request_failed");
      setErrorMessage(result.message || "");
    },
    [mode, startBrowserSignIn],
  );

  // ---- mode & region switches -----------------------------------------------
  const switchMode = (nextMode: AuthMode) => {
    if (controlsDisabled) return;
    if (nextMode === "login" && !loginIdentifier.trim() && email.trim()) {
      setLoginIdentifier(email.trim());
    }
    setMode(nextMode);
    setStep("step1");
    setPassword("");
    setPasswordConfirm("");
    setLoginPassword("");
    setOtpCode("");
    setCodeSent(false);
    setMaskedTarget("");
    setChallengeToken("");
    setShowPassword(false);
    setShowPasswordConfirm(false);
    setShowLoginPassword(false);
    setCooldownSeconds(0);
    setStepUpRequired(false);
    clearErrors();
  };

  const switchRegion = (nextRegion: AccountRegion) => {
    if (controlsDisabled || waitingBrowser) return;
    manualRegionRef.current = true;
    setRegion(nextRegion);
    setRegionSource("manual");
    writeSavedRegion(nextRegion);
    setStep("step1");
    setOtpCode("");
    setCodeSent(false);
    setMaskedTarget("");
    setChallengeToken("");
    setCooldownSeconds(0);
    setStepUpRequired(false);
    clearErrors();
  };

  // ---- signup step 1 validation & submission --------------------------------
  const validateSignupStep1 = (): { email: string; password: string } | null => {
    const trimmedEmail = email.trim();
    if (!isValidEmailInput(trimmedEmail)) {
      setErrorCode("email_invalid");
      setErrorMessage("");
      emailRef.current?.focus();
      return null;
    }
    const pwErr = validateSignupPassword(password);
    if (pwErr) {
      setErrorCode(pwErr);
      setErrorMessage("");
      passwordRef.current?.focus();
      return null;
    }
    if (password !== passwordConfirm) {
      setErrorCode("password_mismatch");
      setErrorMessage("");
      passwordConfirmRef.current?.focus();
      return null;
    }
    setEmail(trimmedEmail);
    return { email: trimmedEmail, password };
  };

  const handleDomesticPrecheck = async () => {
    if (controlsDisabled) return;
    const valid = validateSignupStep1();
    if (!valid) return;
    setShowPassword(false);
    setShowPasswordConfirm(false);
    setStepUpRequired(false);
    clearErrors();
    setSending(true);
    const res = await wallRegisterPrecheck({
      region: "domestic",
      email: valid.email,
      password: valid.password,
      marketing_opt_in: optIn,
      lang,
    });
    if (!alive.current) return;
    setSending(false);
    if (res.ok) {
      setStep("cn_phone");
      setCodeSent(false);
      setMaskedTarget("");
      setOtpCode("");
      setTimeout(() => phoneRef.current?.focus(), 0);
      return;
    }
    handleNativeFailure(res, "domestic");
  };

  const handleOverseasSendEmailOtp = async (resend = false) => {
    if (controlsDisabled || cooldownSeconds > 0) return;
    let targetEmail = email.trim();
    const targetPassword = password;
    if (!resend) {
      const valid = validateSignupStep1();
      if (!valid) return;
      targetEmail = valid.email;
    } else {
      const pwErr = validateSignupPassword(targetPassword);
      if (!isValidEmailInput(targetEmail) || pwErr) {
        setStep("step1");
        setErrorCode(pwErr || "email_invalid");
        setErrorMessage("");
        return;
      }
    }
    setShowPassword(false);
    setShowPasswordConfirm(false);
    setStepUpRequired(false);
    clearErrors();
    setSending(true);
    const res = await wallRegisterEmailOtpSend({
      region: "overseas",
      email: targetEmail,
      password: targetPassword,
      marketing_opt_in: optIn,
      lang,
    });
    if (!alive.current) return;
    setSending(false);
    if (res.ok) {
      setStep("email_otp");
      setCodeSent(true);
      setMaskedTarget(res.target_masked || res.email_masked || targetEmail);
      startCooldown(res.cooldown_seconds ?? 45);
      setTimeout(() => otpRef.current?.focus(), 0);
      return;
    }
    handleNativeFailure(res, "overseas");
  };

  const handleDomesticSendPhoneOtp = async () => {
    if (controlsDisabled || cooldownSeconds > 0) return;
    const trimmedEmail = email.trim();
    const pwErr = validateSignupPassword(password);
    if (!isValidEmailInput(trimmedEmail) || pwErr) {
      setStep("step1");
      setErrorCode(pwErr || "email_invalid");
      setErrorMessage("");
      return;
    }
    const normalized = normalizeCnPhoneInput(phone);
    if (!normalized) {
      setErrorCode("phone_invalid");
      setErrorMessage("");
      phoneRef.current?.focus();
      return;
    }
    setPhone(normalized);
    setStepUpRequired(false);
    clearErrors();
    setSending(true);
    const res = await wallRegisterPhoneOtpSend({
      region: "domestic",
      email: trimmedEmail,
      phone: normalized,
      lang,
    });
    if (!alive.current) return;
    setSending(false);
    if (res.ok) {
      setCodeSent(true);
      setMaskedTarget(res.target_masked || res.phone_masked || maskCnPhone(normalized));
      startCooldown(res.cooldown_seconds ?? 60);
      setTimeout(() => otpRef.current?.focus(), 0);
      return;
    }
    handleNativeFailure(res, "domestic");
  };

  const handleRegisterComplete = async () => {
    if (controlsDisabled) return;
    const digits = otpCode.replace(/\D+/g, "").slice(0, 6);
    if (digits.length !== 6) {
      setErrorCode("otp_invalid");
      setErrorMessage("");
      otpRef.current?.focus();
      return;
    }
    const trimmedEmail = email.trim();
    const pwErr = validateSignupPassword(password);
    if (!isValidEmailInput(trimmedEmail) || pwErr) {
      setStep("step1");
      setErrorCode(pwErr || "email_invalid");
      setErrorMessage("");
      return;
    }
    let normalizedPhone: string | undefined;
    if (region === "domestic") {
      const checked = normalizeCnPhoneInput(phone);
      if (!checked) {
        setErrorCode("phone_invalid");
        setErrorMessage("");
        phoneRef.current?.focus();
        return;
      }
      normalizedPhone = checked;
    }
    setStepUpRequired(false);
    clearErrors();
    setSubmitting(true);
    const res = await wallRegisterComplete({
      region,
      email: trimmedEmail,
      password,
      code: digits,
      phone: normalizedPhone,
      marketing_opt_in: optIn,
      lang,
    });
    if (!alive.current) return;
    setSubmitting(false);
    if (res.ok) {
      await finishNativeAuth(res.status);
      return;
    }
    handleNativeFailure(res, region);
  };

  // ---- password login & 403 bind-phone flow ---------------------------------
  const runPasswordLogin = async (overrideRegion?: AccountRegion) => {
    if (controlsDisabled) return;
    let targetRegion = overrideRegion ?? region;
    const rawId = loginIdentifier.trim();
    const cnPhone = normalizeCnPhoneInput(rawId);
    let identifier = "";

    if (cnPhone && (targetRegion === "domestic" || (!overrideRegion && !manualRegionRef.current))) {
      targetRegion = "domestic";
      if (region !== "domestic") setRegion("domestic");
      identifier = cnPhone;
    } else if (targetRegion === "domestic") {
      if (isValidEmailInput(rawId)) identifier = rawId;
      else {
        setErrorCode("identifier_invalid");
        setErrorMessage("");
        loginIdRef.current?.focus();
        return;
      }
    } else {
      if (isValidEmailInput(rawId)) identifier = rawId;
      else {
        setErrorCode(cnPhone ? "overseas_email_only" : "email_invalid");
        setErrorMessage("");
        loginIdRef.current?.focus();
        return;
      }
    }

    if (!loginPassword || loginPassword.length > 128 || /[\u0000-\u001f\u007f]/.test(loginPassword)) {
      setErrorCode("credentials_invalid");
      setErrorMessage("");
      loginPwRef.current?.focus();
      return;
    }

    setShowLoginPassword(false);
    setLoginIdentifier(identifier);
    setStepUpRequired(false);
    clearErrors();
    setSubmitting(true);
    const res = await wallPasswordLogin({
      region: targetRegion,
      identifier,
      password: loginPassword,
      lang,
    });
    if (!alive.current) return;
    setSubmitting(false);
    if (res.ok) {
      await finishNativeAuth(res.status);
      return;
    }
    if (isPhoneBindingRequired(res)) {
      setChallengeToken(res.challenge_token || "");
      setStep("bind_phone");
      setCodeSent(false);
      setMaskedTarget("");
      setOtpCode("");
      setErrorCode("");
      setErrorMessage("");
      setTimeout(() => phoneRef.current?.focus(), 0);
      return;
    }
    handleNativeFailure(res, targetRegion);
  };

  const handleBindPhoneSend = async () => {
    if (controlsDisabled || cooldownSeconds > 0) return;
    const normalized = normalizeCnPhoneInput(phone);
    if (!normalized) {
      setErrorCode("phone_invalid");
      setErrorMessage("");
      phoneRef.current?.focus();
      return;
    }
    setPhone(normalized);
    setStepUpRequired(false);
    clearErrors();
    setSending(true);
    const res = await wallBindPhoneSend({
      region: "domestic",
      email: loginIdentifier.trim() || undefined,
      password: loginPassword || undefined,
      phone: normalized,
      challenge_token: challengeToken || undefined,
      lang,
    });
    if (!alive.current) return;
    setSending(false);
    if (res.ok) {
      setCodeSent(true);
      setMaskedTarget(res.target_masked || res.phone_masked || maskCnPhone(normalized));
      startCooldown(res.cooldown_seconds ?? 60);
      setTimeout(() => otpRef.current?.focus(), 0);
      return;
    }
    handleNativeFailure(res, "domestic");
  };

  const handleBindPhoneComplete = async () => {
    if (controlsDisabled) return;
    const digits = otpCode.replace(/\D+/g, "").slice(0, 6);
    if (digits.length !== 6) {
      setErrorCode("otp_invalid");
      setErrorMessage("");
      otpRef.current?.focus();
      return;
    }
    const normalized = normalizeCnPhoneInput(phone);
    if (!normalized) {
      setErrorCode("phone_invalid");
      setErrorMessage("");
      phoneRef.current?.focus();
      return;
    }
    setStepUpRequired(false);
    clearErrors();
    setSubmitting(true);
    const res = await wallBindPhoneComplete({
      region: "domestic",
      email: loginIdentifier.trim() || undefined,
      password: loginPassword || undefined,
      phone: normalized,
      code: digits,
      challenge_token: challengeToken || undefined,
      lang,
    });
    if (!alive.current) return;
    setSubmitting(false);
    if (res.ok) {
      await finishNativeAuth(res.status);
      return;
    }
    handleNativeFailure(res, "domestic");
  };

  // ---- derived presentation helpers -----------------------------------------
  const isDomestic = region === "domestic";
  const altRegion: AccountRegion = isDomestic ? "overseas" : "domestic";
  const effectiveUrls = accountUrls || resolvedAccountUrls;
  const effectiveBase = accountBase || resolvedAccountBase;
  const site = (
    (isDomestic ? effectiveUrls?.domestic : effectiveUrls?.overseas) ||
    effectiveBase ||
    ""
  ).replace(/\/+$/, "");
  const sitePrefix = !isDomestic && lang === "zh" ? "/zh" : "";

  const leadText =
    step === "bind_phone"
      ? copy.leadBindPhone
      : mode === "login"
        ? copy.leadLogin
        : isDomestic
          ? copy.leadSignupDomestic
          : copy.leadSignupOverseas;

  const formattedError =
    browserError || (errorCode ? formatWallAuthError(lang, errorCode, errorMessage) : "");
  const loginHasCnPhone = Boolean(normalizeCnPhoneInput(loginIdentifier));
  const showCrossRegionRetry =
    mode === "login" && step === "step1" && errorCode === "credentials_invalid";

  const smsButtonLabel = sending
    ? copy.sendingCode
    : cooldownSeconds > 0
      ? copy.resendCooldown(cooldownSeconds)
      : codeSent
        ? copy.resendSmsCode
        : copy.sendSmsCode;

  const resendEmailLabel = sending
    ? copy.sendingCode
    : cooldownSeconds > 0
      ? copy.resendCooldown(cooldownSeconds)
      : copy.resendEmailCode;

  const langId = `${uid}-lang`;
  const emailId = `${uid}-email`;
  const pwId = `${uid}-pw`;
  const pwConfirmId = `${uid}-pw-confirm`;
  const optInId = `${uid}-opt-in`;
  const phoneId = `${uid}-phone`;
  const otpId = `${uid}-otp`;
  const loginIdInputId = `${uid}-login-id`;
  const loginPwInputId = `${uid}-login-pw`;
  const languagePicker = <label className="account-signin-lang" htmlFor={langId}>
    <span>{t("wall.language")}</span>
    <select id={langId} value={lang} disabled={controlsDisabled || waitingBrowser}
      onChange={(event) => setLanguage(event.target.value as "zh" | "en")}>
      <option value="zh">简体中文</option>
      <option value="en">English</option>{/* i18n-ok: language autonyms */}
    </select>
  </label>;
  const browserAction = <button type="button" className="account-signin-secondary-btn"
    disabled={(waitingBrowser && !slow) || disabled || busy} data-testid={`${testId}-browser`}
    onClick={() => void startBrowserSignIn(region, stepUpRequired ? mode : undefined)}>
    {waitingBrowser && !slow ? <><Spinner /><span>{t("wall.waiting")}</span></> :
      slow ? t("wall.signIn") : copy.useBrowserSignIn}
  </button>;
  const legalLinks = <span className="account-signin-footer-links">
    <AccountBrowserLink href={`${site}${sitePrefix}/terms?lang=${lang}`} destination="terms" region={region} lang={lang}>
      {t("wall.terms")}
    </AccountBrowserLink>
    <span aria-hidden="true">·</span>
    <AccountBrowserLink href={`${site}${sitePrefix}/privacy?lang=${lang}`} destination="privacy" region={region} lang={lang}>
      {t("wall.privacy")}
    </AccountBrowserLink>
  </span>;

  const card = (
    <div
      className="account-signin-card"
      data-region={region}
      data-region-source={regionSource}
      data-auth-mode={mode}
      data-auth-step={step}
    >
      {!waitingInDialog && <><div className="account-signin-head">
        <span className="account-signin-badge">{copy.badge}</span>
        {!renderEntry && languagePicker}
      </div>

      <div className="account-signin-tabs" role="group" aria-label={copy.modeAriaLabel}>
        <button
          type="button"
          className={`account-signin-tab${mode === "signup" ? " is-active" : ""}`}
          aria-pressed={mode === "signup"}
          disabled={controlsDisabled || waitingBrowser}
          data-testid="auth-tab-signup"
          onClick={() => switchMode("signup")}
        >
          {copy.signupTab}
        </button>
        <button
          type="button"
          className={`account-signin-tab${mode === "login" ? " is-active" : ""}`}
          aria-pressed={mode === "login"}
          disabled={controlsDisabled || waitingBrowser}
          data-testid="auth-tab-login"
          onClick={() => switchMode("login")}
        >
          {copy.loginTab}
        </button>
      </div>

      {(!renderEntry || step === "step1") && <p className="account-signin-lead">{leadText}</p>}</>}

      {/* ---- Signup: Step 1 (email + password + opt-in) ---- */}
      {mode === "signup" && step === "step1" && !waitingInDialog && (
        <form
          className="account-signin-form"
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            if (isDomestic) void handleDomesticPrecheck();
            else void handleOverseasSendEmailOtp(false);
          }}
        >
          <div className="account-signin-field">
            <label htmlFor={emailId}>{copy.emailLabel}</label>
            <input
              ref={emailRef}
              id={emailId}
              name="email"
              data-testid="auth-email"
              type="email"
              inputMode="email"
              autoComplete="email"
              spellCheck={false}
              autoCapitalize="none"
              autoCorrect="off"
              placeholder={copy.emailPlaceholder}
              value={email}
              disabled={controlsDisabled}
              onChange={(event) => {
                setEmail(event.target.value);
                if (errorCode) clearErrors();
              }}
            />
          </div>

          <div className="account-signin-pw-grid">
            <div className="account-signin-field">
              <label htmlFor={pwId}>{copy.passwordSetLabel}</label>
              <div className="account-signin-pw-wrap">
                <input
                  ref={passwordRef}
                  id={pwId}
                  name="new-password"
                  data-testid="auth-password"
                  type={showPassword ? "text" : "password"}
                  autoComplete="new-password"
                  minLength={8}
                  maxLength={32}
                  spellCheck={false}
                  autoCapitalize="none"
                  autoCorrect="off"
                  placeholder={copy.passwordSetPlaceholder}
                  value={password}
                  disabled={controlsDisabled}
                  onChange={(event) => {
                    setPassword(event.target.value);
                    if (errorCode) clearErrors();
                  }}
                />
                <button
                  type="button"
                  className="account-signin-eye"
                  aria-controls={pwId}
                  aria-pressed={showPassword}
                  aria-label={showPassword ? copy.hidePassword : copy.showPassword}
                  disabled={controlsDisabled}
                  onMouseDown={(event) => {
                    if (event.button === 0) event.preventDefault();
                  }}
                  onClick={() => setShowPassword((prev) => !prev)}
                >
                  <PasswordEyeIcon revealed={showPassword} />
                </button>
              </div>
            </div>

            <div className="account-signin-field">
              <label htmlFor={pwConfirmId}>{copy.passwordConfirmLabel}</label>
              <div className="account-signin-pw-wrap">
                <input
                  ref={passwordConfirmRef}
                  id={pwConfirmId}
                  name="confirm-password"
                  data-testid="auth-password-confirm"
                  type={showPasswordConfirm ? "text" : "password"}
                  autoComplete="new-password"
                  minLength={8}
                  maxLength={32}
                  spellCheck={false}
                  autoCapitalize="none"
                  autoCorrect="off"
                  placeholder={copy.passwordConfirmPlaceholder}
                  value={passwordConfirm}
                  disabled={controlsDisabled}
                  onChange={(event) => {
                    setPasswordConfirm(event.target.value);
                    if (errorCode) clearErrors();
                  }}
                />
                <button
                  type="button"
                  className="account-signin-eye"
                  aria-controls={pwConfirmId}
                  aria-pressed={showPasswordConfirm}
                  aria-label={showPasswordConfirm ? copy.hidePassword : copy.showPassword}
                  disabled={controlsDisabled}
                  onMouseDown={(event) => {
                    if (event.button === 0) event.preventDefault();
                  }}
                  onClick={() => setShowPasswordConfirm((prev) => !prev)}
                >
                  <PasswordEyeIcon revealed={showPasswordConfirm} />
                </button>
              </div>
            </div>
          </div>

          <label className="account-signin-optin" htmlFor={optInId}>
            <input
              id={optInId}
              data-testid="auth-opt-in"
              type="checkbox"
              checked={optIn}
              disabled={controlsDisabled}
              onChange={(event) => setOptIn(event.target.checked)}
            />
            <span>{copy.optInLabel}</span>
          </label>

          <button
            type="submit"
            className="account-signin-submit"
            disabled={controlsDisabled}
            data-testid={testId}
          >
            {sending ? (
              <>
                <Spinner />
                <span>{isDomestic ? copy.checkingEmail : copy.sendingCode}</span>
              </>
            ) : isDomestic ? (
              copy.nextBindPhone
            ) : (
              copy.sendEmailOtp
            )}
          </button>
        </form>
      )}

      {/* ---- Signup Domestic: Step 2 (+86 phone SMS OTP) ---- */}
      {mode === "signup" && isDomestic && step === "cn_phone" && !waitingInDialog && (
        <form
          className="account-signin-form"
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            void handleRegisterComplete();
          }}
        >
          <div className="account-signin-otp-meta">
            <span>{copy.step2CnPhoneMeta}</span>
            <button
              type="button"
              className="account-signin-link-btn"
              disabled={controlsDisabled}
              data-testid="auth-register-back"
              onClick={() => {
                setStep("step1");
                setOtpCode("");
                setCodeSent(false);
                setMaskedTarget("");
                setCooldownSeconds(0);
                setStepUpRequired(false);
                clearErrors();
              }}
            >
              {copy.backToEmailPassword}
            </button>
          </div>

          <div className="account-signin-field">
            <label htmlFor={phoneId}>{copy.phoneLabel}</label>
            <div className="account-signin-phone-row">
              <span className="account-signin-phone-prefix">+86</span>
              <input
                ref={phoneRef}
                id={phoneId}
                data-testid="auth-phone"
                type="tel"
                inputMode="numeric"
                autoComplete="tel-national"
                maxLength={11}
                placeholder={copy.phonePlaceholder}
                value={phone}
                disabled={controlsDisabled}
                onChange={(event) => {
                  setPhone(event.target.value.replace(/[^\d+\s()-]/g, ""));
                  if (errorCode) clearErrors();
                }}
              />
              <button
                type="button"
                className="account-signin-sms-btn"
                data-testid="auth-send-sms"
                disabled={controlsDisabled || cooldownSeconds > 0}
                onClick={() => void handleDomesticSendPhoneOtp()}
              >
                {smsButtonLabel}
              </button>
            </div>
          </div>

          {codeSent && maskedTarget && (
            <p className="account-signin-sent-hint" role="status">
              {copy.smsSentHint(maskedTarget)}
            </p>
          )}

          <div className="account-signin-field">
            <label htmlFor={otpId}>{copy.smsCodeLabel}</label>
            <input
              ref={otpRef}
              id={otpId}
              className="account-signin-otp-input"
              data-testid="auth-otp-code"
              type="text"
              inputMode="numeric"
              autoComplete="one-time-code"
              maxLength={6}
              placeholder={copy.otpPlaceholder}
              value={otpCode}
              disabled={submitting || disabled}
              onChange={(event) => {
                setOtpCode(event.target.value.replace(/\D+/g, "").slice(0, 6));
                if (errorCode) clearErrors();
              }}
            />
          </div>

          <button
            type="submit"
            className="account-signin-submit"
            disabled={submitting || disabled}
            data-testid={testId}
          >
            {submitting ? (
              <>
                <Spinner />
                <span>{copy.completingSignup}</span>
              </>
            ) : (
              copy.completeSignup
            )}
          </button>
        </form>
      )}

      {/* ---- Signup Overseas: Step 2 (6-digit email OTP) ---- */}
      {mode === "signup" && !isDomestic && step === "email_otp" && !waitingInDialog && (
        <form
          className="account-signin-form"
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            void handleRegisterComplete();
          }}
        >
          <div className="account-signin-otp-meta">
            <span>{copy.step2EmailOtpMeta(maskedTarget || email)}</span>
            <span className="account-signin-otp-actions">
              <button
                type="button"
                className="account-signin-link-btn"
                disabled={controlsDisabled}
                data-testid="auth-register-back"
                onClick={() => {
                  setStep("step1");
                  setOtpCode("");
                  setCodeSent(false);
                  setMaskedTarget("");
                  setCooldownSeconds(0);
                  setStepUpRequired(false);
                  clearErrors();
                }}
              >
                {copy.backToEmailPassword}
              </button>
              <button
                type="button"
                className="account-signin-link-btn"
                disabled={controlsDisabled || cooldownSeconds > 0}
                data-testid="auth-resend-email-otp"
                onClick={() => void handleOverseasSendEmailOtp(true)}
              >
                {resendEmailLabel}
              </button>
            </span>
          </div>

          <div className="account-signin-field">
            <label htmlFor={otpId}>{copy.emailCodeLabel}</label>
            <input
              ref={otpRef}
              id={otpId}
              className="account-signin-otp-input"
              data-testid="auth-otp-code"
              type="text"
              inputMode="numeric"
              autoComplete="one-time-code"
              maxLength={6}
              placeholder={copy.otpPlaceholder}
              value={otpCode}
              disabled={submitting || disabled}
              onChange={(event) => {
                setOtpCode(event.target.value.replace(/\D+/g, "").slice(0, 6));
                if (errorCode) clearErrors();
              }}
            />
          </div>

          <button
            type="submit"
            className="account-signin-submit"
            disabled={submitting || disabled}
            data-testid={testId}
          >
            {submitting ? (
              <>
                <Spinner />
                <span>{copy.verifyingCode}</span>
              </>
            ) : (
              copy.verifyEmailComplete
            )}
          </button>
        </form>
      )}

      {/* ---- Login: Step 1 (password direct sign-in) ---- */}
      {mode === "login" && step === "step1" && !waitingInDialog && (
        <form
          className="account-signin-form"
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            void runPasswordLogin();
          }}
        >
          <div className="account-signin-field">
            <label htmlFor={loginIdInputId}>
              {isDomestic ? copy.loginIdDomesticLabel : copy.emailLabel}
            </label>
            <input
              ref={loginIdRef}
              id={loginIdInputId}
              name="username"
              data-testid="auth-login-identifier"
              type={isDomestic ? "text" : "email"}
              inputMode={isDomestic ? "text" : "email"}
              autoComplete="username"
              spellCheck={false}
              autoCapitalize="none"
              autoCorrect="off"
              placeholder={isDomestic ? copy.loginIdDomesticPlaceholder : copy.emailPlaceholder}
              value={loginIdentifier}
              disabled={controlsDisabled}
              onChange={(event) => {
                setLoginIdentifier(event.target.value);
                if (errorCode) clearErrors();
              }}
            />
          </div>

          <div className="account-signin-field">
            <div className="account-signin-field-heading">
              <label htmlFor={loginPwInputId}>{copy.passwordLabel}</label>
              <AccountBrowserLink className="account-signin-link-btn" destination="reset" region={region} lang={lang}
                href={`${site}${isDomestic ? "/zh/reset" : `${sitePrefix}/reset-password`}?lang=${lang}`}>
                {t("wall.forgotPassword")}
              </AccountBrowserLink>
            </div>
            <div className="account-signin-pw-wrap">
              <input
                ref={loginPwRef}
                id={loginPwInputId}
                name="password"
                data-testid="auth-login-password"
                type={showLoginPassword ? "text" : "password"}
                autoComplete="current-password"
                spellCheck={false}
                autoCapitalize="none"
                autoCorrect="off"
                placeholder={copy.passwordLoginPlaceholder}
                value={loginPassword}
                disabled={controlsDisabled}
                onChange={(event) => {
                  setLoginPassword(event.target.value);
                  if (errorCode) clearErrors();
                }}
              />
              <button
                type="button"
                className="account-signin-eye"
                aria-controls={loginPwInputId}
                aria-pressed={showLoginPassword}
                aria-label={showLoginPassword ? copy.hidePassword : copy.showPassword}
                disabled={controlsDisabled}
                onMouseDown={(event) => {
                  if (event.button === 0) event.preventDefault();
                }}
                onClick={() => setShowLoginPassword((prev) => !prev)}
              >
                <PasswordEyeIcon revealed={showLoginPassword} />
              </button>
            </div>
          </div>

          <button
            type="submit"
            className="account-signin-submit"
            disabled={controlsDisabled}
            data-testid={testId}
          >
            {submitting ? (
              <>
                <Spinner />
                <span>{copy.loggingIn}</span>
              </>
            ) : (
              copy.loginSubmit
            )}
          </button>
        </form>
      )}

      {/* ---- Login: 403 domestic legacy phone-binding step ---- */}
      {mode === "login" && step === "bind_phone" && !waitingInDialog && (
        <form
          className="account-signin-form"
          data-testid="auth-bind-phone-form"
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            void handleBindPhoneComplete();
          }}
        >
          <div className="account-signin-otp-meta">
            <span>{copy.bindPhoneMeta}</span>
            <button
              type="button"
              className="account-signin-link-btn"
              disabled={controlsDisabled}
              data-testid="auth-bind-back"
              onClick={() => {
                setStep("step1");
                setOtpCode("");
                setCodeSent(false);
                setMaskedTarget("");
                setChallengeToken("");
                setCooldownSeconds(0);
                clearErrors();
              }}
            >
              {copy.bindPhoneBack}
            </button>
          </div>

          <div className="account-signin-field">
            <label htmlFor={phoneId}>{copy.bindPhoneLabel}</label>
            <div className="account-signin-phone-row">
              <span className="account-signin-phone-prefix">+86</span>
              <input
                ref={phoneRef}
                id={phoneId}
                data-testid="auth-bind-phone"
                type="tel"
                inputMode="numeric"
                autoComplete="tel-national"
                maxLength={11}
                placeholder={copy.bindPhonePlaceholder}
                value={phone}
                disabled={controlsDisabled}
                onChange={(event) => {
                  setPhone(event.target.value.replace(/[^\d+\s()-]/g, ""));
                  if (errorCode) clearErrors();
                }}
              />
              <button
                type="button"
                className="account-signin-sms-btn"
                data-testid="auth-bind-send-sms"
                disabled={controlsDisabled || cooldownSeconds > 0}
                onClick={() => void handleBindPhoneSend()}
              >
                {smsButtonLabel}
              </button>
            </div>
          </div>

          {codeSent && maskedTarget && (
            <p className="account-signin-sent-hint" role="status">
              {copy.smsSentHint(maskedTarget)}
            </p>
          )}

          <div className="account-signin-field">
            <label htmlFor={otpId}>{copy.smsCodeLabel}</label>
            <input
              ref={otpRef}
              id={otpId}
              className="account-signin-otp-input"
              data-testid="auth-bind-code"
              type="text"
              inputMode="numeric"
              autoComplete="one-time-code"
              maxLength={6}
              placeholder={copy.otpPlaceholder}
              value={otpCode}
              disabled={submitting || disabled}
              onChange={(event) => {
                setOtpCode(event.target.value.replace(/\D+/g, "").slice(0, 6));
                if (errorCode) clearErrors();
              }}
            />
          </div>

          <button
            type="submit"
            className="account-signin-submit"
            disabled={submitting || disabled}
            data-testid={testId}
          >
            {submitting ? (
              <>
                <Spinner />
                <span>{copy.bindingPhone}</span>
              </>
            ) : (
              copy.bindPhoneComplete
            )}
          </button>
        </form>
      )}

      {/* ---- 428 step-up notice + browser PKCE handoff ---- */}
      {stepUpRequired && !waitingInDialog && (
        <div className="account-signin-stepup" role="alert" data-testid="auth-stepup-banner">
          <p>{mode === "signup" ? copy.stepUpSignupNotice : copy.stepUpLoginNotice}</p>
          <button
            type="button"
            className="account-signin-submit"
            disabled={(waitingBrowser && !slow) || disabled}
            data-testid="auth-stepup-browser"
            onClick={() => void startBrowserSignIn(region, mode)}
          >
            {waitingBrowser && !slow ? (
              <>
                <Spinner />
                <span>{t("wall.waiting")}</span>
              </>
            ) : mode === "signup" ? (
              copy.stepUpSignupAction
            ) : (
              copy.stepUpLoginAction
            )}
          </button>
        </div>
      )}

      {/* ---- Error banner with Reader-style smart recovery actions ---- */}
      {formattedError && (
        <div className="account-signin-error-box" role="alert" data-testid="auth-error">
          <p>{formattedError}</p>
          {errorCode === "email_taken" && (
            <button
              type="button"
              className="account-signin-link-btn account-signin-error-action"
              data-testid="auth-error-switch-login"
              onClick={() => {
                setLoginIdentifier(email.trim());
                switchMode("login");
                setTimeout(() => loginPwRef.current?.focus(), 0);
              }}
            >
              {copy.emailTakenAction}
            </button>
          )}
          {errorCode === "phone_taken" && (
            <button
              type="button"
              className="account-signin-link-btn account-signin-error-action"
              data-testid="auth-error-switch-login-phone"
              onClick={() => {
                setLoginIdentifier(normalizeCnPhoneInput(phone) || phone.trim());
                switchMode("login");
                setTimeout(() => loginPwRef.current?.focus(), 0);
              }}
            >
              {copy.phoneTakenAction}
            </button>
          )}
          {showCrossRegionRetry &&
            (altRegion === "overseas" && loginHasCnPhone ? (
              <button
                type="button"
                className="account-signin-link-btn account-signin-error-action"
                data-testid="auth-switch-region-retry"
                onClick={() => {
                  switchRegion("overseas");
                  setLoginIdentifier("");
                  setTimeout(() => loginIdRef.current?.focus(), 0);
                }}
              >
                {copy.overseasEmailSwitchAction}
              </button>
            ) : (
              <button
                type="button"
                className="account-signin-link-btn account-signin-error-action"
                data-testid="auth-switch-region-retry"
                onClick={() => {
                  manualRegionRef.current = true;
                  setRegion(altRegion);
                  setRegionSource("manual");
                  writeSavedRegion(altRegion);
                  clearErrors();
                  if (loginIdentifier.trim() && loginPassword) {
                    void runPasswordLogin(altRegion);
                  } else {
                    setTimeout(() => loginIdRef.current?.focus(), 0);
                  }
                }}
              >
                {altRegion === "domestic" ? copy.retryDomesticAction : copy.retryOverseasAction}
              </button>
            ))}
        </div>
      )}

      {/* ---- Pending browser PKCE status, open link, cancel, and 60s stall hint ---- */}
      {waitingBrowser && (
        <div className="account-signin-browser-pending" role="status" data-testid="auth-browser-pending">
          <p>{t("wall.browserHint")}</p>
          <p className="account-signin-hint">{t("wall.trust")}</p>
          <div className="account-signin-pending-actions">
            {attempt?.authorize_url && (
              <AccountBrowserLink
                href={attempt.authorize_url}
                destination="authorize"
                region={attempt.region}
                lang={attempt.lang}
                attemptId={attempt.attempt_id}
              >
                {t("wall.openBrowser")}
              </AccountBrowserLink>
            )}
            <button
              type="button"
              className="account-signin-secondary-btn"
              onClick={() => void cancelBrowserSignIn()}
            >
              {t("wall.cancel")}
            </button>
          </div>
          {slow && (
            <p className="wall-slow" data-testid="wall-slow-hint">
              {t("wall.slowHint")}
            </p>
          )}
        </div>
      )}

      {/* ---- Region bar (one-click switch between .cn and .com) ---- */}
      {step === "step1" && !waitingInDialog && (
        <p
          className="account-signin-region-foot"
          aria-label={t("wall.region")}
          data-testid="auth-region-bar"
        >
          <span>{isDomestic ? copy.regionCurrentDomestic : copy.regionCurrentOverseas}</span>
          <span aria-hidden="true">·</span>
          <button
            type="button"
            className="account-signin-link-btn"
            disabled={controlsDisabled || waitingBrowser}
            data-testid="auth-switch-region"
            onClick={() => switchRegion(altRegion)}
          >
            {isDomestic ? copy.switchToOverseas : copy.switchToDomestic}
          </button>
        </p>
      )}

      {renderEntry ? <>
        {mode === "signup" && step === "step1" && !waitingInDialog && legalLinks}
        {step === "step1" && !waitingInDialog && <details className="account-signin-help" data-testid="auth-account-help">
          <summary>{t("wall.accountHelp")}</summary>
          <div className="account-signin-footer-row">{browserAction}{languagePicker}</div>
          <p className="account-signin-hint">{t("wall.regionNote")}</p>
        </details>}
        {waitingInDialog && slow && browserAction}
      </> : <div className="account-signin-footer">
        <div className="account-signin-footer-row">{browserAction}{legalLinks}</div>
        <p className="account-signin-hint">{t("wall.regionNote")}</p>
      </div>}
    </div>
  );

  if (!renderEntry) return card;
  const closeDialog = () => {
    if (controlsDisabled) return;
    if (waitingBrowser) void cancelBrowserSignIn();
    switchMode(mode);
    dialogRef.current?.close?.();
    setDialogRequested(false);
    onDialogClosed?.();
  };
  return <>
    {renderEntry(nextMode => {
      if (controlsDisabled) return;
      switchMode(nextMode);
      setDialogRequested(true);
    })}
    {showDialog && <dialog ref={dialogRef} className="work-auth-dialog" aria-labelledby={`${uid}-dialog-title`}
      data-testid="work-auth-dialog" onCancel={event => { event.preventDefault(); closeDialog(); }}>
      <header className="work-auth-dialog-heading">
        <h2 id={`${uid}-dialog-title`}>{mode === "login" ? copy.loginTab : copy.signupTab}</h2>
        <button type="button" aria-label={t("wall.closeAccount")} disabled={controlsDisabled} onClick={closeDialog}>
          <span aria-hidden="true">×</span>
        </button>
      </header>
      <div className="work-auth-dialog-body">{card}</div>
    </dialog>}
  </>;
}
