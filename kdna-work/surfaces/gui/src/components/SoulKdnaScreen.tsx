import { useCallback, useEffect, useId, useMemo, useRef, useState, type ChangeEvent } from "react";
import { useTranslation } from "react-i18next";
import { Icon } from "./Icon";
import { claimKdnaDialog, decodeBase64ToBytes, isTauri, saveKdnaOriginal, startWindowDrag } from "../tauri";
import { sanitizeReaderFileName, type ExternalReaderOpenInput } from "./KdnaEmbeddedReader/kdnaReaderTypes";
import {
  authenticateOsUser,
  bootstrapSoul,
  confirmSoulCandidate,
  deleteSoulCorpusJob,
  deleteSoulJudgment,
  deleteSoulTopic,
  forkExportSoul,
  getSoulStatus,
  growSoulCorpus,
  growSoulCorpusNextChunk,
  ignoreSoulCandidate,
  mineSoulConversations,
  mineSoulNotes,
  normalizeSoulStatus,
  readSoulRawBytes,
  snoozeSoulCandidate,
  soulAccessErrorKey,
  undoSoulCandidate,
  unlockSoul,
  updateSoulSettings,
  type SoulCandidate,
  type SoulConfirmCandidateRequest,
  type SoulForkExportResponse,
  type SoulImportApplyResponse,
  type SoulJudgment,
  type SoulMineResponse,
  type SoulStatus,
  type SoulTopic,
} from "../api/soulMemoryNotes";
import { SoulImportMergeModal, readFileToBase64 } from "./SoulImportMergeModal";
import "./KdnaEmbeddedReader/kdnaReaderSurface.css";
import "./SoulKdnaScreen.css";

export interface SoulKdnaScreenProps {
  active?: boolean;
  reviewOnly?: boolean;
  initialTopicId?: string | null;
  initialTopicKey?: number;
  onBack?: () => void;
  onOpenInReader?: (file: ExternalReaderOpenInput) => void;
  onOpenLocalKdna?: () => void;
  onStatusChanged?: (status: SoulStatus) => void;
}

type TrinityTab = "grow" | "confirm" | "read";
type CorpusSourceTab = "file" | "paste" | "url";

