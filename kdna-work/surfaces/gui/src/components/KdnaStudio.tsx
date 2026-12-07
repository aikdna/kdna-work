import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import type { LibraryAssetEntry } from "../api";
import {
  addStudioJudgment,
  addStudioMaterial,
  authorizeStudioResearch,
  deleteStudioMaterial,
  getStudioSession,
  ingestStudioFeedbackMaterials,
  ingestStudioGitMaterials,
  patchStudioJudgment,
  patchStudioSession,
  previewStudioKdna,
  publishStudioSession,
  restoreStudioMessageRaw,
  sendStudioTurn,
  studioAudioUrl,
  subscribeStudioEvents,
  uploadStudioAudio,
  uploadStudioMaterialFiles,
  type PublishStudioRequest,
} from "../api/creationStudio";
import {
  cancelDictation,
  getDictationLevel,
  getDictationStatus,
  isTauri,
  startDictation,
  stopStudioDictation,
} from "../tauri";
import type { ReaderSource } from "../kdna-reader-core";
import { Icon } from "./Icon";
import { KdnaReaderHost } from "./KdnaEmbeddedReader";
import { KdnaRealSavePanel } from "./KdnaRealSavePanel";
import { HybridGraphPanel, StageABlueprintPane, StageBTriageHeader } from "./KdnaStudioStagePanels";
import { EvidenceInspectorPane, HealthMeterAndSandboxPane } from "./KdnaStudioWorkbenchPanels";
import { PageAction, PageActions } from "./PageShell";
import {
  computeAdoptionStats,
  decodeBase64Bytes,
  defaultAdoptionForMode,
  parseLinesList,
  parsePublicHttpsUrls,
} from "./KdnaStudioModel";
import type {
  JudgmentAdoption,
  MaterialOwnership,
  StudioDiffSummary,
  StudioDraftSession,
  StudioEvidenceTarget,
  StudioHealthMetrics,
  StudioJudgment,
  StudioMessage,
  StudioPreviewDiagnostic,
  StudioPublishResult,
  StudioStageATopic,
  StudioToolEvent,
  StudioVoiceTurnInput,
} from "./KdnaStudioTypes";

type LeftTab = "chat" | "evidence";
type RightTab = "stage_a" | "draft" | "preview" | "sandbox";
type ThirdPaneTab = "health" | "preview";
type SideOverlay = "none" | "materials" | "save";
type JudgmentFilter = "all" | "adopted" | "pending" | "set_aside";
type MaterialInputTab = "paste" | "local_paths" | "git" | "obsidian" | "feishu" | "web";

type JudgmentEditorState = {
  id: string;
  isNew: boolean;
  focus: string;
  statement: string;
  method: string;
  reasonsText: string;
  appliesWhen: string;
  boundaries: string;
  exceptionsText: string;
  misuseText: string;
};

type LivePreviewState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "error"; message: string; diagnostics: StudioPreviewDiagnostic[] }
  | {
      status: "ready";
      bytes: Uint8Array;
      filename: string;
      sha256?: string;
      byteSize: number;
      diagnostics: StudioPreviewDiagnostic[];
      diffSummary: StudioDiffSummary | null;
      healthMetrics: StudioHealthMetrics | null;
      nonce: number;
    };

function toEditorState(judgment?: StudioJudgment): JudgmentEditorState {
  if (!judgment) {
    return {
      id: `manual-${Date.now()}`,
      isNew: true,
      focus: "",
      statement: "",
      method: "",
      reasonsText: "",
      appliesWhen: "",
      boundaries: "",
      exceptionsText: "",
      misuseText: "",
    };
  }
  return {
    id: judgment.id,
    isNew: false,
    focus: judgment.focus,
    statement: judgment.statement,
    method: judgment.method || "",
    reasonsText: judgment.reasons.join("\n"),
    appliesWhen: judgment.applies_when,
    boundaries: judgment.boundaries,
    exceptionsText: judgment.exceptions.join("\n"),
    misuseText: judgment.misuse.join("\n"),
  };
}

function originLabelKey(origin: string | undefined): string {
  switch (origin) {
    case "user":
    case "manual":
    case "user_authored":
    case "user_edited":
      return "kdnaStudio.originUser";
    case "material":
    case "material_extracted":
    case "works":
      return "kdnaStudio.originMaterial";
    case "source_asset":
    case "existing_asset":
      return "kdnaStudio.originSource";
    default:
      return "kdnaStudio.originAi";
  }
}

export interface KdnaStudioProps {
  active: boolean;
  session: StudioDraftSession;
  onSessionChange: (next: StudioDraftSession) => void;
  onPublished?: (result: StudioPublishResult) => void;
  onReadReal: (entry: LibraryAssetEntry) => void;
  previewReadSourceOverride?: ReaderSource<unknown>;
}

type PendingTurnPayload = {
  text?: string;
  voice?: StudioVoiceTurnInput;
  focusedJudgmentId?: string;
  isAutoOpening?: boolean;
  retryLastUserTurn?: boolean;
};

function formatAudioDuration(ms?: number): string {
  if (!ms || !Number.isFinite(ms) || ms <= 0) return "0:00";
  const totalSec = Math.max(1, Math.round(ms / 1000));
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  return `${mins}:${secs.toString().padStart(2, "0")}`;
}

function StudioVoiceBubble({
  msg,
  draftId,
  onRestored,
}: {
  msg: StudioMessage;
  draftId: string;
  onRestored: (session: StudioDraftSession) => void;
}) {
  const { t } = useTranslation();
  const [playing, setPlaying] = useState(false);
  const [showRaw, setShowRaw] = useState(false);
  const [restoring, setRestoring] = useState(false);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const resolvedAudioSrc = useMemo(() => studioAudioUrl(msg.audio_url), [msg.audio_url]);
  const hasPolishedDiff = Boolean(msg.raw_text && msg.raw_text.trim() !== msg.text.trim());
  const canToggleRestore = Boolean(msg.raw_text && (hasPolishedDiff || msg.restored_raw || msg.polished_text));

  const togglePlay = () => {
    const el = audioRef.current;
    if (!el || !resolvedAudioSrc) return;
    if (playing) {
      el.pause();
      setPlaying(false);
    } else {
      void el.play().then(
        () => setPlaying(true),
        () => setPlaying(false),
      );
    }
  };

  const handleRestoreToggle = async () => {
    if (restoring || !msg.raw_text) return;
    setRestoring(true);
    try {
      const nextRestore = !msg.restored_raw;
      const res = await restoreStudioMessageRaw(draftId, msg.id, nextRestore);
      if (res.ok && res.session) onRestored(res.session);
    } finally {
      setRestoring(false);
    }
  };

  return (
    <div className="kdna-voice-bubble" data-testid="kdna-voice-bubble">
      {resolvedAudioSrc && (
        <div className="kdna-voice-bar">
          <button
            type="button"
            className="kdna-voice-play-btn"
            onClick={togglePlay}
            aria-label={t(playing ? "kdnaStudio.voicePause" : "kdnaStudio.voicePlay")}
            data-testid="kdna-voice-play-btn"
          >
            <Icon name={playing ? "pause" : "play"} size={13} />
          </button>
          <span className="kdna-voice-wave" aria-hidden="true" />
          <span className="kdna-voice-duration" data-testid="kdna-voice-duration">
            {formatAudioDuration(msg.audio_duration_ms)}
          </span>
          <audio
            ref={audioRef}
            src={resolvedAudioSrc}
            preload="metadata"
            onEnded={() => setPlaying(false)}
            onPause={() => setPlaying(false)}
          />
        </div>
      )}
      <details className="kdna-voice-transcript" open>
        <summary className="kdna-voice-transcript-summary">
          <span>{t("kdnaStudio.voiceTranscriptToggle")}</span>
          {msg.polish_guard?.applied && !msg.restored_raw && (
            <span className="kdna-voice-polish-badge" data-testid="kdna-voice-polished-badge">
              {t("kdnaStudio.voiceAutoPolished")}
            </span>
          )}
        </summary>
        <p className="kdna-studio-msg-body" data-testid="kdna-voice-transcript-text">
          {msg.text}
        </p>
        {canToggleRestore && (
          <div className="kdna-voice-raw-controls">
            <button
              type="button"
              className="kdna-studio-text-button"
              onClick={() => setShowRaw((prev) => !prev)}
              data-testid="kdna-voice-view-raw-btn"
            >
              {t(showRaw ? "kdnaStudio.voiceHideRaw" : "kdnaStudio.voiceViewRaw")}
            </button>
            <button
              type="button"
              className="kdna-studio-text-button"
              disabled={restoring}
              onClick={() => void handleRestoreToggle()}
              data-testid="kdna-voice-restore-raw-btn"
            >
              {t(msg.restored_raw ? "kdnaStudio.voiceUsePolished" : "kdnaStudio.voiceRestoreRaw")}
            </button>
          </div>
        )}
        {showRaw && msg.raw_text && (
          <div className="kdna-voice-raw-box" data-testid="kdna-voice-raw-text">
            <small>{t("kdnaStudio.voiceRawLabel")}</small>
            <p>{msg.raw_text}</p>
          </div>
        )}
      </details>
    </div>
  );
}

