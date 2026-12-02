import { PageTitle, PageBack } from "./PageShell";
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  kdnaMcpHostDir,
  kdnaMcpInstall,
  kdnaMcpReadiness,
  kdnaMcpStatus,
  kdnaMcpVerify,
  type KdnaMcpHostDirResult,
  type KdnaMcpInstallResult,
  type KdnaMcpReadiness,
  type KdnaMcpStatus,
  type KdnaMcpVerifyResult,
} from "../api";
import { BADGE, BADGE_TONES, BTN, BTN_ACCENT, CARD, SKEL, T_CAPTION, T_HEADING } from "./kdna-ui";

// KDNA MCP bridge panel (Phase 8) — the Host-side surface for connecting the
// official three-tool workspace server. Honest by design: it reports exactly
// what is ready and what is blocked upstream (the server is a Development
// Preview), and never fabricates a connection or a consent file.


function CheckRow({ label, ok, detail }: { label: string; ok: boolean; detail: string }) {
  const { t } = useTranslation();
  return (
    <div className="flex items-start gap-2.5 py-1.5">
      <span
        aria-hidden
        className={
          "mt-0.5 w-4 h-4 rounded-full flex items-center justify-center text-[10px] font-bold shrink-0 " +
          (ok ? BADGE_TONES.success : BADGE_TONES.danger)
        }
      >
        {ok ? "✓" : "✗"}
      </span>
      <div className="min-w-0">
        <div className="text-[12.5px] font-medium text-ink">
          {label}
          <span className="sr-only"> · {ok ? t("mcp.checkOk") : t("mcp.checkFail")}</span>
        </div>
        <div className={T_CAPTION + " text-muted break-words"}>{detail}</div>
      </div>
    </div>
  );
}

