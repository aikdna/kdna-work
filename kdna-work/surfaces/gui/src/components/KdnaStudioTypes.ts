import type { KdnaCandidate, LibraryAssetEntry } from "../api";

export type StudioReplacementLimit = { trigger: string; limit: string; replacement: string };

/** Legacy/shared studio issue shape used by personal save and revision helpers. */
export type StudioIssue = {
  id: string;
  question: string;
  judgment: string;
  why: string;
  conditions: string;
  source: string;
  form?: "rule" | "conclusion";
  material_source_digest?: string;
  replacement_limit?: StudioReplacementLimit;
};

export type RealSaveReceipt = {
  asset_id: string;
  version: string;
  title: string;
  file: string;
  sha256: string;
  library_root?: string;
  /** The version this receipt was revised from (latest revision only). */
  revision_from?: string;
  /** Revision mapping notes, persisted with the receipt so a remount keeps them. */
  mapping_notes?: string[];
  protected?: boolean;
  recovery_code?: string;
  diff_summary?: StudioDiffSummary;
  saved_at: string;
};

/** A non-secret link between a draft and its protected personal asset. */
export type PersonalSaveReceipt = {
  asset_id: string;
  version: string;
  /** Plaintext index label; never key material. */
  label?: string;
  at?: string;
};

export type StudioDocument = {
  example?: boolean;
  id: string;
  title: string;
  summary: string;
  domain: string;
  domains?: string[];
  relation: "mine" | "collected" | "research";
  stage: "draft" | "saved";
  version: string;
  updated: string;
  author: string;
  source: string;
  issues: StudioIssue[];
  changes: string[];
  /** Stable real-library coordinate, assigned once before the first create. */
  assetId?: string;
  /** Present only after the native create + install actually succeeded. */
  realSave?: RealSaveReceipt;
  /** Present only after a protected personal create/revision actually succeeded. */
  personalSave?: PersonalSaveReceipt;
};

export type StudioRevisionDocument = StudioDocument & {
  withdrawn_judgment_ids?: string[];
  replacement_limit_edits?: string[];
};

export type StudioEntry = "materials" | "personal" | "interview" | "research";
export type StudioChoice = "conclusion" | "situation" | "context" | "uncertain" | "other";

export type StudioMaterialReview = {
  title: string;
  status: "loading" | "ready" | "error";
  candidates: KdnaCandidate[];
  rejected: number[];
  digest?: string;
  error?: string;
};

export type StudioSession = {
  id: string;
  entry: StudioEntry;
  intent: string;
  example: boolean;
  document: StudioDocument;
  materials: string[];
  notes: string[];
  choice?: StudioChoice;
  confirmedChoice?: StudioChoice;
  skipped?: boolean;
  materialReview?: StudioMaterialReview;
};

/* ── Persistent Multi-Pathway Creation & Revision Studio Types ─────────────── */

export type CreationStartingPath =
  | "interview"
  | "materials"
  | "data_interview"
  | "research"
  | "work_records"
  | "revise_or_derive";

export type EpistemicMode = "interview" | "works" | "research";

export type MaterialOwnership = "works" | "research";

export type MaterialOrigin =
  | "record"
  | "file"
  | "paste"
  | "obsidian"
  | "feishu"
  | "web"
  | "asset"
  | "work_session"
  | "local_paths"
  | "notes"
  | "git_commit"
  | "git_pr"
  | "git_adr"
  | "feedback";

export type JudgmentAdoption = "pending" | "personal" | "research" | "set_aside";

export type CreationStudioSeedNoteItem = {
  id: string;
  text: string;
  originalText?: string;
  domainName?: string;
};

/**
 * Cross-seam handoff payload allowing Notes buckets, Asset Library "Revise",
 * and Feedback sheets to launch a pre-seeded Creation Studio session in 1 click.
 */
export type CreationStudioSeed = {
  startingPath: CreationStartingPath;
  domainName?: string;
  noteItems?: CreationStudioSeedNoteItem[];
  sessionIds?: string[];
  sourceAssetId?: string;
  sourceAssetVersion?: string;
  sourceAssetTitle?: string;
  openingText?: string;
  epistemicMode?: EpistemicMode;
  revisionMode?: "revise" | "derive";
};

