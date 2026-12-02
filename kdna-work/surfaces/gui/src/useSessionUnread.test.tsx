import {act, cleanup, fireEvent, renderHook} from "@testing-library/react";
import {afterEach, beforeEach, describe, expect, it, vi} from "vitest";
import type {SessionHistory} from "./api";
import type {Item, SessionInfo} from "./types";
import {useSessionUnread} from "./useSessionUnread";

const api = vi.hoisted(() => ({history: vi.fn()}));
vi.mock("./api", () => ({getSessionHistory: api.history}));

type Inputs = Parameters<typeof useSessionUnread>[0];
type Changes = Partial<Omit<Inputs, "scrollRef">>;
const scope = "account/A";
const revision = (count: number, hash = "a") => `${count}:${hash.repeat(64)}`;
const oldRevision = revision(1);
const newRevision = revision(2);
const prefix = (account = scope) => `coworker:reply-reading:${encodeURIComponent(account)}:`;
const receiptKey = (sid = "A", account = scope) => `${prefix(account)}session:${encodeURIComponent(sid)}`;
const replies = (...texts: string[]): Item[] => texts.map(text => ({kind: "assistant", text}));
const renderedReplies = () => replies("earlier reply 1", "latest reply");
const session = (sid = "A", responseRevision: string | null = oldRevision): SessionInfo => ({
  session_id: sid, response_revision: responseRevision, title: sid,
  workspace: "/synthetic", agent: "cowork", model: "synthetic", mode: "ask",
  updated_at: "2026-10-03T00:00:00Z", messages: 1,
});
function snapshot(responseRevision = newRevision, text = "latest reply"): SessionHistory {
  const count = Number(responseRevision.split(":")[0]);
  return {
    response_revision: responseRevision, latest_response: {text, ts: 1},
    messages: Array.from({length: count}, (_, index) => ({
      role: "assistant", content: index === count - 1 ? text : `earlier reply ${index + 1}`,
    })),
  };
}
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((yes, no) => {resolve = yes; reject = no;});
  return {promise, resolve, reject};
}
function seed(sid = "A", seen = oldRevision, account = scope) {
  localStorage.setItem(prefix(account) + "initialized", "1");
  localStorage.setItem(receiptKey(sid, account), seen);
}

let focused: boolean;
let visibility: DocumentVisibilityState;
let frames: Map<number, FrameRequestCallback>;
let ports: HTMLDivElement[];
beforeEach(() => {
  api.history.mockReset();
  // An unspecified HTTP read stays pending: tests must explicitly supply proof.
  api.history.mockImplementation(() => new Promise<SessionHistory>(() => {}));
  const values = new Map<string, string>();
  const storage: Storage = {
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => {values.set(key, String(value));},
    removeItem: key => {values.delete(key);},
    clear: () => values.clear(), key: index => [...values.keys()][index] ?? null,
    get length() {return values.size;},
  };
  vi.stubGlobal("localStorage", storage);
  focused = true; visibility = "visible"; frames = new Map(); ports = [];
  vi.spyOn(document, "hasFocus").mockImplementation(() => focused);
  vi.spyOn(document, "visibilityState", "get").mockImplementation(() => visibility);
  let frameId = 0;
  vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
    frames.set(++frameId, callback); return frameId;
  });
  vi.stubGlobal("cancelAnimationFrame", (id: number) => {frames.delete(id);});
});
afterEach(() => {
  cleanup();
  for (const port of ports) port.remove();
  vi.restoreAllMocks(); vi.unstubAllGlobals();
});

function mount(changes: Changes = {}) {
  const port = document.createElement("div");
  document.body.append(port); ports.push(port);
  const geometry = {height: 1000, viewport: 200, top: 800};
  Object.defineProperties(port, {
    scrollHeight: {get: () => geometry.height}, clientHeight: {get: () => geometry.viewport},
    scrollTop: {get: () => geometry.top, set: (value: number) => {geometry.top = value;}},
  });
  let inputs: Inputs = {
    scope, owner: "connection-A", sessions: [session()], listReady: true,
    sessionId: "A", items: [], visible: false, scrollRef: {current: port}, ...changes,
  };
  const view = renderHook((props: Inputs) => useSessionUnread(props), {initialProps: inputs});
  return {
    ...view, port, geometry,
    update(patch: Changes) {inputs = {...inputs, ...patch}; view.rerender(inputs);},
  };
}
const unread = (view: ReturnType<typeof mount>) => [...view.result.current].sort();
function flushFrames() {
  act(() => {
    const pending = [...frames.values()]; frames.clear();
    for (const callback of pending) callback(16);
  });
}
async function flushPromises() {await act(async () => {await Promise.resolve();});}
async function settle() {await flushPromises(); flushFrames(); await flushPromises();}
function storageEvent(key: string, newValue: string | null) {
  fireEvent(window, new StorageEvent("storage", {key, newValue}));
}

