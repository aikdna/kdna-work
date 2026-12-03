import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import {act} from "@testing-library/react";
import { Composer } from "./Composer";
import { PromotionDialog } from "../projectPromotion";
import i18n, { initI18n } from "../i18n";
import * as tauri from "../tauri";

initI18n();

const props = (
  extra: Partial<Omit<Parameters<typeof Composer>[0], "onSend">> = {},
) => ({
  mode: "interactive", model: "gpt-5.6-sol", running: false, connected: true,
  sessionId: "s1", resetKey: "s1", onSend: vi.fn(), onInterrupt: vi.fn(),
  onModeChange: vi.fn(), onModelChange: vi.fn(), ...extra,
});

const recents = [
  { path: "/Users/me/Projects/handbook", name: "handbook", exists: true },
  // Both of these used to render as clickable rows (D5 cleanup).
  { path: "/Users/me/Gone", name: "Gone", exists: false },
  { path: "/private/tmp/kdna-ci-ws", name: "kdna-ci-ws", exists: true },
];

beforeEach(async () => {
  await i18n.changeLanguage("zh");
  vi.stubGlobal("fetch", vi.fn(async () => ({
    ok: true,
    json: async () => ({ workspaces: recents }),
  })));
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it("returns promotion cancellation to the persistent attachment trigger after a click without focus", async () => {
  vi.spyOn(HTMLElement.prototype, "getClientRects").mockReturnValue([{}] as unknown as DOMRectList);
  function Scene() {
    const [open, setOpen] = useState(false);
    return <><Composer {...props({ onPromoteToProject: () => setOpen(true) })}/>
      <PromotionDialog open={open} view={{ name: "Review", goal: "Check materials", owner: "", roles: [], criteria: [] }}
        choice="create" onChoice={() => {}} onConfirm={() => {}} onClose={() => setOpen(false)}/></>;
  }
  render(<Scene/>);
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "原会话草稿" } });
  const trigger = screen.getByRole("button", { name: i18n.t("composer.attach") });
  expect(document.activeElement).toBe(document.body);
  fireEvent.click(trigger);
  fireEvent.click(screen.getByText(i18n.t("projects.promoteEntry")));
  expect(screen.getByRole("dialog").contains(document.activeElement)).toBe(true);
  fireEvent.keyDown(document.activeElement!, { key: "Escape" });
  await waitFor(() => expect(document.activeElement).toBe(trigger));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.getByRole("textbox")).toHaveProperty("value", "原会话草稿");
});

it('synchronous transport failure and missing acknowledgement preserve full text and attachments',async()=>{
 const attachment={kind:'text' as const,name:'账单.csv',text:'分类,金额\n餐饮,12'};
 const onSend=vi.fn().mockImplementationOnce(()=>{throw Error('socket closing');});
 const base=props();const view=render(<Composer {...base} onSend={onSend} prefill={{nonce:1,text:'分析费用',attachments:[attachment]}}/>);
 await screen.findByText('账单.csv');fireEvent.click(screen.getByRole('button',{name:'发送'}));
 expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('分析费用');expect(screen.getByText('账单.csv')).toBeTruthy();
 let settle!:(accepted:boolean)=>void;onSend.mockReturnValueOnce(new Promise<boolean>(resolve=>{settle=resolve;}));
 fireEvent.click(screen.getByRole('button',{name:'发送'}));expect((screen.getByRole('button',{name:'发送'}) as HTMLButtonElement).disabled).toBe(true);
 await act(async()=>settle(false));expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('分析费用');expect(screen.getByText('账单.csv')).toBeTruthy();
 view.rerender(<Composer {...base} onSend={onSend} acceptedSubmission={{id:'accepted-after-reconnect',text:'分析费用',attachments:[attachment]}}/>);
 expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('');expect(screen.queryByText('账单.csv')).toBeNull();
});
it('a late accepted receipt cannot erase a newer draft',async()=>{
 let settle!:(accepted:boolean)=>void;const onSend=vi.fn(()=>new Promise<boolean>(resolve=>{settle=resolve;}));
 const base=props();const view=render(<Composer {...base} onSend={onSend}/>);
 fireEvent.change(screen.getByRole('textbox'),{target:{value:'原消息'}});fireEvent.click(screen.getByRole('button',{name:'发送'}));
 fireEvent.change(screen.getByRole('textbox'),{target:{value:'接着写的新想法'}});
 await act(async()=>settle(true));view.rerender(<Composer {...base} onSend={onSend} acceptedSubmission={{id:'accepted-original',text:'原消息'}}/>);
 expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('接着写的新想法');
});

