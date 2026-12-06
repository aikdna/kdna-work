import { useSyncExternalStore } from "react";
import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";
import {
  getUpdateInstallation,
  startUpdateInstallation,
  subscribeUpdateInstallation,
  type UpdateInstallation,
} from "../updates";

const PHASE_LABELS = {
  preparing: "updates.preparing",
  verifying: "updates.verifying",
  installing: "updates.installing",
  restarting: "updates.installedRestarting",
} as const;

const VERSION_LABELS = {
  available: { preview: "updates.newPreviewVersion", release: "updates.newVersion" },
  current: { preview: "updates.currentPreviewVersion", release: "updates.currentVersion" },
} as const;

export function updateVersionLabel(t: TFunction, version: string, context: keyof typeof VERSION_LABELS) {
  const kind = version.startsWith("0.") ? "preview" : "release";
  return t(VERSION_LABELS[context][kind], { version });
}

export function useUpdateInstallation() {
  return useSyncExternalStore(subscribeUpdateInstallation, getUpdateInstallation, getUpdateInstallation);
}

type Props = {
  version: string;
  installation: UpdateInstallation;
  buttonClassName: string;
  actionTestId?: string;
  disabled?: boolean;
};

export function UpdateInstallControls({ version, installation, buttonClassName, actionTestId, disabled }: Props) {
  const { i18n, t } = useTranslation();
  if (installation.phase === "downloading") {
    const { downloaded_bytes: downloaded, total_bytes: total } = installation;
    const validDownload = Number.isSafeInteger(downloaded) && downloaded > 0;
    const percent = validDownload && total !== null && Number.isSafeInteger(total) && total >= downloaded
      ? downloaded / total * 100
      : null;
    let label = t("updates.downloadingUnknown");
    if (percent !== null) {
      label = percent < 1 ? t("updates.downloadingLessThanOne") : t("updates.downloading", { percent: Math.floor(percent) });
    } else if (validDownload) {
      label = t("updates.downloadingBytes", { bytes: new Intl.NumberFormat(i18n.language).format(downloaded) });
    }
    return (
      <div className="grid gap-1 text-caption text-muted">
        <span>{label}</span>
        <progress className="h-1.5 w-full min-w-32 accent-accent" aria-label={t("updates.downloadingUnknown")}
          value={percent ?? undefined} max={100} />
      </div>
    );
  }

  const phase = installation.phase;
  switch (phase) {
    case "preparing":
    case "verifying":
    case "installing":
    case "restarting":
      return <span className="text-caption text-muted" role="status">{t(PHASE_LABELS[phase])}</span>;
  }

  const sameVersion = "version" in installation && installation.version === version;
  if (phase === "up_to_date" && sameVersion) {
    return <span className="text-caption text-muted" role="status">{t("updates.upToDate")}</span>;
  }

  const failed = phase === "failed" && sameVersion;
  return (
    <div className="flex flex-wrap items-center gap-2">
      {failed && <span className="text-caption text-danger" role="status">{t("updates.updateFailed")}</span>}
      <button type="button" className={buttonClassName} data-testid={actionTestId} disabled={disabled}
        onClick={() => void startUpdateInstallation(version)}>
        {failed ? t("updates.retry") : t("updates.downloadAndInstall")}
      </button>
    </div>
  );
}
