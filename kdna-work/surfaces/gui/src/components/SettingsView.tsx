import { VOICE_TEST_OWNER } from "../dictationDraft";
import { useEffect, useRef, useState } from "react";
import {
  clearBrowserRun,
  DEFAULT_PRODUCT_CAPABILITIES,
  getBrowserRun,
  getSettings,
  getTrustedWorkspaces,
  setBrowserRun,
  setCompactionSettings,
  setContextBar,
  setOnboarded,
  setPdfSettings,
  setScratchBase,
  setSessionsPeek,
  setWorkspaceTrusted,
  type BrowserRunStatus,
  type CompanionEdgeCapability,
  type CompactionSettings,
  type ModelSettings,
  type PdfSettings,
  type WorkspaceCommandTrust,
} from "../api";
import {
  cancelDictationModelDownload,
  readDictationResult,
  acknowledgeDictationResult,
  deleteDictationModel,
  downloadDictationModel,
  getAutostart,
  getDictationStatus,
  getKeepAwake,
  isTauri,
  listenDictationDownloadProgress,
  markDictationTestPassed,
  pickFolder,
  setAutostart,
  setDictationLanguage,
  setDictationModel,
  setKeepAwake,
  startDictation,
  stopDictation,
  verifyDictationModel,
  type DictationDownloadProgress,
  type DictationStatus,
  type VoiceLanguage,
} from "../tauri";
import { useThemePref } from "../theme";
import { useTranslation } from "react-i18next";
import { setLanguage, type Language } from "../i18n";
import {
  applyUpdateResult,
  checkForUpdateResult,
  currentUpdateChannel,
  type UpdateInfo,
} from "../updates";
import { Icon } from "./Icon";
import { PanelHead } from "./IntegrationsView";
import { ModelsTab } from "./ManageTabs";
import { GalleryModal } from "./GalleryModal";
import { PersonasTab } from "./PersonasTab";
import { SkillsTab } from "./SkillsTab";
import { ChannelsSection } from "./channels/ChannelsSection";
import { DualModelRoutingCard } from "./DualModelRoutingCard";
import { MobilePairingPanel } from "./MobilePairingPanel";
import { showPersonas } from "../flags";
import { AccountSection } from "./AccountSection";
import { IsolationStatusSection } from "./IsolationStatusSection";
import { WorkspaceSafeToggle } from "./WorkspaceSafeToggle";
import { RecoverySection } from "./RecoverySection";
import { GrowthSection } from "./GrowthSection";
import { MemoryPreferencesView } from "./MemoryPreferencesView";
import { ReaderViewStyleSettings } from "./KdnaEmbeddedReader";
import { PageShell, PageBack } from "./PageShell";
import { AsyncNote } from "./AsyncState";

// Settings, restructured (Option 2) into a full-page surface that mirrors IntegrationsView's shell:
// a left sub-nav (General · Memory · Channels · Models · Skills · Voice · Personas · Account) + centered panel.
// "appearance" is the General tab's stable key — callers deep-link with it, so the
// rename (UX-021) changed only the label. "files" folded into General as a card.
export type SetTab = "appearance" | "memory" | "channels" | "models" | "skills" | "voice" | "personas" | "account";

const CARD = "rounded-tokcard border border-line bg-panel";
const FIELD_LABEL = "text-caption font-medium text-ink";
const FIELD_HELP = "text-caption text-muted mt-t2 leading-relaxed";
const INPUT =
  "flex-1 min-w-0 px-3 py-2 rounded-tok border border-line bg-paper text-body text-ink outline-none focus:border-accent";
const BTN_ACCENT = "text-caption px-3 py-2 rounded-tok bg-accent text-white shrink-0 disabled:opacity-40";
const BTN_BORDERED =
  "text-caption px-3 py-2 rounded-tok border border-line bg-paper hover:border-lineStrong shrink-0";

// Settings retain the last confirmed value. A failed read is unknown; a failed
// write leaves that value unchanged and retains the exact operation for retry.
function useSettingsFeedback() {
  const [readFailed, setReadFailed] = useState(false);
  const [retrySave, setRetrySave] = useState<(() => void) | null>(null);
  const [saving, setSaving] = useState(false);
  const pending = useRef(false);
  const read = async <T,>(request: Promise<T>, apply: (value: T) => void) => {
    try { const value = await request; apply(value); setReadFailed(false); }
    catch { setReadFailed(true); }
  };
  const save = async (request: () => Promise<void>) => {
    if (pending.current) return;
    pending.current = true; setSaving(true); setRetrySave(null);
    try { await request(); }
    catch { setRetrySave(() => () => { void save(request); }); }
    finally { pending.current = false; setSaving(false); }
  };
  return { readFailed, retrySave, saving, read, save, discardSaveError: () => setRetrySave(null) };
}

function SettingsFeedback({ status, refresh, id }: {
  status: ReturnType<typeof useSettingsFeedback>; refresh: () => void; id: string;
}) {
  const { t } = useTranslation();
  return <>
    {status.readFailed && <AsyncNote kind="error" onRetry={refresh} testId={`${id}-read-error`} />}
    {status.retrySave && <AsyncNote kind="error" text={t("settings.saveFailed")} onRetry={status.retrySave} testId={`${id}-save-error`} />}
  </>;
}

function SettingsLoadingCard({ title, status, refresh, id }: {
  title: string; status: ReturnType<typeof useSettingsFeedback>; refresh: () => void; id: string;
}) {
  return <div className={CARD + " p-4 mb-4"} data-testid={id}>
    <div className={FIELD_LABEL}>{title}</div>
    {status.readFailed ? <SettingsFeedback status={status} refresh={refresh} id={id} /> : <AsyncNote kind="loading" />}
  </div>;
}

function requireSaved(result: { ok?: boolean } | null | undefined) {
  if (result?.ok !== true) throw new Error("settings-save-failed");
}

const SET_TABS: { key: SetTab; labelKey: string; icon: "sliders" | "code" | "mic" | "sparkle" | "book" | "shield" | "plug" }[] = [
  { key: "appearance", labelKey: "shell.settingsGeneral", icon: "sliders" },
  { key: "memory", labelKey: "shell.settingsMemory", icon: "sparkle" },
  // 渠道面 (2026-09-20): where you make the coworker reachable in a chat. Its own section, apart
  // from Connectors/Tools — "can it talk to me on Telegram?" is not "is this tool connected".
  { key: "channels", labelKey: "shell.settingsChannels", icon: "plug" },
  { key: "models", labelKey: "shell.settingsModels", icon: "code" },
  { key: "skills", labelKey: "shell.settingsSkills", icon: "book" },
  { key: "voice", labelKey: "shell.settingsVoice", icon: "mic" },
  { key: "personas", labelKey: "shell.settingsPersonas", icon: "sparkle" },
  { key: "account", labelKey: "shell.settingsAccount", icon: "shield" },
];

