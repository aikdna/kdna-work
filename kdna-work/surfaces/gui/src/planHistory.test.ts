// **F-10 ①（2026-09-27）**：最右「计划」面读**历史计划记录**——来源＝本会话转录里历次 `todo_write`
// 快照（`src/planHistory.ts` 的只读投影）。这里钉住这条投影的形状：**只取 todo_write**、按转录顺序、
// 每份自带 `done/total`；空参数／非工具项一律跳过。
import { describe, expect, it } from "vitest";
import { planHistoryOf } from "./planHistory";

describe("planHistoryOf：历史计划记录（只读投影）", () => {
  it("历次 `todo_write` 各成一份快照（按转录顺序），并给出各自的 done/total", () => {
    const history = planHistoryOf([
      { kind: "user" },
      { kind: "tool", name: "todo_write", args: { todos: [
        { content: "写第一章", status: "pending" }, { content: "写第二章", status: "pending" }] } },
      { kind: "tool", name: "read_file", args: {} },                       // 不是计划 ⇒ 跳过
      { kind: "tool", name: "todo_write", args: { todos: [
        { content: "写第一章", status: "done" }, { content: "写第二章", status: "in_progress" }] } },
    ]);
    expect(history).toHaveLength(2);
    expect(history[0]).toMatchObject({ done: 0, total: 2 });
    expect(history[1]).toMatchObject({ done: 1, total: 2 });
    expect(history[1].todos[1]).toEqual({ content: "写第二章", status: "in_progress" });
  });

  it("**负向**：拿不到计划就没有历史（空表不编）——非 `todo_write`／空参数都不算", () => {
    expect(planHistoryOf([])).toEqual([]);
    expect(planHistoryOf([{ kind: "tool", name: "todo_write", args: {} }])).toEqual([]);
    expect(planHistoryOf([{ kind: "assistant" }, { kind: "tool", name: "shell" }])).toEqual([]);
  });
});
