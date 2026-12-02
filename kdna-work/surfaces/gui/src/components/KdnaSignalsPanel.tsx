import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  kdnaSignalsEnable,
  kdnaSignalsRecord,
  kdnaSignalsStatus,
  kdnaSignalsSummary,
  type KdnaSignalAssetSummary,
} from "../api";
import { BADGE, BADGE_TONES, BTN, HINT, LABEL, T_CAPTION } from "./kdna-ui";

// Wave 8 judgment-in-work evidence loop. Opt-in (off by default), local-only,
// no task content — the user reports whether the active asset helped, and the
// summary is honestly framed as a local usage record, never a quality score.

interface Props {
  assetId: string;
  assetVersion?: string;
}

export function KdnaSignalsPanel({ assetId, assetVersion }: Props) {
  const { t } = useTranslation();
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [summary, setSummary] = useState<KdnaSignalAssetSummary | null>(null);
  const [recorded, setRecorded] = useState<string | null>(null);

    const refresh = useCallback(async () => {
    try {
      const st = await kdnaSignalsStatus();
      setEnabled(st.enabled);
      if (st.enabled) {
        const s = await kdnaSignalsSummary(assetId);
        setSummary(s.assets[0] ?? null);
      }
    } catch {
      setEnabled(false);
    }
  }, [assetId]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  if (enabled === null) return null;

  const toggle = async () => {
    await kdnaSignalsEnable(!enabled);
    setRecorded(null);
    await refresh();
  };

  const report = async (outcome: "helped" | "neutral" | "hindered") => {
    const r = await kdnaSignalsRecord(assetId, outcome, assetVersion ?? "");
    if (r.ok) {
      setRecorded(outcome);
      await refresh();
    }
  };

  if (!enabled) {
    return (
      <div className="mt-3">
        <div className="flex items-center gap-2">
          <span className={LABEL}>{t("panel.signalsTitle")}</span>
          <button className={BTN} onClick={toggle}>
            {t("panel.signalsEnable")}
          </button>
        </div>
        <p className={HINT}>{t("panel.signalsOff")}</p>
      </div>
    );
  }

  return (
    <div className="mt-3">
      <div className="flex items-center gap-2">
        <span className={LABEL}>{t("panel.signalsTitle")}</span>
        <button className={BTN} onClick={toggle}>
          {t("panel.signalsDisable")}
        </button>
      </div>

      <div className="flex items-center gap-2 mt-2">
        <span className={T_CAPTION + " text-muted"}>{t("panel.signalsHelpedPrompt")}</span>
        {(["helped", "neutral", "hindered"] as const).map((o) => (
          <button
            key={o}
            className={recorded === o ? `${BADGE} ${BADGE_TONES.success}` : BTN}
            onClick={() => report(o)}
          >
            {t(`panel.signals_${o}`)}
          </button>
        ))}
      </div>

      {summary && (
        <div className="mt-2">
          <span className={`${BADGE} ${BADGE_TONES.neutral}`}>
            {t("panel.signalsUses", { count: summary.total })}
          </span>
          <span className={T_CAPTION + " text-muted ml-2"}>
            {t("panel.signalsHelped")} {summary.helped} · {t("panel.signalsNeutral")} {summary.neutral} · {t("panel.signalsHindered")} {summary.hindered}
          </span>
          <p className={HINT}>{t("panel.signalsSummary")}</p>
        </div>
      )}
      {!summary && <p className={HINT}>{t("panel.signalsEmpty")}</p>}
    </div>
  );
}
