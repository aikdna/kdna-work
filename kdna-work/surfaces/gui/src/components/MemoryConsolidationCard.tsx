import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  acceptConsolidationProposal,
  dismissConsolidationProposal,
  listConsolidationProposals,
  type AcceptConsolidationProposalRequest,
  type AcceptConsolidationProposalResponse,
  type ConsolidationProposalKind,
  type ConsolidationTarget,
  type DismissConsolidationProposalResponse,
  type MemoryConsolidationProposal,
} from "../api/memoryConsolidation";
import "./MemoryConsolidationCard.css";

export type ConsolidationTranslateFn = (key: string, opts?: Record<string, unknown>) => string;

export interface MemoryConsolidationApi {
  listProposals: (opts?: { refresh?: boolean; status?: string }) => Promise<{
    ok: boolean;
    proposals: MemoryConsolidationProposal[];
    error?: string;
  }>;
  acceptProposal: (
    proposalId: string,
    request: AcceptConsolidationProposalRequest,
  ) => Promise<AcceptConsolidationProposalResponse>;
  dismissProposal: (
    proposalId: string,
    reason?: string,
  ) => Promise<DismissConsolidationProposalResponse>;
}

export interface MemoryConsolidationCardProps {
  api?: Partial<MemoryConsolidationApi>;
  initialProposals?: MemoryConsolidationProposal[];
  disabled?: boolean;
  t?: ConsolidationTranslateFn;
  onProposalsChange?: (pendingCount: number) => void;
  onAccepted?: (
    proposal: MemoryConsolidationProposal,
    result: AcceptConsolidationProposalResponse,
  ) => void;
  onDismissed?: (proposal: MemoryConsolidationProposal) => void;
  className?: string;
}

function interpolate(template: string, vars?: Record<string, string | number>): string {
  if (!vars) return template;
  return template.replace(/\{\{(\w+)\}\}/g, (match, key) =>
    key in vars ? String(vars[key]) : match,
  );
}

function parseExceptionItems(raw: string): string[] {
  const seen = new Set<string>();
  const items: string[] = [];
  for (const part of raw.split(/[;；\n]+/)) {
    const trimmed = part.trim();
    if (!trimmed || seen.has(trimmed)) continue;
    seen.add(trimmed);
    items.push(trimmed);
  }
  return items;
}

function formatCandidatesInitial(candidates?: string[]): string {
  if (!candidates || candidates.length === 0) return "";
  return parseExceptionItems(candidates.join("；")).join("；");
}

function toggleExceptionCandidate(currentRaw: string, candidate: string): string {
  const candItems = parseExceptionItems(candidate);
  if (candItems.length === 0) return currentRaw;
  const existing = parseExceptionItems(currentRaw);
  const existingSet = new Set(existing);
  const allPresent = candItems.every((item) => existingSet.has(item));
  const next = allPresent
    ? existing.filter((item) => !candItems.includes(item))
    : [...existing, ...candItems.filter((item) => !existingSet.has(item))];
  return next.join("；");
}

const DEFAULT_API: MemoryConsolidationApi = {
  listProposals: listConsolidationProposals,
  acceptProposal: acceptConsolidationProposal,
  dismissProposal: dismissConsolidationProposal,
};

