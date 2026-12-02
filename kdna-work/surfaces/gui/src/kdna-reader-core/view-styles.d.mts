export type LightViewStyle = "silk-glass" | "optical-crystal" | "silk-ink" | "warm-paper";
export type DarkViewStyle = "cyan-amber" | "violet-rose" | "spectral-fiber" | "aurora-laser";
export type ReaderViewStyle = LightViewStyle | DarkViewStyle;

export interface ViewStyleOptionMeta {
  readonly id: ReaderViewStyle;
  readonly theme: "light" | "dark";
  readonly code: "L1" | "L2" | "L3" | "L4" | "D1" | "D2" | "D3" | "D4";
  readonly nameKey: string;
  readonly descKey: string;
  readonly swatches: readonly [string, string, string];
}

export interface ViewStylePrefs {
  lightViewStyle: LightViewStyle;
  darkViewStyle: DarkViewStyle;
}

export interface ViewStyleChangeEvent extends ViewStylePrefs {
  activeStyle: ReaderViewStyle;
  persisted: boolean;
}

export const VIEW_STYLE_STORAGE_KEY: string;
export const LIGHT_VIEW_STYLES: readonly LightViewStyle[];
export const DARK_VIEW_STYLES: readonly DarkViewStyle[];
export const DEFAULT_LIGHT_VIEW_STYLE: LightViewStyle;
export const DEFAULT_DARK_VIEW_STYLE: DarkViewStyle;
export const VIEW_STYLE_CATALOG: readonly ViewStyleOptionMeta[];

export function normalizeLightViewStyle(value: unknown): LightViewStyle;
export function normalizeDarkViewStyle(value: unknown): DarkViewStyle;
export function currentDocumentTheme(): "light" | "dark";
export function getViewStylePrefs(): ViewStylePrefs;
export function resolveViewStyle(theme?: string, prefs?: Partial<ViewStylePrefs>): ReaderViewStyle;
export function applyViewStyleToDocument(theme?: string, prefs?: Partial<ViewStylePrefs>): ReaderViewStyle;
export function setViewStylePrefs(
  patch: Partial<ViewStylePrefs>,
  options?: { theme?: string },
): ViewStyleChangeEvent;
export function onViewStyleChange(listener: (event: ViewStyleChangeEvent) => void): () => void;
