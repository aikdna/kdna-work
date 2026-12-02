import {act,cleanup,fireEvent,render,screen,waitFor} from "@testing-library/react";
import {afterEach,expect,it,vi} from "vitest";
import {ProjectWorkRecord} from "./ProjectWorkRecord";
import {initI18n} from "../i18n";
const api=vi.hoisted(()=>({messages:vi.fn(),inbox:vi.fn().mockResolvedValue([]),resolve:vi.fn()}));
vi.mock("../api",async(original)=>({...await original<any>(),getSessionMessages:api.messages,getInbox:api.inbox,resolveInboxItem:api.resolve}));
initI18n();afterEach(()=>{cleanup();vi.useRealTimers();vi.resetAllMocks();});
it("reads the explicit old attempt and its artifact chips never use the global current chat",async()=>{
  api.inbox.mockResolvedValue([]);api.messages.mockResolvedValue([{role:"assistant",content:"[交付](artifact:old/report.md)"}]);
  const open=vi.fn(),event=vi.fn();window.addEventListener("ocw-open-artifact",event);
  render(<ProjectWorkRecord sessionId="p#A#t1#attempt1" onBack={()=>{}} onOpenArtifact={open}/>);
  fireEvent.click(await screen.findByTestId("artifact-chip"));
  expect(api.messages).toHaveBeenCalledWith("p#A#t1#attempt1");expect(open).toHaveBeenCalledWith("old/report.md");expect(event).not.toHaveBeenCalled();
  expect(screen.queryByRole("textbox")).toBeNull();window.removeEventListener("ocw-open-artifact",event);
});
it("resolves only the original record's pending Inbox item and keeps failures visible",async()=>{
  api.messages.mockResolvedValue([]);api.resolve.mockRejectedValue(new Error("原请求已失效"));
  const row={kind:"approval",title:"旧执行批准",body:"",state:"pending",resolution:null,inbox:"default",created_at:"",resolved_at:null};
  api.inbox.mockResolvedValue([{...row,id:"old-prompt",session_id:"p#A#t1#attempt1"},{...row,id:"other-prompt",session_id:"p#B#conversation",title:"另一人批准"}]);
  render(<ProjectWorkRecord sessionId="p#A#t1#attempt1" onBack={()=>{}} onOpenArtifact={()=>{}} readOnly={false}/>);
  await screen.findByText("旧执行批准");expect(screen.queryByText("另一人批准")).toBeNull();
  fireEvent.click(screen.getByRole("button",{name:/^批准$|^Approve$/}));
  expect(api.resolve).toHaveBeenCalledWith("old-prompt","allow");await screen.findByText("原请求已失效");
});
it("keeps original pending records readable but stops resolving when that same source becomes inactive",async()=>{
  api.messages.mockResolvedValue([]);api.inbox.mockResolvedValue([{id:"old-prompt",session_id:"p#A#t1#attempt1",kind:"approval",title:"原批准记录",body:"原范围",state:"pending",resolution:null,inbox:"default",created_at:"",resolved_at:null}]);
  const view=render(<ProjectWorkRecord sessionId="p#A#t1#attempt1" onBack={()=>{}} onOpenArtifact={()=>{}} readOnly={false}/>);await screen.findByRole("button",{name:/^批准$|^Approve$/});
  view.rerender(<ProjectWorkRecord sessionId="p#A#t1#attempt1" onBack={()=>{}} onOpenArtifact={()=>{}} readOnly/>);
  expect(screen.getByText("原批准记录")).toBeTruthy();expect(screen.queryByRole("button",{name:/^批准$|^Approve$/})).toBeNull();expect(api.resolve).not.toHaveBeenCalled();
});
it("keeps pending plan file links on the original record source even when approvals are read-only",async()=>{
 const sid="p#A#t1#attempt1";
 api.messages.mockResolvedValue([]);api.inbox.mockResolvedValue([{id:"plan-old",session_id:sid,kind:"plan",title:"Approve the plan?",body:"[原计划文件](artifact:plan.md)",state:"pending",resolution:null,inbox:"default",created_at:"",resolved_at:null}]);
 const open=vi.fn(),event=vi.fn();window.addEventListener("ocw-open-artifact",event);
 render(<ProjectWorkRecord sessionId={sid} onBack={()=>{}} onOpenArtifact={open} readOnly/>);
 fireEvent.click(await screen.findByTestId("artifact-chip"));expect(open).toHaveBeenCalledWith("plan.md");expect(event).not.toHaveBeenCalled();expect(api.resolve).not.toHaveBeenCalled();
 window.removeEventListener("ocw-open-artifact",event);
});

