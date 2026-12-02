import { PageTitle, PageBack } from "./PageShell";
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  getKdnaActivation,
  getKdnaAssets,
  getKdnaStatus,
  kdnaActivate,
  kdnaDeactivate,
  kdnaInspect,
  kdnaLoad,
  kdnaPlanLoad,
  kdnaSetActivationState,
  kdnaValidate,
  kdnaSampleInstall,
  type KdnaActivationRecord,
  type KdnaActivationStatus,
  type KdnaAsset,
  type KdnaCommandResult,
  type KdnaStatus,
} from "../api";
import { BADGE, BADGE_TONES, BTN, BTN_ACCENT, BTN_DANGER, CARD, DOT_DANGER, DOT_OK, INPUT, SKEL } from "./kdna-ui";
import { Icon } from "./Icon";
import { KdnaAssetOverview } from "./KdnaAssetOverview";
import { KdnaWelcome } from "./KdnaWelcome";
import { KdnaSignalsPanel } from "./KdnaSignalsPanel";
import { AsyncNote } from "./AsyncState";

// KDNA asset panel — browse .kdna judgment-asset containers and drive the full
// consumption contract (inspect → validate → plan-load → authorize → load).
//
// Phase 6 adds the activation lifecycle aligned with the KDNA official Host
// guidance: file-first, user-authorized, visible active state, and
// disable/switch/rollback control. Activation is never silent — the user must
// review the LoadPlan and explicitly confirm before a Capsule is projected.

type Action = "inspect" | "validate" | "plan-load" | "load";

const actionLabels = (t: (k: string) => string): Record<Action, string> => ({
  inspect: t("panel.actions.inspect"),
  validate: t("panel.actions.validate"),
  "plan-load": t("panel.actions.plan-load"),
  load: t("panel.actions.load"),
});

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

const CONTRACT_STEPS: Action[] = ["inspect", "validate", "plan-load", "load"];

function ContractPipeline({
  t,
  passed,
  isActive,
  loading,
  cliReady,
  onStep,
  onActivate,
  onLineage,
  onStartTask,
}: {
  t: (k: string) => string;
  passed: Record<string, boolean>;
  isActive: boolean;
  loading: boolean;
  cliReady: boolean;
  onStep: (a: Action) => void;
  onActivate: () => void;
  onLineage: () => void;
  // 「用一份判断去开始任务」: the entry handed to the app (jump + prefill). Shown ONLY for an
  // active asset — a task started "with this judgment" that does not carry it would be a lie.
  onStartTask?: () => void;
}) {
  return (
    <div className={CARD + " p-4 mb-4"}>
      <p className="text-caption text-muted mb-3">{t("workbench.useHint")}</p>

      <details className="mb-4" data-testid="kdna-contract-details">
        <summary className="text-caption text-muted cursor-pointer">{t("workbench.technical")}</summary>
      {/* Stepper */}
      <div className="flex items-center gap-t2 flex-wrap mb-4">
        {CONTRACT_STEPS.map((step, i) => {
          const done = passed[step];
          const isGate = step === "load";
          return (
            <div key={step} className="flex items-center gap-t2">
              {i > 0 && <span className="w-4 h-px bg-line shrink-0" />}
              <button
                onClick={() => onStep(step)}
                disabled={loading || !cliReady}
                title={t(`panel.actions.${step}`)}
                className={
                  "flex items-center gap-t2 rounded-pill border px-t3 py-1 transition-colors " +
                  "disabled:opacity-40 disabled:pointer-events-none " +
                  (done
                    ? "border-okLine bg-okSoft text-ok"
                    : isGate
                      ? "border-warnInk/40 bg-warnSoft text-warnInk hover:border-warnInk/70"
                      : "border-line bg-panel text-muted hover:border-accent hover:text-ink")
                }
              >
                <span
                  className={
                    "w-4 h-4 rounded-pill flex items-center justify-center text-caption font-bold shrink-0 " +
                    (done ? "bg-ok text-white" : isGate ? "bg-warnInk/20" : "bg-line text-muted")
                  }
                >
                  {done ? "✓" : i + 1}
                </span>
                <span className="text-caption font-medium">
                  {isGate ? t("panel.gateAuthorize") : t(`panel.actions.${step}`)}
                </span>
              </button>
            </div>
          );
        })}
      </div>

      </details>
      {/* Primary action + secondary */}
      <div className="flex items-center gap-2 flex-wrap">
        <button
          className={BTN_ACCENT}
          disabled={loading || !cliReady || isActive}
          onClick={onActivate}
        >
          {isActive ? t("panel.stateActive") : t("panel.activateEllipsis")}
        </button>
        <button className={BTN} disabled={loading} onClick={onLineage}>
          {t("panel.viewLineage")}
        </button>
        {isActive && onStartTask && (
          <button className={BTN} disabled={loading} onClick={onStartTask} data-testid="kdna-start-task">
            {t("panel.startTask")}
          </button>
        )}
        <span className="text-caption text-muted ml-auto">
          {t("panel.contractHint")}
        </span>
      </div>
    </div>
  );
}

