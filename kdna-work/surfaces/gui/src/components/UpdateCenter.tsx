// 更新中心 (step 16, D30) — the second half of the notification entry.
//
// WHAT THIS PAGE IS FOR: "is there a newer build, and why can't you tell me either way?"
// The bell used to open the Inbox and nothing else, and the only place a newer build could be
// reported was the Tauri `UpdateBanner` — which speaks only when a release actually exists. So a
// user asking "am I up to date?" got silence, and the Settings card answered "已是最新版本" even
// when the check had FAILED (its bridge collapsed "feed said nothing newer" and "invoke threw"
// into one `null`).
//
// The page displays each outcome:
//   · unsupported — this window has no updater at all (the browser dev shell);
//   · unavailable — this desktop build has no configured update source;
//   · latest      — the channel's manifest was fetched and there is nothing newer;
//   · available   — the channel's manifest was fetched and names a newer build;
//   · error       — the check did not complete, with the real reason shown, never "已是最新".
//
// It also states the current version, channel, and any configured feed URL.
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  applyUpdateResult,
  checkForUpdateResult,
  currentUpdateChannelResult,
  type UpdateCheckResult,
  type UpdateChannelInfo,
} from "../updates";
import { PageShell } from "./PageShell";
import { PanelHead } from "./IntegrationsView";

const CARD = "rounded-tokcard border border-line bg-panel";
const FIELD_LABEL = "text-caption font-medium text-ink";
const FIELD_HELP = "text-caption text-muted mt-t2 leading-relaxed";
const BTN_ACCENT = "text-caption px-3 py-2 rounded-tok bg-accent text-white shrink-0 disabled:opacity-40";
const BTN_BORDERED =
  "text-caption px-3 py-2 rounded-tok border border-line text-ink hover:bg-paper shrink-0 disabled:opacity-40";

type Phase = "idle" | "checking" | "installing";

export function UpdateCenter() {
  const { t } = useTranslation();
  const [channel, setChannel] = useState<UpdateChannelInfo | null>(null);
  const [channelKnown, setChannelKnown] = useState(false);
  const [result, setResult] = useState<UpdateCheckResult | null>(null);
  const [phase, setPhase] = useState<Phase>("idle");
  const [installError, setInstallError] = useState("");
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  // The channel + feed are facts this build carries (Rust resolves them); they are read once so
  // the page can name the source even before a check runs. `null` = this window has no updater.
  useEffect(() => {
    currentUpdateChannelResult()
      .then((c) => {
        if (!alive.current) return;
        setChannel(c);
        setChannelKnown(true);
      })
      .catch(() => {
        if (alive.current) setChannelKnown(true);
      });
  }, []);

  const runCheck = useCallback(async () => {
    setPhase("checking");
    setInstallError("");
    const next = await checkForUpdateResult();
    if (!alive.current) return;
    setResult(next);
    setPhase("idle");
  }, []);

  const install = async () => {
    setPhase("installing");
    setInstallError("");
    const res = await applyUpdateResult();
    if (!alive.current) return;
    setPhase("idle");
    if (!res.ok) setInstallError(res.message || t("updates.updateFailed"));
  };

  const busy = phase === "checking" || phase === "installing";
  const sourceUnavailable = result?.status === "unavailable" || (result === null && channel?.feed_url === null);

  return (
    <PageShell centered width="max-w-2xl" testId="update-center">
      <PanelHead title={t("updates.centerTitle")} sub={t("updates.centerSub")} />

      {/* What this window can even ask. Stated first, because it decides how to read everything
          below it — and because the browser dev shell genuinely has no updater. */}
      <div className={CARD + " p-5 mb-4"} data-testid="update-channel-card">
        {!channelKnown ? (
          <div className="text-caption text-muted">{t("common.loading")}</div>
        ) : channel ? (
          <>
            <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
              <span className={FIELD_LABEL}>
                {t("updates.channel", { channel: channel.channel })}
              </span>
              <span className="text-caption text-muted">
                {t("updates.currentVersion", { version: channel.version })}
              </span>
            </div>
            {channel.feed_url && (
              <>
                <div className={FIELD_HELP}>{t("updates.centerChannelHelp")}</div>
                <div className="mt-t3 text-caption text-faint break-all" data-testid="update-feed-url">
                  {channel.feed_url}
                </div>
              </>
            )}
          </>
        ) : (
          <div className="text-caption text-muted" data-testid="update-center-unsupported">
            {t("updates.centerNoChannel")}
          </div>
        )}
      </div>

      <div className={CARD + " p-5"}>
        <div className="flex flex-wrap items-center gap-2">
          <button
            className={BTN_BORDERED}
            onClick={runCheck}
            disabled={busy}
            data-testid="update-check"
          >
            {t("updates.checkForUpdates")}
          </button>
          {phase === "checking" && (
            <span className="text-caption text-muted" data-testid="update-checking">
              {t("updates.checkingNow")}
            </span>
          )}
          {phase === "installing" && (
            <span className="text-caption text-muted">{t("updates.installing")}</span>
          )}
          {result?.status === "latest" && (
            <span className="text-caption text-muted" data-testid="update-latest">
              {t("updates.upToDate")}
            </span>
          )}
          {result?.status === "available" && (
            <>
              <span className="text-caption text-ink" data-testid="update-available">
                {t("updates.version", { version: result.info.version })}
              </span>
              <button className={BTN_ACCENT} onClick={install} disabled={busy} data-testid="update-install">
                {t("updates.downloadAndInstall")}
              </button>
            </>
          )}
        </div>

        {/* The honest failure. The headline is plain language; the raw reason rides underneath so
            "it failed" is never a dead end, and the "why it can fail" line names the most likely
            cause for this product: our own release channel may simply have no published build. */}
        {result?.status === "error" && (
          <div className="mt-t3" data-testid="update-error">
            <div className="text-caption text-danger">{t("updates.checkFailedHuman")}</div>
            <div className={FIELD_HELP}>{t("updates.checkFailedWhy")}</div>
            <div className="mt-t2 text-caption text-faint break-all">{result.message}</div>
          </div>
        )}
        {result?.status === "unsupported" && (
          <div className="mt-t3 text-caption text-muted" data-testid="update-unsupported">
            {t("updates.centerCheckUnsupported")}
          </div>
        )}
        {sourceUnavailable && (
          <div className="mt-t3 text-caption text-muted" role="status" data-testid="update-channel-unavailable">
            {t("updates.channelUnavailable")}
          </div>
        )}
        {result?.status === "available" && result.info.body && (
          <div className={FIELD_HELP}>{result.info.body}</div>
        )}
        {installError && <div className="mt-t2 text-caption text-danger">{installError}</div>}
      </div>
    </PageShell>
  );
}
