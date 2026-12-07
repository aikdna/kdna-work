// Thin bridge to the Tauri desktop shell. In the browser these are inert (isTauri() === false),
// so the SPA stays a single codebase. Uses `@tauri-apps/api` (compatible with
// `withGlobalTauri: false`), while honoring `globalThis.__TAURI__` stubs in Vitest/E2E harnesses.

import {
  createTauriChannel,
  isTauriRuntime,
  resolveTauriInvoke,
  resolveTauriListen,
} from "./tauriBridge";

export { createTauriChannel, resolveTauriInvoke, resolveTauriListen };

export const isTauri = isTauriRuntime;

// "macos" | "windows" | "linux" — injected by the shell (std::env::consts::OS) before the
// SPA loads; userAgent fallback covers browser dev. The macOS overlay-titlebar layout (and
// its traffic-light compensations) must NEVER apply on Windows, which keeps its native
// title bar (alignment bug, caught on Windows 2026-07-21).
export const platformOS = (): string => {
  const injected = (globalThis as any).__OCW_PLATFORM__;
  if (typeof injected === "string" && injected) return injected;
  return /mac/i.test(navigator.userAgent) ? "macos" : /win/i.test(navigator.userAgent) ? "windows" : "linux";
};

export type VoiceLanguage = "auto" | "zh" | "en";

export type WhisperModelEntry = {
  id: string;
  file_name?: string;
  display_name?: string;
  bytes: number;
  multilingual: boolean;
  installed: boolean;
  verified: boolean;
  active: boolean;
};

export type DictationStatus = {
  recording: boolean;
  owner?: string | null;
  phase?: "idle" | "starting" | "recording" | "transcribing" | "ready";
  model_installed: boolean;
  model_verified: boolean;
  test_passed: boolean;
  download_in_progress: boolean;
  model_name: string;
  model_id?: string;
  model_bytes: number;
  language?: VoiceLanguage | string;
  multilingual?: boolean;
  available_models?: WhisperModelEntry[];
  supported: boolean;
  device_summary: string;
  compatibility_reason: string | null;
};

export type DictationDownloadProgress = {
  downloaded_bytes: number;
  total_bytes: number;
};

const invoke = async <T>(cmd: string, args?: Record<string, unknown>): Promise<T | null> => {
  const fn = resolveTauriInvoke();
  if (!fn) return null;
  try {
    return (await fn<T>(cmd, args)) as T;
  } catch {
    return null;
  }
};

const invokeStrict = async <T>(cmd: string, args?: Record<string, unknown>): Promise<T> => {
  const fn = resolveTauriInvoke();
  if (!fn) throw new Error("This feature is available in the desktop app.");
  return (await fn<T>(cmd, args)) as T;
};

/** Open the native macOS folder picker (Tauri only). Returns the chosen path, or null. */
export async function pickFolder(): Promise<string | null> {
  const path = await invoke<string>("pick_folder");
  return typeof path === "string" && path ? path : null;
}

/** Select a KDNA file using Tauri's native dialog with a
 * `.kdna` filter in the desktop shell, else the sidecar-opened OS dialog. Returns
 * the chosen absolute path, or null on cancel/unavailable. */
export async function pickAssetFile(): Promise<string | null> {
  if (isTauri()) {
    const path = await invoke<string>("pick_file");
    return typeof path === "string" && path ? path : null;
  }
  const { pickKdnaFileViaServer } = await import("./api");
  return pickKdnaFileViaServer();
}

/** The folder picker that works EVERYWHERE: Tauri's native dialog in the desktop shell, else the
 * sidecar-opened OS dialog (the sidecar is local, so the browser GUI still gets a real picker —
 * owner report 2026-07-04: "Browse" was desktop-only and the browser had paste-a-path only). */
export async function chooseFolder(reportErrors = false): Promise<string | null> {
  if (isTauri()) return reportErrors ? invokeStrict<string | null>("pick_folder") : pickFolder();
  const { pickFolderViaServer } = await import("./api");
  return pickFolderViaServer(reportErrors);
}

/** Open-at-login (macOS LaunchAgent). */
export const getAutostart = () => invoke<boolean>("get_autostart");
export const setAutostart = (enabled: boolean) => invoke<boolean>("set_autostart", { enabled });

/** Keep this system awake so scheduled tasks fire while idle (caffeinate on macOS,
 * SetThreadExecutionState on Windows). Persists across restarts. */
export const getKeepAwake = () => invoke<boolean>("get_keep_awake");
export const setKeepAwake = (enabled: boolean) => invoke<boolean>("set_keep_awake", { enabled });

