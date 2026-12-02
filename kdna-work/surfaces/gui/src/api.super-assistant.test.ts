import { afterEach, expect, it, vi } from "vitest";
import { getSuperAssistant, nameSuperAssistant, wallStatus } from "./api";

afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });
const identity = { id: "sa-" + "a".repeat(32), name: "小知", created_at: 1, updated_at: 1 };

it("bounds an unresponsive identity request so ordinary work is not gated forever", async () => {
  vi.useFakeTimers();
  vi.stubGlobal("fetch", vi.fn((_url, init) => new Promise((_resolve, reject) => {
    init.signal.addEventListener("abort", () => reject(new Error("aborted")));
  })));
  const result = getSuperAssistant().catch((error) => error.message);
  await vi.advanceTimersByTimeAsync(8000);
  expect(await result).toBe("aborted");
});

it("returns unknown when the wall status read stops responding", async () => {
  vi.useFakeTimers();
  vi.stubGlobal("fetch", vi.fn((_url, init) => new Promise((_resolve, reject) => {
    expect(init.cache).toBe("no-store");
    init.signal.addEventListener("abort", () => reject(new Error("aborted")));
  })));
  const result = wallStatus();
  await vi.advanceTimersByTimeAsync(8000);
  expect(await result).toBeNull();
});

it("rejects a signed-out response that carries an identity", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => ({ ok: true, authenticated: false, identity }) })));
  await expect(getSuperAssistant()).rejects.toThrow("assistant_unavailable");
});

it("sends only name, expected identity and server account context", async () => {
  const fetch = vi.fn(async () => ({ ok: true, json: async () => ({ ok: true, identity }) }));
  vi.stubGlobal("fetch", fetch);
  await nameSuperAssistant("小知", "server-context", identity.id);
  const call = fetch.mock.calls[0] as unknown as [string, RequestInit];
  expect(call[1].method).toBe("PATCH");
  expect(JSON.parse(String(call[1].body))).toEqual({ name: "小知", id: identity.id, context: "server-context" });
});

it("keeps account context in headers and first WS frame, drops late output and queued input after a switch", async () => {
  const api = await import("./api");
  const sent: any[] = [];
  const sockets: any[] = [];
  class Socket {
    static OPEN = 1; static CONNECTING = 0;
    readyState = 0; url: string; onopen?: () => void; onmessage?: (event: any) => void; onclose?: (event: any) => void;
    constructor(url: string) { this.url = url; sockets.push(this); }
    send(raw: string) { sent.push(JSON.parse(raw)); }
    close() { this.readyState = 3; }
  }
  vi.stubGlobal("WebSocket", Socket);
  api.setAssistantContext("a-context");
  const fetch = vi.fn(async () => ({ ok: true, json: async () => ({ ok: true, session_id: "dedicated" }) }));
  vi.stubGlobal("fetch", fetch);
  await api.createAssistantSession("a-context");
  expect(new Headers((fetch.mock.calls[0] as any)[1].headers).get("X-Assistant-Context")).toBe("a-context");
  const event = vi.fn();
  const session = new api.Session("dedicated", "", "cowork", { onEvent: event });
  expect(sockets[0].url).not.toContain("a-context");
  sockets[0].readyState = 1; sockets[0].onopen();
  expect(sent[0]).toEqual({ type: "assistant_context", context: "a-context" });
  api.setAssistantContext("b-context");
  sockets[0].onmessage({ data: JSON.stringify({ type: "assistant_message", data: { text: "A-only" } }) });
  expect(event).not.toHaveBeenCalled();
  session.interrupt();
  expect(sent).toHaveLength(1);
  expect(sockets[0].readyState).toBe(3);
  const rechecked = vi.fn(), signedOut = vi.fn(), closed = vi.fn();
  window.addEventListener(api.WALL_RECHECK, rechecked);
  window.addEventListener(api.WALL_CHANGED, signedOut);
  sockets[0].onclose({ code: 1008 });
  expect(rechecked).not.toHaveBeenCalled();
  await api.createAssistantSession("b-context");
  new api.Session("dedicated", "", "cowork", { onEvent: event, onClose: closed });
  sockets[1].onclose({ code: 1008 });
  expect(rechecked).toHaveBeenCalledTimes(1);
  expect(signedOut).not.toHaveBeenCalled();
  expect(closed).toHaveBeenCalledWith({ code: 1008 });
  window.removeEventListener(api.WALL_RECHECK, rechecked);
  window.removeEventListener(api.WALL_CHANGED, signedOut);
  api.setAssistantContext();
});

