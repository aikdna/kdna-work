import type {
  AssetView,
  CatalogEntryView,
  JudgmentView,
  SectionHeader,
  SectionRange,
  WholeView,
} from "./types";

export const READING_SECTIONS_EXTENSION_ID: "extension:reading-sections";
export const READING_SECTIONS_DEFINITION: "kdna.reading-sections/1";

export function unwrapSemanticValue(value: unknown): unknown;
export function issueDepth(
  issue: CatalogEntryView | null | undefined,
  catalogOrMap: CatalogEntryView[] | Map<string, CatalogEntryView>,
): number;
export function resolveSectionHeaders(
  asset: Pick<AssetView, "catalog"> & Record<string, unknown>,
  options?: { judgment?: JudgmentView | null; whole?: WholeView | null },
): Map<number, SectionHeader> | null;
export function formatSectionRange(startIndex: number, endIndex: number): string;
export function listSectionRanges(
  asset: Pick<AssetView, "catalog"> & Record<string, unknown>,
  options?: { judgment?: JudgmentView | null; whole?: WholeView | null },
): SectionRange[];
