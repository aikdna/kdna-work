import type { ReaderLanguage } from "./types";

export function getLanguage(): ReaderLanguage;
export function setLanguage(next: string): ReaderLanguage;
export function onLanguageChange(listener: (language: ReaderLanguage) => void): () => void;
export const ZH_PLAIN: Readonly<Record<string, string>>;
export const EN: Readonly<Record<string, string>>;
export const dictionarySize: number;
export function t(zh: string, values?: Record<string, string | number>): string;
export function uiCount(
  count: number,
  kind?: "item" | "question" | "match" | "matchCount" | "source" | "citation" | "relation" | string,
): string;
export function questionListStatus(total: number, matched?: number, filtering?: boolean): string;