async function triggerForkDownload(bytesB64: string, filename: string): Promise<boolean> {
  if (isTauri()) {
    const res = await saveKdnaOriginal(bytesB64, filename);
    return Boolean(res?.saved);
  }
  const bytes = decodeBase64ToBytes(bytesB64);
  const copy = new Uint8Array(bytes.byteLength);
  copy.set(bytes);
  const blob = new Blob([copy.buffer], { type: "application/octet-stream" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  return true;
}

type ConfirmDeleteState =
  | { kind: "topic"; topic: SoulTopic }
  | { kind: "judgment"; topic: SoulTopic; judgment: SoulJudgment };

interface UndoDismissState {
  candidateId: string;
}

function signalKindLabelKey(kind?: string): string {
  switch (kind) {
    case "correction":
      return "soulScreen.signalCorrection";
    case "explicit_endorsement":
      return "soulScreen.signalExplicitEndorsement";
    case "authored_corpus":
      return "soulScreen.signalAuthoredCorpus";
    default:
      return "soulScreen.signalDirectExpression";
  }
}

/**
 * Terminal-Sovereign Soul KDNA Screen — Trinity UX (`Grow · Confirm · Read`).
 *
 * STRICT COGNITIVE MIRROR INVARIANT:
 * - Zero manual topic/judgment creation forms.
 * - Anti-Barnum Calibration Deck surfaces grounded user quotes with 1-tap Confirm,
 *   contextual pre-generated boundary chips, 8s Undo on dismiss, and Snooze.
 * - Explicit 3 Growth Sources + Explicit Authorized Cross-Device Semantic Diff Merge.
 * - Searchable Read-Only Soul Book with chat citation highlight & confirmation-gated revoke.
 */
export function SoulKdnaScreen({
  active = true,
  reviewOnly = false,
  initialTopicId = null,
  initialTopicKey = 0,
  onBack,
  onOpenInReader,
  onOpenLocalKdna,
  onStatusChanged,
}: SoulKdnaScreenProps) {
  const { t, i18n } = useTranslation();

  const [status, setStatus] = useState<SoulStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [accessPending, setAccessPending] = useState(false);
  const [accessError, setAccessError] = useState<string | null>(null);
  const [legacyKeyAvailable, setLegacyKeyAvailable] = useState(false);
  const statusRequest = useRef(0);
  const accessRequest = useRef(false);
  const accessRevoked = useRef(false);
  const accessHelpId = useId();
  const surfaceRef = useRef<HTMLDivElement>(null);
  const focusAccessResult = useRef(false);
  const onStatusChangedRef = useRef(onStatusChanged);
  onStatusChangedRef.current = onStatusChanged;
  const soulReady = status?.initialized && !status.locked;
  const [openingReader, setOpeningReader] = useState(false);

  // Trinity navigation & highlight state
  const [activeTab, setActiveTab] = useState<TrinityTab>(initialTopicId ? "read" : "confirm");
  const userPickedTabRef = useRef(Boolean(initialTopicId));
  const [highlightedTopicId, setHighlightedTopicId] = useState<string | null>(initialTopicId);
  const lastInitialTopicKeyRef = useRef(initialTopicKey);

  // Terminal label inline rename
  const [editingLabel, setEditingLabel] = useState(false);
  const [labelDraft, setLabelDraft] = useState("");

  // Calibration Deck state
  const [deckViewMode, setDeckViewMode] = useState<"deck" | "list">("deck");
  const [deckIndex, setDeckIndex] = useState(0);
  const [showSnoozed, setShowSnoozed] = useState(false);
  const [refiningId, setRefiningId] = useState<string | null>(null);
  const [selectedBoundaries, setSelectedBoundaries] = useState<string[]>([]);
  const [customBoundary, setCustomBoundary] = useState("");
  const [undoToast, setUndoToast] = useState<UndoDismissState | null>(null);
  const undoTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Growth tab state
  const [corpusTab, setCorpusTab] = useState<CorpusSourceTab>("file");
  const [corpusTitle, setCorpusTitle] = useState("");
  const [corpusFile, setCorpusFile] = useState<File | null>(null);
  const [corpusPasteText, setCorpusPasteText] = useState("");
  const [corpusUrl, setCorpusUrl] = useState("");
  const [corpusBusy, setCorpusBusy] = useState(false);
  const [corpusChunkBusyId, setCorpusChunkBusyId] = useState<string | null>(null);
  const [corpusSummaryCount, setCorpusSummaryCount] = useState<number | null>(null);
  const [mineNotesBusy, setMineNotesBusy] = useState(false);
  const [mineNotesResult, setMineNotesResult] = useState<SoulMineResponse | null>(null);
  const [mineConvBusy, setMineConvBusy] = useState(false);
  const [mineConvResult, setMineConvResult] = useState<SoulMineResponse | null>(null);
  const corpusFileInputRef = useRef<HTMLInputElement | null>(null);

  // Read tab search
  const [readQuery, setReadQuery] = useState("");

  // Overflow menu & sub-modals
  const [menuOpen, setMenuOpen] = useState(false);
  const [techModalOpen, setTechModalOpen] = useState(false);
  const [importModalOpen, setImportModalOpen] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState<ConfirmDeleteState | null>(null);
  const [deleting, setDeleting] = useState(false);
  const menuWrapRef = useRef<HTMLDivElement>(null);

  // 3-Step Fork Export Modal state
  const [forkOpen, setForkOpen] = useState(false);
  const [forkStep, setForkStep] = useState<1 | 2 | 3>(1);
  const [forkRiskAccepted, setForkRiskAccepted] = useState(false);
  const [forkPassphrase, setForkPassphrase] = useState("");
  const [forkPassphraseConfirm, setForkPassphraseConfirm] = useState("");
  const [forkBusy, setForkBusy] = useState(false);
  const [forkError, setForkError] = useState<string | null>(null);
  const [forkNeedsFallback, setForkNeedsFallback] = useState(false);
  const [forkLocalPassphrase, setForkLocalPassphrase] = useState("");
  const [forkResult, setForkResult] = useState<SoulForkExportResponse | null>(null);

  const clearUndoTimer = useCallback(() => {
    if (undoTimerRef.current !== null) {
      clearTimeout(undoTimerRef.current);
      undoTimerRef.current = null;
    }
  }, []);

  useEffect(() => () => {
    clearUndoTimer();
    statusRequest.current += 1;
  }, [clearUndoTimer]);

  useEffect(() => {
    if (active && (soulReady || status?.locked) && focusAccessResult.current) {
      focusAccessResult.current = false;
      surfaceRef.current?.focus();
    }
  }, [active, soulReady, status?.locked]);

  // Apply external jump-to-topic requests (e.g., clicking a Soul citation from Chat)
  useEffect(() => {
    if (initialTopicId && (initialTopicKey !== lastInitialTopicKeyRef.current || highlightedTopicId !== initialTopicId)) {
      lastInitialTopicKeyRef.current = initialTopicKey;
      setHighlightedTopicId(initialTopicId);
      setActiveTab("read");
      setReadQuery("");
      userPickedTabRef.current = true;
    }
  }, [initialTopicId, initialTopicKey, highlightedTopicId]);

  const selectSmartDefaultTab = useCallback((res: SoulStatus) => {
    if (reviewOnly || userPickedTabRef.current) return;
    const pendingCount = res.candidates.filter((c) => c.status !== "snoozed").length;
    if (pendingCount > 0) {
      setActiveTab("confirm");
    } else if (res.topics.length > 0) {
      setActiveTab("read");
    } else {
      setActiveTab("grow");
    }
  }, [reviewOnly]);

  const load = useCallback(async () => {
    if (accessRequest.current) return;
    const request = ++statusRequest.current;
    setLoading(true);
    try {
      const res = await getSoulStatus();
      if (request !== statusRequest.current) return;
      if (res.ok) {
        accessRevoked.current = res.locked;
        setStatus(res);
        setError(null);
        if (res.initialized && !res.locked) selectSmartDefaultTab(res);
        onStatusChangedRef.current?.(res);
      } else {
        setError(t("soulScreen.loadFailed"));
      }
    } catch {
      if (request === statusRequest.current) setError(t("soulScreen.loadFailed"));
    } finally {
      if (request === statusRequest.current) setLoading(false);
    }
  }, [selectSmartDefaultTab, t]);

  useEffect(() => {
    if (active) void load();
  }, [active, load]);

  useEffect(() => {
    const onRefresh = () => {
      if (active) void load();
    };
    window.addEventListener("coworker:soul-candidates-updated", onRefresh);
    return () => window.removeEventListener("coworker:soul-candidates-updated", onRefresh);
  }, [active, load]);

  useEffect(() => {
    if (!menuOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (menuWrapRef.current && !menuWrapRef.current.contains(event.target as Node)) {
        setMenuOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMenuOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [menuOpen]);

  // Scroll highlighted topic into view when Read tab renders
  useEffect(() => {
    if (activeTab !== "read" || !highlightedTopicId) return;
    const nodes = document.querySelectorAll("[data-topic-id]");
    for (const node of Array.from(nodes)) {
      if (node.getAttribute("data-topic-id") === highlightedTopicId) {
        if (typeof (node as HTMLElement).scrollIntoView === "function") {
          (node as HTMLElement).scrollIntoView({ behavior: "smooth", block: "center" });
        }
        break;
      }
    }
  }, [activeTab, highlightedTopicId, status]);

  const applyReturnedStatus = useCallback(
    (next?: SoulStatus) => {
      if (next?.ok && (!accessRevoked.current || next.locked)) {
        accessRevoked.current = next.locked;
        setStatus(next);
        onStatusChangedRef.current?.(next);
        return true;
      }
      return false;
    },
    [],
  );

  const recoverLockedSoul = (code?: string) => {
    if (code !== "SOUL_LOCKED") return false;
    if (accessRevoked.current && accessRequest.current) return true;
    // Discard any status read in flight when the sidecar refused this action.
    statusRequest.current += 1;
    setLoading(false);
    setLegacyKeyAvailable(false);
    setAccessError(t("soulScreen.accessLocked"));
    setError(null);
    setNotice(null);
    setEditingLabel(false);
    setMenuOpen(false);
    setTechModalOpen(false);
    setConfirmDelete(null);
    setImportModalOpen(false);
    resetForkModal();
    focusAccessResult.current = true;
    applyReturnedStatus(normalizeSoulStatus({ initialized: true, locked: true }, true));
    return true;
  };

  const reportSoulFailure = (
    result: { code?: string; error?: string },
    fallback = "soulScreen.actionFailed",
    showError = setError,
  ) => {
    if (!recoverLockedSoul(result.code)) showError(result.error || t(fallback));
  };

  const switchTab = (tab: TrinityTab) => {
    userPickedTabRef.current = true;
    setActiveTab(tab);
  };

  const handleSoulAccess = async (legacyKey = false) => {
    if (!active || !status || soulReady || accessRequest.current || importModalOpen) return;
    if (legacyKey && (!status.locked || !legacyKeyAvailable)) return;
    const wantsUnlock = status.locked;
    const fallbackError = wantsUnlock ? "soulScreen.unlockFailed" : "soulScreen.bootstrapFailed";
    const request = ++statusRequest.current;
    accessRequest.current = true;
    setAccessPending(true);
    setLoading(false);
    setAccessError(null);
    setError(null);
    setNotice(null);
    try {
      const res = wantsUnlock ? await unlockSoul(legacyKey) : await bootstrapSoul();
      if (request !== statusRequest.current) return;
      let next = res.status;
      if ((res.ok && !next) || (!wantsUnlock && res.code === "SOUL_LOCKED" && !next?.locked)) {
        next = await getSoulStatus().catch(() => undefined);
      }
      if (request !== statusRequest.current) return;
      if (!res.ok || !next?.ok || !next.initialized || next.locked) {
        if (next?.locked) applyReturnedStatus(next);
        if (res.code === "SOUL_LEGACY_KEY_AVAILABLE") setLegacyKeyAvailable(true);
        setAccessError(t(soulAccessErrorKey(res.code) || fallbackError));
        return;
      }
      focusAccessResult.current = true;
      setLegacyKeyAvailable(false);
      accessRevoked.current = false;
      applyReturnedStatus(next);
      selectSmartDefaultTab(next);
      if (!wantsUnlock) setNotice(t("soulScreen.bootstrapSuccess"));
    } catch {
      if (request === statusRequest.current) setAccessError(t(fallbackError));
    } finally {
      accessRequest.current = false;
      if (request === statusRequest.current) setAccessPending(false);
    }
  };

  const handleSaveTerminalLabel = async () => {
    const trimmed = labelDraft.trim();
    if (!trimmed || busyId) return;
    setBusyId("terminal-label");
    setError(null);
    try {
      const res = await updateSoulSettings({ terminal_label: trimmed });
      if (!res.ok) {
        reportSoulFailure(res);
        return;
      }
      if (!applyReturnedStatus(res.status)) {
        setStatus((prev) => (prev ? { ...prev, terminal_label: trimmed } : prev));
      }
      setEditingLabel(false);
      setNotice(t("soulScreen.terminalLabelSaved"));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("soulScreen.actionFailed"));
    } finally {
      setBusyId(null);
    }
  };

  const handleConfirmCandidate = async (candidateId: string, payload?: SoulConfirmCandidateRequest) => {
    if (busyId) return;
    setBusyId(candidateId);
    setError(null);
    setNotice(null);
    try {
      const res = await confirmSoulCandidate(candidateId, payload);
      if (!res.ok) {
        reportSoulFailure(res);
        return;
      }
      if (refiningId === candidateId) {
        setRefiningId(null);
        setSelectedBoundaries([]);
        setCustomBoundary("");
      }
      if (!applyReturnedStatus(res.status)) await load();
      setNotice(t("soulScreen.confirmedNotice"));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("soulScreen.actionFailed"));
    } finally {
      setBusyId(null);
    }
  };

  const handleIgnoreCandidate = async (candidateId: string) => {
    if (busyId) return;
    setBusyId(candidateId);
    setError(null);
    setNotice(null);
    try {
      const res = await ignoreSoulCandidate(candidateId);
      if (!res.ok) {
        reportSoulFailure(res);
        return;
      }
      if (refiningId === candidateId) {
        setRefiningId(null);
        setSelectedBoundaries([]);
        setCustomBoundary("");
      }
      if (!applyReturnedStatus(res.status)) await load();
      clearUndoTimer();
      setUndoToast({ candidateId });
      undoTimerRef.current = setTimeout(() => {
        setUndoToast(null);
        undoTimerRef.current = null;
      }, 8000);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("soulScreen.actionFailed"));
    } finally {
      setBusyId(null);
    }
  };

  const handleUndoDismiss = async () => {
    if (!undoToast || busyId) return;
    const targetId = undoToast.candidateId;
    clearUndoTimer();
    setBusyId(targetId);
    setError(null);
    try {
      const res = await undoSoulCandidate(targetId);
      if (!res.ok) {
        reportSoulFailure(res);
        return;
      }
      setUndoToast(null);
      if (!applyReturnedStatus(res.status)) await load();
      setNotice(t("soulScreen.undoneNotice"));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("soulScreen.actionFailed"));
    } finally {
      setBusyId(null);
    }
  };

  const handleSnoozeCandidate = async (candidateId: string) => {
    if (busyId) return;
    setBusyId(candidateId);
    setError(null);
    setNotice(null);
    try {
      const res = await snoozeSoulCandidate(candidateId);
      if (!res.ok) {
        reportSoulFailure(res);
        return;
      }
      if (refiningId === candidateId) {
        setRefiningId(null);
        setSelectedBoundaries([]);
        setCustomBoundary("");
      }
      if (!applyReturnedStatus(res.status)) await load();
      setNotice(t("soulScreen.snoozedNotice"));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("soulScreen.actionFailed"));
    } finally {
      setBusyId(null);
    }
  };

  const handleToggleAutoExtract = async () => {
    if (!status || busyId) return;
    const nextValue = !status.auto_extract;
    setBusyId("settings");
    setError(null);
    try {
      const res = await updateSoulSettings({ auto_extract: nextValue });
      if (!res.ok) {
        reportSoulFailure(res);
        return;
      }
      if (!applyReturnedStatus(res.status)) {
        setStatus((prev) => (prev ? { ...prev, auto_extract: nextValue } : prev));
      }
      setNotice(nextValue ? t("soulScreen.autoExtractEnabled") : t("soulScreen.autoExtractDisabled"));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("soulScreen.actionFailed"));
    } finally {
      setBusyId(null);
      setMenuOpen(false);
    }
  };

  const handleToggleMuted = async () => {
    if (!status || busyId) return;
    const nextMuted = !status.muted;
    setBusyId("settings");
    setError(null);
    try {
      const res = await updateSoulSettings({ muted: nextMuted });
      if (!res.ok) {
        reportSoulFailure(res);
        return;
      }
      if (!applyReturnedStatus(res.status)) {
        setStatus((prev) => (prev ? { ...prev, muted: nextMuted } : prev));
      }
      setNotice(nextMuted ? t("soulScreen.mutedEnabled") : t("soulScreen.mutedDisabled"));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("soulScreen.actionFailed"));
    } finally {
      setBusyId(null);
      setMenuOpen(false);
    }
  };

  const handleOpenInReader = async () => {
    if (openingReader || !onOpenInReader) return;
    setOpeningReader(true);
    setError(null);
    try {
      const res = await readSoulRawBytes();
      if (!res.ok || !res.bytes) {
        reportSoulFailure(res, "soulScreen.openReaderFailed");
        return;
      }
      if (accessRevoked.current) return;
      onOpenInReader({
        kind: "bytes",
        fileName: res.filename || "soul.kdna",
        bytes: res.bytes,
        title: t("kdnaLibrary.real.soulAssetTitle"),
        version: res.version || status?.version,
        sha256: res.sha256,
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : t("soulScreen.openReaderFailed"));
    } finally {
      setOpeningReader(false);
    }
  };

  const handleOpenLocalKdna = async () => {
    if (onOpenLocalKdna) {
      onOpenLocalKdna();
      return;
    }
    if (isTauri() && onOpenInReader) {
      const claimed = await claimKdnaDialog();
      if (claimed.length > 0) {
        onOpenInReader({
          kind: "selection",
          selectionId: claimed[0].selectionId,
          fileName: sanitizeReaderFileName(claimed[0].fileName),
          sizeBytes: claimed[0].sizeBytes,
          sha256: claimed[0].sha256,
        });
      }
    }
  };

  const handleExecuteDelete = async () => {
    if (!confirmDelete || deleting) return;
    setDeleting(true);
    setError(null);
    setNotice(null);
    try {
      const res =
        confirmDelete.kind === "topic"
          ? await deleteSoulTopic(confirmDelete.topic.id)
          : await deleteSoulJudgment(confirmDelete.judgment.id);
      if (!res.ok) {
        reportSoulFailure(res);
        return;
      }
      setConfirmDelete(null);
      if (!applyReturnedStatus(res.status)) await load();
      setNotice(
        confirmDelete.kind === "topic"
          ? t("soulScreen.topicRemovedNotice")
          : t("soulScreen.judgmentRevokedNotice"),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : t("soulScreen.actionFailed"));
    } finally {
      setDeleting(false);
    }
  };

  // Growth: Corpus ingest
  const handleCorpusFilePick = (event: ChangeEvent<HTMLInputElement>) => {
    const picked = event.target.files?.[0] ?? null;
    setCorpusFile(picked);
    if (picked && !corpusTitle.trim()) {
      setCorpusTitle(picked.name.replace(/\.[^.]+$/, ""));
    }
    event.target.value = "";
  };

  const corpusCanSubmit =
    !corpusBusy &&
    (corpusTab === "file"
      ? Boolean(corpusFile)
      : corpusTab === "paste"
        ? corpusPasteText.trim().length > 0
        : corpusUrl.trim().length > 0);

  const handleGrowCorpusSubmit = async () => {
    if (!corpusCanSubmit) return;
    setCorpusBusy(true);
    setError(null);
    setCorpusSummaryCount(null);
    try {
      let res;
      if (corpusTab === "file" && corpusFile) {
        const contentB64 = await readFileToBase64(corpusFile);
        res = await growSoulCorpus({
          source_type: "file",
          title: corpusTitle.trim() || corpusFile.name,
          filename: corpusFile.name,
          content_b64: contentB64,
        });
      } else if (corpusTab === "paste") {
        res = await growSoulCorpus({
          source_type: "paste",
          title: corpusTitle.trim() || undefined,
          text: corpusPasteText.trim(),
        });
      } else {
        res = await growSoulCorpus({
          source_type: "url",
          title: corpusTitle.trim() || undefined,
          url: corpusUrl.trim(),
        });
      }
      if (!res.ok) {
        reportSoulFailure(res);
        return;
      }
      setCorpusTitle("");
      setCorpusFile(null);
      setCorpusPasteText("");
      setCorpusUrl("");
      setCorpusSummaryCount(res.candidates_added);
      if (!applyReturnedStatus(res.status)) await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("soulScreen.actionFailed"));
    } finally {
      setCorpusBusy(false);
    }
  };

  const handleCorpusNextChunk = async (jobId: string) => {
    if (corpusChunkBusyId) return;
    setCorpusChunkBusyId(jobId);
    setError(null);
    try {
      const res = await growSoulCorpusNextChunk(jobId);
      if (!res.ok) {
        reportSoulFailure(res);
        return;
      }
      setCorpusSummaryCount(res.candidates_added);
      if (!applyReturnedStatus(res.status)) await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("soulScreen.actionFailed"));
    } finally {
      setCorpusChunkBusyId(null);
    }
  };

  const handleDeleteCorpusJob = async (jobId: string) => {
    if (corpusChunkBusyId) return;
    setCorpusChunkBusyId(jobId);
    setError(null);
    try {
      const res = await deleteSoulCorpusJob(jobId);
      if (!res.ok) {
        reportSoulFailure(res);
        return;
      }
      if (!applyReturnedStatus(res.status)) await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("soulScreen.actionFailed"));
    } finally {
      setCorpusChunkBusyId(null);
    }
  };

  const handleMineNotes = async () => {
    if (mineNotesBusy) return;
    setMineNotesBusy(true);
    setError(null);
    try {
      const res = await mineSoulNotes();
      if (!res.ok) {
        reportSoulFailure(res);
        return;
      }
      setMineNotesResult(res);
      if (!applyReturnedStatus(res.status)) await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("soulScreen.actionFailed"));
    } finally {
      setMineNotesBusy(false);
    }
  };

  const handleMineConversations = async () => {
    if (mineConvBusy) return;
    setMineConvBusy(true);
    setError(null);
    try {
      const res = await mineSoulConversations();
      if (!res.ok) {
        reportSoulFailure(res);
        return;
      }
      setMineConvResult(res);
      if (!applyReturnedStatus(res.status)) await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("soulScreen.actionFailed"));
    } finally {
      setMineConvBusy(false);
    }
  };

  // Fork Export handlers
  const openForkModal = () => {
    setMenuOpen(false);
    setForkStep(1);
    setForkRiskAccepted(false);
    setForkPassphrase("");
    setForkPassphraseConfirm("");
    setForkBusy(false);
    setForkError(null);
    setForkNeedsFallback(false);
    setForkLocalPassphrase("");
    setForkResult(null);
    setForkOpen(true);
  };

  const resetForkModal = () => {
    setForkOpen(false);
    setForkPassphrase("");
    setForkPassphraseConfirm("");
    setForkLocalPassphrase("");
    setForkResult(null);
  };

  const closeForkModal = () => {
    if (!forkBusy) resetForkModal();
  };

  const forkStep1Valid =
    forkRiskAccepted &&
    forkPassphrase.length >= 8 &&
    forkPassphrase === forkPassphraseConfirm;

  const completeForkExport = async (payload: { os_auth_receipt?: string; local_passphrase?: string }) => {
    const res = await forkExportSoul({
      export_passphrase: forkPassphrase,
      confirmed_risk: true,
      ...payload,
    });
    if (!res.ok || !res.bytes_b64) {
      reportSoulFailure(res, "soulScreen.forkExportFailed", setForkError);
      return;
    }
    if (accessRevoked.current) return;
    setForkResult(res);
    setForkError(null);
    await triggerForkDownload(res.bytes_b64, res.filename || "soul-fork.kdna").catch(() => {});
    void load();
  };

  const handleOsAuthAndExport = async () => {
    if (forkBusy) return;
    setForkBusy(true);
    setForkError(null);
    try {
      const auth = await authenticateOsUser(t("soulScreen.forkOsAuthReason"));
      if (auth.authenticated && auth.receipt) {
        await completeForkExport({ os_auth_receipt: auth.receipt });
        return;
      }
      if (auth.fallback_required) {
        setForkNeedsFallback(true);
        setForkError(t("soulScreen.forkFallbackPrompt"));
        return;
      }
      setForkError(auth.error || t("soulScreen.forkAuthCancelled"));
    } catch (err) {
      setForkNeedsFallback(true);
      setForkError(err instanceof Error ? err.message : t("soulScreen.forkFallbackPrompt"));
    } finally {
      setForkBusy(false);
    }
  };

  const handleFallbackExport = async () => {
    if (forkBusy || !forkLocalPassphrase.trim()) return;
    setForkBusy(true);
    setForkError(null);
    try {
      await completeForkExport({ local_passphrase: forkLocalPassphrase });
    } catch (err) {
      setForkError(err instanceof Error ? err.message : t("soulScreen.forkExportFailed"));
    } finally {
      setForkBusy(false);
    }
  };

  const topics = status?.topics ?? [];
  const allCandidates = status?.candidates ?? [];
  const pendingCandidates = useMemo(
    () => allCandidates.filter((c) => c.status !== "snoozed"),
    [allCandidates],
  );
  const snoozedCandidates = useMemo(
    () => allCandidates.filter((c) => c.status === "snoozed"),
    [allCandidates],
  );
  const visibleCandidates = showSnoozed
    ? [...pendingCandidates, ...snoozedCandidates]
    : pendingCandidates;
  const clampedDeckIndex = visibleCandidates.length > 0 ? Math.min(deckIndex, visibleCandidates.length - 1) : 0;
  const currentCard = visibleCandidates[clampedDeckIndex] ?? null;

  const corpusJobs = status?.corpus_jobs ?? [];
  const exportReceipts = status?.export_receipts ?? [];
  const terminalLabel = status?.terminal_label?.trim() || t("soulScreen.defaultTerminalLabel");
  const totalSnoozed = status?.snoozed_count ?? snoozedCandidates.length;

  const filteredTopics = useMemo(() => {
    const q = readQuery.trim().toLowerCase();
    if (!q) return topics;
    return topics.filter((topic) => {
      if (topic.question.toLowerCase().includes(q)) return true;
      return topic.judgments.some(
        (j) =>
          j.statement.toLowerCase().includes(q) ||
          (j.applies_when && j.applies_when.toLowerCase().includes(q)) ||
          (j.boundary && j.boundary.toLowerCase().includes(q)) ||
          (j.rationale && j.rationale.toLowerCase().includes(q)) ||
          (j.source_quote && j.source_quote.toLowerCase().includes(q)),
      );
    });
  }, [topics, readQuery]);

  const toggleRefineFor = (cand: SoulCandidate) => {
    if (refiningId === cand.id) {
      setRefiningId(null);
      setSelectedBoundaries([]);
      setCustomBoundary("");
    } else {
      setRefiningId(cand.id);
      setSelectedBoundaries([]);
      setCustomBoundary("");
    }
  };

  const toggleBoundaryChip = (chip: string) => {
    setSelectedBoundaries((prev) =>
      prev.includes(chip) ? prev.filter((item) => item !== chip) : [...prev, chip],
    );
  };

  const renderCandidateCard = (cand: SoulCandidate) => {
    const isBusy = busyId === cand.id;
    const isRefining = refiningId === cand.id;
    const chipOptions =
      cand.suggested_boundaries && cand.suggested_boundaries.length > 0
        ? cand.suggested_boundaries
        : [
            t("soulScreen.boundaryDefault1"),
            t("soulScreen.boundaryDefault2"),
            t("soulScreen.boundaryDefault3"),
          ];
    const targetIsExisting =
      cand.target_topic_hint?.mode === "existing" || Boolean(cand.target_topic_id);
    const targetTitle = cand.target_topic_hint?.topic_title || cand.proposed_question;

    return (
      <article
        key={cand.id}
        className="soul-candidate-card"
        data-testid="soul-candidate-card"
        data-candidate-id={cand.id}
      >
        <div className="soul-candidate-pills">
          <span className="soul-badge is-signal" data-testid="soul-candidate-signal">
            {t(signalKindLabelKey(cand.signal_kind))}
          </span>
          <span className="soul-badge is-target" data-testid="soul-candidate-target-hint">
            {targetIsExisting
              ? t("soulScreen.targetExistingTopic", { title: targetTitle })
              : t("soulScreen.targetNewTopic")}
          </span>
          {cand.source_terminal && (
            <span className="soul-badge" data-testid="soul-candidate-terminal">
              {t("soulScreen.sourceTerminalTag", { terminal: cand.source_terminal })}
            </span>
          )}
        </div>

        <p className="soul-candidate-question">{cand.proposed_question}</p>
        <p className="soul-candidate-statement">{cand.proposed_statement}</p>

        {(cand.proposed_applies_when || cand.proposed_boundary || cand.proposed_rationale) && (
          <div className="soul-detail-grid">
            {cand.proposed_applies_when && (
              <div className="soul-detail-row">
                <span className="soul-detail-label">{t("soulScreen.appliesWhenLabel")}</span>
                <span>{cand.proposed_applies_when}</span>
              </div>
            )}
            {cand.proposed_boundary && (
              <div className="soul-detail-row">
                <span className="soul-detail-label">{t("soulScreen.boundaryLabel")}</span>
                <span>{cand.proposed_boundary}</span>
              </div>
            )}
            {cand.proposed_rationale && (
              <div className="soul-detail-row">
                <span className="soul-detail-label">{t("soulScreen.rationaleLabel")}</span>
                <span>{cand.proposed_rationale}</span>
              </div>
            )}
          </div>
        )}

        {cand.source_quote && (
          <div className="soul-quote-box" data-testid="soul-candidate-quote">
            <span className="soul-quote-label">{t("soulScreen.userQuoteLabel")}</span>
            <blockquote className="soul-source-quote">“{cand.source_quote}”</blockquote>
          </div>
        )}

        {cand.prior_context_excerpt && (
          <details className="soul-prior-context" data-testid="soul-prior-context-details">
            <summary data-testid="soul-prior-context-toggle">
              {t("soulScreen.priorContextSummary")}
            </summary>
            <p className="soul-prior-context-body">{cand.prior_context_excerpt}</p>
          </details>
        )}

        {isRefining && (
          <div className="soul-boundary-tray" data-testid="soul-boundary-tray">
            <p className="soul-boundary-tray-title">{t("soulScreen.boundaryTrayTitle")}</p>
            <div className="soul-chip-row">
              {chipOptions.map((chip) => {
                const selected = selectedBoundaries.includes(chip);
                return (
                  <button
                    key={chip}
                    type="button"
                    className={`soul-chip-btn${selected ? " is-selected" : ""}`}
                    aria-pressed={selected}
                    data-testid="soul-boundary-chip"
                    onClick={() => toggleBoundaryChip(chip)}
                  >
                    {chip}
                  </button>
                );
              })}
            </div>
            <input
              type="text"
              className="soul-input"
              value={customBoundary}
              placeholder={t("soulScreen.boundaryCustomPlaceholder")}
              data-testid="soul-custom-boundary-input"
              onChange={(event) => setCustomBoundary(event.target.value)}
            />
            <div className="soul-boundary-tray-actions">
              <button
                type="button"
                className="soul-btn"
                disabled={Boolean(busyId)}
                onClick={() => toggleRefineFor(cand)}
              >
                {t("common.cancel")}
              </button>
              <button
                type="button"
                className="soul-btn is-primary"
                data-testid="soul-boundary-confirm-btn"
                disabled={Boolean(busyId)}
                onClick={() =>
                  void handleConfirmCandidate(cand.id, {
                    ...(selectedBoundaries.length > 0
                      ? { selected_suggested_boundaries: selectedBoundaries }
                      : {}),
                    ...(customBoundary.trim() ? { edited_boundaries: [customBoundary.trim()] } : {}),
                    ...(cand.target_topic_hint?.topic_id || cand.target_topic_id
                      ? { target_topic_id: cand.target_topic_hint?.topic_id || cand.target_topic_id || undefined }
                      : {}),
                  })
                }
              >
                {isBusy ? t("soulScreen.confirming") : t("soulScreen.boundaryConfirmSubmit")}
              </button>
            </div>
          </div>
        )}

        <div className="soul-candidate-actions">
          <span className="soul-candidate-meta">
            {cand.source_label || t("soulScreen.candidateSourceFallback")}
          </span>
          <div className="soul-candidate-btns">
            <button
              type="button"
              className="soul-btn is-ghost"
              data-testid="soul-candidate-snooze"
              disabled={Boolean(busyId)}
              onClick={() => void handleSnoozeCandidate(cand.id)}
            >
              {t("soulScreen.snoozeAction")}
            </button>
            <button
              type="button"
              className="soul-btn"
              data-testid="soul-candidate-ignore"
              disabled={Boolean(busyId)}
              onClick={() => void handleIgnoreCandidate(cand.id)}
            >
              {t("soulScreen.ignoreAction")}
            </button>
            <button
              type="button"
              className={`soul-btn${isRefining ? " is-active-outline" : ""}`}
              data-testid="soul-candidate-refine"
              disabled={Boolean(busyId)}
              onClick={() => toggleRefineFor(cand)}
            >
              {t("soulScreen.refineBoundaryAction")}
            </button>
            <button
              type="button"
              className="soul-btn is-primary"
              data-testid="soul-candidate-confirm"
              disabled={Boolean(busyId)}
              onClick={() => void handleConfirmCandidate(cand.id)}
            >
              {isBusy ? t("soulScreen.confirming") : t("soulScreen.confirmAction")}
            </button>
          </div>
        </div>
      </article>
    );
  };

  return (
    <div ref={surfaceRef} tabIndex={-1} role="region" aria-label={t("soulScreen.title")}
      className={"soul-surface"+(reviewOnly?" soul-insight-review":"")} data-testid="soul-kdna-screen">
      {/* Unified 48px Top Bar — identical chrome grammar to Embedded Reader */}
      {!reviewOnly && <div className="kdna-reader-surface soul-topbar-surface">
        <div
          className="kdna-reader-tabbar"
          data-testid="soul-topbar"
          data-tauri-drag-region
          onPointerDown={(event) => {
            if (event.button === 0 && event.target === event.currentTarget) {
              startWindowDrag();
            }
          }}
        >
          {onBack && (
            <>
              <button
                type="button"
                className="kdna-reader-back-btn"
                data-testid="soul-back-btn"
                aria-label={t("soulScreen.backToLibrary")}
                title={t("soulScreen.backToLibrary")}
                onClick={onBack}
              >
                <Icon name="arrowLeft" size={15} />
                <span>{t("kdnaReader.backShort")}</span>
              </button>
              <span className="kdna-reader-bar-sep" aria-hidden="true" />
            </>
          )}

          <div
            className="kdna-reader-tablist is-single"
            data-tauri-drag-region
            onPointerDown={(event) => {
              if (event.button === 0 && event.target === event.currentTarget) {
                startWindowDrag();
              }
            }}
          >
            <div className="kdna-reader-tab is-active is-single">
              <span className="kdna-reader-tab-select is-static">
                {status?.initialized && status.encrypted && <Icon name="shield" size={12} />}
                <span className="kdna-reader-tab-title" data-testid="soul-topbar-title">
                  {t("soulScreen.topbarTitle")}
                </span>
                {soulReady && status.version && (
                  <span className="kdna-reader-tab-ver" data-testid="soul-topbar-version">
                    v{status.version}
                  </span>
                )}
                {status?.initialized && status.encrypted && (
                  <span className="kdna-reader-tab-badge" data-testid="soul-topbar-badge">
                    {t("soulScreen.encryptedBadge")}
                  </span>
                )}
              </span>
            </div>
          </div>

          <div className="kdna-reader-tabbar-actions">
            <button
              type="button"
              className="kdna-reader-btn kdna-reader-ghost-btn"
              data-testid="soul-open-local-kdna"
              onClick={() => void handleOpenLocalKdna()}
            >
              <Icon name="folder" size={13} />
              {t("kdnaReader.openLocal")}
            </button>
          </div>
        </div>
      </div>}

      <div className="soul-screen-scroll hairline-scroll">
        <section className="soul-screen">
          {!soulReady ? (
            <header className="soul-hero" data-testid="soul-access-state">
              <h1 className="soul-hero-title">{t(status?.locked ? "soulScreen.lockedTitle" : "soulScreen.title")}</h1>
              {status && (
                <p className="soul-hero-subtitle" id={accessHelpId}>
                  {t(status.locked ? "soulScreen.unlockHelp" : "soulScreen.bootstrapHelp")} {t("soulScreen.keychainHelp")}
                </p>
              )}
              {(accessError || error) && (
                <p className="soul-banner is-error" role="alert" data-testid="soul-access-error">{accessError || error}</p>
              )}
              {status ? (
                <div className="soul-access-actions">
                  <button type="button" className="soul-btn is-primary" aria-describedby={accessHelpId}
                    disabled={accessPending || loading || importModalOpen}
                    data-testid={status.locked ? "soul-unlock-btn" : "soul-bootstrap-btn"}
                    onClick={(event) => { if (event.detail <= 1) void handleSoulAccess(); }}>
                    {t(status.locked ? "soulScreen.unlockAction" : "soulScreen.bootstrapAction")}
                  </button>
                  {status.locked && legacyKeyAvailable && (
                    <button type="button" className="soul-btn" aria-describedby={accessHelpId}
                      disabled={accessPending || loading}
                      data-testid="soul-legacy-unlock-btn"
                      onClick={(event) => { if (event.detail <= 1) void handleSoulAccess(true); }}>
                      {t("soulScreen.unlockLegacyAction")}
                    </button>
                  )}
                  {!status.locked && !reviewOnly && (
                    <button type="button" className="soul-btn" disabled={accessPending || loading}
                      data-testid="soul-restore-btn" onClick={() => setImportModalOpen(true)}>
                      {t("soulScreen.restoreAction")}
                    </button>
                  )}
                  {accessPending && (
                    <span className="soul-access-progress soul-section-hint" role="status">
                      <span className="spinner" aria-hidden="true" />{t("soulScreen.accessWorking")}
                    </span>
                  )}
                </div>
              ) : loading ? (
                <p className="soul-section-hint" role="status">{t("common.loading")}</p>
              ) : (
                <div className="soul-access-actions">
                  <button type="button" className="soul-btn" onClick={() => void load()}>{t("common.retry")}</button>
                </div>
              )}
            </header>
          ) : <>
          {/* Compact Terminal-Sovereign Header */}
          {!reviewOnly && <><header className="soul-hero" data-testid="soul-hero-card">
            <div className="soul-hero-head">
              <div className="soul-hero-title-group">
                <div className="soul-hero-title-row">
                  <h1 className="soul-hero-title">{t("soulScreen.title")}</h1>
                  {!editingLabel ? (
                    <span className="soul-terminal-chip" data-testid="soul-terminal-label-badge">
                      <Icon name="laptop" size={12} />
                      <span>{terminalLabel}</span>
                      <button
                        type="button"
                        className="soul-terminal-edit-btn"
                        aria-label={t("soulScreen.editTerminalLabelAria")}
                        title={t("soulScreen.editTerminalLabelAria")}
                        data-testid="soul-terminal-label-edit-btn"
                        onClick={() => {
                          setLabelDraft(terminalLabel);
                          setEditingLabel(true);
                        }}
                      >
                        <Icon name="pencil" size={11} />
                      </button>
                    </span>
                  ) : (
                    <span className="soul-terminal-editor">
                      <input
                        type="text"
                        className="soul-input soul-terminal-input"
                        value={labelDraft}
                        maxLength={48}
                        placeholder={t("soulScreen.terminalLabelPlaceholder")}
                        data-testid="soul-terminal-label-input"
                        onChange={(event) => setLabelDraft(event.target.value)}
                        onKeyDown={(event) => {
                          if (event.key === "Enter") void handleSaveTerminalLabel();
                          if (event.key === "Escape") setEditingLabel(false);
                        }}
                      />
                      <button
                        type="button"
                        className="soul-btn is-primary"
                        disabled={Boolean(busyId) || !labelDraft.trim()}
                        data-testid="soul-terminal-label-save-btn"
                        onClick={() => void handleSaveTerminalLabel()}
                      >
                        {t("soulScreen.saveLabel")}
                      </button>
                      <button
                        type="button"
                        className="soul-btn"
                        disabled={Boolean(busyId)}
                        onClick={() => setEditingLabel(false)}
                      >
                        {t("common.cancel")}
                      </button>
                    </span>
                  )}
                </div>

                <p className="soul-hero-subtitle">{t("soulScreen.subtitle")}</p>

                <div className="soul-hero-badges">
                  {status?.initialized && (
                    <span className="soul-badge is-version" data-testid="soul-version-badge">
                      v{status.version}
                    </span>
                  )}
                  {status?.encrypted !== false && (
                    <span className="soul-badge is-encrypted" data-testid="soul-encrypted-badge">
                      <Icon name="shield" size={12} />
                      {t("soulScreen.encryptedBadge")}
                    </span>
                  )}
                  {status?.muted && (
                    <span className="soul-badge is-pending" data-testid="soul-muted-badge">
                      {t("soulScreen.mutedBadge")}
                    </span>
                  )}
                  {pendingCandidates.length > 0 && (
                    <span className="soul-badge is-pending" data-testid="soul-pending-count-badge">
                      {t("soulScreen.pendingBadge", { count: pendingCandidates.length })}
                    </span>
                  )}
                </div>
              </div>

              <div className="soul-overflow-wrap" ref={menuWrapRef}>
                <button
                  type="button"
                  className="soul-icon-btn"
                  aria-label={t("soulScreen.moreActions")}
                  aria-expanded={menuOpen}
                  data-testid="soul-overflow-btn"
                  onClick={() => setMenuOpen((prev) => !prev)}
                >
                  <Icon name="moreHorizontal" size={18} />
                </button>

                {menuOpen && (
                  <div className="soul-overflow-menu" role="menu" data-testid="soul-overflow-menu">
                    <button
                      type="button"
                      role="menuitem"
                      className="soul-overflow-item"
                      data-testid="soul-menu-fork-export"
                      disabled={!status?.initialized}
                      onClick={openForkModal}
                    >
                      <span>{t("soulScreen.menuForkExport")}</span>
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      className="soul-overflow-item"
                      data-testid="soul-menu-import-merge"
                      onClick={() => {
                        setMenuOpen(false);
                        setImportModalOpen(true);
                      }}
                    >
                      <span>{t("soulScreen.menuImportMerge")}</span>
                    </button>
                    <button
                      type="button"
                      role="menuitemcheckbox"
                      aria-checked={Boolean(status?.muted)}
                      className="soul-overflow-item"
                      data-testid="soul-toggle-muted"
                      disabled={!status || busyId === "settings"}
                      onClick={() => void handleToggleMuted()}
                    >
                      <span>{t("soulScreen.menuMuted")}</span>
                      <span className={`soul-overflow-state${status?.muted ? " is-on" : ""}`}>
                        {status?.muted ? t("soulScreen.stateOn") : t("soulScreen.stateOff")}
                      </span>
                    </button>
                    <button
                      type="button"
                      role="menuitemcheckbox"
                      aria-checked={status?.auto_extract !== false}
                      className="soul-overflow-item"
                      data-testid="soul-toggle-auto-extract"
                      disabled={!status || busyId === "settings"}
                      onClick={() => void handleToggleAutoExtract()}
                    >
                      <span>{t("soulScreen.menuAutoExtract")}</span>
                      <span
                        className={`soul-overflow-state${status?.auto_extract !== false ? " is-on" : ""}`}
                      >
                        {status?.auto_extract !== false
                          ? t("soulScreen.stateOn")
                          : t("soulScreen.stateOff")}
                      </span>
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      className="soul-overflow-item"
                      data-testid="soul-menu-tech-info"
                      onClick={() => {
                        setMenuOpen(false);
                        setTechModalOpen(true);
                      }}
                    >
                      <span>{t("soulScreen.menuTechInfo")}</span>
                    </button>
                  </div>
                )}
              </div>
            </div>

            <div className="soul-hero-footer">
              <div className="soul-stats" data-testid="soul-hero-stats">
                <span>
                  <strong>{status?.topic_count ?? topics.length}</strong> {t("soulScreen.statTopics")}
                </span>
                <span>·</span>
                <span>
                  <strong>{status?.judgment_count ?? 0}</strong> {t("soulScreen.statJudgments")}
                </span>
              </div>
              <div className="soul-hero-actions">
                {status?.initialized && onOpenInReader && (
                  <button
                    type="button"
                    className="soul-btn is-primary"
                    data-testid="soul-open-reader-btn"
                    disabled={openingReader}
                    onClick={() => void handleOpenInReader()}
                  >
                    <Icon name="file" size={14} />
                    {openingReader ? t("soulScreen.openingReader") : t("soulScreen.openInReader")}
                  </button>
                )}
              </div>
            </div>
          </header>

          {/* Trinity 3-Tab Segmented Bar: Grow · Confirm (N) · Read */}
          <nav
            className="soul-trinity-bar"
            role="tablist"
            aria-label={t("soulScreen.tabsAria")}
            data-testid="soul-trinity-tabs"
          >
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "grow"}
              className={`soul-trinity-tab${activeTab === "grow" ? " is-active" : ""}`}
              data-testid="soul-tab-grow"
              onClick={() => switchTab("grow")}
            >
              <Icon name="sparkle" size={14} />
              <span>{t("soulScreen.tabGrow")}</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "confirm"}
              className={`soul-trinity-tab${activeTab === "confirm" ? " is-active" : ""}`}
              data-testid="soul-tab-confirm"
              onClick={() => switchTab("confirm")}
            >
              <Icon name="sliders" size={14} />
              <span>{t("soulScreen.tabConfirm")}</span>
              {pendingCandidates.length > 0 && (
                <span className="soul-tab-count" data-testid="soul-tab-confirm-count">
                  {pendingCandidates.length}
                </span>
              )}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "read"}
              className={`soul-trinity-tab${activeTab === "read" ? " is-active" : ""}`}
              data-testid="soul-tab-read"
              onClick={() => switchTab("read")}
            >
              <Icon name="file" size={14} />
              <span>{t("soulScreen.tabRead")}</span>
              {topics.length > 0 && <span className="soul-tab-count is-subtle">{topics.length}</span>}
            </button>
          </nav></>}

          {error && (
            <div className="soul-banner is-error" role="alert" data-testid="soul-error-banner">
              <span>{error}</span>
              <button type="button" className="soul-btn" onClick={() => void load()}>
                {t("common.retry")}
              </button>
            </div>
          )}

          {notice && (
            <div className="soul-banner is-success" role="status" data-testid="soul-notice-banner">
              <span>{notice}</span>
              <button
                type="button"
                className="soul-btn"
                aria-label={t("common.close")}
                onClick={() => setNotice(null)}
              >
                <Icon name="x" size={13} />
              </button>
            </div>
          )}

          {undoToast && (
            <div className="soul-banner is-undo" role="status" data-testid="soul-undo-toast">
              <span>{t("soulScreen.undoToastText")}</span>
              <div className="soul-candidate-btns">
                <button
                  type="button"
                  className="soul-btn is-primary"
                  data-testid="soul-undo-btn"
                  disabled={Boolean(busyId)}
                  onClick={() => void handleUndoDismiss()}
                >
                  {t("soulScreen.undoAction")}
                </button>
                <button
                  type="button"
                  className="soul-btn"
                  aria-label={t("common.close")}
                  onClick={() => {
                    clearUndoTimer();
                    setUndoToast(null);
                  }}
                >
                  <Icon name="x" size={13} />
                </button>
              </div>
            </div>
          )}

          {loading && !status && (
            <div className="soul-empty-card" data-testid="soul-loading">
              {t("common.loading")}
            </div>
          )}

          {/* TAB 1: CONFIRM — Anti-Barnum Calibration Deck */}
          {activeTab === "confirm" && !(reviewOnly && !status && (loading || error)) && (
            <section className="soul-section" role="tabpanel" data-testid="soul-confirm-panel">
              <div className="soul-deck-toolbar">
                <div className="soul-deck-progress-group">
                  <span className="soul-deck-progress" data-testid="soul-deck-progress">
                    {visibleCandidates.length > 0
                      ? deckViewMode === "deck"
                        ? t("soulScreen.deckProgress", {
                            current: clampedDeckIndex + 1,
                            total: visibleCandidates.length,
                          })
                        : t("soulScreen.listProgress", { total: visibleCandidates.length })
                      : t("soulScreen.listProgress", { total: 0 })}
                  </span>
                  {totalSnoozed > 0 && (
                    <button
                      type="button"
                      className={`soul-chip-btn${showSnoozed ? " is-selected" : ""}`}
                      aria-pressed={showSnoozed}
                      data-testid="soul-snoozed-toggle"
                      onClick={() => {
                        setShowSnoozed((prev) => !prev);
                        setDeckIndex(0);
                      }}
                    >
                      {t("soulScreen.snoozedToggle", { count: totalSnoozed })}
                    </button>
                  )}
                </div>

                <div className="soul-deck-controls">
                  {deckViewMode === "deck" && visibleCandidates.length > 1 && (
                    <div className="soul-deck-arrows">
                      <button
                        type="button"
                        className="soul-icon-btn"
                        aria-label={t("soulScreen.prevCardAria")}
                        disabled={clampedDeckIndex === 0}
                        data-testid="soul-deck-prev"
                        onClick={() => setDeckIndex((idx) => Math.max(0, idx - 1))}
                      >
                        <Icon name="arrowLeft" size={14} />
                      </button>
                      <button
                        type="button"
                        className="soul-icon-btn"
                        aria-label={t("soulScreen.nextCardAria")}
                        disabled={clampedDeckIndex >= visibleCandidates.length - 1}
                        data-testid="soul-deck-next"
                        onClick={() =>
                          setDeckIndex((idx) => Math.min(visibleCandidates.length - 1, idx + 1))
                        }
                      >
                        <Icon name="chevronRight" size={14} />
                      </button>
                    </div>
                  )}
                  <button
                    type="button"
                    className="soul-btn"
                    data-testid="soul-deck-view-toggle"
                    onClick={() =>
                      setDeckViewMode((prev) => (prev === "deck" ? "list" : "deck"))
                    }
                  >
                    <Icon name={deckViewMode === "deck" ? "list" : "sliders"} size={13} />
                    {deckViewMode === "deck"
                      ? t("soulScreen.viewModeList")
                      : t("soulScreen.viewModeDeck")}
                  </button>
                </div>
              </div>

              {visibleCandidates.length === 0 ? (
                <div className="soul-empty-card" data-testid="soul-candidates-empty">
                  <p>{t(reviewOnly?"kdnaSpace.insightsSoulEmpty":"soulScreen.pendingEmpty")}</p>
                  {!reviewOnly && <div className="soul-empty-actions">
                    <button
                      type="button"
                      className="soul-btn is-primary"
                      onClick={() => switchTab("grow")}
                    >
                      {t("soulScreen.goToGrowAction")}
                    </button>
                  </div>}
                </div>
              ) : deckViewMode === "deck" && currentCard ? (
                <div className="soul-deck-stage" data-testid="soul-calibration-deck">
                  {renderCandidateCard(currentCard)}
                </div>
              ) : (
                <div className="soul-candidate-list" data-testid="soul-candidate-list">
                  {visibleCandidates.map((cand) => renderCandidateCard(cand))}
                </div>
              )}
            </section>
          )}

          {/* TAB 2: GROW — 3 Growth Sources + Cross-Device Explicit Import */}
          {activeTab === "grow" && (
            <section className="soul-section" role="tabpanel" data-testid="soul-grow-panel">
              <div className="soul-grow-intro">
                <h2 className="soul-section-title">
                  <Icon name="sparkle" size={15} />
                  {t("soulScreen.growIntroTitle")}
                </h2>
                <p className="soul-section-hint">{t("soulScreen.growIntroBody")}</p>
              </div>

              {/* Source 1: My Authored Works (Bounded Chunked Extraction) */}
              <div className="soul-grow-card" data-testid="soul-grow-corpus-card">
                <div className="soul-grow-card-head">
                  <h3 className="soul-section-title">
                    <Icon name="file" size={15} />
                    {t("soulScreen.corpusTitle")}
                  </h3>
                  <p className="soul-section-hint">{t("soulScreen.corpusHint")}</p>
                </div>

                <div className="soul-subtabs" role="tablist">
                  {(
                    [
                      ["file", "soulScreen.corpusTabFile"],
                      ["paste", "soulScreen.corpusTabPaste"],
                      ["url", "soulScreen.corpusTabUrl"],
                    ] as const
                  ).map(([id, key]) => (
                    <button
                      key={id}
                      type="button"
                      role="tab"
                      aria-selected={corpusTab === id}
                      className={`soul-chip-btn${corpusTab === id ? " is-selected" : ""}`}
                      data-testid={`soul-corpus-tab-${id}`}
                      onClick={() => setCorpusTab(id)}
                    >
                      {t(key)}
                    </button>
                  ))}
                </div>

                <input
                  type="text"
                  className="soul-input"
                  value={corpusTitle}
                  placeholder={t("soulScreen.corpusTitlePlaceholder")}
                  data-testid="soul-corpus-title-input"
                  onChange={(event) => setCorpusTitle(event.target.value)}
                />

                {corpusTab === "file" && (
                  <div className="soul-file-pick-row">
                    <input
                      ref={corpusFileInputRef}
                      type="file"
                      accept=".pdf,.md,.txt,.docx"
                      hidden
                      data-testid="soul-corpus-file-input"
                      onChange={handleCorpusFilePick}
                    />
                    <button
                      type="button"
                      className="soul-btn"
                      data-testid="soul-corpus-file-btn"
                      disabled={corpusBusy}
                      onClick={() => corpusFileInputRef.current?.click()}
                    >
                      <Icon name="folder" size={14} />
                      {t("soulScreen.corpusPickFile")}
                    </button>
                    {corpusFile && (
                      <span className="soul-mono soul-file-picked-name" data-testid="soul-corpus-selected-file">
                        {t("soulScreen.corpusSelectedFile", { name: corpusFile.name })}
                      </span>
                    )}
                  </div>
                )}

                {corpusTab === "paste" && (
                  <textarea
                    rows={4}
                    className="soul-input soul-textarea"
                    value={corpusPasteText}
                    placeholder={t("soulScreen.corpusPastePlaceholder")}
                    data-testid="soul-corpus-paste-input"
                    onChange={(event) => setCorpusPasteText(event.target.value)}
                  />
                )}

                {corpusTab === "url" && (
                  <input
                    type="url"
                    className="soul-input"
                    value={corpusUrl}
                    placeholder={t("soulScreen.corpusUrlPlaceholder")}
                    data-testid="soul-corpus-url-input"
                    onChange={(event) => setCorpusUrl(event.target.value)}
                  />
                )}

                <div className="soul-grow-card-footer">
                  <button
                    type="button"
                    className="soul-btn is-primary"
                    data-testid="soul-corpus-submit-btn"
                    disabled={!corpusCanSubmit}
                    onClick={() => void handleGrowCorpusSubmit()}
                  >
                    {corpusBusy ? t("soulScreen.corpusSubmitting") : t("soulScreen.corpusSubmit")}
                  </button>
                  {corpusSummaryCount !== null && (
                    <span className="soul-grow-result" data-testid="soul-corpus-result">
                      {t("soulScreen.corpusAddedSummary", { count: corpusSummaryCount })}
                      {corpusSummaryCount > 0 && (
                        <button
                          type="button"
                          className="soul-link-btn"
                          onClick={() => switchTab("confirm")}
                        >
                          {t("soulScreen.goToConfirmAction")}
                        </button>
                      )}
                    </span>
                  )}
                </div>

                {corpusJobs.length > 0 && (
                  <ul className="soul-corpus-jobs" data-testid="soul-corpus-jobs-list">
                    {corpusJobs.map((job) => {
                      const pct =
                        job.total_chunks > 0
                          ? Math.min(100, Math.round((job.completed_chunks / job.total_chunks) * 100))
                          : 100;
                      const isJobBusy = corpusChunkBusyId === job.job_id;
                      return (
                        <li
                          key={job.job_id}
                          className="soul-corpus-job"
                          data-testid="soul-corpus-job"
                          data-job-id={job.job_id}
                        >
                          <div className="soul-corpus-job-top">
                            <div className="soul-corpus-job-meta">
                              <strong>{job.title}</strong>
                              <span className="soul-candidate-meta">
                                {t("soulScreen.corpusProgress", {
                                  completed: job.completed_chunks,
                                  total: job.total_chunks,
                                  extracted: job.extracted_count,
                                })}
                              </span>
                            </div>
                            <div className="soul-candidate-btns">
                              {job.has_more ? (
                                <button
                                  type="button"
                                  className="soul-btn is-primary"
                                  data-testid="soul-corpus-next-chunk"
                                  disabled={Boolean(corpusChunkBusyId)}
                                  onClick={() => void handleCorpusNextChunk(job.job_id)}
                                >
                                  {isJobBusy
                                    ? t("soulScreen.corpusExtractingNext")
                                    : t("soulScreen.corpusNextChunk")}
                                </button>
                              ) : (
                                <span className="soul-badge is-encrypted">
                                  {t("soulScreen.corpusDoneBadge")}
                                </span>
                              )}
                              <button
                                type="button"
                                className="soul-btn is-subtle-danger"
                                data-testid="soul-corpus-delete"
                                disabled={Boolean(corpusChunkBusyId)}
                                onClick={() => void handleDeleteCorpusJob(job.job_id)}
                              >
                                {t("soulScreen.corpusDeleteJob")}
                              </button>
                            </div>
                          </div>
                          <div className="soul-progress-track" aria-hidden="true">
                            <div className="soul-progress-fill" style={{ width: `${pct}%` }} />
                          </div>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </div>

              {/* Source 2 & Source 3: Mine Notes & Mine Recent Conversations */}
              <div className="soul-grow-grid">
                <div className="soul-grow-card" data-testid="soul-grow-notes-card">
                  <h3 className="soul-section-title">
                    <Icon name="quote" size={15} />
                    {t("soulScreen.mineNotesTitle")}
                  </h3>
                  <p className="soul-section-hint">{t("soulScreen.mineNotesDesc")}</p>
                  <div className="soul-grow-card-footer">
                    <button
                      type="button"
                      className="soul-btn"
                      data-testid="soul-mine-notes-btn"
                      disabled={mineNotesBusy}
                      onClick={() => void handleMineNotes()}
                    >
                      {mineNotesBusy ? t("soulScreen.mineNotesBusy") : t("soulScreen.mineNotesAction")}
                    </button>
                    {mineNotesResult && (
                      <span className="soul-grow-result" data-testid="soul-mine-notes-result">
                        {t("soulScreen.mineResultSummary", {
                          scanned: mineNotesResult.scanned,
                          added: mineNotesResult.candidates_added,
                        })}
                        {mineNotesResult.candidates_added > 0 && (
                          <button
                            type="button"
                            className="soul-link-btn"
                            onClick={() => switchTab("confirm")}
                          >
                            {t("soulScreen.goToConfirmAction")}
                          </button>
                        )}
                      </span>
                    )}
                  </div>
                </div>

                <div className="soul-grow-card" data-testid="soul-grow-conversations-card">
                  <h3 className="soul-section-title">
                    <Icon name="chat" size={15} />
                    {t("soulScreen.mineConversationsTitle")}
                  </h3>
                  <p className="soul-section-hint">{t("soulScreen.mineConversationsDesc")}</p>
                  <div className="soul-grow-card-footer">
                    <button
                      type="button"
                      className="soul-btn"
                      data-testid="soul-mine-conversations-btn"
                      disabled={mineConvBusy}
                      onClick={() => void handleMineConversations()}
                    >
                      {mineConvBusy
                        ? t("soulScreen.mineConversationsBusy")
                        : t("soulScreen.mineConversationsAction")}
                    </button>
                    {mineConvResult && (
                      <span className="soul-grow-result" data-testid="soul-mine-conversations-result">
                        {t("soulScreen.mineResultSummary", {
                          scanned: mineConvResult.scanned,
                          added: mineConvResult.candidates_added,
                        })}
                        {mineConvResult.candidates_added > 0 && (
                          <button
                            type="button"
                            className="soul-link-btn"
                            onClick={() => switchTab("confirm")}
                          >
                            {t("soulScreen.goToConfirmAction")}
                          </button>
                        )}
                      </span>
                    )}
                  </div>
                </div>
              </div>

              {/* Source 4: Cross-Device Import / Merge (Explicit Consent) */}
              <div className="soul-grow-card" data-testid="soul-grow-import-card">
                <div className="soul-grow-card-head">
                  <h3 className="soul-section-title">
                    <Icon name="branch" size={15} />
                    {t("soulScreen.importSectionTitle")}
                  </h3>
                  <p className="soul-section-hint">{t("soulScreen.importSectionDesc")}</p>
                </div>
                <div className="soul-grow-card-footer">
                  <button
                    type="button"
                    className="soul-btn"
                    data-testid="soul-open-import-modal-btn"
                    onClick={() => setImportModalOpen(true)}
                  >
                    <Icon name="folder" size={14} />
                    {t("soulScreen.importSectionAction")}
                  </button>
                </div>
              </div>
            </section>
          )}

          {/* TAB 3: READ — Searchable Confirmed Soul Book */}
          {activeTab === "read" && (
            <section className="soul-section" role="tabpanel" data-testid="soul-read-panel">
              <div className="soul-read-toolbar">
                <div className="soul-search-wrap">
                  <Icon name="search" size={14} className="soul-search-icon" />
                  <input
                    type="search"
                    className="soul-input soul-search-input"
                    value={readQuery}
                    placeholder={t("soulScreen.readSearchPlaceholder")}
                    data-testid="soul-read-search"
                    onChange={(event) => setReadQuery(event.target.value)}
                  />
                </div>
              </div>

              {topics.length === 0 ? (
                <div className="soul-empty-card" data-testid="soul-topics-empty">
                  <p>{t("soulScreen.topicsEmpty")}</p>
                  <div className="soul-empty-actions">
                    <button
                      type="button"
                      className="soul-btn is-primary"
                      onClick={() => switchTab("grow")}
                    >
                      {t("soulScreen.goToGrowAction")}
                    </button>
                  </div>
                </div>
              ) : filteredTopics.length === 0 ? (
                <div className="soul-empty-card" data-testid="soul-read-search-empty">
                  {t("soulScreen.readSearchEmpty")}
                </div>
              ) : (
                <ul className="soul-topic-list" data-testid="soul-topic-list">
                  {filteredTopics.map((topic) => {
                    const isHighlighted = highlightedTopicId === topic.id;
                    return (
                      <li
                        key={topic.id}
                        className={`soul-topic-room${isHighlighted ? " is-highlighted" : ""}`}
                        data-testid="soul-topic-room"
                        data-topic-id={topic.id}
                        data-highlighted={isHighlighted ? "true" : "false"}
                      >
                        <div className="soul-topic-head">
                          <div className="soul-topic-title-block">
                            <h3 className="soul-topic-question">{topic.question}</h3>
                            <div className="soul-topic-badges">
                              <span className="soul-badge" data-testid="soul-topic-provenance">
                                {topic.merged_from?.source_terminal
                                  ? t("soulScreen.provenanceMerged", {
                                      terminal: topic.merged_from.source_terminal,
                                    })
                                  : t("soulScreen.provenanceLocal")}
                              </span>
                              {isHighlighted && (
                                <span className="soul-badge is-version" data-testid="soul-topic-highlighted-badge">
                                  {t("soulScreen.highlightedBadge")}
                                </span>
                              )}
                            </div>
                          </div>
                          <button
                            type="button"
                            className="soul-btn is-subtle-danger"
                            data-testid="soul-topic-delete-trigger"
                            onClick={() => setConfirmDelete({ kind: "topic", topic })}
                          >
                            {t("soulScreen.removeTopicAction")}
                          </button>
                        </div>
                        <ul className="soul-judgment-list">
                          {topic.judgments.map((judgment) => (
                            <li
                              key={judgment.id}
                              className="soul-judgment-item"
                              data-testid="soul-judgment-card"
                              data-judgment-id={judgment.id}
                            >
                              <div className="soul-judgment-top">
                                <p className="soul-judgment-statement">{judgment.statement}</p>
                                <button
                                  type="button"
                                  className="soul-btn is-subtle-danger"
                                  data-testid="soul-judgment-delete-trigger"
                                  onClick={() => setConfirmDelete({ kind: "judgment", topic, judgment })}
                                >
                                  {t("soulScreen.revokeJudgmentAction")}
                                </button>
                              </div>
                              {(judgment.applies_when || judgment.boundary || judgment.rationale) && (
                                <div className="soul-detail-grid">
                                  {judgment.applies_when && (
                                    <div className="soul-detail-row">
                                      <span className="soul-detail-label">
                                        {t("soulScreen.appliesWhenLabel")}
                                      </span>
                                      <span>{judgment.applies_when}</span>
                                    </div>
                                  )}
                                  {judgment.boundary && (
                                    <div className="soul-detail-row">
                                      <span className="soul-detail-label">
                                        {t("soulScreen.boundaryLabel")}
                                      </span>
                                      <span>{judgment.boundary}</span>
                                    </div>
                                  )}
                                  {judgment.rationale && (
                                    <div className="soul-detail-row">
                                      <span className="soul-detail-label">
                                        {t("soulScreen.rationaleLabel")}
                                      </span>
                                      <span>{judgment.rationale}</span>
                                    </div>
                                  )}
                                </div>
                              )}
                              {judgment.source_quote && (
                                <blockquote className="soul-source-quote">“{judgment.source_quote}”</blockquote>
                              )}
                              {judgment.confirmed_at && (
                                <span className="soul-judgment-meta">
                                  {t("soulScreen.confirmedAt", {
                                    time: new Date(judgment.confirmed_at).toLocaleString(i18n.language),
                                  })}
                                </span>
                              )}
                            </li>
                          ))}
                        </ul>
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>
          )}

          {/* Confirmation-Gated Revoke Judgment / Remove Topic Dialog */}
          {confirmDelete && (
            <div className="soul-modal-backdrop" onClick={() => !deleting && setConfirmDelete(null)}>
              <div
                className="soul-modal"
                role="alertdialog"
                aria-modal="true"
                data-testid="soul-confirm-dialog"
                onClick={(event) => event.stopPropagation()}
              >
                <div className="soul-modal-head">
                  <h2 className="soul-modal-title">
                    {confirmDelete.kind === "topic"
                      ? t("soulScreen.removeTopicConfirmTitle")
                      : t("soulScreen.revokeJudgmentConfirmTitle")}
                  </h2>
                </div>
                <p className="soul-section-hint">
                  {confirmDelete.kind === "topic"
                    ? t("soulScreen.removeTopicConfirmBody", { question: confirmDelete.topic.question })
                    : t("soulScreen.revokeJudgmentConfirmBody", { statement: confirmDelete.judgment.statement })}
                </p>
                <div className="soul-modal-footer">
                  <button
                    type="button"
                    className="soul-btn"
                    disabled={deleting}
                    onClick={() => setConfirmDelete(null)}
                  >
                    {t("common.cancel")}
                  </button>
                  <button
                    type="button"
                    className="soul-btn is-danger"
                    data-testid="soul-confirm-delete-btn"
                    disabled={deleting}
                    onClick={() => void handleExecuteDelete()}
                  >
                    {deleting
                      ? t("soulScreen.removing")
                      : confirmDelete.kind === "topic"
                        ? t("soulScreen.removeTopicAction")
                        : t("soulScreen.revokeJudgmentAction")}
                  </button>
                </div>
              </div>
            </div>
          )}

          {/* Strict 3-Step Biometric Authenticated Fork Export Modal */}
          {forkOpen && (
            <div className="soul-modal-backdrop" onClick={closeForkModal}>
              <div
                className="soul-modal"
                role="dialog"
                aria-modal="true"
                aria-label={t("soulScreen.forkModalTitle")}
                data-testid="soul-fork-modal"
                onClick={(event) => event.stopPropagation()}
              >
                <div className="soul-modal-head">
                  <h2 className="soul-modal-title">{t("soulScreen.forkModalTitle")}</h2>
                  <button
                    type="button"
                    className="soul-icon-btn"
                    aria-label={t("common.close")}
                    disabled={forkBusy}
                    onClick={closeForkModal}
                  >
                    <Icon name="x" size={15} />
                  </button>
                </div>

                <div className="soul-step-indicator" aria-label={t("soulScreen.forkStepsAria")}>
                  <span
                    className={`soul-step-pill${forkStep === 1 ? " is-active" : " is-done"}`}
                  >
                    {t("soulScreen.forkStep1Label")}
                  </span>
                  <span
                    className={`soul-step-pill${forkStep === 2 ? " is-active" : forkStep > 2 ? " is-done" : ""}`}
                  >
                    {t("soulScreen.forkStep2Label")}
                  </span>
                  <span
                    className={`soul-step-pill${forkStep === 3 ? (forkResult ? " is-done" : " is-active") : ""}`}
                  >
                    {t("soulScreen.forkStep3Label")}
                  </span>
                </div>

                {forkStep === 1 && (
                  <div className="soul-section" data-testid="soul-fork-step-1">
                    <div className="soul-risk-box">
                      <strong>{t("soulScreen.forkRiskTitle")}</strong>
                      <span>{t("soulScreen.forkRiskBody")}</span>
                    </div>

                    <label className="soul-checkbox-row">
                      <input
                        type="checkbox"
                        checked={forkRiskAccepted}
                        data-testid="soul-fork-risk-checkbox"
                        onChange={(event) => setForkRiskAccepted(event.target.checked)}
                      />
                      <span>{t("soulScreen.forkRiskAck")}</span>
                    </label>

                    <label className="soul-field">
                      <span>{t("soulScreen.forkPassphraseLabel")}</span>
                      <input
                        type="password"
                        className="soul-input"
                        autoComplete="new-password"
                        value={forkPassphrase}
                        data-testid="soul-fork-passphrase"
                        placeholder={t("soulScreen.forkPassphrasePlaceholder")}
                        onChange={(event) => setForkPassphrase(event.target.value)}
                      />
                    </label>

                    <label className="soul-field">
                      <span>{t("soulScreen.forkPassphraseConfirmLabel")}</span>
                      <input
                        type="password"
                        className="soul-input"
                        autoComplete="new-password"
                        value={forkPassphraseConfirm}
                        data-testid="soul-fork-passphrase-confirm"
                        placeholder={t("soulScreen.forkPassphraseConfirmPlaceholder")}
                        onChange={(event) => setForkPassphraseConfirm(event.target.value)}
                      />
                    </label>

                    {forkPassphrase.length > 0 && forkPassphrase.length < 8 && (
                      <p className="soul-section-hint" role="alert">
                        {t("soulScreen.forkPassphraseTooShort")}
                      </p>
                    )}
                    {forkPassphraseConfirm.length > 0 && forkPassphrase !== forkPassphraseConfirm && (
                      <p className="soul-section-hint" role="alert">
                        {t("soulScreen.forkPassphraseMismatch")}
                      </p>
                    )}

                    <p
                      className="soul-offline-password-warning"
                      data-testid="soul-fork-offline-password-warning"
                    >
                      <Icon name="shield" size={13} />
                      <span>{t("soulScreen.offlinePasswordWarning")}</span>
                    </p>

                    <div className="soul-modal-footer">
                      <button type="button" className="soul-btn" onClick={closeForkModal}>
                        {t("common.cancel")}
                      </button>
                      <button
                        type="button"
                        className="soul-btn is-primary"
                        data-testid="soul-fork-step1-next"
                        disabled={!forkStep1Valid}
                        onClick={() => setForkStep(2)}
                      >
                        {t("soulScreen.forkNextSummary")}
                      </button>
                    </div>
                  </div>
                )}

                {forkStep === 2 && (
                  <div className="soul-section" data-testid="soul-fork-step-2">
                    <div className="soul-key-never-callout" data-testid="soul-fork-private-key-notice">
                      <Icon name="shield" size={16} />
                      <span>{t("soulScreen.forkPrivateKeyNeverLeaves")}</span>
                    </div>

                    <dl className="soul-summary-dl">
                      <div>
                        <dt>{t("soulScreen.techAssetId")}</dt>
                        <dd className="soul-mono">{status?.asset_id || "—"}</dd>
                      </div>
                      <div>
                        <dt>{t("soulScreen.forkSummaryVersion")}</dt>
                        <dd className="soul-mono">v{status?.version || "1.0.0"}</dd>
                      </div>
                      <div>
                        <dt>{t("soulScreen.forkSummaryScope")}</dt>
                        <dd>
                          {t("soulScreen.forkSummaryCounts", {
                            topics: status?.topic_count ?? topics.length,
                            judgments: status?.judgment_count ?? 0,
                          })}
                        </dd>
                      </div>
                      <div>
                        <dt>{t("soulScreen.forkSummaryProtection")}</dt>
                        <dd>{t("soulScreen.forkSummaryProtectionVal")}</dd>
                      </div>
                      <div>
                        <dt>{t("soulScreen.forkSummaryVerification")}</dt>
                        <dd>{t("soulScreen.forkSummaryVerificationVal")}</dd>
                      </div>
                    </dl>

                    <div className="soul-modal-footer">
                      <button type="button" className="soul-btn" onClick={() => setForkStep(1)}>
                        {t("soulScreen.forkBack")}
                      </button>
                      <button
                        type="button"
                        className="soul-btn is-primary"
                        data-testid="soul-fork-step2-next"
                        onClick={() => {
                          setForkError(null);
                          setForkStep(3);
                        }}
                      >
                        {t("soulScreen.forkProceedAuth")}
                      </button>
                    </div>
                  </div>
                )}

                {forkStep === 3 && (
                  <div className="soul-section" data-testid="soul-fork-step-3">
                    {!forkResult ? (
                      <>
                        <p className="soul-section-hint">{t("soulScreen.forkStep3Desc")}</p>

                        {forkError && (
                          <div className="soul-banner is-error" role="alert" data-testid="soul-fork-error">
                            <span>{forkError}</span>
                          </div>
                        )}

                        {!forkNeedsFallback ? (
                          <button
                            type="button"
                            className="soul-btn is-primary"
                            data-testid="soul-fork-auth-btn"
                            disabled={forkBusy}
                            onClick={() => void handleOsAuthAndExport()}
                          >
                            <Icon name="shield" size={14} />
                            {forkBusy ? t("soulScreen.forkExporting") : t("soulScreen.forkAuthenticateBtn")}
                          </button>
                        ) : (
                          <div className="soul-section" data-testid="soul-fork-fallback-form">
                            <label className="soul-field">
                              <span>{t("soulScreen.forkFallbackLabel")}</span>
                              <input
                                type="password"
                                className="soul-input"
                                value={forkLocalPassphrase}
                                data-testid="soul-fork-local-passphrase"
                                placeholder={t("soulScreen.forkFallbackPlaceholder")}
                                onChange={(event) => setForkLocalPassphrase(event.target.value)}
                              />
                            </label>
                            <div className="soul-modal-footer">
                              <button
                                type="button"
                                className="soul-btn"
                                disabled={forkBusy}
                                onClick={() => void handleOsAuthAndExport()}
                              >
                                {t("soulScreen.forkRetryOsAuth")}
                              </button>
                              <button
                                type="button"
                                className="soul-btn is-primary"
                                data-testid="soul-fork-fallback-submit"
                                disabled={forkBusy || !forkLocalPassphrase.trim()}
                                onClick={() => void handleFallbackExport()}
                              >
                                {forkBusy ? t("soulScreen.forkExporting") : t("soulScreen.forkFallbackSubmit")}
                              </button>
                            </div>
                          </div>
                        )}

                        <div className="soul-modal-footer">
                          <button
                            type="button"
                            className="soul-btn"
                            disabled={forkBusy}
                            onClick={() => setForkStep(2)}
                          >
                            {t("soulScreen.forkBack")}
                          </button>
                        </div>
                      </>
                    ) : (
                      <div className="soul-section" data-testid="soul-fork-receipt">
                        <div className="soul-key-never-callout" data-testid="soul-fork-verified-badge">
                          <Icon name="shield" size={16} />
                          <span>
                            {forkResult.readback_verified || forkResult.verified
                              ? t("soulScreen.forkVerifiedSuccess")
                              : t("soulScreen.forkExportDone")}
                          </span>
                        </div>
                        <dl className="soul-summary-dl">
                          <div>
                            <dt>{t("soulScreen.forkReceiptFile")}</dt>
                            <dd className="soul-mono">{forkResult.filename || "soul-fork.kdna"}</dd>
                          </div>
                          {forkResult.sha256 && (
                            <div>
                              <dt>{t("soulScreen.forkReceiptSha")}</dt>
                              <dd className="soul-mono">{forkResult.sha256}</dd>
                            </div>
                          )}
                          {forkResult.receipt?.id && (
                            <div>
                              <dt>{t("soulScreen.forkReceiptId")}</dt>
                              <dd className="soul-mono">{forkResult.receipt.id}</dd>
                            </div>
                          )}
                        </dl>
                        <div className="soul-modal-footer">
                          {forkResult.bytes_b64 && (
                            <button
                              type="button"
                              className="soul-btn"
                              data-testid="soul-fork-download-again"
                              onClick={() =>
                                void triggerForkDownload(
                                  forkResult.bytes_b64!,
                                  forkResult.filename || "soul-fork.kdna",
                                )
                              }
                            >
                              <Icon name="download" size={14} />
                              {t("soulScreen.forkDownloadAgain")}
                            </button>
                          )}
                          <button
                            type="button"
                            className="soul-btn is-primary"
                            data-testid="soul-fork-done-btn"
                            onClick={closeForkModal}
                          >
                            {t("common.close")}
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </div>
            </div>
          )}

          {/* Key & Technical Info Modal */}
          {techModalOpen && (
            <div className="soul-modal-backdrop" onClick={() => setTechModalOpen(false)}>
              <div
                className="soul-modal"
                role="dialog"
                aria-modal="true"
                aria-label={t("soulScreen.menuTechInfo")}
                data-testid="soul-tech-modal"
                onClick={(event) => event.stopPropagation()}
              >
                <div className="soul-modal-head">
                  <h2 className="soul-modal-title">{t("soulScreen.menuTechInfo")}</h2>
                  <button
                    type="button"
                    className="soul-icon-btn"
                    aria-label={t("common.close")}
                    onClick={() => setTechModalOpen(false)}
                  >
                    <Icon name="x" size={15} />
                  </button>
                </div>

                <dl className="soul-summary-dl">
                  <div>
                    <dt>{t("soulScreen.techTerminalLabel")}</dt>
                    <dd>{terminalLabel}</dd>
                  </div>
                  <div>
                    <dt>{t("soulScreen.techAssetId")}</dt>
                    <dd className="soul-mono">{status?.asset_id || "—"}</dd>
                  </div>
                  {status?.vault_id && (
                    <div>
                      <dt>{t("soulScreen.techVaultId")}</dt>
                      <dd className="soul-mono">{status.vault_id}</dd>
                    </div>
                  )}
                  <div>
                    <dt>{t("soulScreen.techVersion")}</dt>
                    <dd className="soul-mono">v{status?.version || "1.0.0"}</dd>
                  </div>
                  <div>
                    <dt>{t("soulScreen.techKeyFingerprint")}</dt>
                    <dd className="soul-mono" data-testid="soul-key-fingerprint">
                      {status?.key_fingerprint || t("soulScreen.techKeyUnavailable")}
                    </dd>
                  </div>
                  <div>
                    <dt>{t("soulScreen.techKeyStorage")}</dt>
                    <dd>{t("soulScreen.techKeyStorageVal")}</dd>
                  </div>
                </dl>

                <div className="soul-section">
                  <h3 className="soul-section-title">{t("soulScreen.techExportHistoryTitle")}</h3>
                  {exportReceipts.length === 0 ? (
                    <p className="soul-section-hint" data-testid="soul-export-history-empty">
                      {t("soulScreen.techExportHistoryEmpty")}
                    </p>
                  ) : (
                    <ul className="soul-receipt-list" data-testid="soul-export-history-list">
                      {exportReceipts.map((rec) => (
                        <li key={rec.id} className="soul-receipt-row" data-testid="soul-export-receipt-row">
                          <div className="soul-judgment-top">
                            <strong className="soul-mono">{rec.filename || rec.id}</strong>
                            {rec.verified && (
                              <span className="soul-badge is-encrypted">{t("soulScreen.verifiedBadge")}</span>
                            )}
                          </div>
                          {rec.sha256 && <code className="soul-mono">{rec.sha256}</code>}
                          <span className="soul-judgment-meta">
                            {rec.exported_at ? new Date(rec.exported_at).toLocaleString(i18n.language) : ""}
                            {rec.version ? ` · v${rec.version}` : ""}
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>

                <div className="soul-modal-footer">
                  <button
                    type="button"
                    className="soul-btn is-primary"
                    onClick={() => setTechModalOpen(false)}
                  >
                    {t("common.close")}
                  </button>
                </div>
              </div>
            </div>
          )}
          </>}
          {status && !status.locked && importModalOpen && (
            <SoulImportMergeModal
              open
              initializeIfMissing={!status.initialized}
              onClose={() => setImportModalOpen(false)}
              onAccessFailure={recoverLockedSoul}
              onApplied={(result: SoulImportApplyResponse, nextStatus?: SoulStatus) => {
                statusRequest.current += 1;
                setLoading(false);
                if (!applyReturnedStatus(nextStatus)) void load();
                setNotice(t("soulScreen.importApplyReceipt", {
                  applied: result.applied,
                  queued: result.queued,
                  skipped: result.skipped,
                }));
              }}
              onJumpToTab={switchTab}
            />
          )}
        </section>
      </div>
    </div>
  );
}
