import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { getSettings, type KdnaActivationRecord } from "../api";
import { AsyncNote } from "./AsyncState";
import { RailSection } from "./RailSection";

// The session's active judgment (KDNA), rendered as the side panel's 判断 tab. Identity before
// status — this view answers "what is this session working by" while the KDNA panel stays the
// management surface (read-only here + doorways).
//
// The FACT is fetched once by the app (owner decision 2026-09-16, D6 rev): the same activation
// record feeds the session-header chip, which has to be right even with the side panel closed —
// two fetchers would be two chances to disagree. The section therefore renders the `load` it
// is handed and reports retry upward; only the rendering-tier lookup (settings, not the
// judgment) is still its own.
//
// Honesty contract (reviewer-mandated, narrative baseline §4 + §3.4):
//   · Block B states INJECTION facts only — "this session works by 《X》,
//     compact/full tier, vN". No per-turn "followed these axioms" list: the
//     engine injects the whole capsule; per-axiom compliance arrives only
//     with decision_audit/deviation-gate data (upgrade slot, not faked now).
//   · The boundary line states the protocol fact: single asset is the
//     default path; multi-asset needs an explicit composition contract
//     (Cluster = protocol-defined advanced capability, not implicit
//     orchestration). Never "not enabled".
//   · The live pulse says "injected this turn" — a fact, because
//     active_capsule_block runs on every turn whenever an asset is active.
type Load = { state: "loading" | "error" | "ready"; record: KdnaActivationRecord | null };

