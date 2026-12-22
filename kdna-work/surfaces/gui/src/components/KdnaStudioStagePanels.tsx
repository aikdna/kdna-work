import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import {
  generateStudioStageA,
  lockStudioStageA,
  patchStudioStageA,
  runStudioStageBTriage,
  updateStudioGraph,
} from "../api/creationStudio";
import { parseLinesList } from "./KdnaStudioModel";
import { Icon } from "./Icon";
import type {
  StudioDraftSession,
  StudioRelationship,
  StudioRelationshipKind,
  StudioStageATopic,
} from "./KdnaStudioTypes";

const TIER_TITLE_KEYS: Record<1 | 2 | 3, string> = {
  1: "kdnaStudio.tier1Title",
  2: "kdnaStudio.tier2Title",
  3: "kdnaStudio.tier3Title",
};

const TIER_HINT_KEYS: Record<1 | 2 | 3, string> = {
  1: "kdnaStudio.tier1Hint",
  2: "kdnaStudio.tier2Hint",
  3: "kdnaStudio.tier3Hint",
};

const REL_KIND_KEYS: Record<StudioRelationshipKind, string> = {
  qualify: "kdnaStudio.relKind.qualify",
  conflict: "kdnaStudio.relKind.conflict",
  support: "kdnaStudio.relKind.support",
  complement: "kdnaStudio.relKind.complement",
};

export interface StageABlueprintPaneProps {
  session: StudioDraftSession;
  onSessionChange: (next: StudioDraftSession) => void;
  onLockSuccess: () => void;
  onReinterviewTopic: (topic: StudioStageATopic) => void;
}

