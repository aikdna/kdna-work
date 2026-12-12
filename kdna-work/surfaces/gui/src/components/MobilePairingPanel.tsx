import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { DEVICES_CHANGED, WALL_CHANGED, wallStatus, type WallStatus } from "../api";
import {
  connectMobileRelay,
  decideMobilePairing,
  getMobileDevicesSnapshot,
  requestLocalPairingCode,
  requestRelayPairingCode,
  revokeMobileDevice,
  type DeviceRevokeResponse,
  type MobileDevicesSnapshot,
  type PairingCodeResponse,
  type PairingDecisionResponse,
  type RelayConnectResponse,
} from "../api/mobileDevices";
import { Icon } from "./Icon";
import { encodeQrSvg } from "./qrSvg";
import "./MobilePairingPanel.css";

export type MobilePairingTranslateFn = (key: string, opts?: Record<string, unknown>) => string;

export interface MobilePairingApi {
  getSnapshot: () => Promise<MobileDevicesSnapshot>;
  requestRelayCode: () => Promise<PairingCodeResponse>;
  requestLocalCode: () => Promise<PairingCodeResponse>;
  connectRelay: () => Promise<RelayConnectResponse>;
  decidePairing: (
    pairingId: string,
    opts: { approve: boolean; reason?: string },
  ) => Promise<PairingDecisionResponse>;
  revokeDevice: (deviceId: string, reason?: string) => Promise<DeviceRevokeResponse>;
}

export interface MobilePairingPanelProps {
  api?: Partial<MobilePairingApi>;
  t?: MobilePairingTranslateFn;
  onChanged?: () => void;
  onOpenAccountSettings?: () => void;
  cloudIdentityEnabled?: boolean;
  edgeModeHint?: "sealed" | "plain";
  className?: string;
}

interface ManualInvite {
  pairing_id: string;
  code: string;
  origin: "relay" | "local";
  relayUrl?: string;
  accountId?: string;
  pairingUri?: string;
  desktopUrl?: string;
  desktopTlsSpkiSha256?: string;
  fallbackReason?: string;
  expiresAtMs: number | null;
}

interface QrInvite {
  pairing_id: string;
  origin: "account";
  account: string;
  image: string;
  expiresAtMs: number;
}

type ActiveInvite = ManualInvite | QrInvite;

const MAX_PAIRING_QR_LENGTH = "data:image/png;base64,".length + 4 * Math.ceil(65_536 / 3);

function interpolate(template: string, vars?: Record<string, string | number>): string {
  if (!vars) return template;
  return template.replace(/\{\{(\w+)\}\}/g, (match, key) =>
    key in vars ? String(vars[key]) : match,
  );
}

function parseExpiryMs(res: PairingCodeResponse): number | null {
  if (typeof res.expires_in === "number" && Number.isFinite(res.expires_in) && res.expires_in > 0) {
    return Date.now() + res.expires_in * 1000;
  }
  if (res.expires_at) {
    const parsed = Date.parse(res.expires_at);
    if (Number.isFinite(parsed)) return parsed;
  }
  return null;
}

function readPairingQr(res: PairingCodeResponse, account: string): QrInvite | null {
  const { pairing_id, pairing_qr_image: image } = res;
  const expiresAtMs = Date.parse(res.expires_at ?? "");
  if (!res.ok || res.origin !== "relay" || !pairing_id?.trim() || !(expiresAtMs > Date.now()) ||
    typeof image !== "string" || image.length > MAX_PAIRING_QR_LENGTH ||
    !/^data:image\/png;base64,iVBORw0KGgo[A-Za-z0-9+/]*={0,2}$/.test(image)) {
    return null;
  }
  return { pairing_id, origin: "account", account, image, expiresAtMs };
}

function formatCountdown(remainingSec: number): string {
  const s = Math.max(0, Math.floor(remainingSec));
  const min = Math.floor(s / 60);
  const sec = s % 60;
  return min > 0 ? `${min}:${String(sec).padStart(2, "0")}` : `${sec}s`;
}

async function copyTextToClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fall through cleanly.
  }
  return false;
}

const DEFAULT_API: MobilePairingApi = {
  getSnapshot: getMobileDevicesSnapshot,
  requestRelayCode: requestRelayPairingCode,
  requestLocalCode: requestLocalPairingCode,
  connectRelay: connectMobileRelay,
  decidePairing: decideMobilePairing,
  revokeDevice: revokeMobileDevice,
};

/**
 * Desktop mobile pairing, relay code issuance, stable identity fingerprint & approval panel.
 *
 * Strict invariants (PhoneConnections.test.tsx & SettingsView.structure.test.tsx):
 * - Heading uses <h2> / <h3>, NEVER <h1>.
 * - ZERO <input type="text"> / <textarea> (never exposes role="textbox"); codes use <code> + copy button.
 * - Never claims online delivery readiness ("已连接" is forbidden; use "已配对" / "已登记").
 */
