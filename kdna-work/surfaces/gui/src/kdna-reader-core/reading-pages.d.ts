import type { AssetView, ReaderPageId, WholeView } from "./types";

export function sourceView(s: Record<string, unknown>, level?: number): string;
export function mobileExamples(
  asset: AssetView,
  whole: WholeView | null | undefined,
  selectedId?: string | null,
): string;
export function renderPage(
  page: Exclude<ReaderPageId, "overview" | "view"> | string,
  asset: AssetView,
  whole: WholeView | null | undefined,
): string;
