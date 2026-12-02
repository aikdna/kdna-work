import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Icon } from "./Icon";
import { kdnaSample, type KdnaSampleInfo } from "../api";
import { BTN, BTN_ACCENT } from "./kdna-ui";
import { AsyncNote } from "./AsyncState";

export function KdnaWelcome({ onLoadSample, onCreate, installing }: {
  onLoadSample: () => void; onCreate: () => void; installing: boolean;
}) {
  const { t } = useTranslation();
  const [sample, setSample] = useState<KdnaSampleInfo | null>(null);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let current = true;
    setFailed(false); setSample(null);
    kdnaSample().then(value => { if (current) setSample(value); })
      .catch(() => { if (current) setFailed(true); });
    return () => { current = false; };
  }, [retry]);
  return <section className="kdna-empty" data-testid="kdna-empty">
    <div className="kdna-empty-symbol"><Icon name="diamond" size={28} /></div>
    <h2 className="text-title font-semibold text-ink">{t("workbench.emptyTitle")}</h2>
    <p className="text-body text-muted max-w-md leading-relaxed mt-3">{t("workbench.emptyHint")}</p>
    <button className={BTN_ACCENT + " mt-6"} onClick={event=>{event.currentTarget.focus({preventScroll:true});onCreate();}}>{t("workbench.create")}</button>
    <div className="kdna-sample-note">
      <Icon name="sparkle" size={16} className="shrink-0 text-muted" />
      <div className="flex-1 min-w-0 text-left">
        <p className="text-body font-medium">{t("workbench.sampleTitle")}</p>
        <p className="text-caption text-muted mt-1">{t("workbench.sampleHint")}</p>
        {failed ? <AsyncNote kind="error" onRetry={() => setRetry(n => n + 1)} testId="kdna-sample-error" /> :
          sample && !sample.available ? <p className="text-caption text-muted mt-2">{t("welcome.sampleUnavailable")}</p> : null}
      </div>
      <button className={BTN} onClick={onLoadSample} disabled={installing || !sample?.available}>
        {installing ? t("welcome.loadingSample") : t("workbench.trySample")}
      </button>
    </div>
  </section>;
}