describe("device-local session unread baseline", () => {
  it("waits for the first successful list, seeds its history once, and only flags a later canonical reply", () => {
    const view = mount({listReady: false, sessions: [session("A", newRevision)]});
    expect(unread(view)).toEqual([]);
    expect(localStorage.length).toBe(0);
    view.update({listReady: true});
    expect(unread(view)).toEqual([]);
    expect(localStorage.getItem(receiptKey())).toBe(newRevision);

    view.update({sessions: [{...session("A", newRevision), messages: 50,
      title: "Renamed", updated_at: "2026-10-03T01:00:00Z", liveness: "working", attention: 2}]});
    expect(unread(view)).toEqual([]); // tool activity, title and timestamps are not replies
    view.update({sessions: [session("A", revision(3)), session("B", null)]});
    expect(unread(view)).toEqual(["A"]);
    expect(api.history).not.toHaveBeenCalled();
    expect(localStorage.getItem(receiptKey())).toBe(newRevision);
  });

  it("does not re-baseline after a successful empty list or after a failed refresh", () => {
    const view = mount({sessions: []});
    view.update({sessions: [session("A", oldRevision)]});
    expect(unread(view)).toEqual(["A"]);
    view.update({listReady: false});
    expect(localStorage.getItem(receiptKey())).toBeNull();
    view.update({listReady: true});
    expect(unread(view)).toEqual(["A"]);
  });

  it("treats a changed canonical digest as unread even when the response count is unchanged", async () => {
    seed("A", newRevision);
    const amended = revision(2, "b");
    const view = mount({sessions: [session("A", amended)]});
    expect(unread(view)).toEqual(["A"]);
    api.history.mockResolvedValue(snapshot(amended, "amended reply"));
    view.update({items: replies("earlier reply 1", "amended reply"), visible: true});
    await settle(); expect(unread(view)).toEqual([]);
    expect(localStorage.getItem(receiptKey())).toBe(amended);
  });

  it("waits for a revision-aware list before seeding history from an older server", () => {
    const legacy = session("A", null);
    delete legacy.response_revision;
    const view = mount({sessions: [legacy, session("B", null)]});
    expect(unread(view)).toEqual([]);
    expect(localStorage.length).toBe(0); // undefined is unknown; explicit null is no reply
    view.update({sessions: [session("A", newRevision), session("B", null)]});
    expect(unread(view)).toEqual([]);
    expect(localStorage.getItem(receiptKey())).toBe(newRevision);
    view.update({sessions: [session("A", revision(3)), session("B", null)]});
    expect(unread(view)).toEqual(["A"]);
  });

  it("does not initialize an unknown account and keeps account and session storage keys distinct", () => {
    const view = mount({scope: null, sessions: [session("initialized", newRevision)]});
    expect(localStorage.length).toBe(0);
    view.update({scope, sessionId: "initialized"});
    expect(localStorage.getItem(prefix() + "initialized")).toBe("1");
    expect(localStorage.getItem(receiptKey("initialized"))).toBe(newRevision);
    view.update({sessions: [session("initialized", revision(3))]});
    expect(unread(view)).toEqual(["initialized"]);
    view.update({scope: "account%2FA"});
    expect(unread(view)).toEqual([]);
    view.update({scope});
    expect(unread(view)).toEqual(["initialized"]);
  });

  it("persists the exact read revision across remounts while keeping a later reply unread", async () => {
    seed(); api.history.mockResolvedValue(snapshot());
    const first = mount({sessions: [session("A", newRevision)], items: renderedReplies(), visible: true});
    await settle();
    expect(unread(first)).toEqual([]);
    expect(localStorage.getItem(receiptKey())).toBe(newRevision);
    first.unmount(); api.history.mockClear();

    const reopened = mount({sessions: [session("A", newRevision)]});
    expect(unread(reopened)).toEqual([]);
    reopened.update({sessions: [session("A", revision(3))]});
    expect(unread(reopened)).toEqual(["A"]);
    expect(api.history).not.toHaveBeenCalled();
  });

  it("remains usable in memory when browser storage is unavailable", async () => {
    vi.spyOn(localStorage, "getItem").mockImplementation(() => {throw new Error("storage denied");});
    vi.spyOn(localStorage, "setItem").mockImplementation(() => {throw new Error("storage denied");});
    const view = mount();
    expect(unread(view)).toEqual([]);
    view.update({sessions: [session("A", newRevision)]});
    expect(unread(view)).toEqual(["A"]);
    api.history.mockResolvedValue(snapshot());
    view.update({items: renderedReplies(), visible: true});
    await settle();
    expect(unread(view)).toEqual([]);
    view.update({sessions: [session("A", revision(3))], visible: false});
    expect(unread(view)).toEqual(["A"]);
  });
});

