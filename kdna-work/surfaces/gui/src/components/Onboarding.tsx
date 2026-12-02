import { useEffect, useMemo, useState } from "react";
import * as api from "../api";
import type { Connector, LocalSetupStatus } from "../api";
import { ConnectorBadge } from "../connectors/ConnectorIcon";
import { useTranslation } from "react-i18next";
import { ProviderCards, ProviderForm, useProviderSetup } from "../providers/ProviderSetup";
import { LocalSetup } from "./LocalSetup";

// First-run onboarding: calm 2-step flow designed for a world-class first 5 minutes.
//   Step 0 — Pick a model: one-click local Ollama probe + top primary providers,
//            with the long tail tucked behind an expandable "more providers" toggle.
//   Step 1 — First 5-minute demo cards ("直接干活" & "挂载判断资产干活" + optional
//            automation), with SaaS connectors moved into a non-blocking, collapsed-by-
//            default disclosure so there is zero 13-key wall and zero 6-SaaS-connector wall.
// Replayable from Settings ▸ General ▸ "Run setup again".

const PRIMARY_PROVIDERS = new Set(["anthropic", "openai", "gemini", "deepseek", "qwen", "kimi"]);
const FEATURED_THRESHOLD = 6;

const TOOL_ROWS = [
  { name: "outlook", benefit: "shell.obToolOutlook", detail: "shell.obToolOutlookDetail" },
  { name: "slack", benefit: "shell.obToolSlack", detail: "shell.obToolSlackDetail" },
  { name: "github", benefit: "shell.obToolGithub", detail: "shell.obToolGithubDetail" },
  { name: "notion", benefit: "shell.obToolNotion", detail: "shell.obToolNotionDetail" },
  { name: "hubspot", benefit: "shell.obToolHubspot", detail: "shell.obToolHubspotDetail" },
  { name: "attio", benefit: "shell.obToolAttio", detail: "shell.obToolAttioDetail" },
];
const TOOLS_SOON = ["gmail", "google_calendar"];

export interface OnboardingProps {
  onDone: (next?: "work" | "gallery" | "automations") => void;
  /** Optional dedicated callback when the user picks the "挂载判断资产干活" demo card. */
  onStartJudgment?: () => void;
}