export type StudioMaterialItem = {
  material_id: string;
  unit_id?: string;
  title: string;
  origin: MaterialOrigin | string;
  ownership: MaterialOwnership;
  authority_rank?: 1 | 2 | 3 | 4 | number;
  authority_label?: string;
  sha256?: string;
  char_count?: number;
  chunk_count?: number;
  uri?: string;
  filename?: string;
  fetched_at?: string;
  original_text?: string;
  chunks?: string[];
  added_at?: string;
};

export type StudioSourceRecord = {
  id: string;
  title: string;
  identity?: string;
  uri?: string;
  sha256?: string;
  fetched_at?: string;
  origin?: string;
  material_id?: string;
};

export type StudioResearchPlan = {
  approved: boolean;
  scope_summary: string;
  urls: string[];
  queries: string[];
  authorized_at?: string;
  k05_notice?: string;
};

export type StudioSourceAssetRef = {
  asset_id: string;
  version: string;
  title: string;
  sha256?: string;
  mode: "revise" | "derive";
  next_version?: string;
  protected?: boolean;
  original_judgment_ids?: string[];
};

export type StudioToolEvent = {
  id?: string;
  tool: string;
  status: "running" | "done" | "error" | string;
  label: string;
  detail?: string;
};

export type StudioQuestionOption = {
  label: string;
  description?: string;
};

export type StudioQuestionCard = {
  question_id: string;
  prompt: string;
  context?: string;
  option_a: StudioQuestionOption;
  option_b: StudioQuestionOption;
  neither_label?: string;
  allow_rationale: boolean;
  target_judgment_id?: string;
  k05_scope_only?: boolean;
  source_quotes?: Array<{ label?: string; text: string }>;
};

export type StudioVoicePolishGuard = {
  applied: boolean;
  rejected: boolean;
  length_ratio: number;
};

export type StudioVoiceTurnInput = {
  raw_text: string;
  audio_id?: string;
  audio_url?: string;
  duration_ms?: number;
};

export type StudioProbeDimension = {
  id: string;
  label_zh: string;
  label_en: string;
  covered: boolean;
  covered_count: number;
  total_count: number;
};

export type StudioProbeCoverage = {
  dimensions: StudioProbeDimension[];
  covered_count: number;
  total_dimensions: number;
  next_probe: {
    dimension: string;
    label_zh: string;
    label_en: string;
    target_judgment_id?: string | null;
    target_focus?: string | null;
    prompt_hint_zh?: string;
    prompt_hint_en?: string;
  } | null;
};

export type StudioMessage = {
  id: string;
  role: "user" | "assistant" | "system";
  text: string;
  kind?: string;
  card?: StudioQuestionCard | null;
  tool_events?: StudioToolEvent[];
  citations?: Array<{ title?: string; uri?: string; url?: string; quote?: string }>;
  raw_text?: string;
  polished_text?: string;
  polish_guard?: StudioVoicePolishGuard;
  audio_id?: string;
  audio_url?: string;
  audio_duration_ms?: number;
  restored_raw?: boolean;
  created_at?: string;
};

export type StudioJudgmentExample = {
  summary: string;
  context: string;
  input?: string;
  application: string;
  result: string;
};

export type StudioTriageReason = {
  code: string;
  label: string;
};

export type StudioRelationshipKind = "support" | "qualify" | "conflict" | "complement";

export type StudioRelationship = {
  id: string;
  kind: StudioRelationshipKind;
  from: string;
  to: string;
  statement: string;
};

export type StudioReadingSection = {
  id: string;
  number?: string;
  title: string;
  range?: string;
  judgments: string[];
};

export type StudioStageATopic = {
  topic_id: string;
  judgment_id?: string | null;
  focus: string;
  stance: string;
  form?: "rule" | "conclusion" | string;
  applies_when?: string;
  boundaries?: string;
  exceptions?: Array<Record<string, unknown> | string>;
  misuse?: string[];
  source_refs: string[];
  source_count: number;
  quotes: string[];
  highest_rank: number;
  authority_label?: string;
  has_conflict: boolean;
  conflict_summary?: string;
  missing_brake: boolean;
  section_title?: string;
};

export type StudioStageABlueprint = {
  status: "draft" | "locked" | string;
  recommended_tier: 1 | 2 | 3;
  selected_tier: 1 | 2 | 3;
  tier_rationale: string;
  highest_question: string;
  asset_boundaries: string;
  map_reduce_used: boolean;
  raw_claims_count: number;
  conflicts_resolved: number;
  topics: StudioStageATopic[];
};

