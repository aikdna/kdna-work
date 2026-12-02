import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import type { SessionUsage } from "../types";
import { formatTokens, totalTokens } from "../usage";
import {
  updateSessionLimits,
  type SessionLimitsPatch,
  type SessionLimitsSnapshot,
  type TurnRoutingTelemetry,
} from "../api/routingAndLimits";
import "./TurnCostMeter.css";

export type CostMeterTranslateFn = (key: string, opts?: Record<string, unknown>) => string;

export interface TurnCostMeterProps {
  usage: SessionUsage | null | undefined;
  /** When true (idle / landing / no active turn data), renders null with zero placeholder. */
  idle?: boolean;
  /** Context window size in tokens for the active model (optional). */
  contextWindow?: number | null;
  /** True ONLY when the active model has a known price table. Never fabricate $0.00 when false. */
  costKnown?: boolean;
  turnCostUsd?: number | null;
  sessionCostUsd?: number | null;
  turnTokens?: number | null;
  sessionTokens?: number | null;
  turnCostLimitUsd?: number | null;
  sessionCostLimitUsd?: number | null;
  routingStats?: TurnRoutingTelemetry | null;
  sessionId?: string;
  onUpdateLimits?: (
    patch: Pick<SessionLimitsPatch, "max_cost_usd" | "session_cost_limit_usd">,
  ) => Promise<SessionLimitsSnapshot | void> | void;
  t?: CostMeterTranslateFn;
  className?: string;
}

function interpolate(template: string, vars?: Record<string, string | number>): string {
  if (!vars) return template;
  return template.replace(/\{\{(\w+)\}\}/g, (match, key) =>
    key in vars ? String(vars[key]) : match,
  );
}

export function formatUsdAmount(value: number): string {
  if (!Number.isFinite(value) || value < 0) return "";
  if (value === 0) return "$0.00";
  if (value < 0.0001) return "<$0.0001";
  if (value < 0.01) return `$${value.toFixed(4)}`;
  if (value < 0.1) return `$${value.toFixed(3)}`;
  return `$${value.toFixed(2)}`;
}

function toLimitInput(value: number | null | undefined): string {
  if (typeof value !== "number" || !Number.isFinite(value) || value <= 0) return "";
  return String(value);
}

