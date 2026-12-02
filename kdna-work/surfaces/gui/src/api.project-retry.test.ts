// 显式恢复的客户端契约：POST /v1/projects/{id}/tasks/{id}/retry 携带用户确认及已观察身份，
// 不把"重试"当成"直接执行"；后端拒绝/断网必须保持服务端的代码与文案，不压平成
// 一句「出错了」。UI 侧的确认/防重复在 ProjectsRail.test.tsx。
import { afterEach, describe, expect, it, vi } from "vitest";
import { retryProjectTask, revealArtifact } from "./api";

type Call = { url: string; method: string; body: unknown };
const observed = { attemptSessionId: "pf17a9fa0df44#j-script#t-i1#old", assignee: "j-script" };

function stub(responses: { ok?: boolean; body: unknown }[]) {
  const calls: Call[] = [];
  let i = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({
        url: String(url),
        method: (init?.method || "GET").toUpperCase(),
        body: init?.body ? JSON.parse(String(init.body)) : undefined,
      });
      const next = responses[Math.min(i, responses.length - 1)];
      i += 1;
      return { ok: next.ok ?? true, status: next.ok === false ? 400 : 200, json: async () => next.body } as Response;
    }),
  );
  return calls;
}

afterEach(() => vi.unstubAllGlobals());

describe("the project task retry endpoint", () => {
  it.each([undefined, { attemptSessionId: null, assignee: "j-script" },
    { attemptSessionId: "s1", assignee: "" }, { attemptSessionId: "s1", assignee: 7 }])(
    "refuses missing or malformed observations before sending: %j", async value => {
      const calls = stub([{ body: { ok: true, run_once: false } }]);
      await expect(retryProjectTask("p1", "t1", true, value as never)).rejects.toThrow();
      expect(calls).toHaveLength(0);
    });
  it("sends an explicit empty SID for a task with no runs", async () => {
    const calls = stub([{ body: { ok: true, run_once: false } }]);
    await retryProjectTask("p1", "t1", true, { attemptSessionId: "", assignee: "j-script" });
    expect(calls[0].body).toMatchObject({ expected_attempt: "", expected_assignee: "j-script" });
  });
  it("确认后只发一次 POST，携带 decided_by=user 与 acknowledge_possible_side_effects=true", async () => {
    const calls = stub([
      { body: { ok: true, run_once: false, task: { id: "t-i1", status: "queued" } } },
    ]);
    const result = await retryProjectTask("pf17a9fa0df44", "t-i1", true, observed);
    expect(calls).toHaveLength(1);
    expect(calls[0].method).toBe("POST");
    expect(calls[0].url).toContain("/v1/projects/pf17a9fa0df44/tasks/t-i1/retry");
    expect(calls[0].body).toEqual({
      decided_by: "user",
      acknowledge_possible_side_effects: true,
      expected_attempt: observed.attemptSessionId,
      expected_assignee: observed.assignee,
    });
    expect(result.ok).toBe(true);
    expect(result.run_once).toBe(false); // 只放回队列，不在这里执行
  });

  it("后端拒绝（如非中断状态/归档）时原样抛出服务端文案", async () => {
    const calls = stub([
      { ok: false, body: { ok: false, error: "只有已中断的任务可以确认重新执行" } },
    ]);
    await expect(retryProjectTask("pf17a9fa0df44", "t-i1", true, observed)).rejects.toThrow(
      "只有已中断的任务可以确认重新执行",
    );
    expect(calls).toHaveLength(1);
  });

  it("网络错误如实抛出，不吞", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new Error("fetch failed");
      }),
    );
    await expect(retryProjectTask("pf17a9fa0df44", "t-i1", true, observed)).rejects.toThrow("fetch failed");
  });
});

describe("揭示 revealArtifact 的真实 resolve 形态（窄集成：真实函数 + 真实 fetch）", () => {
  // 后端 app.py:1168 / manager.py:2356：失效路径等业务拒绝返回 HTTP200 + {ok:false,error}，
  // 不抛异常。UI 的 mock（ProjectsRail.test.tsx 的 mockResolvedValueOnce({ok:false,…})）必须
  // 建模的是这个真实合约，而不是理想化的 reject——这里用真实函数钉住它。
  it("HTTP200 + {ok:false,error} 正常 resolve，带具名原因（不抛错）", async () => {
    const body = {
      ok: false,
      error: "This isn't in the conversation's folder anymore — it may have been moved or deleted.",
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({ ok: true, status: 200, json: async () => body }) as Response),
    );
    const result = await revealArtifact("s-gone", "/tmp/course/.project-artifacts/p/x-v1.md", "open");
    expect(result).toEqual(body);
  });

  it("断网/传输异常走 reject 路径（UI 的异常分支对应这个形态）", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new Error("fetch failed");
      }),
    );
    await expect(revealArtifact("s-gone", "/p/x.md", "open")).rejects.toThrow("fetch failed");
  });
});