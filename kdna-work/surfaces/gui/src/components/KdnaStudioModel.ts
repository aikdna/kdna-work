import type { LibraryAssetEntry } from "../api";
import type { IconName } from "./Icon";
import type {
  CreationStartingPath,
  EpistemicMode,
  JudgmentAdoption,
  MaterialOwnership,
  StudioAffectedByChange,
  StudioDiffChange,
  StudioDiffSummary,
  StudioDocument,
  StudioDraftSession,
  StudioDraftSummary,
  StudioFieldDiff,
  StudioHealthMetrics,
  StudioJudgment,
  StudioJudgmentExample,
  StudioMasterVaultSummary,
  StudioMaterialItem,
  StudioMessage,
  StudioPreviewDiagnostic,
  StudioProbeCoverage,
  StudioPublishedAsset,
  StudioQuestionCard,
  StudioReadingSection,
  StudioRelationship,
  StudioRelationshipKind,
  StudioResearchPlan,
  StudioSourceAssetRef,
  StudioSourceRecord,
  StudioStageABlueprint,
  StudioStageATopic,
  StudioStageBTriage,
  StudioStageBTriageItem,
  StudioToolEvent,
  StudioTriageReason,
} from "./KdnaStudioTypes";

export interface StartingPathMeta {
  id: CreationStartingPath;
  icon: IconName;
  defaultMode: EpistemicMode;
  supportsMaterials: boolean;
  requiresResearchGate: boolean;
}

/**
 * The 6 clean Creation Studio starting paths mapped onto the 3 canonical
 * epistemological modes (`interview`, `works`, `research`).
 * Soul KDNA is strictly a Cognitive Mirror and is never created here.
 */
export const CREATION_STARTING_PATHS: readonly StartingPathMeta[] = [
  {
    id: "interview",
    icon: "chat",
    defaultMode: "interview",
    supportsMaterials: true,
    requiresResearchGate: false,
  },
  {
    id: "materials",
    icon: "folder",
    defaultMode: "works",
    supportsMaterials: true,
    requiresResearchGate: false,
  },
  {
    id: "data_interview",
    icon: "pencil",
    defaultMode: "works",
    supportsMaterials: true,
    requiresResearchGate: false,
  },
  {
    id: "research",
    icon: "globe",
    defaultMode: "research",
    supportsMaterials: true,
    requiresResearchGate: true,
  },
  {
    id: "work_records",
    icon: "clock",
    defaultMode: "works",
    supportsMaterials: true,
    requiresResearchGate: false,
  },
  {
    id: "revise_or_derive",
    icon: "branch",
    defaultMode: "works",
    supportsMaterials: true,
    requiresResearchGate: false,
  },
] as const;

export function startingPathMeta(path: CreationStartingPath): StartingPathMeta {
  return CREATION_STARTING_PATHS.find((item) => item.id === path) ?? CREATION_STARTING_PATHS[0];
}

export function epistemicModeForPath(
  path: CreationStartingPath,
  ownership?: MaterialOwnership,
): EpistemicMode {
  if (path === "interview") return "interview";
  if (path === "research") return "research";
  if ((path === "materials" || path === "data_interview") && ownership === "research") {
    return "research";
  }
  return "works";
}

export function defaultAdoptionForMode(mode: EpistemicMode): Exclude<JudgmentAdoption, "pending" | "set_aside"> {
  return mode === "research" ? "research" : "personal";
}

export function isSoulLibraryAsset(entry: LibraryAssetEntry): boolean {
  if (entry.soul === true) return true;
  const id = (entry.asset_id || "").toLowerCase();
  return id.includes(":soul:") || id.endsWith(":soul");
}

/**
 * Online-licensed / store-locked assets may not be derived from locally.
 * Only public or locally unlocked `.kdna` assets are eligible for revision/derivation.
 */
export function isOnlineLicensedAsset(entry: LibraryAssetEntry): boolean {
  const source = (entry.source || "").toLowerCase();
  const raw = entry as unknown as Record<string, unknown>;
  const mode = String(raw.license_mode || "").toLowerCase();
  const access = String(raw.access || "").toLowerCase();
  if (source.includes("online-license") || source.includes("licensed-remote")) return true;
  if (mode === "online" || mode === "remote_license" || access === "online_licensed") return true;
  return Boolean(raw.online_licensed === true);
}

export function isProtectedLibraryAsset(entry: LibraryAssetEntry): boolean {
  return Boolean(entry.protected || entry.protection);
}

export interface LibraryAssetMatchGroup {
  sameDomain: LibraryAssetEntry[];
  otherEditable: LibraryAssetEntry[];
  excludedOnlineCount: number;
}

function compareSemverDesc(a: string, b: string): number {
  const pa = a.split(".").map((n) => Number.parseInt(n, 10) || 0);
  const pb = b.split(".").map((n) => Number.parseInt(n, 10) || 0);
  const len = Math.max(pa.length, pb.length);
  for (let i = 0; i < len; i += 1) {
    const da = pa[i] ?? 0;
    const db = pb[i] ?? 0;
    if (da !== db) return db - da;
  }
  return b.localeCompare(a);
}

/**
 * Deduplicate library assets to latest version per `asset_id` and prioritize
 * same-domain existing works so `继续修订《作品名》` is surfaced before creating duplicates.
 */
