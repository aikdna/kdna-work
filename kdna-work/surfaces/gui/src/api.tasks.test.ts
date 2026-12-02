// 阶段 10 (D36): the dispatched-task client surface. These pin the contract with the server --
// the URLs, the methods, and the fact that a refusal keeps the server's own code instead of being
// flattened into "something went wrong".
import { afterEach, describe, expect, it, vi } from "vitest";
import { cancelTask, createTask, getTaskDetail, getTasks, takeoverTask } from "./api";

type Call = { url: string; method: string; body: unknown };

function stub(responses: { ok?: boolean; body: unknown }[]) {
  const calls: Call[] = [];
  let i = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({
        url,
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

describe("the dispatched-task endpoints", () => {
  it("reads the list and keeps every field the surface renders", async () => {
    stub([
      {
        body: {
          ok: true,
          tasks: [
            {
              task_id: "t0123456789ab",
              item_id: "task:t0123456789ab",
              session_id: "__task__t0123456789ab",
              text: "整理今天的待办",
              state: "taken_over",
              source: "mobile",
              source_label: "单位里的手机",
              device_id: "d1",
              device_name: "单位里的手机",
              created_at: "2026-09-19T08:00:00+00:00",
              started_at: "2026-09-19T08:00:01+00:00",
              finished_at: "2026-09-19T08:00:05+00:00",
              result: "",
              error: "",
              failure_kind: "",
              attempts: 1,
              handled_by: "desktop",
              handled_at: "2026-09-19T08:00:05+00:00",
              answered_by: "",
              answered_via: "",
            },
          ],
          counts: { taken_over: 1 },
          pending: [],
          running: [],
          max_judgment_ids: 3,
        },
      },
    ]);
    const snap = await getTasks();
    expect(snap.tasks[0].state).toBe("taken_over");
    expect(snap.tasks[0].source).toBe("mobile");
    expect(snap.tasks[0].source_label).toBe("单位里的手机");
    expect(snap.counts).toEqual({ taken_over: 1 });
    expect(snap.max_judgment_ids).toBe(3);
  });

  it.each([undefined, null, 0, -1, 1.5, "3"])("falls back to one judgment for a server capability of %s", async max_judgment_ids => {
    stub([{ body: { ok: true, max_judgment_ids } }]);
    expect((await getTasks()).max_judgment_ids).toBe(1);
  });

  it("dispatches one sentence to POST /v1/tasks and keeps a refusal's code", async () => {
    const calls = stub([{ ok: false, body: { ok: false, code: "malformed_frame", error: "空的" } }]);
    const refused = await createTask("   ");
    expect(calls[0]).toEqual({ url: expect.stringContaining("/v1/tasks"), method: "POST", body: { text: "   " } });
    expect(refused.ok).toBe(false);
    expect(refused.code).toBe("malformed_frame");
  });

  it("passes an explicit selection or none, and never invents one", async () => {
    const calls = stub([
      { body: { ok: true, task: { task_id: "t1" } } },
      { body: { ok: true, task: { task_id: "t2" } } },
    ]);
    const selection = { asset_id: "asset:work:a", asset_version: "1.0.0", judgment_ids: ["opening"] };
    await createTask("做一件事", selection);
    await createTask("做另一件事", "none");
    expect(calls[0].body).toEqual({ text: "做一件事", selection });
    expect(calls[1].body).toEqual({ text: "做另一件事", selection: "none" });
  });

  it("reads one task's detail by id", async () => {
    const calls = stub([{ body: { ok: true, task: { task_id: "t1", judgment: { mode: "selected" } } } }]);
    const detail = await getTaskDetail("t1");
    expect(calls[0].url).toContain("/v1/tasks/t1");
    expect(calls[0].method).toBe("GET");
    expect(detail.task?.judgment.mode).toBe("selected");
  });

  it("takes over and cancels by task id, never by index or title", async () => {
    const calls = stub([
      { body: { ok: true, changed: true, stopped: true, task: { task_id: "t0123456789ab" } } },
      { body: { ok: true, changed: false, stopped: false, task: { task_id: "t0123456789ab" } } },
    ]);
    const taken = await takeoverTask("t0123456789ab");
    const dropped = await cancelTask("t0123456789ab");
    expect(calls[0].url).toContain("/v1/tasks/t0123456789ab/takeover");
    expect(calls[0].method).toBe("POST");
    expect(calls[1].url).toContain("/v1/tasks/t0123456789ab/cancel");
    expect(taken.changed).toBe(true);
    // "already settled" is a *successful* call that changed nothing -- the state is the answer.
    expect(dropped.ok).toBe(true);
    expect(dropped.changed).toBe(false);
  });
});
