// **历史计划记录**（F-10 ①，Owner 2026-09-27 的口径 #3：内容区一行＝本轮／面板卡＝项目级／
// **最右「计划」面＝历史计划记录**）。
//
// **来源是现成的**：本会话**转录**里历次 `todo_write` 的快照（`items` 里就有；`App.tsx` 早就在用
// **同一条来源**给"本轮"那份 `todo` 取种——`ready` 时 `[...restored].reverse().find(… name === "todo_write" …)`）。
// **不是新表、不是新 API、没有新字段**；也不引入第二份状态：这是**只读投影**。
//
// **局限（如实）**：只覆盖**当前会话已载入的**转录——更早的历史不在客户端手上（要跨会话的历史得另说，
// 本单**不硬造**）。
import type { TodoItem } from "./types";

/** 只取"计划快照"用得上的那几行（转录项的结构面，不与消息渲染耦合）。 */
export interface PlanHistoryItem {
  kind?: string;
  name?: string;
  status?: string;
  args?: { todos?: unknown; items?: unknown } | null;
}

export interface PlanSnapshot {
  /** 这份快照里的待办（顺序即模型给它的顺序）。 */
  todos: TodoItem[];
  done: number;
  total: number;
}

/** 把一条 `todo_write` 的参数规整成 `TodoItem[]`（与 `App.tsx` 的 `normalizeTodos` 同一形状）。 */
function todosOf(args: PlanHistoryItem["args"]): TodoItem[] {
  const raw = args?.todos ?? args?.items;
  if (!Array.isArray(raw)) return [];
  const statuses = new Set(["pending", "in_progress", "done"]);
  return raw.map((entry: any) => {
    if (entry && typeof entry === "object") {
      const status = entry.status === "completed" ? "done" : entry.status;
      return { content: String(entry.content ?? ""), status: statuses.has(status) ? status : "pending" } as TodoItem;
    }
    return { content: String(entry ?? ""), status: "pending" } as TodoItem;
  });
}

/** **历次计划快照**（按转录顺序，最早的在前）。非 `todo_write` 的项一律跳过。 */
export function planHistoryOf(items: readonly PlanHistoryItem[] | undefined): PlanSnapshot[] {
  const out: PlanSnapshot[] = [];
  for (const item of items || []) {
    if (item?.kind !== "tool" || item.name !== "todo_write") continue;
    const todos = todosOf(item.args);
    if (!todos.length) continue;
    out.push({ todos, done: todos.filter((t) => t.status === "done").length, total: todos.length });
  }
  return out;
}