describe("visible canonical reply proof", () => {
  it("waits for matching history and actual rendered replies before marking at the bottom", async () => {
    seed(); const pending = deferred<SessionHistory>(); api.history.mockReturnValue(pending.promise);
    const view = mount({sessions: [session("A", newRevision)], items: renderedReplies(), visible: true});
    flushFrames();
    expect(unread(view)).toEqual(["A"]);
    expect(localStorage.getItem(receiptKey())).toBe(oldRevision);
    await act(async () => pending.resolve(snapshot())); await settle();
    expect(unread(view)).toEqual([]);
    expect(localStorage.getItem(receiptKey())).toBe(newRevision);
  });

  it.each([
    ["an older revision", snapshot(oldRevision)],
    ["a different digest at the same ordinal", snapshot(revision(2, "b"))],
    ["no canonical reply", {...snapshot(), latest_response: null}],
  ])("keeps the marker when GET returns %s", async (_label, response) => {
    seed(); api.history.mockResolvedValue(response);
    const view = mount({sessions: [session("A", newRevision)], items: renderedReplies(), visible: true});
    await settle(); fireEvent.scroll(view.port); flushFrames();
    expect(unread(view)).toEqual(["A"]);
    expect(localStorage.getItem(receiptKey())).toBe(oldRevision);
  });

  it("requires both the assistant ordinal and exact final text, ignoring non-reply transcript entries", async () => {
    seed(); api.history.mockResolvedValue(snapshot());
    const view = mount({sessions: [session("A", newRevision)], visible: true, items: replies("latest reply")});
    await settle(); expect(unread(view)).toEqual(["A"]); // same final text, incomplete history
    view.update({items: replies("earlier reply 1", "latest reply", "latest reply")});
    await settle(); expect(unread(view)).toEqual(["A"]); // duplicate/optimistic assistant row
    view.update({items: replies("earlier reply 1", "latest reply still streaming")});
    await settle(); expect(unread(view)).toEqual(["A"]);
    view.update({items: [
      ...renderedReplies(), {kind: "assistant", text: "  "},
      {kind: "tool", id: "t", name: "synthetic", args: {}, status: "done"},
      {kind: "notice", tone: "info", text: "Tool finished"}, {kind: "user", text: "A draft action"},
    ]});
    await settle(); expect(unread(view)).toEqual([]);
  });

  it("does not count an off-bottom or zero-size port as read and can mark on a later scroll", async () => {
    seed(); api.history.mockResolvedValue(snapshot());
    const view = mount({sessions: [session("A", newRevision)], items: renderedReplies(), visible: true});
    view.geometry.top = 300;
    await settle(); expect(unread(view)).toEqual(["A"]);
    view.geometry.top = 1000; view.geometry.viewport = 0;
    fireEvent.scroll(view.port); expect(unread(view)).toEqual(["A"]);
    view.geometry.viewport = 200; view.geometry.top = 800;
    fireEvent.scroll(view.port); expect(unread(view)).toEqual([]);
  });

  it("does not request or mark a hidden surface until it becomes visible and its proof succeeds", async () => {
    seed(); const pending = deferred<SessionHistory>(); api.history.mockReturnValue(pending.promise);
    const view = mount({sessions: [session("A", newRevision)], items: renderedReplies()});
    await settle(); fireEvent.scroll(view.port);
    expect(api.history).not.toHaveBeenCalled(); expect(unread(view)).toEqual(["A"]);
    view.update({visible: true}); await settle(); expect(unread(view)).toEqual(["A"]);
    await act(async () => pending.resolve(snapshot())); await settle();
    expect(unread(view)).toEqual([]);
  });

  it.each(["hidden", "blurred"])("waits for a foreground window when initially %s", async state => {
    seed(); api.history.mockResolvedValue(snapshot());
    if (state === "hidden") visibility = "hidden"; else focused = false;
    const view = mount({sessions: [session("A", newRevision)], items: renderedReplies(), visible: true});
    await settle(); expect(api.history).not.toHaveBeenCalled(); expect(unread(view)).toEqual(["A"]);
    visibility = "visible"; focused = true;
    if (state === "hidden") fireEvent(document, new Event("visibilitychange"));
    else fireEvent(window, new Event("focus"));
    await settle(); expect(unread(view)).toEqual([]);
  });

  it("checks focus again at paint time instead of consuming proof while the window is backgrounded", async () => {
    seed(); api.history.mockResolvedValue(snapshot());
    const view = mount({sessions: [session("A", newRevision)], items: renderedReplies(), visible: true});
    await flushPromises(); focused = false; flushFrames(); fireEvent.scroll(view.port);
    expect(unread(view)).toEqual(["A"]);
    expect(localStorage.getItem(receiptKey())).toBe(oldRevision);
    fireEvent(window, new Event("blur"));
    const fresh = deferred<SessionHistory>(); api.history.mockReturnValue(fresh.promise);
    focused = true; fireEvent(window, new Event("focus"));
    await settle(); expect(unread(view)).toEqual(["A"]);
    await act(async () => fresh.resolve(snapshot())); await settle();
    expect(unread(view)).toEqual([]);
  });

  it("keeps a failed GET unread and only clears after a later successful foreground retry", async () => {
    seed(); api.history.mockRejectedValueOnce(new Error("offline"));
    const view = mount({sessions: [session("A", newRevision)], items: renderedReplies(), visible: true});
    await settle(); expect(unread(view)).toEqual(["A"]);
    expect(localStorage.getItem(receiptKey())).toBe(oldRevision);
    api.history.mockResolvedValue(snapshot()); fireEvent(window, new Event("focus"));
    await settle(); expect(unread(view)).toEqual([]);
  });
});

