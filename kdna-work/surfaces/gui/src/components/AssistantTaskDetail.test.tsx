import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import type { DispatchedTask } from "../api";
import { initI18n } from "../i18n";
import { AssistantTaskDetail } from "./AssistantTaskDetail";

initI18n();
afterEach(cleanup);
const task = {task_id:"task",text:"整理读书会提纲",state:"answered",source:"desktop",result:"已整理的提纲",delivery_pending:false,delivery_retired:false} as DispatchedTask;

it("omits empty recipient labels and leading separators while keeping standalone identity and result", () => {
  const view = render(<AssistantTaskDetail task={task} onCancel={vi.fn()}/>);
  expect(screen.getByText(task.text)).toBeTruthy();
  expect(screen.getByText("已完成")).toBeTruthy();
  expect(screen.getByText(task.result!)).toBeTruthy();
  expect(view.container.querySelector(".phone-task-provenance")?.textContent).toBe("本机");
  expect(view.container.textContent).not.toContain("接收端：");
});

it("uses the task's original named recipient ahead of an optional currently known device label", () => {
  const owned = {...task,assistant_task:{task_id:"task",assistant_name:"向北",source:"desktop",recipient_name:"原接收手机"}} as DispatchedTask;
  const view = render(<AssistantTaskDetail task={owned} recipientName="另一设备名称" summaryShown onCancel={vi.fn()}/>);
  expect(view.container.querySelector(".phone-task-provenance")?.textContent).toBe("向北 · 本机 · 接收端：原接收手机");
  expect(view.container.textContent).not.toContain("另一设备名称");
  expect(screen.queryByText(task.text)).toBeNull();
  expect(screen.queryByText("已完成")).toBeNull();
  expect(view.container.querySelector("p")?.textContent).toBe(task.result);
});
