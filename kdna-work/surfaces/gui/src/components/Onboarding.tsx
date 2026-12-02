import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import * as api from "../api";
import type { LocalSetupStatus, ProviderField, ProviderInfo } from "../api";
import { setLanguage } from "../i18n";
import { chooseFolder, openExternal } from "../tauri";
import { KEY_HELP, ProviderMark, useProviderSetup } from "../providers/ProviderSetup";
import { BrandMark } from "./BrandMark";
import { Icon } from "./Icon";
import { LocalSetup } from "./LocalSetup";
import "./Onboarding.css";

// Unified 3-step pure full-screen first-run onboarding:
//   Step 0 — Name your Super Assistant (skipped when re-running setup from Settings).
//   Step 1 — Configure a working model (Local Ollama OR Cloud provider list -> key -> test).
//            Mandatory: cannot skip without a working model.
//   Step 2 — Choose default workspace folder -> enter the app directly ready to work.

const CLOUD_ORDER = [
  "deepseek",
  "anthropic",
  "openai",
  "gemini",
  "kimi",
  "qwen",
  "minimax",
  "zai",
  "openrouter",
  "mistral",
  "xai",
  "fireworks",
  "together",
  "bedrock",
  "vertex",
];

function cloudRank(name: string): number {
  const idx = CLOUD_ORDER.indexOf(name);
  return idx >= 0 ? idx : 100;
}

function shortFolderName(path: string): string {
  const normalized = path.replace(/\\/g, "/").replace(/\/+$/, "");
  const idx = normalized.lastIndexOf("/");
  return idx >= 0 ? normalized.slice(idx + 1) || normalized : normalized;
}

function prettifyPath(path: string): string {
  return path.replace(/^\/Users\/[^/]+/, "~").replace(/^\/home\/[^/]+/, "~");
}

function formatModelShort(model?: string | null): string {
  if (!model) return "";
  return model.replace(/^(?:ollama|anthropic|openai|google|deepseek|openrouter|groq|mistral|xai):/i, "");
}

export interface OnboardingProps {
  needsName?: boolean;
  assistantName?: string;
  onSaveAssistantName?: (name: string) => Promise<{ id: string; name: string }>;
  defaultWorkspace?: string;
  onWorkspaceSelected?: (path: string) => void;
  onDone: (next?: "work" | "gallery" | "automations" | "super-assistant") => void;
  onStartJudgment?: () => void;
}

type ModelView = "choose" | "local" | "cloud-list";

