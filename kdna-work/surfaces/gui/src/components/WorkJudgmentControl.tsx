import { useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import type { LibraryAssetEntry, TaskJudgmentDetail, TaskJudgmentSelection } from "../api";
import {
  getProtectedAuthorizationReceipt,
  isProtectedEntry,
  isZhLocale,
  parseExplicitModelTarget,
  previewProtectedTaskAuthorization,
  splitModelTarget,
  verifyProtectedTaskAuthorization,
  type ProtectedTaskAuthorizationRequest,
  type ProtectedTaskPreviewResult,
} from "../api/protectedTask";
import { usePanelDialog } from "../usePanelDialog";
import { KdnaRealReader } from "./KdnaRealLibrary";
import { TaskJudgmentPicker, type TaskJudgmentChoice, type TaskJudgmentDraft } from "./TaskJudgmentPicker";

const ACTION = "min-h-8 rounded-tok border border-line px-t2 text-caption text-ink disabled:opacity-50";

function sameChoice(current: TaskJudgmentChoice | undefined, next: TaskJudgmentChoice) {
  if (!current || current === "none" || next === "none") return current === next;
  return current.asset_id === next.asset_id && current.asset_version === next.asset_version
    && current.judgment_ids.length === next.judgment_ids.length
    && current.judgment_ids.every(id => next.judgment_ids.includes(id));
}

export function WorkJudgmentControl({
  draft,
  receipt,
  editable,
  onDraft,
  readRequest,
  allowProtected = false,
  targetProvider,
  targetModel,
  onPreviewProtectedAuthorization,
  onVerifyProtectedAuthorization,
}: {
  draft?: TaskJudgmentDraft;
  receipt?: TaskJudgmentDetail | null;
  editable: boolean;
  onDraft: (draft: TaskJudgmentDraft | undefined) => void;
  readRequest?: number;
  allowProtected?: boolean;
  targetProvider?: string;
  targetModel?: string;
  onPreviewProtectedAuthorization?: (selection: TaskJudgmentSelection) => Promise<ProtectedTaskPreviewResult>;
  onVerifyProtectedAuthorization?: (
    selection: TaskJudgmentSelection,
    authorization: ProtectedTaskAuthorizationRequest,
  ) => Promise<{ ok: boolean; code?: string; error?: string }>;
}) {
  const { t, i18n } = useTranslation();
  const zh = isZhLocale(i18n.language);
  const [pending, setPending] = useState(draft);
  const [pendingProtectedAuth, setPendingProtectedAuth] = useState<ProtectedTaskAuthorizationRequest | null>(null);
  const [view, setView] = useState<"choose" | "read" | null>(null);
  const heading = useId();
  const selectedQuestions = useId();
  const dialog = useRef<HTMLDivElement>(null);
  const lastReadRequest = useRef(readRequest);
  const lastTargetRef = useRef<{ provider?: string; model?: string }>({
    provider: targetProvider,
    model: targetModel,
  });
  useEffect(() => {
    if (readRequest && readRequest !== lastReadRequest.current) {
      lastReadRequest.current = readRequest;
      setView("read");
    }
  }, [readRequest]);

  // Reader can replace the choice on the same unsent conversation. Sending can also
  // replace the draft to wipe its protected authorization.
  useEffect(() => {
    setPending(draft);
    setPendingProtectedAuth(null);
  }, [draft]);

  // Wipe ephemeral in-memory credentials once the turn starts / receipt arrives.
  useEffect(() => {
    if (!receipt) return;
    setPendingProtectedAuth(null);
    setPending((cur) => {
      if (!cur?.protectedAuthorization) return cur;
      const { protectedAuthorization: _wiped, ...rest } = cur;
      return rest;
    });
    if (draft?.protectedAuthorization) {
      const { protectedAuthorization: _wiped, ...rest } = draft;
      onDraft(rest);
    }
  }, [receipt, draft, onDraft]);

  // If the user switches target provider/model AFTER closing the picker dialog, immediately
  // wipe in-memory credentials and revoke the protected selection so stale auth cannot linger.
  useEffect(() => {
    const prev = lastTargetRef.current;
    const targetChanged = prev.provider !== targetProvider || prev.model !== targetModel;
    lastTargetRef.current = { provider: targetProvider, model: targetModel };
    if (!targetChanged || receipt) return;
    const activeAuth = pending?.protectedAuthorization ?? pendingProtectedAuth;
    if (!activeAuth) return;
    const nextTarget = splitModelTarget(targetModel, targetProvider);
    const stillMatches =
      Boolean(nextTarget.target_provider) &&
      Boolean(nextTarget.target_model) &&
      activeAuth.target_provider === nextTarget.target_provider &&
      activeAuth.target_model === nextTarget.target_model;
    if (!stillMatches) {
      setPendingProtectedAuth(null);
      if (pending?.protectedAuthorization || isProtectedEntry(pending?.asset)) {
        setPending(undefined);
        onDraft(undefined);
      }
    }
  }, [targetProvider, targetModel, receipt, pending, pendingProtectedAuth, onDraft]);

  const close = () => {
    setView(null);
    setPendingProtectedAuth(null);
  };
  usePanelDialog(dialog, view !== null, heading, close);

  const protectedReceipt = getProtectedAuthorizationReceipt(receipt);
  const choice = receipt?.mode === "none" ? "none" : receipt?.selection ?? pending?.choice;
  const savedAsset = receipt?.asset;
  const entry: LibraryAssetEntry | undefined = savedAsset
    ? {
        ...savedAsset,
        summary: "",
        domain: "",
        language: "",
        keywords: [],
        source: protectedReceipt ? "work-protected" : "task",
        ...(protectedReceipt ? { protected: true, requires_decryption: true } : {}),
      }
    : pending?.asset;
  const isProtectedActive = Boolean(protectedReceipt || pending?.protectedAuthorization);
  const selection = choice && choice !== "none" ? choice : undefined;
  const title = (entry && isProtectedEntry(entry) && entry.label?.trim())
    || (!receipt && pending?.assetTitle) || entry?.title || selection?.asset_id;
  const judgmentTitles = receipt ? undefined : pending?.judgmentTitles;
  const summary = selection && (
    <>
      <span className="block [overflow-wrap:anywhere]">
        {!receipt && `${t("workJudgment.selected")} · `}{title} · {selection.asset_version}
      </span>
      {!!judgmentTitles?.length && (
        <span id={selectedQuestions} className="block text-muted [overflow-wrap:anywhere]">
          {judgmentTitles.map((question, index) => <span key={index} className="block">{question}</span>)}
        </span>
      )}
    </>
  );
  const open = (next: "choose" | "read", trigger: HTMLButtonElement) => {
    trigger.focus({ preventScroll: true });
    setView(next);
  };
  if (!editable && !receipt) return null;

  return (
    <div className="max-w-3xl mx-auto mb-1.5 flex items-center flex-wrap gap-t2" data-testid="work-judgment-control">
      {entry && selection && (
        <button type="button" className={ACTION + " max-w-full min-w-0 text-left"} data-testid="work-judgment-read" aria-haspopup="dialog"
          aria-label={t("workJudgment.read", { title, version: selection.asset_version })}
          aria-describedby={judgmentTitles?.length ? selectedQuestions : undefined}
          onClick={event => open("read", event.currentTarget)}>
          {summary}
        </button>
      )}
      {!entry && selection && <div className="max-w-full min-w-0 text-caption text-ink">{summary}</div>}
      {isProtectedActive && choice && choice !== "none" && (
        <span
          className="inline-flex items-center gap-1 rounded-pill border border-accent/40 bg-accent-soft px-t2 py-0.5 text-caption text-accent"
          data-testid="work-judgment-protected-badge"
        >
          <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" aria-hidden="true">
            <rect x="4" y="11" width="16" height="10" rx="2" />
            <path d="M8 11V7a4 4 0 0 1 8 0v4" />
          </svg>
          <span>{zh ? "已按单次任务授权 · 零明文落盘" : "Authorized for single task · Zero plaintext persisted"}</span>
        </span>
      )}
      {choice === "none" && <span className="text-caption text-muted">{t("tasks.createModeNone")}</span>}
      {editable && !receipt && (
        <button type="button" className={ACTION} data-testid="work-judgment-choose" aria-haspopup="dialog"
          onClick={event => open("choose", event.currentTarget)}>
          {t(choice ? "workJudgment.change" : "workJudgment.choose")}
        </button>
      )}
      {view && createPortal(
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-t3">
          <div ref={dialog} role="dialog" aria-modal="true" aria-labelledby={heading} tabIndex={-1}
            className="w-full max-w-3xl max-h-[85vh] overflow-auto rounded-xl border border-line bg-panel p-t4 shadow-2xl">
            <h2 id={heading} className={view === "read" ? "sr-only" : "mb-t3 text-heading font-semibold text-ink"}>
              {t(view === "read" ? "workJudgment.reader" : "workJudgment.choose")}
            </h2>
            {view === "read" && entry && choice && choice !== "none" ? (
              <KdnaRealReader entry={entry} initialSelection={choice} onBack={close} taskJudgment={receipt ?? undefined} />
            ) : (
              <TaskJudgmentPicker
                testPrefix="work-select"
                initialChoice={pending?.choice}
                onChange={() => {}}
                disabled={!editable || !!receipt}
                allowProtected={allowProtected}
                targetProvider={targetProvider}
                targetModel={targetModel}
                onPreviewProtectedAuthorization={
                  onPreviewProtectedAuthorization ??
                  ((sel) => {
                    const explicit = parseExplicitModelTarget(targetModel, targetProvider);
                    return explicit
                      ? previewProtectedTaskAuthorization({
                          selection: sel,
                          scope: "session_turn",
                          target_provider: explicit.target_provider,
                          target_model: explicit.target_model,
                        })
                      : previewProtectedTaskAuthorization({
                          selection: sel,
                          target_provider: targetProvider,
                          target_model: targetModel,
                        });
                  })
                }
                onVerifyProtectedAuthorization={
                  onVerifyProtectedAuthorization ??
                  ((sel, auth) =>
                    verifyProtectedTaskAuthorization({
                      selection: sel,
                      protected_authorization: auth,
                      scope: "session_turn",
                      target_provider: auth.target_provider,
                      target_model: auth.target_model,
                    }))
                }
                onProtectedAuthorizationChange={setPendingProtectedAuth}
              >
                {(selected, _, selectedAsset, selectedTitles) => (
                  <div className="mt-t4 flex flex-wrap justify-end gap-t2">
                    <button type="button" className={ACTION} onClick={close}>{t("common.cancel")}</button>
                    <button type="button" className={ACTION} data-testid="work-judgment-confirm"
                      disabled={!selected || !editable || !!receipt} onClick={() => {
                        if (!selected) return;
                        const authorization = isProtectedEntry(selectedAsset) ? pendingProtectedAuth : null;
                        if (sameChoice(pending?.choice, selected)
                          && (pending?.protectedAuthorization ?? null) === authorization) {
                          close();
                          return;
                        }
                        const next: TaskJudgmentDraft = {
                          choice: selected,
                          asset: selectedAsset,
                          judgmentTitles: selectedTitles,
                          ...(authorization ? { protectedAuthorization: authorization } : {}),
                        };
                        setPending(next);
                        onDraft(next);
                        close();
                      }}>
                      {t("workJudgment.confirm")}
                    </button>
                  </div>
                )}
              </TaskJudgmentPicker>
            )}
          </div>
        </div>, document.body,
      )}
    </div>
  );
}
