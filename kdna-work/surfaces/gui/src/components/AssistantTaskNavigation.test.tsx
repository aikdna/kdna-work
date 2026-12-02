import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { InboxView } from "./InboxView";
import { AssistantTaskView } from "./AssistantTaskDetail";
import { TasksView } from "./TasksView";
import { initI18n } from "../i18n";
import * as api from "../api";
vi.mock("../api", async () => ({ ...(await vi.importActual("../api")), getInbox:vi.fn(),getInboxRouting:vi.fn(),getPersonas:vi.fn(),getConnectors:vi.fn(),getRecentChannels:vi.fn(),getUnrouted:vi.fn(),resolveInboxItem:vi.fn(),getTasks:vi.fn(),cancelTask:vi.fn() }));
initI18n();
const navigation = { session_navigation:"task" as const, assistant_task:{task_id:"t123456789abc", assistant_name:"向北", source:"desktop", recipient_name:"原手机"} };
const item = {id:"approval-a",session_id:"__task__t123456789abc",kind:"approval",title:"受控写入",body:"文件内容",state:"pending",session_exists:true,...navigation} as api.InboxItem;
const task = {task_id:navigation.assistant_task.task_id,session_id:item.session_id,text:"原请求内容",source:"desktop",state:"answered",result:"确定性完成",device_name:"原手机",inbox_item_id:item.id,attempts:1,...navigation} as api.DispatchedTask;
const snapshot = (rows:api.DispatchedTask[]) => ({ok:true,tasks:rows,counts:{},pending:[],running:[]});
const deferred=<T,>()=>{let resolve!:(value:T)=>void; const promise=new Promise<T>(r=>{resolve=r});return{promise,resolve};};
afterEach(()=>{cleanup();vi.clearAllMocks();});
beforeEach(()=>{
 vi.mocked(api.getInbox).mockResolvedValue([item]);vi.mocked(api.getTasks).mockResolvedValue(snapshot([task]));
 vi.mocked(api.getInboxRouting).mockResolvedValue([{channel:"slack",target:"channel"} as api.InboxBinding]);
 vi.mocked(api.getPersonas).mockResolvedValue([]);vi.mocked(api.getConnectors).mockResolvedValue([]);vi.mocked(api.getRecentChannels).mockResolvedValue([]);vi.mocked(api.getUnrouted).mockResolvedValue([]);
});
it("trusted task chip opens original task, never chat or Slack delivery",async()=>{
 const ordinary=vi.fn(), original=vi.fn();render(<InboxView onOpenSession={ordinary} onOpenAssistantTask={original}/>);
 fireEvent.click(await screen.findByRole("button",{name:"向北 · 原任务详情"}));expect(original).toHaveBeenCalledWith(task.task_id);expect(ordinary).not.toHaveBeenCalled();expect(api.resolveInboxItem).not.toHaveBeenCalled();
 expect(screen.queryByTestId("inbox-routing")).toBeNull();expect(screen.getByText(/向北.*本机.*原手机.*尚无手机接收确认/)).toBeTruthy();
});
it("ordinary session still opens and mixed routing labels only ordinary delivery",async()=>{
 vi.mocked(api.getInbox).mockResolvedValue([{...item,id:"ordinary",session_id:"normal",session_title:"普通工作",session_navigation:undefined,assistant_task:undefined},item]);
 const open=vi.fn();render(<InboxView onOpenSession={open} onOpenAssistantTask={vi.fn()}/>);fireEvent.click(await screen.findByRole("button",{name:"普通工作"}));expect(open).toHaveBeenCalledWith("normal","","cowork");expect(screen.getByTestId("inbox-routing").textContent).toContain("以下设置仅适用于普通事项");
});
it.each(["approval","question"] as const)("resolved %s is read-only and retains exact original task",async(kind)=>{
 vi.mocked(api.getInbox).mockImplementation(async(_sid,state)=>state==="pending"?[]:[{...item,kind,state:"resolved",resolution:"确认版"}]);const back=vi.fn();render(<InboxView onOpenSession={vi.fn()} onOpenAssistantTask={back} focusItemId={item.id} returnTaskId={task.task_id}/>);
 await screen.findByText("此事项已处理，仅供回看。");expect(screen.queryByRole("button",{name:"允许"})).toBeNull();expect(screen.queryByRole("textbox")).toBeNull();expect(screen.getByText("已记录：确认版")).toBeTruthy();
 fireEvent.click(screen.getByRole("button",{name:"返回原任务"}));expect(back).toHaveBeenCalledWith(task.task_id);expect(api.resolveInboxItem).not.toHaveBeenCalled();
});
it.each(["missing","wrong-task"])("%s focus can return without displaying another task",async(kind)=>{
 vi.mocked(api.getInbox).mockResolvedValue(kind==="missing"?[]:[{...item,assistant_task:{...navigation.assistant_task,task_id:"tffffffffffff"}}]);const back=vi.fn();render(<InboxView onOpenSession={vi.fn()} onOpenAssistantTask={back} focusItemId={item.id} returnTaskId={task.task_id}/>);
 await screen.findByText(/此事项当前不存在或已不可访问/);expect(screen.queryByText("受控写入")).toBeNull();fireEvent.click(screen.getByRole("button",{name:"返回原任务"}));expect(back).toHaveBeenCalledWith(task.task_id);
});
it("query failure is not resolved/missing and remains retryable",async()=>{
 vi.mocked(api.getInbox).mockRejectedValue(new Error("offline"));render(<InboxView onOpenSession={vi.fn()} onOpenAssistantTask={vi.fn()} focusItemId={item.id} returnTaskId={task.task_id}/>);
 await screen.findByText(/暂时无法查询此事项/);expect(screen.queryByText(/此事项当前不存在/)).toBeNull();expect(screen.getByTestId("inbox-pending-error-retry")).toBeTruthy();
});
it("unavailable association cannot open a session or answer",async()=>{
 vi.mocked(api.getInbox).mockResolvedValue([{...item,session_navigation:"unavailable",assistant_task:undefined}]);const open=vi.fn();render(<InboxView onOpenSession={open}/>);await screen.findByText(/原任务关联当前不可用/);expect(screen.queryByRole("button",{name:"允许"})).toBeNull();expect(open).not.toHaveBeenCalled();
});
it("late Inbox read or stale click after account change is ignored",async()=>{
 const pending=deferred<api.InboxItem[]>();vi.mocked(api.getInbox).mockReturnValueOnce(Promise.resolve([item])).mockReturnValue(pending.promise);
 const open=vi.fn();render(<InboxView onOpenSession={vi.fn()} onOpenAssistantTask={open}/>);const chip=await screen.findByRole("button",{name:"向北 · 原任务详情"});fireEvent(window,new Event(api.INBOX_CHANGED));fireEvent(window,new Event(api.WALL_CHANGED));fireEvent.click(chip);
 await act(async()=>pending.resolve([item]));expect(screen.queryByText("受控写入")).toBeNull();expect(open).not.toHaveBeenCalled();
});
it("detail reads exact task without compose and returns actual Inbox context",async()=>{
 const inbox=vi.fn();render(<AssistantTaskView taskId={task.task_id} onBack={vi.fn()} onOpenInbox={inbox}/>);await screen.findByText("原请求内容");expect(screen.getByText("确定性完成")).toBeTruthy();expect(screen.queryByRole("textbox")).toBeNull();
 fireEvent.click(screen.getByRole("button",{name:"查看结果与审批"}));expect(inbox).toHaveBeenCalledWith(item.id,task.task_id);expect(api.cancelTask).not.toHaveBeenCalled();expect(api.resolveInboxItem).not.toHaveBeenCalled();
});
it("missing detail association has safe return and no body",async()=>{
 vi.mocked(api.getTasks).mockResolvedValue(snapshot([{...task,session_navigation:undefined,assistant_task:undefined}]));const back=vi.fn();render(<AssistantTaskView taskId={task.task_id} onBack={back}/>);await screen.findByText(/当前无法查看原任务/);expect(screen.queryByText("原请求内容")).toBeNull();fireEvent.click(screen.getByRole("button",{name:"返回手机联系"}));expect(back).toHaveBeenCalledTimes(1);
});
it("late detail after account change shows no old body or actions",async()=>{
 const read=deferred<ReturnType<typeof snapshot>>();vi.mocked(api.getTasks).mockReturnValue(read.promise);render(<AssistantTaskView taskId={task.task_id} onBack={vi.fn()}/>);fireEvent(window,new Event(api.WALL_CHANGED));await act(async()=>read.resolve(snapshot([task])));expect(screen.queryByText("原请求内容")).toBeNull();expect(screen.queryByRole("button",{name:"查看结果与审批"})).toBeNull();
});
it("neighboring task list uses original detail and rejects stale clicks",async()=>{
 const open=vi.fn();render(<TasksView onOpenSession={open}/>);const button=await screen.findByRole("button",{name:"原任务详情"});fireEvent.click(button);expect(open).toHaveBeenCalledWith(task);fireEvent(window,new Event(api.WALL_CHANGED));fireEvent.click(button);expect(open).toHaveBeenCalledTimes(1);expect(screen.queryByText("原请求内容")).toBeNull();
});