/** Update the native system tray menu labels to match the active UI language (Tauri only). */
export const setTrayLanguage = (lang: "zh" | "en") => invoke<void>("set_tray_language", { lang });

/** Begin native window dragging from a custom title/header region. */
export const startWindowDrag = () => invoke<boolean>("start_window_drag");

// Local dictation is native-only. The browser build deliberately keeps this unavailable rather
// than silently sending microphone audio to a server.
export const getDictationStatus = () => invoke<DictationStatus>("get_dictation_status");
/** Instantaneous mic loudness 0..1 while recording (0 otherwise) — drives the composer's
 * live waveform. Cheap; poll at ~10Hz. */
export const getDictationLevel = () => invoke<number>("dictation_level");
export const startDictation = (owner: string) => invokeStrict<DictationStatus>("start_dictation", {owner});
export const stopDictation = (owner: string) => invokeStrict<DictationStatus>("stop_dictation", {owner});
export type StudioDictationResult = {
  text: string;
  audio_b64: string;
  audio_ext: string;
  duration_ms: number;
  status: DictationStatus;
};
export const stopStudioDictation = (owner: string) =>
  invokeStrict<StudioDictationResult>("stop_studio_dictation", { owner });
export const cancelDictation = (owner: string) => invokeStrict<void>("cancel_dictation", {owner});
export type DictationResult = {id:number;text:string|null;error:string|null};
export const readDictationResult = (owner:string) => invokeStrict<DictationResult>("dictation_result",{owner});
export const acknowledgeDictationResult = (owner:string,id:number) => invokeStrict<void>("acknowledge_dictation_result",{owner,id});
export const downloadDictationModel = (modelId?: string) =>
  invokeStrict<DictationStatus>("download_dictation_model", modelId ? { modelId } : undefined);
export const cancelDictationModelDownload = () => invokeStrict<void>("cancel_dictation_model_download");
export const verifyDictationModel = (modelId?: string) =>
  invokeStrict<DictationStatus>("verify_dictation_model", modelId ? { modelId } : undefined);
export const markDictationTestPassed = (owner:string,id:number) => invokeStrict<DictationStatus>("mark_dictation_test_passed",{owner,id});
export const deleteDictationModel = (modelId?: string) =>
  invokeStrict<DictationStatus>("delete_dictation_model", modelId ? { modelId } : undefined);
export const setDictationModel = (modelId: string) =>
  invoke<DictationStatus>("set_dictation_model", { modelId });
export const setDictationLanguage = (language: VoiceLanguage) =>
  invoke<DictationStatus>("set_dictation_language", { language });
export const listDictationModels = () =>
  invoke<WhisperModelEntry[]>("list_dictation_models");

export async function listenDictationDownloadProgress(
  handler: (progress: DictationDownloadProgress) => void,
): Promise<() => void> {
  const listen = resolveTauriListen();
  if (!listen) return () => {};
  return (await listen("dictation-download-progress", (event: { payload: DictationDownloadProgress }) => {
    handler(event.payload);
  })) as () => void;
}

/** Best-effort open a URL in the user's browser. Uses the Tauri opener plugin if present, else
 * `window.open`. The caller should also render the raw URL so it stays copyable if both no-op
 * (the desktop webview has no opener plugin wired yet). */
export function openExternal(url: string): void {
  const opener = (globalThis as any).__TAURI__?.opener;
  if (opener?.openUrl) {
    opener.openUrl(url).catch(() => window.open(url, "_blank", "noopener,noreferrer"));
    return;
  }
  window.open(url, "_blank", "noopener,noreferrer");
}

/**
 * Which system-browser channel this window ACTUALLY has — asked before promising anything.
 *
 * Step 17 (D31) needed an honest answer to "can this build hand a link to the real browser?".
 * Reading the shell instead of guessing: `src-tauri/Cargo.toml` and `capabilities/default.json`
 * carry dialog / autostart / single-instance / updater — there is NO `tauri-plugin-opener` and no
 * shell plugin. So:
 *   · "opener" — the shell has the opener plugin; `openUrl` is a real call (none of our builds
 *                ship this today, and this name is what a future shell change would light up);
 *   · "window" — a plain browser window (the vite dev shell): `window.open` really opens a tab;
 *   · "none"   — the desktop webview without the plugin. `window.open` there is not a promise we
 *                can keep, so the UI says so and offers the URL as text instead of a dead button.
 */
export type SystemOpenChannel = "opener" | "window" | "none";

