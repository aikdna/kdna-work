import { useEffect, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { kdnaLineage, type KdnaLineage } from "../api";
import { AsyncNote } from "./AsyncState";
import "./KdnaSpace.css";

// Read manifest metadata only. Browsing never loads a capsule or authorizes use.
export function KdnaAssetOverview({ asset, name, showTitle = true, children }: { asset: string; name: string; showTitle?: boolean; children?: ReactNode }) {
  const { t } = useTranslation();
  const [data, setData] = useState<KdnaLineage | null>(null);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let current = true;
    setData(null); setFailed(false);
    kdnaLineage(asset).then(value => {
      if (!current) return;
      if (!value.ok) setFailed(true); else setData(value);
    }).catch(() => { if (current) setFailed(true); });
    return () => { current = false; };
  }, [asset, retry]);
  return <section className="kdna-file-overview" data-testid="kdna-asset-overview">
    {showTitle && <h2 className="kdna-file-title">{data?.title || name}</h2>}
    {failed ? <div className="mt-4"><AsyncNote kind="error" onRetry={() => setRetry(n => n + 1)} testId="kdna-metadata-error" /></div> :
      !data ? <div className="mt-4"><AsyncNote kind="loading" /></div> : <>
        <h2>{t("kdnaSpace.filePurpose")}</h2>
        <p className="kdna-file-purpose">{data.summary || t("kdnaSpace.fileNoSummary")}</p>
      </>}
    <details className="kdna-file-information"><summary>{t("kdnaSpace.fileInformation")}</summary>
      <dl>
        {!showTitle && data?.title && <div><dt>{t("kdnaSpace.fileTitle")}</dt><dd>{data.title}</dd></div>}
        {data && <><div><dt>{t("welcome.metaCreator")}</dt><dd>{data.creator?.name || t("workbench.notRecorded")}</dd></div><div><dt>{t("welcome.metaVersion")}</dt><dd>{data.version || t("workbench.notRecorded")}</dd></div></>}
        <div className="kdna-file-path"><dt>{t("kdnaSpace.filePath")}</dt><dd>{asset}</dd></div>
      </dl>
      {children}
    </details>
  </section>;
}