describe("navigation, connection and response races", () => {
  it("ignores a late A response after selecting B even when both have the same revision and text", async () => {
    seed("A"); seed("B"); const a = deferred<SessionHistory>(), b = deferred<SessionHistory>();
    api.history.mockImplementation((sid: string) => sid === "A" ? a.promise : b.promise);
    const view = mount({sessions: [session("A", newRevision), session("B", newRevision)],
      items: renderedReplies(), visible: true});
    view.update({sessionId: "B"});
    await act(async () => a.resolve(snapshot())); await settle();
    expect(unread(view)).toEqual(["A", "B"]);
    await act(async () => b.resolve(snapshot())); await settle();
    expect(unread(view)).toEqual(["A"]);
    expect(localStorage.getItem(receiptKey("A"))).toBe(oldRevision);
    expect(localStorage.getItem(receiptKey("B"))).toBe(newRevision);
  });

  it.each(["account", "connection"])("retires a pending proof when the %s changes but SID and content do not", async boundary => {
    seed(); seed("A", oldRevision, "other-account");
    const old = deferred<SessionHistory>(), fresh = deferred<SessionHistory>();
    api.history.mockReturnValueOnce(old.promise).mockReturnValue(fresh.promise);
    const view = mount({sessions: [session("A", newRevision)], items: renderedReplies(), visible: true});
    view.update(boundary === "account" ? {scope: "other-account"} : {owner: "connection-B"});
    await act(async () => old.resolve(snapshot())); await settle();
    expect(unread(view)).toEqual(["A"]);
    expect(localStorage.getItem(receiptKey())).toBe(oldRevision);
    expect(localStorage.getItem(receiptKey("A", "other-account"))).toBe(oldRevision);
    await act(async () => fresh.resolve(snapshot())); await settle();
    expect(unread(view)).toEqual([]);
    if (boundary === "account") expect(localStorage.getItem(receiptKey())).toBe(oldRevision);
  });

  it("does not let an older successful revision clear a reply that arrived during the GET", async () => {
    seed(); const old = deferred<SessionHistory>(), fresh = deferred<SessionHistory>();
    api.history.mockReturnValueOnce(old.promise).mockReturnValue(fresh.promise);
    const view = mount({sessions: [session("A", newRevision)], items: renderedReplies(), visible: true});
    view.update({sessions: [session("A", revision(3))], items: replies("earlier reply 1", "latest reply", "newest reply")});
    await act(async () => old.resolve(snapshot())); await settle();
    expect(unread(view)).toEqual(["A"]);
    expect(localStorage.getItem(receiptKey())).toBe(oldRevision);
    await act(async () => fresh.resolve(snapshot(revision(3), "newest reply"))); await settle();
    expect(unread(view)).toEqual([]);
    expect(localStorage.getItem(receiptKey())).toBe(revision(3));
  });

  it.each(["navigation", "hidden surface", "account"])("cannot reuse a completed proof after %s when the new read fails", async boundary => {
    seed(); seed("A", oldRevision, "other-account"); api.history.mockResolvedValueOnce(snapshot());
    const view = mount({sessions: [session("A", newRevision)], items: renderedReplies(), visible: true});
    view.geometry.top = 100;
    await settle(); expect(unread(view)).toEqual(["A"]); // GET completed; user has not read the end
    const fresh = deferred<SessionHistory>(); api.history.mockReturnValue(fresh.promise);
    if (boundary === "navigation") {
      view.update({sessionId: "B", items: []});
      view.update({sessionId: "A", items: renderedReplies()});
    } else if (boundary === "hidden surface") {
      view.update({visible: false}); view.update({visible: true});
    } else {
      view.update({scope: "other-account"}); // owner/SID/revision intentionally remain identical
    }
    view.geometry.top = 800;
    await settle(); fireEvent.scroll(view.port);
    expect(unread(view)).toEqual(["A"]);
    await act(async () => fresh.reject(new Error("new read failed"))); await settle();
    fireEvent.scroll(view.port); expect(unread(view)).toEqual(["A"]);
    expect(localStorage.getItem(receiptKey())).toBe(oldRevision);
    expect(localStorage.getItem(receiptKey("A", "other-account"))).toBe(oldRevision);
  });

  it("retires pending proof and scroll/paint work on unmount", async () => {
    seed(); const pending = deferred<SessionHistory>(); api.history.mockReturnValue(pending.promise);
    const view = mount({sessions: [session("A", newRevision)], items: renderedReplies(), visible: true});
    view.unmount(); await act(async () => pending.resolve(snapshot())); await settle();
    fireEvent.scroll(view.port);
    expect(localStorage.getItem(receiptKey())).toBe(oldRevision);
    expect(frames.size).toBe(0);
  });

  it("cancels an already-scheduled read mark when unmounted before paint", async () => {
    seed(); api.history.mockResolvedValue(snapshot());
    const view = mount({sessions: [session("A", newRevision)], items: renderedReplies(), visible: true});
    await flushPromises();
    expect(frames.size).toBeGreaterThan(0);
    view.unmount(); flushFrames(); fireEvent.scroll(view.port);
    expect(localStorage.getItem(receiptKey())).toBe(oldRevision);
    expect(frames.size).toBe(0);
  });
});