// Pull a human-friendly LoadPlan summary out of the heterogeneous plan payload.
function planHighlights(t: (k: string, o?: Record<string, unknown>) => string, plan: unknown): { label: string; value: string }[] {
  const p = (plan ?? {}) as Record<string, any>;
  const asset = (p.asset ?? {}) as Record<string, any>;
  const checks = (p.checks ?? {}) as Record<string, boolean>;
  const rows: { label: string; value: string }[] = [];
  if (asset.asset_id) rows.push({ label: t("panel.rowAssetId"), value: String(asset.asset_id) });
  if (asset.version) rows.push({ label: t("panel.rowVersion"), value: String(asset.version) });
  if (p.access) rows.push({ label: t("panel.rowAccess"), value: String(p.access) });
  if (p.state) rows.push({ label: t("panel.rowState"), value: String(p.state) });
  if (p.required_action)
    rows.push({ label: t("panel.rowRequiredAction"), value: String(p.required_action) });
  if (typeof p.can_load_now === "boolean")
    rows.push({ label: t("panel.rowCanLoad"), value: p.can_load_now ? t("common.yes") : t("common.no") });
  if (p.projection_policy)
    rows.push({ label: t("panel.rowProjectionPolicy"), value: String(p.projection_policy) });
  const fp = (p.input_fingerprint ?? {}) as Record<string, any>;
  if (fp.source_fingerprint)
    rows.push({ label: t("panel.rowContainerDigest"), value: String(fp.source_fingerprint) });
  if (checks && Object.keys(checks).length) {
    const failed = Object.entries(checks).filter(([, v]) => v === false);
    rows.push({
      label: t("panel.rowValidationGates"),
      value: failed.length === 0 ? t("panel.gatesAllPassed") : t("panel.gatesFailed", { list: failed.map(([k]) => k).join(", ") }),
    });
  }
  return rows;
}

/**
 * KDNA browse view — the panel's default surface: asset list, backend status,
 * activation lifecycle, the consumption-contract pipeline, and the runtime
 * capsule viewer. Split out of KdnaPanel (queue #5) so the panel becomes a
 * pure view router; this component owns every browse-only state and callback.
 */
