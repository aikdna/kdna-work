import type {
  AssetFileMetadata,
  AssetView,
  ExpansionBodyView,
  JudgmentView,
  ReadEnvelope,
  SemanticTargetRef,
  WholeView,
} from "./types";

export function assetView(
  envelope: ReadEnvelope,
  file?: AssetFileMetadata,
  expiresAt?: number,
): AssetView;
export function judgmentView(envelope: ReadEnvelope, asset: AssetView): JudgmentView;
export function searchJudgmentViews(
  envelope: ReadEnvelope,
  asset: AssetView,
): Array<Record<string, unknown>>;
export function wholeView(envelope: ReadEnvelope): WholeView;
export function expansionView(
  envelope: ReadEnvelope,
  asset: AssetView,
  optionalTarget?: SemanticTargetRef | { target?: SemanticTargetRef } | null,
): ExpansionBodyView;
