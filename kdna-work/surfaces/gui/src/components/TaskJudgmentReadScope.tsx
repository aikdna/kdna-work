import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { libraryNativeRead, type LibraryNativeRead, type TaskJudgmentDetail } from "../api";
import { getProtectedAuthorizationReceipt, isZhLocale } from "../api/protectedTask";

export function TaskJudgmentReadScope({ judgment, catalog }: {
  judgment: TaskJudgmentDetail;
  catalog?: LibraryNativeRead | null;
}) {
  const { t, i18n } = useTranslation();
  const zh = isZhLocale(i18n.language);
  const [lookup, setLookup] = useState<LibraryNativeRead | null>(null);
  const { asset, selection } = judgment;
  const protectedReceipt = getProtectedAuthorizationReceipt(judgment);
  const assetId = asset?.asset_id;
  const version = asset?.version;
  const digest = asset?.asset_sha256;
  const canResolve = !!assetId && !!version && typeof digest === "string" && /^sha256:[0-9a-f]{64}$/.test(digest)
    && assetId === selection?.asset_id && version === selection.asset_version;
  // Protected tasks never passively unlock or fetch catalog titles on render.
  const loadCatalog = catalog === undefined && canResolve && !protectedReceipt;

  useEffect(() => {
    if (!loadCatalog || !assetId || !version || !digest) return;
    let live = true;
    void libraryNativeRead({ asset_id: assetId, version, mode: "catalog", catalog_asset_sha256: digest })
      .then(result => { if (live) setLookup(result); })
      .catch(() => { if (live) setLookup(null); });
    return () => { live = false; };
  }, [assetId, version, digest, loadCatalog]);

  const current = catalog === undefined ? lookup : catalog;
  const rows = !protectedReceipt && canResolve && current?.ok && current.asset?.asset_id === assetId
    && current.asset.asset_version === version && current.asset_sha256 === digest ? current.catalog : null;
  const prepared = judgment.read?.body_judgment_ids;
  const chosen = selection?.judgment_ids ?? [];
  const linked = prepared?.filter(id => !chosen.includes(id)) ?? [];
  const groups = [
    { label: t("workJudgment.preparedChosen"), ids: chosen },
    { label: t("workJudgment.preparedLinked"), ids: linked },
  ].filter(group => group.ids.length);
  const list = (ids: string[], showIds: boolean) => (
    <ul className="list-disc space-y-t1 pl-t3">
      {ids.map(id => {
        const matches = rows?.filter(row => row.judgment_id === id);
        const title = matches?.length === 1 ? matches[0].focus?.trim() : undefined;
        return <li key={id}>{!showIds && title ? title : <code className="break-all">{id}</code>}</li>;
      })}
    </ul>
  );
  return (
    <div className="space-y-t2 break-words text-caption text-muted" data-testid="task-judgment-read-scope">
      <p className={prepared ? "font-medium text-ink" : undefined}>
        {prepared ? t("workJudgment.preparedScope", { count: prepared.length }) : t("workJudgment.oldReadScope")}
      </p>
      <dl className="space-y-t2">
        {groups.map(group => <div key={group.label}>
          <dt className="mb-t1 font-medium">{group.label}</dt>
          <dd className="text-ink">{list(group.ids, false)}</dd>
        </div>)}
      </dl>
      {protectedReceipt && (
        <p className="text-caption text-muted" data-testid="task-judgment-protected-scope-note">
          {zh
            ? "个人加密判断仅记录脱敏判断条目编号与密码学授权回执，不落盘任何解密明文。"
            : "Encrypted judgments persist only sanitized judgment IDs and the cryptographic receipt; no decrypted plaintext is written to disk."}
        </p>
      )}
      {rows?.length && groups.length ? <details>
        <summary>{t("workJudgment.scopeIds")}</summary>
        <div className="mt-t1" data-testid="task-judgment-scope-ids">{list([...chosen, ...linked], true)}</div>
      </details> : null}
      <p>{t("workJudgment.browseCatalog")}</p>
    </div>
  );
}