describe("Composer first screen (D2–D4)", () => {
  // First-screen settings share the input card's bottom layer, separate from its action row.
  // There is still exactly one of each control; the segment control belongs to SessionIntro.
  it("keeps 空间/权限 together below the writing actions without a standing AI footer", () => {
    render(
      <Composer
        {...props({
          firstScreen: { spaceLabel: "默认空间", onPickSpace: vi.fn(async () => null) },
          placeholder: i18n.t("composer.placeholder"),
        })}
      />,
    );
    // The segment control is the hero's now (SessionIntro), never a second copy here.
    expect(screen.queryByTestId("first-screen-segments")).toBeNull();
    // D3 + D13: the general prompt carries the two real prefix hints inside it, and the
    // hint line under the box is gone for good.
    expect(screen.getByRole("textbox").getAttribute("placeholder")).toBe(
      "描述你想完成的任务" +
        i18n.t("composer.placeholderHints", {
          mention: i18n.t("composer.hintMention"),
          slash: i18n.t("composer.hintSlash"),
        }),
    );
    expect(screen.getByRole("textbox").getAttribute("placeholder")).toContain("@ 引用材料");
    expect(screen.getByRole("textbox").getAttribute("placeholder")).toContain("/ 调用工具");
    expect(screen.queryByTestId("first-screen-hints")).toBeNull();
    // D4, regrouped by D18: 空间 + 权限 live in the strip, and there is exactly one of each.
    expect(screen.getByTestId("space-menu").textContent).toContain("空间：默认空间");
    expect(screen.getByTestId("permission-menu").textContent).toContain("权限：每步先问我");
    expect(screen.getAllByTestId("permission-menu")).toHaveLength(1);
    expect(screen.getAllByTestId("space-menu")).toHaveLength(1);
    expect(screen.getByTestId("composer-strip").contains(screen.getByTestId("space-menu"))).toBe(true);
    expect(screen.getByTestId("composer-strip").contains(screen.getByTestId("permission-menu"))).toBe(true);
    // …and the box's own row no longer carries either of them.
    expect(screen.getByTestId("composer-row").contains(screen.getByTestId("space-menu"))).toBe(false);
    expect(screen.getByTestId("composer-row").contains(screen.getByTestId("permission-menu"))).toBe(false);
    // Owner 2026-10-03: the input card has no standing AI notice underneath it.
    expect(screen.queryByTestId("composer-ai-notice")).toBeNull();
    expect(screen.queryByTestId("first-screen-footer")).toBeNull();
    expect(screen.queryByTestId("space-footer")).toBeNull();
  });

  it("opening 空间 shows a popover with 选择文件夹… and only usable recents", async () => {
    render(
      <Composer
        {...props({
          firstScreen: { spaceLabel: "默认空间", onPickSpace: vi.fn(async () => null) },
        })}
      />,
    );
    fireEvent.click(screen.getByTestId("space-menu"));
    expect(screen.getByTestId("space-popover")).toBeTruthy();
    expect(screen.getByTestId("space-choose-folder").textContent).toContain("选择文件夹…");
    await waitFor(() => expect(screen.getAllByTestId("space-recent")).toHaveLength(1));
    expect(screen.getByTestId("space-recent").textContent).toContain("handbook");
    // A modal would have covered the app; a popover must not.
    expect(document.querySelector(".gate-overlay")).toBeNull();
  });

  it("adopting a recent folder goes through the supplied setWorkspace path", async () => {
    const onPickSpace = vi.fn(async (_path: string) => null);
    render(
      <Composer
        {...props({
          firstScreen: { spaceLabel: "默认空间", onPickSpace },
        })}
      />,
    );
    fireEvent.click(screen.getByTestId("space-menu"));
    await waitFor(() => expect(screen.getAllByTestId("space-recent")).toHaveLength(1));
    fireEvent.click(screen.getByTestId("space-recent"));
    await waitFor(() => expect(onPickSpace).toHaveBeenCalledWith("/Users/me/Projects/handbook"));
  });

  it("keeps a failed adoption visible in the popover and leaves it open", async () => {
    const onPickSpace = vi.fn(async () => "无法打开该文件夹");
    render(
      <Composer
        {...props({
          firstScreen: { spaceLabel: "默认空间", onPickSpace },
        })}
      />,
    );
    fireEvent.click(screen.getByTestId("space-menu"));
    await waitFor(() => expect(screen.getAllByTestId("space-recent")).toHaveLength(1));
    fireEvent.click(screen.getByTestId("space-recent"));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("无法打开该文件夹"));
    expect(screen.getByTestId("space-popover")).toBeTruthy();
  });

  it("shows a workspace picker failure locally and lets the user enter a path", async () => {
    const choose = vi.spyOn(tauri, "chooseFolder").mockRejectedValue(new Error("native failure details"));
    const onPickSpace = vi.fn(async (_path: string) => null);
    render(<Composer {...props({ firstScreen: { spaceLabel: "默认空间", onPickSpace } })} />);
    fireEvent.click(screen.getByTestId("space-menu"));
    fireEvent.click(screen.getByTestId("space-choose-folder"));
    expect((await screen.findByRole("alert")).textContent).toBe("无法打开文件夹选择器。请输入文件夹路径。");
    expect(choose).toHaveBeenCalledWith(true);
    expect(onPickSpace).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("space-enter-path"));
    const input = screen.getByTestId("space-folder-path");
    fireEvent.change(input, { target: { value: "/manual/workspace" } });
    fireEvent.submit(input.closest("form")!);
    await waitFor(() => expect(onPickSpace).toHaveBeenCalledWith("/manual/workspace"));
  });

  it("keeps workspace picker cancellation quiet and opens only one pending picker", async () => {
    let settle!: (path: string | null) => void;
    const choose = vi.spyOn(tauri, "chooseFolder").mockReturnValue(new Promise(resolve => { settle = resolve; }));
    const onPickSpace = vi.fn(async () => null);
    render(<Composer {...props({ firstScreen: { spaceLabel: "默认空间", onPickSpace } })} />);
    fireEvent.click(screen.getByTestId("space-menu"));
    const control = screen.getByTestId("space-choose-folder");
    fireEvent.click(control);
    fireEvent.click(control);
    expect(choose).toHaveBeenCalledTimes(1);
    expect(control).toHaveProperty("disabled", true);
    await act(async () => settle(null));
    expect(control).toHaveProperty("disabled", false);
    expect(screen.getByTestId("space-popover")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(onPickSpace).not.toHaveBeenCalled();
  });

  it("keeps the typed workspace path when an older native picker later returns a path", async () => {
    let settle!: (path: string | null) => void;
    vi.spyOn(tauri, "chooseFolder").mockReturnValue(new Promise(resolve => { settle = resolve; }));
    const onPickSpace = vi.fn(async (_path: string) => null);
    render(<Composer {...props({ firstScreen: { spaceLabel: "默认空间", onPickSpace } })} />);
    fireEvent.click(screen.getByTestId("space-menu"));
    fireEvent.click(screen.getByTestId("space-choose-folder"));
    fireEvent.click(screen.getByTestId("space-enter-path"));
    const input = screen.getByTestId("space-folder-path");
    fireEvent.change(input, { target: { value: "/manual/workspace" } });
    await act(async () => settle("/late/native/selection"));
    expect(input).toHaveProperty("value", "/manual/workspace");
    expect(onPickSpace).not.toHaveBeenCalled();
    fireEvent.submit(input.closest("form")!);
    await waitFor(() => expect(onPickSpace).toHaveBeenCalledWith("/manual/workspace"));
  });

  it("without firstScreen the composer keeps its in-box pickers, and there is no strip", () => {
    render(<Composer {...props({ workspace: "/Users/me/Projects/handbook" })} />);
    expect(screen.queryByTestId("first-screen-footer")).toBeNull();
    expect(screen.queryByTestId("space-footer")).toBeNull();
    expect(screen.queryByTestId("composer-strip")).toBeNull();
    expect(screen.getByTestId("permission-menu")).toBeTruthy();
    expect(screen.getByTestId("composer-row").contains(screen.getByTestId("permission-menu"))).toBe(true);
  });

  it("keeps .composer as the first child of .composer-wrap when judgmentSlot is supplied", () => {
    const slot = <div data-testid="work-judgment-control">选择判断</div>;
    const { rerender } = render(
      <Composer
        {...props({
          firstScreen: { spaceLabel: "默认空间", onPickSpace: vi.fn(async () => null) },
          judgmentSlot: slot,
        })}
      />,
    );
    const wrap = screen.getByTestId("composer-wrap");
    const card = wrap.querySelector(":scope > .composer");
    expect(card).toBeTruthy();
    expect(wrap.firstElementChild).toBe(card);
    expect(screen.getByTestId("composer-strip").contains(screen.getByTestId("work-judgment-control"))).toBe(true);

    rerender(<Composer {...props({ workspace: "/Users/me/Projects/handbook", judgmentSlot: slot })} />);
    const wrap2 = screen.getByTestId("composer-wrap");
    const card2 = wrap2.querySelector(":scope > .composer");
    expect(card2).toBeTruthy();
    expect(wrap2.firstElementChild).toBe(card2);
    // Active conversation keeps [自动 | 自定义] inside the composer card's footer bar, never dangling outside.
    expect(screen.queryByTestId("composer-below")).toBeNull();
    const strip2 = screen.getByTestId("composer-strip");
    expect(card2?.contains(strip2)).toBe(true);
    expect(strip2.contains(screen.getByTestId("work-judgment-control"))).toBe(true);
  });

  it("clears textarea immediately on async send and restores draft with retry button only if ack fails", async () => {
    let settle!: (accepted: boolean) => void;
    const onSend = vi.fn(() => new Promise<boolean>((resolve) => { settle = resolve; }));
    render(<Composer {...props()} onSend={onSend} />);

    fireEvent.change(screen.getByRole("textbox"), { target: { value: "下午好" } });
    fireEvent.click(screen.getByRole("button", { name: "发送" }));
    // Immediate clear — no stuck text in the input box during normal in-flight send.
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("");
    expect(screen.queryByTestId("message-send-error")).toBeNull();

    // Genuine failure restores the unsent draft cleanly and surfaces a retry action.
    await act(async () => settle(false));
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("下午好");
    expect(screen.getByTestId("message-send-error")).toBeTruthy();
    expect(screen.getByTestId("message-send-retry")).toBeTruthy();
  });
});

