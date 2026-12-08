import { useCallback, useEffect, useMemo, useState, type FormEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import {
  getStudioHealth,
  runStudioSandboxAB,
  studioAudioUrl,
  writebackStudioSandbox,
} from "../api/creationStudio";
import { Icon } from "./Icon";
import type {
  StudioDraftSession,
  StudioEvidenceTarget,
  StudioHealthMetrics,
  StudioSandboxABResult,
  StudioSandboxQuestion,
} from "./KdnaStudioTypes";

function highlightQuote(text: string, quote?: string): { matched: boolean; nodes: ReactNode } {
  const source = text || "";
  const needle = (quote || "").trim();
  if (!needle || !source) {
    return { matched: false, nodes: source };
  }
  const directIdx = source.indexOf(needle);
  if (directIdx >= 0) {
    const start = Math.max(0, directIdx - 140);
    const end = Math.min(source.length, directIdx + needle.length + 180);
    const prefix = (start > 0 ? "…" : "") + source.slice(start, directIdx);
    const hit = source.slice(directIdx, directIdx + needle.length);
    const suffix = source.slice(directIdx + needle.length, end) + (end < source.length ? "…" : "");
    return {
      matched: true,
      nodes: (
        <>
          {prefix}
          <mark className="kdna-evidence-mark" data-testid="kdna-evidence-highlight">
            {hit}
          </mark>
          {suffix}
        </>
      ),
    };
  }
  // Fallback: normalize whitespace for line-wrapped verbatim quotes
  const collapsedNeedle = needle.replace(/\s+/g, " ");
  const collapsedSource = source.replace(/\s+/g, " ");
  const normIdx = collapsedSource.indexOf(collapsedNeedle);
  if (normIdx >= 0) {
    const start = Math.max(0, normIdx - 140);
    const end = Math.min(collapsedSource.length, normIdx + collapsedNeedle.length + 180);
    const prefix = (start > 0 ? "…" : "") + collapsedSource.slice(start, normIdx);
    const hit = collapsedSource.slice(normIdx, normIdx + collapsedNeedle.length);
    const suffix =
      collapsedSource.slice(normIdx + collapsedNeedle.length, end) +
      (end < collapsedSource.length ? "…" : "");
    return {
      matched: true,
      nodes: (
        <>
          {prefix}
          <mark className="kdna-evidence-mark" data-testid="kdna-evidence-highlight">
            {hit}
          </mark>
          {suffix}
        </>
      ),
    };
  }
  return {
    matched: false,
    nodes: source.length > 360 ? `${source.slice(0, 360)}…` : source,
  };
}

function formatDurationShort(ms?: number): string {
  if (!ms || !Number.isFinite(ms) || ms <= 0) return "0:00";
  const totalSec = Math.max(1, Math.round(ms / 1000));
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  return `${mins}:${secs.toString().padStart(2, "0")}`;
}

export function EvidenceInspectorPane({
  session,
  evidenceTarget,
  onClearTarget,
  onOpenMaterials,
}: {
  session: StudioDraftSession;
  evidenceTarget: StudioEvidenceTarget | null;
  onClearTarget: () => void;
  onOpenMaterials: () => void;
}) {
  const { t } = useTranslation();

  const voiceItems = useMemo(() => {
    const items = session.messages
      .filter((m) => m.role === "user" && (m.kind === "voice" || Boolean(m.audio_url) || Boolean(m.raw_text)))
      .map((msg) => {
        const text = msg.raw_text || msg.text || "";
        const h1 = highlightQuote(text, evidenceTarget?.quote);
        const h2 = !h1.matched && msg.text && msg.text !== text
          ? highlightQuote(msg.text, evidenceTarget?.quote)
          : h1;
        const refMatch = Boolean(
          evidenceTarget?.sourceRef &&
            (evidenceTarget.sourceRef.includes(msg.id) ||
              (msg.audio_id && evidenceTarget.sourceRef.includes(msg.audio_id))),
        );
        return {
          msg,
          matched: h2.matched || refMatch,
          nodes: h2.matched ? h2.nodes : h1.nodes,
          audioSrc: studioAudioUrl(msg.audio_url),
        };
      });
    return items.sort((a, b) => Number(b.matched) - Number(a.matched));
  }, [session.messages, evidenceTarget]);

  const materialItems = useMemo(() => {
    const items = session.materials.map((mat) => {
      const fullText = mat.original_text || (mat.chunks || []).join("\n\n");
      const h = highlightQuote(fullText, evidenceTarget?.quote);
      const refTarget = (evidenceTarget?.sourceRef || "").trim();
      const refMatch = Boolean(
        refTarget &&
          (mat.material_id === refTarget ||
            mat.unit_id === refTarget ||
            mat.title === refTarget ||
            (mat.uri && mat.uri.includes(refTarget)) ||
            refTarget.includes(mat.material_id) ||
            (mat.title && refTarget.includes(mat.title))),
      );
      return {
        mat,
        matched: h.matched || refMatch,
        nodes: h.nodes,
        hasText: Boolean(fullText.trim()),
      };
    });
    return items.sort((a, b) => Number(b.matched) - Number(a.matched));
  }, [session.materials, evidenceTarget]);

  const totalMatches =
    voiceItems.filter((v) => v.matched).length + materialItems.filter((m) => m.matched).length;

  return (
    <div className="kdna-evidence-pane hairline-scroll" data-testid="kdna-evidence-inspector">
      <div className="kdna-evidence-header">
        <div>
          <h3>{t("kdnaStudio.evidenceTitle")}</h3>
          <p>{t("kdnaStudio.evidenceHint")}</p>
        </div>
        <button
          type="button"
          className="kdna-studio-ghost-btn"
          onClick={onOpenMaterials}
          data-testid="kdna-evidence-add-material"
        >
          <Icon name="folder" size={14} />
          <span>{t("kdnaStudio.attachMaterial")}</span>
        </button>
      </div>

      {evidenceTarget && (
        <div className="kdna-evidence-target-banner" data-testid="kdna-evidence-target-banner">
          <div className="kdna-evidence-target-head">
            <strong>{t("kdnaStudio.evidenceActiveTarget")}</strong>
            <button
              type="button"
              className="kdna-studio-text-button"
              onClick={onClearTarget}
              data-testid="kdna-evidence-clear-target"
            >
              {t("kdnaStudio.evidenceClearTarget")}
            </button>
          </div>
          {evidenceTarget.quote && (
            <blockquote className="kdna-evidence-target-quote">“{evidenceTarget.quote}”</blockquote>
          )}
          {evidenceTarget.sourceRef && (
            <small className="kdna-evidence-target-ref">
              {t("kdnaStudio.sourceRefsLabel")}: {evidenceTarget.sourceRef}
            </small>
          )}
          {totalMatches === 0 && (
            <small className="kdna-evidence-no-hit" data-testid="kdna-evidence-no-hit">
              {t("kdnaStudio.evidenceNoExactHit")}
            </small>
          )}
        </div>
      )}

      {voiceItems.length === 0 && materialItems.length === 0 ? (
        <div className="kdna-evidence-empty" data-testid="kdna-evidence-empty">
          <Icon name="quote" size={18} />
          <p>{t("kdnaStudio.evidenceEmpty")}</p>
        </div>
      ) : (
        <>
          {voiceItems.length > 0 && (
            <section className="kdna-evidence-section" data-testid="kdna-evidence-voice-list">
              <h4>{t("kdnaStudio.evidenceVoiceSection", { count: voiceItems.length })}</h4>
              {voiceItems.map(({ msg, matched, nodes, audioSrc }) => (
                <article
                  key={msg.id}
                  className={`kdna-evidence-card${matched ? " is-matched" : ""}`}
                  data-testid={matched ? "kdna-evidence-audio-hit" : `kdna-evidence-voice-${msg.id}`}
                  data-matched={matched ? "true" : "false"}
                >
                  <header className="kdna-evidence-card-head">
                    <span className="kdna-evidence-kind">
                      <Icon name="mic" size={13} />
                      {t("kdnaStudio.evidenceVoiceLabel")}
                    </span>
                    <small>{formatDurationShort(msg.audio_duration_ms)}</small>
                  </header>
                  {audioSrc && (
                    <audio
                      className="kdna-evidence-audio-player"
                      controls
                      preload="metadata"
                      src={audioSrc}
                      data-testid={`kdna-evidence-audio-player-${msg.id}`}
                    />
                  )}
                  <p className="kdna-evidence-excerpt">{nodes}</p>
                </article>
              ))}
            </section>
          )}

          {materialItems.length > 0 && (
            <section className="kdna-evidence-section" data-testid="kdna-evidence-material-list">
              <h4>{t("kdnaStudio.evidenceMaterialSection", { count: materialItems.length })}</h4>
              {materialItems.map(({ mat, matched, nodes, hasText }) => (
                <article
                  key={mat.material_id}
                  className={`kdna-evidence-card${matched ? " is-matched" : ""}`}
                  data-testid={`kdna-evidence-material-${mat.material_id}`}
                  data-matched={matched ? "true" : "false"}
                >
                  <header className="kdna-evidence-card-head">
                    <strong>{mat.title}</strong>
                    <div className="kdna-evidence-badges">
                      {typeof mat.authority_rank === "number" && (
                        <span className="kdna-rank-badge" data-rank={mat.authority_rank}>
                          {t("kdnaStudio.rankBadge", { rank: mat.authority_rank })}
                        </span>
                      )}
                      {mat.sha256 && <code>{mat.sha256.replace(/^sha256:/, "").slice(0, 8)}</code>}
                    </div>
                  </header>
                  {hasText ? (
                    <p className="kdna-evidence-excerpt">{nodes}</p>
                  ) : (
                    <p className="kdna-evidence-excerpt is-muted">
                      {mat.uri || mat.filename || mat.material_id}
                    </p>
                  )}
                </article>
              ))}
            </section>
          )}
        </>
      )}
    </div>
  );
}

const HEALTH_STATUS_LABELS = {
  good: "kdnaStudio.healthStatusGood",
  warn: "kdnaStudio.healthStatusWarn",
  risk: "kdnaStudio.healthStatusRisk",
  exempt: "kdnaStudio.healthStatusExempt",
  empty: "kdnaStudio.healthStatusEmpty",
  unavailable: "kdnaStudio.healthStatusPending",
  pending_compile: "kdnaStudio.healthStatusPending",
} as const;

function healthStatusKey(status: string | undefined): string {
  if (status && status in HEALTH_STATUS_LABELS) {
    return HEALTH_STATUS_LABELS[status as keyof typeof HEALTH_STATUS_LABELS];
  }
  return "kdnaStudio.healthStatusPending";
}

const QUESTION_KIND_LABELS = {
  routine: "kdnaStudio.sandboxKindRoutine",
  boundary_clash: "kdnaStudio.sandboxKindBoundary",
  out_of_scope: "kdnaStudio.sandboxKindOutOfScope",
} as const;

function questionKindKey(kind: string): string {
  if (kind in QUESTION_KIND_LABELS) {
    return QUESTION_KIND_LABELS[kind as keyof typeof QUESTION_KIND_LABELS];
  }
  return "kdnaStudio.sandboxKindRoutine";
}

const BRAKE_FIELD_LABELS = {
  boundaries: "kdnaStudio.boundariesLabel",
  exceptions: "kdnaStudio.exceptionsLabel",
  misuse: "kdnaStudio.misuseLabel",
} as const;

export function HealthMeterAndSandboxPane({
  session,
  initialHealthMetrics,
  onSessionChange,
  compact = false,
}: {
  session: StudioDraftSession;
  initialHealthMetrics?: StudioHealthMetrics | null;
  onSessionChange: (next: StudioDraftSession) => void;
  compact?: boolean;
}) {
  const { t } = useTranslation();
  const [health, setHealth] = useState<StudioHealthMetrics | null>(initialHealthMetrics ?? null);
  const [questions, setQuestions] = useState<StudioSandboxQuestion[]>([]);
  const [loadingHealth, setLoadingHealth] = useState(false);

  const [prompt, setPrompt] = useState("");
  const [caseKind, setCaseKind] = useState("custom");
  const [localFilePath, setLocalFilePath] = useState("");
  const [runningAB, setRunningAB] = useState(false);
  const [abResult, setAbResult] = useState<StudioSandboxABResult | null>(null);
  const [abError, setAbError] = useState("");

  const activeJudgments = useMemo(
    () => session.judgments.filter((j) => j.adoption !== "set_aside"),
    [session.judgments],
  );

  const [writebackJudgmentId, setWritebackJudgmentId] = useState("");
  const [writebackField, setWritebackField] = useState<"boundaries" | "exceptions" | "misuse">("exceptions");
  const [writebackNote, setWritebackNote] = useState("");
  const [writebackBusy, setWritebackBusy] = useState(false);
  const [writebackStatus, setWritebackStatus] = useState("");

  useEffect(() => {
    if (initialHealthMetrics) setHealth(initialHealthMetrics);
  }, [initialHealthMetrics]);

  const refreshHealth = useCallback(async () => {
    if (!session.draft_id) return;
    setLoadingHealth(true);
    try {
      const res = await getStudioHealth(session.draft_id);
      if (res.ok) {
        if (res.health_metrics) setHealth(res.health_metrics);
        if (res.suggested_questions) {
          setQuestions(res.suggested_questions);
          setPrompt((cur) => (cur.trim() ? cur : res.suggested_questions?.[0]?.prompt || ""));
          setCaseKind((cur) =>
            cur !== "custom" ? cur : res.suggested_questions?.[0]?.kind || "custom",
          );
        }
      }
    } finally {
      setLoadingHealth(false);
    }
  }, [session.draft_id]);

  useEffect(() => {
    void refreshHealth();
  }, [refreshHealth, session.updated_at]);

  useEffect(() => {
    const firstSelected = abResult?.step2_selected_ids?.[0];
    if (firstSelected && activeJudgments.some((j) => j.id === firstSelected)) {
      setWritebackJudgmentId(firstSelected);
      return;
    }
    if (!writebackJudgmentId || !activeJudgments.some((j) => j.id === writebackJudgmentId)) {
      setWritebackJudgmentId(activeJudgments[0]?.id || "");
    }
  }, [abResult?.step2_selected_ids, activeJudgments, writebackJudgmentId]);

  const handleRunSandbox = async (event: FormEvent) => {
    event.preventDefault();
    const cleaned = prompt.trim();
    if (!cleaned || runningAB) return;
    setRunningAB(true);
    setAbError("");
    setWritebackStatus("");
    try {
      const res = await runStudioSandboxAB(session.draft_id, {
        prompt: cleaned,
        case_kind: caseKind,
        ...(localFilePath.trim() ? { local_file_path: localFilePath.trim() } : {}),
      });
      if (!res.ok) {
        setAbError(res.error || t("kdnaStudio.sandboxRunFailed"));
        return;
      }
      setAbResult(res);
      if (res.health_metrics) setHealth(res.health_metrics);
    } finally {
      setRunningAB(false);
    }
  };

  const handleWriteback = async (event: FormEvent) => {
    event.preventDefault();
    if (!writebackJudgmentId || !writebackNote.trim() || writebackBusy) return;
    setWritebackBusy(true);
    setWritebackStatus("");
    try {
      const res = await writebackStudioSandbox(session.draft_id, {
        judgment_id: writebackJudgmentId,
        field: writebackField,
        note: writebackNote.trim(),
      });
      if (!res.ok) {
        setWritebackStatus(res.error || t("kdnaStudio.sandboxWritebackFailed"));
        return;
      }
      if (res.session) onSessionChange(res.session);
      if (res.health_metrics) setHealth(res.health_metrics);
      setWritebackNote("");
      setWritebackStatus(t("kdnaStudio.sandboxWritebackOk", { id: writebackJudgmentId }));
    } finally {
      setWritebackBusy(false);
    }
  };

  const floorBytes = health?.budget_floor?.floor_bytes;
  const requiredBytes = health?.budget_floor?.required_bytes;

  return (
    <div
      className={`kdna-workbench-right hairline-scroll${compact ? " is-compact" : ""}`}
      data-testid="kdna-health-sandbox-pane"
    >
      {/* ── 4 Deterministic Brake Health Metrics ──────────────────────────── */}
      <section className="kdna-health-meter" data-testid="kdna-health-meter">
        <header className="kdna-health-header">
          <div>
            <h3>{t("kdnaStudio.healthTitle")}</h3>
            <p>{t("kdnaStudio.healthSubtitle")}</p>
          </div>
          <button
            type="button"
            className="kdna-studio-ghost-btn"
            onClick={() => void refreshHealth()}
            disabled={loadingHealth}
            data-testid="kdna-health-refresh"
          >
            <Icon name="refresh" size={13} />
            <span>{t("kdnaStudio.healthRefresh")}</span>
          </button>
        </header>

        {health ? (
          <div className="kdna-health-grid">
            <article
              className={`kdna-metric-card is-${health.brake_coverage.status}`}
              data-testid="kdna-metric-brake"
            >
              <div className="kdna-metric-top">
                <span>{t("kdnaStudio.metricBrakeTitle")}</span>
                <span className="kdna-metric-badge">{t(healthStatusKey(health.brake_coverage.status))}</span>
              </div>
              <strong>{health.brake_coverage.pct}%</strong>
              <small>
                {t("kdnaStudio.metricBrakeDetail", {
                  covered: health.brake_coverage.covered,
                  total: health.brake_coverage.total,
                })}
              </small>
              {health.brake_coverage.strong_unbraked_ids.length > 0 && (
                <small className="kdna-metric-warn">
                  {t("kdnaStudio.metricStrongUnbraked", {
                    ids: health.brake_coverage.strong_unbraked_ids.join(", "),
                  })}
                </small>
              )}
            </article>

            <article
              className={`kdna-metric-card is-${health.blind_selection_clarity.status}`}
              data-testid="kdna-metric-clarity"
            >
              <div className="kdna-metric-top">
                <span>{t("kdnaStudio.metricClarityTitle")}</span>
                <span className="kdna-metric-badge">
                  {t(healthStatusKey(health.blind_selection_clarity.status))}
                </span>
              </div>
              <strong>{health.blind_selection_clarity.pct}%</strong>
              <small>
                {t("kdnaStudio.metricClarityDetail", {
                  clear: health.blind_selection_clarity.clear,
                  total: health.blind_selection_clarity.total,
                })}
              </small>
            </article>

            <article
              className={`kdna-metric-card is-${health.isolated_nodes.status}`}
              data-testid="kdna-metric-isolated"
            >
              <div className="kdna-metric-top">
                <span>{t("kdnaStudio.metricIsolatedTitle")}</span>
                <span className="kdna-metric-badge">{t(healthStatusKey(health.isolated_nodes.status))}</span>
              </div>
              <strong>
                {health.isolated_nodes.tier1_restraint_exempt
                  ? t("kdnaStudio.metricTier1ExemptValue")
                  : `${health.isolated_nodes.count}/${health.isolated_nodes.total}`}
              </strong>
              <small>
                {health.isolated_nodes.tier1_restraint_exempt
                  ? t("kdnaStudio.metricTier1ExemptHint")
                  : t("kdnaStudio.metricIsolatedDetail", {
                      count: health.isolated_nodes.count,
                      edges: health.relationship_count,
                    })}
              </small>
            </article>

            <article
              className={`kdna-metric-card is-${health.budget_floor.status}`}
              data-testid="kdna-metric-floor"
            >
              <div className="kdna-metric-top">
                <span>{t("kdnaStudio.metricFloorTitle")}</span>
                <span className="kdna-metric-badge">{t(healthStatusKey(health.budget_floor.status))}</span>
              </div>
              <strong>
                {typeof floorBytes === "number" ? `${floorBytes} B` : t("kdnaStudio.healthStatusPending")}
              </strong>
              <small>
                {typeof floorBytes === "number"
                  ? t("kdnaStudio.metricFloorDetail", {
                      required: requiredBytes ?? floorBytes,
                      ceiling: Math.round((health.budget_floor.budget_ceiling_bytes || 32000) / 1000),
                    })
                  : t("kdnaStudio.metricFloorUnavailable")}
              </small>
            </article>
          </div>
        ) : (
          <p className="kdna-health-loading">{t("kdnaStudio.healthLoading")}</p>
        )}
      </section>

      {/* ── Pre-Publish 1-Click Bare Model vs New .kdna Sandbox A/B ───────── */}
      <section className="kdna-sandbox-ab" data-testid="kdna-sandbox-ab-panel">
        <header className="kdna-sandbox-header">
          <h3>{t("kdnaStudio.sandboxTitle")}</h3>
          <p>{t("kdnaStudio.sandboxSubtitle")}</p>
        </header>

        {questions.length > 0 && (
          <div className="kdna-sandbox-suggestions" data-testid="kdna-sandbox-suggestions">
            {questions.map((q) => (
              <button
                key={q.id}
                type="button"
                className={`kdna-sandbox-chip${prompt === q.prompt ? " is-active" : ""}`}
                onClick={() => {
                  setPrompt(q.prompt);
                  setCaseKind(q.kind);
                }}
                data-testid={`kdna-sandbox-q-${q.kind}`}
              >
                <span className="kdna-sandbox-chip-kind">{t(questionKindKey(q.kind))}</span>
                <span>{q.label}</span>
              </button>
            ))}
          </div>
        )}

        <form className="kdna-sandbox-form" onSubmit={(e) => void handleRunSandbox(e)}>
          <textarea
            rows={2}
            value={prompt}
            placeholder={t("kdnaStudio.sandboxPromptPlaceholder")}
            onChange={(e) => {
              setPrompt(e.target.value);
              setCaseKind("custom");
            }}
            data-testid="kdna-sandbox-prompt"
          />
          <div className="kdna-sandbox-controls">
            <input
              type="text"
              value={localFilePath}
              placeholder={t("kdnaStudio.sandboxFilePlaceholder")}
              onChange={(e) => setLocalFilePath(e.target.value)}
              data-testid="kdna-sandbox-file-input"
            />
            <button
              type="submit"
              className="kdna-studio-primary"
              disabled={!prompt.trim() || runningAB || activeJudgments.length === 0}
              data-testid="kdna-sandbox-run-btn"
            >
              <Icon name="play" size={13} />
              <span>{runningAB ? t("kdnaStudio.sandboxRunning") : t("kdnaStudio.sandboxRunCta")}</span>
            </button>
          </div>
        </form>

        {abError && (
          <p role="alert" className="kdna-studio-form-error" data-testid="kdna-sandbox-error">
            {abError}
          </p>
        )}

        {abResult && (
          <div className="kdna-sandbox-result" data-testid="kdna-sandbox-result">
            <div className="kdna-sandbox-meta">
              <span
                className={`kdna-stage-pill${abResult.no_oracle_leak_ok ? " is-ok" : " is-warn"}`}
                data-testid="kdna-sandbox-no-leak-badge"
              >
                {abResult.no_oracle_leak_ok
                  ? t("kdnaStudio.sandboxNoOracleLeakOk")
                  : t("kdnaStudio.sandboxNoOracleLeakFail")}
              </span>
              <span className="kdna-stage-pill" data-testid="kdna-sandbox-selected-ids">
                {abResult.abstained || (abResult.step2_selected_ids || []).length === 0
                  ? t("kdnaStudio.sandboxAbstained")
                  : t("kdnaStudio.sandboxSelectedIds", {
                      ids: (abResult.step2_selected_ids || []).join(", "),
                    })}
              </span>
              {abResult.mode && (
                <span className="kdna-stage-pill">
                  {abResult.mode === "live_llm"
                    ? t("kdnaStudio.sandboxModeLive")
                    : t("kdnaStudio.sandboxModeOffline")}
                </span>
              )}
            </div>

            {abResult.hit_brakes && abResult.hit_brakes.length > 0 && (
              <div className="kdna-sandbox-brakes" data-testid="kdna-sandbox-hit-brakes">
                <strong>{t("kdnaStudio.sandboxHitBrakesTitle", { count: abResult.hit_brakes.length })}</strong>
                <ul>
                  {abResult.hit_brakes.map((bk, idx) => (
                    <li key={`${bk.judgment_id}-${bk.kind}-${idx}`}>
                      <code>{bk.judgment_id}</code> ·{" "}
                      <span>
                        {t(
                          BRAKE_FIELD_LABELS[bk.kind as keyof typeof BRAKE_FIELD_LABELS] ||
                            "kdnaStudio.boundariesLabel",
                        )}
                      </span>
                      : {bk.text}
                    </li>
                  ))}
                </ul>
              </div>
            )}

            <div className="kdna-sandbox-split">
              <article className="kdna-sandbox-col" data-testid="kdna-sandbox-bare">
                <h4>{t("kdnaStudio.sandboxBareTitle")}</h4>
                <p>{abResult.bare_response}</p>
              </article>
              <article className="kdna-sandbox-col is-kdna" data-testid="kdna-sandbox-kdna">
                <h4>{t("kdnaStudio.sandboxKdnaTitle")}</h4>
                <p>{abResult.kdna_response}</p>
              </article>
            </div>

            {/* 1-Click Write-Back Counterexample to Judgment Brakes */}
            {activeJudgments.length > 0 && (
              <form
                className="kdna-sandbox-writeback"
                onSubmit={(e) => void handleWriteback(e)}
                data-testid="kdna-sandbox-writeback-form"
              >
                <strong>{t("kdnaStudio.sandboxWritebackTitle")}</strong>
                <div className="kdna-sandbox-writeback-row">
                  <select
                    aria-label={t("kdnaStudio.sandboxWritebackTarget")}
                    value={writebackJudgmentId}
                    onChange={(e) => setWritebackJudgmentId(e.target.value)}
                    data-testid="kdna-sandbox-writeback-judgment"
                  >
                    {activeJudgments.map((j) => (
                      <option key={j.id} value={j.id}>
                        {j.focus || j.id}
                      </option>
                    ))}
                  </select>
                  <select
                    aria-label={t("kdnaStudio.sandboxWritebackField")}
                    value={writebackField}
                    onChange={(e) =>
                      setWritebackField(e.target.value as "boundaries" | "exceptions" | "misuse")
                    }
                    data-testid="kdna-sandbox-writeback-field"
                  >
                    <option value="exceptions">{t("kdnaStudio.exceptionsLabel")}</option>
                    <option value="boundaries">{t("kdnaStudio.boundariesLabel")}</option>
                    <option value="misuse">{t("kdnaStudio.misuseLabel")}</option>
                  </select>
                </div>
                <div className="kdna-sandbox-writeback-row">
                  <input
                    type="text"
                    value={writebackNote}
                    placeholder={t("kdnaStudio.sandboxWritebackPlaceholder")}
                    onChange={(e) => setWritebackNote(e.target.value)}
                    data-testid="kdna-sandbox-writeback-note"
                  />
                  <button
                    type="submit"
                    className="kdna-studio-secondary"
                    disabled={!writebackJudgmentId || !writebackNote.trim() || writebackBusy}
                    data-testid="kdna-sandbox-writeback-btn"
                  >
                    {t("kdnaStudio.sandboxWritebackCta")}
                  </button>
                </div>
                {writebackStatus && (
                  <p role="status" className="kdna-studio-inline-status" data-testid="kdna-sandbox-writeback-ok">
                    {writebackStatus}
                  </p>
                )}
              </form>
            )}
          </div>
        )}
      </section>
    </div>
  );
}
