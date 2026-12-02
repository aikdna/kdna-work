import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import i18next from "i18next";
import { ScheduledView } from "./ScheduledView";
import { AUTOMATIONS_CHANGED, type Automation, type AutomationRun } from "../api";
import { initI18n } from "../i18n";

const api = vi.hoisted(() => ({
  getAutomation: vi.fn(), getAutomations: vi.fn(), markAutomationSeen: vi.fn(),
  updateAutomation: vi.fn(), deleteAutomation: vi.fn(), createAutomation: vi.fn(),
}));
vi.mock("../api", async (original) => ({ ...await original<typeof import("../api")>(), ...api }));
initI18n();

type Detail = { task: Automation; runs: AutomationRun[] };
function detail(id = "a", status = "running", seen = 10): Detail {
  return {
    task: {
      id, title: `Task ${id}`, instructions: `Instructions ${id}`, schedule: "Daily", schedule_raw:{kind:"cron",cron:"0 9 * * *"},
      workspace: "/tmp/task", agent: "cowork", enabled: true, next_run: null,
      last_run: 20, last_status: status, run_count: 1, notify_on_completion: true,
      always_allowed: [], seen_runs_at: seen,
    },
    runs: [{
      run_id: `run-${id}`, task_id: id, session_id: `session-${id}`, started_at: 20,
      finished_at: status === "running" ? null : 30, status, artifacts: [], trigger: "manual",
      result_text: status === "running" ? null : `Partial ${id}`,
      error: status === "error" ? `Limit ${id}` : null,
    }],
  };
}
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
async function change() {
  await act(async () => { window.dispatchEvent(new Event(AUTOMATIONS_CHANGED)); });
}
function mount(id = "a") {
  const onRunNow = vi.fn();
  const onOpenRun = vi.fn();
  const view = render(<ScheduledView initialOpenId={id} onRunNow={onRunNow} onOpenRun={onOpenRun} />);
  return { ...view, onRunNow, onOpenRun };
}