export function SettingsView({
  initialTab,
  focusPhone,
  onOpenPersona,
  onCreateSkill,
  onOpenKdnaLibrary,
  returnAction,
  companionEdge = DEFAULT_PRODUCT_CAPABILITIES.companion_edge,
  cloudIdentityEnabled = DEFAULT_PRODUCT_CAPABILITIES.cloud_identity.enabled,
}: {
  initialTab?: SetTab;
  focusPhone?: boolean;
  returnAction?: { label: string; onReturn: () => void };
  onOpenPersona?: (id: string) => void;
  // Skills doorway (SKILLS-SPEC §5.2): start a new conversation with the description
  // prefilled — the worker builds the skill and proposes it via save_skill.
  onCreateSkill?: (description: string) => void;
  /** Jump to the KDNA judgment asset library from the Preferences & Memory boundary card. */
  onOpenKdnaLibrary?: () => void;
  companionEdge?: CompanionEdgeCapability;
  cloudIdentityEnabled?: boolean;
}) {
  const { t: tr } = useTranslation();
  // Account is always discoverable. The backend status owns availability;
  // a per-browser flag must not hide the only way to manage an account.
  const personas = showPersonas();
  const tabs = SET_TABS.filter(
    (t) => t.key !== "personas" || personas,
  );
  const wanted =
    initialTab && (initialTab !== "personas" || personas)
      ? initialTab
      : "appearance";
  const [tab, setTab] = useState<SetTab>(wanted);
  const [devCompanionOpen, setDevCompanionOpen] = useState(false);
  const phoneSection = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (focusPhone && tab === "channels") phoneSection.current?.focus();
  }, [focusPhone, tab]);

  return (
    <PageShell
      width="max-w-3xl"
      subnav={
        <nav className="page-subnav w-[208px] shrink-0 border-r border-line bg-panel/40 px-3 py-4" aria-label={tr("shell.settings")}>
          <div className="px-2 text-body font-semibold mb-3 flex items-center gap-2">
            <Icon name="gear" size={16} /> {tr("shell.settings")}
          </div>
          {tabs.map((tabDef) => {
            const active = tab === tabDef.key;
            return (
              <button
                key={tabDef.key}
                data-testid={`settings-tab-${tabDef.key}`}
                className={
                  "w-full text-left px-t3 py-2 rounded-tok text-body flex items-center gap-2 " +
                  (active ? "bg-paper text-accent font-medium" : "text-muted hover:bg-paper hover:text-ink")
                }
                onClick={() => setTab(tabDef.key)}
              >
            <Icon name={tabDef.icon} size={15} /> {tr(tabDef.labelKey)}
          </button>
        );
      })}
    </nav>
  }
>
      {returnAction && <PageBack label={returnAction.label} onClick={returnAction.onReturn} />}
      {tab === "appearance" ? (
        <>
          <AppearanceSection />
          {/* Track G · G3: the live "am I in a sandbox right now?" block + workspace safety guardrail. */}
          <IsolationStatusSection />
          <div className="mt-4">
            <WorkspaceSafeToggle cardPlacement="inline" persist={true} />
          </div>
          <details className={CARD + " p-4 mt-4"} data-testid="settings-advanced-disclosure">
            <summary
              className="cursor-pointer select-none flex items-center justify-between gap-2 text-body font-medium text-ink"
              data-testid="settings-advanced-summary"
            >
              <span>{tr("shell.settingsAdvanced")}</span>
              <Icon name="chevronDown" size={14} className="text-muted shrink-0" />
            </summary>
            <div className={FIELD_HELP + " mb-4"}>{tr("shell.settingsAdvancedHelp")}</div>
            <SidebarCard />
            <ContextBarCard />
            <TrustedWorkspacesCard />
            <BrowserRunCard />
            <RecoverySection />
            <GrowthSection />
          </details>
        </>
      ) : tab === "memory" ? (
        <section>
          <PanelHead title={tr("shell.settingsMemory")} sub={tr("shell.settingsMemorySub")} />
          <MemoryPreferencesView onOpenKdnaLibrary={onOpenKdnaLibrary} />
        </section>
      ) : tab === "channels" ? (
        <section>
          <PanelHead title={tr("shell.settingsChannels")} sub={tr("shell.channelsSub")} />
          <ChannelsSection />
          {companionEdge.state !== "disabled" && <div className="mt-6" ref={phoneSection} tabIndex={-1} role="region"
            aria-label={tr("mobilePairing.connectPhone")} data-testid="settings-connect-phone">
            {companionEdge.state === "ready" ? (
              <MobilePairingPanel
                onOpenAccountSettings={cloudIdentityEnabled ? () => setTab("account") : undefined}
                cloudIdentityEnabled={cloudIdentityEnabled}
                edgeModeHint={companionEdge.edge_mode}
              />
            ) : companionEdge.state === "sign_in_required" ? (
              <div className={CARD + " p-4"} data-testid="companion-edge-signin-card" role="note">
                <div className="flex items-start justify-between gap-4 flex-wrap">
                  <div className="min-w-0 flex-1">
                    <h2 className="text-body font-semibold text-ink">
                      {tr("mobilePairing.signInGuidanceTitle")}
                    </h2>
                    <p className={FIELD_HELP}>
                      {companionEdge.notice || tr("mobilePairing.signInGuidanceDesc")}
                    </p>
                  </div>
                  {cloudIdentityEnabled && (
                    <button
                      type="button"
                      className={BTN_ACCENT}
                      data-testid="companion-edge-signin-btn"
                      onClick={() => setTab("account")}
                    >
                      {tr("mobilePairing.signInCardAction")}
                    </button>
                  )}
                </div>
              </div>
            ) : companionEdge.state === "unavailable" || cloudIdentityEnabled ? (
              <div className={CARD + " p-4"} data-testid="companion-edge-unavailable-card" role="note">
                <h2 className="text-body font-semibold text-ink">
                  {tr("mobilePairing.unavailableTitle")}
                </h2>
                <p className={FIELD_HELP}>
                  {companionEdge.notice || tr("mobilePairing.unavailableDesc")}
                </p>
              </div>
            ) : (
              <details
                className={CARD + " p-4 companion-edge-dev-disclosure"}
                data-testid="companion-edge-dev-disclosure"
                onToggle={(event) => setDevCompanionOpen(event.currentTarget.open)}
              >
                <summary
                  className="cursor-pointer select-none flex items-start justify-between gap-3"
                  data-testid="companion-edge-dev-summary"
                >
                  <div className="min-w-0">
                    <div className="text-body font-medium text-ink">
                      {tr("mobilePairing.devDisclosureTitle")}
                    </div>
                    <p className={FIELD_HELP}>{tr("mobilePairing.devDisclosureDesc")}</p>
                  </div>
                  <Icon
                    name="chevronDown"
                    size={14}
                    className="companion-edge-dev-chevron text-muted shrink-0 mt-1"
                  />
                </summary>
                {devCompanionOpen && (
                  <div className="mt-4">
                    <MobilePairingPanel
                      onOpenAccountSettings={cloudIdentityEnabled ? () => setTab("account") : undefined}
                      cloudIdentityEnabled={cloudIdentityEnabled}
                      edgeModeHint={companionEdge.edge_mode}
                    />
                  </div>
                )}
              </details>
            )}
          </div>}
        </section>
      ) : tab === "models" ? (
        <section>
          <PanelHead
            title={tr("shell.settingsModels")}
            sub={tr("shell.modelsSub", { modelData: `${tr("models.dataRouting")} ${tr("models.titleRouting")}` })}
          />
          <ModelsTab />
          {/* Token savings is model-spend behavior, so it lives here (UX-021),
              not under General. */}
          <div className="mt-6">
            <DualModelRoutingCard />
            <TokenSavingsCard />
            <CompactionCard />
          </div>
        </section>
      ) : tab === "skills" ? (
        <SkillsTab onCreateSkill={onCreateSkill} />
      ) : tab === "voice" ? (
        <VoiceInputSection />
      ) : tab === "personas" ? (
        <PersonasSection onOpenPersona={onOpenPersona} />
      ) : (
        <section>
          <PanelHead title={tr("shell.settingsAccount")} sub={tr("shell.accountSub")} />
          <AccountSection cloudIdentityEnabled={cloudIdentityEnabled} />
        </section>
      )}
    </PageShell>
  );
}

// -- Voice input: deliberate model provisioning + compatibility + microphone test (§37) --------
const voiceError = (error: unknown, fallback: string) =>
  error instanceof Error ? error.message : typeof error === "string" ? error : fallback;