export function findMatchingLibraryAssets(
  assets: LibraryAssetEntry[],
  opts: { domainName?: string; sourceAssetId?: string; query?: string } = {},
): LibraryAssetMatchGroup {
  const latestById = new Map<string, LibraryAssetEntry>();
  let excludedOnlineCount = 0;

  for (const entry of assets) {
    if (!entry?.asset_id || isSoulLibraryAsset(entry)) continue;
    if (isOnlineLicensedAsset(entry)) {
      excludedOnlineCount += 1;
      continue;
    }
    const prev = latestById.get(entry.asset_id);
    if (!prev || compareSemverDesc(entry.version || "0.0.0", prev.version || "0.0.0") < 0) {
      latestById.set(entry.asset_id, entry);
    }
  }

  const domainKey = (opts.domainName || "").trim().toLowerCase();
  const queryKey = (opts.query || "").trim().toLowerCase();
  const targetId = (opts.sourceAssetId || "").trim();

  const sameDomain: LibraryAssetEntry[] = [];
  const otherEditable: LibraryAssetEntry[] = [];

  for (const entry of latestById.values()) {
    if (queryKey) {
      const hay = `${entry.title || ""} ${entry.domain || ""} ${entry.asset_id} ${entry.summary || ""}`.toLowerCase();
      if (!hay.includes(queryKey)) continue;
    }
    const entryDomain = (entry.domain || "").trim().toLowerCase();
    const matchesTarget = Boolean(targetId && entry.asset_id === targetId);
    const matchesDomain = Boolean(
      domainKey &&
        entryDomain &&
        (entryDomain === domainKey || entryDomain.includes(domainKey) || domainKey.includes(entryDomain)),
    );
    if (matchesTarget) {
      sameDomain.unshift(entry);
    } else if (matchesDomain) {
      sameDomain.push(entry);
    } else {
      otherEditable.push(entry);
    }
  }

  return { sameDomain, otherEditable, excludedOnlineCount };
}

export function isPublicHttpsUrl(raw: string): boolean {
  try {
    const parsed = new URL(raw.trim());
    if (parsed.protocol !== "https:") return false;
    const host = parsed.hostname.toLowerCase();
    if (
      host === "localhost" ||
      host === "127.0.0.1" ||
      host === "::1" ||
      host.endsWith(".local") ||
      /^10\./.test(host) ||
      /^192\.168\./.test(host) ||
      /^172\.(1[6-9]|2\d|3[01])\./.test(host)
    ) {
      return false;
    }
    return host.includes(".");
  } catch {
    return false;
  }
}

export function parseLinesList(raw: string): string[] {
  return raw
    .split(/[\n,，]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

export function parsePublicHttpsUrls(raw: string): { valid: string[]; invalid: string[] } {
  const valid: string[] = [];
  const invalid: string[] = [];
  const seen = new Set<string>();
  for (const token of raw.split(/[\n,\s]+/).map((s) => s.trim()).filter(Boolean)) {
    if (seen.has(token)) continue;
    seen.add(token);
    if (isPublicHttpsUrl(token)) valid.push(token);
    else invalid.push(token);
  }
  return { valid, invalid };
}

function asString(value: unknown, fallback = ""): string {
  if (typeof value === "string") return value;
  if (Array.isArray(value)) return value.filter((item) => typeof item === "string" && item.trim()).join("\n");
  return fallback;
}

function asStringArray(value: unknown): string[] {
  if (Array.isArray(value)) {
    return value
      .map((item) => {
        if (typeof item === "string") return item.trim();
        if (item && typeof item === "object") {
          const rec = item as Record<string, unknown>;
          return String(rec.statement || rec.when || rec.text || rec.label || rec.title || "").trim();
        }
        return "";
      })
      .filter(Boolean);
  }
  if (typeof value === "string" && value.trim()) {
    return value
      .split(/\n+/)
      .map((line) => line.trim())
      .filter(Boolean);
  }
  return [];
}

function normalizeMethodText(raw: unknown): string | undefined {
  if (typeof raw === "string") return raw.trim() || undefined;
  if (raw && typeof raw === "object") {
    const rec = raw as Record<string, unknown>;
    const term = asString(rec.term || rec.name || rec.kind).trim();
    const rolesObj = rec.roles && typeof rec.roles === "object" ? (rec.roles as Record<string, unknown>) : null;
    const roleParts = rolesObj
      ? Object.entries(rolesObj)
          .map(([k, v]) => {
            const val = asString(v).trim();
            return val ? `${k}: ${val}` : "";
          })
          .filter(Boolean)
      : [];
    if (term && roleParts.length) return `${term} (${roleParts.join("; ")})`;
    if (term) return term;
    if (roleParts.length) return roleParts.join("; ");
  }
  return undefined;
}

function normalizePath(raw: unknown): CreationStartingPath {
  const valid: CreationStartingPath[] = [
    "interview",
    "materials",
    "data_interview",
    "research",
    "work_records",
    "revise_or_derive",
  ];
  return typeof raw === "string" && (valid as string[]).includes(raw)
    ? (raw as CreationStartingPath)
    : "interview";
}

function normalizeMode(raw: unknown, path: CreationStartingPath): EpistemicMode {
  if (raw === "interview" || raw === "works" || raw === "research") return raw;
  return epistemicModeForPath(path);
}

function normalizeAdoption(raw: unknown): JudgmentAdoption {
  if (raw === "pending" || raw === "personal" || raw === "research" || raw === "set_aside") {
    return raw;
  }
  if (raw === "adopted") return "personal";
  if (raw === "rejected" || raw === "shelved") return "set_aside";
  return "pending";
}

export function normalizeQuestionCard(raw: unknown): StudioQuestionCard | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const prompt = asString(r.prompt || r.question).trim();
  if (!prompt) return null;

  const parseOption = (opt: unknown, fallbackLabel: string) => {
    if (typeof opt === "string") return { label: opt.trim() || fallbackLabel };
    if (opt && typeof opt === "object") {
      const o = opt as Record<string, unknown>;
      return {
        label: asString(o.label || o.title || o.text, fallbackLabel).trim() || fallbackLabel,
        description: asString(o.description || o.detail).trim() || undefined,
      };
    }
    return { label: fallbackLabel };
  };

  const optionsList = Array.isArray(r.options) ? r.options : [];
  const option_a = parseOption(r.option_a ?? optionsList[0], "A");
  const option_b = parseOption(r.option_b ?? optionsList[1], "B");

  const sourceQuotesRaw = Array.isArray(r.source_quotes) ? r.source_quotes : [];
  const source_quotes = sourceQuotesRaw
    .filter((q): q is Record<string, unknown> => Boolean(q && typeof q === "object"))
    .map((q) => ({
      label: asString(q.label || q.source).trim() || undefined,
      text: asString(q.text || q.quote).trim(),
    }))
    .filter((q) => Boolean(q.text));

  return {
    question_id: asString(r.question_id || r.id, `q-${Date.now()}`),
    prompt,
    context: asString(r.context || r.rationale).trim() || undefined,
    option_a,
    option_b,
    neither_label: asString(r.neither_label).trim() || undefined,
    allow_rationale: r.allow_rationale !== false,
    target_judgment_id: asString(r.target_judgment_id).trim() || undefined,
    k05_scope_only: Boolean(r.k05_scope_only),
    ...(source_quotes.length ? { source_quotes } : {}),
  };
}

function normalizeTier(raw: unknown): 1 | 2 | 3 {
  if (raw === 2 || raw === "2") return 2;
  if (raw === 3 || raw === "3") return 3;
  return 1;
}

function normalizeExample(raw: unknown): StudioJudgmentExample | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const summary = asString(r.summary).trim();
  const context = asString(r.context).trim();
  const application = asString(r.application).trim();
  const result = asString(r.result).trim();
  if (!summary || !context || !application || !result) return null;
  const input = asString(r.input).trim();
  return { summary, context, ...(input ? { input } : {}), application, result };
}