export function Onboarding({ onDone, onStartJudgment }: OnboardingProps) {
  const { t, i18n } = useTranslation();
  const isEn = (i18n?.language || "zh").toLowerCase().startsWith("en");
  const L = (zhText: string, enText: string) => (isEn ? enText : zhText);

  const [step, setStep] = useState(0);
  // Step 0 can branch into the guided local-run wizard (Ollama detect → pull → pack → demo).
  const [localMode, setLocalMode] = useState(false);
  const [showMoreProviders, setShowMoreProviders] = useState(false);
  const [ollamaProbe, setOllamaProbe] = useState<
    | { state: "idle" }
    | { state: "checking" }
    | { state: "ready"; models: number }
    | { state: "installed_stopped" }
    | { state: "missing" }
    | { state: "unavailable" }
  >({ state: "idle" });

  // -- step 0: model (featured providers + collapsible more + key form) -----------
  const ps = useProviderSetup();
  const [skipConfirm, setSkipConfirm] = useState(false);

  const anyReady =
    ps.providers.some((p) => p.configured && p.needs_key) || ps.keylessOk.size > 0;
  // Save contract (W1 R4..W1-tenth): dirty form must conclude save before advancing.
  const formNeedsSave = !!ps.sel && ps.dirty && (ps.credentialed || ps.secretFilled);
  const canNext = anyReady || formNeedsSave;

  const { featuredPs, morePs, moreCount } = useMemo(() => {
    const ordered = Array.isArray(ps.ordered) ? ps.ordered : [];
    if (ordered.length <= FEATURED_THRESHOLD) {
      return { featuredPs: ps, morePs: null, moreCount: 0 };
    }
    const featured = ordered.filter((p) => PRIMARY_PROVIDERS.has(p.name) || p.configured);
    const primaryList = featured.length > 0 ? featured : ordered.slice(0, FEATURED_THRESHOLD);
    const primaryNames = new Set(primaryList.map((p) => p.name));
    const rest = ordered.filter((p) => !primaryNames.has(p.name));
    return {
      featuredPs: { ...ps, ordered: primaryList },
      morePs: rest.length > 0 ? { ...ps, ordered: rest } : null,
      moreCount: rest.length,
    };
  }, [ps]);

  const probeLocalOllama = async () => {
    if (typeof api.localSetupStatus !== "function") {
      setLocalMode(true);
      return;
    }
    setOllamaProbe({ state: "checking" });
    try {
      const status: LocalSetupStatus = await api.localSetupStatus();
      if (status?.ok && status.server_alive) {
        const count = Array.isArray(status.models) ? status.models.length : 0;
        setOllamaProbe({ state: "ready", models: count });
      } else if (status?.binary) {
        setOllamaProbe({ state: "installed_stopped" });
      } else {
        setOllamaProbe({ state: "missing" });
      }
    } catch {
      setOllamaProbe({ state: "unavailable" });
    }
  };

  const advance = async () => {
    if (formNeedsSave) {
      ps.cancelBackTimer();
      const ok =
        ps.credentialed && !ps.secretChanged
          ? await ps.saveDirtyFields()
          : await ps.runTestAndSave();
      if (!ok) return;
    }
    setStep(1);
  };

  // -- step 1: first-5-minute demo cards + optional non-blocking tools drawer -----
  const [showOptionalTools, setShowOptionalTools] = useState(false);
  const [connectors, setConnectors] = useState<Connector[]>([]);

  // Poll connectors ONLY when the user explicitly expands the optional tools drawer.
  useEffect(() => {
    if (step !== 1 || !showOptionalTools) return;
    const load = () => {
      api.getConnectors().then(setConnectors).catch(() => {});
    };
    load();
    const timer = setInterval(load, 3000);
    return () => clearInterval(timer);
  }, [step, showOptionalTools]);

  const finish = async (next?: "work" | "gallery" | "automations") => {
    await api.setOnboarded(true).catch(() => {});
    onDone(next);
  };

  const finishWithJudgment = async () => {
    await api.setOnboarded(true).catch(() => {});
    if (onStartJudgment) {
      onStartJudgment();
    } else {
      onDone("work");
    }
  };

  const ollamaProbeMessage = (() => {
    switch (ollamaProbe.state) {
      case "checking":
        return L("正在探测本机 Ollama…", "Detecting local Ollama…");
      case "ready":
        return L(
          `已检测到本机 Ollama（${ollamaProbe.models} 个本地模型），点击上方卡片即可启用。`,
          `Local Ollama detected (${ollamaProbe.models} model(s)). Click the card above to activate.`,
        );
      case "installed_stopped":
        return L(
          "已安装 Ollama 但尚未运行，点击上方卡片按向导启动。",
          "Ollama is installed but not running. Click the card above to start it.",
        );
      case "missing":
        return L(
          "本机暂未安装 Ollama，点击上方卡片可免配置引导安装。",
          "Ollama is not installed yet. Click the card above for guided setup.",
        );
      case "unavailable":
        return L(
          "暂时无法探测本机服务，可直接进入本地设置向导。",
          "Could not reach local detection right now; open the local setup wizard directly.",
        );
      default:
        return "";
    }
  })();

  const dots = (
    <div className="flex justify-center gap-2 mb-5">
      {[0, 1].map((i) => (
        <span
          key={i}
          className={"w-1.5 h-1.5 rounded-full " + (i <= step ? "bg-accent" : "bg-line")}
        />
      ))}
    </div>
  );

  return (
    <div
      className="fixed inset-0 z-50 bg-ink/30 grid place-items-center"
      data-testid="onboarding"
      role="dialog"
      aria-modal="true"
      aria-label={t("shell.obWelcome")}
    >
      <div className="w-[600px] max-w-[92vw] h-[580px] max-h-[88vh] rounded-2xl border border-line bg-panel shadow-2xl p-8 flex flex-col">
        {dots}

        {step === 0 && localMode && (
          <LocalSetup onDone={() => finish("work")} onBack={() => setLocalMode(false)} />
        )}

        {step === 0 && !localMode && (
          <section data-testid="ob-step-model" className="flex-1 min-h-0 flex flex-col">
            <h1 className="text-title font-semibold">{t("shell.obWelcome")}</h1>
            <p className="text-body text-muted mt-0.5 mb-4">
              {t("shell.obModelHelp", { modelData: t("models.dataRouting") })}
            </p>

            {!ps.sel ? (
              <div className="flex-1 min-h-0 overflow-y-auto pr-1" data-testid="ob-provider-gallery">
                {/* Local zero-key entry + one-click Ollama auto-detection */}
                <div className="rounded-xl border border-accent/50 bg-accentSoft/30 p-3 mb-3">
                  <div className="flex items-center gap-3">
                    <button
                      type="button"
                      className="flex-1 min-w-0 flex items-center gap-3 text-left hover:opacity-90"
                      onClick={() => setLocalMode(true)}
                      data-testid="ob-local-run"
                    >
                      <span className="w-9 h-9 rounded-lg bg-accentSoft text-accent grid place-items-center text-body shrink-0">
                        ⌂
                      </span>
                      <span className="flex-1 min-w-0">
                        <b className="block text-body">{t("shell.obLocalRun")}</b>
                        <span className="block text-caption text-muted">{t("shell.obLocalRunHelp")}</span>
                      </span>
                    </button>
                    <button
                      type="button"
                      className="shrink-0 rounded-full border border-line bg-panel px-3 py-1.5 text-caption font-medium text-ink hover:border-lineStrong disabled:opacity-50"
                      onClick={() => void probeLocalOllama()}
                      disabled={ollamaProbe.state === "checking"}
                      data-testid="ob-ollama-probe"
                    >
                      {ollamaProbe.state === "checking"
                        ? L("探测中…", "Detecting…")
                        : L("探测本机 Ollama", "Detect Ollama")}
                    </button>
                  </div>
                  {ollamaProbeMessage ? (
                    <p
                      className="text-caption text-muted mt-2 pt-2 border-t border-line"
                      data-testid="ob-ollama-probe-result"
                    >
                      {ollamaProbeMessage}
                    </p>
                  ) : null}
                </div>

                {/* Curated primary providers (no 13-provider wall on first sight) */}
                <div className="mb-1.5 flex items-center justify-between">
                  <span className="text-caption font-medium text-muted">
                    {L("常用模型服务（选一个即可开始）", "Popular model providers (pick one to start)")}
                  </span>
                </div>
                <ProviderCards ps={featuredPs} tp="ob" />

                {morePs && moreCount > 0 ? (
                  <div className="mt-3">
                    <button
                      type="button"
                      className="w-full flex items-center justify-between rounded-xl border border-line bg-paper/60 px-3.5 py-2 text-caption text-muted hover:text-ink hover:border-lineStrong"
                      onClick={() => setShowMoreProviders((v) => !v)}
                      aria-expanded={showMoreProviders}
                      data-testid="ob-more-providers-toggle"
                    >
                      <span>
                        {showMoreProviders
                          ? L("收起更多供应商", "Hide more providers")
                          : L(`更多模型供应商（${moreCount} 家）`, `More model providers (${moreCount})`)}
                      </span>
                      <span aria-hidden>{showMoreProviders ? "▴" : "▾"}</span>
                    </button>
                    {showMoreProviders ? (
                      <div className="mt-2.5" data-testid="ob-more-providers">
                        <ProviderCards ps={morePs} tp="ob" />
                      </div>
                    ) : null}
                  </div>
                ) : null}
              </div>
            ) : (
              <div className="flex-1 min-h-0 overflow-y-auto pr-1">
                <ProviderForm ps={ps} tp="ob" />
              </div>
            )}

            <div className="flex items-center gap-3 pt-5">
              {!skipConfirm ? (
                <button
                  type="button"
                  className="text-caption text-faint hover:text-muted"
                  onClick={() => setSkipConfirm(true)}
                >
                  {t("shell.obSkip")}
                </button>
              ) : (
                <span className="text-caption text-muted">
                  {t("shell.obSkipWarn")}{" "}
                  <button type="button" className="text-accent" onClick={() => finish()}>
                    {t("shell.obSkipAnyway")}
                  </button>
                </span>
              )}
              <button
                type="button"
                className="ml-auto px-6 py-2 rounded-full bg-ink text-panel text-body disabled:opacity-40"
                disabled={!canNext || ps.verify.state === "testing"}
                onClick={advance}
                data-testid="ob-continue"
              >
                {t(ps.verify.state === "testing" ? "shell.obChecking" : "shell.obNext")}
              </button>
            </div>
            <p className="text-caption text-faint mt-3">{t("shell.obModelsHint")}</p>
          </section>
        )}

        {step === 1 && (
          <section data-testid="ob-step-done" className="flex-1 min-h-0 flex flex-col">
            <div className="flex-1 min-h-0 overflow-y-auto pr-1">
              <div className="text-center mb-4">
                <div className="w-10 h-10 rounded-full bg-okSoft text-ok grid place-items-center mx-auto mb-2 text-body font-semibold">
                  ✓
                </div>
                <h1 className="text-title font-semibold mb-0.5">{t("shell.obAllSet")}</h1>
                <p className="text-body text-muted">{t("shell.obTwoWays")}</p>
              </div>

              {/* Zero-jargon first-5-minute demo cards */}
              <div className="space-y-2.5" data-testid="ob-demo-cards">
                <button
                  type="button"
                  className="w-full flex items-start gap-3 rounded-tokcard border border-line hover:border-accent bg-panel px-4 py-3.5 text-left transition-colors"
                  onClick={() => finish("work")}
                  aria-label={t("shell.obStartWorking")}
                  data-testid="ob-start"
                >
                  <span className="w-9 h-9 rounded-lg bg-accentSoft text-accent grid place-items-center text-body shrink-0">
                    ✦
                  </span>
                  <span className="flex-1 min-w-0">
                    <span className="flex items-center gap-2">
                      <b className="text-body">{L("直接干活", "Start working right away")}</b>
                      <span className="rounded-full bg-paper px-2 py-0.5 text-micro text-muted">
                        {L("1 分钟上手", "Quick start")}
                      </span>
                    </span>
                    <span className="block text-caption text-muted mt-0.5">
                      {t("shell.obStartWorkingDetail")}
                    </span>
                  </span>
                  <span className="text-faint self-center">›</span>
                </button>

                <button
                  type="button"
                  className="w-full flex items-start gap-3 rounded-tokcard border border-accent/45 hover:border-accent bg-accentSoft/25 px-4 py-3.5 text-left transition-colors"
                  onClick={() => void finishWithJudgment()}
                  data-testid="ob-demo-judgment"
                >
                  <span className="w-9 h-9 rounded-lg bg-accentSoft text-accent grid place-items-center text-body shrink-0">
                    ◈
                  </span>
                  <span className="flex-1 min-w-0">
                    <span className="flex items-center gap-2">
                      <b className="text-body">{L("挂载判断资产干活", "Work with a judgment asset")}</b>
                      <span className="rounded-full bg-accentSoft px-2 py-0.5 text-micro text-accent font-medium">
                        {L("推荐体验", "Recommended")}
                      </span>
                    </span>
                    <span className="block text-caption text-muted mt-0.5">
                      {L(
                        "带上一份可复用的审稿或决策标准，让助手严格按你的红线把关、解释依据并给出结论。",
                        "Attach a reusable review or decision standard so the assistant checks work against your principles.",
                      )}
                    </span>
                  </span>
                  <span className="text-faint self-center">›</span>
                </button>

                <button
                  type="button"
                  className="w-full flex items-start gap-3 rounded-tokcard border border-line hover:border-accent bg-panel px-4 py-3 text-left transition-colors"
                  onClick={() => finish("automations")}
                  data-testid="ob-cta-automation"
                >
                  <span className="w-9 h-9 rounded-lg bg-paper text-muted grid place-items-center text-body shrink-0">
                    ◷
                  </span>
                  <span className="flex-1 min-w-0">
                    <b className="block text-body">{t("shell.obFirstAutomation")}</b>
                    <span className="block text-caption text-muted">
                      {t("shell.obFirstAutomationDetail")}
                    </span>
                  </span>
                  <span className="text-faint self-center">›</span>
                </button>
              </div>

              {/* Non-blocking optional SaaS connectors drawer (collapsed by default) */}
              <div className="mt-4 rounded-xl border border-line bg-paper/50">
                <button
                  type="button"
                  className="w-full flex items-center justify-between gap-2 px-3.5 py-2.5 text-left"
                  onClick={() => setShowOptionalTools((v) => !v)}
                  aria-expanded={showOptionalTools}
                  data-testid="ob-optional-tools-toggle"
                >
                  <span className="min-w-0 flex-1">
                    <span className="block text-caption font-semibold text-ink">
                      {t("shell.obConnectTools")}
                    </span>
                    <span className="block text-micro text-muted">
                      {L("可选，不阻塞起步；也可随时在「设置 ▸ 连接器」按需接入。", "Optional — skip now and connect anytime in Settings.")}
                    </span>
                  </span>
                  <span className="text-caption text-muted shrink-0" aria-hidden>
                    {showOptionalTools ? "▴" : "▾"}
                  </span>
                </button>

                {showOptionalTools && (
                  <div className="px-3.5 pb-3.5 pt-2 border-t border-line" data-testid="ob-step-tools">
                    <p className="text-caption text-muted mb-2.5">{t("shell.obToolsLede")}</p>
                    <div data-testid="ob-tool-gallery">
                      {TOOL_ROWS.map(({ name, benefit, detail }) => {
                        const c = connectors.find((x) => x.name === name);
                        if (!c) return null;
                        return (
                          <div
                            key={name}
                            className="flex items-center gap-3 py-2 border-b border-line last:border-0"
                            data-testid={`ob-tool-${name}`}
                          >
                            <ConnectorBadge connector={c} size={30} title={c.title} />
                            <span className="min-w-0 flex-1">
                              <span className="block text-body font-semibold leading-tight">{t(benefit)}</span>
                              <span className="block text-caption text-muted truncate">{t(detail)}</span>
                            </span>
                            {c.connected && (
                              <span className="text-caption text-ok font-medium shrink-0">
                                {t("shell.obConnected")}
                              </span>
                            )}
                          </div>
                        );
                      })}
                      <div className="flex items-center gap-3 py-2" data-testid="ob-tool-google-soon">
                        <span className="flex gap-1.5 opacity-40 grayscale">
                          {TOOLS_SOON.map((n) => {
                            const c = connectors.find((x) => x.name === n);
                            return c ? <ConnectorBadge key={n} connector={c} size={26} title={c.title} /> : null;
                          })}
                        </span>
                        <span className="min-w-0 flex-1">
                          <span className="block text-body font-semibold leading-tight text-faint">
                            {t("shell.obGoogleSoon")}
                          </span>
                          <span className="block text-caption text-faint truncate">
                            {t("shell.obGoogleSoonDetail")}
                          </span>
                        </span>
                      </div>
                    </div>

                    <p className="text-caption text-faint mt-2.5">{t("shell.obToolsHelp")}</p>
                  </div>
                )}
              </div>
            </div>

            <div className="flex items-center gap-3 pt-4 border-t border-line mt-3">
              <button
                type="button"
                className="text-caption text-faint hover:text-muted"
                onClick={() => setStep(0)}
                data-testid="ob-back-to-model"
              >
                {L("← 返回模型选择", "← Back to models")}
              </button>
              <button
                type="button"
                className="ml-auto px-4 py-1.5 rounded-full border border-line text-caption text-muted hover:text-ink hover:border-lineStrong shrink-0"
                onClick={() => finish("work")}
                data-testid="ob-tools-skip"
              >
                {t("shell.obContinueWithoutSignIn")}
              </button>
            </div>
            <p className="text-caption text-faint text-center mt-2">{t("shell.obReplayHint")}</p>
          </section>
        )}
      </div>
    </div>
  );
}
