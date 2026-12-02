// Manual project creation: step navigation, project employees, run settings and one final submission.
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { initI18n } from "./i18n";
import { ProjectWizard, addWizardEmployee, emptyWizardDraft, filledWizardEmployees, wizardRuns, wizardStepOneReady } from "./projectWizard";
initI18n();
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe("向导草稿与判定（纯逻辑）", () => {
  it("第 1 步要名字＋目标（一句话）才算齐", () => {
    expect(wizardStepOneReady(emptyWizardDraft())).toBe(false);
    expect(wizardStepOneReady({ ...emptyWizardDraft(), name: "开发 5 门课程" })).toBe(false);
    expect(wizardStepOneReady({ ...emptyWizardDraft(), name: "开发 5 门课程", goal: "把 5 门课做出来" })).toBe(true);
  });
  it("可再添一个；空行不算（不静默塞空员工）", () => {
    const d = addWizardEmployee(emptyWizardDraft());
    expect(d.employees).toHaveLength(2);
    expect(filledWizardEmployees(d)).toHaveLength(0);
    d.employees[1] = { name: "撰稿", tenure: "project", duty: "写讲义" };
    expect(filledWizardEmployees(d)).toHaveLength(1);
  });
  it("默认＝只创建（两段式）；只有显式选'创建并运行'才合并", () => {
    const d = emptyWizardDraft();
    expect(d.runMode).toBe("create");
    expect(wizardRuns(d)).toBe(false);
    expect(wizardRuns({ ...d, runMode: "create-and-run" })).toBe(true);
  });
});