export function MobilePairingPanel({
  api: apiOverrides,
  t: tProp,
  onChanged,
  onOpenAccountSettings,
  cloudIdentityEnabled,
  edgeModeHint,
  className = "",
}: MobilePairingPanelProps) {
  const { t: i18nT, i18n } = useTranslation();
  const isEn = (i18n?.resolvedLanguage || i18n?.language || "zh").toLowerCase().startsWith("en");

  const copy = useCallback(
    (key: string, zhText: string, enText: string, vars?: Record<string, string | number>): string => {
      const fallback = interpolate(isEn ? enText : zhText, vars);
      if (tProp) {
        const resolved = tProp(key, { defaultValue: fallback, ...(vars ?? {}) });
        if (typeof resolved === "string" && resolved && resolved !== key) return resolved;
        return fallback;
      }
      if (i18n?.isInitialized && i18n.exists(key)) {
        return String(i18nT(key, vars));
      }
      return fallback;
    },
    [i18n, i18nT, isEn, tProp],
  );
  const qrUnavailable = copy("mobilePairing.qrUnavailable", "暂时无法提供手机配对二维码。请稍后重试。",
    "A phone pairing QR code isn’t available right now. Try again later.");

  const client = useMemo<MobilePairingApi>(
    () => ({ ...DEFAULT_API, ...apiOverrides }),
    [apiOverrides],
  );

  const active = useRef(false);
  const sequence = useRef(0);
  const accountEpoch = useRef(0);
  const wallSequence = useRef(0);

  const [snapshot, setSnapshot] = useState<MobileDevicesSnapshot | null>(null);
  const [wall, setWall] = useState<WallStatus | null>(null);
  const [wallLoading, setWallLoading] = useState(true);
  const accountBoundPairing = snapshot?.requires_verified_account === true || cloudIdentityEnabled === true
    || wall?.cloud_signin_enabled === true || wall?.capabilities?.cloud_identity?.enabled === true;
  const account = wall?.signed_in && wall.user_id?.trim() && !wall.vault_unavailable ? wall.user_id : "";
  const accountScope = account ? JSON.stringify([wall?.region ?? "overseas", account]) : "";
  const [relaySignInNeeded, setRelaySignInNeeded] = useState(false);
  const [readError, setReadError] = useState(false);
  const [actionError, setActionError] = useState("");
  const [actionNotice, setActionNotice] = useState("");
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [invite, setInvite] = useState<ActiveInvite | null>(null);
  const [pendingIdentityPairing, setPendingIdentityPairing] = useState<string | null>(null);
  const [countdownSec, setCountdownSec] = useState<number | null>(null);
  const [copiedTarget, setCopiedTarget] = useState<"fingerprint" | "code" | "uri" | null>(null);
  const [confirmRevokeId, setConfirmRevokeId] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!active.current) return;
    const ticket = ++sequence.current;
    setReadError(false);
    try {
      const data = await client.getSnapshot();
      if (active.current && ticket === sequence.current) {
        setSnapshot(data);
      }
    } catch {
      if (active.current && ticket === sequence.current) {
        setReadError(true);
      }
    }
  }, [client]);

  const readWall = useCallback(async () => {
    const ticket = ++wallSequence.current;
    const current = () => active.current && wallSequence.current === ticket;
    setWallLoading(true);
    try {
      const status = await wallStatus();
      if (current()) setWall(status?.vault_unavailable ? null : status);
    } catch {
      if (current()) setWall(null);
    } finally {
      if (current()) setWallLoading(false);
    }
  }, []);

  useEffect(() => {
    active.current = true;
    void load();
    void readWall();
    const clearOnAccountChange = () => {
      accountEpoch.current += 1;
      sequence.current += 1;
      setSnapshot(null);
      setInvite(null);
      setPendingIdentityPairing(null);
      setBusyKey(null);
      setActionError("");
      setActionNotice("");
      setConfirmRevokeId(null);
      setRelaySignInNeeded(false);
      setWall(null);
      setReadError(true);
      void readWall();
    };
    const refreshOnDevicesChange = () => {
      void load();
    };
    window.addEventListener(WALL_CHANGED, clearOnAccountChange);
    window.addEventListener(DEVICES_CHANGED, refreshOnDevicesChange);
    return () => {
      active.current = false;
      accountEpoch.current += 1;
      sequence.current += 1;
      wallSequence.current += 1;
      window.removeEventListener(WALL_CHANGED, clearOnAccountChange);
      window.removeEventListener(DEVICES_CHANGED, refreshOnDevicesChange);
    };
  }, [load, readWall]);

  useEffect(() => {
    if (!invite || invite.expiresAtMs === null) {
      setCountdownSec(null);
      return;
    }
    const tick = () => {
      const left = Math.max(0, Math.ceil((invite.expiresAtMs! - Date.now()) / 1000));
      setCountdownSec(left);
    };
    tick();
    const timer = setInterval(tick, 1000);
    return () => clearInterval(timer);
  }, [invite]);

  const handleCopy = async (kind: "fingerprint" | "code" | "uri", value: string) => {
    const ok = await copyTextToClipboard(value);
    if (ok) {
      setCopiedTarget(kind);
      setTimeout(() => {
        if (active.current) {
          setCopiedTarget((cur) => (cur === kind ? null : cur));
        }
      }, 1800);
    }
  };

  const handleGenerateCode = async () => {
    if (busyKey || (accountBoundPairing && (!account || wallLoading))) return;
    const epoch = accountEpoch.current;
    const current = () => active.current && accountEpoch.current === epoch;
    setBusyKey("generate-code");
    setActionError("");
    setActionNotice("");
    setInvite(null);
    setCountdownSec(null);
    try {
      let relayFailureReason = "";
      let relayFailureCode = "";
      try {
        const relayRes = await client.requestRelayCode();
        if (!current()) return;
        if (accountBoundPairing && relayRes.ok) {
          const pairingQr = readPairingQr(relayRes, accountScope);
          if (pairingQr) {
            setInvite(pairingQr);
            void load();
          } else {
            setActionError(qrUnavailable);
          }
          return;
        }
        if (relayRes.ok && relayRes.code && relayRes.pairing_id) {
          setInvite({
            pairing_id: relayRes.pairing_id,
            code: relayRes.code,
            origin: "relay",
            relayUrl: relayRes.relay_url,
            accountId: relayRes.account_id,
            pairingUri: relayRes.pairing_uri,
            desktopUrl: relayRes.desktop_url,
            desktopTlsSpkiSha256: relayRes.desktop_tls_spki_sha256,
            expiresAtMs: parseExpiryMs(relayRes),
          });
          setActionNotice(
            copy("mobilePairing.relayCodeReady", "已通过云中继生成一次性配对码。", "One-time pairing code issued via relay."),
          );
          void load();
          return;
        }
        relayFailureCode = String(relayRes.error_code || "").trim().toLowerCase();
        if (relayFailureCode === "sign_in_required_for_relay") {
          setRelaySignInNeeded(true);
          relayFailureReason = copy(
            "mobilePairing.relaySignInRequiredShort",
            "请在两端登录同一个 AIKDNA ID",
            "Sign in to the same AIKDNA ID on both devices",
          );
        } else {
          relayFailureReason = relayRes.error || relayRes.error_code || "";
        }
      } catch {
        relayFailureReason = copy("mobilePairing.relayUnavailable", "云中继暂不可达", "Relay unreachable");
      }
      if (!current()) return;
      if (accountBoundPairing || relayFailureCode === "pairing_account_verification_required") {
        if (relayFailureCode === "sign_in_required_for_relay") setActionError(relayFailureReason);
        else if (relayFailureCode === "pairing_account_verification_required") {
          setActionError(copy("mobilePairing.accountVerificationUnavailable",
            "暂时无法核验手机与电脑的 AIKDNA ID。请稍后再试。",
            "We can’t verify the phone and computer’s AIKDNA ID right now. Try again shortly."));
        } else setActionError(qrUnavailable);
        return;
      }

      const localRes = await client.requestLocalCode();
      if (!current()) return;
      if (!localRes.ok || !localRes.code || !localRes.pairing_id) {
        setActionError(
          localRes.error ||
            copy("mobilePairing.generateFailed", "生成配对邀请码失败，请稍后重试。", "Could not generate pairing code."),
        );
        return;
      }
      setInvite({
        pairing_id: localRes.pairing_id,
        code: localRes.code,
        origin: "local",
        pairingUri: localRes.pairing_uri,
        desktopUrl: localRes.desktop_url,
        desktopTlsSpkiSha256: localRes.desktop_tls_spki_sha256,
        fallbackReason: relayFailureReason || undefined,
        expiresAtMs: parseExpiryMs(localRes),
      });
      setActionNotice(
        copy(
          "mobilePairing.localCodeFallbackReady",
          "云中继未就绪，已自动回落为本机配对邀请码。",
          "Relay unavailable; fell back to a local desktop pairing code.",
        ),
      );
      void load();
    } catch {
      if (!current()) return;
      setActionError(
        copy("mobilePairing.generateFailed", "生成配对邀请码失败，请稍后重试。", "Could not generate pairing code."),
      );
    } finally {
      if (current()) setBusyKey(null);
    }
  };

  const formatRelayConnectError = useCallback(
    (res: RelayConnectResponse): string => {
      const normCode = String(res.code || "").trim().toLowerCase();
      if (normCode === "sign_in_required_for_relay") {
        return copy(
          "mobilePairing.relayErrorSignInRequired",
          "请在手机和电脑上登录同一个 AIKDNA ID 后再配对。",
          "Sign in to the same AIKDNA ID on the phone and computer to pair them.",
        );
      }
      if (normCode === "unwired") {
        return copy(
          "mobilePairing.relayErrorUnwired",
          "尚未配置云中继地址，请先在服务端配置后再接入。",
          "Mobile relay is not configured yet.",
        );
      }
      if (normCode === "unreachable") {
        return copy(
          "mobilePairing.relayErrorUnreachable",
          "无法访问云中继服务，请检查网络与中继服务状态。",
          "Could not reach the mobile relay service. Check your network and relay status.",
        );
      }
      if (
        normCode === "relay_trust_failed" ||
        normCode === "trust_failed" ||
        normCode === "trust_anchor_failed" ||
        normCode === "invalid_trust" ||
        normCode === "signature_invalid" ||
        (res.trust && res.trust.ok === false)
      ) {
        return copy(
          "mobilePairing.relayErrorTrustFailed",
          "云中继通道已建立，但签名信任锚点校验失败，已拒绝启用。",
          "Relay channel opened, but trust anchor verification failed.",
        );
      }
      const rawErr = typeof res.error === "string" ? res.error.trim() : "";
      const isBareHttpOrMachineCode =
        !rawErr ||
        /^HTTP\s+\d+$/i.test(rawErr) ||
        /^[a-z0-9_:-]+$/i.test(rawErr) ||
        rawErr.includes("已连接");
      if (!isBareHttpOrMachineCode) {
        return rawErr;
      }
      return copy(
        "mobilePairing.relayConnectFailed",
        "接入云中继失败，请检查中继配置。",
        "Could not start mobile relay.",
      );
    },
    [copy],
  );

  const handleConnectRelay = async () => {
    if (busyKey) return;
    setBusyKey("connect-relay");
    setActionError("");
    setActionNotice("");
    try {
      const res = await client.connectRelay();
      if (!active.current) return;
      if (!res.ok) {
        if (String(res.code || "").trim().toLowerCase() === "sign_in_required_for_relay") {
          setRelaySignInNeeded(true);
        }
        setActionError(formatRelayConnectError(res));
        return;
      }
      setRelaySignInNeeded(false);
      setActionNotice(
        copy("mobilePairing.relayConnectedNotice", "移动中继通道已就绪并完成签名锚点校验。", "Mobile relay channel ready and trust anchor verified."),
      );
      await load();
      onChanged?.();
    } catch {
      if (!active.current) return;
      setActionError(
        copy("mobilePairing.relayConnectFailed", "接入云中继失败，请检查中继配置。", "Could not start mobile relay."),
      );
    } finally {
      if (active.current) setBusyKey(null);
    }
  };

  const handleDecide = async (pairingId: string, approve: boolean) => {
    if (busyKey) return;
    const epoch = accountEpoch.current;
    const current = () => active.current && accountEpoch.current === epoch;
    setBusyKey(`decide:${pairingId}`);
    setActionError("");
    setActionNotice("");
    try {
      const res = await client.decidePairing(pairingId, { approve });
      if (!current()) return;
      if (!res.ok) {
        setActionError(
          res.error ||
            copy("mobilePairing.decideFailed", "处理配对审批失败，请稍后重试。", "Could not submit pairing decision."),
        );
        return;
      }
      setInvite(previous => previous?.pairing_id === pairingId ? null : previous);
      setPendingIdentityPairing(previous =>
        res.identity_notice === "pending" ? pairingId : previous === pairingId ? null : previous,
      );
      if (res.identity_notice === "sent") {
        setActionNotice(accountBoundPairing
          ? copy("mobilePairing.accountRequestApproved", "已批准配对请求。请在手机上查看结果。",
              "Pairing request approved. Check the result on your phone.")
          : copy("mobilePairing.identitySent",
          "核对消息已发往中继。请在手机上核对这台电脑的指纹。",
          "Verification message sent to the relay. Check this computer's fingerprint on your phone."));
      } else if (res.identity_notice === "pending" || res.identity_notice === "unavailable") {
        if (accountBoundPairing) {
          setActionError(copy("mobilePairing.accountConfirmationUnavailable",
            "暂时无法向手机确认这次配对。请稍后重试。", "We couldn’t confirm this pairing to your phone. Try again later."));
        } else {
          setActionError(res.identity_notice === "pending"
            ? copy("mobilePairing.identityPending",
                "手机已登记。核对消息暂未发出，可以重试。",
                "Phone registered. You can retry sending the verification message.")
            : copy("mobilePairing.identityUnavailable",
                "手机已登记。请检查中继加密设置，然后重新配对。",
                "Phone registered. Check relay encryption settings, then pair again."));
        }
      } else {
        setActionNotice(approve
          ? copy("mobilePairing.approvedNotice", "已批准该手机配对并登记到本机设备表。", "Approved mobile pairing and registered device.")
          : copy("mobilePairing.deniedNotice", "已拒绝该配对请求。", "Denied pairing request."));
      }
      await load();
      if (current()) onChanged?.();
    } catch {
      if (!current()) return;
      setActionError(
        copy("mobilePairing.decideFailed", "处理配对审批失败，请稍后重试。", "Could not submit pairing decision."),
      );
    } finally {
      if (current()) setBusyKey(null);
    }
  };

  const handleRevoke = async (deviceId: string) => {
    if (busyKey) return;
    const epoch = accountEpoch.current;
    const current = () => active.current && accountEpoch.current === epoch;
    setBusyKey(`revoke:${deviceId}`);
    setActionError("");
    setActionNotice("");
    try {
      const res = await client.revokeDevice(deviceId);
      if (!current()) return;
      if (!res.ok) {
        setActionError(
          res.error ||
            copy("mobilePairing.revokeFailed", "撤销设备失败，请稍后重试。", "Could not revoke device."),
        );
        return;
      }
      setConfirmRevokeId(null);
      setActionNotice(
        accountBoundPairing
          ? copy("mobilePairing.accountUnpaired", "这台电脑已解除与该手机的配对。", "This computer is no longer paired to this phone.")
          : copy("mobilePairing.revokedNotice", "已撤销该设备，本机旧令牌已立即失效。", "Device revoked and local tokens invalidated immediately."),
      );
      await load();
      if (current()) onChanged?.();
    } catch {
      if (!current()) return;
      setActionError(
        copy("mobilePairing.revokeFailed", "撤销设备失败，请稍后重试。", "Could not revoke device."),
      );
    } finally {
      if (current()) setBusyKey(null);
    }
  };

  const edge = snapshot?.edge;
  const effectiveEdgeMode = edge?.edge_mode ?? edgeModeHint ?? "sealed";
  const fingerprint = effectiveEdgeMode === "sealed" ? edge?.ring?.identity_fingerprint || "" : "";
  const relay = snapshot?.relay;
  const relayConfigured = Boolean(relay?.configured);
  const showPlainWarning = relayConfigured && effectiveEdgeMode === "plain";
  const relayStateNorm = String(relay?.relay_state || "").trim().toLowerCase();
  const relayReady =
    relayConfigured &&
    (relayStateNorm === "live" ||
      relayStateNorm === "connected" ||
      relayStateNorm === "online" ||
      relayStateNorm === "ready");
  const pendingPairings = (snapshot?.pending_pairings ?? []).filter(request =>
    !accountBoundPairing || Boolean(account && request.account_id === account));
  const devices = (snapshot?.devices ?? []).filter(device =>
    !accountBoundPairing || Boolean(account && device.account_id === account));
  const activeDevices = devices.filter((d) => d.state === "active");
  const revokedDevices = devices.filter((d) => d.state !== "active");
  const cloudIdentityAvailable =
    cloudIdentityEnabled !== undefined
      ? cloudIdentityEnabled && wall?.cloud_signin_enabled !== false
      : wall?.capabilities?.cloud_identity?.enabled !== undefined
        ? wall.capabilities.cloud_identity.enabled && wall?.cloud_signin_enabled !== false
        : wall?.cloud_signin_enabled !== false;
  const relayNeedsSignIn =
    cloudIdentityAvailable &&
    (relaySignInNeeded ||
      Boolean(accountBoundPairing && !wallLoading && wall?.signed_in === false) ||
      Boolean(!accountBoundPairing &&
        wall &&
          !wall.signed_in &&
          Boolean(wall.auth_available ?? wall.enabled) &&
          relayConfigured &&
          !relayReady,
      ));
  const heading = accountBoundPairing
    ? copy("mobilePairing.connectPhone", "连接手机", "Connect phone")
    : copy("mobilePairing.title", "伴侣设备配对与审批（Companion Edge · sealed/1）",
        "Companion Device Pairing (Companion Edge · sealed/1)");
  const refresh = () => {
    void load();
    if (accountBoundPairing) {
      setRelaySignInNeeded(false);
      void readWall();
    }
  };
  const qrInvite = accountBoundPairing && !wallLoading && invite?.origin === "account" && invite.account === accountScope
    ? invite
    : null;
  const pendingQr = qrInvite && pendingPairings.some(request => request.pairing_id === qrInvite.pairing_id);
  const qrExpired = qrInvite && qrInvite.expiresAtMs <= Date.now();
  const localBundleQr = useMemo(() => {
    if (!invite || invite.origin === "account" || !invite.pairingUri) return null;
    return encodeQrSvg(invite.pairingUri);
  }, [invite]);

  return (
    <section
      className={`mpp-panel ${className}`.trim()}
      data-testid="mobile-pairing-panel"
      aria-label={accountBoundPairing ? heading : copy("mobilePairing.aria",
        "伴侣设备配对与审批（Companion Edge · sealed/1）", "Companion Device Pairing (Companion Edge · sealed/1)")}
    >
      <div className="mpp-head">
        <div className="mpp-head-text">
          <div className="mpp-title-row">
            <Icon name="phone" size={16} />
            <h2 className="mpp-title">
              {heading}
            </h2>
          </div>
          <p className="mpp-sub">
            {copy(
              "mobilePairing.subtitle",
              "请在这台电脑上确认手机配对。需要许可的操作仍会单独询问。",
              "Confirm phone pairing on this computer. You’ll still be asked to approve individual actions that need permission.",
            )}
          </p>
        </div>

        <div className="mpp-head-actions">
          <button
            type="button"
            className="mpp-btn mpp-btn-ghost"
            disabled={busyKey !== null}
            data-testid="mobile-pairing-refresh"
            onClick={refresh}
          >
            <Icon name="refresh" size={12} />
            <span>{copy("mobilePairing.refresh", "刷新", "Refresh")}</span>
          </button>

          {snapshot && (!accountBoundPairing || Boolean(account && !wallLoading && !relayNeedsSignIn)) && <button
            type="button"
            className="mpp-btn mpp-btn-primary"
            disabled={busyKey !== null}
            data-testid="mobile-generate-code-btn"
            onClick={() => void handleGenerateCode()}
          >
            {busyKey === "generate-code" ? copy("mobilePairing.generating", "正在出码…", "Issuing…") : accountBoundPairing
              ? copy("mobilePairing.useSameAccount", "使用同一账号配对", "Pair using the same account")
              : copy("mobilePairing.generateCode", "生成配对邀请码", "Generate pairing code")}
          </button>}
        </div>
      </div>

      {readError ? (
        <p role="status" className="mpp-notice-error" data-testid="mobile-pairing-read-error">
          {copy("mobilePairing.readFailed", "暂时无法读取手机配对状态。", "Could not load mobile pairing status.")}{" "}
          <button
            type="button"
            className="mpp-btn mpp-btn-ghost"
            onClick={refresh}
          >
            {copy("mobilePairing.refresh", "刷新", "Refresh")}
          </button>
        </p>
      ) : snapshot === null ? (
        <p className="mpp-empty">
          {copy("mobilePairing.loading", "正在读取手机配对状态…", "Loading phone pairing status…")}
        </p>
      ) : (
        <>
          {actionError && (
            <p role="alert" className="mpp-notice-error" data-testid="mobile-pairing-action-error">
              {actionError}
            </p>
          )}
          {actionNotice && !actionError && (
            <p role="status" className="mpp-notice-ok" data-testid="mobile-pairing-action-notice">
              {actionNotice}
            </p>
          )}
          {pendingIdentityPairing && (
            <button type="button" className="mpp-btn mpp-btn-ghost" disabled={busyKey !== null}
              onClick={() => void handleDecide(pendingIdentityPairing, true)}>
              {copy("mobilePairing.retryIdentity", "重发核对消息", "Retry verification message")}
            </button>
          )}

          {accountBoundPairing && !relayNeedsSignIn && (
            <div className="mpp-section" data-testid="mobile-pairing-account" role="status">
              {wallLoading ? copy("account.loading", "正在读取账号状态…", "Loading account status…")
                : !account && !cloudIdentityAvailable ? copy("mobilePairing.accountPairingUnavailable",
                    "此版本暂未提供 AIKDNA ID 手机配对。你可以继续在本机使用 Work。",
                    "This edition doesn’t currently offer AIKDNA ID phone pairing. You can keep using Work on this device.")
                : !account ? copy("mobilePairing.accountStatusUnavailable", "暂时无法确认当前 AIKDNA ID。请刷新后重试。",
                    "The current AIKDNA ID couldn’t be confirmed. Refresh and try again.")
                : <>
                  <h3 className="mpp-section-title">{wall?.email_masked
                    ? copy("mobilePairing.currentAccount", "当前 AIKDNA ID（{{account}}）", "Current AIKDNA ID ({{account}})", { account: wall.email_masked })
                    : copy("mobilePairing.currentAccountTitle", "当前 AIKDNA ID", "Current AIKDNA ID")}</h3>
                  <p className="mpp-empty">{copy("mobilePairing.retainAccount",
                    "Work 会保留当前登录。请在 aikdna App 使用同一个账号。",
                    "Work keeps you signed in. Use the same account in the aikdna app.")}</p>
                </>}
            </div>
          )}

          {!accountBoundPairing && <div className="mpp-section" data-testid="mobile-identity-section">
            <h3 className="mpp-section-title">
              {copy("mobilePairing.fingerprintTitle", "本机稳定身份指纹", "Desktop identity fingerprint")}
            </h3>

            {fingerprint ? (
              <div className="mpp-fp-box">
                <code className="mpp-fp-code" data-testid="desktop-identity-fingerprint">
                  {fingerprint}
                </code>
                <button
                  type="button"
                  className="mpp-btn mpp-btn-ghost"
                  data-testid="copy-fingerprint-btn"
                  onClick={() => void handleCopy("fingerprint", fingerprint)}
                >
                  <Icon name="copy" size={12} />
                  <span>
                    {copiedTarget === "fingerprint"
                      ? copy("mobilePairing.copied", "已复制", "Copied")
                      : copy("mobilePairing.copyFingerprint", "复制指纹", "Copy fingerprint")}
                  </span>
                </button>
              </div>
            ) : showPlainWarning ? (
              <p className="mpp-plain-notice" data-testid="desktop-edge-plain-notice">
                {copy(
                  "mobilePairing.plainModeNotice",
                  "当前中继处于明文传输模式（plain），尚未启用端到端加密边缘，因此不展示电脑稳定身份指纹。",
                  "Relay is running in plain transport mode without sealed edge encryption, so no desktop identity fingerprint is active.",
                )}
              </p>
            ) : (
              <p className="mpp-empty" data-testid="desktop-fingerprint-pending">
                {copy(
                  "mobilePairing.fingerprintPending",
                  "生成配对码或接入自托管加密中继后，将在此展示本机稳定身份指纹。",
                  "Desktop identity fingerprint appears here once pairing or a self-hosted sealed relay is initialized.",
                )}
              </p>
            )}

            <div className="mpp-relay-row" data-testid="mobile-relay-status">
              <div className="mpp-relay-info">
                <span>{copy("mobilePairing.relayLabel", "云中继通道", "Mobile relay")}</span>
                <span
                  className={
                    relayReady
                      ? "mpp-pill mpp-pill-ok"
                      : relay?.configured
                        ? "mpp-pill mpp-pill-warn"
                        : "mpp-pill"
                  }
                >
                  {relayReady
                    ? copy("mobilePairing.relayOnline", "中继就绪", "Relay ready")
                    : relay?.configured
                      ? copy("mobilePairing.relayOffline", "中继未就绪", "Relay offline")
                      : copy("mobilePairing.relayUnwired", "未配置云中继", "Relay unwired")}
                </span>
                {relay?.last_error && (
                  <span className="mpp-row-meta">{relay.last_error}</span>
                )}
              </div>

              {relay?.configured && !relayReady && (
                <button
                  type="button"
                  className="mpp-btn mpp-btn-ghost"
                  disabled={busyKey !== null}
                  data-testid="mobile-relay-connect-btn"
                  onClick={() => void handleConnectRelay()}
                >
                  {busyKey === "connect-relay"
                    ? copy("mobilePairing.connectingRelay", "接入中…", "Connecting…")
                    : copy("mobilePairing.connectRelay", "接入中继", "Start relay")}
                </button>
              )}
            </div>

          </div>}

          {relayNeedsSignIn && (
            <div className="mpp-signin-card" data-testid="mobile-relay-signin-card" role="note">
              <div className="mpp-signin-body">
                <strong className="mpp-signin-title">
                  {copy("mobilePairing.signInCardTitle", "手机配对需要 AIKDNA ID", "AIKDNA ID required for phone pairing")}
                </strong>
                <p className="mpp-signin-desc">
                  {copy("mobilePairing.signInCardDesc",
                    "即使在同一个 Wi-Fi 下，手机和电脑也须登录同一个 AIKDNA ID。本机使用 Work 可以免登录。",
                    "Sign in to the same AIKDNA ID on your phone and computer, even when they share Wi-Fi. You can use Work on this computer without signing in.")}
                </p>
              </div>
              {onOpenAccountSettings && (
                <button type="button" className="mpp-btn mpp-btn-primary"
                  data-testid="mobile-relay-signin-btn" onClick={onOpenAccountSettings}>
                  {copy("mobilePairing.signInCardAction", "登录 AIKDNA ID", "Sign in with AIKDNA ID")}
                </button>
              )}
            </div>
          )}
          {qrInvite && <div className="mpp-section" data-testid="mobile-pairing-qr-section">
            {pendingQr ? <p role="status">{copy("mobilePairing.qrApprovalPending", "已收到手机请求，请在下方确认。",
              "Phone request received. Confirm it below.")}</p> : !qrExpired ? <>
              <h3 className="mpp-section-title">{copy("mobilePairing.qrTitle", "用 aikdna App 扫码配对", "Scan with the aikdna app to pair")}</h3>
              <img className="mpp-pairing-qr" data-testid="mobile-pairing-qr" src={qrInvite.image}
                width={176} height={176} alt={copy("mobilePairing.qrAlt", "手机配对二维码", "Phone pairing QR code")}
                onError={() => {
                  setInvite(previous => previous === qrInvite ? null : previous);
                  setActionError(qrUnavailable);
                }} />
              {countdownSec !== null && <p className="mpp-row-meta" data-testid="mobile-pairing-qr-countdown">
                {copy("mobilePairing.expiresIn", "剩余有效：{{time}}", "Expires in {{time}}", { time: formatCountdown(countdownSec) })}
              </p>}
            </> : <p role="status">{copy("mobilePairing.expired", "已过期，请重新生成", "Expired — generate a new code")}</p>}
          </div>}

          {!accountBoundPairing && invite && invite.origin !== "account" && (
            <div className="mpp-section" data-testid="mobile-pairing-code-section">
              <div className="mpp-code-card">
                <div className="mpp-code-top">
                  <span className="mpp-section-title">
                    {copy("mobilePairing.inviteTitle", "一次性配对邀请码", "One-time pairing code")}
                  </span>
                  <span
                    className={
                      invite.origin === "relay" ? "mpp-pill mpp-pill-accent" : "mpp-pill mpp-pill-warn"
                    }
                    data-testid="mobile-pairing-code-origin"
                  >
                    {invite.origin === "relay"
                      ? copy("mobilePairing.originRelay", "云中继出码", "Issued via relay")
                      : copy("mobilePairing.originLocal", "本机出码（回落）", "Local code (fallback)")}
                  </span>
                </div>

                <div className="mpp-code-display">
                  <code className="mpp-pairing-code" data-testid="mobile-pairing-code">
                    {invite.code}
                  </code>
                  <button
                    type="button"
                    className="mpp-btn mpp-btn-ghost"
                    data-testid="copy-pairing-code-btn"
                    onClick={() => void handleCopy("code", invite.code)}
                  >
                    <Icon name="copy" size={12} />
                    <span>
                      {copiedTarget === "code"
                        ? copy("mobilePairing.copied", "已复制", "Copied")
                        : copy("mobilePairing.copyCode", "复制配对码", "Copy code")}
                    </span>
                  </button>
                </div>

                <div className="mpp-code-meta">
                  {invite.origin === "relay" && invite.relayUrl && (
                    <span>
                      {copy("mobilePairing.relayAddressLabel", "中继地址：", "Relay address: ")}
                      <code className="mpp-mono-inline" data-testid="mobile-pairing-relay-url">{invite.relayUrl}</code>
                    </span>
                  )}
                  {invite.desktopUrl && (
                    <span>
                      {copy("mobilePairing.desktopUrlLabel", "局域网直连：", "LAN direct URL: ")}
                      <code className="mpp-mono-inline" data-testid="mobile-pairing-desktop-url">{invite.desktopUrl}</code>
                    </span>
                  )}
                  {invite.origin === "relay" && invite.accountId && (
                    <span>
                      {copy("mobilePairing.accountIdLabel", "账号标识：", "Account ID: ")}
                      <code className="mpp-mono-inline" data-testid="mobile-pairing-account-id">{invite.accountId}</code>
                    </span>
                  )}
                  <span>
                    {copy("mobilePairing.pairingIdLabel", "配对单号：", "Pairing ID: ")}
                    <code className="mpp-mono-inline" data-testid="mobile-pairing-id">
                      {invite.pairing_id}
                    </code>
                  </span>
                  {countdownSec !== null && (
                    <span data-testid="mobile-pairing-countdown">
                      {countdownSec > 0
                        ? copy("mobilePairing.expiresIn", "剩余有效：{{time}}", "Expires in {{time}}", {
                            time: formatCountdown(countdownSec),
                          })
                        : copy("mobilePairing.expired", "已过期，请重新生成", "Expired — generate a new code")}
                    </span>
                  )}
                </div>

                {invite.pairingUri && (
                  <div className="mpp-bundle-qr" data-testid="mobile-pairing-bundle-qr">
                    {localBundleQr && (
                      <svg
                        className="mpp-pairing-qr"
                        data-testid="mobile-pairing-local-qr"
                        role="img"
                        aria-label={copy("mobilePairing.qrAlt", "手机配对二维码", "Phone pairing QR code")}
                        viewBox={`0 0 ${localBundleQr.viewBoxSize} ${localBundleQr.viewBoxSize}`}
                        width={176}
                        height={176}
                        shapeRendering="crispEdges"
                      >
                        <rect width={localBundleQr.viewBoxSize} height={localBundleQr.viewBoxSize} fill="white" />
                        <path d={localBundleQr.path} fill="black" />
                      </svg>
                    )}
                    <div className="mpp-bundle-uri-row">
                      <code className="mpp-mono-inline mpp-bundle-uri" data-testid="mobile-pairing-uri">
                        {invite.pairingUri}
                      </code>
                      <button
                        type="button"
                        className="mpp-btn mpp-btn-ghost"
                        data-testid="copy-pairing-uri-btn"
                        onClick={() => void handleCopy("uri", invite.pairingUri!)}
                      >
                        <Icon name="copy" size={12} />
                        <span>
                          {copiedTarget === "uri"
                            ? copy("mobilePairing.copied", "已复制", "Copied")
                            : copy("mobilePairing.copyUri", "复制配对链接", "Copy invite URI")}
                        </span>
                      </button>
                    </div>
                  </div>
                )}

                {invite.origin === "relay" && !invite.accountId && (
                  <p className="mpp-row-meta">
                    {copy("mobilePairing.accountRequired", "登录后重新生成邀请码，以便在伴侣设备上填写账号标识。",
                      "Sign in and issue a new code to get the account ID required by your companion device.")}
                  </p>
                )}
                {invite.fallbackReason && (
                  <p className="mpp-row-meta" data-testid="mobile-pairing-fallback-note">
                    {copy(
                      "mobilePairing.fallbackReason",
                      "说明：云中继暂不可用（{{reason}}），已自动回落为本机配对码。",
                      "Note: Relay unavailable ({{reason}}); fell back to local pairing code.",
                      { reason: invite.fallbackReason },
                    )}
                  </p>
                )}
              </div>
            </div>
          )}

          {/* 3. Pending pairing requests awaiting owner approval */}
          <div className="mpp-section" data-testid="mobile-pending-section">
            <h3 className="mpp-section-title">
              {copy("mobilePairing.pendingTitle", "待审批的配对请求（{{count}}）", "Pending pairing requests ({{count}})", {
                count: pendingPairings.length,
              })}
            </h3>

            {pendingPairings.length === 0 ? (
              <p className="mpp-empty" data-testid="mobile-pending-empty">
                {copy("mobilePairing.pendingEmpty", "当前没有等待审批的手机配对请求。", "No pending pairing requests.")}
              </p>
            ) : (
              <ul className="mpp-list">
                {pendingPairings.map((req) => {
                  const isBusy = busyKey === `decide:${req.pairing_id}`;
                  return (
                    <li
                      key={req.pairing_id}
                      className="mpp-row mpp-row-pending"
                      data-testid={`mobile-pending-${req.pairing_id}`}
                    >
                      <div className="mpp-row-main">
                        <div className="mpp-row-name">
                          <span>{req.device_name || copy("mobilePairing.unnamedDevice", "未命名设备", "Unnamed device")}</span>
                          {req.platform && <span className="mpp-pill">{req.platform}</span>}
                          {!accountBoundPairing && req.origin && (
                            <span className="mpp-pill">
                              {req.origin === "relay"
                                ? copy("mobilePairing.viaRelay", "经云中继", "Via relay")
                                : copy("mobilePairing.viaLocal", "本机提交", "Local")}
                            </span>
                          )}
                        </div>
                        {!accountBoundPairing && <span className="mpp-row-meta">
                          {copy("mobilePairing.requestIdMeta", "请求单号：{{id}}", "Request: {{id}}", {
                            id: req.pairing_id,
                          })}
                        </span>}
                      </div>

                      <div className="mpp-row-actions">
                        <button
                          type="button"
                          className="mpp-btn mpp-btn-ghost"
                          disabled={busyKey !== null}
                          data-testid={`mobile-deny-${req.pairing_id}`}
                          onClick={() => void handleDecide(req.pairing_id, false)}
                        >
                          {copy("mobilePairing.deny", "拒绝", "Deny")}
                        </button>
                        <button
                          type="button"
                          className="mpp-btn mpp-btn-primary"
                          disabled={busyKey !== null}
                          data-testid={`mobile-approve-${req.pairing_id}`}
                          onClick={() => void handleDecide(req.pairing_id, true)}
                        >
                          {isBusy
                            ? copy("mobilePairing.approving", "处理中…", "Working…")
                            : copy("mobilePairing.approve", "批准", "Approve")}
                        </button>
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>

          {/* 4. Registered / paired devices */}
          <div className="mpp-section" data-testid="mobile-devices-section">
            <h3 className="mpp-section-title">
              {copy("mobilePairing.devicesTitle", "已登记手机（{{count}}）", "Registered phones ({{count}})", {
                count: activeDevices.length,
              })}
            </h3>

            {devices.length === 0 ? (
              <p className="mpp-empty" data-testid="mobile-devices-empty">
                {copy("mobilePairing.devicesEmpty", "尚无已配对手机。", "No paired phones yet.")}
              </p>
            ) : (
              <ul className="mpp-list">
                {activeDevices.map((dev) => {
                  const isConfirming = confirmRevokeId === dev.device_id;
                  const isBusy = busyKey === `revoke:${dev.device_id}`;
                  return (
                    <li
                      key={dev.device_id}
                      className="mpp-row"
                      data-testid={`mobile-device-${dev.device_id}`}
                    >
                      <div className="mpp-row-main">
                        <div className="mpp-row-name">
                          <span>{dev.display_name || (accountBoundPairing
                            ? copy("mobilePairing.unnamedDevice", "未命名设备", "Unnamed device") : dev.device_id)}</span>
                          {dev.platform && <span className="mpp-pill">{dev.platform}</span>}
                          <span className="mpp-pill mpp-pill-ok">
                            {accountBoundPairing ? copy("mobilePairing.accountRegistered", "已登记", "Registered")
                              : copy("mobilePairing.statePaired", "已配对", "Paired")}
                          </span>
                        </div>
                        {!accountBoundPairing && <span className="mpp-row-meta">
                          {copy("mobilePairing.deviceIdMeta", "设备标识：{{id}}", "Device ID: {{id}}", {
                            id: dev.device_id,
                          })}
                        </span>}
                        {accountBoundPairing && isConfirming && <p className="mpp-row-meta">
                          {copy("mobilePairing.accountUnpairHint",
                            "解除后，手机将无法通过这次配对访问此电脑。Work 会保持登录，你可以继续使用本地文件和资产。",
                            "This phone will lose access through this pairing. Work will stay signed in, and you can keep using local files and assets.")}
                        </p>}
                      </div>

                      <div className="mpp-row-actions">
                        {isConfirming ? (
                          <>
                            <button
                              type="button"
                              className="mpp-btn mpp-btn-ghost"
                              disabled={busyKey !== null}
                              onClick={() => setConfirmRevokeId(null)}
                            >
                              {copy("mobilePairing.cancel", "取消", "Cancel")}
                            </button>
                            <button
                              type="button"
                              className="mpp-btn mpp-btn-danger"
                              disabled={busyKey !== null}
                              data-testid={`mobile-revoke-confirm-${dev.device_id}`}
                              onClick={() => void handleRevoke(dev.device_id)}
                            >
                              {isBusy
                                ? copy("mobilePairing.revoking", "撤销中…", "Revoking…")
                                : accountBoundPairing
                                  ? copy("mobilePairing.accountUnpairConfirm", "确认解除配对", "Confirm unpairing")
                                  : copy("mobilePairing.confirmRevoke", "确认撤销", "Confirm revoke")}
                            </button>
                          </>
                        ) : (
                          <button
                            type="button"
                            className="mpp-btn mpp-btn-danger"
                            disabled={busyKey !== null}
                            data-testid={`mobile-revoke-${dev.device_id}`}
                            onClick={() => setConfirmRevokeId(dev.device_id)}
                          >
                            {accountBoundPairing ? copy("mobilePairing.accountUnpair", "解除配对", "Unpair")
                              : copy("mobilePairing.revoke", "撤销", "Revoke")}
                          </button>
                        )}
                      </div>
                    </li>
                  );
                })}

                {revokedDevices.map((dev) => (
                  <li
                    key={dev.device_id}
                    className="mpp-row"
                    data-testid={`mobile-device-${dev.device_id}`}
                  >
                    <div className="mpp-row-main">
                      <div className="mpp-row-name">
                        <span>{dev.display_name || (accountBoundPairing
                          ? copy("mobilePairing.unnamedDevice", "未命名设备", "Unnamed device") : dev.device_id)}</span>
                        <span className="mpp-pill">
                          {accountBoundPairing ? copy("mobilePairing.accountUnpairedState", "已解除配对", "Unpaired")
                            : copy("mobilePairing.stateRevoked", "已撤销", "Revoked")}
                        </span>
                      </div>
                      {!accountBoundPairing && <span className="mpp-row-meta">{dev.device_id}</span>}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </>
      )}
    </section>
  );
}
