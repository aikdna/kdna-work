import { afterEach, expect, it, vi } from "vitest";
import { initI18n } from "./i18n";
import { Session, getKdnaAssets, handoffProjectTask, retryProjectTask, runProjectTask } from "./api";

initI18n();

// R3: `api.ts` threw the last-resort English sentences straight at the UI (they only appear when
// the server sent no `error`), so a Chinese reader saw "run project task failed" — and, after the
// project page wraps them, "执行失败：run project task failed". The product's own voice now lives in
// the dictionary (`api.*`); English keeps the original wording. Server-named reasons stay verbatim.
const err = (status: number, body: unknown) =>
  ({ ok: false, status, json: async () => body }) as Response;

afterEach(() => vi.unstubAllGlobals());

class Socket {
  static OPEN = 1;
  readyState = 1;
  send = vi.fn();
  close = vi.fn();
}
const session = (sid = "s1") => {
  vi.stubGlobal("WebSocket", Socket);
  const s = new Session(sid, "", "cowork", { onEvent: vi.fn() });
  return { s, socket: (s as unknown as { ws: Socket }).ws };
};

it("project-task fallbacks speak the product's Chinese", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => err(500, { ok: false })));
  await expect(runProjectTask("p1", "t1")).rejects.toThrow("运行没能开始，服务没有说明原因。");
  await expect(handoffProjectTask("p1", "t1", "m1")).rejects.toThrow("转派没能完成，服务没有说明原因。");
  await expect(retryProjectTask("p1", "t1", true, { attemptSessionId: "p1#m1#t1#attempt", assignee: "m1" })).rejects.toThrow("重试没能开始，服务没有说明原因。");
});

it("a server-named reason is still shown verbatim, not replaced", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => err(400, { ok: false, error: "只有已中断的任务可以确认重新执行" })));
  await expect(retryProjectTask("p1", "t1", true, { attemptSessionId: "p1#m1#t1#attempt", assignee: "m1" })).rejects.toThrow("只有已中断的任务可以确认重新执行");
});

it("permission-mode refusals speak Chinese", () => {
  const { s, socket } = session();
  expect(() => s.setMode("not-a-mode")).toThrow("权限模式无效。");
  socket.readyState = 0;
  expect(() => s.setMode("discuss")).toThrow("断线时不能切换权限模式。");
});

it("an unanswerable prompt refusal speaks Chinese", () => {
  const { s } = session();
  expect(() =>
    s.respondDirectory(true, undefined, undefined, {
      prompt_id: "",
      prompt_kind: "directory",
      session_id: "s1",
    } as never),
  ).toThrow("这项待回应现在答不了。请刷新待回应列表后再试。");
});

it("an unreadable judgment-asset read speaks Chinese", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => err(500, {})));
  await expect(getKdnaAssets()).rejects.toThrow("判断资产暂时读不出来，请稍后重试。");
});