export function KdnaStudio({
  active,
  session,
  onSessionChange,
  onPublished,
  onReadReal,
  previewReadSourceOverride,
}: KdnaStudioProps) {
  const { t, i18n } = useTranslation();

  // Pane / tab / overlay state (2-pane default on narrow/standard + 3-pane Desktop Workbench)
  const [mobilePane, setMobilePane] = useState<"conversation" | "draft" | "preview">("conversation");
  const [threePane, setThreePane] = useState<boolean>(
    () => typeof window !== "undefined" && window.innerWidth >= 1360,
  );
  const [leftTab, setLeftTab] = useState<LeftTab>("chat");
  const [rightTab, setRightTab] = useState<RightTab>("draft");
  const [thirdPaneTab, setThirdPaneTab] = useState<ThirdPaneTab>("health");
  const [evidenceTarget, setEvidenceTarget] = useState<StudioEvidenceTarget | null>(null);
  const [overlay, setOverlay] = useState<SideOverlay>("none");
  const [savePanelStarted, setSavePanelStarted] = useState(false);

  // Co-authoring conversation state
  const [composerText, setComposerText] = useState("");
  const [focusedJudgmentId, setFocusedJudgmentId] = useState<string>("");
  const [sendingTurn, setSendingTurn] = useState(false);
  const [turnError, setTurnError] = useState<{ code?: string; message: string } | null>(null);
  const [lastFailedTurn, setLastFailedTurn] = useState<PendingTurnPayload | null>(null);
  const [streamingText, setStreamingText] = useState("");
  const [liveToolEvents, setLiveToolEvents] = useState<StudioToolEvent[]>([]);

  // First-class offline STT voice interview state (kdna-work/stt via Tauri)
  const [voicePhase, setVoicePhase] = useState<"idle" | "starting" | "recording" | "transcribing">("idle");
  const [voiceSeconds, setVoiceSeconds] = useState(0);
  const [voiceLevel, setVoiceLevel] = useState(0);
  const [voiceNotice, setVoiceNotice] = useState<string | null>(null);
  const studioVoiceOwner = `studio:${session.draft_id}`;

  // Research Authorization Gate state
  const [researchScope, setResearchScope] = useState(
    session.research_plan?.scope_summary || session.summary || "",
  );
  const [researchUrlsText, setResearchUrlsText] = useState(
    (session.research_plan?.urls || []).join("\n"),
  );
  const [researchQueriesText, setResearchQueriesText] = useState(
    (session.research_plan?.queries || []).join(", "),
  );
  const [researchAuthBusy, setResearchAuthBusy] = useState(false);
  const [researchAuthError, setResearchAuthError] = useState("");

  // Draft metadata & judgment review state
  const [draftTitle, setDraftTitle] = useState(session.title);
  const [draftSummary, setDraftSummary] = useState(session.summary);
  const [draftDomain, setDraftDomain] = useState(session.domain);
  const [judgmentFilter, setJudgmentFilter] = useState<JudgmentFilter>("all");
  const [editor, setEditor] = useState<JudgmentEditorState | null>(null);
  const [savingJudgment, setSavingJudgment] = useState(false);
  const [updatingJudgmentId, setUpdatingJudgmentId] = useState<string | null>(null);

  // Materials ingest state
  const [materialTab, setMaterialTab] = useState<MaterialInputTab>("paste");
  const [materialOwnership, setMaterialOwnership] = useState<MaterialOwnership>(
    session.epistemic_mode === "research" ? "research" : "works",
  );
  const [materialTitle, setMaterialTitle] = useState("");
  const [materialPayload, setMaterialPayload] = useState("");
  const [materialBusy, setMaterialBusy] = useState(false);
  const [materialNotice, setMaterialNotice] = useState<{ tone: "ok" | "error"; text: string } | null>(
    null,
  );
  const [dragOver, setDragOver] = useState(false);

  // Live 3D & Reader Preview state
  const [previewState, setPreviewState] = useState<LivePreviewState>({ status: "idle" });
  const [cachedDiff, setCachedDiff] = useState<{ session: StudioDraftSession; summary: StudioDiffSummary } | null>(null);
  const cachedDiffSummary = cachedDiff?.session === session ? cachedDiff.summary : null;

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const composerInputRef = useRef<HTMLTextAreaElement | null>(null);
  const dialogueScrollRef = useRef<HTMLDivElement | null>(null);
  const sessionRef = useRef(session);
  sessionRef.current = session;
  const previewSeqRef = useRef(0);
  const sseActiveRef = useRef(false);
  const autoStartedDraftsRef = useRef<Set<string>>(new Set());

  // Sync editable metadata when switching drafts or receiving backend updates
  useEffect(() => {
    setDraftTitle(session.title);
    setDraftSummary(session.summary);
    setDraftDomain(session.domain);
    setMaterialOwnership(session.epistemic_mode === "research" ? "research" : "works");
    if (session.research_plan) {
      setResearchScope(session.research_plan.scope_summary || "");
      setResearchUrlsText((session.research_plan.urls || []).join("\n"));
      setResearchQueriesText((session.research_plan.queries || []).join(", "));
    }
  }, [session.draft_id, session.title, session.summary, session.domain, session.epistemic_mode, session.research_plan]);

  // Offline voice recording timer + loudness meter while recording
  useEffect(() => {
    if (voicePhase !== "recording") {
      setVoiceSeconds(0);
      setVoiceLevel(0);
      return;
    }
    const secTimer = window.setInterval(() => setVoiceSeconds((s) => s + 1), 1000);
    const lvlTimer = window.setInterval(() => {
      void getDictationLevel().then((lvl) => {
        if (typeof lvl === "number" && Number.isFinite(lvl)) setVoiceLevel(lvl);
      });
    }, 120);
    return () => {
      window.clearInterval(secTimer);
      window.clearInterval(lvlTimer);
    };
  }, [voicePhase]);

  // Cancel active mic capture cleanly if Studio unmounts while recording
  useEffect(() => {
    return () => {
      if (isTauri()) {
        void cancelDictation(studioVoiceOwner).catch(() => {});
      }
    };
  }, [studioVoiceOwner]);

  // Subscribe to real-time `/ws/events` streaming for this draft (deduped when SSE is active)
  useEffect(() => {
    if (!active || !session.draft_id) return;
    return subscribeStudioEvents(session.draft_id, {
      onTokenDelta: ({ delta }) => {
        if (sseActiveRef.current) return;
        setStreamingText((prev) => prev + delta);
      },
      onToolStatus: ({ event }) => {
        if (sseActiveRef.current) return;
        setLiveToolEvents((prev) => {
          const idx = prev.findIndex((item) => item.tool === event.tool && item.label === event.label);
          if (idx >= 0) {
            const copy = [...prev];
            copy[idx] = event;
            return copy;
          }
          return [...prev.slice(-7), event];
        });
      },
      onCandidateProposed: ({ judgment }) => {
        if (sseActiveRef.current) return;
        const cur = sessionRef.current;
        const exists = cur.judgments.some((j) => j.id === judgment.id);
        const nextJudgments = exists
          ? cur.judgments.map((j) => (j.id === judgment.id ? judgment : j))
          : [...cur.judgments, judgment];
        onSessionChange({ ...cur, judgments: nextJudgments });
      },
      onDraftUpdated: () => {
        if (sseActiveRef.current) return;
        void getStudioSession(session.draft_id).then((res) => {
          if (res.ok && res.session) onSessionChange(res.session);
        });
      },
    });
  }, [active, session.draft_id, onSessionChange]);

  // Scroll conversation to bottom on new messages or streaming deltas
  useEffect(() => {
    const el = dialogueScrollRef.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight;
  }, [session.messages.length, streamingText]);

  const stats = useMemo(() => computeAdoptionStats(session.judgments), [session.judgments]);
  const focusedJudgment = useMemo(
    () => session.judgments.find((j) => j.id === focusedJudgmentId) || null,
    [session.judgments, focusedJudgmentId],
  );

  const filteredJudgments = useMemo(() => {
    return session.judgments.filter((j) => {
      if (judgmentFilter === "adopted") return j.adoption === "personal" || j.adoption === "research";
      if (judgmentFilter === "pending") return j.adoption === "pending";
      if (judgmentFilter === "set_aside") return j.adoption === "set_aside";
      return true;
    });
  }, [session.judgments, judgmentFilter]);

  const isRevisionSession = session.source_asset?.mode === "revise";
  const needsResearchAuthorization =
    session.starting_path === "research" && !session.research_authorized;

  const loadLivePreview = useCallback(async () => {
    const seq = ++previewSeqRef.current;
    const source = sessionRef.current;
    const activeCount = source.judgments.filter((j) => j.adoption !== "set_aside").length;
    if (activeCount === 0) {
      setPreviewState({ status: "idle" });
      return;
    }
    setPreviewState({ status: "loading" });
    const res = await previewStudioKdna(source.draft_id);
    if (seq !== previewSeqRef.current || source !== sessionRef.current) return;
    if (!res.ok || !res.bytes_b64) {
      setPreviewState({
        status: "error",
        message: res.error || t("kdnaStudio.previewError"),
        diagnostics: res.diagnostics || [],
      });
      return;
    }
    const bytes = decodeBase64Bytes(res.bytes_b64);
    setCachedDiff(res.diff_summary ? { session: source, summary: res.diff_summary } : null);
    setPreviewState({
      status: "ready",
      bytes,
      filename: res.filename || `${sessionRef.current.draft_id}.kdna`,
      sha256: res.sha256,
      byteSize: res.byte_size || bytes.byteLength,
      diagnostics: res.diagnostics || [],
      diffSummary: res.diff_summary ?? null,
      healthMetrics: res.health_metrics ?? null,
      nonce: seq,
    });
  }, [t]);

  const previewVisible =
    overlay === "none" && (threePane ? thirdPaneTab === "preview" : rightTab === "preview");

  useEffect(() => {
    if (previewVisible) {
      void loadLivePreview();
    }
  }, [previewVisible, session.updated_at, loadLivePreview]);

  const handleJumpToEvidence = (target: StudioEvidenceTarget) => {
    setEvidenceTarget(target);
    setLeftTab("evidence");
    setMobilePane("conversation");
  };

  const openOverlay = (next: SideOverlay) => {
    setOverlay(next);
    if (next === "save") setSavePanelStarted(true);
    if (next === "save" && isRevisionSession && !cachedDiffSummary) {
      void loadLivePreview();
    }
    if (next !== "none") setMobilePane("draft");
  };

  const closeOverlay = () => {
    if (overlay === "save") setSavePanelStarted(false);
    setOverlay("none");
  };

  const persistMetadata = async () => {
    const trimmedTitle = draftTitle.trim();
    const trimmedSummary = draftSummary.trim();
    const trimmedDomain = draftDomain.trim();
    if (
      trimmedTitle === session.title &&
      trimmedSummary === session.summary &&
      trimmedDomain === session.domain
    ) {
      return;
    }
    const res = await patchStudioSession(session.draft_id, {
      title: trimmedTitle || session.title,
      summary: trimmedSummary,
      domain: trimmedDomain,
    });
    if (res.ok && res.session) onSessionChange(res.session);
  };

  const handleOwnershipSwitch = async (nextOwnership: MaterialOwnership) => {
    setMaterialOwnership(nextOwnership);
    if (session.starting_path === "materials" || session.starting_path === "data_interview") {
      const nextMode = nextOwnership === "research" ? "research" : "works";
      if (nextMode !== session.epistemic_mode) {
        const res = await patchStudioSession(session.draft_id, { epistemic_mode: nextMode });
        if (res.ok && res.session) onSessionChange(res.session);
      }
    }
  };

  const handleAuthorizeResearch = async (event: FormEvent) => {
    event.preventDefault();
    if (researchAuthBusy) return;
    const scope = researchScope.trim() || session.title || t("kdnaStudio.starts.research.title");
    const { valid: urls, invalid } = parsePublicHttpsUrls(researchUrlsText);
    if (invalid.length > 0) {
      setResearchAuthError(t("kdnaStudio.researchUrlsInvalid", { urls: invalid.join(", ") }));
      return;
    }
    const queries = parseLinesList(researchQueriesText);
    setResearchAuthBusy(true);
    setResearchAuthError("");
    try {
      const res = await authorizeStudioResearch(session.draft_id, {
        approved: true,
        scope_summary: scope,
        urls,
        queries,
      });
      if (!res.ok) {
        setResearchAuthError(res.error || t("kdnaStudio.composerTurnFailed"));
        return;
      }
      if (res.session) onSessionChange(res.session);
    } finally {
      setResearchAuthBusy(false);
    }
  };

  const handleSendMessage = useCallback(
    async (override?: PendingTurnPayload) => {
      const isAutoOpening = Boolean(override?.isAutoOpening);
      const isIdempotentRetry = Boolean(override?.retryLastUserTurn);
      const voice = isIdempotentRetry ? undefined : override?.voice;
      const text = isIdempotentRetry ? "" : (override?.text ?? (isAutoOpening ? "" : composerText)).trim();
      const targetFocusId = override?.focusedJudgmentId ?? focusedJudgmentId;
      if (!isAutoOpening && !isIdempotentRetry && !text && !voice) return;
      if (sendingTurn) return;

      const attemptPayload: PendingTurnPayload = isIdempotentRetry
        ? {
            focusedJudgmentId: targetFocusId || undefined,
            retryLastUserTurn: true,
          }
        : {
            text: text || undefined,
            voice,
            focusedJudgmentId: targetFocusId || undefined,
            isAutoOpening,
          };

      const prevMessageCount = sessionRef.current.messages.length;
      setSendingTurn(true);
      setTurnError(null);
      setLastFailedTurn(null);
      setStreamingText("");
      setLiveToolEvents([]);
      const prevComposerText = composerText;
      if (!override && text) setComposerText("");
      sseActiveRef.current = true;

      try {
        const res = await sendStudioTurn(
          sessionRef.current.draft_id,
          isIdempotentRetry
            ? {
                retry_last_user_turn: true,
                ...(targetFocusId ? { focused_judgment_id: targetFocusId } : {}),
              }
            : {
                ...(text ? { message: text } : {}),
                ...(voice ? { voice } : {}),
                ...(targetFocusId ? { focused_judgment_id: targetFocusId } : {}),
              },
          {
            onTokenDelta: ({ delta }) => {
              setStreamingText((prev) => prev + delta);
            },
            onToolStatus: ({ event }) => {
              setLiveToolEvents((prev) => {
                const idx = prev.findIndex((item) => item.tool === event.tool && item.label === event.label);
                if (idx >= 0) {
                  const copy = [...prev];
                  copy[idx] = event;
                  return copy;
                }
                return [...prev.slice(-7), event];
              });
            },
            onCandidateProposed: ({ judgment }) => {
              const cur = sessionRef.current;
              const exists = cur.judgments.some((j) => j.id === judgment.id);
              const nextJudgments = exists
                ? cur.judgments.map((j) => (j.id === judgment.id ? judgment : j))
                : [...cur.judgments, judgment];
              onSessionChange({ ...cur, judgments: nextJudgments });
            },
          },
        );
        if (res.session) onSessionChange(res.session);
        if (!res.ok) {
          const returnedMsgs = res.session?.messages || [];
          const serverPersistedUserTurn = Boolean(
            res.session &&
              returnedMsgs.length > 0 &&
              returnedMsgs[returnedMsgs.length - 1]?.role === "user" &&
              (returnedMsgs.length > prevMessageCount || isIdempotentRetry),
          );
          if (serverPersistedUserTurn) {
            // Server already saved the user turn before LLM failed — retry idempotently without re-appending!
            setLastFailedTurn({
              focusedJudgmentId: targetFocusId || undefined,
              retryLastUserTurn: true,
            });
          } else {
            setLastFailedTurn(attemptPayload);
            // Only refill composer when server never persisted the user message (e.g. network drop).
            if (!override && prevComposerText.trim()) {
              setComposerText((current) => (current.trim() ? current : prevComposerText));
            }
          }
          setTurnError({
            code: res.code || res.error,
            message:
              res.code === "no_llm_configured" || res.error === "no_llm_configured"
                ? t("kdnaStudio.composerModelUnavailable")
                : res.error || t("kdnaStudio.composerTurnFailed"),
          });
        } else {
          setLastFailedTurn(null);
          setFocusedJudgmentId("");
        }
      } finally {
        sseActiveRef.current = false;
        setSendingTurn(false);
        setStreamingText("");
      }
    },
    [composerText, focusedJudgmentId, onSessionChange, sendingTurn, t],
  );

  // P0-3: Auto-trigger opening turn when entering Studio with opening_text, uploaded materials,
  // or a brand-new blank interview so the user never stares at a silent cold room!
  useEffect(() => {
    if (!active || sendingTurn || needsResearchAuthorization) return;
    const did = session.draft_id;
    if (!did || autoStartedDraftsRef.current.has(did)) return;
    const hasAssistant = session.messages.some((m) => m.role === "assistant");
    if (hasAssistant) {
      autoStartedDraftsRef.current.add(did);
      return;
    }
    const hasSeededUser = session.messages.some((m) => m.role === "user");
    const hasMaterials = session.materials.length > 0;
    const isFreshBlankInterview =
      session.starting_path === "interview" && session.judgments.length === 0 && session.messages.length === 0;
    if (!hasSeededUser && !hasMaterials && !isFreshBlankInterview) return;

    autoStartedDraftsRef.current.add(did);
    void handleSendMessage({ isAutoOpening: true });
  }, [
    active,
    handleSendMessage,
    needsResearchAuthorization,
    sendingTurn,
    session.draft_id,
    session.judgments.length,
    session.materials.length,
    session.messages,
    session.starting_path,
  ]);

  // First-class offline STT voice recording (kdna-work/stt via Tauri, zero cloud audio upload)
  const handleToggleVoice = async () => {
    if (sendingTurn || voicePhase === "starting" || voicePhase === "transcribing") return;
    setVoiceNotice(null);
    if (!isTauri()) {
      setVoiceNotice(t("kdnaStudio.voiceDesktopOnly"));
      return;
    }
    if (voicePhase === "recording") {
      setVoicePhase("transcribing");
      try {
        const captured = await stopStudioDictation(studioVoiceOwner);
        const rawText = (captured?.text || "").trim();
        if (!rawText) {
          setVoicePhase("idle");
          return;
        }
        let audioId: string | undefined;
        let audioUrl: string | undefined;
        if (captured.audio_b64) {
          const uploaded = await uploadStudioAudio(sessionRef.current.draft_id, {
            audio_b64: captured.audio_b64,
            ext: captured.audio_ext || "m4a",
            duration_ms: captured.duration_ms || 0,
          });
          if (uploaded.ok) {
            audioId = uploaded.audio_id;
            audioUrl = uploaded.audio_url;
          }
        }
        setVoicePhase("idle");
        await handleSendMessage({
          text: rawText,
          voice: {
            raw_text: rawText,
            audio_id: audioId,
            audio_url: audioUrl,
            duration_ms: captured.duration_ms || 0,
          },
        });
      } catch (err) {
        setVoiceNotice(err instanceof Error ? err.message : t("kdnaStudio.voiceSetupNeeded"));
        setVoicePhase("idle");
      }
      return;
    }

    setVoicePhase("starting");
    try {
      const status = await getDictationStatus();
      if (!status || !status.supported || !status.model_verified || !status.test_passed) {
        setVoiceNotice(t("kdnaStudio.voiceSetupNeeded"));
        setVoicePhase("idle");
        return;
      }
      await startDictation(studioVoiceOwner);
      setVoicePhase("recording");
    } catch (err) {
      setVoiceNotice(err instanceof Error ? err.message : t("kdnaStudio.voiceSetupNeeded"));
      setVoicePhase("idle");
    }
  };

  const handleAdoptionToggle = async (judgment: StudioJudgment, targetAdoption: JudgmentAdoption) => {
    if (updatingJudgmentId) return;
    setUpdatingJudgmentId(judgment.id);
    try {
      const res = await patchStudioJudgment(session.draft_id, judgment.id, {
        adoption: targetAdoption,
      });
      if (res.ok && res.session) {
        onSessionChange(res.session);
      } else if (res.ok) {
        onSessionChange({
          ...session,
          judgments: session.judgments.map((j) =>
            j.id === judgment.id ? { ...j, adoption: targetAdoption } : j,
          ),
        });
      }
    } finally {
      setUpdatingJudgmentId(null);
    }
  };

  const handleSaveJudgmentEditor = async (event: FormEvent) => {
    event.preventDefault();
    if (!editor || !editor.focus.trim() || !editor.statement.trim() || savingJudgment) return;
    setSavingJudgment(true);
    const adoption = defaultAdoptionForMode(session.epistemic_mode);
    const payload = {
      focus: editor.focus.trim(),
      statement: editor.statement.trim(),
      method: editor.method.trim() || undefined,
      reasons: parseLinesList(editor.reasonsText),
      applies_when: editor.appliesWhen.trim(),
      boundaries: editor.boundaries.trim(),
      exceptions: parseLinesList(editor.exceptionsText),
      misuse: parseLinesList(editor.misuseText),
      adoption,
    };
    try {
      const res = editor.isNew
        ? await addStudioJudgment(session.draft_id, payload)
        : await patchStudioJudgment(session.draft_id, editor.id, payload);
      if (res.ok && res.session) {
        onSessionChange(res.session);
        setEditor(null);
        return;
      }
      if (res.ok && res.judgment) {
        const nextJudgments = editor.isNew
          ? [...session.judgments, res.judgment]
          : session.judgments.map((j) => (j.id === editor.id ? res.judgment! : j));
        onSessionChange({ ...session, judgments: nextJudgments });
        setEditor(null);
      }
    } finally {
      setSavingJudgment(false);
    }
  };

  const handleFileUpload = async (files: FileList | File[]) => {
    const list = Array.from(files);
    if (!list.length || materialBusy) return;
    setMaterialBusy(true);
    setMaterialNotice(null);
    try {
      const res = await uploadStudioMaterialFiles(session.draft_id, list, materialOwnership);
      if (!res.ok) {
        setMaterialNotice({ tone: "error", text: res.error || t("kdnaStudio.materialAddFailed") });
        return;
      }
      if (res.session) onSessionChange(res.session);
      setMaterialNotice({ tone: "ok", text: t("kdnaStudio.materialAdded") });
    } finally {
      setMaterialBusy(false);
    }
  };

  const handleDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setDragOver(false);
    if (event.dataTransfer?.files?.length) {
      void handleFileUpload(event.dataTransfer.files);
    }
  };

  const handleAddStructuredMaterial = async (event: FormEvent) => {
    event.preventDefault();
    const raw = materialPayload.trim();
    if (!raw || materialBusy) return;
    if (materialTab === "web") {
      const { valid, invalid } = parsePublicHttpsUrls(raw);
      if (invalid.length > 0 || valid.length === 0) {
        setMaterialNotice({
          tone: "error",
          text: t("kdnaStudio.researchUrlsInvalid", { urls: invalid.join(", ") || raw }),
        });
        return;
      }
    }
    setMaterialBusy(true);
    setMaterialNotice(null);
    try {
      if (materialTab === "git") {
        const gitRes = await ingestStudioGitMaterials(session.draft_id, { repo_path: raw });
        if (!gitRes.ok) {
          setMaterialNotice({ tone: "error", text: gitRes.error || t("kdnaStudio.materialAddFailed") });
          return;
        }
        if (gitRes.session) onSessionChange(gitRes.session);
        setMaterialPayload("");
        setMaterialNotice({
          tone: "ok",
          text: t("kdnaStudio.gitIngestedOk", {
            commits: gitRes.counts?.commits || 0,
            prs: gitRes.counts?.prs || 0,
            adrs: gitRes.counts?.adrs || 0,
          }),
        });
        return;
      }
      const obsidianLines = parseLinesList(raw);
      const res = await addStudioMaterial(session.draft_id, {
        origin: materialTab,
        ownership: materialTab === "web" ? "research" : materialOwnership,
        title: materialTitle.trim() || undefined,
        ...(materialTab === "paste" ? { text: raw, content: raw } : {}),
        ...(materialTab === "local_paths" ? { local_paths: parseLinesList(raw) } : {}),
        ...(materialTab === "obsidian"
          ? {
              obsidian: {
                vault: obsidianLines[0] || raw,
                ...(obsidianLines.length > 1 ? { paths: obsidianLines.slice(1) } : {}),
              },
            }
          : {}),
        ...(materialTab === "feishu"
          ? {
              feishu: {
                doc: raw,
                ...(materialTitle.trim() ? { title: materialTitle.trim() } : {}),
              },
            }
          : {}),
        ...(materialTab === "web" ? { urls: parsePublicHttpsUrls(raw).valid } : {}),
      });
      if (!res.ok) {
        setMaterialNotice({ tone: "error", text: res.error || t("kdnaStudio.materialAddFailed") });
        return;
      }
      if (res.session) onSessionChange(res.session);
      setMaterialTitle("");
      setMaterialPayload("");
      setMaterialNotice({ tone: "ok", text: t("kdnaStudio.materialAdded") });
    } finally {
      setMaterialBusy(false);
    }
  };

  const handleImportFeedback = async () => {
    if (materialBusy) return;
    setMaterialBusy(true);
    setMaterialNotice(null);
    try {
      const res = await ingestStudioFeedbackMaterials(session.draft_id);
      if (!res.ok) {
        setMaterialNotice({ tone: "error", text: res.error || t("kdnaStudio.materialAddFailed") });
        return;
      }
      if (res.session) onSessionChange(res.session);
      setMaterialNotice({
        tone: "ok",
        text: t("kdnaStudio.feedbackImportedOk", { count: res.imported_count || 0 }),
      });
    } finally {
      setMaterialBusy(false);
    }
  };

  const handleReinterviewTopic = (topic: StudioStageATopic) => {
    if (topic.judgment_id) setFocusedJudgmentId(topic.judgment_id);
    setComposerText(t("kdnaStudio.stageAReinterviewPrompt", { focus: topic.focus }));
    setMobilePane("conversation");
    composerInputRef.current?.focus();
  };

  const handleRemoveMaterial = async (materialId: string) => {
    const res = await deleteStudioMaterial(session.draft_id, materialId);
    if (res.ok && res.session) onSessionChange(res.session);
  };

  const handlePublish = async (payload: PublishStudioRequest): Promise<StudioPublishResult> => {
    if (
      (payload.title && payload.title !== session.title) ||
      (payload.domain !== undefined && payload.domain !== session.domain)
    ) {
      const patched = await patchStudioSession(session.draft_id, {
        ...(payload.title ? { title: payload.title } : {}),
        ...(payload.domain !== undefined ? { domain: payload.domain } : {}),
      });
      if (patched.ok && patched.session) onSessionChange(patched.session);
    }
    const result = await publishStudioSession(session.draft_id, payload);
    if (result.ok) {
      if (result.session) onSessionChange(result.session);
      onPublished?.(result);
    }
    return result;
  };

  const modeLabel = t(`kdnaStudio.modes.${session.epistemic_mode}`);
  const adoptTarget = defaultAdoptionForMode(session.epistemic_mode);
  const voiceEvidenceCount = useMemo(
    () =>
      session.messages.filter(
        (m) => m.role === "user" && (m.kind === "voice" || Boolean(m.audio_url) || Boolean(m.raw_text)),
      ).length,
    [session.messages],
  );
  const totalEvidenceCount = session.materials.length + voiceEvidenceCount;
  const previewHealthMetrics = previewState.status === "ready" ? previewState.healthMetrics : null;

  const toggleThreePane = () => {
    setThreePane((prev) => {
      const next = !prev;
      if (next) {
        if (rightTab === "preview") {
          setThirdPaneTab("preview");
          setRightTab("draft");
        } else if (rightTab === "sandbox") {
          setThirdPaneTab("health");
          setRightTab("draft");
        }
      }
      return next;
    });
  };

  const renderLivePreviewPane = () => (
    <div className="kdna-studio-preview-pane" data-testid="kdna-live-preview-pane">
      <div className="kdna-preview-toolbar">
        <span>
          {previewState.status === "ready"
            ? t("kdnaStudio.previewCompiledMeta", {
                size: Math.max(1, Math.round(previewState.byteSize / 1024)),
              })
            : t("kdnaStudio.panePreview")}
        </span>
        <button
          type="button"
          className="kdna-studio-ghost-btn"
          onClick={() => void loadLivePreview()}
          disabled={previewState.status === "loading"}
          data-testid="kdna-preview-refresh"
        >
          <Icon name="refresh" size={14} />
          <span>{t("kdnaStudio.previewRefresh")}</span>
        </button>
      </div>

      {previewState.status === "ready" && previewState.diffSummary && (
        <div className="kdna-preview-diff-banner" data-testid="kdna-preview-diff-banner">
          {t("kdnaStudio.previewDiffBanner", {
            added: previewState.diffSummary.added.length,
            modified: previewState.diffSummary.modified.length,
            unchanged: previewState.diffSummary.unchanged_count,
            withdrawn: previewState.diffSummary.withdrawn.length,
          })}
        </div>
      )}

      {(previewState.status === "ready" || previewState.status === "error") &&
        previewState.diagnostics.length > 0 && (
          <details className="kdna-preview-diagnostics" data-testid="kdna-preview-diagnostics">
            <summary>
              {t("kdnaStudio.previewDiagnostics", {
                count: previewState.diagnostics.length,
              })}
            </summary>
            <ul>
              {previewState.diagnostics.map((d, idx) => (
                <li key={idx}>{d.message}</li>
              ))}
            </ul>
          </details>
        )}

      {previewState.status === "loading" && (
        <p className="kdna-preview-status" role="status" data-testid="kdna-preview-loading">
          {t("kdnaStudio.previewLoading")}
        </p>
      )}

      {previewState.status === "idle" && (
        <p className="kdna-preview-status" data-testid="kdna-preview-empty">
          {t("kdnaStudio.previewEmpty")}
        </p>
      )}

      {previewState.status === "error" && (
        <div className="kdna-preview-error" role="alert" data-testid="kdna-preview-error">
          <p>{previewState.message}</p>
          <button
            type="button"
            className="kdna-studio-secondary"
            onClick={() => void loadLivePreview()}
          >
            {t("kdnaStudio.previewRefresh")}
          </button>
        </div>
      )}

      {previewState.status === "ready" && (
        <div className="kdna-preview-reader-host" data-testid="kdna-preview-reader-host">
          <KdnaReaderHost
            tabId={`studio-preview-${session.draft_id}-${previewState.nonce}`}
            active={active && previewVisible}
            descriptor={{
              kind: "bytes",
              fileName: previewState.filename,
              bytes: previewState.bytes,
              sha256: previewState.sha256,
            }}
            readSourceOverride={previewReadSourceOverride}
          />
        </div>
      )}
    </div>
  );

  return (
    <section
      className="kdna-studio"
      data-testid="kdna-studio"
      data-pane={mobilePane}
      data-layout={threePane ? "three-pane" : "two-pane"}
      data-starting-path={session.starting_path}
      data-epistemic-mode={session.epistemic_mode}
    >
      {active && (
        <PageActions>
          <span className="kdna-studio-top-status" data-testid="kdna-studio-status">
            <span className="kdna-studio-dot" />
            {session.published_asset ? t("kdnaStudio.realSavedState") : modeLabel}
          </span>
          <PageAction
            className="kdna-studio-action"
            onClick={toggleThreePane}
            label={t(threePane ? "kdnaStudio.layoutTwoPane" : "kdnaStudio.layoutThreePane")}
            data-testid="kdna-layout-toggle"
          >
            <Icon name="sidebarRight" size={15} />
            <span>{t(threePane ? "kdnaStudio.layoutTwoPane" : "kdnaStudio.layoutThreePane")}</span>
          </PageAction>
          <PageAction
            className="kdna-studio-action"
            onClick={() => openOverlay(overlay === "materials" ? "none" : "materials")}
            label={t("kdnaStudio.materials")}
            data-testid="kdna-materials-open"
          >
            <Icon name="folder" size={15} />
            <span>
              {t("kdnaStudio.materials")}
              {session.materials.length > 0 ? ` · ${session.materials.length}` : ""}
            </span>
          </PageAction>
          <PageAction
            className="kdna-studio-action kdna-studio-save-action"
            onClick={() => openOverlay(overlay === "save" ? "none" : "save")}
            label={t("kdnaStudio.save")}
            data-testid="kdna-save-open"
          >
            <Icon name="file" size={15} />
            <span>{t(isRevisionSession ? "kdnaStudio.stickyReviseCta" : "kdnaStudio.save")}</span>
          </PageAction>
        </PageActions>
      )}

      {/* Narrow-screen pane switcher */}
      <div className="kdna-studio-mobile-switch" role="group" aria-label={t("kdnaStudio.creationTitle")}>
        <button
          type="button"
          aria-pressed={mobilePane === "conversation"}
          onClick={() => setMobilePane("conversation")}
        >
          {t("kdnaStudio.paneConversation")}
        </button>
        <button
          type="button"
          aria-pressed={mobilePane === "draft"}
          onClick={() => {
            setMobilePane("draft");
            setRightTab("draft");
            setOverlay("none");
          }}
          data-testid="kdna-mobile-document"
        >
          {t("kdnaStudio.paneDraft")}
          <span>{session.judgments.length}</span>
        </button>
        <button
          type="button"
          aria-pressed={mobilePane === "preview"}
          onClick={() => {
            setMobilePane("preview");
            setRightTab("preview");
            setOverlay("none");
          }}
          data-testid="kdna-mobile-preview"
        >
          {t("kdnaStudio.panePreview")}
        </button>
      </div>

      <div className="kdna-studio-columns">
        {/* ── LEFT PANE: Live Co-Authoring Dialogue & Dilemma Cards ──────── */}
        <div
          className={`kdna-studio-dialogue${dragOver ? " is-drag-over" : ""}`}
          onDragOver={(e) => {
            e.preventDefault();
            setDragOver(true);
          }}
          onDragLeave={() => setDragOver(false)}
          onDrop={handleDrop}
        >
          <div className="kdna-studio-context-strip" data-testid="kdna-studio-context">
            <span className="kdna-studio-mode-pill">{modeLabel}</span>
            <span
              className="kdna-studio-candidate-pill"
              data-testid="kdna-candidate-counter"
            >
              {t("kdnaStudio.candidateCountBadge", { count: session.judgments.length })}
            </span>
            {session.probe_coverage && (
              <div className="kdna-probe-strip" data-testid="kdna-probe-coverage">
                <span className="kdna-probe-score">
                  {t("kdnaStudio.probeProgress", {
                    covered: session.probe_coverage.covered_count,
                    total: session.probe_coverage.total_dimensions,
                  })}
                </span>
                <span className="kdna-probe-dots" aria-hidden="true">
                  {session.probe_coverage.dimensions.map((d) => (
                    <span
                      key={d.id}
                      className={`kdna-probe-dot${d.covered ? " is-covered" : ""}`}
                      title={i18n.language.startsWith("zh") ? d.label_zh : d.label_en}
                    />
                  ))}
                </span>
                <span className="kdna-probe-next">
                  {session.probe_coverage.next_probe
                    ? t("kdnaStudio.probeNextLabel", {
                        label: i18n.language.startsWith("zh")
                          ? session.probe_coverage.next_probe.label_zh
                          : session.probe_coverage.next_probe.label_en,
                      })
                    : t("kdnaStudio.probeAllCovered")}
                </span>
              </div>
            )}
            {session.source_asset && (
              <span className="kdna-studio-lineage-pill" data-testid="kdna-studio-lineage-banner">
                <Icon name="branch" size={13} />
                {session.source_asset.mode === "revise"
                  ? t("kdnaStudio.revisingBanner", {
                      title: session.source_asset.title || session.source_asset.asset_id,
                      version: session.source_asset.version,
                    })
                  : t("kdnaStudio.derivingBanner", {
                      title: session.source_asset.title || session.source_asset.asset_id,
                      version: session.source_asset.version,
                    })}
              </span>
            )}
            {session.research_authorized && (
              <span className="kdna-studio-auth-pill" data-testid="kdna-research-authorized-badge">
                <Icon name="globe" size={12} />
                {t("kdnaStudio.researchAuthorizedBadge")}
              </span>
            )}
            {(session.starting_path === "materials" || session.starting_path === "data_interview") && (
              <div className="kdna-studio-ownership-switch" role="group" aria-label={t("kdnaStudio.ownershipLabel")}>
                <button
                  type="button"
                  aria-pressed={materialOwnership === "works"}
                  onClick={() => void handleOwnershipSwitch("works")}
                  data-testid="kdna-ownership-works"
                >
                  {t("kdnaStudio.ownershipWorks")}
                </button>
                <button
                  type="button"
                  aria-pressed={materialOwnership === "research"}
                  onClick={() => void handleOwnershipSwitch("research")}
                  data-testid="kdna-ownership-research"
                >
                  {t("kdnaStudio.ownershipResearch")}
                </button>
              </div>
            )}
          </div>

          {/* Left Pane Mode Switcher: Co-Authoring Chat | Source & Voice Evidence Inspector */}
          <div className="kdna-left-subtabs" role="tablist" aria-label={t("kdnaStudio.paneConversation")}>
            <button
              type="button"
              role="tab"
              aria-selected={leftTab === "chat"}
              onClick={() => setLeftTab("chat")}
              data-testid="kdna-left-tab-chat"
            >
              <Icon name="chat" size={13} />
              <span>{t("kdnaStudio.leftTabChat")}</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={leftTab === "evidence"}
              onClick={() => setLeftTab("evidence")}
              data-testid="kdna-left-tab-evidence"
            >
              <Icon name="quote" size={13} />
              <span>{t("kdnaStudio.leftTabEvidence")}</span>
              {totalEvidenceCount > 0 && <span className="kdna-tab-count">{totalEvidenceCount}</span>}
            </button>
          </div>

          {leftTab === "evidence" ? (
            <EvidenceInspectorPane
              session={session}
              evidenceTarget={evidenceTarget}
              onClearTarget={() => setEvidenceTarget(null)}
              onOpenMaterials={() => openOverlay("materials")}
            />
          ) : (
            <>
          <div className="kdna-studio-dialogue-scroll hairline-scroll" ref={dialogueScrollRef}>
            {/* Explicit User Authorization Gate for Research path (K05) */}
            {needsResearchAuthorization && (
              <form
                className="kdna-research-gate"
                data-testid="kdna-research-gate"
                onSubmit={(e) => void handleAuthorizeResearch(e)}
              >
                <div className="kdna-research-gate-head">
                  <Icon name="globe" size={18} />
                  <h3>{t("kdnaStudio.researchGateTitle")}</h3>
                </div>
                <p className="kdna-research-k05" data-testid="kdna-research-k05-notice">
                  <Icon name="shield" size={14} />
                  <span>{t("kdnaStudio.researchGateK05Notice")}</span>
                </p>
                <label className="kdna-studio-field">
                  <span>{t("kdnaStudio.researchScopeLabel")}</span>
                  <textarea
                    rows={2}
                    value={researchScope}
                    placeholder={t("kdnaStudio.researchScopePlaceholder")}
                    onChange={(e) => {
                      setResearchScope(e.target.value);
                      setResearchAuthError("");
                    }}
                    data-testid="kdna-research-scope-input"
                  />
                </label>
                <label className="kdna-studio-field">
                  <span>{t("kdnaStudio.researchUrlsLabel")}</span>
                  <textarea
                    rows={2}
                    value={researchUrlsText}
                    placeholder={t("kdnaStudio.researchUrlsPlaceholder")}
                    onChange={(e) => {
                      setResearchUrlsText(e.target.value);
                      setResearchAuthError("");
                    }}
                    data-testid="kdna-research-urls-input"
                  />
                </label>
                <label className="kdna-studio-field">
                  <span>{t("kdnaStudio.researchQueriesLabel")}</span>
                  <input
                    type="text"
                    value={researchQueriesText}
                    placeholder={t("kdnaStudio.researchQueriesPlaceholder")}
                    onChange={(e) => setResearchQueriesText(e.target.value)}
                    data-testid="kdna-research-queries-input"
                  />
                </label>
                {researchAuthError && (
                  <p role="alert" className="kdna-studio-form-error" data-testid="kdna-research-gate-error">
                    {researchAuthError}
                  </p>
                )}
                <button
                  type="submit"
                  className="kdna-studio-primary"
                  disabled={researchAuthBusy}
                  data-testid="kdna-research-authorize-btn"
                >
                  {researchAuthBusy
                    ? t("kdnaStudio.researchGateAuthorizing")
                    : t("kdnaStudio.researchGateAuthorize")}
                  <Icon name="chevronRight" size={15} />
                </button>
              </form>
            )}

            {/* Empty conversation guidance */}
            {session.messages.length === 0 && !sendingTurn && !needsResearchAuthorization && (
              <div className="kdna-studio-empty-chat" data-testid="kdna-studio-empty-chat">
                <Icon name="chat" size={20} />
                <p>{t("kdnaStudio.emptyConversation")}</p>
              </div>
            )}

            {/* Real conversation turns: distinct "我说过的话" vs "KDNA 创建助手" */}
            <div className="kdna-studio-messages" data-testid="kdna-studio-messages">
              {session.messages.map((msg) => {
                const isUser = msg.role === "user";
                const isSystem = msg.role === "system";
                const isVoiceMsg = isUser && (msg.kind === "voice" || Boolean(msg.audio_url) || Boolean(msg.raw_text));
                return (
                  <article
                    key={msg.id}
                    className={`kdna-studio-msg is-${msg.role}${isVoiceMsg ? " is-voice" : ""}`}
                    data-testid={`kdna-msg-${msg.role}`}
                    data-origin={msg.role}
                  >
                    <div className="kdna-studio-msg-meta">
                      <span className="kdna-studio-msg-origin">
                        {isUser
                          ? t("kdnaStudio.myWordsBadge")
                          : isSystem
                            ? t("kdnaStudio.systemBadge")
                            : t("kdnaStudio.aiSynthesisBadge")}
                      </span>
                    </div>
                    {msg.tool_events && msg.tool_events.length > 0 && (
                      <div className="kdna-studio-tool-pills">
                        {msg.tool_events.map((ev, idx) => (
                          <span key={`${ev.tool}-${idx}`} className={`kdna-tool-pill is-${ev.status}`}>
                            {ev.label}
                          </span>
                        ))}
                      </div>
                    )}
                    {isVoiceMsg ? (
                      <StudioVoiceBubble
                        msg={msg}
                        draftId={session.draft_id}
                        onRestored={onSessionChange}
                      />
                    ) : (
                      <p className="kdna-studio-msg-body">{msg.text}</p>
                    )}
                    {msg.citations && msg.citations.length > 0 && (
                      <div className="kdna-studio-citations" data-testid="kdna-msg-citations">
                        <span className="kdna-studio-citations-label">{t("kdnaStudio.researchCitations")}</span>
                        <ul>
                          {msg.citations.map((cite, idx) => (
                            <li key={idx}>
                              {cite.url || cite.uri ? (
                                <a href={cite.url || cite.uri} target="_blank" rel="noopener noreferrer">
                                  {cite.title || cite.url || cite.uri}
                                </a>
                              ) : (
                                <strong>{cite.title}</strong>
                              )}
                              {cite.quote && <blockquote>{cite.quote}</blockquote>}
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}
                  </article>
                );
              })}

              {/* Live streaming tool pills + assistant token delta */}
              {(sendingTurn || streamingText || liveToolEvents.length > 0) && (
                <article className="kdna-studio-msg is-assistant is-streaming" data-testid="kdna-studio-streaming">
                  <div className="kdna-studio-msg-meta">
                    <span className="kdna-studio-msg-origin">{t("kdnaStudio.aiSynthesisBadge")}</span>
                  </div>
                  {liveToolEvents.length > 0 && (
                    <div className="kdna-studio-tool-pills" data-testid="kdna-live-tool-pills">
                      {liveToolEvents.map((ev, idx) => (
                        <span key={`${ev.tool}-${idx}`} className={`kdna-tool-pill is-${ev.status}`}>
                          {ev.label}
                        </span>
                      ))}
                    </div>
                  )}
                  <p className="kdna-studio-msg-body">
                    {streamingText || t("kdnaStudio.streamingStatus")}
                  </p>
                </article>
              )}
            </div>

            {/* Turn error banner with REAL retry preserving user input */}
            {turnError && (
              <div className="kdna-studio-turn-error" role="alert" data-testid="kdna-turn-error">
                <p>{turnError.message}</p>
                {turnError.code !== "no_llm_configured" && (
                  <button
                    type="button"
                    className="kdna-studio-secondary"
                    data-testid="kdna-turn-retry-btn"
                    disabled={sendingTurn}
                    onClick={() => {
                      if (lastFailedTurn) {
                        void handleSendMessage(lastFailedTurn);
                      } else {
                        setTurnError(null);
                      }
                    }}
                  >
                    {t("kdnaStudio.composerRetry")}
                  </button>
                )}
              </div>
            )}
          </div>

          {/* Real Co-Authoring Composer Dock */}
          <div className="kdna-studio-composer-dock">
            {focusedJudgment && (
              <div className="kdna-studio-focus" data-testid="kdna-focused-judgment">
                <Icon name="quote" size={13} />
                <span>
                  {t("kdnaStudio.focusChip")}: {focusedJudgment.focus || focusedJudgment.statement}
                </span>
                <button
                  type="button"
                  aria-label={t("kdnaStudio.clearFocus")}
                  onClick={() => setFocusedJudgmentId("")}
                >
                  <Icon name="x" size={13} />
                </button>
              </div>
            )}
            {voicePhase === "recording" && (
              <div className="kdna-studio-voice-banner" role="status" data-testid="kdna-studio-voice-recording">
                <span className="kdna-voice-dot" aria-hidden="true" />
                <span>{t("kdnaStudio.voiceRecording", { seconds: voiceSeconds })}</span>
                <span className="kdna-voice-meter" aria-hidden="true">
                  <span style={{ width: `${Math.max(8, Math.round(voiceLevel * 100))}%` }} />
                </span>
              </div>
            )}
            {voicePhase === "transcribing" && (
              <p className="kdna-studio-voice-banner" role="status" data-testid="kdna-studio-voice-transcribing">
                {t("kdnaStudio.voiceTranscribing")}
              </p>
            )}
            {voiceNotice && (
              <p className="kdna-studio-form-error" role="status" data-testid="kdna-studio-voice-notice">
                {voiceNotice}
              </p>
            )}
            <form
              className="kdna-live-composer"
              onSubmit={(e) => {
                e.preventDefault();
                void handleSendMessage();
              }}
              data-testid="kdna-studio-composer"
            >
              <textarea
                ref={composerInputRef}
                rows={2}
                value={composerText}
                placeholder={t("kdnaStudio.composerPlaceholder")}
                disabled={sendingTurn || voicePhase === "transcribing"}
                onChange={(e) => setComposerText(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                    e.preventDefault();
                    void handleSendMessage();
                  }
                }}
                data-testid="kdna-studio-composer-input"
              />
              <div className="kdna-live-composer-bar">
                <div className="kdna-live-composer-tools">
                  <input
                    ref={fileInputRef}
                    type="file"
                    multiple
                    accept=".md,.txt,.pdf,.docx,.xlsx,.pptx"
                    hidden
                    onChange={(e) => {
                      if (e.target.files?.length) void handleFileUpload(e.target.files);
                      e.target.value = "";
                    }}
                    data-testid="kdna-inline-file-input"
                  />
                  <button
                    type="button"
                    className={`kdna-studio-ghost-btn kdna-studio-voice-btn${voicePhase === "recording" ? " is-recording" : ""}`}
                    onClick={() => void handleToggleVoice()}
                    disabled={sendingTurn || voicePhase === "starting" || voicePhase === "transcribing"}
                    aria-pressed={voicePhase === "recording"}
                    data-testid="kdna-studio-voice-btn"
                  >
                    <Icon name={voicePhase === "recording" ? "stop" : "mic"} size={14} />
                    <span>{t(voicePhase === "recording" ? "kdnaStudio.voiceStop" : "kdnaStudio.voiceStart")}</span>
                  </button>
                  <button
                    type="button"
                    className="kdna-studio-ghost-btn"
                    onClick={() => fileInputRef.current?.click()}
                    disabled={materialBusy}
                    data-testid="kdna-inline-attach-btn"
                  >
                    <Icon name="plus" size={14} />
                    <span>{t("kdnaStudio.pickFiles")}</span>
                  </button>
                  <button
                    type="button"
                    className="kdna-studio-ghost-btn"
                    onClick={() => openOverlay("materials")}
                    data-testid="kdna-inline-materials-btn"
                  >
                    <Icon name="folder" size={14} />
                    <span>{t("kdnaStudio.attachMaterial")}</span>
                  </button>
                </div>
                <button
                  type="submit"
                  className="kdna-studio-primary"
                  disabled={!composerText.trim() || sendingTurn || voicePhase === "recording" || voicePhase === "transcribing"}
                  data-testid="kdna-studio-send-btn"
                >
                  {sendingTurn ? t("kdnaStudio.composerSending") : t("kdnaStudio.composerSend")}
                  <Icon name="chevronRight" size={14} />
                </button>
              </div>
            </form>
          </div>
            </>
          )}
        </div>

        {/* ── RIGHT PANE: Draft & Review / Live 3D Reader Preview / Overlays ── */}
        <aside
          className="kdna-studio-candidate"
          aria-label={t("kdnaStudio.paneDraft")}
          data-testid="kdna-candidate"
        >
          {/* Publish / Revision Slide-over */}
          {savePanelStarted && (
            <KdnaRealSavePanel
              studioDraft={session}
              diffSummary={cachedDiffSummary}
              onRefreshDiff={loadLivePreview}
              onPublishStudio={handlePublish}
              onReadReal={onReadReal}
              onClose={closeOverlay}
              visible={active && overlay === "save"}
            />
          )}
          {overlay === "save" ? null : overlay === "materials" ? (
            /* Materials & Provenance Slide-over */
            <section className="kdna-studio-side-panel kdna-materials-drawer hairline-scroll" data-testid="kdna-materials">
              <div className="kdna-studio-panel-heading">
                <h2>{t("kdnaStudio.materialTitle")}</h2>
                <button type="button" onClick={closeOverlay} aria-label={t("kdnaStudio.close")}>
                  <Icon name="x" size={17} />
                </button>
              </div>
              <p>{t("kdnaStudio.materialHint")}</p>

              {/* Ownership choice */}
              <div className="kdna-ownership-cards">
                <button
                  type="button"
                  className={materialOwnership === "works" ? "is-active" : ""}
                  onClick={() => void handleOwnershipSwitch("works")}
                  data-testid="kdna-materials-ownership-works"
                >
                  <strong>{t("kdnaStudio.ownershipWorks")}</strong>
                  <small>{t("kdnaStudio.ownershipWorksHint")}</small>
                </button>
                <button
                  type="button"
                  className={materialOwnership === "research" ? "is-active" : ""}
                  onClick={() => void handleOwnershipSwitch("research")}
                  data-testid="kdna-materials-ownership-research"
                >
                  <strong>{t("kdnaStudio.ownershipResearch")}</strong>
                  <small>{t("kdnaStudio.ownershipResearchHint")}</small>
                </button>
              </div>

              {/* Unified Dropzone */}
              <div
                className={`kdna-dropzone${dragOver ? " is-drag-over" : ""}`}
                onDragOver={(e) => {
                  e.preventDefault();
                  setDragOver(true);
                }}
                onDragLeave={() => setDragOver(false)}
                onDrop={handleDrop}
                data-testid="kdna-materials-dropzone"
              >
                <Icon name="folder" size={20} />
                <strong>{t("kdnaStudio.dropzoneTitle")}</strong>
                <small>{t("kdnaStudio.dropzoneHint")}</small>
                <button
                  type="button"
                  className="kdna-studio-secondary"
                  onClick={() => fileInputRef.current?.click()}
                  disabled={materialBusy}
                >
                  {t("kdnaStudio.pickFiles")}
                </button>
              </div>

              {/* Multi-source material form */}
              <div className="kdna-material-source-tabs" role="tablist">
                {(
                  [
                    ["paste", "kdnaStudio.tabPaste"],
                    ["local_paths", "kdnaStudio.tabPaths"],
                    ["git", "kdnaStudio.tabGit"],
                    ["obsidian", "kdnaStudio.tabObsidian"],
                    ["feishu", "kdnaStudio.tabFeishu"],
                    ["web", "kdnaStudio.tabUrl"],
                  ] as const
                ).map(([tabId, labelKey]) => (
                  <button
                    key={tabId}
                    type="button"
                    role="tab"
                    aria-selected={materialTab === tabId}
                    onClick={() => {
                      setMaterialTab(tabId);
                      setMaterialNotice(null);
                    }}
                    data-testid={`kdna-material-tab-${tabId}`}
                  >
                    {t(labelKey)}
                  </button>
                ))}
              </div>

              <div className="kdna-material-quick-actions">
                <button
                  type="button"
                  className="kdna-studio-ghost-btn"
                  disabled={materialBusy}
                  onClick={() => void handleImportFeedback()}
                  data-testid="kdna-material-import-feedback"
                >
                  <Icon name="shield" size={14} />
                  <span>{t("kdnaStudio.importFeedbackRank1")}</span>
                </button>
              </div>

              <form className="kdna-studio-material-form" onSubmit={(e) => void handleAddStructuredMaterial(e)}>
                {materialTab === "paste" && (
                  <input
                    type="text"
                    value={materialTitle}
                    placeholder={t("kdnaStudio.pasteTitlePlaceholder")}
                    onChange={(e) => setMaterialTitle(e.target.value)}
                    data-testid="kdna-material-title-input"
                  />
                )}
                <textarea
                  rows={materialTab === "paste" ? 5 : 3}
                  value={materialPayload}
                  onChange={(e) => {
                    setMaterialPayload(e.target.value);
                    setMaterialNotice(null);
                  }}
                  placeholder={t(
                    materialTab === "paste"
                      ? "kdnaStudio.pasteLongPlaceholder"
                      : materialTab === "local_paths"
                        ? "kdnaStudio.pathsPlaceholder"
                        : materialTab === "git"
                          ? "kdnaStudio.gitRepoPlaceholder"
                          : materialTab === "obsidian"
                            ? "kdnaStudio.obsidianPlaceholder"
                            : materialTab === "feishu"
                              ? "kdnaStudio.feishuPlaceholder"
                              : "kdnaStudio.urlPlaceholder",
                  )}
                  data-testid="kdna-material-payload-input"
                />
                {materialNotice && (
                  <p
                    role={materialNotice.tone === "error" ? "alert" : "status"}
                    className={
                      materialNotice.tone === "error"
                        ? "kdna-studio-form-error"
                        : "kdna-studio-inline-status"
                    }
                    data-testid="kdna-material-notice"
                  >
                    {materialNotice.text}
                  </p>
                )}
                <button
                  type="submit"
                  className="kdna-studio-secondary"
                  disabled={!materialPayload.trim() || materialBusy}
                  data-testid="kdna-material-add-btn"
                >
                  <Icon name="plus" size={15} />
                  {materialBusy ? t("kdnaStudio.addingMaterial") : t("kdnaStudio.addMaterialAction")}
                </button>
              </form>

              {/* Ingested materials list */}
              <div className="kdna-material-list" data-testid="kdna-material-list">
                {session.materials.length === 0 ? (
                  <p className="kdna-studio-material-empty">{t("kdnaStudio.noMaterials")}</p>
                ) : (
                  session.materials.map((mat) => (
                    <div className="kdna-studio-material-row" key={mat.material_id} data-testid={`kdna-material-row-${mat.material_id}`}>
                      <Icon name={mat.origin === "web" ? "globe" : mat.origin.startsWith("git_") ? "code" : "file"} size={18} />
                      <span>
                        <strong>{mat.title}</strong>
                        <small>
                          {typeof mat.authority_rank === "number" && (
                            <span className="kdna-rank-badge" data-rank={mat.authority_rank}>
                              {t("kdnaStudio.rankBadge", { rank: mat.authority_rank })}
                            </span>
                          )}{" "}
                          {mat.ownership === "research"
                            ? t("kdnaStudio.ownershipResearch")
                            : t("kdnaStudio.ownershipWorks")}
                          {typeof mat.char_count === "number" && (
                            <> · {t("kdnaStudio.materialChunks", { chars: mat.char_count, chunks: mat.chunk_count || 1 })}</>
                          )}
                          {mat.sha256 && <> · {mat.sha256.replace(/^sha256:/, "").slice(0, 10)}</>}
                        </small>
                      </span>
                      <button
                        type="button"
                        aria-label={`${t("kdnaStudio.remove")} ${mat.title}`}
                        onClick={() => void handleRemoveMaterial(mat.material_id)}
                      >
                        <Icon name="x" size={14} />
                      </button>
                    </div>
                  ))
                )}
              </div>
            </section>
          ) : (
            /* Main 3-Tab Right Pane: Stage A Blueprint | Stage B Review & Graph | Live 3D Preview */
            <div className="kdna-studio-right-shell">
              <div className="kdna-studio-right-tabs" role="tablist">
                <button
                  type="button"
                  role="tab"
                  aria-selected={rightTab === "stage_a"}
                  onClick={() => setRightTab("stage_a")}
                  data-testid="kdna-tab-stage-a"
                >
                  <Icon name="sparkle" size={14} />
                  <span>{t("kdnaStudio.paneStageA")}</span>
                  {session.stage_a_blueprint?.topics.length ? (
                    <span className="kdna-tab-count">{session.stage_a_blueprint.topics.length}</span>
                  ) : null}
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={rightTab === "draft"}
                  onClick={() => setRightTab("draft")}
                  data-testid="kdna-tab-draft"
                >
                  <Icon name="pencil" size={14} />
                  <span>{t("kdnaStudio.paneDraft")}</span>
                  <span className="kdna-tab-count">{session.judgments.length}</span>
                </button>
                {!threePane && (
                  <>
                    <button
                      type="button"
                      role="tab"
                      aria-selected={rightTab === "preview"}
                      onClick={() => setRightTab("preview")}
                      data-testid="kdna-tab-preview"
                    >
                      <Icon name="file" size={14} />
                      <span>{t("kdnaStudio.panePreview")}</span>
                    </button>
                    <button
                      type="button"
                      role="tab"
                      aria-selected={rightTab === "sandbox"}
                      onClick={() => setRightTab("sandbox")}
                      data-testid="kdna-tab-sandbox"
                    >
                      <Icon name="shield" size={14} />
                      <span>{t("kdnaStudio.paneHealthSandbox")}</span>
                    </button>
                  </>
                )}
              </div>

              {rightTab === "stage_a" ? (
                <StageABlueprintPane
                  session={session}
                  onSessionChange={onSessionChange}
                  onLockSuccess={() => setRightTab("draft")}
                  onReinterviewTopic={handleReinterviewTopic}
                />
              ) : rightTab === "draft" ? (
                <>
                  <div className="kdna-studio-right-scroll hairline-scroll" data-testid="kdna-draft-review-pane">
                    {/* Editable Title & Summary */}
                    <div className="kdna-draft-meta">
                      <input
                        type="text"
                        className="kdna-draft-title-input"
                        value={draftTitle}
                        placeholder={t("kdnaStudio.draftTitlePlaceholder")}
                        aria-label={t("kdnaStudio.titleLabel")}
                        onChange={(e) => setDraftTitle(e.target.value)}
                        onBlur={() => void persistMetadata()}
                        data-testid="kdna-draft-title-input"
                      />
                      <input
                        type="text"
                        className="kdna-draft-summary-input"
                        value={draftSummary}
                        placeholder={t("kdnaStudio.draftSummaryPlaceholder")}
                        aria-label={t("kdnaStudio.domainField")}
                        onChange={(e) => setDraftSummary(e.target.value)}
                        onBlur={() => void persistMetadata()}
                        data-testid="kdna-draft-summary-input"
                      />
                    </div>

                    {/* Stage B Verification Strip & Tier-Aware 0.6.0 Hybrid Graph Structure */}
                    <StageBTriageHeader session={session} onSessionChange={onSessionChange} />
                    <HybridGraphPanel session={session} onSessionChange={onSessionChange} />

                    {/* Filter & Manual Add toolbar */}
                    <div className="kdna-judgment-toolbar">
                      <div className="kdna-judgment-filters" role="group" aria-label={t("kdnaStudio.paneDraft")}>
                        {(
                          [
                            ["all", t("kdnaStudio.filterAll", { count: stats.total })],
                            ["adopted", t("kdnaStudio.filterAdopted", { count: stats.adopted })],
                            ["pending", t("kdnaStudio.filterPending", { count: stats.pending })],
                            ["set_aside", t("kdnaStudio.filterSetAside", { count: stats.setAside })],
                          ] as const
                        ).map(([filterKey, label]) => (
                          <button
                            key={filterKey}
                            type="button"
                            aria-pressed={judgmentFilter === filterKey}
                            onClick={() => setJudgmentFilter(filterKey)}
                            data-testid={`kdna-filter-${filterKey}`}
                          >
                            {label}
                          </button>
                        ))}
                      </div>
                      <button
                        type="button"
                        className="kdna-studio-ghost-btn"
                        onClick={() => setEditor(toEditorState())}
                        data-testid="kdna-add-judgment"
                      >
                        <Icon name="plus" size={14} />
                        <span>{t("kdnaStudio.addManualJudgment")}</span>
                      </button>
                    </div>

                    {/* Inline Judgment Editor (for New or Revise) */}
                    {editor && (
                      <form
                        className="kdna-judgment-editor"
                        data-testid="kdna-judgment-editor"
                        onSubmit={(e) => void handleSaveJudgmentEditor(e)}
                      >
                        <label className="kdna-studio-field">
                          <span>{t("kdnaStudio.editFocus")}</span>
                          <input
                            type="text"
                            value={editor.focus}
                            onChange={(e) => setEditor({ ...editor, focus: e.target.value })}
                            required
                            data-testid="kdna-editor-focus"
                          />
                        </label>
                        <label className="kdna-studio-field">
                          <span>{t("kdnaStudio.editStatement")}</span>
                          <textarea
                            rows={3}
                            value={editor.statement}
                            onChange={(e) => setEditor({ ...editor, statement: e.target.value })}
                            required
                            data-testid="kdna-editor-statement"
                          />
                        </label>
                        <details className="kdna-studio-edit-support" open>
                          <summary>{t("kdnaStudio.detailsToggle")}</summary>
                          <label className="kdna-studio-field">
                            <span>{t("kdnaStudio.editMethod")}</span>
                            <input
                              type="text"
                              value={editor.method}
                              onChange={(e) => setEditor({ ...editor, method: e.target.value })}
                            />
                          </label>
                          <label className="kdna-studio-field">
                            <span>{t("kdnaStudio.editReasons")}</span>
                            <textarea
                              rows={2}
                              value={editor.reasonsText}
                              onChange={(e) => setEditor({ ...editor, reasonsText: e.target.value })}
                            />
                          </label>
                          <label className="kdna-studio-field">
                            <span>{t("kdnaStudio.editAppliesWhen")}</span>
                            <input
                              type="text"
                              value={editor.appliesWhen}
                              onChange={(e) => setEditor({ ...editor, appliesWhen: e.target.value })}
                            />
                          </label>
                          <label className="kdna-studio-field">
                            <span>{t("kdnaStudio.editBoundaries")}</span>
                            <input
                              type="text"
                              value={editor.boundaries}
                              onChange={(e) => setEditor({ ...editor, boundaries: e.target.value })}
                            />
                          </label>
                          <label className="kdna-studio-field">
                            <span>{t("kdnaStudio.editExceptions")}</span>
                            <textarea
                              rows={2}
                              value={editor.exceptionsText}
                              onChange={(e) => setEditor({ ...editor, exceptionsText: e.target.value })}
                            />
                          </label>
                          <label className="kdna-studio-field">
                            <span>{t("kdnaStudio.editMisuse")}</span>
                            <textarea
                              rows={2}
                              value={editor.misuseText}
                              onChange={(e) => setEditor({ ...editor, misuseText: e.target.value })}
                            />
                          </label>
                        </details>
                        <div className="kdna-studio-editor-actions">
                          <button
                            type="submit"
                            className="kdna-studio-primary"
                            disabled={!editor.focus.trim() || !editor.statement.trim() || savingJudgment}
                            data-testid="kdna-editor-save"
                          >
                            {savingJudgment ? t("kdnaStudio.savingJudgment") : t("kdnaStudio.saveJudgment")}
                          </button>
                          <button
                            type="button"
                            className="kdna-studio-text-button"
                            onClick={() => setEditor(null)}
                          >
                            {t("kdnaStudio.cancel")}
                          </button>
                        </div>
                      </form>
                    )}

                    {/* Judgment Cards */}
                    {filteredJudgments.length === 0 && !editor ? (
                      <div className="kdna-studio-empty-document" data-testid="kdna-empty-judgments">
                        <h3>{t("kdnaStudio.emptyJudgmentsTitle")}</h3>
                        <p>{t("kdnaStudio.emptyJudgmentsHint")}</p>
                        <button
                          type="button"
                          className="kdna-studio-secondary"
                          onClick={() => setEditor(toEditorState())}
                        >
                          <Icon name="pencil" size={14} />
                          {t("kdnaStudio.addManualJudgment")}
                        </button>
                      </div>
                    ) : (
                      (() => {
                        const hasTriageSplit =
                          Boolean(session.stage_b_triage) ||
                          filteredJudgments.some(
                            (j) => j.triage_bucket === "needs_decision" || j.triage_bucket === "ready_to_review",
                          );
                        const needsDecisionList = hasTriageSplit
                          ? filteredJudgments.filter((j) => j.triage_bucket === "needs_decision")
                          : [];
                        const readyList = hasTriageSplit
                          ? filteredJudgments.filter((j) => j.triage_bucket !== "needs_decision")
                          : filteredJudgments;

                        const renderJudgmentCard = (j: StudioJudgment) => {
                          const isAdopted = j.adoption === "personal" || j.adoption === "research";
                          const isSetAside = j.adoption === "set_aside";
                          const isNeedsDecision = j.triage_bucket === "needs_decision";
                          const busy = updatingJudgmentId === j.id;
                          return (
                            <article
                              key={j.id}
                              className={`kdna-judgment-card${isAdopted ? " is-adopted" : ""}${isSetAside ? " is-set-aside" : ""}${isNeedsDecision ? " is-needs-decision" : ""}`}
                              data-testid={`kdna-judgment-card-${j.id}`}
                              data-adoption={j.adoption}
                              data-triage-bucket={j.triage_bucket || undefined}
                            >
                              <header className="kdna-judgment-card-head">
                                <h3 className="kdna-judgment-focus">{j.focus || j.id}</h3>
                                <div className="kdna-judgment-badges">
                                  {typeof j.authority_rank === "number" && (
                                    <span className="kdna-rank-badge" data-rank={j.authority_rank}>
                                      {t("kdnaStudio.rankBadge", { rank: j.authority_rank })}
                                    </span>
                                  )}
                                  <span className="kdna-origin-badge">{t(originLabelKey(j.origin))}</span>
                                  {j.fabricated_quotes && j.fabricated_quotes.length > 0 ? (
                                    <span
                                      className="kdna-quote-badge is-unverified"
                                      data-testid={`kdna-quote-unverified-${j.id}`}
                                    >
                                      {t("kdnaStudio.quoteRejectedBadge", { count: j.fabricated_quotes.length })}
                                    </span>
                                  ) : j.quote_verified ? (
                                    <span
                                      className="kdna-quote-badge is-verified"
                                      data-testid={`kdna-quote-verified-${j.id}`}
                                    >
                                      {t("kdnaStudio.quoteVerified")}
                                    </span>
                                  ) : (j.source_refs.length > 0 || j.quotes.length > 0) ? (
                                    <span
                                      className="kdna-quote-badge is-unverified"
                                      data-testid={`kdna-quote-unverified-${j.id}`}
                                    >
                                      {t("kdnaStudio.quoteUnverified")}
                                    </span>
                                  ) : null}
                                </div>
                              </header>

                              {j.triage_reasons && j.triage_reasons.length > 0 && (
                                <ul className="kdna-triage-reasons" data-testid={`kdna-triage-reasons-${j.id}`}>
                                  {j.triage_reasons.map((r, rIdx) => (
                                    <li key={`${r.code}-${rIdx}`}>{r.label}</li>
                                  ))}
                                </ul>
                              )}

                              <p className="kdna-judgment-statement">{j.statement}</p>

                              {(j.method ||
                                j.reasons.length > 0 ||
                                j.applies_when ||
                                j.boundaries ||
                                j.exceptions.length > 0 ||
                                j.misuse.length > 0 ||
                                j.example ||
                                j.source_refs.length > 0 ||
                                j.quotes.length > 0) && (
                                <details className="kdna-judgment-details">
                                  <summary>{t("kdnaStudio.detailsToggle")}</summary>
                                  <dl className="kdna-judgment-dl">
                                    {j.method && (
                                      <div>
                                        <dt>{t("kdnaStudio.methodLabel")}</dt>
                                        <dd>{j.method}</dd>
                                      </div>
                                    )}
                                    {j.reasons.length > 0 && (
                                      <div>
                                        <dt>{t("kdnaStudio.reasonsLabel")}</dt>
                                        <dd>{j.reasons.join("；")}</dd>
                                      </div>
                                    )}
                                    {j.applies_when && (
                                      <div>
                                        <dt>{t("kdnaStudio.appliesWhenLabel")}</dt>
                                        <dd>{j.applies_when}</dd>
                                      </div>
                                    )}
                                    {j.boundaries && (
                                      <div>
                                        <dt>{t("kdnaStudio.boundariesLabel")}</dt>
                                        <dd>{j.boundaries}</dd>
                                      </div>
                                    )}
                                    {j.exceptions.length > 0 && (
                                      <div>
                                        <dt>{t("kdnaStudio.exceptionsLabel")}</dt>
                                        <dd>{j.exceptions.join("；")}</dd>
                                      </div>
                                    )}
                                    {j.misuse.length > 0 && (
                                      <div>
                                        <dt>{t("kdnaStudio.misuseLabel")}</dt>
                                        <dd>{j.misuse.join("；")}</dd>
                                      </div>
                                    )}
                                    {j.example && (
                                      <div>
                                        <dt>{t("kdnaStudio.exampleLabel")}</dt>
                                        <dd>
                                          {j.example.summary} — {j.example.result}
                                        </dd>
                                      </div>
                                    )}
                                    {j.source_refs.length > 0 && (
                                      <div>
                                        <dt>{t("kdnaStudio.sourceRefsLabel")}</dt>
                                        <dd className="kdna-source-ref-chips">
                                          {j.source_refs.map((ref, refIdx) => (
                                            <button
                                              key={`${ref}-${refIdx}`}
                                              type="button"
                                              className="kdna-evidence-jump-chip"
                                              onClick={() =>
                                                handleJumpToEvidence({
                                                  sourceRef: ref,
                                                  quote: j.quotes[0],
                                                  judgmentId: j.id,
                                                })
                                              }
                                              data-testid={`kdna-source-jump-${j.id}-${refIdx}`}
                                            >
                                              {ref}
                                            </button>
                                          ))}
                                        </dd>
                                      </div>
                                    )}
                                  </dl>
                                  {j.quotes.length > 0 && (
                                    <div className="kdna-judgment-quotes">
                                      {j.quotes.map((q, idx) => (
                                        <button
                                          key={idx}
                                          type="button"
                                          className="kdna-quote-jump-btn"
                                          onClick={() =>
                                            handleJumpToEvidence({
                                              quote: q,
                                              sourceRef: j.source_refs[0],
                                              judgmentId: j.id,
                                            })
                                          }
                                          data-testid={`kdna-quote-jump-${j.id}-${idx}`}
                                        >
                                          <blockquote>{q}</blockquote>
                                          <small>{t("kdnaStudio.jumpToEvidence")}</small>
                                        </button>
                                      ))}
                                    </div>
                                  )}
                                </details>
                              )}

                              <footer className="kdna-judgment-actions">
                                <button
                                  type="button"
                                  className={`kdna-adoption-btn${isAdopted ? " is-active" : ""}`}
                                  disabled={busy}
                                  onClick={() =>
                                    void handleAdoptionToggle(j, isAdopted ? "pending" : adoptTarget)
                                  }
                                  data-testid={`kdna-adopt-${j.id}`}
                                >
                                  {isAdopted ? t("kdnaStudio.adoptedBadge") : t("kdnaStudio.adoptAction")}
                                </button>
                                <button
                                  type="button"
                                  className="kdna-adoption-btn"
                                  disabled={busy}
                                  onClick={() => setEditor(toEditorState(j))}
                                  data-testid={`kdna-edit-${j.id}`}
                                >
                                  <Icon name="pencil" size={12} />
                                  {t("kdnaStudio.reviseInlineAction")}
                                </button>
                                <button
                                  type="button"
                                  className={`kdna-adoption-btn${isSetAside ? " is-muted-active" : ""}`}
                                  disabled={busy}
                                  onClick={() =>
                                    void handleAdoptionToggle(j, isSetAside ? "pending" : "set_aside")
                                  }
                                  data-testid={`kdna-set-aside-${j.id}`}
                                >
                                  {isSetAside
                                    ? t("kdnaStudio.restoreAction")
                                    : t("kdnaStudio.setAsideAction")}
                                </button>
                                <button
                                  type="button"
                                  className="kdna-studio-text-button"
                                  onClick={() => {
                                    setFocusedJudgmentId(j.id);
                                    setLeftTab("chat");
                                    setMobilePane("conversation");
                                    composerInputRef.current?.focus();
                                  }}
                                >
                                  <Icon name="chat" size={12} />
                                  {t("kdnaStudio.discussThis")}
                                </button>
                                {(j.quotes.length > 0 || j.source_refs.length > 0) && (
                                  <button
                                    type="button"
                                    className="kdna-studio-text-button"
                                    onClick={() =>
                                      handleJumpToEvidence({
                                        quote: j.quotes[0],
                                        sourceRef: j.source_refs[0],
                                        judgmentId: j.id,
                                      })
                                    }
                                    data-testid={`kdna-evidence-jump-${j.id}`}
                                  >
                                    <Icon name="quote" size={12} />
                                    {t("kdnaStudio.jumpToEvidence")}
                                  </button>
                                )}
                              </footer>
                            </article>
                          );
                        };

                        return (
                          <div className="kdna-judgment-cards" data-testid="kdna-judgment-list">
                            {hasTriageSplit ? (
                              <>
                                {needsDecisionList.length > 0 && (
                                  <section
                                    className="kdna-triage-group is-needs-decision"
                                    data-testid="kdna-triage-needs-decision"
                                  >
                                    <h4 className="kdna-triage-group-heading">
                                      {t("kdnaStudio.triageNeedsDecisionTitle", {
                                        count: needsDecisionList.length,
                                      })}
                                    </h4>
                                    {needsDecisionList.map(renderJudgmentCard)}
                                  </section>
                                )}
                                {readyList.length > 0 && (
                                  <section
                                    className="kdna-triage-group is-ready"
                                    data-testid="kdna-triage-ready"
                                  >
                                    <h4 className="kdna-triage-group-heading">
                                      {t("kdnaStudio.triageReadyTitle", {
                                        count: readyList.length,
                                      })}
                                    </h4>
                                    {readyList.map(renderJudgmentCard)}
                                  </section>
                                )}
                              </>
                            ) : (
                              filteredJudgments.map(renderJudgmentCard)
                            )}
                          </div>
                        );
                      })()
                    )}
                  </div>

                  {/* Sticky Publish Footer — always reachable even with 40+ judgments */}
                  <div className="kdna-studio-sticky-footer" data-testid="kdna-sticky-publish-bar">
                    <span className="kdna-sticky-summary">
                      {t("kdnaStudio.stickyPublishSummary", {
                        adopted: stats.adopted,
                        total: stats.total,
                      })}
                    </span>
                    <button
                      type="button"
                      className="kdna-studio-primary"
                      onClick={() => openOverlay("save")}
                      data-testid="kdna-sticky-publish-btn"
                    >
                      {t(
                        isRevisionSession
                          ? "kdnaStudio.stickyReviseCta"
                          : "kdnaStudio.stickyPublishCta",
                      )}
                      <Icon name="chevronRight" size={15} />
                    </button>
                  </div>
                </>
              ) : rightTab === "sandbox" ? (
                <HealthMeterAndSandboxPane
                  session={session}
                  initialHealthMetrics={previewHealthMetrics}
                  onSessionChange={onSessionChange}
                />
              ) : (
                renderLivePreviewPane()
              )}
            </div>
          )}
        </aside>

        {/* ── THIRD PANE (Desktop 3-Pane Co-Creation Workbench): Live Reader + 4-Metric Health + Sandbox A/B ── */}
        {threePane && (
          <aside
            className="kdna-studio-workbench-right"
            aria-label={t("kdnaStudio.paneHealthSandbox")}
            data-testid="kdna-workbench-col-right"
          >
            <div className="kdna-studio-right-tabs" role="tablist">
              <button
                type="button"
                role="tab"
                aria-selected={thirdPaneTab === "health"}
                onClick={() => setThirdPaneTab("health")}
                data-testid="kdna-right3-tab-health"
              >
                <Icon name="shield" size={14} />
                <span>{t("kdnaStudio.paneHealthSandbox")}</span>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={thirdPaneTab === "preview"}
                onClick={() => setThirdPaneTab("preview")}
                data-testid="kdna-right3-tab-preview"
              >
                <Icon name="file" size={14} />
                <span>{t("kdnaStudio.panePreview")}</span>
              </button>
            </div>
            {thirdPaneTab === "health" ? (
              <HealthMeterAndSandboxPane
                session={session}
                initialHealthMetrics={previewHealthMetrics}
                onSessionChange={onSessionChange}
                compact
              />
            ) : (
              renderLivePreviewPane()
            )}
          </aside>
        )}
      </div>
    </section>
  );
}