export function Onboarding({
  needsName = false,
  assistantName = "",
  onSaveAssistantName,
  defaultWorkspace = "",
  onWorkspaceSelected,
  onDone,
}: OnboardingProps) {
  const { t, i18n } = useTranslation();
  const isZh = !(i18n?.resolvedLanguage || i18n?.language || "zh").toLowerCase().startsWith("en");
  const L = (zhText: string, enText: string) => (isZh ? zhText : enText);

  const [step, setStep] = useState<0 | 1 | 2>(needsName ? 0 : 1);
  const [nameInput, setNameInput] = useState(assistantName);
  const [savedName, setSavedName] = useState(assistantName);
  const [nameBusy, setNameBusy] = useState(false);
  const [nameError, setNameError] = useState(false);

  useEffect(() => {
    if (assistantName && !savedName) setSavedName(assistantName);
  }, [assistantName, savedName]);

  const displayName = (savedName || assistantName || "").trim();

  // Step 1 (Model): two-door choice -> local Ollama OR cloud provider list -> single provider config.
  const ps = useProviderSetup();
  const [modelView, setModelView] = useState<ModelView>("choose");
  const [localWizard, setLocalWizard] = useState(false);
  const [localStatus, setLocalStatus] = useState<LocalSetupStatus | null>(null);
  const [localProbing, setLocalProbing] = useState(false);
  const [selectedLocalModel, setSelectedLocalModel] = useState("");
  const [localActivating, setLocalActivating] = useState(false);
  const [localError, setLocalError] = useState("");
  const [localReadyModel, setLocalReadyModel] = useState("");

  // Step 2 (Default Workspace)
  const [workspacePath, setWorkspacePath] = useState(defaultWorkspace);
  const [workspaceBusy, setWorkspaceBusy] = useState(false);
  const [workspaceError, setWorkspaceError] = useState("");

  useEffect(() => {
    if (defaultWorkspace && !workspacePath) setWorkspacePath(defaultWorkspace);
  }, [defaultWorkspace, workspacePath]);

  const cloudProviders = useMemo<ProviderInfo[]>(() => {
    const list = Array.isArray(ps.ordered) ? ps.ordered : [];
    return list
      .filter((p) => p.name !== "ollama" && p.needs_key !== false)
      .slice()
      .sort((a, b) => {
        const diff = cloudRank(a.name) - cloudRank(b.name);
        return diff !== 0 ? diff : a.title.localeCompare(b.title);
      });
  }, [ps.ordered]);

  const configuredProvider = useMemo(
    () => ps.providers.find((p) => p.configured && p.needs_key) || null,
    [ps.providers],
  );
  const anyReady = Boolean(configuredProvider || ps.keylessOk.size > 0 || localReadyModel);
  const formNeedsSave = !!ps.sel && ps.dirty && (ps.credentialed || ps.secretFilled);
  const canNextFromModel = anyReady || formNeedsSave;

  const probeLocal = useCallback(async () => {
    if (typeof api.localSetupStatus !== "function") {
      setLocalStatus(null);
      return;
    }
    setLocalProbing(true);
    setLocalError("");
    try {
      const status = await api.localSetupStatus();
      setLocalStatus(status);
      const installed = Array.isArray(status?.models) ? status.models : [];
      if (installed.length > 0) {
        setSelectedLocalModel((prev) =>
          prev && installed.some((m) => m.name === prev)
            ? prev
            : (installed.find((m) => m.recommended)?.name || installed[0].name),
        );
      }
    } catch {
      setLocalStatus(null);
      setLocalError(L("无法连接到本机探测服务，请重试或改用云端服务。", "Could not probe local Ollama. Retry or choose a cloud provider."));
    } finally {
      setLocalProbing(false);
    }
  }, [isZh]);

  useEffect(() => {
    if (step === 1 && modelView === "local" && !localWizard) {
      void probeLocal();
    }
  }, [step, modelView, localWizard, probeLocal]);

  // Step 0 submit: save Super Assistant name, smoothly advance to Step 1 (Model).
  const submitName = async (event: FormEvent) => {
    event.preventDefault();
    const trimmed = nameInput.trim();
    if (!trimmed || nameBusy) return;
    setNameBusy(true);
    setNameError(false);
    try {
      if (onSaveAssistantName) {
        const saved = await onSaveAssistantName(trimmed);
        setSavedName(saved?.name || trimmed);
      } else {
        setSavedName(trimmed);
      }
      setStep(1);
    } catch {
      setNameError(true);
    } finally {
      setNameBusy(false);
    }
  };

  // Activate a detected local Ollama model and advance to Step 2 (Workspace).
  const activateLocalModel = async () => {
    if (!selectedLocalModel || localActivating) return;
    setLocalActivating(true);
    setLocalError("");
    try {
      const baseUrl = localStatus?.base_url || "http://127.0.0.1:11434";
      if (typeof api.setProvider === "function") {
        await api.setProvider("ollama", { base_url: baseUrl });
      }
      if (typeof api.setDefaultModel === "function") {
        const res = await api.setDefaultModel(`ollama:${selectedLocalModel}`);
        if (res && res.ok === false) {
          throw new Error(res.error || "activate_failed");
        }
      }
      setLocalReadyModel(selectedLocalModel);
      if (typeof ps.refreshProviders === "function") {
        await ps.refreshProviders().catch(() => {});
      }
      setStep(2);
    } catch (e) {
      setLocalError(
        e instanceof Error && e.message && e.message !== "activate_failed"
          ? e.message
          : L("启用本机模型失败，请重试。", "Failed to activate local model. Please retry."),
      );
    } finally {
      setLocalActivating(false);
    }
  };

  const activateProviderDefault = useCallback(async (info?: ProviderInfo | null) => {
    if (!info || typeof api.setDefaultModel !== "function") return;
    const rec = info.recommended_model || info.suggested_models?.[0];
    if (!rec) return;
    const modelId = info.name === "openai" ? rec : rec.includes(":") ? rec : `${info.name}:${rec}`;
    await api.setDefaultModel(modelId).catch(() => {});
  }, []);

  // Advance from Step 1 (Model) to Step 2 (Workspace), preserving W1 dirty-form save contract.
  const advanceFromModel = async () => {
    if (formNeedsSave) {
      ps.cancelBackTimer();
      const ok =
        ps.credentialed && !ps.secretChanged
          ? await ps.saveDirtyFields()
          : await ps.runTestAndSave();
      if (!ok) return;
    }
    if (!anyReady && !formNeedsSave) return;
    const chosenCloud = ps.info || (!localReadyModel ? configuredProvider : null);
    if (chosenCloud && chosenCloud.name !== "ollama") {
      await activateProviderDefault(chosenCloud);
    }
    setStep(2);
  };

  const pickWorkspaceFolder = async () => {
    setWorkspaceError("");
    try {
      const picked = await chooseFolder(false);
      if (picked) setWorkspacePath(picked);
    } catch {
      setWorkspaceError(L("未能打开文件夹选择窗口，请重试。", "Could not open the folder picker. Please retry."));
    }
  };

  const finishSetup = async () => {
    if (workspaceBusy) return;
    setWorkspaceBusy(true);
    setWorkspaceError("");
    try {
      const target = workspacePath.trim();
      if (target && typeof api.openWorkspace === "function") {
        const res = await api.openWorkspace(target, true);
        if (res && res.ok === false) {
          setWorkspaceError(res.error || L("无法使用该文件夹，请重新选择。", "Could not open that folder. Choose another one."));
          setWorkspaceBusy(false);
          return;
        }
        onWorkspaceSelected?.(res?.path || target);
      }
      if (typeof api.setOnboarded === "function") {
        await api.setOnboarded(true).catch(() => {});
      }
      onDone("super-assistant");
    } catch {
      setWorkspaceError(L("保存设置失败，请重试。", "Could not save setup. Please retry."));
    } finally {
      setWorkspaceBusy(false);
    }
  };

  const logoSize =
    step === 0
      ? 164
      : step === 2
        ? 136
        : ps.sel
          ? 76
          : modelView === "choose"
            ? 136
            : 84;

  const stepLabels = [
    L("命名助手", "Name"),
    L("配置模型", "Model"),
    L("工作空间", "Workspace"),
  ];

  // Provider configuration form fields (Step 1 -> Cloud -> Selected provider)
  const renderProviderConfig = () => {
    const info = ps.info;
    const sel = ps.sel;
    if (!sel) return null;
    const fieldsAll = info?.fields || [];
    const keyed = fieldsAll.some((x) => x.secret);
    const choice = fieldsAll.find((f) => f.choices && f.choices.length);
    const method = choice ? ps.fields[choice.key] || choice.default || "" : "";
    const selectedChoice = choice?.choices?.find((c) => c.value === method);
    const methodFields = choice
      ? fieldsAll.filter(
          (f) =>
            f.show_when &&
            Object.entries(f.show_when).every(([k, v]) => (ps.fields[k] || "") === v),
        )
      : [];
    const requiredSecret = fieldsAll.find((x) => x.secret && x.required);
    const testKey = requiredSecret ? requiredSecret.key : fieldsAll[0]?.key;
    const endpointField = keyed ? fieldsAll.find((f) => f.key === "base_url") : undefined;

    const renderField = (f: ProviderField, testable: boolean) => (
      <div key={f.key} className="ob-field">
        <label htmlFor={`ob-input-${f.key}`}>{f.label}</label>
        <div className="ob-field-row">
          <input
            id={`ob-input-${f.key}`}
            className={ps.savedState && testable ? "is-ok" : undefined}
            type={f.secret ? "password" : "text"}
            autoFocus={testable}
            placeholder={f.secret && ps.credentialed && !ps.dirty ? "••••••••" : (f.placeholder || "")}
            value={ps.fields[f.key] || ""}
            data-testid={`ob-field-${f.key}`}
            onChange={(e) => ps.setFieldValue(f.key, e.target.value)}
            onBlur={f.secret ? undefined : () => void ps.saveField(f.key)}
          />
          {testable && (
            <button
              type="button"
              className="ob-secondary-btn"
              onClick={async () => {
                const ok = await ps.runTestAndSave();
                if (ok && info) await activateProviderDefault(info);
              }}
              disabled={ps.verify.state === "testing" || (!ps.secretFilled && !ps.credentialed)}
              data-testid="ob-test"
            >
              {ps.verify.state === "testing" ? L("测试中…", "Testing…") : L("测试连接", "Test")}
            </button>
          )}
        </div>
      </div>
    );

    return (
      <div className="ob-subpanel" data-testid="ob-provider-config">
        <div className="ob-back-row">
          <button
            type="button"
            className="ob-back-btn"
            data-testid="ob-back"
            onClick={() => ps.backToGallery()}
          >
            <Icon name="arrowLeft" size={14} />
            <span>{L("选择其他服务商", "All providers")}</span>
          </button>
        </div>

        <div className="ob-form-card">
          <div className="ob-provider-head">
            <div className="ob-provider-id">
              <ProviderMark name={info?.name || sel} title={info?.title || sel} size={34} />
              <strong>{info?.title || sel}</strong>
            </div>
            {info?.needs_key && KEY_HELP[sel] && (
              <button
                type="button"
                className="ob-ext-link"
                onClick={() => openExternal(KEY_HELP[sel].url)}
              >
                {L("获取 API Key ↗", "Get API key ↗")}
              </button>
            )}
          </div>

          {fieldsAll
            .filter(
              (f) =>
                !f.show_when &&
                !(f.choices && f.choices.length) &&
                !(f.key === "base_url" && keyed),
            )
            .map((f) => renderField(f, !choice && f.key === testKey))}

          {choice && (
            <div className="ob-field">
              <label>{choice.label}</label>
              <div className="flex flex-wrap gap-1.5 mb-3" role="radiogroup" aria-label={choice.label}>
                {(choice.choices || []).map((c) => {
                  const active = method === c.value;
                  return (
                    <button
                      key={c.value}
                      type="button"
                      role="radio"
                      aria-checked={active}
                      className={active ? "ob-primary-btn" : "ob-secondary-btn"}
                      style={{ minHeight: 32, padding: "0 12px", fontSize: 12.5 }}
                      data-testid={`ob-choice-${choice.key}-${c.value}`}
                      onClick={() => ps.setFieldValue(choice.key, c.value)}
                    >
                      {c.label}
                    </button>
                  );
                })}
              </div>
              {selectedChoice?.desc && (
                <p className="text-caption text-muted mb-2.5">{selectedChoice.desc}</p>
              )}
              {methodFields.map((f) => renderField(f, false))}
              <div className="mt-2">
                <button
                  type="button"
                  className="ob-secondary-btn"
                  onClick={() => void ps.runTestAndSave()}
                  disabled={ps.verify.state === "testing"}
                  data-testid="ob-test"
                >
                  {ps.verify.state === "testing" ? L("测试中…", "Testing…") : L("测试并保存", "Test & save")}
                </button>
              </div>
            </div>
          )}

          {endpointField && (
            !ps.showEndpoint ? (
              <button
                type="button"
                className="ob-ext-link"
                onClick={() => ps.setShowEndpoint(true)}
                data-testid="ob-endpoint-link"
              >
                {L("自定义接口地址 ⌄", "Custom endpoint ⌄")}
              </button>
            ) : (
              <div className="ob-field mt-3">
                <label htmlFor="ob-input-base_url">{endpointField.label}</label>
                <input
                  id="ob-input-base_url"
                  type="text"
                  placeholder={endpointField.placeholder || ""}
                  value={ps.fields[endpointField.key] || ""}
                  data-testid={`ob-field-${endpointField.key}`}
                  onChange={(e) => ps.setFieldValue(endpointField.key, e.target.value)}
                  onBlur={() => void ps.saveField(endpointField.key)}
                />
              </div>
            )
          )}

          <p
            className={`ob-feedback${
              ps.verify.state === "error" ? " is-error" : ps.savedState ? " is-ok" : ""
            }`}
            role={ps.verify.state === "error" ? "alert" : "status"}
          >
            {ps.verify.state === "error"
              ? ps.verify.msg
              : ps.savedState
                ? L("✓ 连接成功，已保存", "✓ Connected and saved")
                : ""}
          </p>

          <div className="ob-actions is-end">
            <button
              type="button"
              className="ob-primary-btn"
              data-testid="ob-continue"
              disabled={!canNextFromModel || ps.verify.state === "testing"}
              onClick={() => void advanceFromModel()}
            >
              <span>{ps.verify.state === "testing" ? L("验证中…", "Checking…") : L("下一步", "Continue")}</span>
              <Icon name="arrowLeft" size={14} className="ob-arrow-right" />
            </button>
          </div>
        </div>
      </div>
    );
  };

  const installedLocalModels = Array.isArray(localStatus?.models) ? localStatus.models : [];
  const localAliveWithModels = Boolean(localStatus?.ok && localStatus.server_alive && installedLocalModels.length > 0);

  return (
    <main
      className="ob-screen"
      data-testid="onboarding"
      role="dialog"
      aria-modal="true"
      aria-label={t("shell.obWelcome")}
    >
      <div className="ob-topbar" data-tauri-drag-region>
        <div className="ob-topbar-left">
          {step === 2 && (
            <button
              type="button"
              className="ob-back-btn"
              data-testid="ob-back-to-model"
              onClick={() => {
                ps.backToGallery();
                setModelView("choose");
                setStep(1);
              }}
            >
              <Icon name="arrowLeft" size={14} />
              <span>{L("上一步", "Back")}</span>
            </button>
          )}
        </div>
        <button
          type="button"
          className="ob-lang-btn"
          data-testid="ob-lang-toggle"
          onClick={() => setLanguage(isZh ? "en" : "zh")}
        >
          {isZh ? "English" : "中文"}
        </button>
      </div>

      <div className="ob-stage" key={`${step}-${modelView}-${ps.sel || ""}-${localWizard ? "wiz" : ""}`}>
        <div className={`ob-mark${logoSize <= 96 ? " is-compact" : ""}`} aria-hidden="true">
          <BrandMark size={logoSize} mode="ambient" variant="ink" cropped accentCore />
        </div>

        {/* STEP 0: Name Super Assistant */}
        {step === 0 && (
          <section data-testid="ob-step-name" className="w-full flex flex-col items-center">
            <p className="ob-eyebrow">{L("欢迎使用 kdna work", "Welcome to kdna work")}</p>
            <h1 className="ob-title">{L("给你的超级助手起个名字", "Name your Super Assistant")}</h1>
            <form onSubmit={submitName} className="ob-name-form">
              <label htmlFor="ob-assistant-name" className="sr-only">{t("superAssistant.nameLabel")}</label>
              <div className="ob-input-bar">
                <input
                  id="ob-assistant-name"
                  data-testid="ob-name-input"
                  autoFocus
                  maxLength={48}
                  autoComplete="off"
                  value={nameInput}
                  placeholder={L("输入名字", "Enter a name")}
                  onChange={(e) => setNameInput(e.target.value)}
                  disabled={nameBusy}
                  required
                />
                <button
                  type="submit"
                  className="ob-arrow-submit"
                  data-testid="ob-name-submit"
                  aria-label={t("superAssistant.confirmName")}
                  disabled={nameBusy || !nameInput.trim()}
                >
                  <Icon name="arrowLeft" size={16} className="ob-arrow-right" />
                </button>
              </div>
              {nameError && (
                <p role="alert" className="ob-error-line">
                  {t("superAssistant.saveError")}
                </p>
              )}
            </form>
          </section>
        )}

        {/* STEP 1: Model Setup (Mandatory — no skip) */}
        {step === 1 && (
          <section data-testid="ob-step-model" className="w-full flex flex-col items-center">
            {ps.sel ? (
              renderProviderConfig()
            ) : modelView === "local" ? (
              localWizard ? (
                <div className="ob-local-wizard">
                  <LocalSetup
                    onDone={() => {
                      setLocalWizard(false);
                      setLocalReadyModel("local");
                      setStep(2);
                    }}
                    onBack={() => setLocalWizard(false)}
                  />
                </div>
              ) : (
                <div className="ob-subpanel" data-testid="ob-local-panel">
                  <div className="ob-back-row">
                    <button
                      type="button"
                      className="ob-back-btn"
                      data-testid="ob-local-back"
                      onClick={() => setModelView("choose")}
                    >
                      <Icon name="arrowLeft" size={14} />
                      <span>{L("返回", "Back")}</span>
                    </button>
                  </div>

                  <h1 className="ob-title has-subtitle" style={{ textAlign: "left", fontSize: 20 }}>
                    {L("本地运行", "Run locally")}
                  </h1>
                  <p className="ob-subtitle" style={{ textAlign: "left", marginBottom: 18 }}>
                    {localProbing
                      ? L("正在探测本机 Ollama…", "Checking local Ollama…")
                      : localAliveWithModels
                        ? L("选择一个本机已安装的模型即可开始。", "Pick a local model already installed on this computer.")
                        : L("未检测到可用的本机 Ollama 模型。", "No running local Ollama models detected yet.")}
                  </p>

                  {localAliveWithModels ? (
                    <>
                      <div className="ob-list-card ob-list-scroll hairline-scroll" data-testid="ob-local-models">
                        {installedLocalModels.map((m) => {
                          const selected = selectedLocalModel === m.name;
                          return (
                            <button
                              key={m.name}
                              type="button"
                              className={`ob-list-row${selected ? " is-selected" : ""}`}
                              data-testid={`ob-local-model-${m.name}`}
                              onClick={() => setSelectedLocalModel(m.name)}
                            >
                              <span className="ob-list-row-title">{m.name}</span>
                              {m.recommended && (
                                <span className="ob-list-row-meta">{L("推荐", "Recommended")}</span>
                              )}
                              {selected && (
                                <span className="ob-status-chip">
                                  <span className="ob-status-dot" />
                                </span>
                              )}
                            </button>
                          );
                        })}
                      </div>
                      {localError && <p role="alert" className="ob-error-line">{localError}</p>}
                      <div className="ob-actions">
                        <button
                          type="button"
                          className="ob-ext-link"
                          onClick={() => setLocalWizard(true)}
                        >
                          {L("下载更多本地模型", "Download more models")}
                        </button>
                        <button
                          type="button"
                          className="ob-primary-btn"
                          data-testid="ob-local-use"
                          disabled={!selectedLocalModel || localActivating}
                          onClick={() => void activateLocalModel()}
                        >
                          <span>{localActivating ? L("启用中…", "Activating…") : L("下一步", "Continue")}</span>
                          <Icon name="arrowLeft" size={14} className="ob-arrow-right" />
                        </button>
                      </div>
                    </>
                  ) : !localProbing ? (
                    <div className="ob-form-card">
                      {localError && <p role="alert" className="ob-error-line mt-0 mb-3">{localError}</p>}
                      <div className="flex flex-wrap gap-2.5">
                        <button
                          type="button"
                          className="ob-primary-btn"
                          data-testid="ob-local-wizard-open"
                          onClick={() => setLocalWizard(true)}
                        >
                          {L("安装与配置本机模型", "Set up local Ollama")}
                        </button>
                        <button
                          type="button"
                          className="ob-secondary-btn"
                          data-testid="ob-local-reprobe"
                          onClick={() => void probeLocal()}
                        >
                          {L("重新探测", "Detect again")}
                        </button>
                      </div>
                      <div className="mt-4 pt-3 border-t border-line">
                        <button
                          type="button"
                          className="ob-ext-link"
                          onClick={() => setModelView("cloud-list")}
                        >
                          {L("改为配置云端模型服务 →", "Use a cloud model provider instead →")}
                        </button>
                      </div>
                    </div>
                  ) : null}
                </div>
              )
            ) : modelView === "cloud-list" ? (
              <div className="ob-subpanel" data-testid="ob-provider-list">
                <div className="ob-back-row">
                  <button
                    type="button"
                    className="ob-back-btn"
                    data-testid="ob-cloud-back"
                    onClick={() => setModelView("choose")}
                  >
                    <Icon name="arrowLeft" size={14} />
                    <span>{L("返回", "Back")}</span>
                  </button>
                </div>

                <h1 className="ob-title" style={{ textAlign: "left", fontSize: 20, marginBottom: 14 }}>
                  {L("选择模型服务商", "Choose a provider")}
                </h1>

                <div className="ob-list-card ob-list-scroll hairline-scroll">
                  {cloudProviders.map((p) => (
                    <button
                      key={p.name}
                      type="button"
                      className="ob-list-row"
                      data-testid={`ob-provider-${p.name}`}
                      onClick={() => ps.openProvider(p.name)}
                    >
                      <ProviderMark name={p.name} title={p.title} size={28} />
                      <span className="ob-list-row-title">{p.title}</span>
                      {p.configured && (
                        <span className="ob-status-chip">
                          <span className="ob-status-dot" />
                          {L("已连接", "Ready")}
                        </span>
                      )}
                      <Icon name="chevronRight" size={15} className="ob-choice-chevron" />
                    </button>
                  ))}
                </div>

                {anyReady && (
                  <div className="ob-actions is-end">
                    <button
                      type="button"
                      className="ob-primary-btn"
                      data-testid="ob-continue"
                      onClick={() => void advanceFromModel()}
                    >
                      <span>{L("下一步", "Continue")}</span>
                      <Icon name="arrowLeft" size={14} className="ob-arrow-right" />
                    </button>
                  </div>
                )}
              </div>
            ) : (
              /* Model View = "choose": crisp two-choice entry */
              <>
                <h1 className="ob-title">
                  {displayName
                    ? L(`为 ${displayName} 配置模型`, `Choose a model for ${displayName}`)
                    : L("配置模型", "Choose a model")}
                </h1>

                <div className="ob-choices" data-testid="ob-model-choices">
                  <button
                    type="button"
                    className="ob-choice-card"
                    data-testid="ob-local-run"
                    onClick={() => setModelView("local")}
                  >
                    <span className="ob-choice-icon" aria-hidden="true">
                      <Icon name="laptop" size={18} />
                    </span>
                    <span className="ob-choice-body">
                      <strong>{L("本地运行", "Run locally")}</strong>
                      <span>{L("无需 API Key，数据留在本机", "No API key needed · stays on this Mac")}</span>
                    </span>
                    <Icon name="chevronRight" size={16} className="ob-choice-chevron" />
                  </button>

                  <button
                    type="button"
                    className="ob-choice-card"
                    data-testid="ob-cloud-run"
                    onClick={() => setModelView("cloud-list")}
                  >
                    <span className="ob-choice-icon" aria-hidden="true">
                      <Icon name="sliders" size={18} />
                    </span>
                    <span className="ob-choice-body">
                      <strong>{L("配置大模型服务", "Cloud model providers")}</strong>
                      <span>{L("DeepSeek、Claude、OpenAI、Gemini、Kimi、Qwen…", "DeepSeek, Claude, OpenAI, Gemini, Kimi, Qwen…")}</span>
                    </span>
                    <Icon name="chevronRight" size={16} className="ob-choice-chevron" />
                  </button>
                </div>

                {anyReady && (
                  <div className="ob-ready-bar">
                    <span className="ob-ready-pill">
                      <span className="ob-status-dot" />
                      <span>
                        {L("已就绪：", "Ready: ")}
                        {localReadyModel
                          ? formatModelShort(localReadyModel)
                          : configuredProvider?.title || L("本机模型", "Local model")}
                      </span>
                    </span>
                    <button
                      type="button"
                      className="ob-primary-btn"
                      data-testid="ob-continue"
                      onClick={() => void advanceFromModel()}
                    >
                      <span>{L("下一步", "Continue")}</span>
                      <Icon name="arrowLeft" size={14} className="ob-arrow-right" />
                    </button>
                  </div>
                )}
              </>
            )}
          </section>
        )}

        {/* STEP 2: Default Workspace */}
        {step === 2 && (
          <section data-testid="ob-step-workspace" className="w-full flex flex-col items-center">
            <h1 className="ob-title has-subtitle">
              {L("选择默认工作空间", "Choose a default workspace")}
            </h1>
            <p className="ob-subtitle">
              {displayName
                ? L(`${displayName} 默认在这里读写与保存文件。`, `${displayName} reads and saves files here by default.`)
                : L("默认在这里读写与保存文件。", "Files are read and saved here by default.")}
            </p>

            <div className="ob-choices">
              <button
                type="button"
                className="ob-choice-card"
                data-testid="ob-pick-folder"
                onClick={() => void pickWorkspaceFolder()}
              >
                <span className="ob-choice-icon" aria-hidden="true">
                  <Icon name="folder" size={18} />
                </span>
                <span className="ob-choice-body">
                  <strong>
                    {workspacePath
                      ? shortFolderName(workspacePath)
                      : L("选择默认文件夹", "Choose a workspace folder")}
                  </strong>
                  <span title={workspacePath || undefined}>
                    {workspacePath
                      ? prettifyPath(workspacePath)
                      : L("点击从访达选择，也可进入后再选", "Pick from Finder, or decide later")}
                  </span>
                </span>
                {workspacePath ? (
                  <span className="ob-list-row-meta">{L("更改", "Change")}</span>
                ) : (
                  <Icon name="chevronRight" size={16} className="ob-choice-chevron" />
                )}
              </button>

              {workspaceError && <p role="alert" className="ob-error-line">{workspaceError}</p>}

              <button
                type="button"
                className="ob-primary-btn ob-primary-full"
                data-testid="ob-start"
                disabled={workspaceBusy}
                onClick={() => void finishSetup()}
              >
                <span>{workspaceBusy ? L("正在进入…", "Starting…") : L("开始使用", "Get started")}</span>
              </button>
            </div>
          </section>
        )}
      </div>

      {/* Bottom 3-step progress bar */}
      <footer className="ob-progress-footer" aria-label={L("设置进度", "Setup progress")}>
        <div className="ob-progress-track" data-testid="ob-progress">
          {[0, 1, 2].map((idx) => (
            <span
              key={idx}
              className={`ob-progress-seg${idx < step ? " is-done" : idx === step ? " is-active" : ""}`}
            />
          ))}
        </div>
        <span className="ob-progress-label">
          {step + 1} / 3 · {stepLabels[step]}
        </span>
      </footer>
    </main>
  );
}