export function KdnaMcpPanel({ onBack }: { onBack: () => void }) {
  const { t } = useTranslation();
  const [readiness, setReadiness] = useState<KdnaMcpReadiness | null>(null);
  const [status, setStatus] = useState<KdnaMcpStatus | null>(null);
  const [hostDir, setHostDir] = useState<KdnaMcpHostDirResult | null>(null);
  const [installResult, setInstallResult] = useState<KdnaMcpInstallResult | null>(null);
  const [verifyResult, setVerifyResult] = useState<KdnaMcpVerifyResult | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  // True only until the first readiness/status fetch settles (drives skeleton).
  const [initialLoading, setInitialLoading] = useState(true);

  const refresh = useCallback(async () => {
    setBusy("load");
    setError(null);
    try {
      const [r, s] = await Promise.all([kdnaMcpReadiness(), kdnaMcpStatus()]);
      setReadiness(r);
      setStatus(s);
    } catch {
      setError(t("mcp.connectFailed"));
    } finally {
      setBusy(null);
      setInitialLoading(false);
    }
  }, [t]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const prepareHostDir = async () => {
    setBusy("hostdir");
    setError(null);
    try {
      const r = await kdnaMcpHostDir();
      setHostDir(r);
    } catch {
      setError(t("mcp.hostDirFailed"));
    } finally {
      setBusy(null);
    }
  };

  const doInstall = async () => {
    setBusy("install");
    setError(null);
    setInstallResult(null);
    try {
      const r = await kdnaMcpInstall({
        consent_file: hostDir?.consent_file,
        host_dir: hostDir?.host_dir,
      });
      setInstallResult(r);
      if (r.ok) await refresh();
    } catch {
      setError(t("mcp.installFailed"));
    } finally {
      setBusy(null);
    }
  };

  const doVerify = async () => {
    setBusy("verify");
    setError(null);
    setVerifyResult(null);
    try {
      const r = await kdnaMcpVerify();
      setVerifyResult(r);
    } catch {
      setError(t("mcp.verifyFailed"));
    } finally {
      setBusy(null);
    }
  };

  const configured = status?.configured ?? false;
  const connStatus = status?.connection?.status;

  return (
    <div className="kdna-view-enter space-y-4">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <PageTitle>{t("mcp.title")}</PageTitle>
          <p className={T_CAPTION + " text-muted mt-1 max-w-xl"}>
            {t("mcp.subtitle")}
          </p>
        </div>
        <PageBack label={t("common.back")} onClick={onBack}/>
      </div>

      {error && <div className={CARD + " p-3 text-[12.5px] text-danger"}>{error}</div>}

      {/* Readiness checklist (skeleton on first load) */}
      {initialLoading && !readiness && !error && (
        <div className={CARD + " p-4"} aria-hidden>
          <div className="flex items-center justify-between mb-2">
            <span className={SKEL + " h-3.5 w-24"} />
            <span className={SKEL + " h-4 w-16"} />
          </div>
          <div className="divide-y divide-line/50">
            {[0, 1, 2].map((i) => (
              <div key={i} className="flex items-start gap-2.5 py-2.5">
                <span className={SKEL + " mt-0.5 w-4 h-4 rounded-full shrink-0"} />
                <div className="flex-1">
                  <div className={SKEL + " h-3 w-32"} />
                  <div className={SKEL + " h-2.5 w-56 mt-1.5"} />
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
      {readiness && (
        <div className={CARD + " p-4"}>
          <div className="flex items-center justify-between mb-2">
            <div className={T_HEADING + " text-ink"}>{t("mcp.readiness")}</div>
            <span className={BADGE + " " + (readiness.installable ? BADGE_TONES.success : BADGE_TONES.warning)}>
              {readiness.installable ? t("mcp.installable") : t("mcp.notInstallable")}
            </span>
          </div>
          <div className="divide-y divide-line/50">
            {Object.entries(readiness.checks).map(([key, chk]) => (
              <CheckRow
                key={key}
                label={t(`mcp.checks.${key}`, { defaultValue: key })}
                ok={chk.ok}
                detail={chk.detail}
              />
            ))}
          </div>
          {!readiness.installable && (
            <div className="mt-3 rounded-lg bg-warnSoft border border-warnInk/25 p-3 text-[12px] text-warnInk leading-relaxed">
              {t("mcp.previewNote")}
            </div>
          )}
        </div>
      )}

      {/* Connection status (when configured) */}
      {configured && (
        <div className={CARD + " p-4"}>
          <div className="flex items-center justify-between mb-2">
            <div className={T_HEADING + " text-ink"}>{t("mcp.connStatus")}</div>
            <span className={BADGE + " " + (connStatus === "connected" ? BADGE_TONES.success : BADGE_TONES.neutral)}>
              {connStatus || "configured"}
            </span>
          </div>
          {status?.connection && (
            <div className={T_CAPTION + " text-muted space-y-1"}>
              <div>{t("mcp.transport", { value: status.connection.transport })}</div>
              <div>
                {t("mcp.approvalGate", {
                  value: status.connection.requires_approval ? t("mcp.gateOn") : t("mcp.gateOff"),
                })}
              </div>
              {status.connection.tool_count != null && (
                <div>{t("mcp.toolCount", { count: status.connection.tool_count })}</div>
              )}
              {status.connection.last_error && (
                <div className="text-danger">{t("mcp.connError", { error: status.connection.last_error })}</div>
              )}
            </div>
          )}
          <div className="mt-3">
            <button
              className={BTN_ACCENT}
              disabled={busy === "verify"}
              onClick={doVerify}
            >
              {busy === "verify" ? t("mcp.verifying") : t("mcp.verifyBtn")}
            </button>
          </div>
          {verifyResult && (
            <div
              className={
                "mt-3 rounded-lg p-3 text-[12px] border " +
                (verifyResult.ok
                  ? "bg-okSoft border-okLine text-ok"
                  : "bg-dangerSoft border-danger/25 text-danger")
              }
            >
              {verifyResult.connected ? (
                <>
                  <div className="font-semibold mb-1">
                    {verifyResult.ok ? t("mcp.boundaryOk") : t("mcp.boundaryBad")}
                  </div>
                  <div>{verifyResult.boundary?.detail}</div>
                  {verifyResult.tools && verifyResult.tools.length > 0 && (
                    <ul className="mt-1.5 space-y-0.5">
                      {verifyResult.tools.map((t) => (
                        <li key={t.name} className="font-mono text-[11px]">
                          {t.name}
                        </li>
                      ))}
                    </ul>
                  )}
                </>
              ) : (
                <div>{t("mcp.connectFailedDetail", { error: verifyResult.error })}</div>
              )}
            </div>
          )}
        </div>
      )}

      {/* Install flow (only when installable and not yet configured) */}
      {readiness?.installable && !configured && (
        <div className={CARD + " p-4"}>
          <div className={T_HEADING + " text-ink mb-2"}>{t("mcp.installTitle")}</div>
          <p className={T_CAPTION + " text-muted mb-3 leading-relaxed"}>
            {t("mcp.installHelp")}
          </p>

          <div className="flex items-center gap-2 mb-3">
            <button
              className={BTN}
              disabled={busy === "hostdir"}
              onClick={prepareHostDir}
            >
              {busy === "hostdir" ? t("mcp.preparing") : t("mcp.prepareHostDir")}
            </button>
            {hostDir && (
              <span className="text-[11px] text-ok">✓ {hostDir.host_dir}</span>
            )}
          </div>

          {hostDir && (
            <div className="rounded-lg bg-paper border border-line p-3 mb-3 text-[12px] text-muted space-y-1">
              <div>
                {t("mcp.hostDirLabel")}<span className="font-mono text-ink">{hostDir.host_dir}</span>
              </div>
              <div>
                {t("mcp.consentPathLabel")}
                <span className="font-mono text-ink">{hostDir.consent_file}</span>
              </div>
              <div className={hostDir.consent_exists ? "text-ok" : "text-warnInk"}>
                {hostDir.consent_exists
                  ? t("mcp.consentExists")
                  : t("mcp.consentMissing")}
              </div>
              <div className="text-muted pt-1">{hostDir.note}</div>
            </div>
          )}

          <button
            className={BTN_ACCENT}
            disabled={busy === "install" || !hostDir}
            onClick={doInstall}
          >
            {busy === "install" ? t("mcp.registering") : t("mcp.registerBtn")}
          </button>

          {installResult && (
            <div
              className={
                "mt-3 rounded-lg p-3 text-[12px] border " +
                (installResult.ok
                  ? "bg-okSoft border-okLine text-ok"
                  : "bg-dangerSoft border-danger/25 text-danger")
              }
            >
              {installResult.ok ? (
                <div>{t("mcp.registered", { name: installResult.server_name })}</div>
              ) : (
                <div>
                  <div className="font-semibold mb-1">{t("mcp.registerRejected")}</div>
                  <div>{installResult.error}</div>
                  {installResult.expected_consent_file && (
                    <div className="mt-1 font-mono text-[11px]">
                      {t("mcp.expectedConsent", { path: installResult.expected_consent_file })}
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* Footer: normative note */}
      <div className={T_CAPTION + " text-muted leading-relaxed"}>
        {t("mcp.footer")}
      </div>
    </div>
  );
}
