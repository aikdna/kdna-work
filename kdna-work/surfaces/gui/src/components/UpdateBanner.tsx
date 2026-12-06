import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { isUpdateInProgress, listenUpdater, type UpdateInfo } from "../updates";
import { UpdateInstallControls, updateVersionLabel, useUpdateInstallation } from "./UpdateInstallControls";

export function UpdateBanner() {
  const { t } = useTranslation();
  const [info, setInfo] = useState<UpdateInfo | null>(null);
  const [dismissed, setDismissed] = useState(false);
  const installation = useUpdateInstallation();

  useEffect(() => listenUpdater({
    onUpdateAvailable: (update) => {
      setInfo(update);
      setDismissed(false);
    },
  }), []);

  if (!info || dismissed || (installation.phase === "up_to_date" && installation.version === info.version)) {
    return null;
  }

  const busy = isUpdateInProgress(installation);
  const version = busy && "version" in installation ? installation.version : info.version;

  return (
    <div
      className="fixed top-12 left-1/2 -translate-x-1/2 z-[50] w-[360px] max-w-[92vw] bg-panel border border-line rounded-xl shadow-lg px-3.5 py-3"
      data-testid="update-banner"
    >
      <div className="flex items-center gap-2 font-semibold text-caption text-ink">
        {updateVersionLabel(t, version, "available")}
        {!busy && (
          <button type="button" className="ml-auto px-1 text-muted hover:text-ink"
            aria-label={t("common.dismiss")} title={t("common.dismiss")}
            data-testid="update-dismiss" onClick={() => setDismissed(true)}>
            ✕
          </button>
        )}
      </div>
      <div className="mt-2">
        <UpdateInstallControls version={version} installation={installation} actionTestId="update-download"
          buttonClassName="rounded-tok bg-accent px-3 py-1.5 text-caption font-medium text-white" />
      </div>
    </div>
  );
}
