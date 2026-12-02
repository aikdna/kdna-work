import { PageTitle, PageBack } from "./PageShell";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { kdnaCreate, kdnaCreateDraft, kdnaCreateExtract, kdnaActivate, type KdnaCandidate, type KdnaCreateResult, type KdnaDraft } from "../api";
import { KdnaMaterialsPanel, type StagedMaterial } from "./KdnaMaterialsPanel";
import { KdnaInterviewPanel } from "./KdnaInterviewPanel";
import { BADGE, BADGE_TONES, BTN, BTN_ACCENT, CARD, HINT, INPUT, LABEL, T_BODY, T_CAPTION, T_HEADING } from "./kdna-ui";

// KDNA asset creation form (Phase 6+) — the authoring half of the workbench.
// Users fill in semantic judgment content; all container mechanics (manifest
// generation, CBOR encoding, deterministic pack, five-gate validation) happen
// server-side. The form never asks about container format details.
//
// Wave 2 (create-side cold start): a newcomer can't fill asset_id / axioms /
// boundaries — that's KDNA jargon. The "描述你的判断意图" box at the top lets
// them describe the judgment in plain language; the backend drafts a structured
// prefill. The AI only drafts — every field stays editable and the human clicks
// 创建. Drafts are labelled "AI 生成，请审阅" (or "模板脚手架" when no LLM).


interface AxiomEntry {
  id: number;
  one_sentence: string;
  full_statement: string;
  applies_when: string;
}

interface Props {
  onCreated: () => void;
  onClose: () => void;
}

let axiomCounter = 0;

function newAxiom(): AxiomEntry {
  return { id: ++axiomCounter, one_sentence: "", full_statement: "", applies_when: "" };
}

