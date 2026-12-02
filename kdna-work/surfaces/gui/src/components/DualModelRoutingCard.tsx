import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { getSettings } from "../api";
import {
  getRoutingSettings,
  updateRoutingSettings,
  type DualModelRoutingPatch,
  type DualModelRoutingSettings,
} from "../api/routingAndLimits";
import { Toggle } from "./Toggle";

export type RoutingTranslateFn = (key: string, opts?: Record<string, unknown>) => string;

export interface DualModelRoutingApi {
  getRoutingSettings: () => Promise<DualModelRoutingSettings>;
  updateRoutingSettings: (patch: DualModelRoutingPatch) => Promise<DualModelRoutingSettings>;
  listModels?: () => Promise<{ models: string[]; modelLabels?: Record<string, string>; defaultModel?: string }>;
}

export interface DualModelRoutingCardProps {
  api?: Partial<DualModelRoutingApi>;
  models?: string[];
  modelLabels?: Record<string, string>;
  defaultModel?: string;
  t?: RoutingTranslateFn;
  onChange?: (settings: DualModelRoutingSettings) => void;
  className?: string;
}

function interpolate(template: string, vars?: Record<string, string | number>): string {
  if (!vars) return template;
  return template.replace(/\{\{(\w+)\}\}/g, (match, key) =>
    key in vars ? String(vars[key]) : match,
  );
}

const DEFAULT_API: DualModelRoutingApi = {
  getRoutingSettings,
  updateRoutingSettings,
  async listModels() {
    const s = await getSettings();
    return {
      models: Array.isArray(s.models) ? s.models : [],
      modelLabels: s.model_labels || {},
      defaultModel: s.model || "",
    };
  },
};