function normalizeTriageReasons(raw: unknown): StudioTriageReason[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map((item) => ({
      code: asString(item.code, "review"),
      label: asString(item.label || item.message || item.code),
    }))
    .filter((item) => Boolean(item.label));
}

export function normalizeJudgment(raw: unknown, index = 0): StudioJudgment {
  const r = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  const quotes = asStringArray(r.quotes);
  if (!quotes.length && typeof r.source_quote === "string" && r.source_quote.trim()) {
    quotes.push(r.source_quote.trim());
  }
  const example = normalizeExample(r.example);
  const fabricatedQuotes = asStringArray(r.fabricated_quotes);
  const triageReasons = normalizeTriageReasons(r.triage_reasons);
  return {
    id: asString(r.id || r.judgment_id, `judgment-${index + 1}`),
    focus: asString(r.focus || r.question).trim(),
    statement: asString(r.statement || r.judgment).trim(),
    form: r.form === "conclusion" ? "conclusion" : r.form === "rule" ? "rule" : undefined,
    answer_kind: asString(r.answer_kind).trim() || undefined,
    method: normalizeMethodText(r.method),
    reasons: asStringArray(r.reasons ?? r.why),
    applies_when: asString(r.applies_when ?? r.conditions).trim(),
    boundaries: asString(r.boundaries).trim(),
    exceptions: asStringArray(r.exceptions),
    misuse: asStringArray(r.misuse),
    ...(example ? { example } : {}),
    source_refs: asStringArray(r.source_refs),
    quotes,
    quote_verified: Boolean(r.quote_verified),
    ...(fabricatedQuotes.length ? { fabricated_quotes: fabricatedQuotes } : {}),
    ...(typeof r.authority_rank === "number" ? { authority_rank: r.authority_rank } : {}),
    ...(r.has_conflict ? { has_conflict: true } : {}),
    ...(asString(r.conflict_summary).trim() ? { conflict_summary: asString(r.conflict_summary).trim() } : {}),
    ...(asString(r.triage_bucket).trim() ? { triage_bucket: asString(r.triage_bucket).trim() } : {}),
    ...(triageReasons.length ? { triage_reasons: triageReasons } : {}),
    adoption: normalizeAdoption(r.adoption),
    origin: asString(r.origin).trim() || undefined,
    untouched_from_source: Boolean(r.untouched_from_source),
  };
}

export function normalizeMaterial(raw: unknown, index = 0): StudioMaterialItem {
  const r = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  return {
    material_id: asString(r.material_id || r.id, `mat-${index + 1}`),
    unit_id: asString(r.unit_id).trim() || undefined,
    title: asString(r.title || r.filename || r.uri, `Material ${index + 1}`),
    origin: asString(r.origin, "paste"),
    ownership: r.ownership === "research" ? "research" : "works",
    authority_rank: typeof r.authority_rank === "number" ? r.authority_rank : undefined,
    authority_label: asString(r.authority_label).trim() || undefined,
    sha256: asString(r.sha256).trim() || undefined,
    char_count: typeof r.char_count === "number" ? r.char_count : undefined,
    chunk_count: typeof r.chunk_count === "number" ? r.chunk_count : undefined,
    uri: asString(r.uri || r.url).trim() || undefined,
    filename: asString(r.filename).trim() || undefined,
    fetched_at: asString(r.fetched_at).trim() || undefined,
    original_text: asString(r.original_text).trim() || undefined,
    chunks: Array.isArray(r.chunks) ? r.chunks.filter((c): c is string => typeof c === "string") : undefined,
    added_at: asString(r.added_at).trim() || undefined,
  };
}

export function normalizeToolEvent(raw: unknown): StudioToolEvent | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const tool = asString(r.tool || r.name).trim();
  const label = asString(r.label || r.message || tool).trim();
  if (!tool && !label) return null;
  return {
    id: asString(r.id).trim() || undefined,
    tool: tool || "tool",
    status: asString(r.status, "done"),
    label: label || tool,
    detail: asString(r.detail).trim() || undefined,
  };
}

export const CREATION_DOMAIN_PRESETS = [
  { id: "writing", zh: "内容写作", en: "Writing" },
  { id: "engineering", zh: "软件工程", en: "Software Engineering" },
  { id: "product", zh: "产品设计", en: "Product & Design" },
  { id: "management", zh: "团队管理", en: "Management" },
  { id: "taste", zh: "审美品味", en: "Taste & Craft" },
  { id: "research", zh: "行业研究", en: "Research & Analysis" },
] as const;