const formatBytes = (bytes: number) => {
  if (!bytes) return "0 MiB";
  return `${Math.round(bytes / 1024 / 1024)} MiB`;
};

const VOICE_MODEL_STORAGE_KEY = "kdna-work:voice-model";
const VOICE_LANG_STORAGE_KEY = "kdna-work:voice-language";

interface WhisperModelOption {
  id: string;
  labelKey: string;
  descKey: string;
  bytes: number;
  multilingual: boolean;
}

// Third-party whisper.cpp upstream model filenames; multilingual ggml-base.bin is default.
const WHISPER_MODELS: WhisperModelOption[] = [
  {
    id: "ggml-base.bin",
    labelKey: "shell.voiceModelBaseLabel",
    descKey: "shell.voiceModelBaseDesc",
    bytes: 147_964_211,
    multilingual: true,
  },
  {
    id: "ggml-small.bin",
    labelKey: "shell.voiceModelSmallLabel",
    descKey: "shell.voiceModelSmallDesc",
    bytes: 488_636_416,
    multilingual: true,
  },
  {
    id: "ggml-large-v3-turbo.bin",
    labelKey: "shell.voiceModelTurboLabel",
    descKey: "shell.voiceModelTurboDesc",
    bytes: 1_620_000_000,
    multilingual: true,
  },
  {
    id: "ggml-base.en.bin",
    labelKey: "shell.voiceModelBaseEnLabel",
    descKey: "shell.voiceModelBaseEnDesc",
    bytes: 147_964_211,
    multilingual: false,
  },
];

const VOICE_LANGUAGES: { value: VoiceLanguage; labelKey: string }[] = [
  { value: "auto", labelKey: "shell.voiceLangAuto" },
  { value: "zh", labelKey: "shell.voiceLangZh" },
  { value: "en", labelKey: "shell.voiceLangEn" },
];

function readStoredVoiceModel(): string {
  try {
    const raw = localStorage.getItem(VOICE_MODEL_STORAGE_KEY);
    if (raw === "ggml-large-v3-turbo") return "ggml-large-v3-turbo.bin";
    if (raw && WHISPER_MODELS.some((m) => m.id === raw)) return raw;
  } catch { /* ignore unavailable storage */ }
  return "ggml-base.bin";
}

function readStoredVoiceLang(): VoiceLanguage {
  try {
    const raw = localStorage.getItem(VOICE_LANG_STORAGE_KEY);
    if (raw === "auto" || raw === "zh" || raw === "en") return raw;
  } catch { /* ignore unavailable storage */ }
  return "auto";
}