it("assistant result notification has no misleading resolve/close action",async()=>{
 vi.mocked(api.getInbox).mockResolvedValue([{...item,kind:"notification",title:"任务完成",body:"最终结果"}]);render(<InboxView onOpenSession={vi.fn()} onOpenAssistantTask={vi.fn()}/>);
 await screen.findByText("这是原任务的结果记录，仅供查看。");expect(screen.getByText("最终结果")).toBeTruthy();expect(screen.queryByRole("button",{name:"关闭"})).toBeNull();expect(api.resolveInboxItem).not.toHaveBeenCalled();
});
it("a late approval response after account change cannot reload or show an old error",async()=>{
 const response=deferred<{ok:boolean}>();vi.mocked(api.resolveInboxItem).mockReturnValue(response.promise);
 render(<InboxView onOpenSession={vi.fn()} onOpenAssistantTask={vi.fn()}/>);fireEvent.click(await screen.findByRole("button",{name:"批准"}));expect(api.resolveInboxItem).toHaveBeenCalledTimes(1);
 fireEvent(window,new Event(api.WALL_CHANGED));await act(async()=>response.resolve({ok:true}));expect(api.getInbox).toHaveBeenCalledTimes(1);expect(screen.queryByText("受控写入")).toBeNull();
});
it("detail query error is focused and retryable, not reported as missing",async()=>{
 vi.mocked(api.getTasks).mockRejectedValueOnce(new Error("offline"));render(<AssistantTaskView taskId={task.task_id} onBack={vi.fn()}/>);
 const error=await screen.findByRole("alert");expect(error.textContent).toContain("暂时无法读取原任务");expect(document.activeElement).toBe(error);expect(screen.queryByText(/当前无法查看原任务/)).toBeNull();
 fireEvent.click(screen.getByRole("button",{name:"刷新"}));await screen.findByText("原请求内容");
});
it("late task list after account change cannot restore old rows",async()=>{
 const response=deferred<ReturnType<typeof snapshot>>();vi.mocked(api.getTasks).mockReturnValue(response.promise);render(<TasksView onOpenSession={vi.fn()}/>);
 fireEvent(window,new Event(api.WALL_CHANGED));await act(async()=>response.resolve(snapshot([task])));expect(screen.queryByText("原请求内容")).toBeNull();expect(screen.queryByRole("button",{name:"原任务详情"})).toBeNull();
});