export function normalizeProbeCoverage(raw: unknown): StudioProbeCoverage | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const dimsRaw = Array.isArray(r.dimensions) ? r.dimensions : [];
  const dimensions = dimsRaw
    .filter((d): d is Record<string, unknown> => Boolean(d && typeof d === "object"))
    .map((d) => ({
      id: asString(d.id),
      label_zh: asString(d.label_zh || d.id),
      label_en: asString(d.label_en || d.id),
      covered: Boolean(d.covered),
      covered_count: typeof d.covered_count === "number" ? d.covered_count : 0,
      total_count: typeof d.total_count === "number" ? d.total_count : 0,
    }))
    .filter((d) => Boolean(d.id));
  const npRaw = r.next_probe && typeof r.next_probe === "object" ? (r.next_probe as Record<string, unknown>) : null;
  const next_probe = npRaw && asString(npRaw.dimension)
    ? {
        dimension: asString(npRaw.dimension),
        label_zh: asString(npRaw.label_zh || npRaw.dimension),
        label_en: asString(npRaw.label_en || npRaw.dimension),
        target_judgment_id: asString(npRaw.target_judgment_id).trim() || null,
        target_focus: asString(npRaw.target_focus).trim() || null,
        prompt_hint_zh: asString(npRaw.prompt_hint_zh).trim() || undefined,
        prompt_hint_en: asString(npRaw.prompt_hint_en).trim() || undefined,
      }
    : null;
  return {
    dimensions,
    covered_count: typeof r.covered_count === "number" ? r.covered_count : dimensions.filter((d) => d.covered).length,
    total_dimensions: typeof r.total_dimensions === "number" ? r.total_dimensions : Math.max(dimensions.length, 6),
    next_probe,
  };
}

export function normalizeMessage(raw: unknown, index = 0): StudioMessage {
  const r = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  const role = r.role === "user" || r.role === "system" ? r.role : "assistant";
  const toolEvents = Array.isArray(r.tool_events)
    ? r.tool_events.map(normalizeToolEvent).filter((e): e is StudioToolEvent => Boolean(e))
    : undefined;
  const citations = Array.isArray(r.citations)
    ? r.citations
        .filter((c): c is Record<string, unknown> => Boolean(c && typeof c === "object"))
        .map((c) => ({
          title: asString(c.title).trim() || undefined,
          uri: asString(c.uri || c.url).trim() || undefined,
          url: asString(c.url || c.uri).trim() || undefined,
          quote: asString(c.quote || c.excerpt).trim() || undefined,
        }))
    : undefined;
  const pgRaw = r.polish_guard && typeof r.polish_guard === "object" ? (r.polish_guard as Record<string, unknown>) : null;
  const polish_guard = pgRaw
    ? {
        applied: Boolean(pgRaw.applied),
        rejected: Boolean(pgRaw.rejected),
        length_ratio: typeof pgRaw.length_ratio === "number" ? pgRaw.length_ratio : 1,
      }
    : undefined;

  return {
    id: asString(r.id || r.message_id, `msg-${index + 1}`),
    role,
    text: asString(r.text ?? r.content),
    kind: asString(r.kind).trim() || undefined,
    card: null,
    ...(toolEvents?.length ? { tool_events: toolEvents } : {}),
    ...(citations?.length ? { citations } : {}),
    ...(asString(r.raw_text).trim() ? { raw_text: asString(r.raw_text) } : {}),
    ...(asString(r.polished_text).trim() ? { polished_text: asString(r.polished_text) } : {}),
    ...(polish_guard ? { polish_guard } : {}),
    ...(asString(r.audio_id).trim() ? { audio_id: asString(r.audio_id).trim() } : {}),
    ...(asString(r.audio_url).trim() ? { audio_url: asString(r.audio_url).trim() } : {}),
    ...(typeof r.audio_duration_ms === "number" ? { audio_duration_ms: r.audio_duration_ms } : {}),
    ...(r.restored_raw ? { restored_raw: true } : {}),
    created_at: asString(r.created_at).trim() || undefined,
  };
}

export function normalizeDiffSummary(raw: unknown): StudioDiffSummary | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  if (r.ok === false) return null;
  const left = r.left && typeof r.left === "object" ? (r.left as Record<string, unknown>) : null;
  const right = r.right && typeof r.right === "object" ? (r.right as Record<string, unknown>) : null;
  const normalizeChangeList = (input: unknown): StudioDiffChange[] => {
    if (!Array.isArray(input)) return [];
    return input.map((item, idx) => {
      if (typeof item === "string") return { id: item, focus: item };
      if (item && typeof item === "object") {
        const rec = item as Record<string, unknown>;
        const rawFieldDiffs = Array.isArray(rec.field_diffs) ? rec.field_diffs : [];
        const field_diffs: StudioFieldDiff[] = rawFieldDiffs
          .filter((fd): fd is Record<string, unknown> => Boolean(fd && typeof fd === "object"))
          .map((fd) => ({
            field: asString(fd.field, "statement"),
            before: asString(fd.before),
            after: asString(fd.after),
          }))
          .filter((fd) => fd.before !== fd.after);
        return {
          id: asString(rec.id || rec.judgment_id, `item-${idx + 1}`),
          focus: asString(rec.focus || rec.question).trim() || undefined,
          statement: asString(rec.statement).trim() || undefined,
          before: asString(rec.before).trim() || undefined,
          after: asString(rec.after).trim() || undefined,
          fields: Array.isArray(rec.fields) ? rec.fields.filter((f): f is string => typeof f === "string") : undefined,
          ...(field_diffs.length ? { field_diffs } : {}),
        };
      }
      return { id: `item-${idx + 1}` };
    });
  };
  const added = normalizeChangeList(r.added);
  const modified = normalizeChangeList(r.modified ?? r.changed);
  const withdrawn = normalizeChangeList(r.withdrawn ?? r.removed);
  const unchanged_count =
    typeof r.unchanged_count === "number"
      ? r.unchanged_count
      : Array.isArray(r.unchanged)
        ? r.unchanged.length
        : 0;
  const summary_lines = asStringArray(r.summary_lines ?? r.lines);
  const rawAffected = Array.isArray(r.affected_by_change) ? r.affected_by_change : [];
  const affected_by_change: StudioAffectedByChange[] = rawAffected
    .map((aff, idx) => {
      if (typeof aff === "string" && aff.trim()) return { id: aff.trim() };
      if (aff && typeof aff === "object") {
        const rec = aff as Record<string, unknown>;
        const id = asString(rec.id || rec.judgment_id || rec.target_id, `affected-${idx + 1}`).trim();
        if (!id) return null;
        return {
          id,
          focus: asString(rec.focus).trim() || undefined,
          reason: asString(rec.reason || rec.statement || rec.effect).trim() || undefined,
          relationship: asString(rec.relationship || rec.kind || rec.via).trim() || undefined,
        };
      }
      return null;
    })
    .filter((x): x is StudioAffectedByChange => Boolean(x));
  return {
    base_asset_id:
      asString(
        r.base_asset_id || r.asset_id || left?.asset_id || left?.id || right?.asset_id || right?.id,
      ).trim() || undefined,
    base_version:
      asString(r.base_version || r.from_version || left?.version || left?.asset_version).trim() ||
      undefined,
    target_version:
      asString(r.target_version || r.to_version || right?.version || right?.asset_version).trim() ||
      undefined,
    added,
    modified,
    withdrawn,
    unchanged_count,
    summary_lines,
    ...(affected_by_change.length ? { affected_by_change } : {}),
  };
}

