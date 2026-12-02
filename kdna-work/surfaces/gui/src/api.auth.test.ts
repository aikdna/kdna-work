import { afterEach, expect, it, vi } from "vitest";
import { getHealth, getSessionMessages, Session } from "./api";

afterEach(() => {
  vi.unstubAllGlobals();
});

it("authenticates REST and session WebSocket calls with the launch token", async () => {
  vi.stubGlobal("__COWORKER_API_TOKEN__", "launch-token");
  const request = vi.fn(async (_url: string, init?: RequestInit) => {
    expect(new Headers(init?.headers).get("X-Kdna-Work-Token")).toBe("launch-token");
    return { json: async () => ({ status: "ok" }) } as Response;
  });
  vi.stubGlobal("fetch", request);

  class FakeWebSocket {
    static readonly CONNECTING = 0;
    static readonly OPEN = 1;
    readyState = FakeWebSocket.CONNECTING;
    onmessage: ((event: MessageEvent) => void) | null = null;
    onopen: (() => void) | null = null;
    onclose: (() => void) | null = null;
    send = vi.fn();

    constructor(
      public readonly url: string,
      public readonly protocols?: string | string[],
    ) {}
  }
  vi.stubGlobal("WebSocket", FakeWebSocket);

  await getHealth();
  expect(request).toHaveBeenCalledOnce();

  const session = new Session("s1", "/workspace", "code", { onEvent: vi.fn() });
  const socket = (session as unknown as { ws: FakeWebSocket }).ws;
  expect(socket.protocols).toEqual(["kdna-work", "launch-token"]);
});

// **窗 81 的白屏**（2026-09-27）：会话 id 天然带 `#`（项目员工的会话＝`项目#员工#任务#run`）——
// 把**未编码**的它拼进 `new WebSocket(...)` ⇒ 抛 `The URL contains a fragment identifier` ⇒
// React 渲染期抛错 ⇒ **整个 App 白屏**（而且"黏"：记住了选中的人，重开仍白屏）。
// 同一类错在 REST 侧更**安静**：`#` 之后被当 URL 片段丢掉，请求打到不存在的路径上（读空）。
// 这条把两处都钉住：**URL 里不许有裸 `#`**、**不许抛错**、**构造参数里是编码后的形状**。
it("encodes a session id containing '#' in both the WebSocket URL and the REST path", async () => {
  const projectAttempt = "p1d1ae1575b88#j-5b88-0be0#t-1a0de7f2666-3#810e038e692b";
  const request = vi.fn(async (_url: string) => ({ ok: true, json: async () => ({ messages: [] }) }) as Response);
  vi.stubGlobal("fetch", request);

  const urls: string[] = [];
  class FakeWebSocket {
    static readonly CONNECTING = 0;
    static readonly OPEN = 1;
    readyState = FakeWebSocket.CONNECTING;
    onmessage: ((event: MessageEvent) => void) | null = null;
    onopen: (() => void) | null = null;
    onclose: (() => void) | null = null;
    send = vi.fn();
    close = vi.fn();
    constructor(public readonly url: string, public readonly protocols?: string | string[]) { urls.push(url); }
  }
  vi.stubGlobal("WebSocket", FakeWebSocket);

  // ① 不抛错（旧形状在这里就抛了）② URL 里没有裸 `#`，`#` 变成 `%23`
  const session = new Session(projectAttempt, "/workspace", "cowork", { onEvent: vi.fn() });
  expect(urls).toHaveLength(1);
  expect(urls[0]).not.toContain("#");
  expect(urls[0]).toContain(encodeURIComponent(projectAttempt));
  expect((session as unknown as { ws: FakeWebSocket }).ws.url).toBe(urls[0]);

  // ③ REST 那条同理（读他的历史走的就是它）
  await getSessionMessages(projectAttempt);
  expect(String(request.mock.calls[0][0])).toContain(encodeURIComponent(projectAttempt));
  expect(String(request.mock.calls[0][0])).not.toContain("#");
});

// 兜底（可选那一条）：**连连接都造不出来**时，也不许把整页打崩——按"连不上"处理，
// 交给既有的断开/重连呈现（`handlers.onClose`），并且这个替身要能安全地被 `close()`。
it("does not crash the page when the socket cannot be constructed at all", async () => {
  class ThrowingWebSocket {
    constructor() { throw new SyntaxError("Failed to construct 'WebSocket'"); }
  }
  vi.stubGlobal("WebSocket", ThrowingWebSocket);
  const closes: Array<unknown> = [];
  let session: Session | undefined;
  expect(() => {
    session = new Session("s-broken", "/workspace", "cowork",
      { onEvent: vi.fn(), onClose: (event) => closes.push(event) });
  }).not.toThrow();
  await Promise.resolve();          // 让那一次"连不上"的报告跑完
  expect(closes).toHaveLength(1);
  expect(() => session?.close()).not.toThrow();
});