describe("Composer space line (D2/D4 rev, D6 rev)", () => {
  it("marks a space the server confirmed as a git repository", () => {
    render(
      <Composer
        {...props({
          workspace: "/tmp/kdna-space",
          space: { label: "kdna-space", repo: true, onPick: vi.fn(async () => null) },
        })}
      />,
    );
    expect(screen.getByTestId("space-menu").textContent).toContain("kdna-space");
    expect(screen.getByTestId("space-repo").textContent).toBe("代码仓库");
    // Mid-session the two pickers share the box's left group (D16): one control each, never two.
    expect(screen.queryByTestId("space-footer")).toBeNull();
    expect(screen.getAllByTestId("space-menu")).toHaveLength(1);
    expect(screen.getAllByTestId("permission-menu")).toHaveLength(1);
  });

  it("keeps 空间 mid-session and leaves it out for a persona without a space", () => {
    const view = render(
      <Composer {...props({ workspace: "/tmp/x", space: { label: "x", onPick: vi.fn(async () => null) } })} />,
    );
    expect(screen.getByTestId("space-menu")).toBeTruthy();
    view.rerender(<Composer {...props({})} />);
    expect(screen.queryByTestId("space-menu")).toBeNull();
  });
});

it('assistant composer keeps a draft through a disconnect and has no standing AI footer',()=>{
 const base=props({minimal:true,modeReady:true});
 const {rerender}=render(<Composer {...base}/>);
 fireEvent.change(screen.getByRole('textbox'),{target:{value:'这条还没有发送'}});
 expect(screen.queryByTestId('composer-ai-notice')).toBeNull();
 rerender(<Composer {...base} connected={false} modeReady={false}/>);
 expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('这条还没有发送');
 expect((screen.getByRole('button',{name:'发送'}) as HTMLButtonElement).disabled).toBe(true);
 expect(base.onSend).not.toHaveBeenCalled();
 rerender(<Composer {...base}/>);
 expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('这条还没有发送');
 expect(base.onSend).not.toHaveBeenCalled();
});