export function normalizeHealthMetrics(raw: unknown): StudioHealthMetrics | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const bc = (r.brake_coverage && typeof r.brake_coverage === "object" ? r.brake_coverage : {}) as Record<string, unknown>;
  const cl = (r.blind_selection_clarity && typeof r.blind_selection_clarity === "object" ? r.blind_selection_clarity : {}) as Record<string, unknown>;
  const iso = (r.isolated_nodes && typeof r.isolated_nodes === "object" ? r.isolated_nodes : {}) as Record<string, unknown>;
  const bf = (r.budget_floor && typeof r.budget_floor === "object" ? r.budget_floor : {}) as Record<string, unknown>;
  return {
    tier: normalizeTier(r.tier),
    active_judgment_count: typeof r.active_judgment_count === "number" ? r.active_judgment_count : 0,
    relationship_count: typeof r.relationship_count === "number" ? r.relationship_count : 0,
    brake_coverage: {
      covered: typeof bc.covered === "number" ? bc.covered : 0,
      total: typeof bc.total === "number" ? bc.total : 0,
      pct: typeof bc.pct === "number" ? bc.pct : 0,
      strong_unbraked_ids: asStringArray(bc.strong_unbraked_ids),
      status: asString(bc.status, "empty"),
    },
    blind_selection_clarity: {
      clear: typeof cl.clear === "number" ? cl.clear : 0,
      total: typeof cl.total === "number" ? cl.total : 0,
      pct: typeof cl.pct === "number" ? cl.pct : 0,
      flagged_ids: asStringArray(cl.flagged_ids),
      status: asString(cl.status, "empty"),
    },
    isolated_nodes: {
      count: typeof iso.count === "number" ? iso.count : 0,
      total: typeof iso.total === "number" ? iso.total : 0,
      isolated_ids: asStringArray(iso.isolated_ids),
      tier1_restraint_exempt: Boolean(iso.tier1_restraint_exempt),
      status: asString(iso.status, "exempt"),
    },
    budget_floor: {
      available: Boolean(bf.available),
      overview_ok: Boolean(bf.overview_ok),
      floor_bytes: typeof bf.floor_bytes === "number" ? bf.floor_bytes : null,
      required_bytes: typeof bf.required_bytes === "number" ? bf.required_bytes : null,
      budget_ceiling_bytes: typeof bf.budget_ceiling_bytes === "number" ? bf.budget_ceiling_bytes : 32000,
      safe_under_32k: Boolean(bf.safe_under_32k),
      status: asString(bf.status, "pending_compile"),
    },
  };
}

export function normalizeDiagnostics(raw: unknown): StudioPreviewDiagnostic[] {
  const out: StudioPreviewDiagnostic[] = [];
  const seen = new Set<string>();

  const pushEntry = (level: string, message: string, code?: string) => {
    const cleanMsg = message.trim();
    if (!cleanMsg) return;
    const cleanLevel = level.trim() || "info";
    const dedupeKey = `${cleanLevel}|${code || ""}|${cleanMsg}`;
    if (seen.has(dedupeKey)) return;
    seen.add(dedupeKey);
    out.push({ level: cleanLevel, ...(code ? { code } : {}), message: cleanMsg });
  };

  const collectList = (items: unknown, defaultLevel = "info") => {
    if (!Array.isArray(items)) return;
    for (const item of items) {
      if (typeof item === "string") {
        pushEntry(defaultLevel, item);
      } else if (item && typeof item === "object") {
        const r = item as Record<string, unknown>;
        const message = asString(r.message || r.detail || r.error || r.code);
        const level = asString(r.level || r.severity, defaultLevel);
        const code = asString(r.code).trim() || undefined;
        pushEntry(level, message, code);
      }
    }
  };

  if (Array.isArray(raw)) {
    collectList(raw, "info");
    return out;
  }

  if (raw && typeof raw === "object") {
    const r = raw as Record<string, unknown>;
    collectList(r.errors, "error");
    collectList(r.warnings, "warning");
    collectList(r.diagnostics, "info");

    const valInput =
      r.validate_input && typeof r.validate_input === "object"
        ? (r.validate_input as Record<string, unknown>)
        : null;
    if (valInput) {
      collectList(valInput.errors, "error");
      collectList(valInput.warnings, "warning");
      collectList(valInput.diagnostics, "info");
    }

    const valSys =
      r.validate_system && typeof r.validate_system === "object"
        ? (r.validate_system as Record<string, unknown>)
        : null;
    if (valSys) {
      collectList(valSys.diagnostics, "info");
      const sysInner =
        valSys.system && typeof valSys.system === "object"
          ? (valSys.system as Record<string, unknown>)
          : null;
      if (sysInner) {
        collectList(sysInner.errors, "error");
        collectList(sysInner.warnings, "warning");
        collectList(sysInner.diagnostics, "info");
      }
    }

    const review =
      r.review && typeof r.review === "object" ? (r.review as Record<string, unknown>) : null;
    if (review) {
      collectList(review.warnings, "warning");
      collectList(review.diagnostics, "info");
    }
  }

  return out;
}