describe("ProjectWizard —— 三步的屏上形态", () => {
  const open = () => render(<ProjectWizard open onCreate={() => {}} onClose={() => {}} />);

  it("三步可以直接跳转，前两步只有局部导航而没有创建", () => {
    open();
    expect(screen.getByTestId("wizard-step-project").textContent).toContain("项目信息");
    expect(screen.getByTestId("wizard-step-employees").textContent).toContain("配置员工");
    expect(screen.getByTestId("wizard-step-run").textContent).toContain("运行方式");
    expect(screen.getByTestId("wizard-next").textContent).toBe("下一步");
    expect(screen.queryByTestId("wizard-previous")).toBeNull();
    expect(screen.queryByTestId("wizard-create")).toBeNull();
    fireEvent.click(screen.getByTestId("wizard-step-employees"));
    expect(screen.getByTestId("wizard-previous").textContent).toBe("上一步");
    expect(screen.getByTestId("wizard-next")).toBeTruthy();
    expect(screen.queryByTestId("wizard-create")).toBeNull();
  });

  it("第 2 步静态说明项目员工类型，姓名职责和共同要求仍可编辑", () => {
    open();
    fireEvent.click(screen.getByTestId("wizard-step-employees"));
    const tenure = screen.getByTestId("wizard-employee-tenure-0");
    expect(tenure.tagName).not.toBe("SELECT");
    expect(tenure.textContent).toContain("项目员工");
    expect(screen.queryByRole("combobox")).toBeNull();
    fireEvent.change(screen.getByTestId("wizard-employee-name-0"), { target: { value: "课程设计师" } });
    fireEvent.change(screen.getByTestId("wizard-employee-duty-0"), { target: { value: "定课程体系" } });
    fireEvent.click(screen.getByTestId("wizard-add-employee"));
    expect(screen.getByTestId("wizard-employee-1")).toBeTruthy();
    expect(screen.getByTestId("wizard-custom-role")).toBeTruthy();
  });

  it("第 3 步默认＝只创建；欢迎页已承载入口选择", () => {
    open();
    expect(screen.queryByTestId("wizard-neutral")).toBeNull();
    fireEvent.click(screen.getByTestId("wizard-step-run"));
    const only = screen.getByRole("radio", { name: /稍后开始/ }) as HTMLInputElement;
    const run = screen.getByRole("radio", { name: /创建后开始/ }) as HTMLInputElement;
    expect(only).toBe(screen.getByTestId("wizard-run-create"));
    expect(run).toBe(screen.getByTestId("wizard-run-create-and-run"));
    expect(only.type).toBe("radio");expect(run.type).toBe("radio");
    expect(only.name).not.toBe("");expect(run.name).toBe(only.name);
    expect(only.checked).toBe(true);expect(run.checked).toBe(false);
    expect(screen.getByTestId("wizard-create").textContent).toBe("创建项目");
    expect(screen.queryByTestId("wizard-next")).toBeNull();
  });

  it("名字和目标决定首步是否可继续，直接跳到末步也不能提交空项目", () => {
    open();
    expect((screen.getByTestId("wizard-next") as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByTestId("wizard-name"), { target: { value: "开发课程" } });
    expect((screen.getByTestId("wizard-next") as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByTestId("wizard-goal"), { target: { value: "   " } });
    expect((screen.getByTestId("wizard-next") as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByTestId("wizard-step-run"));
    expect((screen.getByTestId("wizard-create") as HTMLButtonElement).disabled).toBe(true);
  });
});

it("moves through the three steps, preserves edits on Previous and submits only the final action", () => {
  const create = vi.fn();
  render(<ProjectWizard open onCreate={create} onClose={() => {}} />);
  const fill = (id: string, value: string) => fireEvent.change(screen.getByTestId(id), { target: { value } });
  fill("wizard-name", "培训筹备");fill("wizard-goal", "核对培训资料");fill("wizard-workspace", "/training/work");
  expect(screen.queryByTestId("wizard-create")).toBeNull();
  fireEvent.click(screen.getByTestId("wizard-next"));
  expect(screen.getByTestId("wizard-step-employees").getAttribute("aria-selected")).toBe("true");
  expect(screen.queryByTestId("wizard-create")).toBeNull();
  fill("wizard-employee-name-0", "材料编辑");fill("wizard-employee-duty-0", "核对出处");fill("wizard-custom-role", "疑问先确认");
  fireEvent.click(screen.getByTestId("wizard-previous"));
  expect((screen.getByTestId("wizard-name") as HTMLInputElement).value).toBe("培训筹备");
  fill("wizard-goal", "核对培训资料并整理结论");
  fireEvent.click(screen.getByTestId("wizard-next"));
  expect((screen.getByTestId("wizard-employee-name-0") as HTMLInputElement).value).toBe("材料编辑");
  fireEvent.click(screen.getByTestId("wizard-next"));
  const panel = screen.getByRole("tabpanel");
  for (const value of ["培训筹备", "核对培训资料并整理结论", "材料编辑", "/training/work"]) expect(panel.textContent).toContain(value);
  expect(screen.getAllByTestId("wizard-create")).toHaveLength(1);
  expect(screen.getByTestId("wizard-create").closest(".page-drag-strip")).toBeNull();
  const later = screen.getByTestId("wizard-run-create") as HTMLInputElement;
  const afterCreation = screen.getByTestId("wizard-run-create-and-run") as HTMLInputElement;
  fireEvent.click(afterCreation);
  expect(afterCreation.checked).toBe(true);expect(later.checked).toBe(false);
  expect(create).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("wizard-previous"));
  expect((screen.getByTestId("wizard-custom-role") as HTMLInputElement).value).toBe("疑问先确认");
  fireEvent.click(screen.getByTestId("wizard-next"));
  expect((screen.getByTestId("wizard-run-create-and-run") as HTMLInputElement).checked).toBe(true);
  fireEvent.click(within(screen.getByRole("tabpanel")).getByRole("button", { name: "修改" }));
  expect((screen.getByTestId("wizard-name") as HTMLInputElement).value).toBe("培训筹备");
  fill("wizard-name", "培训筹备定稿");
  fireEvent.click(screen.getByTestId("wizard-step-run"));
  expect(screen.getByRole("tabpanel").textContent).toContain("培训筹备定稿");
  expect((screen.getByTestId("wizard-run-create-and-run") as HTMLInputElement).checked).toBe(true);
  expect(create).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("wizard-create"));
  expect(create).toHaveBeenCalledTimes(1);
  expect(create).toHaveBeenCalledWith({ name: "培训筹备定稿", goal: "核对培训资料并整理结论", workspace: "/training/work",
    employees: [{ name: "材料编辑", tenure: "project", duty: "核对出处" }], customRole: "疑问先确认", runMode: "create-and-run" });
});


it("uses page chrome and preserves its draft through Back without trapping focus or closing on Escape", () => {
  function Scene() {
    const [open, setOpen] = useState(false);
    return <div><button onClick={() => setOpen(true)}>New project</button><div data-testid="outside">Background</div>
      <ProjectWizard open={open} onCreate={() => {}} onClose={() => setOpen(false)}/></div>;
  }
  const view=render(<Scene/>);
  const trigger = screen.getByText("New project"); trigger.focus(); fireEvent.click(trigger);
  const input = screen.getByTestId("wizard-name") as HTMLInputElement;
  expect(input.labels?.[0]?.textContent).toBeTruthy();
  const page=screen.getByTestId("project-wizard");
  expect(view.container.contains(page)).toBe(true);
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.querySelector('.promote-backdrop')).toBeNull();
  expect(screen.getByTestId("outside").closest('div')?.parentElement?.parentElement?.inert).toBeFalsy();
  expect(document.activeElement).toBe(input);
  expect(page.querySelector('h1')).toBeNull();
  expect(screen.getByRole("heading",{name:"新建项目"}).closest('.page-title-slot')).toBeTruthy();
  expect(screen.queryByTestId("wizard-create")).toBeNull();
  expect(within(page).getByTestId("wizard-next").closest('.page-drag-strip')).toBeNull();
  expect(screen.getByTestId("wizard-back").closest('.page-back-slot')).toBeTruthy();
  fireEvent.change(input,{target:{value:"Keep my project draft"}});
  fireEvent.keyDown(input,{key:"Escape"});
  expect(screen.getByTestId("project-wizard")).toBe(page);
  trigger.focus();expect(document.activeElement).toBe(trigger);
  fireEvent.click(screen.getByTestId("wizard-back"));
  expect(screen.queryByTestId("project-wizard")).toBeNull();
  expect(screen.queryByTestId("wizard-create")).toBeNull();
  expect(document.querySelector('.page-title')).toBeNull();
  fireEvent.click(trigger);
  expect((screen.getByTestId("wizard-name") as HTMLInputElement).value).toBe("Keep my project draft");
});

