// Pure Atlas view-style registry, normalizers, document attribute bridge, and
// canonical storage helpers extracted from KDNA Reader 0.3.7 (Apache-2.0).
// Decoupled from standalone Reader storage so Work shares identical L1-L4 Light
// and D1-D4 Dark styles across Settings, quick-switcher, and 3D WebGL Atlas.

export const VIEW_STYLE_STORAGE_KEY = 'kdnawork:reader-view-style';

export const LIGHT_VIEW_STYLES = Object.freeze([
  'silk-glass',
  'optical-crystal',
  'silk-ink',
  'warm-paper',
]);

export const DARK_VIEW_STYLES = Object.freeze([
  'cyan-amber',
  'violet-rose',
  'spectral-fiber',
  'aurora-laser',
]);

export const DEFAULT_LIGHT_VIEW_STYLE = 'silk-glass';
export const DEFAULT_DARK_VIEW_STYLE = 'cyan-amber';

export const VIEW_STYLE_CATALOG = Object.freeze([
  Object.freeze({
    id: 'silk-glass',
    theme: 'light',
    code: 'L1',
    nameKey: '丝绸琉璃',
    descKey: '纯白微格，钴蓝与柿橙丝绸琉璃',
    swatches: Object.freeze(['#ffffff', '#002fa7', '#ea580c']),
  }),
  Object.freeze({
    id: 'optical-crystal',
    theme: 'light',
    code: 'L2',
    nameKey: '光学水晶',
    descKey: '日光折射，方位环内蓝橙焦散',
    swatches: Object.freeze(['#ffffff', '#2563eb', '#f97316']),
  }),
  Object.freeze({
    id: 'silk-ink',
    theme: 'light',
    code: 'L3',
    nameKey: '极细游丝',
    descKey: '瑞士墨刻细轨，零摩尔纹游丝',
    swatches: Object.freeze(['#11141a', '#002fa7', '#ea580c']),
  }),
  Object.freeze({
    id: 'warm-paper',
    theme: 'light',
    code: 'L4',
    nameKey: '暖白纸面',
    descKey: '暖白纸面，玉瓷玻璃与蓝橙折边',
    swatches: Object.freeze(['#f6f3ec', '#002fa7', '#ea580c']),
  }),
  Object.freeze({
    id: 'cyan-amber',
    theme: 'dark',
    code: 'D1',
    nameKey: '蓝橙星环',
    descKey: '极夜双色背光，冰青与日琥珀星环',
    swatches: Object.freeze(['#04060b', '#14c8ff', '#ff741f']),
  }),
  Object.freeze({
    id: 'violet-rose',
    theme: 'dark',
    code: 'D2',
    nameKey: '紫电暗镜',
    descKey: '暗镜颗粒透光，靛紫与玫红紫晶',
    swatches: Object.freeze(['#06050d', '#5c3bff', '#f25587']),
  }),
  Object.freeze({
    id: 'spectral-fiber',
    theme: 'dark',
    code: 'D3',
    nameKey: '深空极光',
    descKey: '微纹深空玻璃，蓝紫珊瑚三段极光',
    swatches: Object.freeze(['#08aeea', '#7b3fe4', '#e84d4e']),
  }),
  Object.freeze({
    id: 'aurora-laser',
    theme: 'dark',
    code: 'D4',
    nameKey: '极光激光',
    descKey: '午夜激光流丝，银青辉光与琥珀焦点',
    swatches: Object.freeze(['#050910', '#8beaf8', '#ffb866']),
  }),
]);

const isRecord = (value) => !!value && typeof value === 'object' && !Array.isArray(value);

export function normalizeLightViewStyle(value) {
  return LIGHT_VIEW_STYLES.includes(value) ? value : DEFAULT_LIGHT_VIEW_STYLE;
}

export function normalizeDarkViewStyle(value) {
  return DARK_VIEW_STYLES.includes(value) ? value : DEFAULT_DARK_VIEW_STYLE;
}

export function currentDocumentTheme() {
  if (typeof document === 'undefined') return 'light';
  return document.documentElement?.dataset?.theme === 'dark' ? 'dark' : 'light';
}

function readStoredPrefs() {
  try {
    const raw = globalThis.localStorage?.getItem(VIEW_STYLE_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    return isRecord(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

let sessionPrefs = null;
const listeners = new Set();
let storageSubscribed = false;

export function getViewStylePrefs() {
  const stored = readStoredPrefs();
  if (stored) {
    const normalized = {
      lightViewStyle: normalizeLightViewStyle(stored.lightViewStyle),
      darkViewStyle: normalizeDarkViewStyle(stored.darkViewStyle),
    };
    sessionPrefs = normalized;
    return { ...normalized };
  }
  if (sessionPrefs) return { ...sessionPrefs };
  return {
    lightViewStyle: DEFAULT_LIGHT_VIEW_STYLE,
    darkViewStyle: DEFAULT_DARK_VIEW_STYLE,
  };
}

export function resolveViewStyle(theme = currentDocumentTheme(), prefs = getViewStylePrefs()) {
  const src = isRecord(prefs) ? prefs : {};
  return theme === 'dark'
    ? normalizeDarkViewStyle(src.darkViewStyle)
    : normalizeLightViewStyle(src.lightViewStyle);
}

export function applyViewStyleToDocument(theme = currentDocumentTheme(), prefs = getViewStylePrefs()) {
  const activeStyle = resolveViewStyle(theme, prefs);
  if (typeof document !== 'undefined' && document.documentElement?.dataset) {
    if (document.documentElement.dataset.viewStyle !== activeStyle) {
      document.documentElement.dataset.viewStyle = activeStyle;
    }
  }
  return activeStyle;
}

function notify(next) {
  for (const listener of listeners) {
    try {
      listener(next);
    } catch {
      // Keep independent subscribers isolated.
    }
  }
}

function ensureStorageListener() {
  if (storageSubscribed || typeof window === 'undefined' || typeof window.addEventListener !== 'function') {
    return;
  }
  storageSubscribed = true;
  window.addEventListener('storage', (event) => {
    if (event.key !== VIEW_STYLE_STORAGE_KEY) return;
    const prefs = getViewStylePrefs();
    const activeStyle = applyViewStyleToDocument(currentDocumentTheme(), prefs);
    notify({ ...prefs, activeStyle, persisted: true });
  });
}

export function setViewStylePrefs(patch, { theme = currentDocumentTheme() } = {}) {
  const current = getViewStylePrefs();
  const changes = isRecord(patch) ? patch : {};
  const next = {
    lightViewStyle: Object.hasOwn(changes, 'lightViewStyle')
      ? normalizeLightViewStyle(changes.lightViewStyle)
      : current.lightViewStyle,
    darkViewStyle: Object.hasOwn(changes, 'darkViewStyle')
      ? normalizeDarkViewStyle(changes.darkViewStyle)
      : current.darkViewStyle,
  };
  sessionPrefs = next;
  let persisted = false;
  try {
    globalThis.localStorage?.setItem(VIEW_STYLE_STORAGE_KEY, JSON.stringify(next));
    persisted = true;
  } catch {
    persisted = false;
  }
  const activeStyle = applyViewStyleToDocument(theme, next);
  const payload = { ...next, activeStyle, persisted };
  notify(payload);
  return payload;
}

export function onViewStyleChange(listener) {
  if (typeof listener !== 'function') return () => {};
  ensureStorageListener();
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