function normalizeRelationships(raw: unknown): StudioRelationship[] {
  if (!Array.isArray(raw)) return [];
  const validKinds: StudioRelationshipKind[] = ["support", "qualify", "conflict", "complement"];
  return raw
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map((item, idx) => {
      const k = asString(item.kind, "qualify") as StudioRelationshipKind;
      return {
        id: asString(item.id, `rel:${idx + 1}`),
        kind: validKinds.includes(k) ? k : "qualify",
        from: asString(item.from || item.from_id).trim(),
        to: asString(item.to || item.to_id).trim(),
        statement: asString(item.statement).trim(),
      };
    })
    .filter((rel) => Boolean(rel.from && rel.to && rel.from !== rel.to));
}

function normalizeReadingSections(raw: unknown): StudioReadingSection[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map((item, idx) => ({
      id: asString(item.id, `sec:${idx + 1}`),
      number: asString(item.number).trim() || undefined,
      title: asString(item.title, `Section ${idx + 1}`),
      range: asString(item.range).trim() || undefined,
      judgments: asStringArray(item.judgments ?? item.judgment_ids),
    }))
    .filter((sec) => Boolean(sec.title));
}

export function normalizeStageABlueprint(raw: unknown): StudioStageABlueprint | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const rawTopics = Array.isArray(r.topics) ? r.topics : [];
  const topics: StudioStageATopic[] = rawTopics
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map((item, idx) => ({
      topic_id: asString(item.topic_id, `topic-${idx + 1}`),
      judgment_id: asString(item.judgment_id).trim() || null,
      focus: asString(item.focus),
      stance: asString(item.stance),
      form: asString(item.form).trim() || undefined,
      applies_when: asString(item.applies_when).trim() || undefined,
      boundaries: asString(item.boundaries).trim() || undefined,
      exceptions: Array.isArray(item.exceptions) ? item.exceptions : [],
      misuse: asStringArray(item.misuse),
      source_refs: asStringArray(item.source_refs),
      source_count: typeof item.source_count === "number" ? item.source_count : asStringArray(item.source_refs).length,
      quotes: asStringArray(item.quotes),
      highest_rank: typeof item.highest_rank === "number" ? item.highest_rank : 3,
      authority_label: asString(item.authority_label).trim() || undefined,
      has_conflict: Boolean(item.has_conflict),
      conflict_summary: asString(item.conflict_summary).trim() || undefined,
      missing_brake: Boolean(item.missing_brake),
      section_title: asString(item.section_title).trim() || undefined,
    }))
    .filter((t) => Boolean(t.focus || t.stance));
  return {
    status: asString(r.status, "draft"),
    recommended_tier: normalizeTier(r.recommended_tier),
    selected_tier: normalizeTier(r.selected_tier ?? r.recommended_tier),
    tier_rationale: asString(r.tier_rationale),
    highest_question: asString(r.highest_question),
    asset_boundaries: asString(r.asset_boundaries),
    map_reduce_used: Boolean(r.map_reduce_used),
    raw_claims_count: typeof r.raw_claims_count === "number" ? r.raw_claims_count : 0,
    conflicts_resolved: typeof r.conflicts_resolved === "number" ? r.conflicts_resolved : 0,
    topics,
  };
}

export function normalizeStageBTriage(raw: unknown): StudioStageBTriage | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const mapItem = (item: unknown, idx: number): StudioStageBTriageItem | null => {
    if (!item || typeof item !== "object") return null;
    const rec = item as Record<string, unknown>;
    const judgment_id = asString(rec.judgment_id || rec.id).trim();
    if (!judgment_id) return null;
    return {
      judgment_id,
      focus: asString(rec.focus, `judgment-${idx + 1}`),
      statement: asString(rec.statement),
      authority_rank: typeof rec.authority_rank === "number" ? rec.authority_rank : 2,
      quote_verified: rec.quote_verified !== false,
      fabricated_quotes: asStringArray(rec.fabricated_quotes),
      reasons: normalizeTriageReasons(rec.reasons),
      adoption: normalizeAdoption(rec.adoption),
    };
  };
  const needs_decision = (Array.isArray(r.needs_decision) ? r.needs_decision : [])
    .map(mapItem)
    .filter((x): x is StudioStageBTriageItem => Boolean(x));
  const ready_to_review = (Array.isArray(r.ready_to_review) ? r.ready_to_review : [])
    .map(mapItem)
    .filter((x): x is StudioStageBTriageItem => Boolean(x));
  const qa = (r.quote_audit && typeof r.quote_audit === "object" ? r.quote_audit : {}) as Record<string, unknown>;
  const vi = (r.cli_validate_input && typeof r.cli_validate_input === "object" ? r.cli_validate_input : {}) as Record<string, unknown>;
  const vs = (r.cli_validate_system && typeof r.cli_validate_system === "object" ? r.cli_validate_system : {}) as Record<string, unknown>;
  return {
    needs_decision,
    ready_to_review,
    needs_decision_count: typeof r.needs_decision_count === "number" ? r.needs_decision_count : needs_decision.length,
    ready_to_review_count: typeof r.ready_to_review_count === "number" ? r.ready_to_review_count : ready_to_review.length,
    quote_audit: {
      total_quotes: typeof qa.total_quotes === "number" ? qa.total_quotes : 0,
      verified_quotes: typeof qa.verified_quotes === "number" ? qa.verified_quotes : 0,
      rejected_quotes: typeof qa.rejected_quotes === "number" ? qa.rejected_quotes : 0,
      all_verified: qa.all_verified !== false,
    },
    cli_validate_input: {
      ok: typeof vi.ok === "boolean" ? vi.ok : null,
      available: Boolean(vi.available),
      advisories: Array.isArray(vi.advisories) ? (vi.advisories as Array<{ code?: string; path?: string; message?: string }>) : [],
      diagnostics: Array.isArray(vi.diagnostics) ? (vi.diagnostics as Array<{ code?: string; path?: string; field?: string; message?: string }>) : [],
    },
    cli_validate_system: {
      ok: typeof vs.ok === "boolean" ? vs.ok : null,
      status: asString(vs.status).trim() || null,
      available: Boolean(vs.available),
      warnings: Array.isArray(vs.warnings) ? (vs.warnings as Array<{ code?: string; message?: string }>) : [],
      checks: Array.isArray(vs.checks) ? (vs.checks as Array<Record<string, unknown>>) : [],
      diagnostics: Array.isArray(vs.diagnostics) ? (vs.diagnostics as Array<{ code?: string; message?: string }>) : [],
    },
    tier: normalizeTier(r.tier),
  };
}

