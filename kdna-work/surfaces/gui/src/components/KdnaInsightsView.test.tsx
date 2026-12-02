import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import type { ComponentProps } from "react";
import i18n from "i18next";
import { initI18n } from "../i18n";
import { KdnaInsightsView } from "./KdnaInsightsView";
import { PageShell } from "./PageShell";
import type { StudioDocument } from "./KdnaStudioTypes";

vi.mock("../tauri", () => ({ startWindowDrag: vi.fn() }));
initI18n();

const sample: StudioDocument = {
  id: "sample-mine", title: "我的示例作品", summary: "", domain: "表达", relation: "mine", stage: "draft", version: "0.1",
  updated: "", author: "示例作者", source: "合成示例", issues: [], changes: [], example: true,
};
const actual: StudioDocument = { ...sample, id: "personal-foundation", title: "真实个人基础", example: false };
const external: StudioDocument = { ...sample, id: "sample-collected", title: "他人的示例作品", relation: "collected" };
type Props = ComponentProps<typeof KdnaInsightsView>;
const page = (props: Props) => <PageShell><KdnaInsightsView {...props}/></PageShell>;
function mount(overrides: Partial<Props> = {}) {
  const props: Props = { active: true, domains: [{ id: "communication", name: "沟通表达", focus: "", sources: [], documentIds: [] }],
    documents: [sample, actual, external], onBack: vi.fn(), onDraft: vi.fn(), onManageDomains: vi.fn(), ...overrides };
  return { ...render(page(props)), props };
}
function examples() {
  const start = screen.queryByTestId("insights-generate");
  if (start) fireEvent.click(start);
  fireEvent.click(screen.getByTestId("insights-show-examples"));
}
function expand(id = "handoff") {
  const card = screen.getByTestId(`insight-${id}`);
  const toggle = screen.getByTestId(`insight-toggle-${id}`);
  if (toggle.getAttribute("aria-expanded") === "false") fireEvent.click(toggle);
  return card;
}
function editWithDetails(card: HTMLElement) {
  fireEvent.click(within(card).getByRole("button", { name: "修改这段理解" }));
  fireEvent.click(within(card).getByRole("button", { name: /^修改问题、理由与适用范围/, expanded: false }));
}
function organize(card: HTMLElement) {
  const toggle = within(card).getByRole("button", { name: "暂放、忽略或归类" });
  if (toggle.getAttribute("aria-expanded") === "false") fireEvent.click(toggle);
}
function details(card: HTMLElement) {
  const toggle = within(card).getByRole("button", { name: /^查看理由与适用范围/ });
  if (toggle.getAttribute("aria-expanded") === "false") fireEvent.click(toggle);
}
function draft(card: HTMLElement, id = "handoff") {
  fireEvent.click(within(card).getByRole("button", { name: "整理成示例草稿" }));
  return screen.getByTestId(`insight-draft-${id}`);
}