it("rejects a delayed history response after the account changes", async () => {
  const api = await import("./api");
  let resolve!: (value: any) => void;
  api.setAssistantContext("a-context");
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: () => new Promise((done) => { resolve = done; }) })));
  const result = api.getSessions();
  await Promise.resolve(); await Promise.resolve();
  api.setAssistantContext("b-context");
  resolve({ sessions: [{ session_id: "private", assistant_id: "A" }] });
  await expect(result).rejects.toThrow("account_context_changed");
  expect(api.isAssistantSession("private")).toBe(false);
  api.setAssistantContext();
});


it("refreshes an expired dedicated context without replaying the action", async () => {
  const api = await import("./api");
  const changed = vi.fn();
  const rechecked = vi.fn();
  window.addEventListener(api.WALL_CHANGED, changed);
  window.addEventListener(api.WALL_RECHECK, rechecked);
  api.setAssistantContext("stale-after-restart");
  const fetch = vi.fn(async () => ({ ok: false, json: async () => ({ ok: false, code: "account_context_changed" }) }));
  vi.stubGlobal("fetch", fetch);
  await expect(api.getAssistantSessions()).rejects.toThrow("assistant_session_unavailable");
  expect(changed).not.toHaveBeenCalled();
  expect(rechecked).toHaveBeenCalledTimes(1);
  expect(fetch).toHaveBeenCalledTimes(1);
  api.setAssistantContext("fresh-from-account-refresh");
  fetch.mockResolvedValueOnce({ ok: true, json: async () => ({ sessions: [] }) } as any);
  expect(await api.getAssistantSessions()).toEqual([]);
  expect(new Headers((fetch.mock.calls[1] as any)[1].headers).get("X-Assistant-Context")).toBe("fresh-from-account-refresh");
  window.removeEventListener(api.WALL_CHANGED, changed);
  window.removeEventListener(api.WALL_RECHECK, rechecked);
  api.setAssistantContext();
});

it("does not let a delayed old-context refusal clear the new account", async () => {
  const api = await import("./api");
  let resolve!: (value: any) => void;
  const changed = vi.fn(); window.addEventListener(api.WALL_RECHECK, changed);
  api.setAssistantContext("A");
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false, json: () => new Promise((done) => { resolve = done; }) })));
  const pending = api.getAssistantSessions();
  await Promise.resolve(); await Promise.resolve();
  api.setAssistantContext("B"); resolve({ code: "account_context_changed" });
  await expect(pending).rejects.toThrow(); expect(changed).not.toHaveBeenCalled();
  window.removeEventListener(api.WALL_RECHECK, changed); api.setAssistantContext();
});

it("refuses dedicated transcript memory before making a shared-memory request", async () => {
  const api = await import("./api"); api.setAssistantContext("A");
  const fetch = vi.fn(async () => ({ ok: true, json: async () => ({ ok: true, session_id: "memory-blocked" }) }));
  vi.stubGlobal("fetch", fetch);
  await api.createAssistantSession("A"); fetch.mockClear();
  expect(await api.savePersonalMemory("private statement", "memory-blocked")).toEqual({ ok: false, error: "assistant_memory_not_enabled" });
  expect(fetch).not.toHaveBeenCalled(); api.setAssistantContext();
});


it("aggregates projects only for the opened canonical conversation, keeping historical own inbox readable", async () => {
  const api = await import("./api"); api.setAssistantContext("canonical-owner");
  const requests: URL[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    const parsed = new URL(url); requests.push(parsed);
    if (parsed.pathname.endsWith("/conversation")) return {ok:true,json:async()=>({ok:true,session_id:"current-assistant"})};
    if (parsed.pathname.endsWith("/sessions")) return {ok:true,json:async()=>({sessions:[{session_id:"historical-assistant",assistant_id:identity.id}]})};
    if (parsed.searchParams.get("session_id") === "historical-assistant" && parsed.searchParams.has("include_owned_projects")) return {ok:false,status:403};
    return {ok:true,json:async()=>({items:[{id:"own-pending",session_id:parsed.searchParams.get("session_id")} ]})};
  }));
  await api.getAssistantSessions(); expect(api.isAssistantSession("historical-assistant")).toBe(true);
  await api.openAssistantConversation("canonical-owner");
  expect(await api.getInbox("historical-assistant","pending",true)).toEqual([{id:"own-pending",session_id:"historical-assistant"}]);
  await api.getInbox("current-assistant","pending",true);
  expect(requests[requests.length - 1].searchParams.get("include_owned_projects")).toBe("true");
  api.setAssistantContext("other-owner");
  await api.getInbox("current-assistant","pending",true);
  expect(requests[requests.length - 1].searchParams.has("include_owned_projects")).toBe(false);
  api.setAssistantContext();
});