beforeEach(() => {
  vi.resetAllMocks();
  api.getAutomations.mockResolvedValue([detail().task]);
  api.getAutomation.mockResolvedValue(detail());
  // Keep the acknowledgement pending except in explicit seen-order tests.
  api.markAutomationSeen.mockImplementation(() => new Promise(() => {}));
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe("TaskDetail event refresh", () => {
  it("updates running to error without replacing draft input or focus or executing a task", async () => {
    const view = mount();
    await screen.findByText(i18next.t("tasks.state.running"));
    fireEvent.click(screen.getByRole("button", { name: i18next.t("common.edit") }));
    const title = screen.getByPlaceholderText(i18next.t("auto.title")) as HTMLInputElement;
    const instructions = document.querySelector(".sched-edit-instr") as HTMLTextAreaElement;
    const time = document.querySelector('input[type="time"]') as HTMLInputElement;
    const frequency = screen.getByRole("combobox") as HTMLSelectElement;
    fireEvent.change(title, { target: { value: "Unsaved title" } });
    fireEvent.change(instructions, { target: { value: "Unsaved instructions" } });
    fireEvent.change(time, { target: { value: "18:30" } });
    fireEvent.change(frequency, { target: { value: "weekdays" } });
    title.focus();
    api.getAutomation.mockResolvedValue(detail("a", "error", 50));
    await change();
    await screen.findByText("Limit a");
    expect(screen.getByText("Partial a")).toBeTruthy();
    expect(title.value).toBe("Unsaved title");
    expect(instructions.value).toBe("Unsaved instructions");
    expect(time.value).toBe("18:30");
    expect(frequency.value).toBe("weekdays");
    expect(document.activeElement).toBe(title);
    expect(screen.getByTestId("run-new")).toBeTruthy();
    expect(api.markAutomationSeen).toHaveBeenCalledTimes(1);
    expect(api.updateAutomation).not.toHaveBeenCalled();
    expect(api.createAutomation).not.toHaveBeenCalled();
    expect(view.onRunNow).not.toHaveBeenCalled();
  });

  it("does not let an older same-task response overwrite a newer run result", async () => {
    mount();
    await screen.findByText(i18next.t("tasks.state.running"));
    const older = deferred<Detail>();
    const newer = deferred<Detail>();
    api.getAutomation.mockReturnValueOnce(older.promise).mockReturnValueOnce(newer.promise);
    await change();
    await change();
    await act(async () => { newer.resolve(detail("a", "error")); });
    await screen.findByText("Limit a");
    await act(async () => { older.resolve(detail()); });
    expect(screen.queryByText(i18next.t("tasks.state.running"))).toBeNull();
    expect(screen.getByText("Limit a")).toBeTruthy();
  });

  it.each(["deleted", "data", "error"])("ignores an old %s response after switching task", async (result) => {
    const old = deferred<Detail>();
    api.getAutomation.mockReturnValueOnce(old.promise).mockResolvedValue(detail("b", "ok"));
    const view = mount();
    view.rerender(<ScheduledView initialOpenId="b" onRunNow={view.onRunNow} onOpenRun={view.onOpenRun} />);
    await screen.findByText("Task b");
    await act(async () => {
      if (result === "error") old.reject(new Error("old request failed"));
      else old.resolve(result === "data" ? detail() : { task: undefined, runs: [] } as unknown as Detail);
    });
    expect(screen.getByText("Task b")).toBeTruthy();
    expect(screen.queryByTestId("sched-list-loading")).toBeNull();
  });

  it("freezes the opening seen mark before acknowledging seen and coalesces early events", async () => {
    const opening = deferred<Detail>();
    api.getAutomation.mockReturnValueOnce(opening.promise).mockResolvedValue(detail("a", "error", 50));
    api.markAutomationSeen.mockResolvedValue({ ok: true });
    mount();
    expect(api.markAutomationSeen).not.toHaveBeenCalled();
    await change();
    await change();
    expect(api.getAutomation).toHaveBeenCalledTimes(1);
    await act(async () => { opening.resolve(detail("a", "running", 10)); });
    await screen.findByText("Limit a");
    expect(screen.getByTestId("run-new")).toBeTruthy();
    expect(api.markAutomationSeen).toHaveBeenCalledTimes(1);
    expect(api.getAutomation.mock.calls.length).toBeLessThanOrEqual(3);
  });

  it("offers retry after an initial error and keeps real data on a later transient failure", async () => {
    api.getAutomation.mockRejectedValueOnce(new Error("offline"));
    mount();
    await screen.findByTestId("sched-detail-error");
    fireEvent.click(screen.getByTestId("sched-detail-error-retry"));
    await screen.findByText(i18next.t("tasks.state.running"));
    api.getAutomation.mockRejectedValueOnce(new Error("temporary outage"));
    await change();
    expect(screen.getByText(i18next.t("tasks.state.running"))).toBeTruthy();
    expect(screen.queryByTestId("sched-detail-error")).toBeNull();
    await waitFor(() => expect(api.getAutomation).toHaveBeenCalledTimes(3));
    await screen.findByTestId("sched-detail-refresh-error");
    fireEvent.click(screen.getByTestId("sched-detail-refresh-error-retry"));
    await waitFor(() => expect(screen.queryByTestId("sched-detail-refresh-error")).toBeNull());
  });

  it("keeps the opening highlight when markSeen acknowledges after a later refresh", async () => {
    const seen = deferred<{ ok: boolean }>();
    api.markAutomationSeen.mockReturnValue(seen.promise);
    mount();
    await screen.findByText(i18next.t("tasks.state.running"));
    expect(screen.getByTestId("run-new")).toBeTruthy();
    api.getAutomation.mockResolvedValue(detail("a", "error", 50));
    await change();
    await screen.findByText("Limit a");
    await act(async () => { seen.resolve({ ok: true }); });
    expect(screen.getByTestId("run-new")).toBeTruthy();
    expect(api.markAutomationSeen).toHaveBeenCalledTimes(1);
    expect(api.getAutomation).toHaveBeenCalledTimes(3);
  });

  it("keeps subscriptions stable across parent renders and removes them on unmount", async () => {
    const subscribe = vi.spyOn(window, "addEventListener");
    const view = mount();
    await screen.findByText(i18next.t("tasks.state.running"));
    const installs = () => subscribe.mock.calls.filter(([name]) => name === AUTOMATIONS_CHANGED).length;
    expect(installs()).toBe(2); // overview plus the opened detail
    view.rerender(<ScheduledView initialOpenId="a" onRunNow={() => {}} onOpenRun={() => {}} />);
    await change();
    await change();
    expect(installs()).toBe(2);
    expect(api.getAutomation).toHaveBeenCalledTimes(3);
    expect(api.markAutomationSeen).toHaveBeenCalledTimes(1);
    view.unmount();
    const calls = api.getAutomations.mock.calls.length;
    await change();
    expect(api.getAutomation).toHaveBeenCalledTimes(3);
    expect(api.getAutomations).toHaveBeenCalledTimes(calls);
  });

  it("ignores a pending deleted response after unmount", async () => {
    const pending = deferred<Detail>();
    api.getAutomation.mockReturnValue(pending.promise);
    const view = mount();
    view.unmount();
    const calls = api.getAutomations.mock.calls.length;
    await act(async () => { pending.resolve({ task: undefined, runs: [] } as unknown as Detail); });
    expect(api.getAutomations).toHaveBeenCalledTimes(calls);
    expect(api.markAutomationSeen).not.toHaveBeenCalled();
  });

  it("returns to the overview when the current task is deleted", async () => {
    mount();
    await screen.findByText(i18next.t("tasks.state.running"));
    api.getAutomation.mockResolvedValue({ task: null, runs: [] });
    await change();
    expect(screen.queryByRole("button", { name: i18next.t("auto.backToAutomations") })).toBeNull();
    expect(api.markAutomationSeen).toHaveBeenCalledTimes(1);
  });

  it("does not navigate away from a new task when an old delete action settles", async () => {
    const deletion = deferred<{ ok: boolean }>();
    api.deleteAutomation.mockReturnValue(deletion.promise);
    const view = mount();
    await screen.findByText("Task a");
    fireEvent.click(screen.getByRole("button", { name: i18next.t("common.delete") }));
    api.getAutomation.mockResolvedValue(detail("b", "ok"));
    view.rerender(<ScheduledView initialOpenId="b" onRunNow={view.onRunNow} onOpenRun={view.onOpenRun} />);
    await screen.findByText("Task b");
    await act(async () => { deletion.resolve({ ok: true }); });
    expect(screen.getByRole("button", { name: i18next.t("auto.backToAutomations") })).toBeTruthy();
    expect(screen.getByText("Task b")).toBeTruthy();
    expect(api.deleteAutomation).toHaveBeenCalledTimes(1);
    expect(api.deleteAutomation).toHaveBeenCalledWith("a");
  });
});

describe("failed automation mutations", () => {
  it.each(["rejected", "false"])("keeps enabled state after a %s toggle and retries the requested value", async failure => {
    if (failure === "rejected") api.updateAutomation.mockRejectedValueOnce(new Error("offline"));
    else api.updateAutomation.mockResolvedValueOnce({ ok: false });
    const view = mount();
    const toggle = await screen.findByRole("checkbox", { name: i18next.t("auto.enabledLabel") }) as HTMLInputElement;
    fireEvent.click(toggle);
    await screen.findByTestId("sched-detail-action-error");
    expect(toggle.checked).toBe(true);
    expect(screen.getByText("Instructions a")).toBeTruthy();
    expect(view.onRunNow).not.toHaveBeenCalled();
    api.updateAutomation.mockResolvedValue({ ok: true });
    const paused = detail(); paused.task.enabled = false;
    api.getAutomation.mockResolvedValue(paused);
    fireEvent.click(screen.getByTestId("sched-detail-action-error-retry"));
    await waitFor(() => expect(toggle.checked).toBe(false));
    expect(api.updateAutomation.mock.calls).toEqual([["a", { enabled: false }], ["a", { enabled: false }]]);
    expect(screen.queryByTestId("sched-detail-action-error")).toBeNull();
  });

  it.each(["rejected", "false"])("stays on the task after a %s delete and only leaves after successful retry", async failure => {
    if (failure === "rejected") api.deleteAutomation.mockRejectedValueOnce(new Error("offline"));
    else api.deleteAutomation.mockResolvedValueOnce({ ok: false });
    mount(); await screen.findByText("Task a");
    fireEvent.click(screen.getByRole("button", { name: i18next.t("common.delete") }));
    await screen.findByTestId("sched-detail-action-error");
    expect(screen.getByText("Instructions a")).toBeTruthy();
    expect(screen.getByRole("button", { name: i18next.t("auto.backToAutomations") })).toBeTruthy();
    api.deleteAutomation.mockResolvedValue({ ok: true });
    api.getAutomations.mockResolvedValue([]);
    fireEvent.click(screen.getByTestId("sched-detail-action-error-retry"));
    await waitFor(() => expect(screen.queryByText("Instructions a")).toBeNull());
    expect(api.deleteAutomation).toHaveBeenCalledTimes(2);
  });
});

it("keeps a populated automation list and shows a refresh failure with recovery", async () => {
  render(<ScheduledView onRunNow={vi.fn()} onOpenRun={vi.fn()} />);
  await screen.findByRole("button", { name: "Task a" });
  api.getAutomations.mockRejectedValueOnce(new Error("offline"));
  await change();
  await screen.findByTestId("sched-list-refresh-error");
  expect(screen.getByRole("button", { name: "Task a" })).toBeTruthy();
  fireEvent.click(screen.getByTestId("sched-list-refresh-error-retry"));
  await waitFor(() => expect(screen.queryByTestId("sched-list-refresh-error")).toBeNull());
});

// Editing content must not replace an unrepresentable schedule with the UI default.
it.each(["0 9 * * 1", "*/15 * * * *", "30 9 1 * *", null])("preserves original schedule %s on a title-only edit", async cron => {
 const data=detail();data.task.schedule_raw=cron ? {kind:"cron",cron} : {kind:"once",fire_at:"2026-10-01T00:00:00Z"};
 api.getAutomation.mockResolvedValue(data);api.updateAutomation.mockResolvedValue({ok:true});
 const view=mount();await screen.findByText("Task a");fireEvent.click(screen.getByRole("button",{name:i18next.t("common.edit")}));
 fireEvent.change(view.container.querySelector(".sched-edit-title")!,{target:{value:"New title"}});
 fireEvent.click(screen.getByRole("button",{name:i18next.t("common.save")}));
 await waitFor(()=>expect(api.updateAutomation).toHaveBeenCalledWith("a",{title:"New title",instructions:"Instructions a"}));
});
it("preserves midnight and keeps edits on a rejected save", async()=>{
 const data=detail();data.task.schedule_raw={kind:"cron",cron:"15 0 * * *"};api.getAutomation.mockResolvedValue(data);api.updateAutomation.mockResolvedValue({ok:false});
 const view=mount();await screen.findByText("Task a");fireEvent.click(screen.getByRole("button",{name:i18next.t("common.edit")}));
 const time=view.container.querySelector("input[type=time]") as HTMLInputElement;expect(time.value).toBe("00:15");fireEvent.change(time,{target:{value:""}});expect((screen.getByRole("button",{name:i18next.t("common.save")}) as HTMLButtonElement).disabled).toBe(true);fireEvent.change(time,{target:{value:"00:30"}});
 fireEvent.click(screen.getByRole("button",{name:i18next.t("common.save")}));await screen.findByRole("alert");expect(time.value).toBe("00:30");
 expect(api.updateAutomation).toHaveBeenCalledWith("a",expect.objectContaining({cron:"30 0 * * *"}));expect(view.container.querySelector(".sched-edit-title")).not.toBeNull();
});

it("does not create a default schedule when the selected time is cleared", async () => {
  const view = render(<ScheduledView onRunNow={vi.fn()} onOpenRun={vi.fn()} />);
  fireEvent.click(await screen.findByRole("button", { name: i18next.t("auto.new") }));
  fireEvent.change(screen.getByPlaceholderText(i18next.t("auto.titlePlaceholder")), { target: { value: "Draft task" } });
  fireEvent.change(screen.getByPlaceholderText(i18next.t("auto.instructionsPlaceholder")), { target: { value: "Draft instructions" } });
  const time = view.container.querySelector('input[type="time"]')!;
  fireEvent.change(time, { target: { value: "" } });
  const create = screen.getByRole("button", { name: i18next.t("auto.create") }) as HTMLButtonElement;
  expect(create.disabled).toBe(true);
  fireEvent.click(create);
  expect(api.createAutomation).not.toHaveBeenCalled();
  fireEvent.change(time, { target: { value: "00:15" } });
  expect(create.disabled).toBe(false);
});

it("the empty state does not promise creating an automation from a session", async () => {
  // WF-58 (读于 c42c721e): the empty state used to end with ", or just ask kdna work in a session."
  // (`auto.emptyPost`). That promise is false in the super-assistant conversation and in any
  // project session: `manager.py:1004` passes `task_store=None` for `private_actor`
  // (`manager.py:802` = `assistant_id or _project_permit`), so the scheduling tools are not
  // registered there and the assistant truthfully refuses (WF-44). The copy must not promise a
  // capability the session does not have. This pins the COPY only — the capability boundary is
  // deliberately unchanged here (that is an Owner product decision).
  api.getAutomations.mockResolvedValue([]);
  render(<ScheduledView onRunNow={vi.fn()} onOpenRun={vi.fn()} />);
  await waitFor(() => expect(screen.getByTestId("work-home-intro-automations").textContent).toContain("自动化仅在本机运行时按计划触发"));
  expect(document.body.textContent).not.toContain("在会话中直接告诉");
  expect(document.body.textContent).not.toContain("ask kdna work in a session");
});


it.each(["rejected", "false"])("keeps a new automation draft after a %s create and retries from that form", async failure => {
  if (failure === "rejected") api.createAutomation.mockRejectedValueOnce(new Error("offline"));
  else api.createAutomation.mockResolvedValueOnce({ ok: false });
  render(<ScheduledView onRunNow={vi.fn()} onOpenRun={vi.fn()} />);
  fireEvent.click(await screen.findByRole("button", { name: i18next.t("auto.new") }));
  const title = screen.getByPlaceholderText(i18next.t("auto.titlePlaceholder")) as HTMLInputElement;
  const instructions = screen.getByPlaceholderText(i18next.t("auto.instructionsPlaceholder")) as HTMLTextAreaElement;
  fireEvent.change(title, { target: { value: "New draft" } });
  fireEvent.change(instructions, { target: { value: "Preserve these instructions" } });
  fireEvent.click(screen.getByRole("button", { name: i18next.t("auto.create") }));
  await screen.findByTestId("sched-create-error");
  expect(title.value).toBe("New draft");
  expect(instructions.value).toBe("Preserve these instructions");
  api.createAutomation.mockResolvedValue({ ok: true, task: detail("b").task });
  api.getAutomation.mockResolvedValue(detail("b"));
  fireEvent.change(title, { target: { value: "Updated draft" } });
  fireEvent.click(screen.getByRole("button", { name: i18next.t("auto.create") }));
  await screen.findByText("Task b");
  expect(api.createAutomation).toHaveBeenLastCalledWith(expect.objectContaining({ title: "Updated draft", instructions: "Preserve these instructions" }));
});

it.each(["rejected", "false"])("keeps the exact grant visible after a %s revoke and retries it", async failure => {
  const data = detail();
  data.task.always_allowed = [{ entry: "read_file:/synthetic", tool: "read_file", target: "/synthetic" }];
  api.getAutomation.mockResolvedValue(data);
  if (failure === "rejected") api.updateAutomation.mockRejectedValueOnce(new Error("offline"));
  else api.updateAutomation.mockResolvedValueOnce({ ok: false });
  mount();
  fireEvent.click(await screen.findByRole("button", { name: i18next.t("shell.revoke") }));
  await screen.findByTestId("sched-detail-action-error");
  expect(screen.getByTestId("task-grants").textContent).toContain("/synthetic");
  api.updateAutomation.mockResolvedValue({ ok: true });
  api.getAutomation.mockResolvedValue(detail());
  fireEvent.click(screen.getByTestId("sched-detail-action-error-retry"));
  await waitFor(() => expect(screen.queryByTestId("task-grants")).toBeNull());
  expect(api.updateAutomation.mock.calls).toEqual([["a", { revoke: "read_file:/synthetic" }], ["a", { revoke: "read_file:/synthetic" }]]);
});

it.each([
  ["running", "schedule", "tasks.state.running", "auto.triggerSchedule"],
  ["ok", "manual", "tasks.state.answered", "auto.triggerManual"],
  ["error", "catchup", "tasks.state.failed", "auto.triggerCatchup"],
  ["skipped", "event", "auto.runSkipped", "auto.triggerEvent"],
  ["blocked", "test", "auto.runBlocked", "auto.triggerTest"],
])("explains %s/%s in the UI and visibly labels the title editor", async (status, trigger, statusKey, triggerKey) => {
  const data = detail("a", status); data.runs[0].trigger = trigger;
  api.getAutomation.mockResolvedValue(data);
  mount();
  await screen.findByText(i18next.t(statusKey));
  expect(screen.getByText(new RegExp(i18next.t(triggerKey)))).toBeTruthy();
  expect(screen.queryByText(status, { exact: true })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: i18next.t("common.edit") }));
  const input = screen.getByLabelText(i18next.t("auto.title")) as HTMLInputElement;
  expect(input.closest("label")?.textContent).toContain(i18next.t("auto.title"));
});


