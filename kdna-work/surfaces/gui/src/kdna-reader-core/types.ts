// Canonical TypeScript definitions for the Work embedded KDNA Reader core.
// Covers the synced pure-ESM projection kernel, RFC-0018 AEAD password unlock,
// section headers, 3D specimen topology renderer, and the dual ReadSource layer.

export type ReaderLanguage = "zh" | "en";

export type ReaderPageId = "overview" | "view" | "kernel" | "boundary" | "experience" | "file";

export type ReadStatus = "available" | "failed" | "denied" | "unavailable" | "cancelled" | "locked";

export interface ReaderError {
  code: string;
  message?: string;
  channel?: string;
  stage?: string;
  field?: string | null;
  bytes?: Uint8Array | null;
  slots?: UnlockSlotInfo[];
}

export type ReadOutcome<T = unknown> =
  | { status: "available"; data: T }
  | { status: "locked"; error: ReaderError; bytes?: Uint8Array | null; slots?: UnlockSlotInfo[] }
  | { status: "cancelled"; data?: null; error?: ReaderError }
  | { status: "denied" | "failed" | "unavailable"; data?: null; error?: ReaderError };

export interface TermView {
  term: string | null;
  label: string;
}

export interface ValueTextNode {
  kind: "text" | "state";
  text: string;
  source?: string;
}

export interface ValueListNode {
  kind: "list";
  items: ValueTreeNode[];
  empty: string;
  source?: string;
}

export interface ValueRecordRow {
  label: string;
  value: ValueTreeNode;
}

export interface ValueRecordNode {
  kind: "record";
  rows: ValueRecordRow[];
  source?: string;
}

export interface ComponentBodyTreeNode {
  kind: "component-body";
  componentId?: string;
  roles?: string[];
  body: unknown;
}

export type ValueTreeNode =
  | ValueTextNode
  | ValueListNode
  | ValueRecordNode
  | ComponentBodyTreeNode;

export interface SemanticTargetRef {
  kind: string;
  id: string;
  asset?: {
    asset_id: string;
    asset_version: string;
    judgment_version: string;
  };
}

export interface ExpansionHandle {
  handle_id: string;
  target: SemanticTargetRef;
  anchor?: {
    kind: string;
    selection?: {
      asset_id: string;
      asset_version: string;
      judgment_ids: string[];
    };
  };
  origin?: unknown;
  [key: string]: unknown;
}

export interface ReadEnvelopeNode {
  id: string;
  role: string;
  target?: SemanticTargetRef;
  owner?: SemanticTargetRef;
  owner_judgment_id?: string;
  activation?: { kind: string; exception_ref?: SemanticTargetRef };
  method_interpretation?: Record<string, unknown>;
  value: Record<string, unknown>;
}

export interface ReadEnvelope {
  status: string;
  mode: "catalog" | "whole_asset" | "exact_selection" | "expand" | string;
  contract?: unknown;
  tuple?: Record<string, string>;
  snapshot_id?: string;
  request_id?: string;
  asset?: {
    asset_id: string;
    asset_version: string;
    judgment_version?: string;
  };
  digests?: Record<string, { observed?: string; declared?: string }>;
  states?: Record<string, string>;
  assessment?: unknown;
  verification?: unknown;
  receipt?: { receipt_id?: string; [key: string]: unknown };
  budget?: Record<string, unknown>;
  diagnostics?: Array<{ code: string; [key: string]: unknown }>;
  omissions?: Array<Record<string, unknown>>;
  content?: {
    catalog?: Array<{
      judgment_id: string;
      focus: string;
      parent_ref?: string | null;
      [key: string]: unknown;
    }>;
    selected?: {
      asset_id?: string;
      asset_version?: string;
      judgment_ids?: string[];
      judgment_id?: string;
    };
    declarations?: ReadEnvelopeNode[];
    closure?: ReadEnvelopeNode[];
    expansion_handles?: ExpansionHandle[];
    asset_index?: Array<{
      target: SemanticTargetRef;
      owner?: SemanticTargetRef;
      display_name?: string;
      body_delivery?: string;
      handle_id?: string;
      kind?: string;
    }>;
    asset_capability?: unknown;
    relationships?: Array<Record<string, unknown>>;
    provenance?: unknown;
    missing?: unknown[];
  };
  [key: string]: unknown;
}

