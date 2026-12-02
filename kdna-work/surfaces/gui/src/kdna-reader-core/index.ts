// Public barrel for Work's embedded KDNA Reader pure-ESM core and dual ReadSource layer.
// Wave C2 UI components (KdnaEmbeddedReader/*) should import from this entry or ./types.

export type * from "./types";

// 1. Projection & session kernel
export { assetView, judgmentView, wholeView, expansionView } from "./current-view-model.mjs";
export {
  CONCEPT_TERM_DECLARATION_ID,
  semanticValue,
  conceptTermDeclaration,
  staticPolicyView,
  componentView,
} from "./read-view-model.mjs";
export {
  labels as rawLabels,
  pages as rawPages,
  label as rawLabel,
  stateLabel as rawStateLabel,
  methodLabel as rawMethodLabel,
} from "./labels.mjs";
export {
  mobileReadingState,
  readingState,
  routeFor,
  stateFromRoute,
  restoreReadingRoute,
  questionNavigation,
  questionDestination,
} from "./state-model.mjs";
export { createReadSession } from "./read-session.mjs";
export {
  READING_SECTIONS_EXTENSION_ID,
  READING_SECTIONS_DEFINITION,
  unwrapSemanticValue,
  issueDepth,
  resolveSectionHeaders,
  formatSectionRange,
  listSectionRanges,
} from "./section-headers.mjs";

// 2. Pure-JS RFC-0018 AEAD unlock & read hosts
export {
  EnvelopeError,
  bytesToBase64,
  validateEnvelope,
  deriveKek,
  unlockPayload,
  decodeEnvelopeCbor,
  createUnlockAdapter,
  inspectUnlock,
  locateProtectedEntry,
  readContainerMembers,
  isContainerBytes,
} from "./unlock-source.mjs";
export { PUBLIC_READ_TUPLE, PUBLIC_READ_POLICY, createPublicReadHost } from "./read-host.mjs";
export {
  PROTECTED_READ_TUPLE,
  PROTECTED_READ_TUPLE_06,
  createProtectedReadHost,
} from "./protected-read-host.mjs";
export { readOutcome, projectUnlockObservation, createPublicReadSource } from "./read-source.mjs";
export { startPublicReadWorker } from "./read-worker-client.mjs";
export { protectedBrowserSdk } from "./public-read-protected.mjs";

// 3. Dual ReadSource convergence layer
export {
  WORK_KEYCHAIN_MAX_BUDGET,
  WORK_KEYCHAIN_POLICY,
  BrowserWorkerReadSource,
  WorkKeychainSidecarReadSource,
  createBrowserWorkerReadSource,
  createWorkKeychainSidecarReadSource,
  extractSpecimenProfile,
  readSpecimenProfilesViaExpand,
  unlockExternalKdnaBytes,
  inspectExternalKdnaUnlock,
} from "./readerSources";
export type {
  BrowserWorkerReadSourceOptions,
  WorkKeychainSidecarReadSourceOptions,
} from "./readerSources";

// 4. Frontend reading renderer, 3D double-helix specimen view & i18n
export {
  E,
  externalUrl,
  sentence,
  roleText,
  tree,
  currentTree,
  scopeStatementView,
  para,
  declarationView,
  formationView,
  staticPolicyReadingView,
  branchReadingHelp,
  judgmentSummaryView,
  supplyStatusView,
  declaredResultView,
  judgmentMechanismView,
  contentUsesView,
  judgmentContextView,
  relationCardView,
  expansionReadView,
  expansionBody,
  statementView,
} from "./reading-language.js";
export { sourceView, mobileExamples, renderPage } from "./reading-pages.js";
export {
  VIEW_STYLE_PROFILES,
  buildSpecimenModel,
  renderSpecimenPage,
  rotateVector,
  projectPoint,
  buildTopologyScene,
  buildRibbonModel,
  renderTopologicalHelix,
  mountSpecimenView,
} from "./specimen-view.js";
export type { SpecimenModel } from "./specimen-view.d.ts";
export {
  VIEW_STYLE_STORAGE_KEY,
  LIGHT_VIEW_STYLES,
  DARK_VIEW_STYLES,
  DEFAULT_LIGHT_VIEW_STYLE,
  DEFAULT_DARK_VIEW_STYLE,
  VIEW_STYLE_CATALOG,
  normalizeLightViewStyle,
  normalizeDarkViewStyle,
  currentDocumentTheme,
  getViewStylePrefs,
  resolveViewStyle,
  applyViewStyleToDocument,
  setViewStylePrefs,
  onViewStyleChange,
} from "./view-styles.mjs";
export type {
  LightViewStyle,
  DarkViewStyle,
  ReaderViewStyle,
  ViewStyleOptionMeta,
  ViewStylePrefs,
  ViewStyleChangeEvent,
} from "./view-styles.d.mts";
export {
  sectionTitleForIssue,
  renderJudgmentOverview,
  syncDrawerToggleButton,
  toggleAllJudgmentDrawers,
  bindJudgmentDrawers,
} from "./judgment-overview.mjs";
export {
  MODE_TRANSITION_EASING,
  prefersReducedMotion,
  captureModeAnchorRect,
  animateModeTransitionFallback,
  runModeTransition,
} from "./mode-transition.mjs";
export type { ModeTransitionDirection } from "./mode-transition.d.mts";
export {
  ASCII_METHOD_ROLES,
  baseRoleLabel,
  label,
  stateLabel,
  methodLabel,
  roleLabel,
  pages,
  pageLabel,
} from "./labels-i18n.mjs";
export {
  getLanguage,
  setLanguage,
  onLanguageChange,
  ZH_PLAIN,
  EN,
  dictionarySize,
  t,
  uiCount,
  questionListStatus,
} from "./i18n.mjs";
export {
  isProtectionRefusal,
  registerUnlock,
  unlockAvailable,
  unlockMessage,
  protectedReadMessage,
  inspectAsset,
  isProtectedContainer,
  unlockAsset,
} from "./protection.mjs";
export {
  SEARCH_MIN_COUNT,
  project as projectProblemNavigation,
} from "./problem-navigation.js";
export { createResponsiveContainers } from "./responsive-containers.js";
export type { ResponsiveContainersController } from "./responsive-containers.d.ts";