export function normalizeMasterVaultSummary(raw: unknown): StudioMasterVaultSummary | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const asset_uid = asString(r.asset_uid).trim();
  if (!asset_uid) return null;
  return {
    asset_uid,
    asset_id: asString(r.asset_id).trim() || null,
    title: asString(r.title, asset_uid),
    domain: asString(r.domain).trim() || undefined,
    language: asString(r.language).trim() || undefined,
    tier: normalizeTier(r.tier),
    current_version: asString(r.current_version).trim() || null,
    vault_dir: asString(r.vault_dir).trim() || undefined,
    audio_count: typeof r.audio_count === "number" ? r.audio_count : 0,
    source_count: typeof r.source_count === "number" ? r.source_count : 0,
    release_count: typeof r.release_count === "number" ? r.release_count : 0,
    raw_claims_count: typeof r.raw_claims_count === "number" ? r.raw_claims_count : 0,
    updated_at: asString(r.updated_at).trim() || undefined,
  };
}

export function normalizeStudioSession(raw: unknown): StudioDraftSession {
  const r = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  const starting_path = normalizePath(r.starting_path);
  const epistemic_mode = normalizeMode(r.epistemic_mode, starting_path);

  const researchPlanRaw = r.research_plan;
  const research_plan: StudioResearchPlan | null =
    researchPlanRaw && typeof researchPlanRaw === "object"
      ? {
          approved: Boolean((researchPlanRaw as Record<string, unknown>).approved || r.research_authorized),
          scope_summary: asString((researchPlanRaw as Record<string, unknown>).scope_summary),
          urls: asStringArray((researchPlanRaw as Record<string, unknown>).urls),
          queries: asStringArray((researchPlanRaw as Record<string, unknown>).queries),
          authorized_at: asString((researchPlanRaw as Record<string, unknown>).authorized_at).trim() || undefined,
          k05_notice: asString((researchPlanRaw as Record<string, unknown>).k05_notice).trim() || undefined,
        }
      : null;

  const sourceAssetRaw = r.source_asset;
  const source_asset: StudioSourceAssetRef | null =
    sourceAssetRaw && typeof sourceAssetRaw === "object"
      ? {
          asset_id: asString((sourceAssetRaw as Record<string, unknown>).asset_id),
          version: asString((sourceAssetRaw as Record<string, unknown>).version),
          title: asString((sourceAssetRaw as Record<string, unknown>).title),
          sha256: asString((sourceAssetRaw as Record<string, unknown>).sha256).trim() || undefined,
          mode: (sourceAssetRaw as Record<string, unknown>).mode === "derive" ? "derive" : "revise",
          next_version: asString((sourceAssetRaw as Record<string, unknown>).next_version).trim() || undefined,
          protected: Boolean((sourceAssetRaw as Record<string, unknown>).protected),
          original_judgment_ids: asStringArray((sourceAssetRaw as Record<string, unknown>).original_judgment_ids),
        }
      : null;

  const publishedRaw = r.published_asset;
  const published_asset: StudioPublishedAsset | null =
    publishedRaw && typeof publishedRaw === "object"
      ? {
          asset_id: asString((publishedRaw as Record<string, unknown>).asset_id),
          version: asString((publishedRaw as Record<string, unknown>).version),
          sha256: asString((publishedRaw as Record<string, unknown>).sha256),
          file: asString((publishedRaw as Record<string, unknown>).file).trim() || undefined,
          library_root: asString((publishedRaw as Record<string, unknown>).library_root).trim() || undefined,
          protected: Boolean((publishedRaw as Record<string, unknown>).protected),
          recovery_code: asString((publishedRaw as Record<string, unknown>).recovery_code).trim() || undefined,
          published_at: asString((publishedRaw as Record<string, unknown>).published_at).trim() || undefined,
        }
      : null;

  const sources: StudioSourceRecord[] = Array.isArray(r.sources)
    ? r.sources
        .filter((s): s is Record<string, unknown> => Boolean(s && typeof s === "object"))
        .map((s, idx) => ({
          id: asString(s.id || s.source_id, `src-${idx + 1}`),
          title: asString(s.title || s.uri, `Source ${idx + 1}`),
          identity: asString(s.identity).trim() || undefined,
          uri: asString(s.uri || s.url).trim() || undefined,
          sha256: asString(s.sha256).trim() || undefined,
          fetched_at: asString(s.fetched_at).trim() || undefined,
          origin: asString(s.origin).trim() || undefined,
          material_id: asString(s.material_id).trim() || undefined,
        }))
    : [];

  return {
    draft_id: asString(r.draft_id || r.id, `draft-${Date.now()}`),
    starting_path,
    epistemic_mode,
    title: asString(r.title),
    summary: asString(r.summary),
    domain: asString(r.domain),
    language: asString(r.language).trim() || undefined,
    keywords: asStringArray(r.keywords),
    worldview: asStringArray(r.worldview),
    value_order: asStringArray(r.value_order),
    tier: normalizeTier(r.tier),
    highest_question: asString(r.highest_question),
    asset_boundaries: asString(r.asset_boundaries),
    relationships: normalizeRelationships(r.relationships),
    reading_sections: normalizeReadingSections(r.reading_sections),
    stage: asString(r.stage, "interview"),
    stage_a_blueprint: normalizeStageABlueprint(r.stage_a_blueprint),
    stage_b_triage: normalizeStageBTriage(r.stage_b_triage),
    vault_uid: asString(r.vault_uid).trim() || null,
    creator:
      r.creator && typeof r.creator === "object"
        ? (r.creator as { id?: string; name?: string; kind?: string })
        : null,
    materials: Array.isArray(r.materials) ? r.materials.map((m, idx) => normalizeMaterial(m, idx)) : [],
    sources,
    research_authorized: Boolean(r.research_authorized || research_plan?.approved),
    research_plan,
    source_asset,
    messages: Array.isArray(r.messages) ? r.messages.map((m, idx) => normalizeMessage(m, idx)) : [],
    pending_question_card: null,
    judgments: Array.isArray(r.judgments) ? r.judgments.map((j, idx) => normalizeJudgment(j, idx)) : [],
    probe_coverage: normalizeProbeCoverage(r.probe_coverage),
    published_asset,
    created_at: asString(r.created_at).trim() || undefined,
    updated_at: asString(r.updated_at, new Date().toISOString()),
  };
}