export interface CatalogEntryView {
  id: string;
  question: string;
  states?: Record<string, string>;
  parentRef?: string | null;
  section?: string;
  group?: string;
  sectionTitle?: string;
}

export interface DeclarationView<TItem = Record<string, unknown>> {
  state: string;
  label: string;
  items: TItem[];
  statements: string[];
  content: ValueTreeNode;
  representation?: string;
  deferredCount?: number;
  bodyState?: string;
}

export interface ConditionView {
  id: string;
  kind: string;
  statement: string;
  level: string;
  details: ValueTreeNode;
  reading: ValueTreeNode;
  data: Record<string, unknown>;
}

export interface BoundaryItemView {
  id?: string;
  statement?: string;
  effect?: string;
  scope?: unknown;
  target?: SemanticTargetRef;
  owner?: SemanticTargetRef;
  appliesTo?: unknown;
  activation?: unknown;
  declaredBy?: { id?: string; name?: string };
  exceptionRefs?: string[];
  authorizedExceptions?: ExceptionItemView[];
  content?: ValueTreeNode;
  data?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface ExceptionItemView {
  id?: string;
  statement?: string;
  boundary_ref?: string;
  applies_to?: { kind?: string; judgment_refs?: string[] };
  when?: SemanticTargetRef | string;
  effect?:
    | string
    | {
        kind?: "waive" | "replace_limit" | string;
        replacement?: BoundaryItemView;
      };
  scope?: unknown;
  targetBoundary: BoundaryItemView | null;
  condition: ConditionView | null;
  replacement: BoundaryItemView | null;
  evaluation: "not-evaluated";
  unlinked?: boolean;
  unlinkedReasons?: string[];
  content: ValueTreeNode;
  data: Record<string, unknown>;
  [key: string]: unknown;
}

export interface JudgmentExceptionsDeclaration extends DeclarationView<ExceptionItemView> {
  unlinked: boolean;
  unlinkedItems: Array<string | null>;
}

export interface AssetFileMetadata {
  name?: string;
  bytes?: number;
  sha256?: string;
  [key: string]: unknown;
}

export interface AssetView {
  publicRead: boolean;
  currentRead?: boolean;
  line?: string;
  scope: "asset";
  id: string;
  version: string;
  title: string;
  titleOrigin: string;
  summary: string;
  catalog: CatalogEntryView[];
  file: AssetFileMetadata;
  actors: Array<Record<string, unknown>>;
  creator: {
    state: string;
    label: string;
    actorIds?: string[];
    claims?: Array<Record<string, unknown>>;
  };
  declarations: {
    scope: DeclarationView;
    highestQuestion: DeclarationView;
    worldview: DeclarationView;
    valueOrder: DeclarationView;
    role: DeclarationView;
    boundaries: DeclarationView<BoundaryItemView>;
    exceptions: DeclarationView<ExceptionItemView>;
    misuse: DeclarationView;
    cohesion: DeclarationView;
    rightsHolders: DeclarationView;
    representationClaims: DeclarationView;
  };
  metadata?: Record<string, unknown>;
  contentRisk?: { state: string; value: string | null; label: string };
  license: ValueTreeNode | null;
  history?: ValueTreeNode;
  lineage?: ValueTreeNode;
  assessment?: ValueTreeNode;
  verification?: ValueTreeNode;
  states?: Record<string, string>;
  readStates?: ValueTreeNode;
  coordinates: Record<string, unknown>;
  provenance: { state?: string; claims: string[] };
  readPermission: { state?: string; expiresAt: string | null };
  actionPermission: { state?: string };
  runtime: { state: string; label: string };
  budget?: Record<string, unknown>;
  missing?: unknown[];
  publicDetails: ValueTreeNode;
  protected?: boolean;
  protectionProfile?: string;
  protectionSource?: "browser-worker" | "work-keychain-sidecar";
  data: {
    nodes: ReadEnvelopeNode[];
    assetDeclaration?: Record<string, unknown>;
    assetIndex?: Array<Record<string, unknown>>;
    asset?: Record<string, unknown>;
    [key: string]: unknown;
  };
  [key: string]: unknown;
}

export interface JudgmentView {
  publicRead: boolean;
  currentRead?: boolean;
  line?: string;
  id: string;
  question: string;
  focus?: string;
  parentRef?: string | null;
  statement: string;
  statementSource: string;
  coreExpression?: ValueTreeNode;
  qualificationRefs?: SemanticTargetRef[];
  form: TermView;
  declaredForm?: { state: string } & TermView;
  answer: TermView;
  method: TermView & {
    state: string;
    declarationPresence: Record<string, unknown> | null;
    componentCount: number;
    bindingCount: number;
    interpretation?: string;
  };
  components: Array<Record<string, unknown>>;
  bindings: Array<Record<string, unknown>>;
  conditions: ConditionView[];
  formation: {
    kind?: string;
    statement?: string;
    conditions: ConditionView[];
    details?: ValueTreeNode;
    policy?: unknown;
  } | null;
  result: ValueTreeNode | null;
  resultRepeatsStatement?: boolean;
  resultContract: ValueTreeNode;
  nature: DeclarationView;
  additional: Array<{ label: string; content: ValueTreeNode }>;
  subject: {
    declaration: DeclarationView;
    actors: Array<Record<string, unknown>>;
    overridden: boolean;
  };
  scope: {
    asset?: DeclarationView;
    refinement: DeclarationView;
    refinementIsAssetScope: boolean;
  };
  boundaries: DeclarationView<BoundaryItemView>;
  exceptions: JudgmentExceptionsDeclaration;
  misuse: DeclarationView;
  reasons: Array<{ id?: string; label: string; statement: string; content: ValueTreeNode; data?: unknown }>;
  sharedDeclarations?: Array<Record<string, unknown>>;
  materials: Array<Record<string, unknown>>;
  materialsUnattributed?: Array<Record<string, unknown>>;
  sources: Array<Record<string, unknown>>;
  sourcesUnattributed?: Array<Record<string, unknown>>;
  sourceUses: Array<Record<string, unknown>>;
  sourceUsesUnattributed?: Array<Record<string, unknown>>;
  relations: Array<Record<string, unknown>>;
  relationsUnattributed?: Array<Record<string, unknown>>;
  dependencies?: Array<Record<string, unknown>>;
  examples?: Array<Record<string, unknown>>;
  expansions?: Array<Record<string, unknown>>;
  states: Record<string, string>;
  criticalUnknown?: ValueTreeNode;
  missing?: unknown[];
  omissions: Array<Record<string, unknown>>;
  runtime?: { state: string; label: string };
  budget?: Record<string, unknown>;
  coordinates: Record<string, unknown>;
  selectedJudgmentIds?: string[];
  relatedJudgments?: JudgmentView[];
  data?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface WholeView {
  publicRead: boolean;
  currentRead?: boolean;
  line?: string;
  judgments: JudgmentView[];
  sources: Array<Record<string, unknown>>;
  sourceUses: Array<Record<string, unknown>>;
  materials: Array<Record<string, unknown>>;
  examples: Array<Record<string, unknown>> | Record<string, unknown>;
  dependencies?: Array<Record<string, unknown>>;
  assetSources: Array<Record<string, unknown>>;
  assetSourceUses: Array<Record<string, unknown>>;
  assetMaterials: Array<Record<string, unknown>>;
  definitions: Array<Record<string, unknown>>;
  materialEntries?: Array<Record<string, unknown>>;
  sharedDeclarations?: Array<Record<string, unknown>>;
  sourceUseEntries?: Array<Record<string, unknown>>;
  revisions?: Array<Record<string, unknown>>;
  resources?: Array<Record<string, unknown>>;
  foundationRefs?: SemanticTargetRef[];
  foundationEntries?: Array<Record<string, unknown>>;
  restrictions?: Record<string, unknown>;
  relations: Array<Record<string, unknown>>;
  assetRelations: Array<Record<string, unknown>>;
  indexSummary?: Record<string, number>;
  expansions?: Array<Record<string, unknown>>;
  states?: Record<string, string>;
  missing?: unknown[];
  data?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface ExpansionBodyView {
  kind: string;
  target?: SemanticTargetRef;
  content: ValueTreeNode;
  entries?: ValueTreeNode[];
  assetEntry?: Record<string, unknown> | null;
  examples?: Array<Record<string, unknown>>;
  dependencies?: Array<Record<string, unknown>>;
  states?: Record<string, string>;
  coordinates?: Record<string, unknown>;
  data?: Record<string, unknown>;
}

export interface ExpansionResultData {
  body: ExpansionBodyView;
  expansionContext: {
    handleId: string;
    anchor?: unknown;
    target?: SemanticTargetRef;
    snapshotId?: string;
  };
}

export interface SpecimenProfile {
  id: string;
  parentRef?: string | null;
  statement?: string;
  form: { term: string };
  answer: { term: string };
  method: { term: string; componentCount: number };
  boundaries: { state?: string };
  misuse: { state?: string };
  exceptions: { state?: string };
  specimenCounts: {
    boundaries: number;
    misuses: number;
    reasons: number;
  };
}

export interface SpecimenProfileRequest {
  judgmentId: string;
  expansionId: string;
}

export interface SectionHeader {
  num: number;
  title: string;
  range: string;
}

export interface SectionRange extends SectionHeader {
  startIndex: number;
  endIndex: number;
  judgmentIds: string[];
}

export interface UnlockSlotInfo {
  slotIndex: number;
  slot: string;
  kdf_profile: string;
  saltHash?: string | null;
}

export interface UnlockAadContext {
  asset_uid: string;
  asset_id: string;
  asset_version: string;
  entry_path: string;
  access_mode: string;
  entitlement_profile: string;
}

export interface UnlockInspection {
  slots: UnlockSlotInfo[];
  context: UnlockAadContext | null;
}

export interface UnlockObservation {
  kind: "consumer_unlock_observation";
  profile?: string;
  profile_version?: string;
  selection: UnlockSlotInfo;
  checked_at_ms: number;
  proof: "observation_not_authority";
}

export interface UnlockedReadMaterial {
  containerBytes: Uint8Array;
  plaintextEntryBytes: Uint8Array;
  observation: UnlockObservation;
}

export interface ReadingState {
  page: ReaderPageId;
  assetId: string | null;
  judgmentId: string | null;
  scrollY: number;
  expanded: string[];
  issueQuery: string;
  mobile?: {
    screen: string;
    issuePage: number;
    issueScroll: number;
    assetsScroll: number;
    examplesScroll: number;
    entryScroll: number;
    exampleId: string | null;
  };
}

export interface OpenReadResult {
  sessionId: string;
  asset: AssetView;
}

export interface ExportOriginalResult {
  name: string;
  bytes: Uint8Array;
  sha256?: string;
}

export interface ReadOperationOptions {
  signal?: AbortSignal;
  permission?: string;
  budgetBytes?: number;
}

export interface ReaderSource<TOpenInput = unknown> {
  readonly kind: string;
  readonly policy: Readonly<Record<string, number>>;
  readonly offMainThread?: boolean;
  open(target: TOpenInput, options?: ReadOperationOptions): Promise<ReadOutcome<OpenReadResult>>;
  openUnlocked?(
    target: TOpenInput,
    material: UnlockedReadMaterial,
    options?: ReadOperationOptions,
  ): Promise<ReadOutcome<OpenReadResult>>;
  catalog(
    sessionId: string,
    options?: ReadOperationOptions,
  ): Promise<ReadOutcome<Array<{ id: string; question: string }>>>;
  select(
    sessionId: string,
    judgmentId: string,
    options?: ReadOperationOptions,
  ): Promise<ReadOutcome<JudgmentView>>;
  readAsset(sessionId: string, options?: ReadOperationOptions): Promise<ReadOutcome<WholeView>>;
  readSpecimenProfiles?(
    sessionId: string,
    requests: SpecimenProfileRequest[],
    options?: ReadOperationOptions,
  ): Promise<ReadOutcome<SpecimenProfile[]>>;
  expand(
    sessionId: string,
    expansionId: string,
    options?: ReadOperationOptions,
  ): Promise<ReadOutcome<ExpansionResultData>>;
  exportOriginal(
    sessionId: string,
    options?: ReadOperationOptions,
  ): Promise<ReadOutcome<ExportOriginalResult>>;
  close(sessionId: string): Promise<ReadOutcome<null | void>>;
  dispose(): Promise<void>;
}

export interface ReadSession<TOpenInput = unknown> {
  open(file: TOpenInput, context?: ReadOperationOptions): Promise<ReadOutcome<OpenReadResult>>;
  openUnlocked(
    file: TOpenInput,
    material: UnlockedReadMaterial,
    context?: ReadOperationOptions,
  ): Promise<ReadOutcome<OpenReadResult>>;
  select(judgmentId: string): Promise<ReadOutcome<JudgmentView>>;
  readJudgment(
    judgmentId: string,
    options?: { signal?: AbortSignal },
  ): Promise<ReadOutcome<JudgmentView>>;
  readExpansion(
    expansionId: string,
    options?: { signal?: AbortSignal },
  ): Promise<ReadOutcome<ExpansionResultData>>;
  readAsset(options?: { signal?: AbortSignal }): Promise<ReadOutcome<WholeView>>;
  readAssetContext(
    page: ReaderPageId,
    options?: { signal?: AbortSignal },
  ): Promise<ReadOutcome<WholeView>>;
  readAssetDetails(
    page: ReaderPageId,
    options?: { signal?: AbortSignal },
  ): Promise<ReadOutcome<WholeView>>;
  readSpecimenProfiles(
    ids: string[],
    options?: { signal?: AbortSignal },
  ): Promise<ReadOutcome<SpecimenProfile[]>>;
  expand(
    expansionId: string,
    options?: { signal?: AbortSignal },
  ): Promise<ReadOutcome<ExpansionResultData>>;
  close(): Promise<ReadOutcome<null | void>>;
  catalog(): Promise<ReadOutcome<Array<{ id: string; question: string }>>>;
  exportOriginal(): Promise<ReadOutcome<ExportOriginalResult>>;
  cachedJudgments(): Map<string, JudgmentView>;
  snapshot(): {
    opened: OpenReadResult | null;
    current: JudgmentView | null;
    whole: WholeView | null;
    state: ReadingState;
  };
  setReadingState(next: Partial<ReadingState>): ReadingState;
}

export type BrowserWorkerOpenTarget =
  | {
      kind?: "bytes";
      name: string;
      bytes: Uint8Array;
    }
  | {
      kind: "selection";
      selectionId: string;
      name?: string;
    }
  | {
      kind: "library-public";
      assetId: string;
      version: string;
      name?: string;
    }
  | {
      kind: "url";
      url: string;
      name: string;
    };

export interface WorkKeychainOpenTarget {
  kind?: "library-protected";
  assetId: string;
  version?: string;
  name?: string;
  recoveryCode?: string;
  password?: string;
  slotIndex?: number;
}

export interface SpecimenController {
  readonly overviewPending: boolean;
  finishOverview(next: {
    asset?: AssetView;
    snap?: unknown;
    whole?: WholeView;
    cachedJudgments?: Map<string, JudgmentView>;
  }): void;
  hydrationQueue(): string[];
  updateSnapshot(
    next: {
      asset?: AssetView;
      snap?: unknown;
      whole?: WholeView;
      cachedJudgments?: Map<string, JudgmentView>;
    },
    options?: { paint?: boolean },
  ): void;
  updateTheme(): void;
  setFullscreen?(next: boolean, options?: { restoreFocus?: boolean }): void;
  dispose(): void;
}