function VoiceInputSection() {
  const { t } = useTranslation();
  const [status, setStatus] = useState<DictationStatus | null>(null);
  const [progress, setProgress] = useState<DictationDownloadProgress | null>(null);
  const [phase, setPhase] = useState<"idle" | "downloading" | "verifying" | "testing" | "transcribing">("idle");
  const [error, setError] = useState<string | null>(null);
  const [testTranscript, setTestTranscript] = useState("");
  const [selectedModel, setSelectedModel] = useState<string>(readStoredVoiceModel);
  const [voiceLang, setVoiceLang] = useState<VoiceLanguage>(readStoredVoiceLang);
  const desktop = isTauri();

  const publish = (next: DictationStatus) => {
    setStatus(next);
    const reportedId = next.model_id || next.model_name;
    if (reportedId && WHISPER_MODELS.some((m) => m.id === reportedId)) {
      setSelectedModel(reportedId);
    }
    if (next.language === "auto" || next.language === "zh" || next.language === "en") {
      setVoiceLang(next.language);
    }
    window.dispatchEvent(new CustomEvent("coworker:voice-input-changed", { detail: next }));
  };

  const handleModelChange = async (modelId: string) => {
    setSelectedModel(modelId);
    setError(null);
    try { localStorage.setItem(VOICE_MODEL_STORAGE_KEY, modelId); } catch { /* ignore */ }
    const updated = await setDictationModel(modelId);
    if (updated) publish(updated);
  };

  const handleLanguageChange = async (lang: VoiceLanguage) => {
    setVoiceLang(lang);
    setError(null);
    try { localStorage.setItem(VOICE_LANG_STORAGE_KEY, lang); } catch { /* ignore */ }
    const updated = await setDictationLanguage(lang);
    if (updated) publish(updated);
  };

  const activeModelDef = WHISPER_MODELS.find((m) => m.id === selectedModel) || WHISPER_MODELS[0];
  const reportedModelEntry = status?.available_models?.find(
    (entry) => entry.id === activeModelDef.id || entry.file_name === activeModelDef.id,
  );
  const activeModelBytes = reportedModelEntry?.bytes || status?.model_bytes || activeModelDef.bytes;

  useEffect(() => {
    if (!desktop) return;
    let active = true;
    let unlisten = () => {};
    void listenDictationDownloadProgress((next) => {
      if (active) setProgress(next);
    }).then((stop) => {
      unlisten = stop;
    });
    void getDictationStatus().then(async (initial) => {
      if (!active || !initial) return;
      publish(initial);
      // One-time migration for models installed by the first STT cut, before verification markers.
      if (initial.model_installed && !initial.model_verified) {
        setPhase("verifying");
        try {
          const verified = await verifyDictationModel();
          if (active) publish(verified);
          } catch (verifyError) {
            if (active) setError(voiceError(verifyError, t("shell.voiceErrorFallback")));
          } finally {
          if (active) setPhase("idle");
        }
      }
    });
    return () => {
      active = false;
      unlisten();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [desktop]);

  const download = async () => {
    setError(null);
    setProgress({ downloaded_bytes: 0, total_bytes: status?.model_bytes || activeModelDef.bytes });
    setPhase("downloading");
    try {
      publish(await downloadDictationModel());
    } catch (downloadError) {
      setError(voiceError(downloadError, t("shell.voiceErrorFallback")));
      const latest = await getDictationStatus();
      if (latest) publish(latest);
    } finally {
      setPhase("idle");
    }
  };

  const cancelDownload = async () => {
    await cancelDictationModelDownload().catch(() => undefined);
  };

  const repair = async () => {
    setError(null);
    try {
      publish(await deleteDictationModel());
      await download();
    } catch (repairError) {
      setError(voiceError(repairError, t("shell.voiceErrorFallback")));
    }
  };

  const remove = async () => {
    if (!window.confirm(t("shell.voiceConfirmDelete"))) return;
    setError(null);
    try {
      publish(await deleteDictationModel());
      setTestTranscript("");
      setProgress(null);
    } catch (deleteError) {
      setError(voiceError(deleteError, t("shell.voiceErrorFallback")));
    }
  };

  const ownRecording = status?.owner === VOICE_TEST_OWNER && status.recording;
  const occupied = !!status && (status.recording || (!!status.phase && status.phase!=="idle"));
  const foreignRecording = occupied && status?.owner !== VOICE_TEST_OWNER;
  const nativeBusy = status?.phase==="starting" || status?.phase==="transcribing";
  const claiming = useRef(false);
  useEffect(()=>{
    if(status?.owner!==VOICE_TEST_OWNER||status.phase!=="ready"||claiming.current)return;
    claiming.current=true;
    void (async()=>{
      const result=await readDictationResult(VOICE_TEST_OWNER);
      const transcript=result.text?.trim()||"";
      setTestTranscript(transcript);
      if(transcript&&!result.error)await markDictationTestPassed(VOICE_TEST_OWNER,result.id);
      else setError(result.error || t("shell.voiceNoSpeech"));
      await acknowledgeDictationResult(VOICE_TEST_OWNER,result.id);
      const next=await getDictationStatus();if(next)publish(next);
    })().catch(e=>setError(voiceError(e,t("shell.voiceErrorFallback")))).finally(()=>{claiming.current=false;});
  },[status,t]);
  useEffect(()=>{
    if(!occupied)return;
    const timer=window.setInterval(()=>{void getDictationStatus().then(next=>{if(next)publish(next);});},1000);
    return()=>window.clearInterval(timer);
  },[occupied]);
  const toggleTest = async () => {
    if (!status?.supported || !status.model_verified || nativeBusy) return;
    setError(null);
    try {
      const latest=await getDictationStatus();
      if(!latest)throw new Error(t("shell.voiceErrorFallback"));
      if(latest.recording || (latest.phase && latest.phase!=="idle")){
        if(latest.owner!==VOICE_TEST_OWNER){setError(t("shell.voiceInUse"));return;}
        if(!latest.recording)return;
        setPhase("transcribing");
        publish(await stopDictation(VOICE_TEST_OWNER));
      } else {
        setTestTranscript("");setPhase("testing");
        publish(await startDictation(VOICE_TEST_OWNER));
      }
    } catch(testError){
      setError(voiceError(testError,t("shell.voiceErrorFallback")));
      const latest=await getDictationStatus();if(latest)publish(latest);
    } finally {setPhase("idle");}
  };

  const downloading = phase === "downloading" || !!status?.download_in_progress;
  const progressTotal = progress?.total_bytes || status?.model_bytes || activeModelDef.bytes || 1;
  const progressPercent = Math.min(100, Math.round(((progress?.downloaded_bytes || 0) / progressTotal) * 100));
  const ready = !!status?.supported && !!status?.model_verified && !!status?.test_passed;

  return (
    <section>
      <PanelHead
        title={t("shell.settingsVoice")}
        sub={t("shell.voiceSub")}
      />

      {!desktop ? (
        <div className={CARD + " py-10 px-6 flex flex-col items-center text-center gap-3"}>
          <span className="page-empty-stage-icon" aria-hidden="true">
            <Icon name="mic" size={20} />
          </span>
          <p className="text-body text-muted max-w-md">{t("shell.voiceDesktopOnly")}</p>
        </div>
      ) : (
        <div className="space-y-4">
          <div className="rounded-tokmd border border-okLine bg-okSoft px-4 py-3 text-caption text-ok">
            <span className="font-medium">{t("shell.voicePrivate")}</span> {t("shell.voicePrivateHelp")}
          </div>

          <div className={CARD}>
            <div className="p-4 flex items-start gap-3">
              <Icon name="code" size={18} className="text-accent mt-t1" />
              <div className="min-w-0 flex-1">
                <div className="text-body font-medium">{t("shell.voiceThisDevice")}</div>
                <div className="text-caption text-muted mt-1">{status?.device_summary || t("shell.voiceChecking")}</div>
                {status?.compatibility_reason && <div className="text-caption text-danger mt-t2">{status.compatibility_reason}</div>}
              </div>
              {status && (
                <span className={"text-caption px-2 py-1 rounded-pill " + (status.supported ? "bg-okSoft text-ok border border-okLine" : "bg-dangerSoft text-danger")}>
                  {status.supported ? t("shell.voiceCompatible") : t("shell.voiceUnsupported")}
                </span>
              )}
            </div>
            <div className="border-t border-line bg-paper/50 px-4 py-3 grid grid-cols-2 gap-3 text-caption text-muted">
              <div><span className="block text-ink font-medium">Mac</span>{t("shell.voiceMacReq")}</div>
              <div><span className="block text-ink font-medium">Windows</span>{t("shell.voiceWindowsReq")}</div>
              <div><span className="block text-ink font-medium">{t("shell.voiceMemory")}</span>{t("shell.voiceMemoryReq")}</div>
              <div><span className="block text-ink font-medium">{t("shell.voiceProcessor")}</span>{t("shell.voiceProcessorReq")}</div>
            </div>
          </div>

          <div className={CARD} data-testid="voice-model-card">
            <div className="p-4 flex items-center gap-3">
              <div className="w-9 h-9 rounded-tok bg-accentSoft text-accent grid place-items-center font-semibold">W</div>
              <div className="min-w-0 flex-1">
                <div className="text-body font-medium" data-testid="voice-active-model-title">
                  {t(activeModelDef.labelKey)}
                </div>
                <div className="text-caption text-muted mt-t1">
                  {status?.model_verified
                    ? t("shell.voiceModelInstalled", { size: formatBytes(activeModelBytes) })
                    : t("shell.voiceModelLocal", { size: formatBytes(activeModelBytes) })}
                  {" · "}
                  <span className="font-mono text-micro text-faint">{t("shell.voiceActiveModelChip", { model: activeModelDef.id })}</span>
                </div>
              </div>
              {status?.model_verified ? (
                <>
                  <span className="text-caption px-2 py-1 rounded-pill bg-okSoft text-ok border border-okLine">{t("shell.voiceVerified")}</span>
                  <button className={BTN_BORDERED} onClick={() => void repair()}>{t("shell.voiceRepair")}</button>
                  <button className="text-caption text-danger px-2 py-2" onClick={() => void remove()}>{t("shell.delete")}</button>
                </>
              ) : downloading ? (
                <button className={BTN_BORDERED} onClick={() => void cancelDownload()}>{t("common.cancel")}</button>
              ) : phase === "verifying" ? (
                <span className="text-caption text-muted">{t("shell.voiceVerifying")}</span>
              ) : (
                <button className={BTN_ACCENT} disabled={!status?.supported} onClick={() => void download()}>{t("shell.voiceDownload")}</button>
              )}
            </div>

            <div className="border-t border-line px-4 py-3 space-y-3 bg-paper/40">
              <div>
                <label htmlFor="voice-model-select" className={FIELD_LABEL + " block mb-1.5"}>
                  {t("shell.voiceModelSection")}
                </label>
                <select
                  id="voice-model-select"
                  className="w-full px-3 py-2 rounded-tok border border-line bg-panel text-body text-ink outline-none focus:border-accent"
                  aria-label={t("shell.voiceModelSelectAria")}
                  data-testid="voice-model-selector"
                  disabled={downloading || occupied}
                  value={selectedModel}
                  onChange={(e) => void handleModelChange(e.target.value)}
                >
                  {WHISPER_MODELS.map((m) => (
                    <option key={m.id} value={m.id}>
                      {t(m.labelKey)} ({m.id})
                    </option>
                  ))}
                </select>
                <p className={FIELD_HELP + " mb-0"}>{t(activeModelDef.descKey)}</p>
                {!activeModelDef.multilingual && (
                  <p
                    className="mt-2 rounded-tok bg-warnSoft text-warnInk px-3 py-2 text-caption mb-0"
                    role="status"
                    data-testid="voice-en-only-warning"
                  >
                    {t("shell.voiceEnglishOnlyWarning")}
                  </p>
                )}
              </div>

              <div className="pt-2 border-t border-line">
                <div className={FIELD_LABEL}>{t("shell.voiceLanguageLabel")}</div>
                <div
                  className="seg mt-t2"
                  role="group"
                  aria-label={t("shell.voiceLanguageLabel")}
                  data-testid="voice-language-selector"
                >
                  {VOICE_LANGUAGES.map((opt) => (
                    <button
                      key={opt.value}
                      type="button"
                      className={voiceLang === opt.value ? "active" : ""}
                      aria-pressed={voiceLang === opt.value}
                      data-testid={`voice-lang-${opt.value}`}
                      disabled={occupied}
                      onClick={() => void handleLanguageChange(opt.value)}
                    >
                      {t(opt.labelKey)}
                    </button>
                  ))}
                </div>
                <div className={FIELD_HELP}>{t("shell.voiceLanguageHelp")}</div>
              </div>
            </div>

            {downloading && (
              <div className="border-t border-line px-4 py-3">
                <div className="h-t2 rounded-pill bg-line overflow-hidden"><div className="h-full bg-accent transition-all" style={{ width: `${progressPercent}%` }} /></div>
                <div className="mt-t2 text-caption text-muted flex"><span>{t("shell.voiceDownloadOf", { done: formatBytes(progress?.downloaded_bytes || 0), total: formatBytes(progressTotal) })}</span><span className="ml-auto">{progressPercent}%</span></div>
              </div>
            )}
          </div>

          <div className={CARD}>
            <div className="p-4 flex items-center gap-3">
              <Icon name="mic" size={18} className={ready ? "text-ok" : "text-muted"} />
              <div className="min-w-0 flex-1">
                <div className="text-body font-medium">{t("shell.voiceMicTest")}</div>
                <div className="text-caption text-muted mt-t1">
                  {ready ? t("shell.voiceMicReady") : t("shell.voiceMicPrompt")}
                </div>
              </div>
              {ready && <span className="text-caption px-2 py-1 rounded-pill bg-okSoft text-ok border border-okLine">{t("shell.voiceReady")}</span>}
              <button className={BTN_BORDERED} disabled={!status?.supported || !status?.model_verified || phase === "transcribing" || nativeBusy || foreignRecording} onClick={() => void toggleTest()}>
                {ownRecording ? t("shell.voiceStopCheck") : phase === "transcribing" ? t("shell.voiceTranscribing") : ready ? t("shell.voiceTestAgain") : t("shell.voiceTestMic")}
              </button>
            </div>
            {ownRecording && <div className="border-t border-line px-4 py-3 text-caption text-accent" role="status">{t("shell.voiceListening")}</div>}
            {testTranscript && <div className="border-t border-line bg-paper/50 px-4 py-3 text-body">“{testTranscript}”</div>}
          </div>

          {foreignRecording && <div role="status" className="text-caption text-muted">{t("shell.voiceInUse")}</div>}
          {error && <div role="alert" className="rounded-tok border border-danger/30 bg-dangerSoft px-3 py-t3 text-caption text-danger">{error}</div>}
        </div>
      )}
    </section>
  );
}

// -- Personas: installed/enabled/delete management, the dir/Git importer, and the
// entry point to the Persona Gallery (a screen-sized modal — installs finish back
// here, disabled pending consent; a gallery install re-mounts the list in place).
function PersonasSection({ onOpenPersona }: { onOpenPersona?: (id: string) => void }) {
  const { t } = useTranslation();
  const [galleryBump, setGalleryBump] = useState(0);
  const [galleryOpen, setGalleryOpen] = useState(false);

  return (
    <section>
      <PanelHead
        title={t("shell.settingsPersonas")}
        sub={t("shell.personasSub")}
      />
      <PersonasTab key={galleryBump} onOpenPersona={onOpenPersona} />
      <button
        className="mt-6 w-full rounded-tokcard border border-line bg-panel px-4 py-t4 flex items-center gap-3 text-left hover:border-lineStrong"
        data-testid="gallery-link"
        onClick={() => setGalleryOpen(true)}
      >
        <Icon name="sparkle" size={16} className="text-accent shrink-0" />
        <span className="min-w-0 flex-1">
          <span className="block text-body font-medium">{t("shell.browseGallery")}</span>
          <span className="block text-caption text-muted">
            {t("shell.browseGalleryHelp")}
          </span>
        </span>
        <span className="text-caption text-accent shrink-0">{t("shell.openArrow")}</span>
      </button>
      {galleryOpen && (
        <GalleryModal
          onClose={() => setGalleryOpen(false)}
          onInstalled={() => setGalleryBump((b) => b + 1)}
        />
      )}
    </section>
  );
}

// -- Appearance + app behaviour ------------------------------------------------
function AppearanceSection() {
  const [theme, setTheme] = useThemePref();
  const { i18n, t } = useTranslation();
  const [autostart, setAuto] = useState(false);
  const [keepAwake, setKeep] = useState(false);
  const desktop = isTauri();

  useEffect(() => {
    if (isTauri()) {
      getAutostart().then((v) => setAuto(!!v));
      getKeepAwake().then((v) => setKeep(!!v));
    }
  }, []);

  const toggleAuto = async (v: boolean) => setAuto(!!(await setAutostart(v)));
  const toggleKeep = async (v: boolean) => setKeep(!!(await setKeepAwake(v)));
  const runSetupAgain = async () => {
    await setOnboarded(false);
    window.dispatchEvent(new CustomEvent("coworker:open-onboarding"));
  };

  // Settings and Update Center use the same native check, including when it has no update source.
  const [updateStatus, setUpdateStatus] = useState<
    "idle" | "checking" | "available" | "upToDate" | "unsupported" | "unavailable" | "failed" | "installing"
  >("idle");
  const [updateInfo, setUpdateInfo] = useState<UpdateInfo | null>(null);
  const [updateFailure, setUpdateFailure] = useState("");
  const [updateChannel, setUpdateChannel] = useState("stable");
  useEffect(() => {
    if (isTauri()) currentUpdateChannel().then((c) => c && setUpdateChannel(c.channel));
  }, []);

  const checkUpdates = async () => {
    setUpdateStatus("checking");
    setUpdateFailure("");
    const res = await checkForUpdateResult();
    if (res.status === "available") {
      setUpdateInfo(res.info);
      setUpdateStatus("available");
    } else if (res.status === "latest") {
      setUpdateInfo(null);
      setUpdateStatus("upToDate");
    } else if (res.status === "unsupported" || res.status === "unavailable") {
      setUpdateInfo(null);
      setUpdateStatus(res.status);
    } else {
      setUpdateInfo(null);
      setUpdateFailure(res.message);
      setUpdateStatus("failed");
    }
  };
  const installUpdate = async () => {
    setUpdateStatus("installing");
    setUpdateFailure("");
    const result = await applyUpdateResult();
    if (!result.ok) {
      setUpdateFailure(t("updates.updateFailed"));
      setUpdateStatus("available");
    } else {
      setUpdateStatus("idle");
    }
  };

  return (
    <section className="settings-general">
      <PanelHead title={t("shell.settingsGeneral")} sub={t("shell.settingsGeneralSub")} />

      <div className={CARD + " p-4 mb-4"}>
        <div className={FIELD_LABEL}>{t("shell.theme")}</div>
        <div className="seg mt-t3" role="group" aria-label={t("shell.theme")}>
          {(["light", "dark", "auto"] as const).map((p) => (
            <button key={p} className={p === theme ? "active" : ""} aria-pressed={p === theme} onClick={() => setTheme(p)}>
              {t(`shell.theme_${p}`)}
            </button>
          ))}
        </div>
        <div className={FIELD_HELP}>{t("shell.themeHelp")}</div>
      </div>

      <div className={CARD + " p-4 mb-4"} data-testid="settings-reader-view-style">
        <div className={FIELD_LABEL}>{t("shell.readerViewStyle")}</div>
        <div className={FIELD_HELP + " mb-3"}>{t("shell.readerViewStyleHelp")}</div>
        <ReaderViewStyleSettings hideHeading />
      </div>

      <div className={CARD + " p-4 mb-4"}>
        <div className={FIELD_LABEL}>{t("settings.language")}</div>
        <div className="seg mt-t3" role="group" aria-label={t("settings.language")}>
          {(["zh", "en"] as const).map((p) => (
            <button
              key={p}
              className={(i18n.language || "zh").startsWith(p) ? "active" : ""}
              aria-pressed={(i18n.language || "zh").startsWith(p)}
              onClick={() => setLanguage(p as Language)}
            >
              {p === "zh" ? "中文" : "English"}
            </button>
          ))}
        </div>
        <div className={FIELD_HELP}>{t("settings.languageHelp")}</div>
      </div>

      <FilesCard />

      {desktop && (
        <div className={CARD + " p-4"}>
          <div className={FIELD_LABEL + " mb-t3"}>{t("shell.alwaysOn")}</div>
          <label className="flex items-start gap-3 py-2">
            <input type="checkbox" className="mt-t1" checked={autostart} onChange={(e) => toggleAuto(e.target.checked)} />
            <span>
              <span className="block text-body text-ink">{t("shell.openAtLogin")}</span>
              <span className="block text-caption text-muted">{t("shell.openAtLoginHelp")}</span>
            </span>
          </label>
          <label className="flex items-start gap-3 py-2">
            <input type="checkbox" className="mt-t1" checked={keepAwake} onChange={(e) => toggleKeep(e.target.checked)} />
            <span>
              <span className="block text-body text-ink">{t("shell.keepAwake")}</span>
              <span className="block text-caption text-muted">{t("shell.keepAwakeHelp")}</span>
            </span>
          </label>
        </div>
      )}

      {/* One card for the app-lifecycle actions (UX-021): the onboarding replay (§24 —
          every build, the browser dev shell runs the same first-run flow) and, on
          desktop, the manual update check (launch also checks automatically). */}
      <div className={CARD + " p-4 mt-4"}>
        <div className={FIELD_LABEL + " mb-2"}>{t("shell.setup")}</div>
        <div className="flex flex-col gap-t3">
          <div className="flex items-center gap-2">
            <button className={BTN_BORDERED} onClick={runSetupAgain}>
              {t("shell.runSetupAgain")}
            </button>
          </div>
          <div className={FIELD_HELP}>{t("shell.runSetupAgainHelp")}</div>

          {desktop && (
            <div className="border-t border-line pt-t3">
              <div className="flex flex-wrap items-center gap-2">
                <button
                  className={BTN_BORDERED}
                  onClick={checkUpdates}
                  disabled={updateStatus === "checking" || updateStatus === "installing"}
                >
                  {t("updates.checkForUpdates")}
                </button>
                {updateStatus === "checking" && (
                  <span className="text-caption text-muted">{t("common.loading")}</span>
                )}
                {updateStatus === "upToDate" && (
                  <span className="text-caption text-muted">{t("updates.upToDate")}</span>
                )}
                {updateStatus === "failed" && (
                  <span className="text-caption text-danger" data-testid="settings-update-failed">
                    {t("updates.checkFailedHuman")}
                  </span>
                )}
                {updateStatus === "unsupported" && (
                  <span className="text-caption text-muted" data-testid="settings-update-unsupported">
                    {t("updates.centerCheckUnsupported")}
                  </span>
                )}
                {updateStatus === "available" && updateInfo && (
                  <>
                    <span className="text-caption text-muted">
                      {t("updates.version", { version: updateInfo.version })}
                    </span>
                    <button className={BTN_ACCENT} onClick={installUpdate}>
                      {t("updates.downloadAndInstall")}
                    </button>
                  </>
                )}
                {updateStatus === "installing" && (
                  <span className="text-caption text-muted">{t("updates.installing")}</span>
                )}
              </div>
              <div className={FIELD_HELP}>
                {t("updates.channel", { channel: updateChannel })}
              </div>
              {/* The raw reason rides along so the failure is never a dead end
                  (the full explanation lives in the 更新中心 surface). */}
              {updateFailure && (
                <div className="text-caption text-faint break-all mt-t1" role="status">{updateFailure}</div>
              )}
              {updateStatus === "unavailable" && (
                <span className="text-caption text-muted" role="status" data-testid="settings-update-unavailable">
                  {t("updates.channelUnavailable")}
                </span>
              )}
            </div>
          )}
        </div>
      </div>
    </section>
  );
}

function TrustedWorkspacesCard() {
  const { t } = useTranslation();
  const [workspaces, setWorkspaces] = useState<WorkspaceCommandTrust[] | null>(null);
  const feedback = useSettingsFeedback();
  const refresh = () => feedback.read(getTrustedWorkspaces(), setWorkspaces);

  useEffect(() => {
    refresh();
  }, []);

  const revoke = async (path: string) => {
    if (!window.confirm(t("shell.trustedRevokeConfirm", { path }))) return;
    await feedback.save(async () => { requireSaved(await setWorkspaceTrusted(path, false)); await refresh(); });
  };

  return (
    <div className={CARD + " p-4 mb-4"} data-testid="trusted-workspaces-card">
      <div className={FIELD_LABEL}>{t("shell.trustedWs")}</div>
      <div className={FIELD_HELP}>
        {t("shell.trustedWsHelp")}
      </div>
      <SettingsFeedback status={feedback} refresh={refresh} id="trusted-workspaces" />
      {workspaces === null ? (
        !feedback.readFailed && <div className="text-caption text-muted mt-3">{t("common.loading")}</div>
      ) : workspaces.length === 0 ? (
        <div className="text-caption text-muted mt-3">{t("shell.trustedWsEmpty")}</div>
      ) : (
        <div className="mt-3 divide-y divide-line">
          {workspaces.map((workspace) => (
            <div key={workspace.workspace} className="py-t3 flex items-start gap-3">
              <div className="min-w-0 flex-1">
                <div className="text-caption text-ink break-all">{workspace.workspace}</div>
                <div className="text-caption text-muted mt-t1">
                  {workspace.requested_commands.length
                    ? t("shell.trustedAllowanceCount", { count: workspace.requested_commands.length })
                    : t("shell.trustedNoAllowances")}
                  {!workspace.exists ? ` ${t("shell.trustedFolderUnavailable")}` : ""}
                </div>
              </div>
              <button
                className="text-caption text-red-600 px-2 py-1"
                disabled={feedback.saving}
                onClick={() => void revoke(workspace.workspace)}
              >
                {t("shell.revoke")}
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

// -- Sidebar density -------------------------------------------------------------
// -- Token savings (PDF attachments; owner ask, 2026-07-17) ---------------------
// Attachments replay with EVERY turn, so a big PDF quietly multiplies token spend.
// This card is the attachment dial: attach thresholds + the fallback for models
// without native PDF support. (Long-history spend is handled by auto-compaction —
// the CompactionCard below, OPE-27.)
function TokenSavingsCard() {
  const { t } = useTranslation();
  const [pdf, setPdf] = useState<PdfSettings | null>(null);
  const feedback = useSettingsFeedback();
  const refresh = () => feedback.read(getSettings(), (s) =>
        setPdf({
          pdf_fallback: s.pdf_fallback || "text",
          pdf_max_pages: s.pdf_max_pages || 20,
          pdf_max_mb: s.pdf_max_mb || 10,
        }));
  useEffect(() => { void refresh(); }, []);

  const save = async (patch: Partial<PdfSettings>) => {
    await feedback.save(async () => { requireSaved(await setPdfSettings(patch)); setPdf((p) => (p ? { ...p, ...patch } : p)); });
  };

  if (!pdf) return <SettingsLoadingCard title={t("shell.tokenSavings")} status={feedback} refresh={refresh} id="token-savings-card" />;
  return (
    <div className={CARD + " p-4 mb-4"} data-testid="token-savings-card">
      <div className={FIELD_LABEL}>{t("shell.tokenSavings")}</div>
      <SettingsFeedback status={feedback} refresh={refresh} id="token-savings-card" />
      <div className={FIELD_HELP}>
        {t("shell.tokenSavingsHelp")}
      </div>

      <div className="mt-3 text-body text-ink">{t("shell.pdfFallbackTitle")}</div>
      <div className="seg mt-2" role="group" aria-label={t("shell.pdfFallbackTitle")} data-testid="pdf-fallback">
        <button
          className={pdf.pdf_fallback === "text" ? "active" : ""}
          aria-pressed={pdf.pdf_fallback === "text"}
          disabled={feedback.saving}
          onClick={() => save({ pdf_fallback: "text" })}
        >
          {t("shell.pdfExtract")}
        </button>
        <button
          className={pdf.pdf_fallback === "images" ? "active" : ""}
          aria-pressed={pdf.pdf_fallback === "images"}
          disabled={feedback.saving}
          onClick={() => save({ pdf_fallback: "images" })}
        >
          {t("shell.pdfImages")}
        </button>
      </div>
      <div className={FIELD_HELP}>
        {t("shell.pdfFallbackHelp")}
      </div>

      <div className="mt-3 flex items-center gap-5 flex-wrap">
        <label className="flex items-center gap-t3">
          <span className="text-body text-ink">{t("shell.pdfMaxPages")}</span>
          <input
            type="number"
            min={1}
            max={100}
            value={pdf.pdf_max_pages}
            data-testid="pdf-max-pages"
            disabled={feedback.saving}
            className="w-16 px-2 py-t2 rounded-tok border border-line bg-paper text-body text-ink outline-none focus:border-accent"
            onChange={(e) => save({ pdf_max_pages: Math.max(1, Math.min(Number(e.target.value) || 20, 100)) })}
          />
        </label>
        <label className="flex items-center gap-t3">
          <span className="text-body text-ink">{t("shell.pdfMaxSize")}</span>
          <input
            type="number"
            min={1}
            max={10}
            value={pdf.pdf_max_mb}
            data-testid="pdf-max-mb"
            disabled={feedback.saving}
            className="w-16 px-2 py-t2 rounded-tok border border-line bg-paper text-body text-ink outline-none focus:border-accent"
            onChange={(e) => save({ pdf_max_mb: Math.max(1, Math.min(Number(e.target.value) || 10, 10)) })}
          />
          <span className="text-caption text-muted">MB</span>
        </label>
      </div>
      <div className={FIELD_HELP}>
        {t("shell.pdfLimitsHelp")}
      </div>
    </div>
  );
}

// -- Context compaction (OPE-27) ------------------------------------------------
// Long sessions are summarized automatically when they approach the model's context
// limit, so work continues instead of hitting a raw provider error. Two spec'd
// overrides (trigger % + token cap) and the summarizer-model pin — nothing more.
function CompactionCard() {
  const { t } = useTranslation();
  const [cfg, setCfg] = useState<CompactionSettings | null>(null);
  const [models, setModels] = useState<string[]>([]);
  const [labels, setLabels] = useState<Record<string, string>>({});
  const feedback = useSettingsFeedback();
  const refresh = () => feedback.read(getSettings(), (s) => {
        setCfg({
          compaction_threshold_pct: s.compaction_threshold_pct ?? 0.8,
          compaction_cap_tokens: s.compaction_cap_tokens ?? 250_000,
          compaction_model: s.compaction_model ?? "",
        });
        setModels(s.models || []);
        setLabels(s.model_labels || {});
      });
  useEffect(() => { void refresh(); }, []);

  const save = async (patch: Partial<CompactionSettings>) => {
    await feedback.save(async () => { requireSaved(await setCompactionSettings(patch)); setCfg((p) => (p ? { ...p, ...patch } : p)); });
  };

  if (!cfg) return <SettingsLoadingCard title={t("shell.compaction")} status={feedback} refresh={refresh} id="compaction-card" />;
  const modelLabel = (id: string) => labels[id]?.split(" · ")[0] || id;
  return (
    <div className={CARD + " p-4 mb-4"} data-testid="compaction-card">
      <div className={FIELD_LABEL}>{t("shell.compaction")}</div>
      <SettingsFeedback status={feedback} refresh={refresh} id="compaction-card" />
      <div className={FIELD_HELP}>
        {t("shell.compactionHelp")}
      </div>

      <div className="mt-3 flex items-center gap-5 flex-wrap">
        <label className="flex items-center gap-t3">
          <span className="text-body text-ink">{t("shell.compactAt")}</span>
          <input
            type="number"
            min={10}
            max={95}
            value={Math.round(cfg.compaction_threshold_pct * 100)}
            data-testid="compaction-threshold"
            disabled={feedback.saving}
            className="w-16 px-2 py-t2 rounded-tok border border-line bg-paper text-body text-ink outline-none focus:border-accent"
            onChange={(e) =>
              save({
                compaction_threshold_pct:
                  Math.max(10, Math.min(Number(e.target.value) || 80, 95)) / 100,
              })
            }
          />
          <span className="text-caption text-muted">{t("shell.compactPctSuffix")}</span>
        </label>
        <label className="flex items-center gap-t3">
          <span className="text-body text-ink">{t("shell.compactOrAt")}</span>
          <input
            type="number"
            min={10_000}
            max={2_000_000}
            step={10_000}
            value={cfg.compaction_cap_tokens}
            data-testid="compaction-cap"
            disabled={feedback.saving}
            className="w-28 px-2 py-t2 rounded-tok border border-line bg-paper text-body text-ink outline-none focus:border-accent"
            onChange={(e) =>
              save({
                compaction_cap_tokens: Math.max(
                  10_000,
                  Math.min(Number(e.target.value) || 250_000, 2_000_000),
                ),
              })
            }
          />
          <span className="text-caption text-muted">{t("shell.compactTokensSuffix")}</span>
        </label>
      </div>
      <div className={FIELD_HELP}>
        {t("shell.compactCapHelp")}
      </div>

      <label className="mt-3 flex items-center gap-t3">
        <span className="text-body text-ink">{t("shell.summarizerModel")}</span>
        <select
          value={cfg.compaction_model}
          data-testid="compaction-model"
          disabled={feedback.saving}
          className="px-2 py-t2 rounded-tok border border-line bg-paper text-body text-ink outline-none focus:border-accent"
          onChange={(e) => save({ compaction_model: e.target.value })}
        >
          <option value="">{t("shell.summarizerDefault")}</option>
          {models.map((m) => (
            <option key={m} value={m}>
              {modelLabel(m)}
            </option>
          ))}
        </select>
      </label>
      <div className={FIELD_HELP}>
        {t("shell.summarizerHelp")}
      </div>
    </div>
  );
}

// -- Composer: context-window bar (owner ask 2026-07-30) ------------------------
// The chip's bar is context-window occupancy; the session total (unbounded) lives in
// the popover. Some people would rather not watch a meter at all, hence the toggle.
function ContextBarCard() {
  const { t } = useTranslation();
  const [shown, setShown] = useState<boolean | null>(null);
  const feedback = useSettingsFeedback();
  const refresh = () => feedback.read(getSettings(), s => setShown(s.context_bar === true));
  useEffect(() => { void refresh(); }, []);

  const save = async (next: boolean) => {
    await feedback.save(async () => { requireSaved(await setContextBar(next)); setShown(next); });
  };

  if (shown === null) return <SettingsLoadingCard title={t("shell.composer")} status={feedback} refresh={refresh} id="context-bar-card" />;
  return (
    <div className={CARD + " p-4 mb-4"} data-testid="context-bar-card">
      <div className={FIELD_LABEL}>{t("shell.composer")}</div>
      <SettingsFeedback status={feedback} refresh={refresh} id="context-bar-card" />
      <label className="flex items-start gap-3 py-2">
        <input
          type="checkbox"
          className="mt-t1"
          data-testid="context-bar-toggle"
          disabled={feedback.saving}
          checked={shown}
          onChange={(e) => save(e.target.checked)}
        />
        <span>
          <span className="block text-body text-ink">{t("shell.contextBar")}</span>
          <span className="block text-caption text-muted">
            {t("shell.contextBarHelp")}
          </span>
        </span>
      </label>
    </div>
  );
}

function SidebarCard() {
  const { t } = useTranslation();
  const [peek, setPeek] = useState<number | null>(null);
  const feedback = useSettingsFeedback();
  const refresh = () => feedback.read(getSettings(), s => setPeek(s.sessions_peek || 5));
  useEffect(() => { void refresh(); }, []);

  const save = async (n: number) => {
    const clamped = Math.max(1, Math.min(n || 5, 50));
    await feedback.save(async () => { requireSaved(await setSessionsPeek(clamped)); setPeek(clamped); });
  };

  if (peek === null) return <SettingsLoadingCard title={t("shell.sidebar")} status={feedback} refresh={refresh} id="sidebar-settings-card" />;
  return (
    <div className={CARD + " p-4 mb-4"}>
      <div className={FIELD_LABEL}>{t("shell.sidebar")}</div>
      <SettingsFeedback status={feedback} refresh={refresh} id="sidebar-settings-card" />
      <label className="flex items-center gap-3 mt-t3">
        <span className="text-body text-ink">{t("shell.convPerCoworker")}</span>
        <input
          type="number"
          min={1}
          max={50}
          value={peek}
          disabled={feedback.saving}
          data-testid="sessions-peek"
          className="w-16 px-2 py-t2 rounded-tok border border-line bg-paper text-body text-ink outline-none focus:border-accent"
          onChange={(e) => save(Number(e.target.value))}
        />
      </label>
      <div className={FIELD_HELP}>
        {t("shell.convPerCoworkerHelp")}
      </div>
    </div>
  );
}

// -- Files (scratch location) — one card inside General (UX-021: a single option
// doesn't earn its own tab) -----------------------------------------------------
function FilesCard() {
  const { t } = useTranslation();
  const [settings, setSettings] = useState<ModelSettings | null>(null);
  const [scratchDraft, setScratchDraft] = useState("");
  const [scratchMsg, setScratchMsg] = useState<string | null>(null);
  const desktop = isTauri();
  const feedback = useSettingsFeedback();
  const refresh = () => feedback.read(getSettings(), (s) => {
        setSettings(s);
        if (settings === null) setScratchDraft(s.scratch_base || "");
      });
  useEffect(() => {
    refresh();
  }, []);

  const saveScratch = async () => {
    setScratchMsg(null);
    await feedback.save(async () => {
      requireSaved(await setScratchBase(scratchDraft.trim()));
      setScratchMsg(t("shell.filesSaved"));
      await refresh();
    });
  };
  const browseScratch = async () => {
    const picked = await pickFolder();
    if (picked) { setScratchDraft(picked); setScratchMsg(null); feedback.discardSaveError(); }
  };

  if (!settings) return <SettingsLoadingCard title={t("shell.files")} status={feedback} refresh={refresh} id="files-card" />;

  return (
    <div className={CARD + " p-4 mb-4"} data-testid="files-card">
      <div className={FIELD_LABEL}>{t("shell.files")}</div>
      <SettingsFeedback status={feedback} refresh={refresh} id="files-card" />
        <div className="flex items-center gap-2 mt-t3">
          <input
            className={INPUT}
            type="text"
            placeholder="~/kdna-work"
            value={scratchDraft}
            disabled={feedback.saving}
            spellCheck={false}
            autoComplete="off"
            onChange={(e) => { setScratchDraft(e.target.value); setScratchMsg(null); feedback.discardSaveError(); }}
            onKeyDown={(e) => e.key === "Enter" && saveScratch()}
          />
          {desktop && (
            <button className={BTN_BORDERED} disabled={feedback.saving} onClick={browseScratch} title={t("shell.browse")}>
              {t("shell.browse")}
            </button>
          )}
          <button className={BTN_ACCENT} onClick={saveScratch} disabled={feedback.saving || !scratchDraft.trim()}>
            {t("shell.save")}
          </button>
        </div>
      <div className={FIELD_HELP}>
        {t("shell.filesHelp")}
      </div>
      {scratchMsg && <div className="text-caption text-muted mt-t3">{scratchMsg}</div>}
    </div>
  );
}

// Browser Run (BYO Kitesurf fallback for web_fetch, §7c-15). The user's own
// Cloudflare token + account ID enable a fallback when the direct HTTP fetch
// fails; the card shows status, saves, and offers a rollback (remove token).
function BrowserRunCard() {
  const { t } = useTranslation();
  const [status, setStatus] = useState<BrowserRunStatus | null>(null);
  const [token, setToken] = useState("");
  const [account, setAccount] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const feedback = useSettingsFeedback();
  const refresh = () => feedback.read(getBrowserRun(), setStatus);
  useEffect(() => {
    refresh();
  }, []);

  const save = async () => {
    setMsg(null);
    await feedback.save(async () => {
      requireSaved(await setBrowserRun({
        api_key: token.trim() || undefined,
        account_id: account.trim() || undefined,
        enabled: true,
      }));
      setMsg(t("shell.browserRunSaved"));
      setToken("");
      setAccount("");
      await refresh();
    });
  };

  const clear = async () => {
    if (!window.confirm(t("shell.browserRunClearConfirm"))) return;
    setMsg(null);
    await feedback.save(async () => {
      requireSaved(await clearBrowserRun());
      setToken(""); setAccount("");
      await refresh();
    });
  };

  if (!status) return <SettingsLoadingCard title={t("shell.browserRun")} status={feedback} refresh={refresh} id="browser-run-card" />;
  const configured = !!status?.has_key;
  return (
    <div className={CARD + " p-4 mb-4"} data-testid="browser-run-card">
      <div className={FIELD_LABEL}>{t("shell.browserRun")}</div>
      <SettingsFeedback status={feedback} refresh={refresh} id="browser-run-card" />
      <div className={FIELD_HELP}>{t("shell.browserRunHelp")}</div>
      <div className="text-caption mt-t3 text-ink">
        {configured ? t("shell.browserRunStatusOn") : t("shell.browserRunStatusOff")}
      </div>

      <div className="mt-3 flex flex-col gap-t3">
        <input
          className={INPUT}
          type="password"
          placeholder={t("shell.browserRunToken")}
          value={token}
          disabled={feedback.saving}
          spellCheck={false}
          autoComplete="off"
          onChange={(e) => { setToken(e.target.value); setMsg(null); feedback.discardSaveError(); }}
        />
        <input
          className={INPUT}
          type="text"
          placeholder={t("shell.browserRunAccount")}
          value={account}
          disabled={feedback.saving}
          spellCheck={false}
          autoComplete="off"
          onChange={(e) => { setAccount(e.target.value); setMsg(null); feedback.discardSaveError(); }}
        />
      </div>
      <div className={FIELD_HELP}>{t("shell.browserRunTokenHelp")}</div>

      <div className="flex items-center gap-3 mt-t3">
        <button
          className={BTN_ACCENT}
          onClick={save}
          disabled={feedback.saving || (!token.trim() && !account.trim())}
        >
          {t("shell.browserRunSave")}
        </button>
        {configured && (
          <button className={BTN_BORDERED} disabled={feedback.saving} onClick={clear}>
            {t("shell.browserRunClear")}
          </button>
        )}
      </div>
      {msg && <div className="text-caption text-muted mt-t3">{msg}</div>}
    </div>
  );
}