export type StudioStageBTriageItem = {
  judgment_id: string;
  focus: string;
  statement: string;
  authority_rank: number;
  quote_verified: boolean;
  fabricated_quotes: string[];
  reasons: StudioTriageReason[];
  adoption: JudgmentAdoption;
};

export type StudioStageBTriage = {
  needs_decision: StudioStageBTriageItem[];
  ready_to_review: StudioStageBTriageItem[];
  needs_decision_count: number;
  ready_to_review_count: number;
  quote_audit: {
    total_quotes: number;
    verified_quotes: number;
    rejected_quotes: number;
    all_verified: boolean;
  };
  cli_validate_input: {
    ok: boolean | null;
    available: boolean;
    advisories: Array<{ code?: string; path?: string; message?: string }>;
    diagnostics: Array<{ code?: string; path?: string; field?: string; message?: string }>;
  };
  cli_validate_system: {
    ok: boolean | null;
    status?: string | null;
    available: boolean;
    warnings: Array<{ code?: string; message?: string }>;
    checks: Array<Record<string, unknown>>;
    diagnostics: Array<{ code?: string; message?: string }>;
  };
  tier: 1 | 2 | 3;
};

export type StudioMasterVaultSummary = {
  asset_uid: string;
  asset_id?: string | null;
  title: string;
  domain?: string;
  language?: string;
  tier: 1 | 2 | 3;
  current_version?: string | null;
  vault_dir?: string;
  audio_count: number;
  source_count: number;
  release_count: number;
  raw_claims_count: number;
  updated_at?: string;
};

export type StudioJudgment = {
  id: string;
  focus: string;
  statement: string;
  form?: "rule" | "conclusion";
  answer_kind?: string;
  method?: string;
  reasons: string[];
  applies_when: string;
  boundaries: string;
  exceptions: string[];
  misuse: string[];
  example?: StudioJudgmentExample | null;
  source_refs: string[];
  quotes: string[];
  quote_verified: boolean;
  fabricated_quotes?: string[];
  authority_rank?: number;
  has_conflict?: boolean;
  conflict_summary?: string;
  triage_bucket?: "needs_decision" | "ready_to_review" | string;
  triage_reasons?: StudioTriageReason[];
  adoption: JudgmentAdoption;
  origin?: string;
  untouched_from_source?: boolean;
};

export type StudioPublishedAsset = {
  asset_id: string;
  version: string;
  sha256: string;
  file?: string;
  library_root?: string;
  protected?: boolean;
  recovery_code?: string;
  published_at?: string;
  entry?: LibraryAssetEntry;
};

export type StudioFieldDiff = {
  field: string;
  before: string;
  after: string;
};

export type StudioDiffChange = {
  id: string;
  focus?: string;
  statement?: string;
  before?: string;
  after?: string;
  fields?: string[];
  field_diffs?: StudioFieldDiff[];
};

export type StudioAffectedByChange = {
  id: string;
  focus?: string;
  reason?: string;
  relationship?: string;
};

export type StudioDiffSummary = {
  base_asset_id?: string;
  base_version?: string;
  target_version?: string;
  added: StudioDiffChange[];
  modified: StudioDiffChange[];
  withdrawn: StudioDiffChange[];
  unchanged_count: number;
  summary_lines: string[];
  affected_by_change?: StudioAffectedByChange[];
};

export type StudioHealthMetrics = {
  tier: 1 | 2 | 3;
  active_judgment_count: number;
  relationship_count: number;
  brake_coverage: {
    covered: number;
    total: number;
    pct: number;
    strong_unbraked_ids: string[];
    status: "good" | "warn" | "risk" | "empty" | string;
  };
  blind_selection_clarity: {
    clear: number;
    total: number;
    pct: number;
    flagged_ids: string[];
    status: "good" | "warn" | "risk" | "empty" | string;
  };
  isolated_nodes: {
    count: number;
    total: number;
    isolated_ids: string[];
    tier1_restraint_exempt: boolean;
    status: "good" | "warn" | "risk" | "exempt" | string;
  };
  budget_floor: {
    available: boolean;
    overview_ok: boolean;
    floor_bytes: number | null;
    required_bytes: number | null;
    budget_ceiling_bytes: number;
    safe_under_32k: boolean;
    status: "good" | "warn" | "risk" | "unavailable" | "pending_compile" | string;
  };
};