export function MemoryConsolidationCard({
  api: apiOverrides,
  initialProposals,
  disabled = false,
  t: tProp,
  onProposalsChange,
  onAccepted,
  onDismissed,
  className = "",
}: MemoryConsolidationCardProps) {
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

  const client = useMemo<MemoryConsolidationApi>(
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

  const [proposals, setProposals] = useState<MemoryConsolidationProposal[]>(() =>
    (initialProposals ?? []).filter((p) => p.status === "pending"),
  );
  const [loaded, setLoaded] = useState<boolean>(initialProposals !== undefined);
  const [refreshing, setRefreshing] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [exceptionInputs, setExceptionInputs] = useState<Record<string, string>>(() => {
    const initial: Record<string, string> = {};
    for (const p of initialProposals ?? []) {
      const joined = formatCandidatesInitial(p.not_when_candidates);
      if (joined) {
        initial[p.proposal_id] = joined;
      }
    }
    return initial;
  });
  const [itemErrors, setItemErrors] = useState<Record<string, string>>({});

  const syncPending = useCallback(
    (items: MemoryConsolidationProposal[]) => {
      const pending = items.filter((p) => p.status === "pending");
      setProposals(pending);
      setExceptionInputs((prev) => {
        const next = { ...prev };
        for (const p of pending) {
          if (next[p.proposal_id] === undefined) {
            const joined = formatCandidatesInitial(p.not_when_candidates);
            if (joined) {
              next[p.proposal_id] = joined;
            }
          }
        }
        return next;
      });
      onProposalsChange?.(pending.length);
    },
    [onProposalsChange],
  );

  const load = useCallback(
    async (refresh = false) => {
      if (refresh) setRefreshing(true);
      try {
        const res = await client.listProposals({ refresh, status: "pending" });
        if (!alive.current) return;
        if (res.ok) {
          syncPending(res.proposals);
        }
      } catch {
        // Silent degradation on read failure when no proposals are shown.
      } finally {
        if (alive.current) {
          setLoaded(true);
          setRefreshing(false);
        }
      }
    },
    [client, syncPending],
  );

  useEffect(() => {
    if (initialProposals !== undefined) {
      syncPending(initialProposals);
      setLoaded(true);
      return;
    }
    void load(false);
  }, [initialProposals, load, syncPending]);

  const kindLabel = useCallback(
    (kind: ConsolidationProposalKind): string => {
      switch (kind) {
        case "conflict":
          return copy("memoryConsolidation.kindConflict", "偏好冲突", "Preference conflict");
        case "dedup_merge":
          return copy("memoryConsolidation.kindDedup", "重复合并", "Merge duplicates");
        case "exception_candidate":
          return copy("memoryConsolidation.kindException", "例外补充", "Add exception");
        case "new_habit":
        default:
          return copy("memoryConsolidation.kindNewHabit", "新习惯", "New habit");
      }
    },
    [copy],
  );

  const targetLabel = useCallback(
    (target?: ConsolidationTarget): string => {
      if (target === "user_profile") {
        return copy("memoryConsolidation.targetProfile", "归入：关于我", "Saves to: About me");
      }
      if (target === "agent_notes") {
        return copy(
          "memoryConsolidation.targetNotes",
          "归入：助手工作笔记",
          "Saves to: Assistant notes",
        );
      }
      return copy(
        "memoryConsolidation.targetPersonal",
        "归入：我的长期偏好",
        "Saves to: Long-term preferences",
      );
    },
    [copy],
  );

  const formatActionError = useCallback(
    (action: "accept" | "dismiss", code?: string, rawError?: string): string => {
      const normCode = String(code || "").trim().toLowerCase();
      const normErr = String(rawError || "").trim().toLowerCase();
      const effective =
        normCode || (normErr === "memory_full" ? "memory_full" : "");
      switch (effective) {
        case "memory_full":
          return copy(
            "memoryConsolidation.errorMemoryFull",
            "这条记忆分区已满，请先整理或合并旧条目后再确认记住。",
            "This notes section is full. Trim or merge older entries before saving.",
          );
        case "personal_memory_disabled":
          return copy(
            "memoryConsolidation.errorMemoryDisabled",
            "请先开启「记住我的偏好与习惯」开关后再确认记住。",
            "Turn on the preference memory switch before saving.",
          );
        case "proposal_not_found":
          return copy(
            "memoryConsolidation.errorNotFound",
            "这条整理建议已不存在，请点击「重新整理」刷新列表。",
            "This suggestion is no longer available. Refresh to update the list.",
          );
        case "proposal_already_accepted":
        case "proposal_already_finalized":
          return copy(
            "memoryConsolidation.errorAlreadyHandled",
            "这条整理建议已被处理，请点击「重新整理」刷新列表。",
            "This suggestion was already handled. Refresh to update the list.",
          );
        case "proposal_accept_in_progress":
          return copy(
            "memoryConsolidation.errorInProgress",
            "这条建议正在保存中，请稍候。",
            "This suggestion is already being saved. Please wait.",
          );
        case "assistant_memory_not_enabled":
        case "assistant_session_unavailable":
          return copy(
            "memoryConsolidation.errorRestricted",
            "当前受保护上下文不支持写入全局偏好记忆。",
            "This protected context cannot save to global preference memory.",
          );
        case "empty_statement":
        case "invalid_statement":
        case "invalid_not_when":
        case "invalid_memory_target":
          return copy(
            "memoryConsolidation.errorInvalidInput",
            "内容或例外条件格式无效，请检查后重试。",
            "The preference text or exception condition is invalid. Please review and try again.",
          );
        default:
          return action === "dismiss"
            ? copy(
                "memoryConsolidation.errorDismiss",
                "忽略操作失败，请稍后重试。",
                "Could not dismiss this suggestion. Please try again.",
              )
            : copy(
                "memoryConsolidation.errorAccept",
                "保存失败，原有偏好保持不变，请稍后重试。",
                "Could not save this item. Existing preferences were left unchanged.",
              );
      }
    },
    [copy],
  );

  const handleAccept = async (proposal: MemoryConsolidationProposal) => {
    if (disabled || busyId) return;
    setBusyId(proposal.proposal_id);
    setItemErrors((prev) => ({ ...prev, [proposal.proposal_id]: "" }));
    const rawException = (exceptionInputs[proposal.proposal_id] ?? "").trim();
    const hadCandidates = Boolean(
      proposal.not_when_candidates && proposal.not_when_candidates.length > 0,
    );
    const hasTouchedInput = Object.prototype.hasOwnProperty.call(
      exceptionInputs,
      proposal.proposal_id,
    );
    const notWhenList = rawException
      ? parseExceptionItems(rawException)
      : hadCandidates || hasTouchedInput
        ? []
        : undefined;

    try {
      const result = await client.acceptProposal(proposal.proposal_id, {
        confirmed_by_user: true,
        statement: proposal.statement,
        not_when: notWhenList && notWhenList.length === 1 ? notWhenList[0] : notWhenList,
        target: proposal.target,
      });
      if (!alive.current) return;
      if (!result.ok) {
        const msg = formatActionError("accept", result.code, result.error);
        setItemErrors((prev) => ({ ...prev, [proposal.proposal_id]: msg }));
        return;
      }
      const remaining = proposals.filter((p) => p.proposal_id !== proposal.proposal_id);
      setProposals(remaining);
      onProposalsChange?.(remaining.length);
      onAccepted?.(proposal, result);
    } catch {
      if (!alive.current) return;
      setItemErrors((prev) => ({
        ...prev,
        [proposal.proposal_id]: formatActionError("accept"),
      }));
    } finally {
      if (alive.current) setBusyId(null);
    }
  };

  const handleDismiss = async (proposal: MemoryConsolidationProposal) => {
    if (disabled || busyId) return;
    setBusyId(proposal.proposal_id);
    setItemErrors((prev) => ({ ...prev, [proposal.proposal_id]: "" }));
    try {
      const result = await client.dismissProposal(proposal.proposal_id);
      if (!alive.current) return;
      if (!result.ok) {
        setItemErrors((prev) => ({
          ...prev,
          [proposal.proposal_id]: formatActionError("dismiss", result.code, result.error),
        }));
        return;
      }
      const remaining = proposals.filter((p) => p.proposal_id !== proposal.proposal_id);
      setProposals(remaining);
      onProposalsChange?.(remaining.length);
      onDismissed?.(proposal);
    } catch {
      if (!alive.current) return;
      setItemErrors((prev) => ({
        ...prev,
        [proposal.proposal_id]: formatActionError("dismiss"),
      }));
    } finally {
      if (alive.current) setBusyId(null);
    }
  };

  // Zero-placeholder invariant: when nothing awaits confirmation, render nothing at all.
  if (!loaded || proposals.length === 0) {
    return null;
  }

  return (
    <section
      className={`mcc-card ${className}`.trim()}
      data-testid="memory-consolidation-card"
      aria-label={copy("memoryConsolidation.aria", "待确认的偏好整理建议", "Pending preference review suggestions")}
    >
      <div className="mcc-head">
        <div className="mcc-head-text">
          <div className="mcc-title-row">
            <h3 className="mcc-title">
              {copy("memoryConsolidation.title", "待确认的偏好整理", "Pending preference suggestions")}
            </h3>
            <span className="mcc-count-pill" data-testid="memory-consolidation-count">
              {copy("memoryConsolidation.pendingBadge", "{{count}} 条待确认", "{{count}} to review", {
                count: proposals.length,
              })}
            </span>
          </div>
          <p className="mcc-sub">
            {copy(
              "memoryConsolidation.subtitle",
              "空闲时从近期对话整理出的草稿建议，只有你点击「确认记住」后才会正式生效。",
              "Draft suggestions gathered from recent conversations. Nothing takes effect until you confirm.",
            )}
          </p>
        </div>
        <button
          type="button"
          className="mcc-btn mcc-btn-ghost"
          disabled={disabled || refreshing || busyId !== null}
          data-testid="memory-consolidation-refresh"
          onClick={() => void load(true)}
        >
          {refreshing
            ? copy("memoryConsolidation.scanning", "整理中…", "Scanning…")
            : copy("memoryConsolidation.refresh", "重新整理", "Refresh")}
        </button>
      </div>

      <ul className="mcc-list">
        {proposals.map((proposal) => {
          const isBusy = busyId === proposal.proposal_id;
          const err = itemErrors[proposal.proposal_id];
          const hasComparison =
            Boolean(proposal.existing_statement) ||
            Boolean(proposal.duplicate_statements && proposal.duplicate_statements.length > 0);
          const inputVal = exceptionInputs[proposal.proposal_id] ?? "";
          const selectedExceptions = new Set(parseExceptionItems(inputVal));

          return (
            <li
              key={proposal.proposal_id}
              className="mcc-item"
              data-testid={`consolidation-proposal-${proposal.proposal_id}`}
              data-proposal-kind={proposal.kind}
            >
              <div className="mcc-item-top">
                <span className="mcc-kind-badge" data-kind={proposal.kind}>
                  {kindLabel(proposal.kind)}
                </span>
                <span className="mcc-target-label">{targetLabel(proposal.target)}</span>
              </div>

              {hasComparison ? (
                <div className="mcc-compare" data-testid={`consolidation-compare-${proposal.proposal_id}`}>
                  {proposal.existing_statement && (
                    <div className="mcc-compare-row">
                      <span className="mcc-compare-label">
                        {copy("memoryConsolidation.existingLabel", "原有偏好", "Current preference")}
                      </span>
                      <p className="mcc-compare-old">{proposal.existing_statement}</p>
                    </div>
                  )}
                  {proposal.duplicate_statements && proposal.duplicate_statements.length > 0 && (
                    <div className="mcc-compare-row">
                      <span className="mcc-compare-label">
                        {copy("memoryConsolidation.duplicatesLabel", "将合并的重复条目", "Duplicate entries to merge")}
                      </span>
                      <ul className="mcc-dups">
                        {proposal.duplicate_statements.map((dup, idx) => (
                          <li key={idx}>{dup}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                  <div className="mcc-compare-row">
                    <span className="mcc-compare-label">
                      {copy("memoryConsolidation.proposedLabel", "建议更新为", "Suggested update")}
                    </span>
                    <p className="mcc-compare-new">{proposal.statement}</p>
                  </div>
                </div>
              ) : (
                <p className="mcc-statement">{proposal.statement}</p>
              )}

              {proposal.source_excerpt && (
                <p className="mcc-excerpt">
                  {copy("memoryConsolidation.excerptPrefix", "对话摘录：{{text}}", "From chat: {{text}}", {
                    text: proposal.source_excerpt,
                  })}
                </p>
              )}

              <div className="mcc-exception-field">
                <label
                  className="mcc-exception-label"
                  htmlFor={`mcc-not-when-${proposal.proposal_id}`}
                >
                  {copy("memoryConsolidation.exceptionLabel", "例外条件（可选）", "Exception condition (optional)")}
                </label>
                <input
                  id={`mcc-not-when-${proposal.proposal_id}`}
                  type="text"
                  className="mcc-exception-input"
                  value={inputVal}
                  disabled={disabled || isBusy}
                  placeholder={copy(
                    "memoryConsolidation.exceptionPlaceholder",
                    "例如：对外正式汇报或法律条款除外",
                    "e.g. Except external formal reports or legal clauses",
                  )}
                  data-testid={`consolidation-exception-${proposal.proposal_id}`}
                  onChange={(e) =>
                    setExceptionInputs((prev) => ({
                      ...prev,
                      [proposal.proposal_id]: e.target.value,
                    }))
                  }
                />
                {proposal.not_when_candidates && proposal.not_when_candidates.length > 0 && (
                  <div className="mcc-candidate-chips">
                    {proposal.not_when_candidates.map((cand, idx) => {
                      const candItems = parseExceptionItems(cand);
                      const isSelected =
                        candItems.length > 0 &&
                        candItems.every((item) => selectedExceptions.has(item));
                      return (
                        <button
                          key={idx}
                          type="button"
                          className="mcc-candidate-chip"
                          aria-pressed={isSelected}
                          disabled={disabled || isBusy}
                          onClick={() =>
                            setExceptionInputs((prev) => ({
                              ...prev,
                              [proposal.proposal_id]: toggleExceptionCandidate(
                                prev[proposal.proposal_id] ?? "",
                                cand,
                              ),
                            }))
                          }
                        >
                          {cand}
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>

              {err && (
                <p
                  className="mcc-error"
                  role="alert"
                  data-testid={`consolidation-error-${proposal.proposal_id}`}
                >
                  {err}
                </p>
              )}

              <div className="mcc-actions">
                <button
                  type="button"
                  className="mcc-btn mcc-btn-ghost"
                  disabled={disabled || isBusy}
                  data-testid={`consolidation-dismiss-${proposal.proposal_id}`}
                  onClick={() => void handleDismiss(proposal)}
                >
                  {copy("memoryConsolidation.dismiss", "忽略", "Dismiss")}
                </button>
                <button
                  type="button"
                  className="mcc-btn mcc-btn-primary"
                  disabled={disabled || isBusy}
                  data-testid={`consolidation-accept-${proposal.proposal_id}`}
                  onClick={() => void handleAccept(proposal)}
                >
                  {isBusy
                    ? copy("memoryConsolidation.saving", "正在记住…", "Saving…")
                    : copy("memoryConsolidation.accept", "确认记住", "Confirm & remember")}
                </button>
              </div>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