export function systemOpenChannel(): SystemOpenChannel {
  if ((globalThis as any).__TAURI__?.opener?.openUrl) return "opener";
  return isTauri() ? "none" : "window";
}

/**
 * Normalize what a user typed into a URL worth handing to the OS, or "" when it is not one.
 * Only http(s) survive: `file:`, `javascript:` and every other scheme are refused here rather
 * than passed to the system opener (a link field must not become a way to launch arbitrary
 * handlers). A bare `example.com` gets https:// — the one convenience that is still safe.
 */
export function normalizeExternalUrl(raw: string): string {
  const s = raw.trim();
  if (!s) return "";
  const withScheme = /^[a-z][a-z0-9+.-]*:/i.test(s) ? s : `https://${s}`;
  try {
    const url = new URL(withScheme);
    return url.protocol === "http:" || url.protocol === "https:" ? url.toString() : "";
  } catch {
    return "";
  }
}

// ---------------------------------------------------------------------------
// Embedded KDNA Reader native file handover & atomic original export (Wave C1)
// All payloads are sanitized (opaque selectionId leases; zero host paths).
// ---------------------------------------------------------------------------

export interface ClaimedKdnaFile {
  selectionId: string;
  fileName: string;
  sizeBytes: number;
  sha256: string;
  expiresAtMs: number;
  source: string;
}

export interface SanitizedKdnaMetadata {
  fileName: string;
  extension: string;
  sizeBytes: number;
  sha256: string;
  modifiedAtMs?: number;
  source: string;
  expiresAtMs: number;
}

export interface ClaimedKdnaBytes {
  selectionId: string;
  fileName: string;
  sizeBytes: number;
  sha256: string;
  bytesBase64: string;
  expiresAtMs: number;
  metadata: SanitizedKdnaMetadata;
}

export interface SaveKdnaOriginalResult {
  saved: boolean;
  cancelled: boolean;
  writtenBytes: number;
  fileName: string;
  handoff: string;
}

function isClaimedKdnaFile(value: unknown): value is ClaimedKdnaFile {
  if (!value || typeof value !== "object") return false;
  const row = value as Record<string, unknown>;
  return (
    typeof row.selectionId === "string" &&
    row.selectionId.length > 0 &&
    typeof row.fileName === "string" &&
    row.fileName.length > 0
  );
}

/** Drain OS-opened `.kdna` files queued during cold or hot launch. */
export async function takePendingOpenKdna(): Promise<ClaimedKdnaFile[]> {
  const list = await invoke<unknown[]>("take_pending_open_kdna");
  return Array.isArray(list) ? list.filter(isClaimedKdnaFile) : [];
}

/** Open the native `.kdna` file picker and return opaque `selectionId` leases. */
export async function claimKdnaDialog(): Promise<ClaimedKdnaFile[]> {
  const list = await invoke<unknown[]>("claim_kdna_dialog");
  return Array.isArray(list) ? list.filter(isClaimedKdnaFile) : [];
}

/** Read base64 bytes and sanitized metadata for an active `selectionId` lease. */
export async function readClaimedKdnaBytes(selectionId: string): Promise<ClaimedKdnaBytes | null> {
  if (!selectionId) return null;
  const result = await invoke<ClaimedKdnaBytes>("read_claimed_kdna_bytes", { selectionId });
  if (!result || typeof result.bytesBase64 !== "string") return null;
  return result;
}

/** Release a `selectionId` lease early when closing a reader tab. */
export async function releaseKdnaSelection(selectionId: string): Promise<boolean> {
  if (!selectionId) return false;
  const released = await invoke<boolean>("release_kdna_selection", { selectionId });
  return released === true;
}

/** Prompt with a native save dialog and atomically write original `.kdna` bytes. */
export async function saveKdnaOriginal(
  selectionIdOrBytesB64: string,
  suggestedFilename?: string,
): Promise<SaveKdnaOriginalResult | null> {
  if (!selectionIdOrBytesB64) return null;
  return invoke<SaveKdnaOriginalResult>("save_kdna_original", {
    selectionIdOrBytesB64,
    ...(suggestedFilename ? { suggestedFilename } : {}),
  });
}

/** Decode standard base64 into a Uint8Array without Node Buffer dependencies. */
export function decodeBase64ToBytes(base64: string): Uint8Array {
  const clean = base64.replace(/\s+/g, "");
  const binary = globalThis.atob(clean);
  const out = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) {
    out[i] = binary.charCodeAt(i);
  }
  return out;
}
