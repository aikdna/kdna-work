import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  WALL_CHANGED,
  announceWallChanged,
  wallLogout,
  wallStatus,
} from "../api";
import { getWallAuthCopy, type NativeWallStatus } from "../api/wallAuth";
import { BADGE, BADGE_TONES, BTN, CARD } from "./kdna-ui";
import { AsyncNote } from "./AsyncState";
import { AccountBrowserLink } from "./AccountBrowserLink";
import { AccountSignIn } from "./AccountSignIn";

export function AccountSection({
  cloudIdentityEnabled,
}: {
  cloudIdentityEnabled?: boolean;
} = {}) {
  const { t, i18n } = useTranslation();
  const lang: "zh" | "en" = i18n.language === "en" ? "en" : "zh";
  const copy = getWallAuthCopy(lang);
  const [status, setStatus] = useState<NativeWallStatus | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState("");
  const [readFailed, setReadFailed] = useState(false);
  const [signingOut, setSigningOut] = useState(false);
  const read = useRef({ active: false, sequence: 0 });

  const refresh = useCallback(async () => {
    const sequence = ++read.current.sequence;
    try {
      const s = (await wallStatus()) as NativeWallStatus | null;
      if (!read.current.active || sequence !== read.current.sequence) return null;
      // A failed status/vault read cannot establish either a disabled wall or a
      // signed-out identity. Keep known data, visibly stale, until a retry works.
      if (!s || s.vault_unavailable) throw new Error("account-status-unavailable");
      setStatus(s);
      setReadFailed(false);
      return s;
    } catch {
      if (read.current.active && sequence === read.current.sequence) setReadFailed(true);
      return null;
    } finally {
      if (read.current.active && sequence === read.current.sequence) setLoaded(true);
    }
  }, []);

  useEffect(() => {
    read.current.active = true;
    void refresh();
    const onWallChanged = () => { void refresh(); };
    window.addEventListener(WALL_CHANGED, onWallChanged);
    return () => {
      read.current.active = false;
      read.current.sequence++;
      window.removeEventListener(WALL_CHANGED, onWallChanged);
    };
  }, [refresh]);

  const onSignOut = async () => {
    if (signingOut) return;
    setError("");
    setSigningOut(true);
    const result = await wallLogout().catch(() => null);
    setSigningOut(false);
    if (!result?.ok || result.vault_unavailable) {
      setError(t("account.signOutFailed"));
      return;
    }
    // Only confirmed local sign-out may invalidate account-owned UI and drafts.
    announceWallChanged(true);
    void refresh();
  };

  // ---- loading state (honest skeleton: no flash of fake content) ----------
  if (!loaded) {
    return (
      <div className={CARD + " p-t4"} data-testid="account-loading">
        <div className="text-body font-semibold mb-t1">{t("account.title")}</div>
        <p className="text-caption text-muted">{t("account.loading")}</p>
      </div>
    );
  }

  const readError = readFailed ? (
    <AsyncNote kind="error" onRetry={() => { void refresh(); }} testId="account-read-error" />
  ) : null;
  const isActivated = Boolean(
    status && (status.signed_in || status.identity_state === "ACTIVATED_LOCAL"),
  );
  if (!status || (readFailed && !isActivated)) return readError;

  const authAvailable = Boolean(status.auth_available ?? status.enabled);
  const cloudGated =
    status.cloud_signin_enabled === false ||
    status.capabilities?.cloud_identity?.enabled === false ||
    (status.cloud_signin_enabled === undefined && cloudIdentityEnabled === false);

  // Only an explicit disabled response establishes that auth is off.
  if (!authAvailable) {
    return (
      <div className={CARD + " p-t4"} data-testid="account-service-down">
        <div className="text-body font-semibold mb-t1">{t("account.title")}</div>
        <p className="text-caption text-muted">{t("account.serviceUnavailable")}</p>
      </div>
    );
  }

  // ---- state: signed in / locally activated (permanent offline) -------------
  if (isActivated) {
    const permanentLocal =
      status.identity_state === "ACTIVATED_LOCAL" ||
      status.offline_permanent === true ||
      status.identity_state === "GRACE";
    const displayIdentity = status.email_masked || status.email || status.user_id;
    const regionKey = status.region === "domestic" ? "domestic" : "overseas";
    const regionSite = (status.account_base || status.account_urls?.[regionKey] || "").replace(/\/+$/, "");
    const profilePrefix = status.region !== "domestic" && lang !== "en" ? "/zh" : "";
    const showManageLink = Boolean(regionSite) || !cloudGated;

    return (
      <div className="space-y-t4" data-testid="account-identity">
        {readError}
        {error && <p className="text-caption text-danger" role="alert">{error}</p>}
        <div className={CARD + " p-t4"}>
          <div className="text-caption text-muted mb-t2" data-testid="account-region">
            {t(status.region === "domestic" ? "wall.domestic" : "wall.overseas")}
          </div>
          <div className="text-caption text-faint mb-t1">{t("account.signedInAs")}</div>
          <div className="text-body font-medium text-ink" data-testid="account-email-display">
            {displayIdentity}
          </div>
          <div className="flex items-center gap-t2 mt-t2 flex-wrap">
            {!readFailed && (
              <span
                className={BADGE + " " + BADGE_TONES.success}
                data-testid="account-signed-in-badge"
              >
                {permanentLocal ? copy.activatedBadge : t("account.sessionLive")}
              </span>
            )}
          </div>
          {!readFailed && permanentLocal && (
            <p className="text-caption text-muted mt-t2" data-testid="account-offline-note">
              {copy.activatedOfflineNote}
            </p>
          )}
          <div className="mt-t3">
            {showManageLink && (
              <AccountBrowserLink
                destination="profile"
                region={status.region || "overseas"}
                lang={lang}
                className={BTN + " mr-t2"}
                href={`${regionSite}${profilePrefix}/me?lang=${lang}`}
              >
                {t("account.manage")}
              </AccountBrowserLink>
            )}
            <button
              className={BTN}
              onClick={onSignOut}
              disabled={signingOut || readFailed}
              data-testid="account-signout"
            >
              {t(signingOut ? "account.signingOut" : "account.signOut")}
            </button>
          </div>
        </div>
        <p className="text-caption text-faint" data-testid="account-core-note">
          {t("account.coreNeverLocked")}
        </p>
      </div>
    );
  }

  // ---- state: signed out + wall live — native sign-in card ------------------
  return (
    <div className="space-y-t4" data-testid="account-wall">
      <div className={CARD + " p-t6"}>
        <div className="text-body font-semibold">{t("account.title")}</div>
        <p className="text-caption text-muted mt-t1 leading-relaxed">{t("account.sub")}</p>

        {error && (
          <p className="text-caption text-danger mt-t2" role="alert" data-testid="account-error">
            {error}
          </p>
        )}

        <div className="mt-t4">
          {cloudGated ? (
            <div className="rounded-tokmd border border-line bg-paper p-t4" data-testid="account-cloud-gated">
              <div className="text-body font-medium text-ink">{t("account.cloudGatedTitle")}</div>
              <p className="text-caption text-muted mt-t2 leading-relaxed">{t("account.cloudGatedNote")}</p>
            </div>
          ) : (
            <AccountSignIn
              testId="account-signin"
              accountBase={status.account_base}
              accountUrls={status.account_urls}
              onSignedIn={() => {
                announceWallChanged();
                void refresh();
              }}
            />
          )}
        </div>
      </div>

      {/* The trust anchor, visible BEFORE any sign-in:
          an expired or absent entitlement never locks the core. */}
      <p className="text-caption text-faint" data-testid="account-core-note">
        {t("account.coreNeverLocked")}
      </p>
    </div>
  );
}
