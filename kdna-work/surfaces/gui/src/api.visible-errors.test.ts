import { afterEach, expect, it, vi } from "vitest";
import i18n, { initI18n } from "./i18n";
import { deleteSession, getArtifacts, getProjectFeedback, readArtifact, removeProvider, resolveInboxItem, revokeSessionGrant } from "./api";

initI18n();

// R3 (指挥 2026-09-26): the remaining `api.ts` fallbacks whose message a screen actually renders.
// Every one used to be English in a zh-first product; `en` keeps the original wording, and a
// server-named reason still wins verbatim. Strings that only feed logs/CLI stay as they are.
const res = (status: number, body: unknown) =>
  ({ ok: status >= 200 && status < 300, status, json: async () => body }) as Response;
const unparseable = (status: number) =>
  ({ ok: status >= 200 && status < 300, status, json: async () => { throw new Error("bad json"); } }) as unknown as Response;

afterEach(() => vi.unstubAllGlobals());

it("the grant guard speaks Chinese and never reaches the network", async () => {
  const fetchSpy = vi.fn();
  vi.stubGlobal("fetch", fetchSpy);
  await expect(revokeSessionGrant("s1", "tool", "")).rejects.toThrow("\u8981\u64a4\u56de\u7684\u6388\u6743\u9879\u65e0\u6548\u3002");
  expect(fetchSpy).not.toHaveBeenCalled();
});

it("an inbox answer refusal speaks Chinese", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => res(500, {})));
  await expect(resolveInboxItem("i1", "allow")).rejects.toThrow(
    "\u8fd9\u9879\u5e94\u7b54\u88ab\u62d2\u7edd\u4e86\uff0c\u8bf7\u5237\u65b0\u5f85\u56de\u5e94\u5217\u8868\u540e\u518d\u8bd5\u3002");
});

it("the artifact reads speak Chinese and keep the HTTP status", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => res(503, {})));
  await expect(getArtifacts("s1")).rejects.toThrow("\u6587\u4ef6\u5217\u8868\u6ca1\u80fd\u8bfb\u51fa\u6765\uff08HTTP 503\uff09\u3002");
  await expect(readArtifact("s1", "a.md")).rejects.toThrow("\u6587\u4ef6\u9884\u89c8\u6ca1\u80fd\u8bfb\u51fa\u6765\uff08HTTP 503\uff09\u3002");
});

it("a project-feedback read speaks Chinese", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => res(500, {})));
  await expect(getProjectFeedback("p1")).rejects.toThrow("\u670d\u52a1\u56de\u4e86 HTTP 500\u3002");
});

it("an unreadable provider reply speaks Chinese", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => unparseable(200)));
  await expect(removeProvider("openai")).resolves.toMatchObject(
    { ok: false, error: "\u670d\u52a1\u6ca1\u6709\u7ed9\u51fa\u53ef\u8bfb\u7684\u56de\u5e94\u3002" });
  vi.stubGlobal("fetch", vi.fn(async () => unparseable(500)));
  await expect(removeProvider("openai")).resolves.toMatchObject(
    { ok: false, error: "\u670d\u52a1\u56de\u4e86 HTTP 500\u3002" });
});

it("a server-named reason still wins verbatim", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => res(400, { ok: false, error: "\u53ea\u6709\u5df2\u4e2d\u65ad\u7684\u4efb\u52a1\u53ef\u4ee5\u786e\u8ba4\u91cd\u65b0\u6267\u884c" })));
  await expect(resolveInboxItem("i1", "allow")).rejects.toThrow("\u53ea\u6709\u5df2\u4e2d\u65ad\u7684\u4efb\u52a1\u53ef\u4ee5\u786e\u8ba4\u91cd\u65b0\u6267\u884c");
});


it("a retained-source deletion keeps the server's readable reason and encodes the session", async () => {
  const reason = "该会话仍被任务补充要求引用，请归档以隐藏并保留来源。";
  const fetchSpy = vi.fn(async (_url: RequestInfo | URL, _init?: RequestInit) => res(409, { ok: false, code: "task_supplement_source_retained", error: reason }));
  vi.stubGlobal("fetch", fetchSpy);
  await expect(deleteSession("source /#A")).resolves.toEqual({ ok: false, error: reason });
  expect(String(fetchSpy.mock.calls[0][0])).toContain("/v1/sessions/source%20%2F%23A");
  expect(fetchSpy.mock.calls[0][1]).toMatchObject({ method: "DELETE" });
});

it.each([
  [500, { ok: true }], [200, { ok: "true" }], [200, null], [200, { ok: true, error: { code: "invalid" } }],
  [409, { ok: false, error: "   " }],
])("deletion fails closed with its own fallback for HTTP %s body %j", async (status, body) => {
  vi.stubGlobal("fetch", vi.fn(async () => res(status as number, body)));
  await expect(deleteSession("s1")).resolves.toEqual({ ok: false, error: i18n.t("shell.deleteFailed") });
});

it("deletion cannot accept a contradictory error and does not leak network or JSON exceptions", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => res(200, { ok: true, error: "Named deletion failure" })));
  await expect(deleteSession("s1")).resolves.toEqual({ ok: false, error: "Named deletion failure" });
  const fallback = i18n.t("shell.deleteFailed");
  vi.stubGlobal("fetch", vi.fn(async () => unparseable(200)));
  await expect(deleteSession("s1")).resolves.toEqual({ ok: false, error: fallback });
  vi.stubGlobal("fetch", vi.fn(async () => { throw new Error("private transport detail must not surface"); }));
  await expect(deleteSession("s1")).resolves.toEqual({ ok: false, error: fallback });
});

it("a normal successful deletion still returns the server result", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => res(200, { ok: true })));
  await expect(deleteSession("s1")).resolves.toEqual({ ok: true });
});
