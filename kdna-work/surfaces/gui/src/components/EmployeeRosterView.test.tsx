import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { EmployeeRosterView } from "./EmployeeRosterView";
import { initI18n } from "../i18n";

initI18n(); // zh default so t() resolves real strings

// 阶段 1 ② roster. The honesty rules this pins:
//   · an empty roster reads as empty AND names the CLI command that creates one;
//   · an unreachable endpoint reads as an error, never as an empty roster;
//   · the row/panel distinguish a PINNED model from a persona recommendation;
//   · the surface offers NO write control (creating/editing is still the CLI's job).

function stubFetch(routes: { match: string; json: any; ok?: boolean; status?: number }[]) {
  const fn = vi.fn(async (url: string) => {
    const u = String(url);
    for (const r of routes) {
      if (u.includes(r.match)) {
        return {
          ok: r.ok ?? true,
          status: r.status ?? 200,
          json: async () => r.json,
        } as Response;
      }
    }
    return { ok: true, status: 200, json: async () => ({}) } as Response;
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const EMPLOYEE = {
  id: "ops-desk",
  name: "Ops Desk",
  persona: "ops",
  role: "Operate and investigate",
  role_title: "Operate and investigate",
  icon: "wrench",
  source: "explicit" as const,
  enabled: true,
  archived: false,
  workspace: "/Users/test/ops",
  extra_roots: [],
  model: {
    model: "anthropic:claude-opus-4-8",
    source: "pinned",
    ok: true,
    pinned: "anthropic:claude-opus-4-8",
    fallback_policy: "strict",
    problems: [],
    warnings: [],
  },
  recommended_models: ["openai:gpt-5.5"],
  mode: { value: "plan", source: "employee" },
  tools: { value: ["files", "shell"], source: "persona" },
  channels: [{ channel: "slack", target: "C0EXAMPLE", inbox: "ops" }],
  memory_namespace: "employee:ops-desk",
  skills: { value: [], source: "none" },
  routines: ["task-brief"],
  work_hours: { enabled: false, timezone: "local", paused: false, windows: [] },
  budget: { max_tokens: null, max_calls: 20, window: "day", on_exceed: "warn" },
  owner: "ling",
  problems: [],
  attention: 1,
  liveness: "working" as const,
  sessions: 1,
};

const DETAIL = {
  ok: true,
  readonly: true,
  employee: EMPLOYEE,
  routines: [
    {
      id: "task-brief",
      title: "Morning brief",
      employee: "ops-desk",
      agent: "ops",
      enabled: true,
      schedule: "每天 09:00",
      schedule_kind: "cron",
      triggers: ["schedule"],
      next_run_iso: "2026-09-19 09:00:00 CST",
      last_run_iso: "2026-09-18 09:00:00 CST",
      last_status: "error",
      run_count: 3,
      state: "failing",
      consecutive_failures: 2,
      last_failure_kind: "auth",
      last_failure_label: "鉴权失败",
      last_failure_advice: "重新连接该 provider",
      last_failure: {
        run_id: "run-3",
        status: "error",
        trigger: "schedule",
        started: "2026-09-18 09:00:00 CST",
        error: "401 unauthorized",
        failure_kind: "auth",
        failure_label: "鉴权失败",
        failure_advice: "重新连接该 provider",
        delivered_to: [],
        undelivered: [],
      },
      last_success: null,
      newest_run: {
        run_id: "run-3",
        status: "error",
        trigger: "schedule",
        started: "2026-09-18 09:00:00 CST",
        error: "401 unauthorized",
        failure_kind: "auth",
        failure_label: "鉴权失败",
        failure_advice: "重新连接该 provider",
        delivered_to: [],
        undelivered: [],
      },
      awaiting_confirmation: false,
      degraded_reason: "",
      delivery_inbox: "ops",
      notify_target: "slack:C0EXAMPLE",
    },
  ],
  attention_items: [
    {
      id: "item-9",
      kind: "approval",
      title: "Run `send_message`?",
      state: "pending",
      inbox: "ops",
      visibility: "inbox",
      created_at: "2026-09-18T01:00:00Z",
      session_id: "sess-1",
      session_title: "Ops session",
    },
  ],
};

describe("EmployeeRosterView", () => {
  it("offers creation for an empty roster with CLI setup available inside the form", async () => {
    stubFetch([{ match: "/v1/employees", json: { ok: true, count: 0, employees: [] } }]);
    render(<EmployeeRosterView onOpenInbox={vi.fn()} />);
    const empty = await screen.findByTestId("employee-roster-empty");
    expect(screen.getByTestId("work-home-intro-employees").textContent).toContain("员工为固定职责配置专属模型与日常安排");
    expect(screen.getByTestId("employee-create").hidden).toBe(true);
    fireEvent.click(screen.getByTestId("employee-create-open"));
    expect(screen.getByTestId("employee-create").hidden).toBe(false);
    expect(empty.textContent).toContain("python -m coworker.employees create");
    // Creating an employee is the primary way in; the CLI remains secondary help.
    expect(screen.getByTestId("employee-create")).toBeTruthy();
    expect(empty.textContent).not.toContain("只读");
    // Never a fabricated panel/row.
    expect(screen.queryByTestId("employee-roster-list")).toBeNull();
    expect(screen.queryByTestId("employee-detail")).toBeNull();
  });

  it("reads an unreachable endpoint as an error, not as an empty roster", async () => {
    stubFetch([{ match: "/v1/employees", json: { error: "boom" }, ok: false, status: 500 }]);
    render(<EmployeeRosterView onOpenInbox={vi.fn()} />);
    expect(await screen.findByTestId("employee-roster-error")).toBeTruthy();
    expect(screen.queryByTestId("employee-roster-empty")).toBeNull();
  });

  it("shows name, role and the PINNED model on the row, and the detail behind it", async () => {
    stubFetch([
      { match: "/v1/employees/ops-desk", json: DETAIL },
      { match: "/v1/employees", json: { ok: true, count: 1, employees: [EMPLOYEE] } },
    ]);
    render(<EmployeeRosterView onOpenInbox={vi.fn()} />);
    const row = await screen.findByTestId("employee-row-ops-desk");
    expect(row.textContent).toContain("Ops Desk");
    // **F-14（2026-09-27 同批迁移）**：名册行只读载荷的 `role_title`（岗位库 title）；这一条夹具本来就是
    // 人话角色词 ⇒ 把它放进 `role_title`（`role` 只留 slug 时不许上屏，见下面那两条）。
    expect(row.textContent).toContain("Operate and investigate");
    // "钉住" is the pin's own word — not a generic "model: …" line.
    expect(row.textContent).toContain("钉住");
    expect(row.textContent).toContain("anthropic:claude-opus-4-8");
    // The attention count rides the SAME badge semantic as the rail (1 pending item).
    expect(row.textContent).toContain("1");

    fireEvent.click(row);
    const panel = await screen.findByTestId("employee-detail");
    // The routine's newest run and its failure reason are on screen, from stored fields.
    expect(panel.textContent).toContain("Morning brief");
    expect(panel.textContent).toContain("失败原因");
    expect(panel.textContent).toContain("鉴权失败");
    // The pending decision links into the ONE Inbox queue instead of copying it.
    expect(screen.getByTestId("employee-attention-item-9")).toBeTruthy();
    // The declared channel is shown as declared.
    expect(screen.getByTestId("employee-channel-0").textContent).toContain("slack:C0EXAMPLE");
    // The persona's recommendation is shown as ADVICE, separate from the pin.
    expect(screen.getByTestId("employee-recommended").textContent).toContain("openai:gpt-5.5");
  });

  it("links a pending item into the Inbox instead of rendering a second queue", async () => {
    const onOpenInbox = vi.fn();
    stubFetch([
      { match: "/v1/employees/ops-desk", json: DETAIL },
      { match: "/v1/employees", json: { ok: true, count: 1, employees: [EMPLOYEE] } },
    ]);
    render(<EmployeeRosterView onOpenInbox={onOpenInbox} />);
    fireEvent.click(await screen.findByTestId("employee-row-ops-desk"));
    fireEvent.click(await screen.findByTestId("employee-attention-open-item-9"));
    expect(onOpenInbox).toHaveBeenCalledWith("item-9");
  });

  it("offers exactly one write control — creating in the empty state; editing stays on the CLI", async () => {
    stubFetch([
      { match: "/v1/employees/ops-desk", json: DETAIL },
      { match: "/v1/employees", json: { ok: true, count: 1, employees: [EMPLOYEE] } },
    ]);
    render(<EmployeeRosterView onOpenInbox={vi.fn()} />);
    fireEvent.click(await screen.findByTestId("employee-row-ops-desk"));
    await screen.findByTestId("employee-detail");
    // R4 first slice: creating moved onto the surface (the empty state's form). Editing, saving,
    // deleting and archiving stay on the CLI — a half-built write face is worse than none.
    for (const word of ["编辑", "保存", "删除"]) {
      expect(screen.queryByText(new RegExp(word))).toBeNull();
    }
    const testIds = screen
      .getAllByRole("button")
      .map((b) => b.getAttribute("data-testid"))
      .filter(Boolean);
    // Exactly three controls exist, and every one of them is read-only: the row's own
    // expand/collapse toggle, a re-read, and the Inbox link.
    expect(testIds).toEqual([
      "employee-roster-refresh",
      "employee-row-ops-desk",
      "employee-attention-open-item-9",
      "projects-refresh",
    ]);
  });

  it("keeps an archived employee visible with its own marker", async () => {
    const archived = { ...EMPLOYEE, archived: true, enabled: false, attention: 0, liveness: "idle" as const };
    stubFetch([{ match: "/v1/employees", json: { ok: true, count: 1, employees: [archived] } }]);
    render(<EmployeeRosterView onOpenInbox={vi.fn()} />);
    expect(await screen.findByTestId("employee-archived-ops-desk")).toBeTruthy();
  });

  it("reports a detail fetch failure honestly instead of rendering a fake panel", async () => {
    stubFetch([
      { match: "/v1/employees/ops-desk", json: { ok: false, error: "not found" }, ok: false, status: 500 },
      { match: "/v1/employees", json: { ok: true, count: 1, employees: [EMPLOYEE] } },
    ]);
    render(<EmployeeRosterView onOpenInbox={vi.fn()} />);
    fireEvent.click(await screen.findByTestId("employee-row-ops-desk"));
    await waitFor(() => expect(screen.getByTestId("employee-detail-ops-desk-error")).toBeTruthy());
    expect(screen.queryByTestId("employee-detail")).toBeNull();
  });
});

it("keeps the latest success visible alongside an older failure", async () => {
 const previous=DETAIL.routines[0];
 stubFetch([
 {match:"/v1/employees/ops-desk",json:{...DETAIL,routines:[{...previous,state:"ready",newest_run:{...previous.newest_run,run_id:"run-4",status:"ok",started:"2026-09-24 10:00"}}]}},
 {match:"/v1/employees",json:{ok:true,employees:[EMPLOYEE]}}
 ]);
 render(<EmployeeRosterView onOpenInbox={vi.fn()}/>);
 fireEvent.click(await screen.findByTestId("employee-row-ops-desk"));
 await waitFor(()=>expect(screen.getByTestId("employee-routine-task-brief").textContent).toContain("2026-09-24 10:00"));
 expect(screen.getByTestId("employee-routine-failure-task-brief").textContent).toContain("上次失败");
});

/// **F-14（Owner 2026-09-27）· 员工区不许露 slug**：REST 加的成员在名册行里显示的是**岗位库的 title**
// （载荷新补的 `role_title`）；**`role` 是 slug ⇒ 不许上屏**；没有 `role_title` ⇒ **空着**（不回落）。
const renderRoster = (employees: any[]) => {
  stubFetch([
    { match: "/v1/employees/" + employees[0].id, json: { ...DETAIL, employee: employees[0] } },
    { match: "/v1/employees", json: { ok: true, count: employees.length, employees } },
  ]);
  render(<EmployeeRosterView onOpenInbox={vi.fn()} />);
};

describe("F-14：员工区只读 role_title（slug 不上屏）", () => {
  it("`role: course-designer` ＋ `role_title: 课程设计师` ⇒ 屏上只有中文角色词", async () => {
    renderRoster([{ ...EMPLOYEE, id: "j-slug", name: "验收-小王", role: "course-designer", role_title: "课程设计师" }]);
    const row = await screen.findByTestId("employee-row-j-slug");
    expect(row.textContent).toContain("课程设计师");
    expect(document.body.textContent).not.toContain("course-designer");
  });

  it("**负向**：缺 `role_title` ⇒ **空着**（也不回落 slug）", async () => {
    renderRoster([{ ...EMPLOYEE, id: "j-none", name: "小王", role: "course-designer", role_title: "" }]);
    expect((await screen.findByTestId("employee-role-j-none")).textContent).toBe("");
    expect(document.body.textContent).not.toContain("course-designer");
  });
});


it.each([true,false])("deduplicates one failed run's reason while retaining a distinct historical failure (same run: %s)",async(sameRun)=>{
  const detail=JSON.parse(JSON.stringify(DETAIL));
  if(!sameRun)detail.routines[0].last_failure.run_id="older-run";
  stubFetch([
    {match:"/v1/employees/ops-desk",json:detail},
    {match:"/v1/employees",json:{ok:true,count:1,employees:[EMPLOYEE]}},
  ]);
  render(<EmployeeRosterView onOpenInbox={vi.fn()}/>);
  fireEvent.click(await screen.findByTestId("employee-row-ops-desk"));
  const routine=await screen.findByTestId("employee-routine-task-brief");
  expect((routine.textContent!.match(/鉴权失败/g)||[]).length).toBe(sameRun?1:2);
  expect(routine.textContent).toContain("最近一次运行失败");
  expect(routine.textContent).toContain("重新连接该 provider");
  expect(routine.textContent).toContain(sameRun?"失败原因":"上次失败");
  expect(routine.textContent).not.toContain("失败中");
  expect(routine.textContent).toContain("slack:C0EXAMPLE");
});