it("formats list and run times in the active application language without changing the schedule or edit draft",async()=>{
  const originalLanguage=i18next.language;
  const fixture=detail();fixture.task.next_run=Date.UTC(2026,8,29,12,15)/1000;
  fixture.runs[0].started_at=Date.UTC(2026,8,28,8,30)/1000;
  fixture.task.schedule="Every day at 20:15 (source wording)";
  api.getAutomations.mockResolvedValue([fixture.task]);api.getAutomation.mockResolvedValue(fixture);
  const dateText=(value:number,language:string)=>new Date(value*1000).toLocaleString(language,{dateStyle:"medium",timeStyle:"short"});
  try{
    await act(async()=>{await i18next.changeLanguage("zh");});
    const view=render(<ScheduledView onOpenRun={vi.fn()} onRunNow={vi.fn()}/>);
    const card=await screen.findByRole("button",{name:"Task a"});
    expect(card.textContent).toContain(dateText(fixture.task.next_run,"zh"));
    expect(card.textContent).toContain(fixture.task.schedule);
    fireEvent.click(card);await screen.findByText("Instructions a");
    expect(view.container.textContent).toContain(dateText(fixture.task.next_run,"zh"));
    expect(view.container.textContent).toContain(dateText(fixture.runs[0].started_at,"zh"));
    fireEvent.click(screen.getByRole("button",{name:i18next.t("common.edit")}));
    const instructions=document.querySelector(".sched-edit-instr") as HTMLTextAreaElement;
    fireEvent.change(instructions,{target:{value:"尚未保存的指令"}});
    await act(async()=>{await i18next.changeLanguage("en");});
    expect(view.container.textContent).toContain(dateText(fixture.runs[0].started_at,"en"));
    expect(instructions.value).toBe("尚未保存的指令");
    expect(api.updateAutomation).not.toHaveBeenCalled();
    expect(api.createAutomation).not.toHaveBeenCalled();
  }finally{await act(async()=>{await i18next.changeLanguage(originalLanguage);});}
});
