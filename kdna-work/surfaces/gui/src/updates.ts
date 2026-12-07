// Auto-update bridge to the Tauri shell (A1 — self-controlled update channel).
// The SPA talks to the Rust updater module via Tauri; in the browser
// these are inert no-ops so the single-codebase rule holds.

import { createTauriChannel, resolveTauriInvoke, resolveTauriListen } from "./tauriBridge";

declare const __KDNAWORK_APP_VERSION__: string;

/** Compile-time package version used as fallback when desktop updater channel info is unavailable. */
export const FALLBACK_APP_VERSION: string =
  typeof __KDNAWORK_APP_VERSION__ === "string" ? __KDNAWORK_APP_VERSION__ : "";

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

type UpdateProgress =
  | { phase: "downloading"; downloaded_bytes: number; total_bytes: number | null }
  | { phase: "verifying" | "installing" | "restarting" };

export type UpdateInstallation =
  | { phase: "idle" }
  | ({ version: string } & (UpdateProgress | { phase: "preparing" | "up_to_date" | "failed" }));

const invoke = async <T>(cmd: string, args?: Record<string, unknown>): Promise<T | null> => {
  const fn = resolveTauriInvoke();
  if (!fn) return null;
  try {
    return (await fn<T>(cmd, args)) as T;
  } catch {
    return null;
  }
};

const listen = (
  event: string,
  handler: (payload: any) => void,
): (() => void) | undefined => {
  const l = resolveTauriListen();
  if (!l) return undefined;
  let disposed = false;
  let unlisten: (() => void) | undefined;
  l(event, (e: { payload: any }) => {
    if (!disposed) handler(e.payload);
  })
    .then((u: () => void) => {
      if (disposed) u();
      else unlisten = u;
    })
    .catch(() => {});
  return () => {
    disposed = true;
    unlisten?.();
  };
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
  const fn = resolveTauriInvoke();
  if (!injected?.check && !fn) return { status: "unsupported" };
  try {
    const info: UpdateInfo | null = injected?.check
      ? await injected.check()
      : await fn!<UpdateInfo | null>("check_for_update");
    setAvailableUpdate(info);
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

// All desktop entry points (UpdateBanner, UpdateCenter, Sidebar version row) observe the same
// available update + installation state, including after navigation.
let availableUpdate: UpdateInfo | null = null;
const availableUpdateListeners = new Set<() => void>();

export const getAvailableUpdate = (): UpdateInfo | null => availableUpdate;

export function setAvailableUpdate(next: UpdateInfo | null): void {
  if (
    availableUpdate?.version === next?.version &&
    availableUpdate?.channel === next?.channel &&
    availableUpdate?.feed_url === next?.feed_url
  ) {
    return;
  }
  availableUpdate = next;
  availableUpdateListeners.forEach((listener) => listener());
}

export function subscribeAvailableUpdate(listener: () => void): () => void {
  availableUpdateListeners.add(listener);
  return () => { availableUpdateListeners.delete(listener); };
}

let installation: UpdateInstallation = { phase: "idle" };
const installationListeners = new Set<() => void>();

export const getUpdateInstallation = () => installation;

export function subscribeUpdateInstallation(listener: () => void): () => void {
  installationListeners.add(listener);
  return () => { installationListeners.delete(listener); };
}

export function isUpdateInProgress(current: UpdateInstallation): boolean {
  return current.phase !== "idle" && current.phase !== "up_to_date" && current.phase !== "failed";
}

function setInstallation(next: UpdateInstallation): void {
  installation = next;
  installationListeners.forEach((listener) => listener());
}

/** Apply through the native updater. Each invocation owns one ordered progress channel. */
export async function startUpdateInstallation(version: string): Promise<void> {
  if (isUpdateInProgress(installation)) return;
  setInstallation({ phase: "preparing", version });
  const fn = resolveTauriInvoke();
  const progress = createTauriChannel<UpdateProgress>();
  let receiving = true;
  try {
    if (!fn || !progress) {
      throw new Error("desktop updater unavailable");
    }
    progress.onmessage = (event: UpdateProgress) => {
      if (receiving) setInstallation({ ...event, version });
    };
    const outcome: unknown = await fn("apply_update", { progress });
    const phase = outcome === "restarting" || outcome === "up_to_date" ? outcome : "failed";
    if (phase === "up_to_date") setAvailableUpdate(null);
    setInstallation({ phase, version });
  } catch {
    setInstallation({ phase: "failed", version });
  } finally {
    receiving = false;
  }
}

/** Subscribe to update events. Returns an unlisten function. */
export function listenUpdater(
  handlers: {
    onUpdateAvailable?: (info: UpdateInfo) => void;
    onError?: (message: string) => void;
  },
): () => void {
  const cleanups = [
    listen("updater:update-available", (info: UpdateInfo) => {
      if (info && typeof info.version === "string") setAvailableUpdate(info);
      handlers.onUpdateAvailable?.(info);
    }),
    handlers.onError && listen("updater:error", (e) => handlers.onError?.(errorMessage(e))),
  ];
  return () => cleanups.forEach((c) => c?.());
}
