// R3 语言一致（读于 20ca1721）：更新器的失败消息会**原样**显示在更新横幅里
// （`updates.ts:156` → `UpdateBanner.tsx:38 setError(message)` → `:83 <div>{error}</div>`）。
// 过去它走 `String(e)`，于是人看到的是 JS 的打印形状 `Error: <原因>`。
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

it("an updater error reaches the banner as its own sentence, never String(error)", () => {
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