describe("other windows and persisted receipt ordering", () => {
  it("adopts another window's actual read receipt only in the matching account", async () => {
    seed(); const view = mount({sessions: [session("A", newRevision)]});
    localStorage.setItem(receiptKey("A", "other-account"), newRevision);
    storageEvent(receiptKey("A", "other-account"), newRevision);
    expect(unread(view)).toEqual(["A"]);
    localStorage.setItem(receiptKey(), newRevision); storageEvent(receiptKey(), newRevision);
    await settle(); expect(unread(view)).toEqual([]);
    expect(api.history).not.toHaveBeenCalled();
  });

  it("never overwrites a newer receipt when this window finishes reading an older response", async () => {
    seed(); api.history.mockResolvedValue(snapshot());
    const view = mount({sessions: [session("A", newRevision)], items: renderedReplies(), visible: true});
    view.geometry.top = 100; await settle(); expect(unread(view)).toEqual(["A"]);
    // Another window reads revision 3 before its storage event reaches this window.
    localStorage.setItem(receiptKey(), revision(3));
    view.geometry.top = 800; fireEvent.scroll(view.port);
    expect(localStorage.getItem(receiptKey())).toBe(revision(3));
    expect(unread(view)).toEqual([]);
    view.update({sessions: [session("A", revision(3))], visible: false});
    expect(unread(view)).toEqual([]);
    storageEvent(receiptKey(), oldRevision); // delayed event payload must not replace actual storage
    expect(localStorage.getItem(receiptKey())).toBe(revision(3));
    expect(unread(view)).toEqual([]);
  });
});
