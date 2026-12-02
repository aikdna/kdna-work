import type {
  AssetFileMetadata,
  AssetView,
  JudgmentView,
  ReadEnvelope,
  ValueTreeNode,
  WholeView,
} from "./types";

export const CONCEPT_TERM_DECLARATION_ID: "kdna.concept-term-declaration/1";
export function semanticValue(value: unknown): ValueTreeNode;
export function conceptTermDeclaration(extensions?: unknown[]): {
  state: "absent" | "unusable" | "declared";
  id: string;
  occurrences: number;
  reason: string | null;
  termLine?: number;
  separator?: string;
};
export function assetView(
  envelope: ReadEnvelope,
  file?: AssetFileMetadata,
  expiresAt?: number,
): AssetView;
export function staticPolicyView(interpretation: unknown): Record<string, unknown> | null;
export function componentView(
  component: Record<string, unknown>,
  method: Record<string, unknown>,
  interpretation: Record<string, unknown>,
): Record<string, unknown>;
export function judgmentView(envelope: ReadEnvelope, asset: AssetView): JudgmentView;
export function wholeView(envelope: ReadEnvelope, judgments: JudgmentView[]): WholeView;
export function expansionView(
  envelope: ReadEnvelope,
  asset: AssetView,
): { kind: string; content: ValueTreeNode };
