import type { CatalogEntryView } from "./types";

export const SEARCH_MIN_COUNT: number;
export function project(
  issues: CatalogEntryView[],
  selectedIndex: number,
  input?: string,
): {
  searchable: boolean;
  query: string;
  filtering: boolean;
  matches: Array<{ issue: CatalogEntryView; index: number }>;
  selectedVisible: boolean;
  focusIndex: number | undefined;
  progress: string;
  progressDescription: string;
  deferOffscreenRendering: boolean;
};

declare const api: Readonly<{
  project: typeof project;
  SEARCH_MIN_COUNT: number;
}>;
export default api;
