import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import type { LibraryAssetEntry } from "../api";
import {
  addStudioJudgment,
  addStudioMaterial,
  authorizeStudioResearch,
  deleteStudioMaterial,
  getStudioSession,
  patchStudioJudgment,
  patchStudioSession,
  previewStudioKdna,
  publishStudioSession,
  sendStudioTurn,
  subscribeStudioEvents,
  uploadStudioMaterialFiles,
  type PublishStudioRequest,
} from "../api/creationStudio";
import type { ReaderSource } from "../kdna-reader-core";
import { Icon } from "./Icon";
import { KdnaReaderHost } from "./KdnaEmbeddedReader";
import { KdnaRealSavePanel } from "./KdnaRealSavePanel";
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
  StudioJudgment,
  StudioPreviewDiagnostic,
  StudioPublishResult,
  StudioToolEvent,
} from "./KdnaStudioTypes";

type RightTab = "draft" | "preview";
type SideOverlay = "none" | "materials" | "save";
type JudgmentFilter = "all" | "adopted" | "pending" | "set_aside";
type MaterialInputTab = "paste" | "local_paths" | "obsidian" | "feishu" | "web";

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

export function KdnaStudio({
  active,
  session,
  onSessionChange,
  onPublished,
  onReadReal,
  previewReadSourceOverride,
}: KdnaStudioProps) {
  const { t } = useTranslation();

  // Pane / tab / overlay state
  const [mobilePane, setMobilePane] = useState<"conversation" | "draft" | "preview">("conversation");
  const [rightTab, setRightTab] = useState<RightTab>("draft");
  const [overlay, setOverlay] = useState<SideOverlay>("none");
  const [savePanelStarted, setSavePanelStarted] = useState(false);

  // Co-authoring conversation state
  const [composerText, setComposerText] = useState("");
  const [focusedJudgmentId, setFocusedJudgmentId] = useState<string>("");
  const [sendingTurn, setSendingTurn] = useState(false);
  const [turnError, setTurnError] = useState<{ code?: string; message: string } | null>(null);
  const [streamingText, setStreamingText] = useState("");
  const [liveToolEvents, setLiveToolEvents] = useState<StudioToolEvent[]>([]);

  // Dilemma card state
  const [selectedChoice, setSelectedChoice] = useState<"A" | "B" | "neither" | "">("");
  const [rationaleText, setRationaleText] = useState("");
  const [submittingCard, setSubmittingCard] = useState(false);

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

  // Reset pending choice whenever a new dilemma card arrives
  useEffect(() => {
    setSelectedChoice("");
    setRationaleText("");
  }, [session.pending_question_card?.question_id]);

  // Subscribe to real-time `/ws/events` streaming for this draft
  useEffect(() => {
    if (!active || !session.draft_id) return;
    return subscribeStudioEvents(session.draft_id, {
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
      onQuestionCard: ({ card }) => {
        onSessionChange({
          ...sessionRef.current,
          pending_question_card: card,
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
      onDraftUpdated: () => {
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
  }, [session.messages.length, streamingText, session.pending_question_card?.question_id]);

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
      nonce: seq,
    });
  }, [t]);

  useEffect(() => {
    if (rightTab === "preview" && overlay === "none") {
      void loadLivePreview();
    }
  }, [rightTab, overlay, session.updated_at, loadLivePreview]);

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

  const handleSendMessage = async (retryText?: string) => {
    const text = (retryText ?? composerText).trim();
    if (!text || sendingTurn) return;
    setSendingTurn(true);
    setTurnError(null);
    setStreamingText("");
    setLiveToolEvents([]);
    if (!retryText) setComposerText("");
    try {
      const res = await sendStudioTurn(session.draft_id, {
        message: text,
        ...(focusedJudgmentId ? { focused_judgment_id: focusedJudgmentId } : {}),
      });
      if (res.session) onSessionChange(res.session);
      if (!res.ok) {
        setTurnError({
          code: res.code || res.error,
          message:
            res.code === "no_llm_configured" || res.error === "no_llm_configured"
              ? t("kdnaStudio.composerModelUnavailable")
              : res.error || t("kdnaStudio.composerTurnFailed"),
        });
      } else {
        setFocusedJudgmentId("");
      }
    } finally {
      setSendingTurn(false);
      setStreamingText("");
    }
  };

  const handleAnswerDilemma = async (event: FormEvent) => {
    event.preventDefault();
    const card = session.pending_question_card;
    if (!card || !selectedChoice || submittingCard) return;
    setSubmittingCard(true);
    setTurnError(null);
    setStreamingText("");
    setLiveToolEvents([]);
    try {
      const res = await sendStudioTurn(session.draft_id, {
        answer_card: {
          question_id: card.question_id,
          choice: selectedChoice,
          ...(rationaleText.trim() ? { rationale: rationaleText.trim() } : {}),
        },
      });
      if (res.session) onSessionChange(res.session);
      if (!res.ok) {
        setTurnError({
          code: res.code || res.error,
          message:
            res.code === "no_llm_configured" || res.error === "no_llm_configured"
              ? t("kdnaStudio.composerModelUnavailable")
              : res.error || t("kdnaStudio.composerTurnFailed"),
        });
      } else {
        setSelectedChoice("");
        setRationaleText("");
      }
    } finally {
      setSubmittingCard(false);
      setStreamingText("");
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

  return (
    <section
      className="kdna-studio"
      data-testid="kdna-studio"
      data-pane={mobilePane}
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
            <Icon name="book" size={15} />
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
            {session.messages.length === 0 && !session.pending_question_card && !needsResearchAuthorization && (
              <div className="kdna-studio-empty-chat" data-testid="kdna-studio-empty-chat">
                <Icon name="chat" size={20} />
                <p>{t("kdnaStudio.emptyConversation")}</p>
              </div>
            )}

            {/* Real conversation turns: distinct "我说过的话" vs "AI 整理的判断" */}
            <div className="kdna-studio-messages" data-testid="kdna-studio-messages">
              {session.messages.map((msg) => {
                const isUser = msg.role === "user";
                const isSystem = msg.role === "system";
                return (
                  <article
                    key={msg.id}
                    className={`kdna-studio-msg is-${msg.role}`}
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
                    <p className="kdna-studio-msg-body">{msg.text}</p>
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
              {(sendingTurn || submittingCard || streamingText || liveToolEvents.length > 0) && (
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

            {/* Interactive A/B/neither Dilemma Card */}
            {session.pending_question_card && (
              <form
                className="kdna-dilemma-card"
                data-testid="kdna-dilemma-card"
                onSubmit={(e) => void handleAnswerDilemma(e)}
              >
                <div className="kdna-dilemma-head">
                  <span className="kdna-dilemma-eyebrow">{t("kdnaStudio.dilemmaTitle")}</span>
                  {session.pending_question_card.k05_scope_only && (
                    <span className="kdna-dilemma-k05">{t("kdnaStudio.dilemmaK05Tag")}</span>
                  )}
                </div>
                <h3 className="kdna-dilemma-prompt">{session.pending_question_card.prompt}</h3>
                {session.pending_question_card.context && (
                  <p className="kdna-dilemma-context">{session.pending_question_card.context}</p>
                )}
                {session.pending_question_card.source_quotes &&
                  session.pending_question_card.source_quotes.length > 0 && (
                    <div className="kdna-studio-source-pair">
                      {session.pending_question_card.source_quotes.map((q, idx) => (
                        <blockquote key={idx}>
                          {q.label && <small>{q.label}</small>}
                          <p>{q.text}</p>
                        </blockquote>
                      ))}
                    </div>
                  )}
                <div className="kdna-studio-choices" role="radiogroup" aria-label={session.pending_question_card.prompt}>
                  {(
                    [
                      {
                        key: "A" as const,
                        label: session.pending_question_card.option_a.label,
                        desc: session.pending_question_card.option_a.description,
                      },
                      {
                        key: "B" as const,
                        label: session.pending_question_card.option_b.label,
                        desc: session.pending_question_card.option_b.description,
                      },
                      {
                        key: "neither" as const,
                        label:
                          session.pending_question_card.neither_label || t("kdnaStudio.dilemmaNeither"),
                        desc: undefined,
                      },
                    ] as const
                  ).map((opt) => (
                    <label
                      key={opt.key}
                      className={selectedChoice === opt.key ? "is-selected" : ""}
                      data-testid={`kdna-dilemma-option-${opt.key}`}
                    >
                      <input
                        type="radio"
                        name={`dilemma-${session.pending_question_card!.question_id}`}
                        value={opt.key}
                        checked={selectedChoice === opt.key}
                        onChange={() => setSelectedChoice(opt.key)}
                      />
                      <span className="kdna-studio-option-letter">
                        {opt.key === "neither" ? "…" : opt.key}
                      </span>
                      <span>
                        <strong>{opt.label}</strong>
                        {opt.desc && <small>{opt.desc}</small>}
                      </span>
                    </label>
                  ))}
                </div>
                {session.pending_question_card.allow_rationale && (
                  <label className="kdna-studio-field">
                    <span>{t("kdnaStudio.dilemmaRationaleLabel")}</span>
                    <textarea
                      rows={2}
                      value={rationaleText}
                      placeholder={t("kdnaStudio.dilemmaRationalePlaceholder")}
                      onChange={(e) => setRationaleText(e.target.value)}
                      data-testid="kdna-dilemma-rationale"
                    />
                  </label>
                )}
                <button
                  type="submit"
                  className="kdna-studio-primary"
                  disabled={!selectedChoice || submittingCard}
                  data-testid="kdna-dilemma-submit"
                >
                  {submittingCard ? t("kdnaStudio.dilemmaSubmitting") : t("kdnaStudio.dilemmaSubmit")}
                  <Icon name="chevronRight" size={15} />
                </button>
              </form>
            )}

            {/* Turn error banner (e.g. no_llm_configured) */}
            {turnError && (
              <div className="kdna-studio-turn-error" role="alert" data-testid="kdna-turn-error">
                <p>{turnError.message}</p>
                {turnError.code !== "no_llm_configured" && (
                  <button
                    type="button"
                    className="kdna-studio-secondary"
                    onClick={() => setTurnError(null)}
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
                disabled={sendingTurn}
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
                  disabled={!composerText.trim() || sendingTurn}
                  data-testid="kdna-studio-send-btn"
                >
                  {sendingTurn ? t("kdnaStudio.composerSending") : t("kdnaStudio.composerSend")}
                  <Icon name="chevronRight" size={14} />
                </button>
              </div>
            </form>
          </div>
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
                      <Icon name={mat.origin === "web" ? "globe" : "file"} size={18} />
                      <span>
                        <strong>{mat.title}</strong>
                        <small>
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
            /* Main 2-Tab Right Pane: Draft & Review | Live 3D & Reader Preview */
            <div className="kdna-studio-right-shell">
              <div className="kdna-studio-right-tabs" role="tablist">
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
                <button
                  type="button"
                  role="tab"
                  aria-selected={rightTab === "preview"}
                  onClick={() => setRightTab("preview")}
                  data-testid="kdna-tab-preview"
                >
                  <Icon name="book" size={14} />
                  <span>{t("kdnaStudio.panePreview")}</span>
                </button>
              </div>

              {rightTab === "draft" ? (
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
                      <div className="kdna-judgment-cards" data-testid="kdna-judgment-list">
                        {filteredJudgments.map((j) => {
                          const isAdopted = j.adoption === "personal" || j.adoption === "research";
                          const isSetAside = j.adoption === "set_aside";
                          const busy = updatingJudgmentId === j.id;
                          return (
                            <article
                              key={j.id}
                              className={`kdna-judgment-card${isAdopted ? " is-adopted" : ""}${isSetAside ? " is-set-aside" : ""}`}
                              data-testid={`kdna-judgment-card-${j.id}`}
                              data-adoption={j.adoption}
                            >
                              <header className="kdna-judgment-card-head">
                                <h3 className="kdna-judgment-focus">{j.focus || j.id}</h3>
                                <div className="kdna-judgment-badges">
                                  <span className="kdna-origin-badge">{t(originLabelKey(j.origin))}</span>
                                  {j.quote_verified ? (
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

                              <p className="kdna-judgment-statement">{j.statement}</p>

                              {(j.method ||
                                j.reasons.length > 0 ||
                                j.applies_when ||
                                j.boundaries ||
                                j.exceptions.length > 0 ||
                                j.misuse.length > 0 ||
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
                                    {j.source_refs.length > 0 && (
                                      <div>
                                        <dt>{t("kdnaStudio.sourceRefsLabel")}</dt>
                                        <dd>{j.source_refs.join(" · ")}</dd>
                                      </div>
                                    )}
                                  </dl>
                                  {j.quotes.length > 0 && (
                                    <div className="kdna-judgment-quotes">
                                      {j.quotes.map((q, idx) => (
                                        <blockquote key={idx}>{q}</blockquote>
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
                                    setMobilePane("conversation");
                                    composerInputRef.current?.focus();
                                  }}
                                >
                                  <Icon name="chat" size={12} />
                                  {t("kdnaStudio.discussThis")}
                                </button>
                              </footer>
                            </article>
                          );
                        })}
                      </div>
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
              ) : (
                /* Tab 2: Live 3D & Embedded Reader Preview */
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
                        active={active && rightTab === "preview" && overlay === "none"}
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
              )}
            </div>
          )}
        </aside>
      </div>
    </section>
  );
}
