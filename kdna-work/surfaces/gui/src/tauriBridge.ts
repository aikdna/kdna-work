// Low-level Tauri v2 IPC bridge backed by `@tauri-apps/api` (compatible with
// `withGlobalTauri: false`), while honoring `globalThis.__TAURI__` stubs in
// Vitest/E2E harnesses. Kept in a dedicated module so existing test suites that
// partially `vi.mock("../tauri", ...)` keep working without mocking internals.

import {
  Channel as TauriChannel,
  invoke as tauriCoreInvoke,
  isTauri as tauriCoreIsTauri,
} from "@tauri-apps/api/core";
import { listen as tauriEventListen } from "@tauri-apps/api/event";

export const isTauriRuntime = (): boolean =>
  typeof (globalThis as any).__TAURI__ !== "undefined" || tauriCoreIsTauri();

export function resolveTauriInvoke():
  | (<T>(cmd: string, args?: Record<string, unknown>) => Promise<T>)
  | null {
  const stub = (globalThis as any).__TAURI__?.core?.invoke;
  if (typeof stub === "function") return stub;
  if (tauriCoreIsTauri()) return tauriCoreInvoke;
  return null;
}

export function resolveTauriListen():
  | (<T = any>(event: string, handler: (e: { payload: T }) => void) => Promise<() => void>)
  | null {
  const stub = (globalThis as any).__TAURI__?.event?.listen;
  if (typeof stub === "function") return stub;
  if (tauriCoreIsTauri()) return tauriEventListen as any;
  return null;
}

export function createTauriChannel<T = any>(): { onmessage: ((msg: T) => void) | null } | null {
  const StubChannel = (globalThis as any).__TAURI__?.core?.Channel;
  if (typeof StubChannel === "function") return new StubChannel();
  if (tauriCoreIsTauri()) return new TauriChannel<T>();
  return null;
}