it("keeps all fields and the chosen run mode through busy, failure, retry and a hidden page", () => {
  const create=vi.fn(),close=vi.fn();
  const view=render(<ProjectWizard open onCreate={create} onClose={close}/>);
  const fill=(id:string,value:string)=>fireEvent.change(screen.getByTestId(id),{target:{value}});
  fill("wizard-name","Course launch");fill("wizard-goal","Prepare the course\nKeep the source material");
  fill("wizard-workspace","/course/work");
  fireEvent.click(screen.getByTestId("wizard-step-employees"));
  fill("wizard-employee-name-0","Editor");fill("wizard-employee-duty-0","Edit the course");
  fill("wizard-custom-role","Course researcher");
  fireEvent.click(screen.getByTestId("wizard-step-run"));
  fireEvent.click(screen.getByTestId("wizard-run-create-and-run"));
  fireEvent.click(screen.getByTestId("wizard-create"));
  const expected={name:"Course launch",goal:"Prepare the course\nKeep the source material",workspace:"/course/work",
    employees:[{name:"Editor",tenure:"project",duty:"Edit the course"}],customRole:"Course researcher",runMode:"create-and-run"};
  expect(create).toHaveBeenLastCalledWith(expected);
  view.rerender(<ProjectWizard open busy onCreate={create} onClose={close}/>);
  expect((screen.getByTestId("wizard-create") as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByTestId("wizard-create").textContent).toBe("创建项目");
  expect((screen.getByRole("tabpanel") as HTMLFieldSetElement).disabled).toBe(true);
  fireEvent.click(screen.getByTestId("wizard-back"));
  expect(close).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByTestId("wizard-create"));
  expect(create).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByTestId("wizard-step-project"));
  view.rerender(<ProjectWizard open={false} busy onCreate={create} onClose={close}/>);
  view.rerender(<ProjectWizard open busy onCreate={create} onClose={close}/>);
  expect(document.activeElement).toBe(screen.getByTestId("wizard-step-project"));
  fireEvent.click(screen.getByTestId("wizard-step-run"));
  view.rerender(<ProjectWizard open error="Creation failed; retry" onCreate={create} onClose={close}/>);
  expect(screen.getByRole("alert").textContent).toBe("Creation failed; retry");
  expect((screen.getByTestId("wizard-run-create-and-run") as HTMLInputElement).checked).toBe(true);
  fireEvent.click(screen.getByTestId("wizard-create"));
  expect(create).toHaveBeenCalledTimes(2);expect(create).toHaveBeenLastCalledWith(expected);
  view.rerender(<ProjectWizard open={false} onCreate={create} onClose={close}/>);
  expect(screen.queryByTestId("project-wizard")).toBeNull();
  expect(screen.queryByTestId("wizard-create")).toBeNull();
  view.rerender(<ProjectWizard open onCreate={create} onClose={close}/>);
  expect(document.activeElement).toBe(screen.getByTestId("wizard-step-run"));
  fireEvent.click(screen.getByTestId("wizard-step-project"));
  expect((screen.getByTestId("wizard-goal") as HTMLTextAreaElement).value).toBe(expected.goal);
  expect((screen.getByTestId("wizard-workspace") as HTMLInputElement).value).toBe(expected.workspace);
  fireEvent.click(screen.getByTestId("wizard-step-employees"));
  expect((screen.getByTestId("wizard-employee-name-0") as HTMLInputElement).value).toBe("Editor");
  expect((screen.getByTestId("wizard-employee-duty-0") as HTMLInputElement).value).toBe("Edit the course");
  expect((screen.getByTestId("wizard-custom-role") as HTMLInputElement).value).toBe(expected.customRole);
});

it("supports arrow-key step navigation and gives the visible panel its step label", () => {
  render(<ProjectWizard open onCreate={() => {}} onClose={() => {}}/>);
  fireEvent.keyDown(screen.getByTestId("wizard-step-project"),{key:"ArrowRight"});
  expect(screen.getByTestId("wizard-step-employees").getAttribute("aria-selected")).toBe("true");
  expect(screen.getByRole("tabpanel").getAttribute("aria-labelledby")).toBe(screen.getByTestId("wizard-step-employees").id);
  expect(document.activeElement).toBe(screen.getByTestId("wizard-step-employees"));
});
