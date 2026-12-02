import { PageTitle, PageBack } from "./PageShell";
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { kdnaLineage, type KdnaLineage } from "../api";
import { BADGE, BADGE_TONES, CARD, SKEL, T_BODY, T_CAPTION, T_HEADING, T_LABEL } from "./kdna-ui";

// KDNA lineage / provenance view (Phase 9) — visualizes the *actual* provenance
// a .kdna container carries: manifest identity, lineage type (original / fork /
// derived), creator, version history (changelog) and development stages. It
// renders only real fields; when the backend falls back to the CLI (no
// structured lineage) it says so rather than drawing a fake graph.


const LINEAGE_TONES: Record<string, string> = {
  original: BADGE_TONES.success,
  fork: BADGE_TONES.warning,
  derived: BADGE_TONES.info,
};

function Field({ label, value }: { label: string; value?: string | null }) {
  return (
    <div className="flex flex-col gap-0.5">
      <span className={T_LABEL + " uppercase text-muted"}>{label}</span>
      <span className={T_BODY + " text-ink break-all"}>{value || "—"}</span>
    </div>
  );
}

export function KdnaLineageView({
  asset,
  onBack,
}: {
  asset: string;
  onBack: () => void;
}) {
  const { t } = useTranslation();
  const [data, setData] = useState<KdnaLineage | null>(null);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setData(await kdnaLineage(asset));
    } finally {
      setLoading(false);
    }
  }, [asset]);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <div className="kdna-view-enter max-w-3xl mx-auto">
      <div className="flex items-center justify-between mb-4">
        <div>
          <PageTitle>{t("lineage.title")}</PageTitle>
          <p className={T_CAPTION + " text-muted mt-1 break-all"}>{asset}</p>
        </div>
        <PageBack label={t("common.back")} onClick={onBack}/>
      </div>

      {loading && (
        <div className="flex flex-col gap-4" aria-hidden>
          <div className={CARD + " p-4"}>
            <div className="flex items-center gap-2 mb-4">
              <span className={SKEL + " h-4 w-40"} />
              <span className={SKEL + " h-4 w-16 rounded-full"} />
            </div>
            <div className="grid grid-cols-2 gap-x-6 gap-y-3">
              {[0, 1, 2, 3].map((i) => (
                <div key={i} className="flex flex-col gap-1.5">
                  <span className={SKEL + " h-2.5 w-16"} />
                  <span className={SKEL + " h-3 w-36"} />
                </div>
              ))}
            </div>
          </div>
          <div className={CARD + " p-4"}>
            <div className={SKEL + " h-3.5 w-28 mb-3"} />
            <div className={SKEL + " h-2.5 w-full mb-2"} />
            <div className={SKEL + " h-2.5 w-3/4"} />
          </div>
        </div>
      )}

      {!loading && data && !data.ok && (
        <div className={CARD + " p-4"}>
          <p className={T_BODY + " text-danger"}>
            {t("lineage.readFailed", { error: data.error || t("lineage.unknownError") })}
          </p>
        </div>
      )}

      {!loading && data?.ok && data.lineage === null && (
        <div className={CARD + " p-4"}>
          <p className={T_BODY + " text-ink"}>
            {t("lineage.cliFallback")}
          </p>
          {data.core_fallback_reason && (
            <p className={T_CAPTION + " text-muted mt-1"}>{data.core_fallback_reason}</p>
          )}
        </div>
      )}

      {!loading && data?.ok && data.lineage && (
        <div className="flex flex-col gap-4">
          {/* Identity + lineage badge */}
          <div className={CARD + " p-4"}>
            <div className="flex items-center gap-2 mb-3">
              <span className="text-[14px] font-medium text-ink">{data.title || data.asset_id}</span>
              {(() => {
                const lt = data.lineage?.type || "original";
                const tone = LINEAGE_TONES[lt] || BADGE_TONES.neutral;
                return (
                  <span className={BADGE + " rounded-full " + tone}>
                    {t(`lineage.types.${lt}`, { defaultValue: lt })}
                  </span>
                );
              })()}
              {data.version && (
                <span className={BADGE + " rounded-full " + BADGE_TONES.neutral}>
                  v{data.version}
                </span>
              )}
            </div>
            <div className="grid grid-cols-2 gap-x-6 gap-y-3">
              <Field label={t("lineage.fields.assetId")} value={data.asset_id} />
              <Field label={t("lineage.fields.assetUid")} value={data.asset_uid} />
              <Field label={t("lineage.fields.type")} value={data.asset_type} />
              <Field label={t("lineage.fields.license")} value={data.license} />
              <Field label={t("lineage.fields.creator")} value={data.creator?.name} />
              <Field label={t("lineage.fields.creatorId")} value={data.creator?.id} />
              <Field label={t("lineage.fields.createdAt")} value={data.created_at} />
              <Field label={t("lineage.fields.updatedAt")} value={data.updated_at} />
            </div>

            {/* Lineage pointers */}
            {(data.lineage.fork_of || data.lineage.derived_from) && (
              <div className="mt-4 pt-3 border-t border-line flex flex-col gap-1.5">
                {data.lineage.fork_of && (
                  <div className={T_CAPTION + " text-ink"}>
                    <span className="text-muted">fork_of → </span>
                    <span className="break-all">{data.lineage.fork_of}</span>
                  </div>
                )}
                {data.lineage.derived_from && (
                  <div className={T_CAPTION + " text-ink"}>
                    <span className="text-muted">derived_from → </span>
                    <span className="break-all">{data.lineage.derived_from}</span>
                  </div>
                )}
              </div>
            )}
          </div>

          {/* Version history timeline */}
          <div className={CARD + " p-4"}>
            <h3 className={T_HEADING + " text-ink mb-3"}>{t("lineage.changelogTitle")}</h3>
            {data.changelog && data.changelog.length > 0 ? (
              <ol className="relative border-l border-line ml-1.5 flex flex-col gap-3">
                {data.changelog.map((c, i) => (
                  <li key={i} className="pl-4">
                    <span className="absolute -left-[5px] mt-1 w-2.5 h-2.5 rounded-full bg-accent" />
                    <div className="flex items-center gap-2">
                      <span className={T_BODY + " font-medium text-ink"}>v{c.version}</span>
                      {c.date && <span className={T_CAPTION + " text-muted"}>{c.date}</span>}
                    </div>
                    {c.changes && (
                      <p className={T_CAPTION + " text-muted mt-0.5"}>{c.changes}</p>
                    )}
                  </li>
                ))}
              </ol>
            ) : (
              <p className={T_CAPTION + " text-muted"}>{t("lineage.noChangelog")}</p>
            )}
          </div>

          {/* Development stages */}
          {data.stages && data.stages.length > 0 && (
            <div className={CARD + " p-4"}>
              <h3 className={T_HEADING + " text-ink mb-3"}>{t("lineage.stagesTitle")}</h3>
              <div className="flex flex-col gap-2">
                {data.stages.map((s, i) => (
                  <div key={s.id || i} className="flex items-start gap-3">
                    <span className={T_LABEL + " text-muted w-5 shrink-0 pt-0.5"}>
                      {i + 1}
                    </span>
                    <div>
                      <div className="flex items-center gap-2">
                        <span className={T_BODY + " text-ink"}>{s.name}</span>
                        {s.level && (
                          <span className={BADGE + " " + BADGE_TONES.neutral}>
                            {s.level}
                          </span>
                        )}
                      </div>
                      {s.description && (
                        <p className={T_CAPTION + " text-muted mt-0.5"}>{s.description}</p>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