export function KdnaBrowseView({
  active = true,
  assetRequest,
  onAssetOpened,
  onSampleHandled,
  openSampleKey = 0,
  onCreateConversation,
  onStartTask,
  onOpenCreate,
  onOpenLibrary,
  onOpenMcp,
  onOpenLineage,
  onSelect,
}: {
  active?: boolean;
  onSampleHandled?: () => void;
  assetRequest?: {key: number; path?: string};
  onAssetOpened?: (asset: {path: string; name: string}) => void;
  // Onboarding「判断生效」时刻: bump → auto-run the same loadSample chain the
  // welcome's "Load sample" button drives (install → inspect/validate → the
  // explicit activation gate). The user still confirms activation; nothing is
  // silent. Runs once per bump (guarded below).
  openSampleKey?: number;
  // Creation doorway hands off to a conversation task (baseline §3.1); the
  // manual form stays reachable from the modal's secondary link.
  onCreateConversation?: () => void;
  // 「用一份判断去开始任务」(D2 rev): the panel announces the asset; the APP owns the jump and the
  // composer prefill (it owns the session surface). Offered only while the asset is active.
  onStartTask?: (asset: { path: string; name: string }) => void;
  // Route to sibling panel views (create / library / mcp / lineage).
  onOpenCreate: () => void;
  onOpenLibrary: () => void;
  onOpenMcp: () => void;
  onOpenLineage: () => void;
  // The lineage view needs the selected asset; the panel holds it so switching
  // views keeps the selection.
  onSelect: (path: string | null) => void;
}) {
  const { t } = useTranslation();
  const ACTION_LABELS = actionLabels(t);
  const [status, setStatus] = useState<KdnaStatus | null>(null);
  const [assets, setAssets] = useState<KdnaAsset[]>([]);
  const [activation, setActivation] = useState<KdnaActivationStatus | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [result, setResult] = useState<KdnaCommandResult | null>(null);
  const [actionLabel, setActionLabel] = useState<string>("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Authorization-gate state: a pending LoadPlan awaiting user confirmation.
  const [pendingPlan, setPendingPlan] = useState<{
    asset: string;
    plan: unknown;
    canLoad: boolean;
    passwordProtected: boolean;
  } | null>(null);
  const [password, setPassword] = useState("");
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [activating, setActivating] = useState(false);
  const [viewCapsule, setViewCapsule] = useState<KdnaActivationRecord | null>(null);
  const [installingSample, setInstallingSample] = useState(false);
  // Which consumption-contract steps have passed for the selected asset, so the
  // pipeline stepper can show progress (inspect → validate → plan-load → load).
  const [passed, setPassed] = useState<Record<string, boolean>>({});
  // True only until the very first refresh settles — drives the loading
  // skeleton. Subsequent refreshes keep showing the existing content.
  const [initialLoading, setInitialLoading] = useState(true);
  const [collectionError, setCollectionError] = useState(false);
  const [query, setQuery] = useState("");
  const [showAdd, setShowAdd] = useState(false);
  const refreshSequence = useRef(0);

  useEffect(() => {
    if (!assetRequest?.key) return;
    setSelected(assetRequest.path ?? null); onSelect(assetRequest.path ?? null);
    setResult(null); setPendingPlan(null); setPassword(""); setPassed({});
  // onSelect only mirrors the selected path into the parent for lineage.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [assetRequest]);

  useEffect(() => {
    if (!active) { setPendingPlan(null); setPassword(""); setViewCapsule(null); }
  }, [active]);

  const select = (path: string | null) => {
    setSelected(path);
    onSelect(path);
    const asset = assets.find(a => a.path === path);
    if (asset) onAssetOpened?.({path:asset.path,name:asset.name});
  };

  const refresh = useCallback(async () => {
    const sequence = ++refreshSequence.current;
    try {
      const [s, a, act] = await Promise.all([
        getKdnaStatus(),
        getKdnaAssets(),
        getKdnaActivation(),
      ]);
      if (sequence !== refreshSequence.current) return;
      setCollectionError(false);
      setStatus(s);
      setAssets(a);
      setActivation(act);
    } catch {
      if (sequence === refreshSequence.current) setCollectionError(true);
    } finally {
      if (sequence === refreshSequence.current) setInitialLoading(false);
    }
  }, [t]);

  useEffect(() => {
    if (active) void refresh();
    return () => { refreshSequence.current += 1; };
  }, [refresh, active]);

  // The activation chain needs the panel's state (selected asset, contract
  // steps) — run it once per bump via a ref, after the browse view is set.
  const ranSampleKey = useRef(0);
  useEffect(() => {
    if (active && openSampleKey > 0 && openSampleKey !== ranSampleKey.current) {
      ranSampleKey.current = openSampleKey;
      onSampleHandled?.();
      void loadSample();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- loadSample is stable per render
  }, [openSampleKey, active]);

  const runAction = async (action: Action, asset: string) => {
    setLoading(true);
    setResult(null);
    setActionLabel(ACTION_LABELS[action]);
    try {
      let r: KdnaCommandResult;
      switch (action) {
        case "inspect":
          r = await kdnaInspect(asset);
          break;
        case "validate":
          r = await kdnaValidate(asset);
          break;
        case "plan-load":
          r = await kdnaPlanLoad(asset);
          break;
        case "load":
          r = await kdnaLoad(asset);
          break;
      }
      setResult(r);
      if (r.ok) setPassed((p) => ({ ...p, [action]: true }));
    } catch {
      setResult({ ok: false, error: t("panel.requestFailed") });
    } finally {
      setLoading(false);
    }
  };

  // Step 1 of activation: fetch the LoadPlan and present it for authorization.
  const beginActivation = async (asset: string) => {
    setLoading(true);
    setResult(null);
    setPendingPlan(null);
    setPassword("");
    setPasswordError(null);
    setActionLabel(ACTION_LABELS["plan-load"]);
    try {
      const r = await kdnaPlanLoad(asset);
      // The API wraps the plan under a `.plan` key: { ok, engine, plan: {...} }.
      // Unwrap so downstream code (planHighlights, canLoad) sees the inner object.
      const raw = r.json ?? r;
      const plan = (raw as any)?.plan ?? raw;
      const canLoad =
        (plan as any)?.can_load_now === true ||
        (plan as any)?.state === "ready";
      // A licensed-password asset reports needs_password / enter_password —
      // it is loadable once the user supplies the password (B0).
      const passwordProtected =
        (plan as any)?.state === "needs_password" ||
        (plan as any)?.required_action === "enter_password";
      setPendingPlan({ asset, plan, canLoad, passwordProtected });
      if (r.ok) setPassed((p) => ({ ...p, "plan-load": true }));
    } catch {
      setResult({ ok: false, error: t("panel.planLoadFailed") });
    } finally {
      setLoading(false);
    }
  };

  // Step 2: user confirmed → run the contract and record the activation. For a
  // password-protected asset the supplied password authorizes the load; a wrong
  // password surfaces inline (never a payload leak).
  const confirmActivation = async () => {
    if (!pendingPlan) return;
    setActivating(true);
    setError(null);
    setPasswordError(null);
    try {
      const pw =
        pendingPlan.passwordProtected && password ? password : undefined;
      const r = await kdnaActivate(pendingPlan.asset, undefined, true, pw);
      if (!r.ok) {
        if (pendingPlan.passwordProtected) {
          setPasswordError(r.error || t("panel.passwordIncorrect"));
        } else {
          setError(r.error || t("panel.activateFailed"));
        }
      } else {
        setPassed((p) => ({ ...p, load: true }));
        setPendingPlan(null);
        setPassword("");
        await refresh();
      }
    } catch {
      if (pendingPlan.passwordProtected) {
        setPasswordError(t("panel.passwordIncorrect"));
      } else {
        setError(t("panel.activateRequestFailed"));
      }
    } finally {
      setActivating(false);
    }
  };

  // First-run one-click: install the bundled sample into the workspace, then
  // select it, run inspect + validate, and open the authorization gate so the
  // user sees a judgment asset come alive with a single confirm. Activation
  // itself still requires the user's explicit approval (consent model).
  const loadSample = async () => {
    setInstallingSample(true);
    setError(null);
    try {
      const inst = await kdnaSampleInstall();
      if (!inst.ok || !inst.path) {
        setError(inst.error || t("panel.sampleLoadFailed"));
        return;
      }
      await refresh();
      select(inst.path);
      setResult(null);
      // Warm the contract steps so the user sees real results immediately.
      try {
        setResult(await kdnaInspect(inst.path));
        setResult(await kdnaValidate(inst.path));
      } catch {
        /* non-fatal — the gate still works */
      }
      // Present the LoadPlan for authorization (user confirms to activate).
      await beginActivation(inst.path);
    } catch {
      setError(t("panel.sampleLoadCheckBackend"));
    } finally {
      setInstallingSample(false);
    }
  };

  const doDeactivate = async (asset?: string) => {
    setLoading(true);
    try {
      const result = await kdnaDeactivate(asset);
      if (!result.ok) throw new Error();
      await refresh();
    } catch {
      setError(t("panel.requestFailed"));
    } finally {
      setLoading(false);
    }
  };

  const doSetState = async (asset: string, state: "active" | "disabled") => {
    setLoading(true);
    try {
      const result = await kdnaSetActivationState(asset, state);
      if (!result.ok) throw new Error();
      await refresh();
    } catch {
      setError(t("panel.requestFailed"));
    } finally {
      setLoading(false);
    }
  };

  const cliReady = status?.cli?.kdna?.available ?? false;
  const coreReady = (status as { backend?: { available?: boolean } } | null)?.backend?.available ?? false;
  const backendReady = cliReady || coreReady;
  const activeRecord = activation?.active_record ?? null;
  const activationByPath = new Map(
    (activation?.assets ?? []).map((r) => [r.path, r]),
  );

  return (
    <>
      <header className="kdna-workbench-header">
        <div>
          {active && <PageTitle>{t("workbench.title")}</PageTitle>}
          <p className="text-body text-muted mt-2">{t("workbench.subtitle")}</p>
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          <button className={BTN + " inline-flex items-center gap-2 whitespace-nowrap"} onClick={() => setShowAdd(v => !v)} aria-expanded={showAdd} data-testid="kdna-add-files"><Icon name="folderPlus" size={15} />{t("workbench.addFiles")}</button>
          <button className={BTN_ACCENT + " inline-flex items-center gap-2 whitespace-nowrap"} onClick={event=>{event.currentTarget.focus({preventScroll:true});(onCreateConversation ?? onOpenCreate)();}} data-testid="kdna-create"><Icon name="plus" size={15} />{t("workbench.create")}</button>
        </div>
      </header>
      <div className="kdna-library-tabs" aria-label={t("workbench.locations")}>
        <span className="is-active">{t("workbench.localFiles")}</span>
        <button type="button" onClick={onOpenLibrary} data-testid="kdna-open-library">{t("workbench.catalog")}</button>
      </div>
      {showAdd && <section className={CARD + " p-4 mb-5"} data-testid="kdna-add-guide">
        <h2 className="text-body font-medium">{t("workbench.addFiles")}</h2>
        <p className="text-body text-muted mt-2">{t("workbench.addHint")}</p>
        <p className="text-caption text-muted break-all mt-3">{status?.workspace || t("workbench.noWorkspace")}</p>
        <button className={BTN + " mt-3"} onClick={() => void refresh()}>{t("common.refresh")}</button>
      </section>}
      {active && selected && <PageBack label={t("workbench.back")} onClick={() => {select(null);setResult(null);setPendingPlan(null);setPassword("");}} testId="kdna-back-list"/>}
      {!selected && <div className="kdna-library-toolbar">
        <label className="kdna-library-search"><Icon name="search" size={16} /><input type="search" aria-label={t("workbench.search")} placeholder={t("workbench.search")} value={query} onChange={e => setQuery(e.target.value)} /></label>
        <button className={BTN} onClick={() => void refresh()} disabled={loading}>{t("common.refresh")}</button>
      </div>}
      {collectionError && <div className="mb-5"><AsyncNote kind="error" text={t("panel.connectFailed")} onRetry={refresh} testId="kdna-collection-error" /></div>}
      {error && (
        <div className="mb-4">
          <AsyncNote kind="error" text={error} onRetry={refresh} testId="kdna-panel-error" />
        </div>
      )}

      {/* Active asset banner — visible active state (KDNA Host guidance) */}
      {selected && activeRecord?.path === selected && (
        <div className={"kdna-view-enter " + CARD + " p-4 mb-4 border-okLine relative overflow-hidden"}>

          <div className="absolute inset-0 bg-gradient-to-br from-okSoft/60 to-transparent pointer-events-none" />
          <div className="relative">
            <div className="flex items-center gap-2 mb-1">
              <span className="relative flex w-t3 h-t3 shrink-0">
                <span className={"animate-ping absolute inline-flex h-full w-full rounded-pill opacity-40 " + DOT_OK} />
                <span className={"relative inline-flex rounded-pill w-t3 h-t3 " + DOT_OK} />
              </span>
              <span className="text-body font-semibold text-ink">
                {t("panel.activeAsset")}
              </span>
              <span className="text-caption text-faint ml-auto">
                {activeRecord.activated_at}
              </span>
            </div>
            <div className="text-body text-ink font-medium">
              {activeRecord.name}
            </div>
            <div className="text-caption text-muted mt-t1 flex flex-wrap gap-x-4 gap-y-t1">
              {activeRecord.asset_id && <span>{activeRecord.asset_id}</span>}
              {activeRecord.version && <span>v{activeRecord.version}</span>}
              {activeRecord.digest && (
                <span className="text-faint" title={activeRecord.digest}>
                  {activeRecord.digest.slice(0, 19)}…
                </span>
              )}
            </div>
            <div className="flex items-center gap-2 mt-3">
              <button
                className={BTN}
                onClick={() => setViewCapsule(activeRecord)}
              >
                {t("panel.viewCapsule")}
              </button>
              <button
                className={BTN_DANGER}
                disabled={loading}
                onClick={() => doDeactivate(activeRecord.path)}
              >
                {t("panel.deactivate")}
              </button>
            </div>
            {activeRecord.asset_id && (
              <KdnaSignalsPanel
                assetId={activeRecord.asset_id}
                assetVersion={activeRecord.version ?? undefined}
              />
            )}
          </div>
        </div>
      )}

      {/* Authorization gate — pending LoadPlan awaiting confirmation */}
      {pendingPlan && (
        // Consent text and enabled controls must be readable immediately, without an opacity entrance.
        <div className={CARD + " p-4 mb-4 border-warnInk/50 relative overflow-hidden"}>
          {/* Subtle attention wash — this is the consent moment */}
          <div className="absolute inset-0 bg-gradient-to-br from-warnSoft/50 to-transparent pointer-events-none" />
          <div className="relative">
            <div className="flex items-center gap-2 mb-2">
              <Icon name="shield" size={15} className="text-warnInk shrink-0" />
              <span className="text-body font-semibold text-ink">
                {t("panel.authConfirm")}
              </span>
              <span className="text-caption text-faint">
                {t("panel.reviewPlanFirst")}
              </span>
            </div>
            <div className="text-caption text-muted mb-2 truncate" title={pendingPlan.asset}>
              {pendingPlan.asset.split("/").pop()}
            </div>
            <div className="grid grid-cols-2 gap-x-4 gap-y-1 mb-3">
              {planHighlights(t, pendingPlan.plan).map((row) => (
                <div key={row.label} className="flex flex-col">
                  <span className="text-caption text-faint uppercase tracking-wide">
                    {row.label}
                  </span>
                  <span className="text-caption text-ink break-all">
                    {row.value}
                  </span>
                </div>
              ))}
            </div>
            {pendingPlan.passwordProtected ? (
              <div className="mb-3">
                <div className="text-caption text-muted mb-t2">
                  {t("panel.passwordRequired")}
                </div>
                <input
                  type="password"
                  className={INPUT}
                  value={password}
                  placeholder={t("panel.passwordPlaceholder")}
                  autoComplete="off"
                  autoFocus
                  onChange={(e) => {
                    setPassword(e.target.value);
                    setPasswordError(null);
                  }}
                  onKeyDown={(e) =>
                    e.key === "Enter" && password && confirmActivation()
                  }
                />
                {passwordError && (
                  <div className="text-caption text-danger mt-t2">
                    {passwordError}
                  </div>
                )}
              </div>
            ) : (
              !pendingPlan.canLoad && (
                <div className="text-caption text-danger mb-3">
                  {t("panel.cannotLoad")}
                </div>
              )
            )}
            <div className="flex items-center gap-2">
              <button
                className={BTN_ACCENT}
                disabled={
                  (pendingPlan.passwordProtected
                    ? !password
                    : !pendingPlan.canLoad) || activating
                }
                onClick={confirmActivation}
              >
                {activating ? t("panel.activating") : t("panel.confirmAndActivate")}
              </button>
              <button
                className={BTN}
                disabled={activating}
                onClick={() => setPendingPlan(null)}
              >
                {t("common.cancel")}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Asset list */}
      {!selected && !initialLoading && assets.length > 0 && (
        <div className="flex items-center justify-between mb-2">
          <span className="text-caption font-medium text-muted">
            {t("panel.assetCount", { count: assets.length })}
          </span>

        </div>
      )}

      {!selected && (initialLoading ? (
        <div className="space-y-t2 mb-5" aria-hidden>
          {[0, 1, 2].map((i) => (
            <div key={i} className={CARD + " p-3"}>
              <div className="flex items-center gap-2">
                <span className={SKEL + " h-t4 w-44"} />
                <span className={SKEL + " h-3 w-12 ml-auto"} />
              </div>
              <div className={SKEL + " h-t3 w-64 mt-2"} />
            </div>
          ))}
        </div>
      ) : collectionError ? null : assets.length === 0 ? (
        /* Empty guidance stays inside the same asset frame. */
        <>
          <KdnaWelcome
            onLoadSample={loadSample}
            onCreate={onCreateConversation ?? onOpenCreate}
            installing={installingSample}
          />
        </>
      ) : (
        <div className="space-y-t2 mb-5">
          {assets.filter(a => `${a.name} ${a.relative}`.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase())).map((a) => {
            const rec = activationByPath.get(a.path);
            const isActive = rec?.state === "active";
            return (
              <button type="button" key={a.path} disabled={loading}
                className="kdna-asset-row" data-testid="kdna-asset-row"
                onClick={() => { select(a.path); setResult(null); setPendingPlan(null); setPassed({}); }}>
                <div className="flex items-center gap-2">
                  <span className="text-body font-medium text-ink truncate">
                    {a.name}
                  </span>
                  {isActive && (
                    <span className={BADGE + " " + BADGE_TONES.success}>
                      {t("panel.stateActive")}
                    </span>
                  )}
                  {rec && rec.state === "disabled" && (
                    <span className={BADGE + " " + BADGE_TONES.neutral}>
                      {t("panel.stateDisabled")}
                    </span>
                  )}
                  {!rec && <span className="text-caption text-muted">{t("workbench.saved")}</span>}
                  <span className="text-caption text-faint ml-auto shrink-0">
                    {formatBytes(a.size_bytes)}
                  </span>
                </div>
                <div className="text-caption text-faint truncate mt-t1" title={a.path}>
                  {a.relative}
                </div>
              </button>
            );
          })}
        </div>
      ))}
      {!selected && assets.length > 0 && !assets.some(a => `${a.name} ${a.relative}`.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase())) && <p className="text-body text-muted py-8">{t("workbench.noMatches")}</p>}
      {selected && !initialLoading && !collectionError && !assets.some(a => a.path === selected) && <AsyncNote kind="error" text={t("workbench.missingAsset")} onRetry={refresh} />}
      {selected && assets.some(a => a.path === selected) && <KdnaAssetOverview key={selected} asset={selected} name={assets.find(a => a.path === selected)!.name} />}

      {/* Consumption contract pipeline (DESIGN.md §4.2) */}
      {selected && assets.some(a => a.path === selected) && (
        <ContractPipeline
          t={t}
          passed={passed}
          isActive={activationByPath.get(selected)?.state === "active"}
          loading={loading || collectionError}
          cliReady={backendReady}
          onStep={(action) => runAction(action, selected)}
          onActivate={() => beginActivation(selected)}
          onLineage={onOpenLineage}
          onStartTask={
            onStartTask
              ? () => {
                  const asset = assets.find((a) => a.path === selected);
                  onStartTask({ path: selected, name: asset?.name || selected.split("/").pop() || selected });
                }
              : undefined
          }
        />
      )}

      {/* Secondary lifecycle actions (only when relevant) */}
      {selected && (activationByPath.get(selected)?.state === "disabled" || activationByPath.get(selected)) && (
        <div className="flex items-center gap-2 mb-4 -mt-1">
          {activationByPath.get(selected)?.state === "disabled" && (
            <button
              className={BTN}
              disabled={loading}
              onClick={() => doSetState(selected, "active")}
            >
              {t("panel.reactivate")}
            </button>
          )}
          {activationByPath.get(selected) && (
            <button
              className={BTN}
              disabled={loading}
              onClick={() => setViewCapsule(activationByPath.get(selected)!)}
            >
              {t("panel.viewCapsule")}
            </button>
          )}
        </div>
      )}

      {/* Result output */}
      {loading && !pendingPlan && (
        <div className="mb-4">
          <AsyncNote
            kind="loading"
            text={t("panel.running", { action: actionLabel })}
            testId="kdna-running"
          />
        </div>
      )}
      {result && !loading && (
        <details className={CARD + " p-4"} open={!result.ok}>
          <summary className="text-caption text-muted cursor-pointer">{t("workbench.checkDetails")}</summary>
          <div className="flex items-center gap-2 mb-2">
            <span
              className={
                BADGE + " " + (result.ok ? BADGE_TONES.success : BADGE_TONES.danger)
              }
            >
              {t(result.ok ? "workbench.checkOk" : "workbench.checkFail")}
            </span>
            <span className="text-caption text-muted">{actionLabel}</span>
            {result.exit_code != null && (
              <span className="text-caption text-faint">exit {result.exit_code}</span>
            )}
          </div>
          <pre className="text-caption text-ink whitespace-pre-wrap break-all max-h-[400px] overflow-y-auto hairline-scroll">
            {result.error ||
              (result.json
                ? JSON.stringify(result.json, null, 2)
                : result.stdout || result.stderr || t("panel.noOutput"))}
          </pre>
        </details>
      )}

      {/* Capsule viewer */}
      {viewCapsule && (
        <div className={CARD + " p-4 mt-4"}>
          <div className="flex items-center gap-2 mb-2">
            <span className="text-body font-semibold text-ink">
              {t("panel.runtimeCapsule")}
            </span>
            <span className="text-caption text-faint">
              {viewCapsule.profile} {t("panel.profileSuffix")}
            </span>
            <button
              className={BTN + " ml-auto"}
              onClick={() => setViewCapsule(null)}
            >
              {t("common.close")}
            </button>
          </div>
          <div className="text-caption text-muted mb-2 flex flex-wrap gap-x-4">
            {viewCapsule.asset_id && <span>{viewCapsule.asset_id}</span>}
            {viewCapsule.version && <span>v{viewCapsule.version}</span>}
            {viewCapsule.digest && (
              <span className="text-faint">{viewCapsule.digest}</span>
            )}
          </div>
          <pre className="text-caption text-ink whitespace-pre-wrap break-all max-h-[480px] overflow-y-auto hairline-scroll bg-paper rounded-tok p-3 border border-line">
            {JSON.stringify(viewCapsule.capsule_summary, null, 2)}
          </pre>
        </div>
      )}
      <details className="mt-8 border-t border-line pt-4" data-testid="kdna-advanced">
        <summary className="text-caption text-muted cursor-pointer">{t("workbench.advanced")}</summary>
        <div className="mt-4">

      {initialLoading && !status && (
        <div className={CARD + " p-3 mb-4 flex items-center gap-3"} aria-hidden>
          <span className={SKEL + " w-2 h-2 rounded-pill shrink-0"} />
          <span className={SKEL + " h-3 w-40"} />
          <span className={SKEL + " h-3 w-56 ml-auto hidden sm:block"} />
        </div>
      )}
      {status && (
        <div className={CARD + " p-3 mb-4 flex items-center gap-3 text-caption"}>
          <span
            className={
              "w-2 h-2 rounded-pill shrink-0 " +
              (backendReady ? DOT_OK : DOT_DANGER)
            }
          />
          <span className="text-muted">
            {cliReady
              ? t("panel.backendReady")
              : coreReady
                ? t("panel.backendCoreOnly")
                : t("panel.backendMissing")}
          </span>
          {activation?.backend?.available && (
            <span className="text-muted">
              · {t("panel.pythonCore", { version: activation.backend.version })}
            </span>
          )}
          {status.workspace && (
            <span
              className="text-muted ml-auto truncate max-w-[280px]"
              title={status.workspace}
            >
              {status.workspace}
            </span>
          )}
        </div>
      )}

          <div className="flex flex-wrap gap-2"><button className={BTN} onClick={onOpenCreate}>{t("createModal.manual")}</button><button className={BTN} onClick={onOpenMcp}>{t("panel.mcpBridge")}</button></div>
        </div>
      </details>
    </>
  );
}
