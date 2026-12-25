import type { CatalogEntryView, ReadingState } from "./types";

export function mobileReadingState(
  input?: Record<string, unknown> | null,
): ReadingState["mobile"] | undefined;
export function readingState(input?: Partial<ReadingState> & Record<string, unknown>): ReadingState;
export function routeFor(state: Partial<ReadingState>): string;
export function stateFromRoute(hash: string): ReadingState;
export function restoreReadingRoute(
  hash: string,
  previous?: Partial<ReadingState>,
  entry?: Partial<ReadingState>,
): ReadingState;
export function questionNavigation(
  catalog: CatalogEntryView[],
  selectedId: string | null,
  input?: string,
  options?: {
    brakesOnly?: boolean;
    brakeIds?: Set<string> | null;
    searchableTextById?: Map<string, string> | null;
  },
): {
  searchable: boolean;
  query: string;
  filtering: boolean;
  brakesOnly: boolean;
  rows: Array<{ issue: CatalogEntryView; index: number }>;
  selectedIndex: number;
  focusId: string | undefined;
  progress: string;
  description: string;
};
export function questionDestination(
  rows: Array<{ issue: CatalogEntryView; index: number }>,
  currentId: string | null,
  key: string,
): { issue: CatalogEntryView; index: number } | null;