export function KdnaCreateForm({ onCreated, onClose }: Props) {
  const { t } = useTranslation();
  // Identity
  const [assetId, setAssetId] = useState("");
  const [title, setTitle] = useState("");
  const [version, setVersion] = useState("0.1.0");
  const [summary, setSummary] = useState("");

  // Judgment content
  const [axioms, setAxioms] = useState<AxiomEntry[]>([newAxiom()]);
  const [highestQuestion, setHighestQuestion] = useState("");
  const [boundaries, setBoundaries] = useState("");
  const [valueOrder, setValueOrder] = useState("");
  const [actsAs, setActsAs] = useState("");
  const [doesNotActAs, setDoesNotActAs] = useState("");

  // Advanced (collapsed by default)
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [keywords, setKeywords] = useState("");
  const [language, setLanguage] = useState("zh");

  // Wave 6.3 — schema form demoted to expert mode when candidates exist
  const [showExpert, setShowExpert] = useState(false);

  // Wave 6.4 — export gate: final human review before creation
  const [showReview, setShowReview] = useState(false);

  // Submission state
  const [submitting, setSubmitting] = useState(false);
  const [result, setResult] = useState<KdnaCreateResult | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  // Wave 2 — natural-language intent → AI draft prefill
  const [intent, setIntent] = useState("");
  const [drafting, setDrafting] = useState(false);
  const [draftSource, setDraftSource] = useState<"llm" | "template" | null>(null);
  const [draftNote, setDraftNote] = useState<string | null>(null);

  // Wave 7 — note-source material staged for drafting (Obsidian / Feishu)
  const [materials, setMaterials] = useState<StagedMaterial[]>([]);

  // Wave 7.4 — AI-extracted candidate judgment cards (human reviews per card)
  const [candidates, setCandidates] = useState<KdnaCandidate[]>([]);
  const [extracting, setExtracting] = useState(false);
  const [extractNote, setExtractNote] = useState<string | null>(null);
  const [appliedCards, setAppliedCards] = useState<Set<number>>(new Set());

  const handleExtract = async () => {
    if (materials.length === 0 || extracting) return;
    setExtracting(true);
    setExtractNote(null);
    setFormError(null);
    try {
      const r = await kdnaCreateExtract(intent.trim(), materials);
      if (r.ok && r.candidates) {
        setCandidates(r.candidates);
        setAppliedCards(new Set());
        if (r.note) setExtractNote(r.note);
      } else {
        setExtractNote(r.note || r.error || t("create.draftFailed"));
      }
    } catch {
      setFormError(t("create.draftRequestFailed"));
    } finally {
      setExtracting(false);
    }
  };

  // Map one candidate card onto the editable form, by kind. Like applyDraft,
  // every target field stays editable — the card only proposes.
  const applyCandidate = (c: KdnaCandidate, idx: number) => {
    if (c.kind === "axiom") {
      const entry = { id: ++axiomCounter, one_sentence: c.statement, full_statement: c.applies_when, applies_when: c.applies_when };
      setAxioms((prev) =>
        prev.length === 1 && prev[0].one_sentence.trim() === "" ? [entry] : [...prev, entry],
      );
    } else if (c.kind === "boundary") {
      setBoundaries((prev) => (prev ? `${prev}\n${c.statement}` : c.statement));
    } else if (c.kind === "value") {
      setValueOrder((prev) => (prev ? `${prev}\n${c.statement}` : c.statement));
    } else if (c.kind === "role") {
      if (c.statement) setActsAs(c.statement);
      if (c.not_when) setDoesNotActAs(c.not_when);
    }
    setAppliedCards((prev) => new Set(prev).add(idx));
  };

  // Wave 2.3 — post-create activation guidance (authorization gate kept:
  // activation only fires on an explicit user click).
  const [activating, setActivating] = useState(false);
  const [activated, setActivated] = useState(false);
  const [activateError, setActivateError] = useState<string | null>(null);

  const handleActivate = async () => {
    if (!result?.path || activating) return;
    setActivating(true);
    setActivateError(null);
    try {
      const r = await kdnaActivate(result.path, undefined, true);
      if (r.ok) setActivated(true);
      else setActivateError(r.error || t("create.activateFailed"));
    } catch {
      setActivateError(t("create.activateRequestFailed"));
    } finally {
      setActivating(false);
    }
  };

  // Map a backend draft onto the editable form fields. Every field stays
  // editable after prefill — the AI only drafts, the human decides.
  const applyDraft = (d: KdnaDraft) => {
    if (d.asset_id) setAssetId(d.asset_id);
    if (d.title) setTitle(d.title);
    if (d.summary) setSummary(d.summary);
    if (d.highest_question) setHighestQuestion(d.highest_question);
    if (Array.isArray(d.axioms) && d.axioms.length > 0) {
      setAxioms(
        d.axioms.map((a) => ({
          id: ++axiomCounter,
          one_sentence: a.one_sentence ?? "",
          full_statement: a.full_statement ?? "",
          applies_when: Array.isArray(a.applies_when) ? a.applies_when.join("\n") : "",
        })),
      );
    }
    if (Array.isArray(d.boundaries)) setBoundaries(d.boundaries.join("\n"));
    if (Array.isArray(d.value_order)) setValueOrder(d.value_order.join("\n"));
    if (d.judgment_role) {
      if (d.judgment_role.acts_as) setActsAs(d.judgment_role.acts_as);
      if (d.judgment_role.does_not_act_as) setDoesNotActAs(d.judgment_role.does_not_act_as);
    }
    if (Array.isArray(d.keywords) && d.keywords.length > 0) {
      setKeywords(d.keywords.join(", "));
      setShowAdvanced(true);
    }
  };

  const handleDraft = async () => {
    if (!intent.trim() || drafting) return;
    setDrafting(true);
    setDraftNote(null);
    setFormError(null);
    try {
      // Wave 7: fold staged note material into the draft request (capped per
      // source) so the AI drafts from the user's real material, not just the
      // one-line intent. The backend contract is unchanged — materials ride
      // inside the intent text with an explicit header.
      let enriched = intent.trim();
      if (materials.length > 0) {
        const blocks = materials.map(
          (m) => `--- Material (${m.source}): ${m.title} ---\n${m.content.slice(0, 3000)}`,
        );
        enriched = `${enriched}\n\n[Reference material from my notes — use it to ground the draft]\n${blocks.join("\n\n")}`;
      }
      const r = await kdnaCreateDraft(enriched);
      if (r.ok && r.draft) {
        applyDraft(r.draft);
        setDraftSource(r.source ?? null);
        if (r.note) setDraftNote(r.note);
      } else {
        setFormError(r.error || t("create.draftFailed"));
      }
    } catch {
      setFormError(t("create.draftRequestFailed"));
    } finally {
      setDrafting(false);
    }
  };

  const updateAxiom = (id: number, field: keyof AxiomEntry, value: string) => {
    setAxioms((prev) => prev.map((a) => (a.id === id ? { ...a, [field]: value } : a)));
  };

  const removeAxiom = (id: number) => {
    setAxioms((prev) => (prev.length > 1 ? prev.filter((a) => a.id !== id) : prev));
  };

  const validAxioms = axioms.filter((a) => a.one_sentence.trim().length > 0);
  const canSubmit =
    assetId.trim().length > 0 &&
    title.trim().length > 0 &&
    validAxioms.length > 0 &&
    !submitting;

  const assetIdValid = /^[a-zA-Z][a-zA-Z0-9_-]*(:[a-zA-Z0-9_.-]+)+$/.test(assetId);

  const handleSubmit = async () => {
    setFormError(null);
    setResult(null);

    if (!assetIdValid) {
      setFormError(t("create.invalidAssetId"));
      return;
    }

    setSubmitting(true);
    try {
      const params = buildParams();
      const r = await kdnaCreate(params as never);
      setResult(r);
      if (r.ok) onCreated();
    } catch {
      setFormError(t("create.requestFailed"));
    } finally {
      setSubmitting(false);
    }
  };

  // ── W6.4 export gate: build the exact payload once, review it, then create ──
  const buildParams = (): Record<string, unknown> => {
    const params: Record<string, unknown> = {
      asset_id: assetId.trim(),
      title: title.trim(),
      version: version.trim() || "0.1.0",
      axioms: validAxioms.map((a) => {
        const axiom: Record<string, unknown> = { one_sentence: a.one_sentence.trim() };
        if (a.full_statement.trim()) axiom.full_statement = a.full_statement.trim();
        if (a.applies_when.trim())
          axiom.applies_when = a.applies_when
            .split("\n")
            .map((s) => s.trim())
            .filter(Boolean);
        return axiom;
      }),
      language,
    };
    if (summary.trim()) params.summary = summary.trim();
    if (highestQuestion.trim()) params.highest_question = highestQuestion.trim();
    if (boundaries.trim())
      params.boundaries = boundaries.split("\n").map((s) => s.trim()).filter(Boolean);
    if (valueOrder.trim())
      params.value_order = valueOrder.split("\n").map((s) => s.trim()).filter(Boolean);
    if (actsAs.trim() || doesNotActAs.trim()) {
      const role: Record<string, string> = {};
      if (actsAs.trim()) role.acts_as = actsAs.trim();
      if (doesNotActAs.trim()) role.does_not_act_as = doesNotActAs.trim();
      params.judgment_role = role;
    }
    if (keywords.trim())
      params.keywords = keywords.split(/[,，]/).map((s) => s.trim()).filter(Boolean);
    return params;
  };

  // Provenance display: match form lines back to AI candidates by exact text.
  // Honest by construction — an edited or hand-written line simply doesn't
  // match and is labelled human-authored.
  const provFor = (text: string): { ai: boolean; interviewed: boolean; refs: string[] } => {
    const c = candidates.find((x) => x.statement === text.trim());
    return c
      ? { ai: true, interviewed: Boolean(c.interviewed), refs: c.source_refs }
      : { ai: false, interviewed: false, refs: [] };
  };

  const handleReview = () => {
    setFormError(null);
    if (!assetIdValid) {
      setFormError(t("create.invalidAssetId"));
      return;
    }
    setShowReview(true);
  };

  return (
    <div className="kdna-view-enter space-y-4">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <PageTitle>{t("create.title")}</PageTitle>
          <p className={T_CAPTION + " text-muted mt-1 max-w-xl"}>
            {t("create.subtitle")}
          </p>
        </div>
        <PageBack label={t("create.back")} onClick={onClose}/>
      </div>

      {/* Result banner */}
      {result && (
        <div
          className={
            CARD +
            " p-4 border-2 " +
            (result.ok ? "border-okLine" : "border-danger/60")
          }
        >
          <div className="flex items-center gap-2 mb-2">
            <span className={BADGE + " " + (result.ok ? BADGE_TONES.success : BADGE_TONES.danger)}>
              {result.ok ? t("create.createSuccess") : t("create.createFailed")}
            </span>
            {result.digest && (
              <span className="text-[11px] text-muted font-mono truncate max-w-[300px]" title={result.digest}>
                {result.digest}
              </span>
            )}
          </div>
          {result.ok ? (
            <div className={T_BODY + " text-ink"}>
              <div className="font-medium">{result.asset_id} v{result.version}</div>
              <div className="text-muted mt-0.5 truncate" title={result.path}>
                → {result.path}
              </div>
              {activated ? (
                <div className="mt-2 flex items-center gap-2 text-ok font-medium">
                  <span>{t("create.activated")}</span>
                  <span className="text-muted font-normal">{t("create.activeHint")}</span>
                </div>
              ) : (
                <div className="mt-2 flex items-center gap-2">
                  <button
                    className={BTN_ACCENT}
                    onClick={handleActivate}
                    disabled={activating}
                  >
                    {activating ? t("create.activating") : t("create.activateNow")}
                  </button>
                  <span className="text-muted">{t("create.activateHint")}</span>
                </div>
              )}
              {activateError && (
                <div className="text-danger mt-1">{activateError}</div>
              )}
            </div>
          ) : (
            <pre className="text-[12px] text-danger whitespace-pre-wrap break-all max-h-[200px] overflow-y-auto">
              {result.error || JSON.stringify(result, null, 2)}
            </pre>
          )}
        </div>
      )}

      {formError && (
        <div className={CARD + " p-3 text-[12.5px] text-danger"}>{formError}</div>
      )}

      {/* ── Wave 7: note-source materials (Obsidian / Feishu, read-only) ── */}
      <KdnaMaterialsPanel materials={materials} onChange={setMaterials} />

      {/* ── Wave 7.4: material -> candidate judgment extraction ── */}
      {materials.length > 0 && (
        <div className={CARD + " p-4"}>
          <div className="flex items-center gap-2">
            <button className={BTN_ACCENT} onClick={handleExtract} disabled={extracting}>
              {extracting ? t("create.extracting") : t("create.extractButton")}
            </button>
            {extractNote && <span className={T_CAPTION + " text-muted"}>{extractNote}</span>}
          </div>
        </div>
      )}

      {/* ── Wave 6.2: anchored interview fills candidate gaps ── */}
      {candidates.length > 0 && (
        <KdnaInterviewPanel
          intent={intent.trim()}
          materials={materials}
          candidates={candidates}
          onCompleted={(completed) => {
            setCandidates(completed);
            setAppliedCards(new Set());
          }}
        />
      )}

      {/* ── Wave 6.3: ordinary-language confirm view — the main review path ── */}
      {candidates.length > 0 && (
        <div className={CARD + " p-4 border-accent/30"}>
          <div className="flex items-center gap-2">
            <div className={LABEL}>{t("create.confirmTitle")}</div>
            <span className={`${BADGE} ${BADGE_TONES.info}`}>
              {t("create.confirmProgress", { done: appliedCards.size, total: candidates.length })}
            </span>
          </div>
          <p className={HINT}>{t("create.confirmHint")}</p>
          <ul className="mt-2 space-y-2">
            {candidates.map((c, idx) => (
              <li key={idx} className={CARD + " p-3"}>
                <div className="flex items-start justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className={`${BADGE} ${BADGE_TONES.info}`}>
                      {t(`create.extractKind${c.kind.charAt(0).toUpperCase() + c.kind.slice(1)}`)}
                    </span>
                    <span className={T_BODY}>{c.statement}</span>
                  </div>
                  <button
                    className={appliedCards.has(idx) ? BTN : BTN_ACCENT}
                    disabled={appliedCards.has(idx)}
                    onClick={() => applyCandidate(c, idx)}
                  >
                    {appliedCards.has(idx) ? t("create.confirmAdopted") : t("create.confirmAdopt")}
                  </button>
                </div>
                <div className={T_CAPTION + " text-muted mt-1 space-y-0.5"}>
                  {c.applies_when && <div>{t("create.extractAppliesWhen")}: {c.applies_when}</div>}
                  {c.not_when && <div>{t("create.extractNotWhen")}: {c.not_when}</div>}
                  {c.risk && <div>{t("create.extractRisk")}: {c.risk}</div>}
                  {c.source_refs.length > 0 && (
                    <div>{t("create.extractFrom")}: {c.source_refs.join("、")}</div>
                  )}
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* ── Wave 2: natural-language intent → AI draft prefill ── */}
      <div className={CARD + " p-4 border-accent/30"}>
        <div className={T_HEADING + " text-ink mb-1 flex items-center gap-2"}>
          <span className="w-5 h-5 rounded-md bg-accent/15 text-accent text-[11px] font-bold flex items-center justify-center shrink-0">✦</span>
          {t("create.intentTitle")}
          <span className={T_CAPTION + " font-normal text-muted"}>{t("create.intentOptional")}</span>
        </div>
        <p className={T_CAPTION + " text-muted mb-2"}>
          {t("create.intentHelp")}
        </p>
        <textarea
          className={INPUT + " min-h-[56px] resize-y"}
          placeholder={t("create.intentPlaceholder")}
          value={intent}
          onChange={(e) => setIntent(e.target.value)}
        />
        <div className="flex items-center gap-2 mt-2">
          <button
            className={BTN_ACCENT}
            onClick={handleDraft}
            disabled={!intent.trim() || drafting}
          >
            {drafting ? t("create.drafting") : t("create.generateDraft")}
          </button>
          {draftSource === "llm" && (
            <span className={BADGE + " " + BADGE_TONES.info}>
              {t("create.draftAiGenerated")}
            </span>
          )}
          {draftSource === "template" && (
            <span className={BADGE + " " + BADGE_TONES.warning}>
              {t("create.draftTemplate")}
            </span>
          )}
        </div>
        {draftNote && <div className={HINT}>{draftNote}</div>}
      </div>

      {/* ── Identity section ── */}
      <div className={CARD + " p-4"}>
        <div className={T_HEADING + " text-ink mb-3 flex items-center gap-2"}>
          <span className="w-5 h-5 rounded-md bg-accent/15 text-accent text-[11px] font-bold flex items-center justify-center shrink-0">1</span>
          {t("create.identityTitle")}
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div className="col-span-2">
            <label className={LABEL}>{t("create.assetId")}</label>
            <input
              className={INPUT + (assetId && !assetIdValid ? " border-danger" : "")}
              placeholder="kdna:my-scope:code-review"
              value={assetId}
              onChange={(e) => setAssetId(e.target.value)}
            />
            {assetId && !assetIdValid && (
              <p className="text-[11px] text-danger mt-1">
                {t("create.assetIdHint")}
              </p>
            )}
          </div>
          <div>
            <label className={LABEL}>{t("create.titleLabel")}</label>
            <input
              className={INPUT}
              placeholder={t("create.titlePlaceholder")}
              value={title}
              onChange={(e) => setTitle(e.target.value)}
            />
          </div>
          <div className="flex gap-3">
            <div className="w-24">
              <label className={LABEL}>{t("create.versionLabel")}</label>
              <input
                className={INPUT}
                value={version}
                onChange={(e) => setVersion(e.target.value)}
              />
            </div>
            <div className="flex-1">
              <label className={LABEL}>{t("create.summaryLabel")}</label>
              <input
                className={INPUT}
                placeholder={t("create.summaryPlaceholder")}
                value={summary}
                onChange={(e) => setSummary(e.target.value)}
              />
            </div>
          </div>
        </div>
      </div>

      {/* ── Wave 6.3: schema form demoted to expert mode when candidates exist ── */}
      {candidates.length > 0 && (
        <button
          className="inline-flex items-center gap-1 text-[12px] font-medium text-muted hover:text-ink transition-colors py-1.5"
          aria-expanded={showExpert}
          onClick={() => setShowExpert(!showExpert)}
        >
          <span aria-hidden className={"transition-transform " + (showExpert ? "rotate-90" : "")}>▸</span>
          {t("create.expertMode")}
        </button>
      )}
      {(candidates.length === 0 || showExpert) && (
      <>
      {/* ── Judgment content section ── */}
      <div className={CARD + " p-4"}>
        <div className={T_HEADING + " text-ink mb-3 flex items-center gap-2"}>
          <span className="w-5 h-5 rounded-md bg-accent/15 text-accent text-[11px] font-bold flex items-center justify-center shrink-0">2</span>
          {t("create.judgmentTitle")}
          <span className={T_CAPTION + " font-normal text-muted ml-1"}>{t("create.judgmentCore")}</span>
        </div>

        <div className="mb-4">
          <label className={LABEL}>{t("create.highestQuestion")}</label>
          <input
            className={INPUT}
            placeholder={t("create.highestQuestionPlaceholder")}
            value={highestQuestion}
            onChange={(e) => setHighestQuestion(e.target.value)}
          />
          <p className={HINT}>{t("create.highestQuestionHint")}</p>
        </div>

        {/* Dynamic axiom list */}
        <div className="mb-4">
          <div className="flex items-center justify-between mb-1">
            <label className={LABEL + " mb-0"}>{t("create.axiomsLabel", { count: validAxioms.length })}</label>
            <button
              className="inline-flex items-center gap-1 text-[12px] font-medium text-accent hover:underline py-1.5"
              onClick={() => setAxioms((prev) => [...prev, newAxiom()])}
            >
              {t("create.addAxiom")}
            </button>
          </div>
          <p className={HINT + " mb-2"}>
            {t("create.axiomsHint")}
          </p>
          <div className="space-y-3">
            {axioms.map((axiom, idx) => (
              <div
                key={axiom.id}
                className="rounded-lg border border-line bg-paper/50 p-3 group"
              >
                <div className="flex items-center gap-2 mb-2">
                  <span className={BADGE + " " + BADGE_TONES.neutral}>A{idx + 1}</span>
                  {axioms.length > 1 && (
                    <button
                      type="button"
                      aria-label={t("create.axiomRemove")}
                      className="text-[11px] text-muted hover:text-danger focus-visible:opacity-100 focus-visible:text-danger transition-colors ml-auto rounded px-1"
                      onClick={() => removeAxiom(axiom.id)}
                    >
                      {t("create.axiomRemove")}
                    </button>
                  )}
                </div>
                <input
                  className={INPUT + " mb-2"}
                  placeholder={t("create.axiomOneSentence")}
                  value={axiom.one_sentence}
                  onChange={(e) => updateAxiom(axiom.id, "one_sentence", e.target.value)}
                />
                <input
                  className={INPUT + " mb-2"}
                  placeholder={t("create.axiomFull")}
                  value={axiom.full_statement}
                  onChange={(e) => updateAxiom(axiom.id, "full_statement", e.target.value)}
                />
                <input
                  className={INPUT}
                  placeholder={t("create.axiomWhen")}
                  value={axiom.applies_when}
                  onChange={(e) => updateAxiom(axiom.id, "applies_when", e.target.value)}
                />
              </div>
            ))}
          </div>
        </div>

        <div className="grid grid-cols-2 gap-3 mb-4">
          <div>
            <label className={LABEL}>{t("create.boundariesLabel")}</label>
            <textarea
              className={INPUT + " resize-none"}
              rows={3}
              placeholder={t("create.boundariesPlaceholder")}
              value={boundaries}
              onChange={(e) => setBoundaries(e.target.value)}
            />
          </div>
          <div>
            <label className={LABEL}>{t("create.valueOrderLabel")}</label>
            <textarea
              className={INPUT + " resize-none"}
              rows={3}
              placeholder={t("create.valueOrderPlaceholder")}
              value={valueOrder}
              onChange={(e) => setValueOrder(e.target.value)}
            />
          </div>
        </div>

        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className={LABEL}>{t("create.actsAsLabel")}</label>
            <input
              className={INPUT}
              placeholder={t("create.actsAsPlaceholder")}
              value={actsAs}
              onChange={(e) => setActsAs(e.target.value)}
            />
          </div>
          <div>
            <label className={LABEL}>{t("create.doesNotActAsLabel")}</label>
            <input
              className={INPUT}
              placeholder={t("create.doesNotActAsPlaceholder")}
              value={doesNotActAs}
              onChange={(e) => setDoesNotActAs(e.target.value)}
            />
          </div>
        </div>
      </div>

      {/* ── Advanced section (collapsed) ── */}
      <button
        className="inline-flex items-center gap-1 text-[12px] font-medium text-muted hover:text-ink transition-colors py-1.5"
        aria-expanded={showAdvanced}
        onClick={() => setShowAdvanced(!showAdvanced)}
      >
        <span aria-hidden className={"transition-transform " + (showAdvanced ? "rotate-90" : "")}>▸</span>
        {t("create.advanced")}
      </button>
      {showAdvanced && (
        <div className={CARD + " p-4 grid grid-cols-3 gap-3"}>
          <div>
            <label className={LABEL}>{t("create.keywordsLabel")}</label>
            <input
              className={INPUT}
              placeholder={t("create.keywordsPlaceholder")}
              value={keywords}
              onChange={(e) => setKeywords(e.target.value)}
            />
          </div>
          <div>
            <label className={LABEL}>{t("create.languageLabel")}</label>
            <select
              className={INPUT}
              value={language}
              onChange={(e) => setLanguage(e.target.value)}
            >
              <option value="zh">中文 (zh)</option>
              <option value="en">{t("create.langEn")}</option>
              <option value="ja">日本語 (ja)</option>
            </select>
          </div>
        </div>
      )}
      </>
      )}

      {/* ── W6.4 export gate: final human review (Human Lock) ── */}
      {showReview ? (
        <div className={CARD + " p-4 border-accent/30"}>
          <div className={T_HEADING + " text-ink"}>{t("create.reviewTitle")}</div>
          <p className={HINT}>{t("create.reviewHint")}</p>

          <div className="mt-3 space-y-2">
            <div className={T_BODY}>
              <span className={LABEL}>{t("create.reviewIdentity")}: </span>
              {assetId.trim()} · {title.trim()} · v{version.trim() || "0.1.0"}
            </div>

            <div>
              <div className={LABEL}>{t("create.axiomsLabel", { count: validAxioms.length })}</div>
              <ul className="mt-1 space-y-1">
                {validAxioms.map((a) => {
                  const p = provFor(a.one_sentence);
                  return (
                    <li key={a.id} className="flex items-center gap-2">
                      <span className={`${BADGE} ${p.ai ? BADGE_TONES.info : BADGE_TONES.neutral}`}>
                        {p.ai
                          ? p.interviewed
                            ? t("create.reviewProvInterviewed")
                            : t("create.reviewProvAi")
                          : t("create.reviewProvHuman")}
                      </span>
                      <span className={T_BODY}>{a.one_sentence.trim()}</span>
                    </li>
                  );
                })}
              </ul>
            </div>

            {boundaries.trim() && (
              <div>
                <div className={LABEL}>{t("create.boundariesLabel")}</div>
                <div className={T_BODY + " whitespace-pre-line mt-0.5"}>{boundaries.trim()}</div>
              </div>
            )}
            {valueOrder.trim() && (
              <div>
                <div className={LABEL}>{t("create.valueOrderLabel")}</div>
                <div className={T_BODY + " whitespace-pre-line mt-0.5"}>{valueOrder.trim()}</div>
              </div>
            )}

            <div>
              <div className={LABEL}>{t("create.reviewMaterials")}</div>
              {materials.length === 0 ? (
                <div className={T_CAPTION + " text-muted mt-0.5"}>{t("create.reviewNoMaterials")}</div>
              ) : (
                <ul className="mt-0.5 space-y-0.5">
                  {materials.map((m) => (
                    <li key={`${m.source}:${m.title}`} className={T_CAPTION + " text-muted"}>
                      [{m.source === "obsidian" ? "Obsidian" : "飞书"}] {m.title}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>

          <div className="flex items-center gap-2 mt-4">
            <button className={BTN_ACCENT} disabled={submitting} onClick={handleSubmit}>
              {submitting ? t("create.submitting") : t("create.reviewConfirm")}
            </button>
            <button className={BTN} disabled={submitting} onClick={() => setShowReview(false)}>
              {t("create.reviewBack")}
            </button>
          </div>
        </div>
      ) : (
      /* ── Submit ── */
      <div className="flex items-center gap-3">
        <button className={BTN_ACCENT} disabled={!canSubmit} onClick={handleReview}>
          {t("create.createAsset")}
        </button>
        {!canSubmit && !submitting && (
          <span className="text-[11px] text-muted">
            {assetId.trim() && !assetIdValid
              ? t("create.hintFixAssetId")
              : validAxioms.length === 0
                ? t("create.hintNeedAxiom")
                : t("create.hintNeedIdTitle")}
          </span>
        )}
      </div>
      )}
    </div>
  );
}
