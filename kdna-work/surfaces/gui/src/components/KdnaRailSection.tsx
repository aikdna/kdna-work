import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { KdnaActivationRecord, TaskJudgmentDetail } from "../api";
import type { PersonalContextTrace, ReadTrace } from "../types";
import { RailSection } from "./RailSection";

type Load = { state: "loading" | "error" | "ready"; record: KdnaActivationRecord | null };

export interface ActiveContextCitationTarget {
  assetId: string;
  version?: string;
  judgmentId?: string | null;
  title?: string;
}

export function KdnaRailSection({
  open,
  onToggle,
  turnNonce = 0,
  turnKdna,
  kdnaPerTurnKnown = false,
  onOpenPacks,
  onCreate,
  workJudgment,
  onOpenWorkJudgment,
  ephemeral = false,
  soulMuted = false,
  onToggleSoulMuted,
  personalContextTrace = null,
  readTrace = null,
  onOpenCitation,
}: {
  open?: boolean;
  onToggle?: () => void;
  /** Retained for caller compatibility; global single-asset activation display is retired. */
  load?: Load;
  onRetry?: () => void;
  model?: string;
  turnNonce?: number;
  turnKdna?: { title: string } | null;
  kdnaPerTurnKnown?: boolean;
  onOpenPacks?: () => void;
  onCreate?: () => void;
  workJudgment?: TaskJudgmentDetail;
  onOpenWorkJudgment?: () => void;
  ephemeral?: boolean;
  soulMuted?: boolean;
  onToggleSoulMuted?: () => void;
  personalContextTrace?: PersonalContextTrace | null;
  readTrace?: ReadTrace | null;
  onOpenCitation?: (target: ActiveContextCitationTarget) => void;
}) {
  const { t } = useTranslation();
  const [pulse, setPulse] = useState(false);

  const domainAssets = useMemo(() => {
    const map = new Map<
      string,
      {
        assetId: string;
        version?: string;
        title: string;
        readCount?: number;
        citedCount?: number;
        firstJudgmentId?: string | null;
      }
    >();
    if (readTrace?.assets?.length) {
      for (const a of readTrace.assets) {
        const key = `${a.asset_id}@${a.asset_version || ""}`;
        map.set(key, {
          assetId: a.asset_id,
          version: a.asset_version,
          title: a.title || a.asset_id,
          readCount: a.read_judgment_ids.length,
          citedCount: a.cited_judgment_ids.length,
          firstJudgmentId: a.cited_judgment_ids[0] ?? a.read_judgment_ids[0] ?? null,
        });
      }
    }
    const loaded = workJudgment?.loaded_assets || [];
    for (const item of loaded) {
      if (!item.asset) continue;
      const key = `${item.asset.asset_id}@${item.asset.version || ""}`;
      if (!map.has(key)) {
        map.set(key, {
          assetId: item.asset.asset_id,
          version: item.asset.version,
          title: item.asset.title || item.asset.asset_id,
        });
      }
    }
    const selected = workJudgment?.assets?.length
      ? workJudgment.assets
      : workJudgment?.asset
        ? [workJudgment.asset]
        : [];
    for (const asset of selected) {
      const key = `${asset.asset_id}@${asset.version || ""}`;
      if (!map.has(key)) {
        map.set(key, {
          assetId: asset.asset_id,
          version: asset.version,
          title: asset.title || asset.asset_id,
        });
      }
    }
    return [...map.values()];
  }, [readTrace, workJudgment]);

  const lastNonce = useRef(turnNonce);
  const pulseTimer = useRef<number>();
  useEffect(() => () => window.clearTimeout(pulseTimer.current), []);
  useEffect(() => {
    if (turnNonce === lastNonce.current) return;
    lastNonce.current = turnNonce;
    const activeTurn = kdnaPerTurnKnown
      ? Boolean(turnKdna || domainAssets.length > 0 || personalContextTrace?.soul_active)
      : Boolean(domainAssets.length > 0 || personalContextTrace?.soul_active);
    window.clearTimeout(pulseTimer.current);
    setPulse(activeTurn);
    if (activeTurn) pulseTimer.current = window.setTimeout(() => setPulse(false), 2500);
  }, [turnNonce, turnKdna, kdnaPerTurnKnown, domainAssets.length, personalContextTrace?.soul_active]);

  const isEphemeral = ephemeral || Boolean(personalContextTrace?.ephemeral);
  const soulActive = !soulMuted && Boolean(personalContextTrace?.soul_active);
  const soulTopicCount = personalContextTrace?.soul_topic_count ?? 0;
  const memoryCount = personalContextTrace?.memory_count ?? 0;
  const isPureMode = workJudgment?.mode === "none" || readTrace?.mode === "none";

  return (
    <RailSection
      title={t("railKdna.activeContextTitle")}
      open={open}
      onToggle={onToggle}
      action={
        isEphemeral ? (
          <span className="active-context-ephemeral-badge" data-testid="active-context-ephemeral">
            {t("railKdna.ephemeralBadge")}
          </span>
        ) : undefined
      }
    >
      <div className="active-context-panel" data-testid="active-context-panel">
        <div className="active-context-layer" data-testid="active-context-soul">
          <div className="active-context-layer-head">
            <span className="active-context-layer-title">{t("railKdna.layerSoul")}</span>
            {onToggleSoulMuted && (
              <button
                type="button"
                className="text-caption text-accent hover:underline"
                data-testid="active-context-soul-mute"
                onClick={onToggleSoulMuted}
              >
                {soulMuted ? t("railKdna.layerSoulUnmuteBtn") : t("railKdna.layerSoulMuteBtn")}
              </button>
            )}
          </div>
          <p className="rail-muted" data-testid="active-context-soul-status">
            {soulMuted
              ? t("railKdna.layerSoulMuted")
              : soulActive
                ? soulTopicCount > 0
                  ? t("railKdna.layerSoulActive", { count: soulTopicCount })
                  : t("railKdna.layerSoulActiveSimple")
                : t("railKdna.layerSoulNone")}
          </p>
        </div>

        <div className="active-context-layer" data-testid="active-context-memory">
          <div className="active-context-layer-head">
            <span className="active-context-layer-title">{t("railKdna.layerMemory")}</span>
          </div>
          <p className="rail-muted" data-testid="active-context-memory-status">
            {isEphemeral
              ? t("railKdna.layerMemoryEphemeral")
              : memoryCount > 0
                ? t("railKdna.layerMemoryActive", { count: memoryCount })
                : t("railKdna.layerMemoryIdle")}
          </p>
        </div>

        <div className="active-context-layer" data-testid="active-context-domain">
          <div className="active-context-layer-head">
            <span className="active-context-layer-title">{t("railKdna.layerDomain")}</span>
          </div>
          {domainAssets.length > 0 ? (
            <div className="active-context-asset-list">
              {domainAssets.map((asset) => (
                <button
                  key={`${asset.assetId}@${asset.version || ""}`}
                  type="button"
                  className="active-context-asset-btn"
                  data-testid="active-context-asset"
                  onClick={() => {
                    if (onOpenCitation) {
                      onOpenCitation({
                        assetId: asset.assetId,
                        version: asset.version,
                        judgmentId: asset.firstJudgmentId ?? null,
                        title: asset.title,
                      });
                    } else {
                      onOpenWorkJudgment?.();
                    }
                  }}
                  disabled={!onOpenCitation && !onOpenWorkJudgment}
                >
                  <span className="truncate font-medium">{asset.title}</span>
                  {asset.version && (
                    <span className="text-micro text-faint font-mono shrink-0">v{asset.version}</span>
                  )}
                  {typeof asset.readCount === "number" && (
                    <span className="text-micro text-faint shrink-0">
                      {t("turnAttribution.readTraceReadSummary", {
                        read: asset.readCount,
                        cited: asset.citedCount ?? 0,
                      })}
                    </span>
                  )}
                </button>
              ))}
            </div>
          ) : (
            <p className="rail-muted" data-testid="active-context-domain-status">
              {isPureMode ? t("railKdna.layerDomainPure") : readTrace?.mode === "auto"
                ? t("workJudgment.autoReceiptEmpty") : t("railKdna.layerDomainAuto")}
            </p>
          )}
        </div>

        {pulse && (
          <div className="text-caption text-accent flex items-center gap-t1" data-testid="rail-kdna-pulse">
            <span className="w-t1 h-t1 rounded-pill bg-accent animate-pulse" aria-hidden />
            {t("railKdna.injectedThisTurn")}
          </div>
        )}

        <div className="rail-actions mt-2">
          {onOpenPacks && (
            <button
              type="button"
              className="text-caption text-accent hover:underline"
              onClick={onOpenPacks}
              data-testid="rail-kdna-pick"
            >
              {t("railKdna.openLibrary")}
            </button>
          )}
          {onCreate && (
            <button
              type="button"
              className="text-caption text-accent hover:underline"
              onClick={(event) => {
                event.currentTarget.focus({ preventScroll: true });
                onCreate();
              }}
              data-testid="rail-kdna-create"
            >
              {t("railKdna.create")}
            </button>
          )}
        </div>
      </div>
    </RailSection>
  );
}