export function normalizeStudioSummary(raw: unknown): StudioDraftSummary {
  const r = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  const starting_path = normalizePath(r.starting_path);
  const epistemic_mode = normalizeMode(r.epistemic_mode, starting_path);
  const judgments = Array.isArray(r.judgments) ? r.judgments.map((j, i) => normalizeJudgment(j, i)) : [];
  const materials = Array.isArray(r.materials) ? r.materials : [];
  const judgment_count =
    typeof r.judgment_count === "number" ? r.judgment_count : judgments.length;
  const adopted_count =
    typeof r.adopted_count === "number"
      ? r.adopted_count
      : judgments.filter((j) => j.adoption === "personal" || j.adoption === "research").length;
  const material_count =
    typeof r.material_count === "number" ? r.material_count : materials.length;

  return {
    draft_id: asString(r.draft_id || r.id),
    starting_path,
    epistemic_mode,
    title: asString(r.title),
    summary: asString(r.summary).trim() || undefined,
    domain: asString(r.domain).trim() || undefined,
    judgment_count,
    adopted_count,
    material_count,
    has_voice_messages: Boolean(r.has_voice_messages),
    voice_message_count: typeof r.voice_message_count === "number" ? r.voice_message_count : 0,
    source_asset:
      r.source_asset && typeof r.source_asset === "object"
        ? normalizeStudioSession({ source_asset: r.source_asset }).source_asset
        : null,
    published_asset:
      r.published_asset && typeof r.published_asset === "object"
        ? normalizeStudioSession({ published_asset: r.published_asset }).published_asset
        : null,
    created_at: asString(r.created_at).trim() || undefined,
    updated_at: asString(r.updated_at, new Date().toISOString()),
  };
}

export function computeAdoptionStats(judgments: StudioJudgment[]) {
  let adopted = 0;
  let pending = 0;
  let setAside = 0;
  let verifiedQuotes = 0;
  for (const j of judgments) {
    if (j.adoption === "personal" || j.adoption === "research") adopted += 1;
    else if (j.adoption === "set_aside") setAside += 1;
    else pending += 1;
    if (j.quote_verified) verifiedQuotes += 1;
  }
  return {
    total: judgments.length,
    adopted,
    pending,
    setAside,
    verifiedQuotes,
  };
}

export function decodeBase64Bytes(b64: string): Uint8Array {
  const clean = b64.replace(/\s+/g, "");
  if (typeof globalThis.atob === "function") {
    const binary = globalThis.atob(clean);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i += 1) {
      bytes[i] = binary.charCodeAt(i);
    }
    return bytes;
  }
  return new Uint8Array();
}

export function studioDraftToLegacyDocument(draft: StudioDraftSession): StudioDocument {
  const activeJudgments = draft.judgments.filter((j) => j.adoption !== "set_aside");
  return {
    id: draft.draft_id,
    assetId: draft.published_asset?.asset_id || draft.source_asset?.asset_id,
    title: draft.title,
    summary: draft.summary,
    domain: draft.domain,
    domains: draft.domain ? [draft.domain] : [],
    relation: draft.epistemic_mode === "research" ? "research" : "mine",
    stage: draft.published_asset ? "saved" : "draft",
    version: draft.published_asset?.version || draft.source_asset?.next_version || "1.0.0",
    updated: draft.updated_at,
    author: draft.creator?.name || "",
    source: draft.sources.map((s) => s.title).join(", "),
    issues: activeJudgments.map((j) => ({
      id: j.id,
      question: j.focus,
      judgment: j.statement,
      why: j.reasons.join("\n"),
      conditions: [j.applies_when, j.boundaries, ...j.exceptions].filter(Boolean).join("\n"),
      source: j.source_refs.join(", "),
      form: j.form,
    })),
    changes: [],
    ...(draft.published_asset
      ? {
          realSave: {
            asset_id: draft.published_asset.asset_id,
            version: draft.published_asset.version,
            title: draft.title,
            file: draft.published_asset.file || "",
            sha256: draft.published_asset.sha256 || "",
            library_root: draft.published_asset.library_root,
            protected: draft.published_asset.protected,
            recovery_code: draft.published_asset.recovery_code,
            saved_at: draft.published_asset.published_at || draft.updated_at,
          },
        }
      : {}),
  };
}