const resultItem = (id:string, taskId=id) => ({...item,id,kind:"notification",title:`结果 ${id}`,body:`成品 ${id}`,assistant_task:{...navigation.assistant_task,task_id:taskId},assistant_task_result:true,assistant_result:{state:"answered",delivery_pending:true,delivery_retired:false}} as api.InboxItem);
it("two canonical results leave action count and remain browsable with ordinary notice action",async()=>{
 const a=resultItem("r1"), b=resultItem("r2"); const notice={...item,id:"notice",kind:"notification",title:"普通提醒",session_navigation:undefined,assistant_task:undefined} as api.InboxItem;
 vi.mocked(api.getInbox).mockResolvedValue([a,b,item,notice]);vi.mocked(api.resolveInboxItem).mockResolvedValue({ok:true});const back=vi.fn();render(<InboxView onOpenSession={vi.fn()} onOpenAssistantTask={back}/>);
 await screen.findByText("普通提醒");expect(screen.getByTestId("inbox-tab-pending").textContent).toBe("待处理2");expect(screen.queryByText("结果 r1")).toBeNull();
 fireEvent.click(screen.getByRole("button",{name:"关闭"}));expect(api.resolveInboxItem).toHaveBeenCalledWith("notice","seen");
 fireEvent.click(screen.getByTestId("inbox-tab-results"));await screen.findByText("结果 r1");expect(screen.getByText("结果 r2")).toBeTruthy();expect(screen.queryByText("普通提醒")).toBeNull();expect(screen.queryByRole("button",{name:"关闭"})).toBeNull();
 fireEvent.click(screen.getAllByRole("button",{name:"向北 · 原任务详情"})[0]);expect(back).toHaveBeenCalledWith("r1");expect(api.resolveInboxItem).toHaveBeenCalledTimes(1);
});
it("result focus opens results once and manual filter survives updates",async()=>{
 const r=resultItem("result",task.task_id);vi.mocked(api.getInbox).mockResolvedValue([r,item]);render(<InboxView onOpenSession={vi.fn()} onOpenAssistantTask={vi.fn()} focusItemId={r.id} returnTaskId={task.task_id}/>);
 await screen.findByText("结果 result");expect(screen.getByTestId("inbox-tab-results").getAttribute("aria-pressed")).toBe("true");expect(screen.getByTestId("inbox-item-focus")).toBeTruthy();
 const pendingTab=screen.getByTestId("inbox-tab-pending");pendingTab.focus();fireEvent.click(pendingTab);await screen.findByText("受控写入");fireEvent(window,new Event(api.TASKS_CHANGED));await act(async()=>{});expect(screen.getByTestId("inbox-tab-pending").getAttribute("aria-pressed")).toBe("true");expect(screen.queryByText("结果 result")).toBeNull();expect(document.activeElement).toBe(pendingTab);
});
it("approval to question to result updates without classifying resolved prompts as results",async()=>{
 let rows=[item];vi.mocked(api.getInbox).mockImplementation(async()=>rows);render(<InboxView onOpenSession={vi.fn()} onOpenAssistantTask={vi.fn()}/>);await screen.findByText("受控写入");
 rows=[{...item,state:"resolved"},{...item,id:"q",kind:"question",title:"选哪版"}];fireEvent(window,new Event(api.INBOX_CHANGED));await screen.findByText("选哪版");expect(screen.queryByText("受控写入")).toBeNull();expect(screen.getByTestId("inbox-tab-pending").textContent).toBe("待处理1");
 rows=rows.map(r=>({...r,state:"resolved"}));rows.push(resultItem("final"));fireEvent(window,new Event(api.INBOX_CHANGED));await screen.findByText("没有待处理事项。");expect(screen.getByTestId("inbox-tab-pending").textContent).toBe("待处理");fireEvent.click(screen.getByTestId("inbox-tab-results"));await screen.findByText("结果 final");expect(screen.queryByText("选哪版")).toBeNull();expect(api.resolveInboxItem).not.toHaveBeenCalled();
});
it("forged data and malformed classification do not hide actionable prompts",async()=>{
 vi.mocked(api.getInbox).mockResolvedValue([{...item,data:{assistant_task_result:true}},{...item,id:"malformed",assistant_task_result:true}]);render(<InboxView onOpenSession={vi.fn()} onOpenAssistantTask={vi.fn()}/>);await screen.findAllByText("受控写入");expect(screen.getByTestId("inbox-tab-pending").textContent).toBe("待处理2");fireEvent.click(screen.getByTestId("inbox-tab-results"));await screen.findByText("还没有可回看的助手任务结果。");
});
it("late results after account change cannot restore rows or counts",async()=>{
 const response=deferred<api.InboxItem[]>();vi.mocked(api.getInbox).mockReturnValue(response.promise);render(<InboxView onOpenSession={vi.fn()} onOpenAssistantTask={vi.fn()}/>);fireEvent(window,new Event(api.WALL_CHANGED));await act(async()=>response.resolve([resultItem("old")]));expect(screen.queryByText("结果 old")).toBeNull();expect(screen.getByTestId("inbox-tab-results").textContent).toBe("任务结果");
});