export function DualModelRoutingCard({
  api: apiOverrides,
  models: modelsProp,
  modelLabels: labelsProp,
  defaultModel: defaultModelProp,
  t: tProp,
  onChange,
  className = "",
}: DualModelRoutingCardProps) {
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

  const client = useMemo<DualModelRoutingApi>(
    () => ({ ...DEFAULT_API, ...apiOverrides }),
    [apiOverrides],
  );

  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const [cfg, setCfg] = useState<DualModelRoutingSettings | null>(null);
  const [models, setModels] = useState<string[]>(modelsProp ?? []);
  const [labels, setLabels] = useState<Record<string, string>>(labelsProp ?? {});
  const [fallbackDefaultModel, setFallbackDefaultModel] = useState<string>(defaultModelProp ?? "");
  const [readError, setReadError] = useState<string>("");
  const [saveError, setSaveError] = useState<string>("");
  const [saving, setSaving] = useState(false);
  const [savedNotice, setSavedNotice] = useState(false);
  const pendingRef = useRef(false);

  const load = useCallback(async () => {
    setReadError("");
    try {
      const routing = await client.getRoutingSettings();
      if (!alive.current) return;
      if (routing.ok === false) {
        setReadError(
          routing.error ||
            copy("dualRouting.readFailed", "暂时无法读取双模型路由配置。", "Could not load dual-model routing settings."),
        );
        return;
      }
      setCfg(routing);

      let discoveredModels = modelsProp ?? routing.available_models ?? [];
      let discoveredLabels = labelsProp ?? routing.model_labels ?? {};
      let discoveredDefault = defaultModelProp ?? routing.default_model ?? "";

      if (discoveredModels.length === 0 && client.listModels) {
        try {
          const catalog = await client.listModels();
          if (!alive.current) return;
          discoveredModels = catalog.models || [];
          discoveredLabels = { ...discoveredLabels, ...(catalog.modelLabels || {}) };
          if (!discoveredDefault && catalog.defaultModel) {
            discoveredDefault = catalog.defaultModel;
          }
        } catch {
          // Non-fatal: still allow showing routing state.
        }
      }
      setModels(discoveredModels);
      setLabels(discoveredLabels);
      setFallbackDefaultModel(discoveredDefault);
    } catch {
      if (!alive.current) return;
      setReadError(
        copy("dualRouting.readFailed", "暂时无法读取双模型路由配置。", "Could not load dual-model routing settings."),
      );
    }
  }, [client, copy, defaultModelProp, labelsProp, modelsProp]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (modelsProp) setModels(modelsProp);
  }, [modelsProp]);

  useEffect(() => {
    if (labelsProp) setLabels(labelsProp);
  }, [labelsProp]);

  const modelOptions = useMemo(() => {
    const set = new Set<string>(models);
    if (cfg?.lead_model) set.add(cfg.lead_model);
    if (cfg?.worker_model) set.add(cfg.worker_model);
    return Array.from(set);
  }, [cfg?.lead_model, cfg?.worker_model, models]);

  const formatModelLabel = useCallback(
    (id: string): string => {
      const raw = labels[id];
      if (!raw) return id;
      return raw.split(" · ")[0] || id;
    },
    [labels],
  );

  const savePatch = async (patch: DualModelRoutingPatch) => {
    if (pendingRef.current || !cfg) return;
    pendingRef.current = true;
    setSaving(true);
    setSaveError("");
    setSavedNotice(false);
    try {
      const updated = await client.updateRoutingSettings({
        enabled: patch.enabled ?? cfg.enabled,
        lead_model: patch.lead_model ?? cfg.lead_model,
        worker_model: patch.worker_model ?? cfg.worker_model,
      });
      if (!alive.current) return;
      if (updated.ok === false) {
        setSaveError(
          updated.error ||
            copy("dualRouting.saveFailed", "保存双模型配置失败，已保留原设置。", "Failed to save dual-model settings. Previous values were kept."),
        );
        return;
      }
      setCfg(updated);
      setSavedNotice(true);
      onChange?.(updated);
    } catch {
      if (!alive.current) return;
      setSaveError(
        copy("dualRouting.saveFailed", "保存双模型配置失败，已保留原设置。", "Failed to save dual-model settings. Previous values were kept."),
      );
    } finally {
      pendingRef.current = false;
      if (alive.current) setSaving(false);
    }
  };

  if (readError && !cfg) {
    return (
      <section
        className={`rounded-tokcard border border-line bg-panel p-4 mb-4 ${className}`.trim()}
        data-testid="dual-model-routing-card"
      >
        <h2 className="text-body font-semibold text-ink">
          {copy("dualRouting.title", "双模型省钱模式", "Dual-model cost-saving mode")}
        </h2>
        <p className="text-caption text-danger mt-t2" role="alert" data-testid="dual-routing-read-error">
          {readError}
        </p>
        <button
          type="button"
          className="mt-t3 text-caption px-3 py-1.5 rounded-tok border border-line bg-paper text-ink hover:border-lineStrong"
          data-testid="dual-routing-retry"
          onClick={() => void load()}
        >
          {copy("dualRouting.retry", "重试", "Retry")}
        </button>
      </section>
    );
  }

  if (!cfg) {
    return (
      <section
        className={`rounded-tokcard border border-line bg-panel p-4 mb-4 ${className}`.trim()}
        data-testid="dual-model-routing-card"
      >
        <h2 className="text-body font-semibold text-ink">
          {copy("dualRouting.title", "双模型省钱模式", "Dual-model cost-saving mode")}
        </h2>
        <p className="text-caption text-muted mt-t2">
          {copy("dualRouting.loading", "正在读取模型分流配置…", "Loading routing settings…")}
        </p>
      </section>
    );
  }

  const effectiveLead = cfg.lead_model || fallbackDefaultModel;
  const sameModelWarning =
    cfg.enabled &&
    Boolean(cfg.worker_model) &&
    Boolean(effectiveLead) &&
    cfg.worker_model === effectiveLead;
  const missingWorkerHint = cfg.enabled && !cfg.worker_model;

  return (
    <section
      className={`rounded-tokcard border border-line bg-panel p-4 mb-4 ${className}`.trim()}
      data-testid="dual-model-routing-card"
      aria-label={copy("dualRouting.aria", "双模型省钱模式设置", "Dual-model cost-saving settings")}
    >
      <div className="flex items-start justify-between gap-t3">
        <div className="min-w-0">
          <div className="flex items-center gap-t2 flex-wrap">
            <h2 className="text-body font-semibold text-ink m-0">
              {copy("dualRouting.title", "双模型省钱模式", "Dual-model cost-saving mode")}
            </h2>
            <span
              className={
                cfg.enabled
                  ? "text-micro font-medium px-2 py-0.5 rounded-pill bg-okSoft text-ok border border-okLine"
                  : "text-micro font-medium px-2 py-0.5 rounded-pill bg-paper text-muted border border-line"
              }
              data-testid="dual-routing-status-badge"
            >
              {cfg.enabled
                ? copy("dualRouting.badgeOn", "已开启", "Enabled")
                : copy("dualRouting.badgeOff", "未开启", "Off")}
            </span>
          </div>
          <p className="text-caption text-muted mt-t2 leading-relaxed mb-0">
            {copy(
              "dualRouting.description",
              "复杂规划、判断推理与最终成稿由主模型（Lead）把关；中间的读文件、检索与数据提取自动交给轻量执行模型（Worker）处理，在保持成稿质量的同时减少开销。执行模型出错会自动回落到主模型。",
              "Your Lead model handles planning, reasoning, and final synthesis, while read-only file reads, search, and extraction automatically route to a lighter Worker model to cut cost without sacrificing quality. Any Worker error falls back to Lead.",
            )}
          </p>
        </div>
        <div className="shrink-0 pt-0.5">
          <Toggle
            checked={cfg.enabled}
            disabled={saving}
            title={copy("dualRouting.toggleTitle", "开关双模型省钱模式", "Toggle dual-model cost-saving mode")}
            onChange={(next) => void savePatch({ enabled: next })}
          />
        </div>
      </div>

      <div className="mt-t4 grid grid-cols-1 sm:grid-cols-2 gap-t3">
        <label className="flex flex-col gap-t1">
          <span className="text-caption font-medium text-ink">
            {copy("dualRouting.leadLabel", "Lead 主模型（规划与终稿）", "Lead model (planning & final output)")}
          </span>
          <select
            className="w-full px-3 py-2 rounded-tok border border-line bg-paper text-body text-ink outline-none focus:border-accent disabled:opacity-50"
            value={cfg.lead_model}
            disabled={saving}
            data-testid="dual-routing-lead-select"
            aria-label={copy("dualRouting.leadAria", "选择 Lead 主模型", "Select Lead model")}
            onChange={(e) => void savePatch({ lead_model: e.target.value })}
          >
            <option value="">
              {fallbackDefaultModel
                ? copy(
                    "dualRouting.followSessionModelWithName",
                    "跟随当前会话模型（{{model}}）",
                    "Follow session model ({{model}})",
                    { model: formatModelLabel(fallbackDefaultModel) },
                  )
                : copy("dualRouting.followSessionModel", "跟随当前会话模型", "Follow session model")}
            </option>
            {modelOptions.map((id) => (
              <option key={id} value={id}>
                {formatModelLabel(id)}
              </option>
            ))}
          </select>
          <span className="text-micro text-muted">
            {copy(
              "dualRouting.leadHelp",
              "负责首轮拆解、判断资产推演、修改复核与最终回答。",
              "Handles initial planning, judgment reasoning, verification, and final responses.",
            )}
          </span>
        </label>

        <label className="flex flex-col gap-t1">
          <span className="text-caption font-medium text-ink">
            {copy("dualRouting.workerLabel", "Worker 执行模型（读取与检索）", "Worker model (reading & search)")}
          </span>
          <select
            className="w-full px-3 py-2 rounded-tok border border-line bg-paper text-body text-ink outline-none focus:border-accent disabled:opacity-50"
            value={cfg.worker_model}
            disabled={saving}
            data-testid="dual-routing-worker-select"
            aria-label={copy("dualRouting.workerAria", "选择 Worker 执行模型", "Select Worker model")}
            onChange={(e) => void savePatch({ worker_model: e.target.value })}
          >
            <option value="">
              {copy("dualRouting.workerUnset", "请选择轻量执行模型…", "Choose a lighter worker model…")}
            </option>
            {modelOptions.map((id) => (
              <option key={id} value={id}>
                {formatModelLabel(id)}
              </option>
            ))}
          </select>
          <span className="text-micro text-muted">
            {copy(
              "dualRouting.workerHelp",
              "仅用于中间只读读取、搜索与网页抓取步骤，建议选择更快更低价的模型。",
              "Used only for intermediate read-only file reads, search, and fetching. Pick a faster, lower-cost model.",
            )}
          </span>
        </label>
      </div>

      {missingWorkerHint && (
        <p
          className="mt-t3 text-caption text-warnInk bg-warnSoft px-3 py-2 rounded-tok mb-0"
          role="status"
          data-testid="dual-routing-missing-worker"
        >
          {copy(
            "dualRouting.missingWorkerHint",
            "尚未指定 Worker 执行模型，当前仍会全部使用主模型运行。",
            "No Worker model selected yet — turns will continue using the Lead model for every step.",
          )}
        </p>
      )}

      {sameModelWarning && (
        <p
          className="mt-t3 text-caption text-warnInk bg-warnSoft px-3 py-2 rounded-tok mb-0"
          role="status"
          data-testid="dual-routing-same-model"
        >
          {copy(
            "dualRouting.sameModelHint",
            "当前主模型与执行模型相同，换成更轻量的执行模型才能产生省钱效果。",
            "Lead and Worker are set to the same model. Choose a lighter Worker model to save on intermediate steps.",
          )}
        </p>
      )}

      {saveError && (
        <p
          className="mt-t3 text-caption text-danger bg-dangerSoft px-3 py-2 rounded-tok mb-0"
          role="alert"
          data-testid="dual-routing-save-error"
        >
          {saveError}
        </p>
      )}

      {savedNotice && !saveError && !saving && (
        <p className="mt-t2 text-micro text-ok mb-0" role="status" data-testid="dual-routing-saved">
          {copy("dualRouting.saved", "双模型设置已保存，下一轮生效。", "Dual-model routing saved for upcoming turns.")}
        </p>
      )}
    </section>
  );
}