it("reads only while a running record is visible, retains completion, and never polls finished history",async()=>{
 vi.useFakeTimers();api.inbox.mockResolvedValue([]);api.messages.mockResolvedValue([{role:"assistant",content:"第一次真实操作"}]);
 const view=render(<ProjectWorkRecord sessionId="p#A#t#1" onOpenArtifact={()=>{}} live/>);
 await act(async()=>{});expect(screen.getByText("第一次真实操作")).toBeTruthy();
 await act(async()=>{await vi.advanceTimersByTimeAsync(4000);});expect(api.messages).toHaveBeenCalledTimes(2);
 view.rerender(<ProjectWorkRecord sessionId="p#A#t#1" onOpenArtifact={()=>{}} live visible={false}/>);
 await act(async()=>{await vi.advanceTimersByTimeAsync(12000);});expect(api.messages).toHaveBeenCalledTimes(2);
 api.messages.mockResolvedValue([{role:"assistant",content:"完成后的真实回复"}]);
 view.rerender(<ProjectWorkRecord sessionId="p#A#t#1" onOpenArtifact={()=>{}} live={false}/>);
 await act(async()=>{});expect(screen.getByText("完成后的真实回复")).toBeTruthy();
 await act(async()=>{await vi.advanceTimersByTimeAsync(16000);});expect(api.messages).toHaveBeenCalledTimes(3);
});
it("a failed refresh keeps the observed record and a retry updates it in place",async()=>{
 api.inbox.mockResolvedValue([]);api.messages.mockResolvedValueOnce([{role:"assistant",content:"保留已读取内容"}]).mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce([{role:"assistant",content:"刷新后的内容"}]);
 render(<ProjectWorkRecord sessionId="p#A#t#1" onOpenArtifact={()=>{}}/>);
 await screen.findByText("保留已读取内容");fireEvent.click(screen.getByRole("button",{name:"刷新"}));
 await screen.findByText("工作过程暂时未能更新，以下保留上次读取的内容。");expect(screen.getByText("保留已读取内容")).toBeTruthy();
 fireEvent.click(screen.getByRole("button",{name:"刷新"}));await screen.findByText("刷新后的内容");
 expect(screen.queryByText("工作过程暂时未能更新，以下保留上次读取的内容。")).toBeNull();
});
it("drops late reads and pending decisions when the explicit record identity changes",async()=>{
 let finish!:(messages:any[])=>void;api.messages.mockReturnValueOnce(new Promise(resolve=>{finish=resolve;})).mockResolvedValueOnce([{role:"assistant",content:"B的记录"}]);api.inbox.mockResolvedValue([]);
 const view=render(<ProjectWorkRecord sessionId="p#A#t#1" onOpenArtifact={()=>{}}/>);
 view.rerender(<ProjectWorkRecord sessionId="p#B#t#2" onOpenArtifact={()=>{}}/>);
 await screen.findByText("B的记录");await act(async()=>finish([{role:"assistant",content:"A迟到记录"}]));
 await waitFor(()=>expect(screen.queryByText("A迟到记录")).toBeNull());expect(api.resolve).not.toHaveBeenCalled();
});