it.each(["configure", "pending"] as const)("a late first result read respects a newer manual %s choice",async(choice)=>{
 const response=deferred<api.InboxItem[]>();const result=resultItem("late",task.task_id);vi.mocked(api.getInbox).mockReturnValue(response.promise);
 render(<InboxView onOpenSession={vi.fn()} onOpenAssistantTask={vi.fn()} focusItemId={result.id} returnTaskId={task.task_id}/>);
 const chosen=screen.getByTestId(`inbox-tab-${choice}`);chosen.focus();fireEvent.click(chosen);
 await act(async()=>response.resolve([result]));expect(chosen.getAttribute("aria-pressed")).toBe("true");expect(document.activeElement).toBe(chosen);
 expect(screen.getByTestId("inbox-tab-results").textContent).toBe("任务结果1");expect(api.resolveInboxItem).not.toHaveBeenCalled();
});
it("keyboard focus without activation supersedes a pending automatic result focus",async()=>{
 const response=deferred<api.InboxItem[]>();const result=resultItem("late",task.task_id);vi.mocked(api.getInbox).mockReturnValue(response.promise);
 render(<InboxView onOpenSession={vi.fn()} onOpenAssistantTask={vi.fn()} focusItemId={result.id} returnTaskId={task.task_id}/>);
 const button=screen.getByTestId("inbox-tab-configure");button.focus();await act(async()=>response.resolve([result]));
 expect(screen.getByTestId("inbox-tab-pending").getAttribute("aria-pressed")).toBe("true");expect(document.activeElement).toBe(button);
});
it("a new explicit focus navigation can locate once after a previous manual choice",async()=>{
 const response=deferred<api.InboxItem[]>();const first=resultItem("first",task.task_id),second=resultItem("second",task.task_id);vi.mocked(api.getInbox).mockReturnValue(response.promise);
 const props={onOpenSession:vi.fn(),onOpenAssistantTask:vi.fn(),returnTaskId:task.task_id};const view=render(<InboxView {...props} focusItemId={first.id}/>);
 const configure=screen.getByTestId("inbox-tab-configure");configure.focus();fireEvent.click(configure);await act(async()=>response.resolve([first,second]));
 expect(configure.getAttribute("aria-pressed")).toBe("true");view.rerender(<InboxView {...props} focusItemId={second.id}/>);
 await screen.findByTestId("inbox-item-focus");expect(screen.getByTestId("inbox-item-focus").textContent).toContain("结果 second");expect(document.activeElement).toBe(screen.getByTestId("inbox-item-focus"));
});
