import { afterEach, expect, it, vi } from "vitest";
import { listenUpdater } from "./updates";

afterEach(() => { delete (globalThis as any).__TAURI__; });

function bridge() {
  const handlers: Record<string, (e: { payload: any }) => void> = {};
  (globalThis as any).__TAURI__ = {
    event: { listen: vi.fn(async (name: string, cb: any) => { handlers[name] = cb; return () => {}; }) },
  };
  return handlers;
}

it("normalizes an Error payload to its message", () => {
  const handlers = bridge();
  const seen: string[] = [];
  listenUpdater({ onError: (message) => seen.push(message) });

  handlers["updater:error"]({ payload: new Error("the update feed is unreachable") });

  expect(seen).toEqual(["the update feed is unreachable"]);
  expect(seen[0]).not.toContain("Error: ");
});

it("a non-Error payload still becomes a plain sentence", () => {
  const handlers = bridge();
  const seen: string[] = [];
  listenUpdater({ onError: (message) => seen.push(message) });

  handlers["updater:error"]({ payload: "signature check failed" });

  expect(seen).toEqual(["signature check failed"]);
});

it("removes an availability listener that registers after its view unmounts", async () => {
  const onUpdateAvailable = vi.fn();
  const unlisten = vi.fn();
  let registered: ((stop: () => void) => void) | undefined;
  let callback: ((event: { payload: unknown }) => void) | undefined;
  vi.stubGlobal("__TAURI__", {
    event: {
      listen: (_name: string, handle: (event: { payload: unknown }) => void) => {
        callback = handle;
        return new Promise<() => void>((resolve) => { registered = resolve; });
      },
    },
  });
  const dispose = listenUpdater({ onUpdateAvailable });
  dispose();
  callback?.({ payload: { version: "0.2.3" } });
  registered?.(unlisten);
  await Promise.resolve();
  expect(onUpdateAvailable).not.toHaveBeenCalled();
  expect(unlisten).toHaveBeenCalledTimes(1);
  vi.unstubAllGlobals();
});
