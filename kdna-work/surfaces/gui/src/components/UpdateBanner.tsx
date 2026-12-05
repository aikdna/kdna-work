// Auto-update banner (A1): a quiet card that appears when THIS build's channel
// feed announces a newer version. Download + install is one tap; the updater's
// signature verification runs inside the Rust side, so a tampered or
// wrong-keyed update can never get this far. Dismissible; reappears next launch
// if still outdated.
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  applyUpdateResult,
  listenUpdater,
  type UpdateInfo,
} from "../updates";

type Phase = "idle" | "downloading" | "installing" | "restarting";

export function UpdateBanner() {
  const { t } = useTranslation();
  const [info, setInfo] = useState<UpdateInfo | null>(null);
  const [phase, setPhase] = useState<Phase>("idle");
  const [percent, setPercent] = useState<number>(0);
  const [error, setError] = useState<string | null>(null);
  const [dismissed, setDismissed] = useState(false);
  const running = useRef(false);

  useEffect(() => {
    const unlisten = listenUpdater({
      onUpdateAvailable: (u) => {
        setInfo(u);
        setDismissed(false);
        setError(null);
      },
      onDownloadProgress: (downloaded, total) => {
        if (total && total > 0) setPercent(Math.round((downloaded / total) * 100));
      },
      onInstalled: () => setPhase("restarting"),
      onError: (message) => {
        setPhase("idle");
        setError(message);
      },
    });
    return unlisten;
  }, []);

  if (!info || dismissed) return null;

  const busy = phase === "downloading" || phase === "installing" || phase === "restarting";

  const handleApply = async () => {
    if (running.current) return;
    running.current = true;
    setError(null);
    setPhase("downloading");
    const result = await applyUpdateResult();
    setPhase((current) => current === "restarting" ? current : "idle");
    if (!result.ok) {
      setError(t("updates.updateFailed"));
    }
    running.current = false;
  };

  return (
    <div
      className="fixed top-12 left-1/2 -translate-x-1/2 z-[50] w-[360px] max-w-[92vw] bg-panel border border-line rounded-xl shadow-lg px-3.5 py-3"
      data-testid="update-banner"
    >
      <div className="flex items-center gap-2 text-[13px] font-semibold">
        <span className="w-[7px] h-[7px] rounded-full bg-accent toast-pulse" />
        {t("updates.updateAvailable")}
        <span className="ml-auto text-caption font-medium text-faint">
          {t("updates.channel", { channel: info.channel })}
        </span>
      </div>
      <div className="text-[12.5px] text-muted mt-1">
        {t("updates.version", { version: info.version })}
        {phase === "downloading"
          ? ` · ${t("updates.downloading", { percent })}`
          : phase === "installing"
            ? ` · ${t("updates.installing")}`
            : phase === "restarting"
              ? ` · ${t("updates.installedRestarting")}`
              : ""}
      </div>
      {error && <div className="text-[12px] text-danger mt-1" role="status">{error}</div>}
      <div className="flex items-center gap-3 mt-2">
        <button
          className="text-[12.5px] text-accent font-medium disabled:opacity-50"
          data-testid="update-download"
          disabled={busy}
          onClick={handleApply}
        >
          {t("updates.downloadAndInstall")} ›
        </button>
        {info.body && (
          <span className="text-[12px] text-faint truncate">{info.body}</span>
        )}
        <button
          className="text-[12px] text-faint px-0.5 ml-auto"
          title={t("common.dismiss")}
          data-testid="update-dismiss"
          disabled={busy}
          onClick={() => setDismissed(true)}
        >
          ✕
        </button>
      </div>
    </div>
  );
}