beforeEach(async () => { await i18n.changeLanguage("zh"); vi.stubGlobal("fetch", vi.fn()); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("Assistant insights — local provenance and draft boundaries", () => {
  it("separates the landing, setup and examples, retaining edits and publishing only the active chrome", () => {
    const view = mount();
    expect(screen.getByRole("heading", { name: "你与 AI 的对话和反馈，藏着自己的标准和判断。" })).toBeTruthy();
    expect(screen.queryByTestId("insights-setup")).toBeNull();
    expect(screen.queryByTestId("insights-show-examples")).toBeNull();
    expect(screen.queryByText("对话尚未接入")).toBeNull();
    expect(screen.queryByTestId("insight-handoff")).toBeNull();
    expect(screen.queryByTestId("insight-writing")).toBeNull();
    expect(screen.getAllByRole("heading", { level: 1 }).map(node => node.textContent)).toEqual(["助手洞察"]);
    examples();
    expect(screen.queryByTestId("insights-intro")).toBeNull();
    expect(screen.queryByTestId("insights-setup")).toBeNull();
    expect(screen.getAllByRole("heading", { level: 1 }).map(node => node.textContent)).toEqual(["洞察示例"]);
    expect(screen.getAllByRole("article")[0]).toBe(screen.getByTestId("insight-writing"));
    expect(within(screen.getByTestId("insight-writing")).getByRole("button", { expanded: true })).toBeTruthy();
    const card = expand();
    editWithDetails(card);
    fireEvent.change(within(card).getByLabelText("你的补充或纠正"), { target: { value: "先保留这句尚未提交的说明" } });
    view.rerender(page({ ...view.props, active: false }));
    expect(screen.queryByRole("heading", { level: 1 })).toBeNull();
    expect(screen.queryByRole("button", { name: "返回生成洞察设置" })).toBeNull();
    view.rerender(page(view.props));
    expect(screen.getByDisplayValue("先保留这句尚未提交的说明")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "返回生成洞察设置" }));
    expect(screen.getByTestId("insights-setup")).toBeTruthy();
    examples();
    expect(screen.getByDisplayValue("先保留这句尚未提交的说明")).toBeTruthy();
    expect(view.props.onDraft).not.toHaveBeenCalled();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("retains the chosen domain on cancel and keeps disconnected generation unavailable", () => {
    const view = mount();
    fireEvent.click(screen.getByRole("button", { name: "生成洞察" }));
    expect(screen.queryByTestId("insights-intro")).toBeNull();
    expect(screen.getAllByRole("heading", { level: 1 }).map(node => node.textContent)).toEqual(["生成洞察"]);
    const domain = screen.getByRole("combobox", { name: "领域" }) as HTMLSelectElement;
    expect(document.activeElement).toBe(domain);
    fireEvent.change(domain, { target: { value: "communication" } });
    expect((screen.getByRole("combobox", { name: "要分析的对话" }) as HTMLSelectElement).disabled).toBe(true);
    const generate = screen.getByTestId("insights-run-generation") as HTMLButtonElement;
    expect(generate.disabled).toBe(true);
    fireEvent.click(generate);
    expect(screen.queryByTestId("insight-writing")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    expect(document.activeElement).toBe(screen.getByTestId("insights-generate"));
    fireEvent.click(screen.getByTestId("insights-generate"));
    expect((screen.getByRole("combobox", { name: "领域" }) as HTMLSelectElement).value).toBe("communication");
    fireEvent.click(screen.getByRole("button", { name: "返回助手洞察" }));
    expect(view.props.onBack).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "返回 KDNA 欢迎页" }));
    expect(view.props.onBack).toHaveBeenCalledTimes(1);
    expect(view.props.onDraft).not.toHaveBeenCalled();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("offers domain creation when none exist and drops an unavailable domain selection", () => {
    const view = mount({ domains: [], filterDomainId: "communication" });
    fireEvent.click(screen.getByTestId("insights-generate"));
    const create = screen.getByRole("button", { name: "新建领域" });
    expect(document.activeElement).toBe(create);
    expect(screen.queryByRole("combobox", { name: "领域" })).toBeNull();
    fireEvent.click(create);
    expect(view.props.onManageDomains).toHaveBeenCalledTimes(1);
    view.rerender(page({ ...view.props, domains: [{ id: "communication", name: "沟通表达", focus: "", sources: [], documentIds: [] }] }));
    expect((screen.getByRole("combobox", { name: "领域" }) as HTMLSelectElement).value).toBe("communication");
    view.rerender(page({ ...view.props, domains: [{ id: "learning", name: "学习", focus: "", sources: [], documentIds: [] }] }));
    expect((screen.getByRole("combobox", { name: "领域" }) as HTMLSelectElement).value).toBe("");
    expect((screen.getByTestId("insights-run-generation") as HTMLButtonElement).disabled).toBe(true);
  });

  it("keeps the quote and review state visible, revealing folded fields when validation needs them", () => {
    const view = mount(); examples(); const card = expand("writing");
    expect(within(card).getByText("短一点，但别把为什么删了。这里换成一个读者见过的例子。").closest("[hidden]")).toBeNull();
    expect(within(card).getByRole("heading", { name: "可以保留的标准 · 待你确认" })).toBeTruthy();
    expect(within(card).getByRole("button", { name: /^查看理由与适用范围/ }).textContent).toContain("还有一点待你确认");
    expect(within(card).queryByRole("heading", { name: "什么时候适用，什么时候不适用？" })).toBeNull();
    expect(within(card).queryByRole("button", { name: "忽略" })).toBeNull();
    expect(within(card).queryByRole("combobox", { name: "归入领域" })).toBeNull();
    details(card);
    expect(within(card).getByRole("heading", { name: "什么时候适用，什么时候不适用？" })).toBeTruthy();
    fireEvent.click(within(card).getByRole("button", { name: "修改这段理解" }));
    const standard = within(card).getByRole("textbox", { name: "可以保留的标准 · 待你确认" });
    expect(document.activeElement).toBe(standard);
    expect(within(card).queryByRole("textbox", { name: "用来解决什么问题？" })).toBeNull();
    const more = within(card).getByRole("button", { name: /^修改问题、理由与适用范围/ });
    fireEvent.click(more);
    const conditions = within(card).getByRole("textbox", { name: "什么时候适用，什么时候不适用？" });
    fireEvent.change(conditions, { target: { value: "" } });
    fireEvent.click(more);
    expect(within(card).queryByRole("textbox", { name: "什么时候适用，什么时候不适用？" })).toBeNull();
    fireEvent.click(within(card).getByRole("button", { name: "保留这次编辑" }));
    expect(within(card).getByRole("alert")).toBeTruthy();
    expect(more.getAttribute("aria-expanded")).toBe("true");
    expect(document.activeElement).toBe(conditions);
    fireEvent.change(conditions, { target: { value: "只给第一次接触主题的读者使用。" } });
    fireEvent.click(within(card).getByRole("button", { name: "保留这次编辑" }));
    expect(within(card).queryByRole("alert")).toBeNull();
    expect(within(card).getByText("只给第一次接触主题的读者使用。")).toBeTruthy();
    expect(view.props.onDraft).not.toHaveBeenCalled();
  });

  it("keeps per-record edits when cancelling another record, filtering, ignoring and restoring", () => {
    mount(); examples(); const first = expand(); const second = expand("writing");
    editWithDetails(first);
    fireEvent.change(within(first).getByLabelText("什么时候适用，什么时候不适用？"), { target: { value: "仅限这次需要同事决策的交接。" } });
    fireEvent.click(within(first).getByRole("button", { name: "保留这次编辑" }));
    editWithDetails(second);
    fireEvent.change(within(second).getByLabelText("你的补充或纠正"), { target: { value: "另一条记录仍在编辑中" } });
    editWithDetails(first);
    fireEvent.change(within(first).getByLabelText("什么时候适用，什么时候不适用？"), { target: { value: "这次将取消" } });
    fireEvent.click(within(first).getByRole("button", { name: "取消" }));
    details(first);
    expect(within(first).getByText("仅限这次需要同事决策的交接。")).toBeTruthy();
    expect(within(second).getByDisplayValue("另一条记录仍在编辑中")).toBeTruthy();
    organize(first);
    fireEvent.click(within(first).getByRole("button", { name: "忽略" }));
    fireEvent.change(screen.getByLabelText("按状态筛选"), { target: { value: "ignored" } });
    expect(screen.queryByTestId("insight-writing")).toBeNull();
    fireEvent.click(within(screen.getByTestId("insight-handoff")).getByRole("button", { name: "放回待查看" }));
    expect(screen.getByText("这个筛选下还没有记录")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "查看全部洞察" }));
    expect(screen.getByDisplayValue("另一条记录仍在编辑中")).toBeTruthy();
    expect(within(screen.getByTestId("insight-handoff")).getByText("仅限这次需要同事决策的交接。")).toBeTruthy();
  });

  it("exports the edited interpretation with original quote, reasoning, conditions and unresolved question", () => {
    const view = mount(); examples(); const card = expand();
    editWithDetails(card);
    fireEvent.change(within(card).getByLabelText("可以保留的标准 · 待你确认"), { target: { value: "有明确待决定事项时，先呈现选择及其影响。" } });
    fireEvent.change(within(card).getByLabelText("什么时候适用，什么时候不适用？"), { target: { value: "纯进度通知不在此范围内。" } });
    fireEvent.change(within(card).getByLabelText("你的补充或纠正"), { target: { value: "没有决定要作时，先说完成情况。" } });
    fireEvent.click(within(card).getByRole("button", { name: "保留这次编辑" }));
    organize(card);
    fireEvent.change(within(card).getByLabelText("归入领域"), { target: { value: "communication" } });
    const form = draft(card);
    const target = within(form).getByLabelText("草稿去向");
    expect(within(target).queryByRole("option", { name: "真实个人基础" })).toBeNull();
    expect(within(target).queryByRole("option", { name: "他人的示例作品" })).toBeNull();
    fireEvent.change(target, { target: { value: "sample-mine" } });
    fireEvent.click(within(form).getByRole("button", { name: "打开示例草稿" }));
    expect(view.props.onDraft).toHaveBeenCalledTimes(1);
    const result = vi.mocked(view.props.onDraft).mock.calls[0][0];
    expect(result).toMatchObject({ title: sample.title, targetDocumentId: sample.id, domainId: "communication", example: true,
      judgment: "有明确待决定事项时，先呈现选择及其影响。" });
    expect(result.why).toContain("不能说明所有汇报");
    expect(result.conditions).toContain("纯进度通知不在此范围内。");
    expect(result.conditions).toContain("这是本次交接的安排");
    expect(result.source).toContain("这次先把需要我决定的事放前面");
    expect(result.source).toContain("合成洞察示例");
    expect(result.source).toContain("没有决定要作时，先说完成情况。");
    expect(result.source).toContain("不代表已确认的用户长期标准");
    expect(fetch).not.toHaveBeenCalled();
  });

  it("refuses a target that changed into a real document after selection, without losing the draft", () => {
    const view = mount(); examples(); const form = draft(expand());
    fireEvent.change(within(form).getByLabelText("草稿去向"), { target: { value: sample.id } });
    view.rerender(page({ ...view.props, documents: [{ ...sample, example: false }, actual] }));
    fireEvent.click(within(form).getByRole("button", { name: "打开示例草稿" }));
    expect(view.props.onDraft).not.toHaveBeenCalled();
    expect(within(form).getByRole("alert").textContent).toContain("所选示例作品已不可用");
    fireEvent.change(within(form).getByLabelText("草稿去向"), { target: { value: "" } });
    fireEvent.click(within(form).getByRole("button", { name: "打开示例草稿" }));
    expect(view.props.onDraft).toHaveBeenCalledWith(expect.objectContaining({ example: true, targetDocumentId: undefined }));
  });

  it("keeps a failed handoff editable and retries only on the next explicit submit", () => {
    const onDraft = vi.fn().mockImplementationOnce(() => { throw new Error("fixture rejection"); });
    mount({ onDraft }); examples(); const form = draft(expand());
    fireEvent.change(within(form).getByLabelText("草稿名称"), { target: { value: "仍可修改的示例" } });
    fireEvent.click(within(form).getByRole("button", { name: "打开示例草稿" }));
    expect(within(form).getByRole("alert").textContent).toContain("内容仍保留");
    expect(within(form).getByDisplayValue("仍可修改的示例")).toBeTruthy();
    expect(onDraft).toHaveBeenCalledTimes(1);
    fireEvent.click(within(form).getByRole("button", { name: "打开示例草稿" }));
    expect(onDraft).toHaveBeenCalledTimes(2);
  });

  it("follows a changed navigation filter without resetting manual filters on a mode switch", () => {
    const view = mount(); examples(); const card = expand();
    organize(card);
    fireEvent.change(within(card).getByLabelText("归入领域"), { target: { value: "communication" } });
    view.rerender(page({ ...view.props, filterDomainId: "communication" }));
    expect(screen.queryByTestId("insight-writing")).toBeNull();
    view.rerender(page(view.props));
    expect(screen.getByTestId("insight-writing")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("按状态筛选"), { target: { value: "later" } });
    view.rerender(page({ ...view.props, active: false })); view.rerender(page(view.props));
    expect((screen.getByLabelText("按状态筛选") as HTMLSelectElement).value).toBe("later");
  });

  it("translates untouched examples without overwriting manual wording", async () => {
    mount(); examples(); const card = expand();
    editWithDetails(card);
    fireEvent.change(within(card).getByLabelText("你的补充或纠正"), { target: { value: "我的原文保持不变" } });
    await act(async () => { await i18n.changeLanguage("en"); });
    expect(screen.getByRole("heading", { name: "Example insights", level: 1 })).toBeTruthy();
    expect(screen.getByDisplayValue("我的原文保持不变")).toBeTruthy();
    expect(screen.getByText("Be concise without losing the reason")).toBeTruthy();
    fireEvent.keyDown(screen.getByDisplayValue("我的原文保持不变"), { key: "Escape" });
    expect(screen.queryByDisplayValue("我的原文保持不变")).toBeNull();
    expect(within(card).getByRole("button", { name: "Edit this interpretation" })).toBeTruthy();
  });

  it("returns focus to a visible control after ignoring or hiding, and translates status feedback", async () => {
    mount(); examples(); const card = expand();
    organize(card);
    await act(async () => { fireEvent.click(within(card).getByRole("button", { name: "忽略" })); });
    expect(document.activeElement).toBe(screen.getByTestId("insight-toggle-handoff"));
    await act(async () => { await i18n.changeLanguage("en"); });
    expect(screen.getByRole("status").textContent).toBe("Record status updated.");
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Back to insight setup" })); });
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "View example results" }));
  });
});