describe("composer menus close without disturbing the draft",()=>{
 const usage={context:3840,byModel:{test:{input:3000,output:840,cache_read:0,cache_write:0}}};
 it("shows inline context ring next to permission and closes usage popover on Escape without disturbing draft",()=>{
  render(<Composer {...props({workspace:"/tmp/work",usage,contextWindow:128000})}/>);
  expect(screen.queryByTestId("composer-more")).toBeNull();
  fireEvent.change(screen.getByRole("textbox"),{target:{value:"保留这条草稿"}});
  const meter=screen.getByTestId("usage-chip");
  expect(meter.textContent).toContain("3%");
  meter.focus();fireEvent.click(meter);
  const popover=screen.getByTestId("usage-popover");
  expect(popover.textContent).toContain("上下文 3%");
  fireEvent.keyDown(meter,{key:"Escape"});
  expect(screen.queryByTestId("usage-popover")).toBeNull();
  expect(document.activeElement).toBe(meter);
  expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("保留这条草稿");
 });
 it("closes the attachment menu with Escape and restores its trigger",()=>{
  render(<Composer {...props()}/>);const trigger=screen.getByRole("button",{name:i18n.t("composer.attach")});trigger.focus();fireEvent.click(trigger);
  const item=screen.getByText(i18n.t("composer.attachImage"));item.focus();fireEvent.keyDown(item,{key:"Escape"});
  expect(screen.queryByText(i18n.t("composer.attachImage"))).toBeNull();expect(document.activeElement).toBe(trigger);
 });
 it("closes the space menu with Escape and restores its trigger",()=>{
  render(<Composer {...props({firstScreen:{spaceLabel:"工作目录",onPickSpace:async()=>null}})}/>);const trigger=screen.getByTestId("space-menu");trigger.focus();fireEvent.click(trigger);
  const item=screen.getByTestId("space-choose-folder");item.focus();fireEvent.keyDown(item,{key:"Escape"});
  expect(screen.queryByTestId("space-popover")).toBeNull();expect(document.activeElement).toBe(trigger);
 });
});
describe("native composer menu Escape without button focus",()=>{
 const blurFocus=()=>{(document.activeElement as HTMLElement)?.blur?.();expect(document.activeElement).toBe(document.body);};
 const sampleUsage={context:3840,byModel:{test:{input:3000,output:840,cache_read:0,cache_write:0}}};
 it.each(["unconfigured","busy-owner"])("exposes direct mic button in native mode (%s) without a hidden more menu",async state=>{
  vi.spyOn(tauri,"isTauri").mockReturnValue(true);
  vi.spyOn(tauri,"getDictationStatus").mockResolvedValue({recording:false,phase:state==="unconfigured"?"idle":"transcribing",owner:state==="unconfigured"?null:"another-owner",supported:true,model_verified:false,test_passed:false} as tauri.DictationStatus);
  const onConfigureVoiceInput=vi.fn();
  const base=props({onConfigureVoiceInput});render(<Composer {...base}/>);
  fireEvent.change(screen.getByRole("textbox"),{target:{value:"保留原生草稿"}});
  expect(screen.queryByTestId("composer-more")).toBeNull();
  const mic=screen.getByTestId("composer-voice-btn") as HTMLButtonElement;
  await waitFor(()=>expect(mic.disabled).toBe(state==="busy-owner"));
  expect(mic.getAttribute("aria-disabled")).toBe("true");
  if(state==="unconfigured"){
   fireEvent.click(mic);
   await waitFor(()=>expect(onConfigureVoiceInput).toHaveBeenCalledTimes(1));
  }
  expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("保留原生草稿");expect(base.onSend).not.toHaveBeenCalled();
 });
 it("dismisses inline usage popover even while focus remains on the document",()=>{
  render(<Composer {...props({usage:sampleUsage,contextWindow:128000})}/>);
  const usage=screen.getByTestId("usage-chip");fireEvent.click(usage);blurFocus();
  fireEvent.keyDown(document.body,{key:"Escape"});expect(screen.queryByTestId("usage-popover")).toBeNull();expect(document.activeElement).toBe(usage);
 });
 it.each(["attachment","space","permission"] as const)("dismisses the %s menu from body without changing its selection",kind=>{
  const base=props({firstScreen:{spaceLabel:"工作目录",onPickSpace:async()=>null}});render(<Composer {...base}/>);
  const trigger=kind==="attachment"?screen.getByRole("button",{name:i18n.t("composer.attach")}):screen.getByTestId(kind==="space"?"space-menu":"permission-menu");
  fireEvent.click(trigger);blurFocus();fireEvent.keyDown(document.body,{key:"Escape"});
  if(kind==="attachment")expect(screen.queryByText(i18n.t("composer.attachImage"))).toBeNull();
  else expect(trigger.getAttribute("aria-expanded")).toBe("false");
  expect(document.activeElement).toBe(trigger);expect(base.onModeChange).not.toHaveBeenCalled();expect(base.onSend).not.toHaveBeenCalled();
 });
 it("dismisses usage popover when a WebKit click leaves focus on the same composer's draft",()=>{
  render(<Composer {...props({usage:sampleUsage,contextWindow:128000})}/>);const draft=screen.getByRole("textbox");draft.focus();fireEvent.change(draft,{target:{value:"继续写"}});
  const trigger=screen.getByTestId("usage-chip");vi.spyOn(trigger,"focus").mockImplementationOnce(()=>{});
  fireEvent.click(trigger);expect(document.activeElement).toBe(draft);
  fireEvent.keyDown(draft,{key:"Escape"});expect(screen.queryByTestId("usage-popover")).toBeNull();expect(document.activeElement).toBe(trigger);expect((draft as HTMLTextAreaElement).value).toBe("继续写");
 });
 it("leaves Escape to a different active dialog or inert background's owner",()=>{
  const view=render(<Composer {...props({usage:sampleUsage,contextWindow:128000})}/>);const trigger=screen.getByTestId("usage-chip");fireEvent.click(trigger);blurFocus();
  const dialog=document.createElement("div");dialog.setAttribute("role","dialog");dialog.setAttribute("aria-modal","true");document.body.append(dialog);
  const globalEscape=vi.fn();window.addEventListener("keydown",globalEscape);
  try{
   fireEvent.keyDown(document.body,{key:"Escape"});expect(screen.getByTestId("usage-popover")).toBeTruthy();expect(globalEscape).toHaveBeenCalledTimes(1);expect(document.activeElement).toBe(document.body);
   dialog.remove();view.container.inert=true;
   fireEvent.keyDown(document.body,{key:"Escape"});expect(screen.getByTestId("usage-popover")).toBeTruthy();expect(globalEscape).toHaveBeenCalledTimes(2);
  }finally{dialog.remove();view.container.inert=false;window.removeEventListener("keydown",globalEscape);}
 });
 it("opening a sibling closes usage popover, Escape dismisses that sibling, and unmount removes the fallback",()=>{
  const view=render(<Composer {...props({workspace:"/tmp/work",space:{label:"工作目录",onPick:async()=>null},usage:sampleUsage,contextWindow:128000})}/>);
  const usage=screen.getByTestId("usage-chip");fireEvent.click(usage);expect(document.activeElement).toBe(usage);
  const space=screen.getByTestId("space-menu");fireEvent.click(space);
  expect(screen.queryByTestId("usage-popover")).toBeNull();expect(screen.getByTestId("space-popover")).toBeTruthy();expect(document.activeElement).toBe(space);
  blurFocus();fireEvent.keyDown(document.body,{key:"Escape"});
  expect(screen.queryByTestId("space-popover")).toBeNull();expect(screen.queryByTestId("usage-popover")).toBeNull();expect(document.activeElement).toBe(space);
  fireEvent.click(usage);blurFocus();
  view.unmount();const globalEscape=vi.fn();window.addEventListener("keydown",globalEscape);
  try{fireEvent.keyDown(document.body,{key:"Escape"});expect(globalEscape).toHaveBeenCalledTimes(1);}finally{window.removeEventListener("keydown",globalEscape);}
 });
 it("only dismisses the latest fallback layer when the sibling's focus attempt fails",()=>{
  render(<Composer {...props({workspace:"/tmp/work",space:{label:"工作目录",onPick:async()=>null},usage:sampleUsage,contextWindow:128000})}/>);
  const usage=screen.getByTestId("usage-chip");fireEvent.click(usage);
  const space=screen.getByTestId("space-menu");vi.spyOn(space,"focus").mockImplementationOnce(()=>{});fireEvent.click(space);
  expect(document.activeElement).toBe(usage);expect(screen.getByTestId("usage-popover")).toBeTruthy();expect(screen.getByTestId("space-popover")).toBeTruthy();blurFocus();
  fireEvent.keyDown(document.body,{key:"Escape"});
  expect(screen.queryByTestId("space-popover")).toBeNull();expect(screen.getByTestId("usage-popover")).toBeTruthy();expect(document.activeElement).toBe(space);
  blurFocus();fireEvent.keyDown(document.body,{key:"Escape"});expect(screen.queryByTestId("usage-popover")).toBeNull();expect(document.activeElement).toBe(usage);
 });
});
it("outside dismissal closes usage popover and returns to the usage ring without sending a draft",()=>{
 const base=props({usage:{context:3840,byModel:{test:{input:3000,output:840,cache_read:0,cache_write:0}}},contextWindow:128000});
 render(<Composer {...base}/>);fireEvent.change(screen.getByRole("textbox"),{target:{value:"不要发送"}});
 const trigger=screen.getByTestId("usage-chip");trigger.focus();fireEvent.click(trigger);fireEvent.click(screen.getByTestId("usage-popover-backdrop"));
 expect(screen.queryByTestId("usage-popover")).toBeNull();expect(document.activeElement).toBe(trigger);expect(base.onSend).not.toHaveBeenCalled();expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("不要发送");
});

it("keeps project-bound workspace read-only while leaving shared permission and context ring available", () => {
  render(<Composer {...props({workspace:"/synthetic/project", space:{label:"project"}, usage:{context:3840,byModel:{test:{input:3000,output:840,cache_read:0,cache_write:0}}}, contextWindow:128000})}/>);
  expect(screen.queryByTestId("space-menu")).toBeNull();
  expect(screen.queryByTestId("composer-more")).toBeNull();
  expect(screen.getByTitle(i18n.t("composer.spaceLabel", {space:"project"})).textContent).toContain("project");
  expect(screen.getByTestId("permission-menu")).toBeTruthy();
  expect(screen.getByTestId("usage-chip").textContent).toContain("3%");
});