export type StudioSandboxQuestion = {
  id: string;
  kind: "routine" | "boundary_clash" | "out_of_scope" | string;
  label: string;
  prompt: string;
  target_judgment_id?: string | null;
  expected_abstain?: boolean;
};

export type StudioSandboxABResult = {
  ok: boolean;
  mode?: "live_llm" | "offline_deterministic" | string;
  selector_mode?: string;
  model?: string;
  prompt?: string;
  case_kind?: string;
  compiled_asset?: {
    asset_id: string;
    version: string;
    sha256: string;
    byte_size: number;
  };
  catalog_count?: number;
  step1_raw_output?: string;
  parsed_ids?: string[];
  step2_selected_ids?: string[];
  no_oracle_leak_ok?: boolean;
  abstained?: boolean;
  cli_request_id?: string | null;
  selected_judgments?: Array<{
    id: string;
    focus: string;
    statement: string;
    boundaries: string[];
    exceptions: string[];
    misuse: string[];
  }>;
  hit_brakes?: Array<{ judgment_id: string; kind: string; text: string }>;
  bare_response?: string;
  kdna_response?: string;
  health_metrics?: StudioHealthMetrics | null;
  code?: string;
  error?: string;
};

export type StudioEvidenceTarget = {
  quote?: string;
  sourceRef?: string;
  judgmentId?: string;
};

export type StudioDraftSummary = {
  draft_id: string;
  starting_path: CreationStartingPath;
  epistemic_mode: EpistemicMode;
  title: string;
  summary?: string;
  domain?: string;
  judgment_count: number;
  adopted_count: number;
  material_count: number;
  has_voice_messages?: boolean;
  voice_message_count?: number;
  source_asset?: StudioSourceAssetRef | null;
  published_asset?: StudioPublishedAsset | null;
  created_at?: string;
  updated_at: string;
};

export type StudioDraftSession = {
  draft_id: string;
  starting_path: CreationStartingPath;
  epistemic_mode: EpistemicMode;
  title: string;
  summary: string;
  domain: string;
  language?: string;
  keywords: string[];
  worldview: string[];
  value_order: string[];
  tier?: 1 | 2 | 3;
  highest_question?: string;
  asset_boundaries?: string;
  relationships?: StudioRelationship[];
  reading_sections?: StudioReadingSection[];
  stage?: "interview" | "stage_a" | "stage_b" | string;
  stage_a_blueprint?: StudioStageABlueprint | null;
  stage_b_triage?: StudioStageBTriage | null;
  vault_uid?: string | null;
  creator?: { id?: string; name?: string; kind?: string } | null;
  materials: StudioMaterialItem[];
  sources: StudioSourceRecord[];
  research_authorized: boolean;
  research_plan: StudioResearchPlan | null;
  source_asset: StudioSourceAssetRef | null;
  messages: StudioMessage[];
  pending_question_card: StudioQuestionCard | null;
  judgments: StudioJudgment[];
  probe_coverage?: StudioProbeCoverage | null;
  published_asset: StudioPublishedAsset | null;
  created_at?: string;
  updated_at: string;
};

export type StudioPreviewDiagnostic = {
  level?: "info" | "warning" | "error" | string;
  code?: string;
  message: string;
};

export type StudioPreviewResult = {
  ok: boolean;
  bytes_b64?: string;
  filename?: string;
  sha256?: string;
  byte_size?: number;
  asset_id?: string;
  version?: string;
  diagnostics?: StudioPreviewDiagnostic[];
  diff_summary?: StudioDiffSummary | null;
  health_metrics?: StudioHealthMetrics | null;
  code?: string;
  error?: string;
};

export type StudioPublishResult = {
  ok: boolean;
  asset_id?: string;
  version?: string;
  sha256?: string;
  file?: string;
  library_root?: string;
  vault_uid?: string;
  vault_dir?: string;
  entry?: LibraryAssetEntry;
  library_entry?: LibraryAssetEntry;
  diff?: unknown;
  diff_summary?: StudioDiffSummary | null;
  protected?: boolean;
  recovery_code?: string;
  session?: StudioDraftSession;
  code?: string;
  error?: string;
};

export type StudioTurnResult = {
  ok: boolean;
  session?: StudioDraftSession;
  assistant_message?: StudioMessage | null;
  pending_question_card?: StudioQuestionCard | null;
  tool_events?: StudioToolEvent[];
  proposed_judgments?: StudioJudgment[];
  source?: string;
  note?: string;
  code?: string;
  error?: string;
};