export function StageABlueprintPane({
  session,
  onSessionChange,
  onLockSuccess,
  onReinterviewTopic,
}: StageABlueprintPaneProps) {
  const { t } = useTranslation();
  const blueprint = session.stage_a_blueprint || null;
  const [busyAction, setBusyAction] = useState<"idle" | "generate" | "patch" | "lock">("idle");
  const [notice, setNotice] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [editingTopicId, setEditingTopicId] = useState<string | null>(null);
  const [editFocus, setEditFocus] = useState("");
  const [editStance, setEditStance] = useState("");
  const [highestQDraft, setHighestQDraft] = useState(
    blueprint?.highest_question || session.highest_question || "",
  );
  const [assetBoundsDraft, setAssetBoundsDraft] = useState(
    blueprint?.asset_boundaries || session.asset_boundaries || "",
  );

  const busy = busyAction !== "idle";

  const handleGenerate = async (forceMapReduce = false) => {
    if (busy) return;
    setBusyAction("generate");
    setNotice(null);
    try {
      const res = await generateStudioStageA(session.draft_id, { force_map_reduce: forceMapReduce });
      if (!res.ok || !res.session) {
        setNotice({ tone: "error", text: res.error || t("kdnaStudio.stageAGenerateFailed") });
        return;
      }
      onSessionChange(res.session);
      setSelectedIds([]);
      setHighestQDraft(res.blueprint?.highest_question || res.session.highest_question || "");
      setAssetBoundsDraft(res.blueprint?.asset_boundaries || res.session.asset_boundaries || "");
      setNotice({
        tone: "ok",
        text: t("kdnaStudio.stageAGeneratedOk", {
          count: res.blueprint?.topics.length || 0,
        }),
      });
    } finally {
      setBusyAction("idle");
    }
  };

  const handleTierSelect = async (tier: 1 | 2 | 3) => {
    if (busy || !blueprint) return;
    setBusyAction("patch");
    setNotice(null);
    try {
      const res = await patchStudioStageA(session.draft_id, { selected_tier: tier });
      if (res.ok && res.session) onSessionChange(res.session);
    } finally {
      setBusyAction("idle");
    }
  };

  const handleSaveAssetMeta = async () => {
    if (busy || !blueprint) return;
    setBusyAction("patch");
    try {
      const res = await patchStudioStageA(session.draft_id, {
        highest_question: highestQDraft.trim(),
        asset_boundaries: assetBoundsDraft.trim(),
      });
      if (res.ok && res.session) onSessionChange(res.session);
    } finally {
      setBusyAction("idle");
    }
  };

  const handleDeleteTopic = async (topicId: string) => {
    if (busy || !blueprint) return;
    setBusyAction("patch");
    try {
      const res = await patchStudioStageA(session.draft_id, { delete_topic_ids: [topicId] });
      if (res.ok && res.session) {
        onSessionChange(res.session);
        setSelectedIds((prev) => prev.filter((id) => id !== topicId));
      }
    } finally {
      setBusyAction("idle");
    }
  };

  const handleMergeSelected = async () => {
    if (busy || !blueprint || selectedIds.length < 2) return;
    setBusyAction("patch");
    setNotice(null);
    try {
      const res = await patchStudioStageA(session.draft_id, { merge_topic_ids: selectedIds });
      if (res.ok && res.session) {
        onSessionChange(res.session);
        setSelectedIds([]);
        setNotice({ tone: "ok", text: t("kdnaStudio.stageAMergedOk") });
      }
    } finally {
      setBusyAction("idle");
    }
  };

  const handleSaveTopicEdit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy || !blueprint || !editingTopicId || !editFocus.trim()) return;
    setBusyAction("patch");
    try {
      const nextTopics = blueprint.topics.map((topic) =>
        topic.topic_id === editingTopicId
          ? { ...topic, focus: editFocus.trim(), stance: editStance.trim() }
          : topic,
      );
      const res = await patchStudioStageA(session.draft_id, { topics: nextTopics });
      if (res.ok && res.session) {
        onSessionChange(res.session);
        setEditingTopicId(null);
      }
    } finally {
      setBusyAction("idle");
    }
  };

  const handleLockBlueprint = async () => {
    if (busy) return;
    setBusyAction("lock");
    setNotice(null);
    try {
      const res = await lockStudioStageA(session.draft_id, { auto_ready_clear: false });
      if (!res.ok || !res.session) {
        setNotice({ tone: "error", text: res.error || t("kdnaStudio.stageALockFailed") });
        return;
      }
      onSessionChange(res.session);
      onLockSuccess();
    } finally {
      setBusyAction("idle");
    }
  };

  const currentTier = blueprint?.selected_tier ?? session.tier ?? 1;

  return (
    <div className="kdna-stage-a-panel hairline-scroll" data-testid="kdna-stage-a-panel">
      <div className="kdna-stage-banner">
        <div>
          <h3>{t("kdnaStudio.stageATitle")}</h3>
          <p>{t("kdnaStudio.stageASubtitle")}</p>
        </div>
        <div className="kdna-stage-banner-actions">
          <button
            type="button"
            className="kdna-studio-secondary"
            disabled={busy}
            onClick={() => void handleGenerate(false)}
            data-testid="kdna-stage-a-generate-btn"
          >
            <Icon name="sparkle" size={14} />
            <span>
              {busyAction === "generate"
                ? t("kdnaStudio.stageAGenerating")
                : blueprint
                  ? t("kdnaStudio.stageARegenerate")
                  : t("kdnaStudio.stageAGenerate")}
            </span>
          </button>
        </div>
      </div>

      {notice && (
        <p
          role={notice.tone === "error" ? "alert" : "status"}
          className={notice.tone === "error" ? "kdna-studio-form-error" : "kdna-studio-inline-status"}
          data-testid="kdna-stage-a-notice"
        >
          {notice.text}
        </p>
      )}

      {!blueprint ? (
        <div className="kdna-studio-empty-document" data-testid="kdna-stage-a-empty">
          <h3>{t("kdnaStudio.stageAEmptyTitle")}</h3>
          <p>{t("kdnaStudio.stageAEmptyHint")}</p>
          <button
            type="button"
            className="kdna-studio-primary"
            disabled={busy}
            onClick={() => void handleGenerate(false)}
            data-testid="kdna-stage-a-empty-generate"
          >
            <Icon name="sparkle" size={14} />
            <span>{t("kdnaStudio.stageAGenerate")}</span>
          </button>
        </div>
      ) : (
        <>
          {/* Map-Reduce & Tier 1/2/3 selector */}
          <div className="kdna-stage-tier-box" data-testid="kdna-stage-a-tier-box">
            <div className="kdna-stage-tier-header">
              <strong>{t("kdnaStudio.tierSelectorTitle")}</strong>
              {blueprint.map_reduce_used && (
                <span className="kdna-stage-pill" data-testid="kdna-stage-a-mr-badge">
                  {t("kdnaStudio.mapReduceBadge", {
                    claims: blueprint.raw_claims_count,
                    conflicts: blueprint.conflicts_resolved,
                  })}
                </span>
              )}
            </div>
            <div className="kdna-tier-switcher" role="group" aria-label={t("kdnaStudio.tierSelectorTitle")}>
              {([1, 2, 3] as const).map((tierNum) => (
                <button
                  key={tierNum}
                  type="button"
                  aria-pressed={currentTier === tierNum}
                  className={`kdna-tier-btn${currentTier === tierNum ? " is-active" : ""}`}
                  disabled={busy}
                  onClick={() => void handleTierSelect(tierNum)}
                  data-testid={`kdna-tier-${tierNum}`}
                >
                  <strong>{t(TIER_TITLE_KEYS[tierNum])}</strong>
                  <small>{t(TIER_HINT_KEYS[tierNum])}</small>
                </button>
              ))}
            </div>
            {blueprint.tier_rationale && (
              <p className="kdna-stage-rationale">{blueprint.tier_rationale}</p>
            )}
          </div>

          {/* Asset-level highest question & boundaries */}
          <div className="kdna-stage-meta-grid">
            <label className="kdna-studio-field">
              <span>{t("kdnaStudio.highestQuestionLabel")}</span>
              <input
                type="text"
                value={highestQDraft}
                placeholder={t("kdnaStudio.highestQuestionPlaceholder")}
                onChange={(e) => setHighestQDraft(e.target.value)}
                onBlur={() => void handleSaveAssetMeta()}
                data-testid="kdna-stage-a-highest-q"
              />
            </label>
            <label className="kdna-studio-field">
              <span>{t("kdnaStudio.assetBoundariesLabel")}</span>
              <input
                type="text"
                value={assetBoundsDraft}
                placeholder={t("kdnaStudio.assetBoundariesPlaceholder")}
                onChange={(e) => setAssetBoundsDraft(e.target.value)}
                onBlur={() => void handleSaveAssetMeta()}
                data-testid="kdna-stage-a-boundaries"
              />
            </label>
          </div>

          {/* Topic selection toolbar (merge) */}
          <div className="kdna-stage-topic-bar">
            <span>{t("kdnaStudio.stageATopicCount", { count: blueprint.topics.length })}</span>
            {selectedIds.length >= 2 && (
              <button
                type="button"
                className="kdna-studio-secondary"
                disabled={busy}
                onClick={() => void handleMergeSelected()}
                data-testid="kdna-stage-a-merge-btn"
              >
                <Icon name="branch" size={14} />
                <span>{t("kdnaStudio.stageAMergeSelected", { count: selectedIds.length })}</span>
              </button>
            )}
          </div>

          {/* Candidate topic cards */}
          <div className="kdna-stage-topic-list" data-testid="kdna-stage-a-topics">
            {blueprint.topics.map((topic) => {
              const checked = selectedIds.includes(topic.topic_id);
              const isEditing = editingTopicId === topic.topic_id;
              return (
                <article
                  key={topic.topic_id}
                  className={`kdna-stage-topic-card${checked ? " is-selected" : ""}`}
                  data-testid={`kdna-stage-a-topic-${topic.topic_id}`}
                >
                  {isEditing ? (
                    <form className="kdna-stage-topic-edit" onSubmit={(e) => void handleSaveTopicEdit(e)}>
                      <input
                        type="text"
                        value={editFocus}
                        onChange={(e) => setEditFocus(e.target.value)}
                        aria-label={t("kdnaStudio.editFocus")}
                        data-testid={`kdna-stage-a-edit-focus-${topic.topic_id}`}
                      />
                      <textarea
                        rows={2}
                        value={editStance}
                        onChange={(e) => setEditStance(e.target.value)}
                        aria-label={t("kdnaStudio.editStatement")}
                        data-testid={`kdna-stage-a-edit-stance-${topic.topic_id}`}
                      />
                      <div className="kdna-studio-editor-actions">
                        <button type="submit" className="kdna-studio-primary" disabled={busy}>
                          {t("kdnaStudio.saveJudgment")}
                        </button>
                        <button
                          type="button"
                          className="kdna-studio-text-button"
                          onClick={() => setEditingTopicId(null)}
                        >
                          {t("kdnaStudio.cancel")}
                        </button>
                      </div>
                    </form>
                  ) : (
                    <>
                      <div className="kdna-stage-topic-head">
                        <label className="kdna-stage-topic-check">
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={(e) =>
                              setSelectedIds((prev) =>
                                e.target.checked
                                  ? [...prev, topic.topic_id]
                                  : prev.filter((id) => id !== topic.topic_id),
                              )
                            }
                            data-testid={`kdna-stage-a-select-${topic.topic_id}`}
                          />
                          <strong>{topic.focus}</strong>
                        </label>
                        <div className="kdna-stage-topic-badges">
                          <span className="kdna-rank-badge" data-rank={topic.highest_rank}>
                            {t("kdnaStudio.rankBadge", { rank: topic.highest_rank })}
                          </span>
                          <span className="kdna-stage-pill">
                            {t("kdnaStudio.sourceCountBadge", { count: topic.source_count })}
                          </span>
                          {topic.has_conflict && (
                            <span className="kdna-warn-pill">{t("kdnaStudio.flagConflict")}</span>
                          )}
                          {topic.missing_brake && (
                            <span className="kdna-warn-pill">{t("kdnaStudio.flagMissingBrake")}</span>
                          )}
                        </div>
                      </div>
                      <p className="kdna-stage-topic-stance">{topic.stance}</p>
                      {topic.conflict_summary && (
                        <p className="kdna-stage-topic-conflict">{topic.conflict_summary}</p>
                      )}
                      <div className="kdna-stage-topic-actions">
                        <button
                          type="button"
                          className="kdna-adoption-btn"
                          onClick={() => {
                            setEditingTopicId(topic.topic_id);
                            setEditFocus(topic.focus);
                            setEditStance(topic.stance);
                          }}
                          data-testid={`kdna-stage-a-edit-${topic.topic_id}`}
                        >
                          <Icon name="pencil" size={12} />
                          <span>{t("kdnaStudio.reviseInlineAction")}</span>
                        </button>
                        <button
                          type="button"
                          className="kdna-adoption-btn"
                          onClick={() => onReinterviewTopic(topic)}
                          data-testid={`kdna-stage-a-reinterview-${topic.topic_id}`}
                        >
                          <Icon name="chat" size={12} />
                          <span>{t("kdnaStudio.stageAReinterview")}</span>
                        </button>
                        <button
                          type="button"
                          className="kdna-studio-text-button"
                          disabled={busy}
                          onClick={() => void handleDeleteTopic(topic.topic_id)}
                          data-testid={`kdna-stage-a-delete-${topic.topic_id}`}
                        >
                          <Icon name="trash" size={12} />
                          <span>{t("kdnaStudio.remove")}</span>
                        </button>
                      </div>
                    </>
                  )}
                </article>
              );
            })}
          </div>

          <div className="kdna-stage-a-footer">
            <button
              type="button"
              className="kdna-studio-primary"
              disabled={busy || blueprint.topics.length === 0}
              onClick={() => void handleLockBlueprint()}
              data-testid="kdna-stage-a-lock-btn"
            >
              <span>
                {busyAction === "lock"
                  ? t("kdnaStudio.stageALocking")
                  : t("kdnaStudio.stageALockAndExpand")}
              </span>
              <Icon name="chevronRight" size={14} />
            </button>
          </div>
        </>
      )}
    </div>
  );
}

