import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { AuditView } from "./AuditView";
import { initI18n } from "../i18n";
import type { AuditEvent } from "../api";

const api = vi.hoisted(() => ({ getAudit: vi.fn() }));
vi.mock("../api", async (original) => ({ ...await original<typeof import("../api")>(), ...api }));
initI18n(); // zh default — the product's primary voice

function event(extra: Partial<AuditEvent> = {}): AuditEvent {
  return {
    id: 1, timestamp: "2026-09-26T00:00:00Z", session_id: "s1", agent: "cowork",
    workspace: "", connector: "", tool: "delegate_project_task", stage: "approval_requested",
    status: "", approval: "", args: {}, result_preview: "", reason: "", resource: "",
    ...extra,
  };
}

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it("the audit row speaks the product language, not the raw engine sentence", async () => {
  // 审计面（R3-a 同族，读于 1f18c192）：`engine.py:1419` 把 `decision.reason` 写进审计行，
  // `AuditView.tsx:102` 过去逐字渲染它 —— 于是 `permissions.py:408` 的
  // "new project scope needs your approval" 在**审计面**仍是英文，而同一句在**审批卡**上早已
  // 经 `engineReason()` 变中文（`ApprovalCard.tsx`）。审计行必须说同一套话。
  api.getAudit.mockResolvedValue([event({ reason: "new project scope needs your approval" })]);
  render(<AuditView />);
  await screen.findByText(/需要你决定/);
  expect(document.body.textContent).not.toContain("new project scope needs your approval");
  expect(document.body.textContent).toContain("需要你决定");
});

it("an unmapped engine reason stays verbatim (never invent a meaning)", async () => {
  api.getAudit.mockResolvedValue([event({ reason: "path is not in a writable directory: /x" })]);
  render(<AuditView />);
  await screen.findByText(/path is not in a writable directory/);
  expect(document.body.textContent).toContain("path is not in a writable directory: /x");
});

it("localizes known event stages and statuses without calling a failed finished event successful", async () => {
  api.getAudit.mockResolvedValue([
    event({ id: 1, tool: "read_file", connector: "files", stage: "done", status: "" }),
    event({ id: 2, tool: "write_file", stage: "finished", status: "error", approval: "approved" }),
    event({ id: 3, tool: "run_shell", stage: "approval_requested" }),
  ]);
  render(<AuditView />);
  await screen.findByText(/files · 已完成/);
  expect(screen.getByText(/工具 · 已结束/)).toBeTruthy();
  expect(screen.getByText(/会话 s1 · 已批准 · 失败/)).toBeTruthy();
  expect(screen.getByText(/工具 · 等待审批/)).toBeTruthy();
  expect(document.body.textContent).not.toContain("approval_requested");
});

it("keeps unknown stage, status and approval values verbatim", async () => {
  api.getAudit.mockResolvedValue([event({
    stage: "vendor_custom_stage", status: "provider_custom_status", approval: "future_approval",
  })]);
  render(<AuditView />);
  await screen.findByText(/vendor_custom_stage/);
  expect(screen.getByText(/future_approval · provider_custom_status/)).toBeTruthy();
});

it("names the known review breaker states without treating a pause as approval", async () => {
  api.getAudit.mockResolvedValue([
    event({ id: 1, tool: "", stage: "review_breaker", status: "paused" }),
    event({ id: 2, tool: "", stage: "review_breaker", status: "resumed", reason: "resumed" }),
    event({ id: 3, tool: "", stage: "review_breaker", status: "human_decision", reason: "human_decision" }),
  ]);
  render(<AuditView />);
  await screen.findAllByText(/独立评审状态/);
  expect(screen.getByText(/会话 s1 · 已暂停/)).toBeTruthy();
  expect(screen.getByText(/会话 s1 · 已恢复/)).toBeTruthy();
  expect(screen.getByText(/会话 s1 · 已由人决定/)).toBeTruthy();
  expect(document.body.textContent).not.toContain("review_breaker");
  expect(document.body.textContent).not.toContain("human_decision");
  expect(document.body.textContent).not.toContain("resumed");
  expect(document.body.textContent).not.toContain("已批准");
});