export function KdnaRailSection({
  open,
  onToggle,
  load,
  onRetry,
  model,
  turnNonce,
  turnKdna,
  kdnaPerTurnKnown = false,
  onOpenPacks,
  onCreate,
  workJudgment,
  onOpenWorkJudgment,
}: {
  // `open`/`onToggle` are gone with the accordion rail: the tab IS the visibility control.
  open?: boolean;
  onToggle?: () => void;
  // The activation fact, owned by the app (see the header comment).
  load: Load;
  onRetry?: () => void;
  model: string;
  turnNonce: number;
  // Per-turn attribution (narrative baseline §7 #4): the LAST turn_start's kdna.
  // When the backend speaks per-turn, the pulse only fires on a turn that
  // ACTUALLY carried this judgment — a ledger-active asset activated after the
  // engine was built was never injected and must not claim "injected this turn".
  turnKdna?: { title: string } | null;
  kdnaPerTurnKnown?: boolean;
  onOpenPacks?: () => void;
  onCreate?: () => void;
  workJudgment?: import("../api").TaskJudgmentDetail;
  onOpenWorkJudgment?: () => void;
}) {
  const { t } = useTranslation();
  const [tier, setTier] = useState<"compact" | "full" | null>(null);
  const [pulse, setPulse] = useState(false);

  // Rendering tier (compact/full) comes from settings × the active model — not from the
  // judgment, so it stays a local lookup. A failure leaves the tier unknown rather than
  // guessing one.
  const reloadTier = useCallback(() => {
    getSettings()
      .then((s) => {
        const inj = s.kdna_injection;
        setTier(
          inj ? (inj.small_tier.models.includes(model) ? inj.small_tier.rendering : inj.cloud_tier.rendering) : null,
        );
      })
      .catch(() => setTier(null));
  }, [model]);

  useEffect(() => {
    if (load.state !== "ready") return;
    reloadTier();
  }, [load.state, reloadTier]);

  // Live indicator: a turn landing while an asset is active means the capsule
  // was injected for it (per-turn injection is unconditional by construction).
  // Fires on NONCE changes only — a resolving fetch must not pulse.
  //
  // Per-turn honesty: when the backend sends per-turn kdna, the pulse requires a
  // turn that ACTUALLY carried this judgment (turnKdna truthy). A ledger-active
  // asset activated after the engine was built is NOT injected into this engine,
  // so it must not pulse. Old sidecars (kdnaPerTurnKnown=false) keep the legacy
  // "any turn while the ledger shows active" behavior.
  const lastNonce = useRef(turnNonce);
  useEffect(() => {
    if (turnNonce === lastNonce.current) return;
    lastNonce.current = turnNonce;
    const injected = kdnaPerTurnKnown ? !!turnKdna : !!load.record;
    if (!injected) return;
    setPulse(true);
    const id = setTimeout(() => setPulse(false), 2500);
    return () => clearTimeout(id);
  }, [turnNonce, load.record, turnKdna, kdnaPerTurnKnown]);

  const rec = load.record;
  const title = rec?.name || rec?.asset_id || "";

  if (workJudgment?.mode === "auto") {
    const loaded = workJudgment.loaded_assets || [];
    return (
      <RailSection title={t("railKdna.title")} open={open} onToggle={onToggle}>
        {loaded.length === 0 ? (
          <p className="rail-muted">{t("workJudgment.railAutoIdle")}</p>
        ) : (
          <div className="flex flex-col gap-1.5">
            <p className="rail-muted">{t("workJudgment.railAutoLoaded", { count: loaded.length })}</p>
            {loaded.map((item) =>
              item.asset ? (
                <button
                  key={`${item.asset.asset_id}@${item.asset.version}`}
                  type="button"
                  className="text-left text-caption text-accent hover:underline"
                  onClick={onOpenWorkJudgment}
                  disabled={!onOpenWorkJudgment}
                >
                  {t("workJudgment.read", { title: item.asset.title || item.asset.asset_id, version: item.asset.version })}
                </button>
              ) : null,
            )}
          </div>
        )}
      </RailSection>
    );
  }

  if (workJudgment?.mode === "none" || workJudgment?.asset || (workJudgment?.multi && workJudgment?.assets?.length)) {
    const assets = workJudgment.assets?.length
      ? workJudgment.assets
      : workJudgment.asset
        ? [workJudgment.asset]
        : [];
    return (
      <RailSection title={t("railKdna.title")} open={open} onToggle={onToggle}>
        {assets.length > 0 ? (
          <div className="flex flex-col gap-1">
            {assets.map((asset) => (
              <button
                key={`${asset.asset_id}@${asset.version}`}
                type="button"
                className="text-left text-caption text-accent hover:underline"
                onClick={onOpenWorkJudgment}
                disabled={!onOpenWorkJudgment}
              >
                {t("workJudgment.read", { title: asset.title || asset.asset_id, version: asset.version })}
              </button>
            ))}
          </div>
        ) : (
          <p className="rail-muted">{t("workJudgment.railPureModel")}</p>
        )}
      </RailSection>
    );
  }

  return (
    <RailSection
      title={t("railKdna.title")}
      open={open}
      onToggle={onToggle}
      action={
        <span className="rail-muted" data-testid="rail-kdna-summary">
          {load.state === "ready"
            ? rec
              ? t("railKdna.summaryActive", { title })
              : t("railKdna.summaryNone")
            : ""}
        </span>
      }
    >
      {load.state === "loading" && <AsyncNote kind="loading" testId="rail-kdna-loading" />}
      {load.state === "error" && <AsyncNote kind="error" onRetry={onRetry} testId="rail-kdna-error" />}
      {load.state === "ready" && !rec && (
        <div data-testid="rail-kdna-empty">
          <div className="rail-muted">{t("railKdna.empty")}</div>
          <div className="rail-actions mt-2">
            <button className="text-caption text-accent hover:underline" onClick={onOpenPacks} data-testid="rail-kdna-pick">
              {t("railKdna.pick")}
            </button>
            <button className="text-caption text-accent hover:underline" onClick={event=>{event.currentTarget.focus({preventScroll:true});onCreate?.();}} data-testid="rail-kdna-create">
              {t("railKdna.create")}
            </button>
          </div>
        </div>
      )}
      {load.state === "ready" && rec && (
        <div data-testid="rail-kdna-active">
          <div className="flex items-center gap-t2">
            <span className="text-body font-semibold truncate">{title}</span>
            {rec.version && (
              <span className="text-caption text-faint font-mono shrink-0">v{rec.version}</span>
            )}
          </div>
          {rec.asset_id && <div className="text-caption text-faint font-mono mt-t1 truncate">{rec.asset_id}</div>}
          <div className="text-caption text-muted mt-t2" data-testid="rail-kdna-worksby">
            {t("railKdna.worksBy", {
              title,
              rendering: tier === "compact" ? t("railKdna.renderingCompact") : t("railKdna.renderingFull"),
              version: rec.version ?? "–",
            })}
          </div>
          {pulse && (
            <div className="text-caption text-accent mt-t1 flex items-center gap-t1" data-testid="rail-kdna-pulse">
              <span className="w-t1 h-t1 rounded-pill bg-accent animate-pulse" aria-hidden />
              {t("railKdna.injectedThisTurn")}
            </div>
          )}
          <p className="rail-muted mt-t2">{t("railKdna.boundary")}</p>
          <button className="mt-t2 block text-caption text-accent font-medium hover:underline text-left" onClick={onOpenPacks}>
            {t("railKdna.manage")}
          </button>
        </div>
      )}
    </RailSection>
  );
}
