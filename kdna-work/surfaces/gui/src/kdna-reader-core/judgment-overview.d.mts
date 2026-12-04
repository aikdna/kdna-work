import type { AssetView, JudgmentView, WholeView } from "./types";

export function sectionTitleForIssue(
  asset: AssetView,
  issuePos: number,
  options?: { judgment?: JudgmentView | null; whole?: WholeView | null },
): string;

export function renderJudgmentOverview(
  asset: AssetView,
  judgment: JudgmentView | null,
  options?: { whole?: WholeView | null; sectionTitle?: string },
): string;

export function syncDrawerToggleButton(root: ParentNode | null | undefined): boolean;
export function toggleAllJudgmentDrawers(root: ParentNode | null | undefined): boolean;
export function bindJudgmentDrawers(
  root: HTMLElement | null | undefined,
  options?: { signal?: AbortSignal },
): () => void;