export interface StageBTriageHeaderProps {
  session: StudioDraftSession;
  onSessionChange: (next: StudioDraftSession) => void;
}

export function StageBTriageHeader({ session, onSessionChange }: StageBTriageHeaderProps) {
  const { t } = useTranslation();
  const [running, setRunning] = useState(false);
  const triage = session.stage_b_triage || null;

  const handleRunTriage = async () => {
    if (running) return;
    setRunning(true);
    try {
      const res = await runStudioStageBTriage(session.draft_id, { auto_ready_clear: false });
      if (res.ok && res.session) onSessionChange(res.session);
    } finally {
      setRunning(false);
    }
  };

  return (
    <div className="kdna-stage-b-verification" data-testid="kdna-stage-b-verification">
      <div className="kdna-stage-b-row">
        <div className="kdna-stage-b-pills">
          <span className="kdna-stage-pill" data-testid="kdna-stage-b-tier-pill">
            {t(TIER_TITLE_KEYS[session.tier ?? 1])}
          </span>
          {triage ? (
            <>
              <span
                className={
                  triage.quote_audit.rejected_quotes > 0 ? "kdna-warn-pill" : "kdna-ok-pill"
                }
                data-testid="kdna-stage-b-quote-pill"
              >
                {triage.quote_audit.rejected_quotes > 0
                  ? t("kdnaStudio.stageBQuotesRejected", {
                      rejected: triage.quote_audit.rejected_quotes,
                      verified: triage.quote_audit.verified_quotes,
                    })
                  : t("kdnaStudio.stageBQuotesAllOk", {
                      verified: triage.quote_audit.verified_quotes,
                    })}
              </span>
              {triage.cli_validate_input.available && (
                <span
                  className={triage.cli_validate_input.ok ? "kdna-ok-pill" : "kdna-warn-pill"}
                  data-testid="kdna-stage-b-cli-input"
                >
                  {t("kdnaStudio.stageBCliInput", {
                    advisories: triage.cli_validate_input.advisories.length,
                  })}
                </span>
              )}
              {triage.cli_validate_system.available && (
                <span
                  className={triage.cli_validate_system.ok ? "kdna-ok-pill" : "kdna-warn-pill"}
                  data-testid="kdna-stage-b-cli-system"
                >
                  {t("kdnaStudio.stageBCliSystem", {
                    warnings: triage.cli_validate_system.warnings.length,
                  })}
                </span>
              )}
            </>
          ) : (
            <span className="kdna-stage-pill">{t("kdnaStudio.stageBNotRunYet")}</span>
          )}
        </div>
        <button
          type="button"
          className="kdna-studio-ghost-btn"
          disabled={running || session.judgments.length === 0}
          onClick={() => void handleRunTriage()}
          data-testid="kdna-stage-b-retriage-btn"
        >
          <Icon name="audit" size={14} />
          <span>{running ? t("kdnaStudio.stageBRunning") : t("kdnaStudio.stageBRunAction")}</span>
        </button>
      </div>

      {triage && triage.cli_validate_input.advisories.length > 0 && (
        <details className="kdna-stage-b-advisories" data-testid="kdna-stage-b-advisories">
          <summary>
            {t("kdnaStudio.stageBAdvisoriesToggle", {
              count: triage.cli_validate_input.advisories.length,
            })}
          </summary>
          <ul>
            {triage.cli_validate_input.advisories.map((adv, idx) => (
              <li key={`${adv.code || "adv"}-${idx}`}>
                <strong>{adv.code || adv.path}</strong>: {adv.message}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

export interface HybridGraphPanelProps {
  session: StudioDraftSession;
  onSessionChange: (next: StudioDraftSession) => void;
}

export function HybridGraphPanel({ session, onSessionChange }: HybridGraphPanelProps) {
  const { t } = useTranslation();
  const tier = session.tier ?? 1;
  const activeJudgments = session.judgments.filter((j) => j.adoption !== "set_aside");
  const relationships = session.relationships || [];
  const sections = session.reading_sections || [];

  const [saving, setSaving] = useState(false);
  const [highestQ, setHighestQ] = useState(session.highest_question || "");
  const [assetBounds, setAssetBounds] = useState(session.asset_boundaries || "");
  const [worldviewText, setWorldviewText] = useState(session.worldview.join("\n"));
  const [valueOrderText, setValueOrderText] = useState(session.value_order.join("\n"));
  const [relKind, setRelKind] = useState<StudioRelationshipKind>("qualify");
  const [relFrom, setRelFrom] = useState(activeJudgments[0]?.id || "");
  const [relTo, setRelTo] = useState(activeJudgments[1]?.id || "");
  const [relStmt, setRelStmt] = useState("");

  const handleTierSwitch = async (nextTier: 1 | 2 | 3) => {
    if (saving) return;
    setSaving(true);
    try {
      const res = await updateStudioGraph(session.draft_id, { tier: nextTier });
      if (res.ok && res.session) onSessionChange(res.session);
    } finally {
      setSaving(false);
    }
  };

  const handleSaveStructure = async (event: FormEvent) => {
    event.preventDefault();
    if (saving) return;
    setSaving(true);
    try {
      const res = await updateStudioGraph(session.draft_id, {
        tier,
        highest_question: highestQ.trim(),
        asset_boundaries: assetBounds.trim(),
        worldview: parseLinesList(worldviewText),
        value_order: parseLinesList(valueOrderText),
      });
      if (res.ok && res.session) onSessionChange(res.session);
    } finally {
      setSaving(false);
    }
  };

  const handleAddRelationship = async () => {
    if (saving || !relFrom || !relTo || relFrom === relTo || !relStmt.trim()) return;
    setSaving(true);
    try {
      const nextRels: StudioRelationship[] = [
        ...relationships,
        {
          id: `rel:${relationships.length + 1}:${relKind}`,
          kind: relKind,
          from: relFrom,
          to: relTo,
          statement: relStmt.trim(),
        },
      ];
      const res = await updateStudioGraph(session.draft_id, {
        tier: tier <= 1 ? 2 : tier,
        relationships: nextRels,
      });
      if (res.ok && res.session) {
        onSessionChange(res.session);
        setRelStmt("");
      }
    } finally {
      setSaving(false);
    }
  };

  const handleDeleteRelationship = async (relId: string) => {
    if (saving) return;
    setSaving(true);
    try {
      const nextRels = relationships.filter((r) => r.id !== relId);
      const res = await updateStudioGraph(session.draft_id, { relationships: nextRels });
      if (res.ok && res.session) onSessionChange(res.session);
    } finally {
      setSaving(false);
    }
  };

  return (
    <details className="kdna-graph-structure" data-testid="kdna-graph-structure" open={tier >= 2}>
      <summary>
        <Icon name="branch" size={14} />
        <span>
          {t("kdnaStudio.graphStructureSummary", {
            tier,
            rels: relationships.length,
            sections: sections.length,
          })}
        </span>
      </summary>

      <div className="kdna-graph-body">
        <div className="kdna-tier-switcher kdna-tier-switcher-compact" role="group">
          {([1, 2, 3] as const).map((tierNum) => (
            <button
              key={tierNum}
              type="button"
              aria-pressed={tier === tierNum}
              className={`kdna-tier-btn${tier === tierNum ? " is-active" : ""}`}
              disabled={saving}
              onClick={() => void handleTierSwitch(tierNum)}
              data-testid={`kdna-graph-tier-${tierNum}`}
            >
              <strong>{t(TIER_TITLE_KEYS[tierNum])}</strong>
            </button>
          ))}
        </div>

        {tier <= 1 ? (
          <p className="kdna-stage-rationale" data-testid="kdna-graph-tier1-restraint">
            {t("kdnaStudio.graphTier1RestraintHint")}
          </p>
        ) : (
          <div className="kdna-graph-tier23-editor" data-testid="kdna-graph-tier23-editor">
            <form className="kdna-graph-form" onSubmit={(e) => void handleSaveStructure(e)}>
              <label className="kdna-studio-field">
                <span>{t("kdnaStudio.highestQuestionLabel")}</span>
                <input
                  type="text"
                  value={highestQ}
                  onChange={(e) => setHighestQ(e.target.value)}
                  data-testid="kdna-graph-highest-q"
                />
              </label>
              <label className="kdna-studio-field">
                <span>{t("kdnaStudio.assetBoundariesLabel")}</span>
                <input
                  type="text"
                  value={assetBounds}
                  onChange={(e) => setAssetBounds(e.target.value)}
                  data-testid="kdna-graph-boundaries"
                />
              </label>
              <label className="kdna-studio-field">
                <span>{t("kdnaStudio.worldviewLabel")}</span>
                <textarea
                  rows={2}
                  value={worldviewText}
                  onChange={(e) => setWorldviewText(e.target.value)}
                  data-testid="kdna-graph-worldview"
                />
              </label>
              <label className="kdna-studio-field">
                <span>{t("kdnaStudio.valueOrderLabel")}</span>
                <textarea
                  rows={2}
                  value={valueOrderText}
                  onChange={(e) => setValueOrderText(e.target.value)}
                  data-testid="kdna-graph-value-order"
                />
              </label>
              <button
                type="submit"
                className="kdna-studio-secondary"
                disabled={saving}
                data-testid="kdna-graph-save-btn"
              >
                {saving ? t("kdnaStudio.savingJudgment") : t("kdnaStudio.graphSaveAction")}
              </button>
            </form>

            {/* Relationships list + quick add */}
            <div className="kdna-graph-rels">
              <h4>{t("kdnaStudio.graphRelationshipsTitle", { count: relationships.length })}</h4>
              {relationships.map((rel) => (
                <div key={rel.id} className="kdna-graph-rel-row" data-testid={`kdna-rel-row-${rel.id}`}>
                  <span className="kdna-stage-pill">{t(REL_KIND_KEYS[rel.kind])}</span>
                  <span className="kdna-graph-rel-text">
                    <strong>{rel.from} → {rel.to}</strong>
                    {rel.statement && <small>{rel.statement}</small>}
                  </span>
                  <button
                    type="button"
                    aria-label={t("kdnaStudio.remove")}
                    disabled={saving}
                    onClick={() => void handleDeleteRelationship(rel.id)}
                  >
                    <Icon name="x" size={13} />
                  </button>
                </div>
              ))}
              {activeJudgments.length >= 2 && (
                <div className="kdna-graph-rel-add">
                  <select
                    value={relKind}
                    onChange={(e) => setRelKind(e.target.value as StudioRelationshipKind)}
                    aria-label={t("kdnaStudio.graphRelKindLabel")}
                    data-testid="kdna-rel-kind-select"
                  >
                    <option value="qualify">{t("kdnaStudio.relKind.qualify")}</option>
                    <option value="conflict">{t("kdnaStudio.relKind.conflict")}</option>
                    <option value="support">{t("kdnaStudio.relKind.support")}</option>
                    <option value="complement">{t("kdnaStudio.relKind.complement")}</option>
                  </select>
                  <select
                    value={relFrom}
                    onChange={(e) => setRelFrom(e.target.value)}
                    aria-label={t("kdnaStudio.graphRelFromLabel")}
                    data-testid="kdna-rel-from-select"
                  >
                    {activeJudgments.map((j) => (
                      <option key={j.id} value={j.id}>
                        {j.focus || j.id}
                      </option>
                    ))}
                  </select>
                  <select
                    value={relTo}
                    onChange={(e) => setRelTo(e.target.value)}
                    aria-label={t("kdnaStudio.graphRelToLabel")}
                    data-testid="kdna-rel-to-select"
                  >
                    {activeJudgments.map((j) => (
                      <option key={j.id} value={j.id}>
                        {j.focus || j.id}
                      </option>
                    ))}
                  </select>
                  <input
                    type="text"
                    value={relStmt}
                    placeholder={t("kdnaStudio.graphRelStatementPlaceholder")}
                    onChange={(e) => setRelStmt(e.target.value)}
                    data-testid="kdna-rel-stmt-input"
                  />
                  <button
                    type="button"
                    className="kdna-studio-secondary"
                    disabled={saving || !relFrom || !relTo || relFrom === relTo || !relStmt.trim()}
                    onClick={() => void handleAddRelationship()}
                    data-testid="kdna-rel-add-btn"
                  >
                    <Icon name="plus" size={13} />
                    <span>{t("kdnaStudio.graphRelAdd")}</span>
                  </button>
                </div>
              )}
            </div>

            {/* Reading Sections (lightweight accessible move up/down & judgment section reassignment) */}
            {sections.length > 0 && (
              <div className="kdna-graph-sections" data-testid="kdna-graph-sections">
                <h4>{t("kdnaStudio.graphSectionsTitle", { count: sections.length })}</h4>
                <ul>
                  {sections.map((sec, secIdx) => (
                    <li key={sec.id} data-testid={`kdna-sec-row-${sec.id}`}>
                      <div className="kdna-sec-row-head">
                        <strong>{sec.title}</strong>
                        <div className="kdna-sec-row-controls">
                          <button
                            type="button"
                            className="kdna-studio-text-button"
                            disabled={saving || secIdx === 0}
                            aria-label={t("kdnaStudio.sectionMoveUp")}
                            onClick={() => {
                              if (saving || secIdx <= 0) return;
                              const next = [...sections];
                              const [moved] = next.splice(secIdx, 1);
                              next.splice(secIdx - 1, 0, moved);
                              void (async () => {
                                setSaving(true);
                                try {
                                  const res = await updateStudioGraph(session.draft_id, { reading_sections: next });
                                  if (res.ok && res.session) onSessionChange(res.session);
                                } finally {
                                  setSaving(false);
                                }
                              })();
                            }}
                            data-testid={`kdna-sec-up-${sec.id}`}
                          >
                            {t("kdnaStudio.sectionMoveUp")}
                          </button>
                          <button
                            type="button"
                            className="kdna-studio-text-button"
                            disabled={saving || secIdx === sections.length - 1}
                            aria-label={t("kdnaStudio.sectionMoveDown")}
                            onClick={() => {
                              if (saving || secIdx >= sections.length - 1) return;
                              const next = [...sections];
                              const [moved] = next.splice(secIdx, 1);
                              next.splice(secIdx + 1, 0, moved);
                              void (async () => {
                                setSaving(true);
                                try {
                                  const res = await updateStudioGraph(session.draft_id, { reading_sections: next });
                                  if (res.ok && res.session) onSessionChange(res.session);
                                } finally {
                                  setSaving(false);
                                }
                              })();
                            }}
                            data-testid={`kdna-sec-down-${sec.id}`}
                          >
                            {t("kdnaStudio.sectionMoveDown")}
                          </button>
                        </div>
                      </div>
                      <div className="kdna-sec-judgments">
                        {sec.judgments.map((jid) => (
                          <div key={jid} className="kdna-sec-judgment-chip">
                            <span>{jid}</span>
                            {sections.length > 1 && (
                              <select
                                value={sec.id}
                                disabled={saving}
                                aria-label={t("kdnaStudio.sectionReassignLabel")}
                                onChange={(e) => {
                                  const targetSecId = e.target.value;
                                  if (targetSecId === sec.id) return;
                                  const next = sections.map((s) => {
                                    const filtered = s.judgments.filter((id) => id !== jid);
                                    if (s.id === targetSecId) {
                                      return { ...s, judgments: [...filtered, jid] };
                                    }
                                    return { ...s, judgments: filtered };
                                  });
                                  void (async () => {
                                    setSaving(true);
                                    try {
                                      const res = await updateStudioGraph(session.draft_id, { reading_sections: next });
                                      if (res.ok && res.session) onSessionChange(res.session);
                                    } finally {
                                      setSaving(false);
                                    }
                                  })();
                                }}
                                data-testid={`kdna-sec-reassign-${jid}`}
                              >
                                {sections.map((opt) => (
                                  <option key={opt.id} value={opt.id}>
                                    {opt.title}
                                  </option>
                                ))}
                              </select>
                            )}
                          </div>
                        ))}
                      </div>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        )}
      </div>
    </details>
  );
}
