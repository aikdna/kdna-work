// i18n core for KDNA Work (react-i18next). English and Simplified Chinese ship
// at full parity. Initial language auto-detects from the OS/browser locale
// (`zh*` -> "zh", all other locales -> "en") unless the user explicitly sets a
// preference (stored in localStorage under `kdna-work-language`, with read
// fallback to legacy `openwork-language`).

import i18n from "i18next";
import { initReactI18next } from "react-i18next";
import { zh } from "./locales/zh";
import { en } from "./locales/en";

export type Language = "zh" | "en";

function syncNativeTrayLanguage(lang: Language) {
  const invoke = (globalThis as { __TAURI__?: { core?: { invoke?: (cmd: string, args: Record<string, unknown>) => Promise<unknown> } } })
    .__TAURI__?.core?.invoke;
  if (typeof invoke === "function") {
    void Promise.resolve(invoke("set_tray_language", { lang })).catch(() => {});
  }
}

const KEY = "kdna-work-language";
const LEGACY_KEY = "openwork-language";
const PREF_EVENT = "kdna-work:language-pref";
const LEGACY_PREF_EVENT = "openwork:language-pref";

export function detectSystemLanguage(): Language {
  try {
    const primary =
      (typeof navigator !== "undefined" && Array.isArray(navigator.languages) && navigator.languages[0]) ||
      (typeof navigator !== "undefined" && navigator.language) ||
      "";
    return primary.trim().toLowerCase().startsWith("zh") ? "zh" : "en";
  } catch {
    return "en";
  }
}

export function getLanguage(): Language {
  try {
    const saved = localStorage.getItem(KEY) ?? localStorage.getItem(LEGACY_KEY);
    if (saved === "zh" || saved === "en") return saved;
  } catch {
    // Private mode / unavailable storage — fall through to OS/browser detection.
  }
  return detectSystemLanguage();
}

export function setLanguage(lang: Language) {
  try {
    localStorage.setItem(KEY, lang);
    // Keep legacy key synchronized for existing scripts/tests reading it.
    localStorage.setItem(LEGACY_KEY, lang);
  } catch {
    /* private mode etc. — still applies for this session */
  }
  void i18n.changeLanguage(lang);
  syncNativeTrayLanguage(lang);
  if (typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent(PREF_EVENT));
    window.dispatchEvent(new CustomEvent(LEGACY_PREF_EVENT));
  }
}

export const SUPPORTED_LANGUAGES: { code: Language; label: string }[] = [
  { code: "en", label: "English" },
  { code: "zh", label: "简体中文" },
];

const interpolate = (s: string, opts?: Record<string, unknown>): string =>
  s.replace(/\{\{(\w+)\}\}/g, (m, k) =>
    opts && k in opts ? String(opts[k]) : m,
  );

// Locale-aware literal for non-React modules (humanize, approval labels): resolves
// through the active dictionary when i18n is up, falls back to the English source
// (interpolated) in bare contexts (unit tests).
export const tr = (key: string, enText: string, opts?: Record<string, unknown>): string =>
  i18n.isInitialized
    ? String(i18n.t(key, { defaultValue: enText, ...(opts || {}) }))
    : interpolate(enText, opts);

export function initI18n() {
  const initialLang = getLanguage();
  if (!i18n.isInitialized) {
    void i18n.use(initReactI18next).init({
      resources: {
        en: { translation: en },
        zh: { translation: zh },
      },
      lng: initialLang,
      fallbackLng: "en",
      interpolation: { escapeValue: false }, // React already escapes
      returnEmptyString: false,
      react: { bindI18nStore: "added removed" },
    });
  }
  syncNativeTrayLanguage(initialLang);
  syncLocaleResources();
  return i18n;
}

export function syncLocaleResources(dictionaries: {zh: typeof zh; en: typeof en} = {zh, en}) {
  if (!i18n.isInitialized) return;
  i18n.addResourceBundle("zh", "translation", dictionaries.zh, true, true);
  i18n.addResourceBundle("en", "translation", dictionaries.en, true, true);
  // Also notify hooks mounted before this HMR boundary acquired store subscriptions.
  i18n.emit("languageChanged", i18n.language);
}

if (import.meta.hot) {
  import.meta.hot.accept(["./locales/zh", "./locales/en"], ([nextZh, nextEn]) => {
    syncLocaleResources({zh: nextZh?.zh || zh, en: nextEn?.en || en});
  });
}

export default i18n;
