import type { AssetView, DeclarationView, JudgmentView, ValueTreeNode } from "./types";

export function E(value?: unknown): string;
export function externalUrl(value: string): string | null;
export function sentence(value?: unknown): string;
export function formatCreatorLabel(
  asset: AssetView | null | undefined,
  options?: { language?: string; t?: (key: string) => string },
): string;
export function judgmentBrakeRibbonView(j: JudgmentView, asset: AssetView): string;
export function roleText(value: unknown): string;
export function tree(
  node: ValueTreeNode | null | undefined,
  options?: { authored?: boolean; authoredRow?: boolean; roleRow?: boolean },
): string;
export function currentTree(
  node: ValueTreeNode | null | undefined,
  options?: { authored?: boolean; authoredRow?: boolean; roleRow?: boolean },
): string;
export function scopeStatementView(content: ValueTreeNode | null | undefined): ValueTreeNode | null | undefined;
export function para(value?: string | null): string;
export function declarationView(
  d: DeclarationView,
  options?: { effectLevel?: number },
): string;
export function formationView(
  formation: NonNullable<JudgmentView["formation"]>,
  options?: { statementShown?: boolean; technicalDetails?: boolean },
): string;
export function staticPolicyReadingView(policy: Record<string, unknown>): string;
export function branchReadingHelp(runtime: { label: string }): string;
export function judgmentSummaryView(j: JudgmentView): string;
export function supplyStatusView(
  j: JudgmentView,
  stateLabel: (value?: string | null) => string,
  options?: { headingLevel?: number },
): string;
export function declaredResultView(j: JudgmentView): string;
export function judgmentMechanismView(j: JudgmentView): string;
export function contentUsesView(j: JudgmentView, asset: AssetView): string;
export function judgmentContextView(
  j: JudgmentView,
  asset: AssetView,
  options?: { resultShown?: boolean },
): string;
export function relationCardView(row: Record<string, unknown>, asset: AssetView): string;
export function expansionReadView(
  body: Record<string, unknown>,
  label: string,
  options?: { roles?: string[]; componentId?: string; titleShown?: string },
): string;
export function expansionBody(
  body: Record<string, unknown> | null | undefined,
  options?: { roles?: string[]; componentId?: string; titleShown?: string },
): string;
export function statementView(
  value: string,
  source: string,
  escape: (text?: unknown) => string,
): string;