it("holds initial reading until the exact attempt content is committed, without blocking later refreshes",async()=>{
 let finish!:(rows:any[])=>void;api.inbox.mockResolvedValue([]);
 api.messages.mockReturnValueOnce(new Promise(resolve=>{finish=resolve;})).mockResolvedValue([{role:"assistant",content:"后续记录刷新"}]);
 const release=vi.fn(()=>expect(screen.getByText("已提交的原执行历史")).toBeTruthy()),begin=vi.fn(()=>release);
 const view=render(<ProjectWorkRecord sessionId="p#A#t#1" onOpenArtifact={()=>{}} onInitialRead={begin}/>);
 expect(begin).toHaveBeenCalledTimes(1);expect(release).not.toHaveBeenCalled();
 await act(async()=>finish([{role:"assistant",content:"已提交的原执行历史"}]));
 expect(release).toHaveBeenCalledTimes(1);
 fireEvent.click(screen.getByRole("button",{name:"刷新"}));await screen.findByText("后续记录刷新");
 expect(begin).toHaveBeenCalledTimes(1);view.unmount();expect(release).toHaveBeenCalledTimes(1);
});

it("releases failed initial history and can retry without leaving hidden records pending",async()=>{
 api.inbox.mockResolvedValue([]);api.messages.mockRejectedValueOnce(new Error("offline"));
 const releases:Array<ReturnType<typeof vi.fn>>=[];
 const begin=vi.fn(()=>{const release=vi.fn();releases.push(release);return release;});
 const renderRecord=(visible=true)=><ProjectWorkRecord sessionId="p#A#t#1" visible={visible} onOpenArtifact={()=>{}} onInitialRead={begin}/>;
 const view=render(renderRecord());
 await waitFor(()=>expect(releases[0]).toHaveBeenCalledTimes(1));expect(screen.getByRole("alert")).toBeTruthy();
 let finish!:(rows:any[])=>void;api.messages.mockReturnValue(new Promise(resolve=>{finish=resolve;}));
 view.rerender(renderRecord(false));view.rerender(renderRecord());
 expect(begin).toHaveBeenCalledTimes(1); // settled error is already readable, even on show
 fireEvent.click(screen.getByRole("button",{name:"刷新"}));
 expect(begin).toHaveBeenCalledTimes(2);expect(releases[1]).not.toHaveBeenCalled();
 await act(async()=>finish([{role:"assistant",content:"重读成功的原历史"}]));
 await screen.findByText("重读成功的原历史");expect(releases[1]).toHaveBeenCalledTimes(1);
});

it("retires a hidden source wait and ignores its late read after another source opens",async()=>{
 const finishes:Array<(rows:any[])=>void>=[];api.inbox.mockResolvedValue([]);
 api.messages.mockImplementation(()=>new Promise(resolve=>finishes.push(resolve)));
 const aRelease=vi.fn(),bRelease=vi.fn(),aBegin=vi.fn(()=>aRelease),bBegin=vi.fn(()=>bRelease);
 const view=render(<ProjectWorkRecord sessionId="p#A#t#1" onOpenArtifact={()=>{}} onInitialRead={aBegin}/>);
 view.rerender(<ProjectWorkRecord sessionId="p#A#t#1" visible={false} onOpenArtifact={()=>{}} onInitialRead={aBegin}/>);
 expect(aRelease).toHaveBeenCalledTimes(1);
 view.rerender(<ProjectWorkRecord sessionId="p#B#t#2" onOpenArtifact={()=>{}} onInitialRead={bBegin}/>);
 await act(async()=>finishes[0]([{role:"assistant",content:"迟到的A"}]));
 expect(bRelease).not.toHaveBeenCalled();expect(screen.queryByText("迟到的A")).toBeNull();
 await act(async()=>finishes[1]([{role:"assistant",content:"B的已提交历史"}]));
 expect(bRelease).toHaveBeenCalledTimes(1);expect(aRelease).toHaveBeenCalledTimes(1);
});
