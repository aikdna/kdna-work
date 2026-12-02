// Auto-update bridge to the Tauri shell (A1 — self-controlled update channel).
// The SPA talks to the Rust updater module via invoke/events; in the browser
// these are inert no-ops so the single-codebase rule holds.

export type UpdateInfo = {
  version: string;
  date?: string | null;
  body?: string | null;
  channel: string;
  feed_url: string;
};

export type UpdateChannelInfo = {
  version: string;
  channel: string;
  feed_url: string | null;
};

export type UpdateDownloadProgress = {
  downloaded_bytes: number;
  total_bytes: number;
};

const invoke = async <T>(cmd: string, args?: Record<string, unknown>): Promise<T | null> => {
  const tauri = (globalThis as any).__TAURI__;
  if (!tauri?.core?.invoke) return null;
  try {
    return (await tauri.core.invoke(cmd, args)) as T;
  } catch {
    return null;
  }
};

const listen = (
  event: string,
  handler: (payload: any) => void,
): (() => void) | undefined => {
  const l = (globalThis as any).__TAURI__?.event?.listen;
  if (!l) return undefined;
  let unlisten: (() => void) | undefined;
  l(event, (e: { payload: any }) => handler(e.payload))
    .then((u: () => void) => {
      unlisten = u;
    })
    .catch(() => {});
  return () => unlisten?.();
};

/** Ask the feed whether a newer version exists (manual "check for updates"). */
export const checkForUpdate = () => invoke<UpdateInfo>("check_for_update");

/**
 * `latest` requires an answer from a configured feed. A desktop build can
 * have a channel with no feed, and a browser window has no native updater.
 */
export type UpdateCheckResult =
  | { status: "unsupported" }
  | { status: "unavailable" }
  | { status: "available"; info: UpdateInfo }
  | { status: "latest" }
  | { status: "error"; message: string };

/**
 * Optional runtime-injected updater bridge — the same convention the rest of this file's
 * neighbours use (`__COWORKER_HTTP__`, `__OCW_PLATFORM__`, `__TAURI__`). The desktop shell
 * normally supplies `__TAURI__`; a harness may instead supply this NARROW object to drive the
 * outcomes above inside a plain browser, where there is no Rust shell to talk to. It is a
 * dependency seam, not a fixture: production never sets it, and whatever it returns is what the
 * UI shows — nothing here invents an outcome.
 */
type InjectedUpdater = {
  check?: () => Promise<UpdateInfo | null>;
  channel?: () => Promise<UpdateChannelInfo | null>;
};

const injectedUpdater = (): InjectedUpdater | null =>
  ((globalThis as any).__KDNAWORK_UPDATER__ as InjectedUpdater | undefined) ?? null;

/** Manual check, with separate results for channel availability and feed responses. */
export async function checkForUpdateResult(): Promise<UpdateCheckResult> {
  const injected = injectedUpdater();
  const tauri = (globalThis as any).__TAURI__;
  if (!injected?.check && !tauri?.core?.invoke) return { status: "unsupported" };
  try {
    const info: UpdateInfo | null = injected?.check
      ? await injected.check()
      : await tauri.core.invoke("check_for_update");
    return info ? { status: "available", info } : { status: "latest" };
  } catch (e) {
    const message = errorMessage(e);
    return message === "update_channel_unavailable"
      ? { status: "unavailable" }
      : { status: "error", message };
  }
}

const errorMessage = (e: unknown): string =>
  e instanceof Error ? e.message : typeof e === "string" ? e : String(e);

/** The channel + feed this build serves. */
export const currentUpdateChannel = () => invoke<UpdateChannelInfo>("current_update_channel");

/** The channel + feed, honouring the same injected seam as `checkForUpdateResult`. */
export async function currentUpdateChannelResult(): Promise<UpdateChannelInfo | null> {
  const injected = injectedUpdater();
  if (injected?.channel) {
    try {
      return await injected.channel();
    } catch {
      return null;
    }
  }
  return currentUpdateChannel();
}

/** Download (signature-verified) and install the available update. */
export const applyUpdate = () => invoke<null>("apply_update");

/**
 * Install, reporting whether it actually happened. `applyUpdate` returns `null` for both "the
 * shell did it" and "the invoke failed", so this one asks the shell directly and keeps the two
 * apart — the same reason `checkForUpdateResult` exists. The signature check runs inside Rust;
 * a failure here is a real failure and the user is told, not left watching a spinner.
 */
export async function applyUpdateResult(): Promise<{ ok: boolean; message?: string }> {
  const tauri = (globalThis as any).__TAURI__;
  if (!tauri?.core?.invoke) return { ok: false, message: "no updater in this window" };
  try {
    await tauri.core.invoke("apply_update");
    return { ok: true };
  } catch (e) {
    return { ok: false, message: errorMessage(e) };
  }
}

/** Subscribe to update events. Returns an unlisten function. */
export function listenUpdater(
  handlers: {
    onUpdateAvailable?: (info: UpdateInfo) => void;
    onDownloadProgress?: (downloaded: number, total: number | null) => void;
    onInstalled?: () => void;
    onError?: (message: string) => void;
  },
): () => void {
  const cleanups: Array<(() => void) | undefined> = [];
  cleanups.push(
    listen("updater:update-available", (info) => handlers.onUpdateAvailable?.(info)),
    listen("updater:download-progress", (args: [number, number | null]) =>
      handlers.onDownloadProgress?.(args[0], args[1]),
    ),
    listen("updater:installed", () => handlers.onInstalled?.()),
    // R3 语言一致：用本文件已有的 `errorMessage()`（`e instanceof Error ? e.message : …`），
    // 不要把 `String(error)` 的 `Error: ` 打印前缀送进更新横幅（`UpdateBanner.tsx:83` 原样渲染它）。
    listen("updater:error", (e) => handlers.onError?.(errorMessage(e))),
  );
  return () => cleanups.forEach((c) => c?.());
}