export function TurnCostMeter({
  usage,
  idle = false,
  contextWindow = null,
  costKnown = false,
  turnCostUsd = null,
  sessionCostUsd = null,
  turnTokens = null,
  sessionTokens = null,
  turnCostLimitUsd = null,
  sessionCostLimitUsd = null,
  routingStats = null,
  sessionId,
  onUpdateLimits,
  t: tProp,
  className = "",
}: TurnCostMeterProps) {
  const { t: i18nT, i18n } = useTranslation();
  const isEn = (i18n?.resolvedLanguage || i18n?.language || "zh").toLowerCase().startsWith("en");

  const copy = useCallback(
    (key: string, zhText: string, enText: string, vars?: Record<string, string | number>): string => {
      const fallback = interpolate(isEn ? enText : zhText, vars);
      if (tProp) {
        const resolved = tProp(key, { defaultValue: fallback, ...(vars ?? {}) });
        if (typeof resolved === "string" && resolved && resolved !== key) return resolved;
        return fallback;
      }
      if (i18n?.isInitialized && i18n.exists(key)) {
        return String(i18nT(key, vars));
      }
      return fallback;
    },
    [i18n, i18nT, isEn, tProp],
  );

  const popoverId = useId();
  const rootRef = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [turnLimitDraft, setTurnLimitDraft] = useState(() => toLimitInput(turnCostLimitUsd));
  const [sessionLimitDraft, setSessionLimitDraft] = useState(() =>
    toLimitInput(sessionCostLimitUsd),
  );
  const [saving, setSaving] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");
  const [savedMsg, setSavedMsg] = useState("");

  useEffect(() => {
    setTurnLimitDraft(toLimitInput(turnCostLimitUsd));
  }, [turnCostLimitUsd]);

  useEffect(() => {
    setSessionLimitDraft(toLimitInput(sessionCostLimitUsd));
  }, [sessionCostLimitUsd]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    const onPointerDown = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("mousedown", onPointerDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("mousedown", onPointerDown);
    };
  }, [open]);

  const computedSessionTokens =
    typeof sessionTokens === "number" && Number.isFinite(sessionTokens) && sessionTokens > 0
      ? sessionTokens
      : usage
        ? totalTokens(usage)
        : 0;
  const computedTurnTokens =
    typeof turnTokens === "number" && Number.isFinite(turnTokens) && turnTokens > 0
      ? turnTokens
      : 0;
  const contextTokens = usage && Number.isFinite(usage.context) && usage.context > 0 ? usage.context : 0;

  const hasKnownTurnCost =
    costKnown === true && typeof turnCostUsd === "number" && Number.isFinite(turnCostUsd) && turnCostUsd >= 0;
  const hasKnownSessionCost =
    costKnown === true && typeof sessionCostUsd === "number" && Number.isFinite(sessionCostUsd) && sessionCostUsd >= 0;

  const hasAnyRealUsage =
    computedSessionTokens > 0 ||
    computedTurnTokens > 0 ||
    contextTokens > 0 ||
    (hasKnownTurnCost && (turnCostUsd as number) > 0) ||
    (hasKnownSessionCost && (sessionCostUsd as number) > 0);

  // Zero-placeholder invariant: silent when idle or no real usage exists.
  if (idle || !hasAnyRealUsage) {
    return null;
  }

  const contextPct =
    typeof contextWindow === "number" && Number.isFinite(contextWindow) && contextWindow > 0 && contextTokens > 0
      ? Math.min(100, Math.round((contextTokens / contextWindow) * 100))
      : null;

  const contextLevel =
    contextPct !== null && contextPct >= 92
      ? "danger"
      : contextPct !== null && contextPct >= 80
        ? "warn"
        : "normal";

  const primaryHeadline = (() => {
    if (costKnown === true && (hasKnownTurnCost || hasKnownSessionCost)) {
      if (hasKnownTurnCost && hasKnownSessionCost) {
        return copy(
          "costMeter.turnAndSessionCost",
          "本轮 {{turn}} · 会话 {{session}}",
          "Turn {{turn}} · Session {{session}}",
          {
            turn: formatUsdAmount(turnCostUsd as number),
            session: formatUsdAmount(sessionCostUsd as number),
          },
        );
      }
      if (hasKnownSessionCost) {
        return copy("costMeter.sessionCost", "会话 {{session}}", "Session {{session}}", {
          session: formatUsdAmount(sessionCostUsd as number),
        });
      }
      return copy("costMeter.turnCost", "本轮 {{turn}}", "Turn {{turn}}", {
        turn: formatUsdAmount(turnCostUsd as number),
      });
    }
    // Unknown price table (e.g., Ollama / local model): display tokens honestly, never fabricate $0.00.
    const shownTokens = computedSessionTokens > 0 ? computedSessionTokens : computedTurnTokens || contextTokens;
    return copy("costMeter.tokensOnly", "用量 {{tokens}} tokens", "{{tokens}} tokens", {
      tokens: formatTokens(shownTokens),
    });
  })();

  const savingsText = (() => {
    if (!routingStats || routingStats.worker_calls <= 0) return "";
    if (
      costKnown === true &&
      typeof routingStats.estimated_savings_usd === "number" &&
      Number.isFinite(routingStats.estimated_savings_usd) &&
      routingStats.estimated_savings_usd > 0
    ) {
      return copy("costMeter.savedUsd", "分流省约 {{amount}}", "Saved ~{{amount}}", {
        amount: formatUsdAmount(routingStats.estimated_savings_usd),
      });
    }
    return copy("costMeter.workerSteps", "轻量分流 {{count}} 步", "{{count}} worker steps", {
      count: routingStats.worker_calls,
    });
  })();

  const canEditLimits = Boolean(onUpdateLimits || sessionId);

  const handleSaveLimits = async (event: FormEvent) => {
    event.preventDefault();
    if (!canEditLimits || saving) return;
    setErrorMsg("");
    setSavedMsg("");

    const parseField = (raw: string): number | null => {
      const trimmed = raw.trim();
      if (!trimmed) return 0;
      const n = Number(trimmed);
      if (!Number.isFinite(n) || n < 0) return null;
      return n;
    };

    const nextTurnLimit = parseField(turnLimitDraft);
    const nextSessionLimit = parseField(sessionLimitDraft);
    if (nextTurnLimit === null || nextSessionLimit === null) {
      setErrorMsg(
        copy("costMeter.invalidLimit", "请输入大于或等于 0 的有效美元金额。", "Enter a valid non-negative USD amount."),
      );
      return;
    }

    setSaving(true);
    try {
      const patch = {
        max_cost_usd: nextTurnLimit,
        session_cost_limit_usd: nextSessionLimit,
      };
      if (onUpdateLimits) {
        const res = await onUpdateLimits(patch);
        if (res && typeof res === "object" && "ok" in res && res.ok === false) {
          setErrorMsg(
            res.error ||
              copy("costMeter.saveLimitFailed", "限额更新失败，请稍后重试。", "Failed to update limits."),
          );
          return;
        }
      } else if (sessionId) {
        const res = await updateSessionLimits(sessionId, patch);
        if (!res.ok) {
          setErrorMsg(
            res.error ||
              copy("costMeter.saveLimitFailed", "限额更新失败，请稍后重试。", "Failed to update limits."),
          );
          return;
        }
      }
      setSavedMsg(copy("costMeter.limitSaved", "限额已生效。", "Limits updated."));
    } catch {
      setErrorMsg(
        copy("costMeter.saveLimitFailed", "限额更新失败，请稍后重试。", "Failed to update limits."),
      );
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      ref={rootRef}
      className={`tcm-root ${className}`.trim()}
      data-testid="turn-cost-meter"
      data-cost-known={costKnown ? "true" : "false"}
    >
      <button
        type="button"
        className="tcm-pill"
        data-testid="turn-cost-meter-trigger"
        aria-expanded={open}
        aria-controls={open ? popoverId : undefined}
        aria-label={copy("costMeter.pillAria", "查看用量与成本限额", "View usage and cost limits")}
        onClick={() => {
          setErrorMsg("");
          setSavedMsg("");
          setOpen((v) => !v);
        }}
      >
        <span className="tcm-seg tcm-seg-cost" data-testid="turn-cost-meter-headline">
          {primaryHeadline}
        </span>

        {contextPct !== null && (
          <>
            <span className="tcm-sep" aria-hidden="true">
              ·
            </span>
            <span
              className="tcm-seg tcm-seg-ctx"
              data-level={contextLevel}
              data-testid="turn-cost-meter-context"
            >
              {copy("costMeter.contextPct", "上下文 {{pct}}%", "Context {{pct}}%", {
                pct: contextPct,
              })}
            </span>
          </>
        )}

        {savingsText && (
          <>
            <span className="tcm-sep" aria-hidden="true">
              ·
            </span>
            <span className="tcm-seg tcm-seg-savings" data-testid="turn-cost-meter-savings">
              {savingsText}
            </span>
          </>
        )}
      </button>

      {open && (
        <div
          id={popoverId}
          className="tcm-popover"
          role="dialog"
          aria-label={copy("costMeter.popoverAria", "本轮与会话成本限额", "Turn and session cost limits")}
          data-testid="turn-cost-popover"
        >
          <div className="tcm-pop-head">
            <span className="tcm-pop-title">
              {copy("costMeter.popoverTitle", "用量与费用限额", "Usage & cost limits")}
            </span>
            <button
              type="button"
              className="tcm-pop-close"
              onClick={() => setOpen(false)}
              aria-label={copy("costMeter.close", "关闭", "Close")}
            >
              {copy("costMeter.close", "关闭", "Close")}
            </button>
          </div>

          <div className="tcm-stats-grid">
            <div className="tcm-stat-cell">
              <span className="tcm-stat-label">
                {copy("costMeter.statTokens", "累计 Tokens", "Session tokens")}
              </span>
              <span className="tcm-stat-val">{formatTokens(computedSessionTokens)}</span>
            </div>
            <div className="tcm-stat-cell">
              <span className="tcm-stat-label">
                {copy("costMeter.statContext", "当前上下文", "Context window")}
              </span>
              <span className="tcm-stat-val">
                {contextWindow && contextWindow > 0
                  ? `${formatTokens(contextTokens)} / ${formatTokens(contextWindow)}`
                  : formatTokens(contextTokens)}
              </span>
            </div>
          </div>

          {!costKnown && (
            <p className="tcm-note" data-testid="turn-cost-unknown-price-note">
              {copy(
                "costMeter.unknownPriceNote",
                "当前模型未配置公开价表（如本地或自定义模型），仅如实展示 Token 用量，不估算金额。",
                "No public price table is available for this model (e.g., local or custom endpoint). Token counts are shown honestly without fabricated dollar estimates.",
              )}
            </p>
          )}

          {routingStats && (routingStats.lead_calls > 0 || routingStats.worker_calls > 0) && (
            <p className="tcm-note" data-testid="turn-cost-routing-detail">
              {copy(
                "costMeter.routingBreakdown",
                "双模型调用：Lead {{lead}} 次 · Worker {{worker}} 次",
                "Dual-model calls: Lead {{lead}} · Worker {{worker}}",
                { lead: routingStats.lead_calls, worker: routingStats.worker_calls },
              )}
            </p>
          )}

          {canEditLimits && (
            <form className="tcm-form" onSubmit={(e) => void handleSaveLimits(e)}>
              <div className="tcm-field-row">
                <label className="tcm-field">
                  <span className="tcm-field-label">
                    {copy("costMeter.turnLimitLabel", "单轮限额 (USD)", "Per-turn cap (USD)")}
                  </span>
                  <input
                    type="number"
                    min={0}
                    step="0.05"
                    className="tcm-input"
                    value={turnLimitDraft}
                    disabled={saving}
                    placeholder={copy("costMeter.unlimitedPlaceholder", "0 = 不限", "0 = none")}
                    data-testid="turn-cost-limit-turn-input"
                    onChange={(e) => setTurnLimitDraft(e.target.value)}
                  />
                </label>

                <label className="tcm-field">
                  <span className="tcm-field-label">
                    {copy("costMeter.sessionLimitLabel", "会话限额 (USD)", "Session cap (USD)")}
                  </span>
                  <input
                    type="number"
                    min={0}
                    step="0.1"
                    className="tcm-input"
                    value={sessionLimitDraft}
                    disabled={saving}
                    placeholder={copy("costMeter.unlimitedPlaceholder", "0 = 不限", "0 = none")}
                    data-testid="turn-cost-limit-session-input"
                    onChange={(e) => setSessionLimitDraft(e.target.value)}
                  />
                </label>
              </div>

              {errorMsg && (
                <p className="tcm-error" role="alert" data-testid="turn-cost-limit-error">
                  {errorMsg}
                </p>
              )}
              {savedMsg && !errorMsg && (
                <p className="tcm-ok" role="status" data-testid="turn-cost-limit-saved">
                  {savedMsg}
                </p>
              )}

              <div className="tcm-pop-actions">
                <span className="tcm-note">
                  {copy("costMeter.zeroUnlimitedHint", "填 0 或留空表示不设上限", "0 or blank removes the cap")}
                </span>
                <button
                  type="submit"
                  className="tcm-save-btn"
                  disabled={saving}
                  data-testid="turn-cost-limit-save"
                >
                  {saving
                    ? copy("costMeter.saving", "保存中…", "Saving…")
                    : copy("costMeter.saveLimits", "更新限额", "Update limits")}
                </button>
              </div>
            </form>
          )}
        </div>
      )}
    </div>
  );
}
