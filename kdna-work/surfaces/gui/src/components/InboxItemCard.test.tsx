import {afterEach,expect,it,vi} from "vitest";
import {act,cleanup,fireEvent,render,screen} from "@testing-library/react";
import {initI18n} from "../i18n";
import type {InboxItem} from "../api";
import {InboxItemCard} from "./InboxItemCard";
import {ArtifactOpenContext} from "./Markdown";

initI18n();

// R3: an answered card used to echo the raw answer token. The buttons post machine strings
// ("allow" / "deny" / "project_scope" / "always_task", or a JSON body for folder/plan cards),
// the server stores them verbatim, and the resolved card printed them straight back — so a
// Chinese user read "已记录：allow". The label must be the SAME copy the button carried, and a
// typed answer (a question) must stay verbatim.
const item = (over: Partial<InboxItem>): InboxItem => ({
  id: "i1", session_id: "s1", kind: "approval", title: "启动项目「费用汇总工具」", body: "",
  state: "resolved", resolution: null, inbox: "default", created_at: "", resolved_at: "",
  data: { tool: "delegate_project_task" },
  ...over,
} as InboxItem);

afterEach(() => cleanup());

it("R3: a resolved approval prints the button's own words, never the answer token", () => {
  render(<InboxItemCard item={item({ resolution: "allow" })} onResolve={() => {}} />);
  expect(screen.getByText(/已记录：允许一次/)).toBeTruthy();
  expect(screen.queryByText(/allow/)).toBeNull();
});

it("R3: a resolved project-scope answer prints the scope label", () => {
  render(<InboxItemCard item={item({ resolution: "project_scope" })} onResolve={() => {}} />);
  expect(screen.getByText(/已记录：授权这个项目/)).toBeTruthy();
  expect(screen.queryByText(/project_scope/)).toBeNull();
});

it("R3: a folder grant prints the grant label, not the JSON body", () => {
  render(<InboxItemCard item={item({ kind: "directory",
    resolution: JSON.stringify({ granted: true, path: "/tmp/x", writable: false }),
    data: { path: "/tmp/x", writable: false } })} onResolve={() => {}} />);
  expect(screen.getByText(/已记录：授权/)).toBeTruthy();
  expect(screen.queryByText(/granted/)).toBeNull();
});

it("R3: a typed answer stays verbatim (the user's own words)", () => {
  render(<InboxItemCard item={item({ kind: "question", resolution: "把 3 页改成 2 页", data: undefined })}
    onResolve={() => {}} />);
  expect(screen.getByText(/已记录：把 3 页改成 2 页/)).toBeTruthy();
});

it("steps through grouped questions, lets users step back to change an answer, and submits directly without an extra review screen", async () => {
  let acknowledge!: () => void;
  const onResolve = vi.fn(() => new Promise<void>(resolve => { acknowledge = resolve; }));
  const questions = [
    { header: "天数", question: "玩几天？", options: ["三天", "四天"], allow_text: false },
    { header: "同行人", question: "和谁一起？", options: ["两位大人", "亲子"], allow_text: false },
  ];
  const pending = item({ kind: "question", state: "pending", questions, data: undefined });
  const view = render(<InboxItemCard item={pending} onResolve={onResolve} />);
  // Single-select step 1 advances immediately.
  fireEvent.click(screen.getByRole("button", { name: "三天" }));
  expect(document.activeElement).toBe(screen.getByRole("heading", { name: "和谁一起？" }));
  // Step back preserves the prior choice so the user can revise it before finishing.
  fireEvent.click(screen.getByRole("button", { name: "上一题" }));
  expect(screen.getByRole("button", { name: "三天" }).getAttribute("aria-pressed")).toBe("true");
  fireEvent.click(screen.getByRole("button", { name: "四天" }));
  expect(onResolve).not.toHaveBeenCalled();
  // Skipping the final step submits directly — no redundant "核对回答" review screen.
  const skip = screen.getByRole("button", { name: "跳过这题" });
  fireEvent.click(skip);
  fireEvent.click(skip);
  expect(screen.queryByRole("heading", { name: "核对回答" })).toBeNull();
  expect(onResolve).toHaveBeenCalledExactlyOnceWith("i1", JSON.stringify({ 天数: "四天" }));
  await act(async () => acknowledge());
  view.rerender(<InboxItemCard item={{ ...pending, state: "resolved", resolution: JSON.stringify({ 天数: "四天" }) }} onResolve={onResolve} />);
  expect(screen.getByText(/天数 · 四天/).textContent).toContain("同行人 · 已跳过");
  expect(screen.queryByTestId("question-submit")).toBeNull();
});

it("separates optional text from the direct submit CTA on a grouped multi-select final step", async () => {
  const onResolve = vi.fn();
  const questions = [
    { header: "天数", question: "玩几天？", options: ["三天", "四天"], allow_text: false },
    {
      header: "游玩偏好",
      question: "这次出行更看重哪类体验？",
      options: [
        { label: "经典人文", description: "博物院与古迹", recommended: true },
        { label: "轻松慢游", description: "少走路少早起" },
      ],
      multi: true,
      allow_text: true,
    },
  ];
  const pending = item({ kind: "question", state: "pending", questions, data: undefined });
  render(<InboxItemCard item={pending} onResolve={onResolve} />);

  fireEvent.click(screen.getByRole("button", { name: "三天" }));
  // Multi-select step explicitly signals "多选" and uses a direct submit button (never "核对回答").
  expect(screen.getByTestId("question-stepper").textContent).toContain("多选");
  expect(screen.queryByRole("button", { name: "核对回答" })).toBeNull();
  const submit = screen.getByTestId("question-submit");
  expect(submit).toHaveProperty("disabled", true);
  expect(submit.textContent).toBe("提交回答");

  fireEvent.click(screen.getByRole("button", { name: /轻松慢游/ }));
  expect(submit).toHaveProperty("disabled", false);
  expect(submit.textContent).toBe("提交回答（已选 1 项）");
  // Clicking submit resolves immediately without an intermediate review screen.
  fireEvent.click(submit);
  expect(onResolve).toHaveBeenCalledExactlyOnceWith(
    "i1",
    JSON.stringify({ 天数: "三天", 游玩偏好: "轻松慢游" }),
  );
});

const parkedPlan = (extra: Partial<InboxItem> = {}) => item({
  id: "plan-original-item", session_id: "source-session-a", kind: "plan",
  title: "Approve the plan?", state: "pending", data: undefined,
  body: "## 核对材料\n\n- 保留原稿\n\n| 步骤 | 结果 |\n| --- | --- |\n| 核对 | 清单 |",
  ...extra,
});

it("renders a parked plan's system heading and Markdown in the product language", () => {
  const onResolve = vi.fn();
  render(<InboxItemCard item={parkedPlan()} onResolve={onResolve} />);
  expect(screen.getByText("计划")).toBeTruthy();
  expect(screen.getByText("请确认这个计划")).toBeTruthy();
  expect(screen.getByRole("heading", { name: "核对材料" })).toBeTruthy();
  expect(screen.getByRole("listitem").textContent).toBe("保留原稿");
  expect(screen.getByRole("table")).toBeTruthy();
  expect(screen.queryByText("plan")).toBeNull();
  expect(screen.queryByText("Approve the plan?")).toBeNull();
  expect(onResolve).not.toHaveBeenCalled();
});

it.each([
  ["批准", '{"approved":true,"mode":"interactive"}'],
  ["驳回", '{"approved":false,"feedback":""}'],
])("a parked plan %s preserves the exact original Inbox id and JSON decision", (label, decision) => {
  const onResolve = vi.fn();
  render(<InboxItemCard item={parkedPlan()} onResolve={onResolve}
    chip={<span>当前查看的是另一段会话 B</span>} />);
  fireEvent.click(screen.getByRole("button", { name: label }));
  expect(onResolve).toHaveBeenCalledTimes(1);
  expect(onResolve).toHaveBeenCalledWith("plan-original-item", decision);
});

it.each([
  [true, "批准"], [false, "驳回"],
])("a resolved plan keeps formatted history and no decision buttons (%s)", (approved, label) => {
  render(<InboxItemCard item={parkedPlan({ state: "resolved", resolution: JSON.stringify({ approved }) })}
    onResolve={vi.fn()} />);
  expect(screen.getByRole("heading", { name: "请确认这个计划" })).toBeTruthy();
  expect(screen.getByRole("table")).toBeTruthy();
  expect(screen.getByText(`已记录：${label}`)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "批准" })).toBeNull();
  expect(screen.queryByRole("button", { name: "驳回" })).toBeNull();
});

it("a read-only plan preserves its custom title and never exposes approval actions", () => {
  const onResolve = vi.fn();
  render(<InboxItemCard item={parkedPlan({ title: "创作者自己的计划名称" })} readOnly onResolve={onResolve} />);
  expect(screen.getByRole("heading", { name: "创作者自己的计划名称" })).toBeTruthy();
  expect(screen.getByRole("table")).toBeTruthy();
  expect(screen.queryByRole("button")).toBeNull();
  expect(onResolve).not.toHaveBeenCalled();
});

it("a parked plan file link carries its source session instead of the current chat", () => {
  const events: CustomEvent[] = [];
  const listener = (event: Event) => events.push(event as CustomEvent);
  window.addEventListener("ocw-open-artifact", listener);
  try {
    render(<InboxItemCard item={parkedPlan({ body: "[原会话材料](artifact:材料.md)" })} onResolve={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: /原会话材料/ }));
    expect(events).toHaveLength(1);
    expect(events[0].detail).toEqual({ path: "材料.md", sessionId: "source-session-a" });
  } finally { window.removeEventListener("ocw-open-artifact", listener); }
});

it("a parked plan uses its explicit preview context exactly once without a global event", () => {
  const open = vi.fn(), event = vi.fn();
  window.addEventListener("ocw-open-artifact", event);
  try {
    render(<ArtifactOpenContext.Provider value={open}>
      <InboxItemCard item={parkedPlan({ body: "[原会话材料](artifact:材料.md)" })} onResolve={vi.fn()} />
    </ArtifactOpenContext.Provider>);
    fireEvent.click(screen.getByRole("button", { name: /原会话材料/ }));
    expect(open).toHaveBeenCalledTimes(1);
    expect(open).toHaveBeenCalledWith("材料.md");
    expect(event).not.toHaveBeenCalled();
  } finally { window.removeEventListener("ocw-open-artifact", event); }
});


it("localizes a legacy known kind without changing its approval or an unknown source kind",()=>{
  const resolve=vi.fn();
  const view=render(<InboxItemCard item={item({state:"pending",data:undefined,title:"原始审批说明"})} onResolve={resolve}/>);
  expect(screen.getByText("审批",{exact:true})).toBeTruthy();
  expect(screen.queryByText("approval",{exact:true})).toBeNull();
  fireEvent.click(screen.getByRole("button",{name:"批准"}));
  expect(resolve).toHaveBeenCalledWith("i1","allow");
  view.rerender(<InboxItemCard item={item({state:"pending",kind:"external_custom" as InboxItem["kind"],data:undefined,title:"原始来源标题"})} onResolve={resolve}/>);
  expect(screen.getByText("external_custom",{exact:true})).toBeTruthy();
  expect(screen.getByText("原始来源标题",{exact:true})).toBeTruthy();
  expect(resolve).toHaveBeenCalledTimes(1);
});
