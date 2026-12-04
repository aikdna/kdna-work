import {act,cleanup,fireEvent,render,screen,waitFor} from "@testing-library/react";
import {afterEach,beforeEach,expect,it,vi} from "vitest";
import {EmployeeView} from "./EmployeeView";
import {initI18n} from "../i18n";
import type {ProjectDetailLike,RecordTarget} from "../projectBoard";
const api=vi.hoisted(()=>({messages:vi.fn(),inbox:vi.fn(),resolve:vi.fn()}));
vi.mock("../api",async(original)=>({...await original<any>(),getSessionMessages:api.messages,getInbox:api.inbox,resolveInboxItem:api.resolve}));
initI18n();
beforeEach(()=>{api.messages.mockImplementation(async(sid:string)=>[{role:"assistant",content:`过程 ${sid}`}]);api.inbox.mockResolvedValue([]);});
afterEach(()=>{cleanup();vi.resetAllMocks();});
const detail=():ProjectDetailLike=>({project:{id:"p",status:"active",tasks:[{id:"tA",title:"A实际工作",assignee:"A",status:"running",runs:[{session_id:"p#A#tA#1",status:"running"}]},{id:"tB",title:"B的工作",assignee:"B",status:"queued"}]},members:[{id:"A",name:"小林",role:"member",status:"active",conversation_writable:true},{id:"B",name:"小李",role:"member",status:"active",conversation_writable:true}]});
const target:RecordTarget={projectId:"p",memberId:"A",taskId:"tA",sessionId:"p#A#tA#1"};
function openRecord(taskId: string) {
  const row=screen.getByTestId(`employee-work-record-${taskId}`).closest("details")!;
  expect(row.open).toBe(false);
  row.open=true;
  fireEvent(row,new Event("toggle"));
}
it("keeps real running and completed work in the middle beside the same sustained conversation",async()=>{
  const value=detail();const view=render(<EmployeeView detail={value} memberId="A"><textarea aria-label="本人持续交流" defaultValue="继续改"/></EmployeeView>);
  openRecord("tA");
  await screen.findByText("过程 p#A#tA#1");expect(screen.queryByText("B的工作")).toBeNull();
  expect(screen.queryByTestId("employee-surface-start")).toBeNull();expect(screen.queryByTestId("employee-surface-say")).toBeNull();
  const record=screen.getByTestId("project-work-record");
  value.project!.tasks![0]={...value.project!.tasks![0],status:"reported",runs:[{session_id:target.sessionId,status:"reported"}]};
  api.messages.mockResolvedValue([{role:"assistant",content:"已整理完原材料"}]);
  view.rerender(<EmployeeView detail={value} memberId="A"><textarea aria-label="本人持续交流" defaultValue="继续改"/></EmployeeView>);
  await screen.findByText("已整理完原材料");expect(screen.getByTestId("project-work-record")).toBe(record);
  expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("继续改");
});
it("never hides the direct conversation because tasks are queued or absent",()=>{
  render(<EmployeeView detail={detail()} memberId="B"><textarea aria-label="给小李发消息"/></EmployeeView>);
  expect(screen.getByRole("textbox")).toBeTruthy();expect(screen.queryByTestId("employee-surface-start")).toBeNull();expect(api.messages).not.toHaveBeenCalled();
});
it("does not invent an employee when the project has no members",()=>{
  render(<EmployeeView detail={{members:[],project:{id:"p",tasks:[]}}} memberId="missing"><p>不可混入的对话</p></EmployeeView>);
  expect(screen.getByTestId("employee-member-unavailable")).toBeTruthy();expect(screen.queryByText("不可混入的对话")).toBeNull();
});
it("retains A's old work after handoff without importing B's current run or status",async()=>{
  const value=detail();value.project!.tasks![0]={...value.project!.tasks![0],assignee:"B",status:"running",runs:[{session_id:target.sessionId,status:"reported"},{session_id:"p#B#tA#2",status:"running"}]};
  render(<EmployeeView detail={value} memberId="A"/>);
  openRecord("tA");
  await screen.findByText(`过程 ${target.sessionId}`);
  expect(api.messages).not.toHaveBeenCalledWith("p#B#tA#2");expect(screen.queryByText("进行中")).toBeNull();
  expect(screen.getByTestId("employee-surface").getAttribute("data-activity")).toBe("idle");
});
it("explicit record navigation expands only that person's exact attempt and files retain that source",async()=>{
  const value=detail();value.project!.tasks![0].runs!.push({session_id:"p#A#tA#2",status:"running"});
  api.messages.mockImplementation(async(sid:string)=>[{role:"assistant",content:sid===target.sessionId?"[原文件](artifact:old.md)":"当前工作"}]);
  const open=vi.fn();const view=render(<EmployeeView detail={value} memberId="A" onOpenArtifact={open}/>);
  await screen.findByText("当前工作");expect(api.messages).not.toHaveBeenCalledWith(target.sessionId);
  view.rerender(<EmployeeView detail={value} memberId="A" onOpenArtifact={open} recordSelection={{...target,key:1}}/>);
  fireEvent.click(await screen.findByTestId("artifact-chip"));expect(open).toHaveBeenCalledWith(target,"old.md");
  const old=document.querySelector(`details[data-session-id="${target.sessionId}"]`) as HTMLDetailsElement;
  old.open=false;fireEvent(old,new Event("toggle"));await waitFor(()=>expect(old.open).toBe(false));
  view.rerender(<EmployeeView detail={value} memberId="A" onOpenArtifact={open} recordSelection={{...target,key:2}}/>);
  await waitFor(()=>expect(old.open).toBe(true));
});
it("keeps approvals only on the current active latest running attempt, not on a handed-off or completed record",async()=>{
  const value=detail();api.inbox.mockResolvedValue([{id:"original-request",session_id:target.sessionId,kind:"approval",title:"原请求",body:"原范围",state:"pending",resolution:null,inbox:"default",created_at:"",resolved_at:null}]);
  const view=render(<EmployeeView detail={value} memberId="A"/>);
  openRecord("tA");
  await screen.findByRole("button",{name:"批准"});
  value.project!.tasks![0].assignee="B";
  view.rerender(<EmployeeView detail={value} memberId="A"/>);
  expect(screen.getByText("原请求")).toBeTruthy();expect(screen.queryByRole("button",{name:"批准"})).toBeNull();expect(api.resolve).not.toHaveBeenCalled();
});
it("does not paint A's late process in B's stream or accept an A selection there",async()=>{
  let finish!:(messages:any[])=>void;api.messages.mockReturnValueOnce(new Promise(resolve=>{finish=resolve;}));
  const value=detail();const view=render(<EmployeeView detail={value} memberId="A"/>);
  view.rerender(<EmployeeView detail={value} memberId="B" recordSelection={{...target,key:7}}><p>B的持续交流</p></EmployeeView>);
  await act(async()=>finish([{role:"assistant",content:"A迟到的过程"}]));
  expect(screen.queryByText("A迟到的过程")).toBeNull();expect(screen.queryByTestId("project-work-record")).toBeNull();expect(screen.getByText("B的持续交流")).toBeTruthy();
});

it("keeps a finished attempt readable after the task leaves running",async()=>{
  const value=detail();const view=render(<EmployeeView detail={value} memberId="A"/>);
  openRecord("tA");
  await screen.findAllByText("过程 p#A#tA#1");
  value.project!.tasks![0]={...value.project!.tasks![0],status:"reported",runs:[{session_id:target.sessionId,status:"reported"}]};
  view.rerender(<EmployeeView detail={value} memberId="A"/>);
  await waitFor(()=>expect(screen.queryAllByText("过程 p#A#tA#1").length).toBeGreaterThan(0));
});

it("shows the current member’s conversations in time order, including work after the real dispatch",async()=>{
  const value=detail();
  value.assistant_managed=true;
  value.project!.coordinator_agent_id="lead";
  value.project!.assistant_review_member="review";
  value.project!.tasks![0].runs![0].started_at=101;
  value.project!.messages=[
    {id:"e3",seq:3,at:110,kind:"report",frm:"A",to:"lead",body:"对账已经完成"},
    {id:"e1",seq:1,at:100,kind:"ask",frm:"assistant",to:"lead",body:"请安排表格核对"},
    {id:"e2",seq:2,at:103,kind:"dispatch",frm:"lead",to:"A",body:"先逐笔对账",refs:{coordination:"assigned",task_id:"tA"}},
    {id:"e4",seq:4,at:112,kind:"review",frm:"review",to:"A",body:"复核无误"},
  ];
  value.members!.push({id:"lead",name:"项目负责人",kind:"coordinator"},{id:"review",name:"独立检查",role:"reviewer"});
  const openMember=vi.fn(),openAssistant=vi.fn();
  const view=render(<EmployeeView detail={value} memberId="lead" assistantName="向北" onOpenMember={openMember} onContactAssistant={openAssistant}/>);
  const events=()=>[...screen.getByTestId("project-member-timeline").children].map(row=>[row.getAttribute("data-message-id"),row.getAttribute("data-direction")]);
  expect(events()).toEqual([["e1","incoming"],["e2","outgoing"],["e3","incoming"]]);
  expect(screen.queryByText("复核无误")).toBeNull();
  fireEvent.click(screen.getByRole("button",{name:"来自 向北"}));
  expect(openAssistant).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByRole("button",{name:"发给 小林"}));
  expect(openMember).toHaveBeenCalledWith("A");
  view.rerender(<EmployeeView detail={value} memberId="A"/>);
  expect(events()).toEqual([["e2","incoming"],[null,"work"],["e3","outgoing"],["e4","incoming"]]);
  openRecord("tA");
  await screen.findByText(`过程 ${target.sessionId}`);
  view.rerender(<EmployeeView detail={value} memberId="review"/>);
  expect(events()).toEqual([["e4","outgoing"]]);
  value.project!.messages!.pop();
  view.rerender(<EmployeeView detail={value} memberId="review"/>);
  expect(screen.getByText("等待专员提交成果")).toBeTruthy();
});

it("shows saved work without waiting for the pending responses request",async()=>{
  api.inbox.mockReturnValue(new Promise(()=>{}));
  render(<EmployeeView detail={detail()} memberId="A"/>);
  openRecord("tA");
  expect(await screen.findByText(`过程 ${target.sessionId}`)).toBeTruthy();
});

it("consumes a source-specific jump once while retaining its expansion across another employee",async()=>{
  const value=detail();value.project!.tasks![0].runs!.push({session_id:"p#A#tA#2",status:"running"});
  const readings=new Map<string,{expanded:boolean;visited:boolean}>(),other=new Map<string,{expanded:boolean;visited:boolean}>();
  const positioned=vi.fn(),scroll=vi.fn(),previous=HTMLElement.prototype.scrollIntoView;
  HTMLElement.prototype.scrollIntoView=scroll;
  try {
    const selection={...target,key:11};
    const view=render(<EmployeeView detail={value} memberId="A" recordReadings={readings} recordSelection={selection} onRecordPositioned={positioned}/>);
    await waitFor(()=>expect(positioned).toHaveBeenCalledTimes(1));expect(positioned).toHaveBeenCalledWith(selection);
    expect(readings.get(target.sessionId)).toEqual({expanded:true,visited:true});
    expect(scroll).toHaveBeenCalledTimes(1);
    // The parent consumes only the positioning intent. The opened original record stays open.
    view.rerender(<EmployeeView detail={value} memberId="A" recordReadings={readings} onRecordPositioned={positioned}/>);
    view.rerender(<EmployeeView detail={value} memberId="B" recordReadings={other} onRecordPositioned={positioned}/>);
    view.rerender(<EmployeeView detail={value} memberId="A" recordReadings={readings} onRecordPositioned={positioned}/>);
    const old=document.querySelector(`details[data-session-id="${target.sessionId}"]`) as HTMLDetailsElement;
    expect(old.open).toBe(true);expect(scroll).toHaveBeenCalledTimes(1);
    view.rerender(<EmployeeView detail={value} memberId="A" recordReadings={readings} recordSelection={{...target,key:12}} onRecordPositioned={positioned}/>);
    await waitFor(()=>expect(positioned).toHaveBeenLastCalledWith({...target,key:12}));
    expect(scroll).toHaveBeenCalledTimes(2);
  } finally {HTMLElement.prototype.scrollIntoView=previous;}
});

it("keeps manual expansion and collapse per original attempt when B independently opens its own record",async()=>{
  const value=detail();value.project!.tasks![0].runs!.push({session_id:"p#A#tA#2",status:"running"});
  value.project!.tasks![1]={...value.project!.tasks![1],status:"reported",runs:[{session_id:"p#B#tB#1",status:"reported"}]};
  const readingsA=new Map<string,{expanded:boolean;visited:boolean}>(),readingsB=new Map<string,{expanded:boolean;visited:boolean}>();
  const view=render(<EmployeeView detail={value} memberId="A" recordReadings={readingsA}/>);
  let old=document.querySelector(`details[data-session-id="${target.sessionId}"]`) as HTMLDetailsElement;
  expect(old.open).toBe(false);old.open=true;fireEvent(old,new Event("toggle"));
  await waitFor(()=>expect(readingsA.get(target.sessionId)?.expanded).toBe(true));
  const b={projectId:"p",memberId:"B",taskId:"tB",sessionId:"p#B#tB#1",key:20};
  view.rerender(<EmployeeView detail={value} memberId="B" recordReadings={readingsB} recordSelection={b}/>);
  await screen.findByText("过程 p#B#tB#1");
  view.rerender(<EmployeeView detail={value} memberId="A" recordReadings={readingsA}/>);
  old=document.querySelector(`details[data-session-id="${target.sessionId}"]`) as HTMLDetailsElement;
  expect(old.open).toBe(true);old.open=false;fireEvent(old,new Event("toggle"));
  await waitFor(()=>expect(readingsA.get(target.sessionId)?.expanded).toBe(false));
  view.rerender(<EmployeeView detail={value} memberId="B" recordReadings={readingsB}/>);
  view.rerender(<EmployeeView detail={value} memberId="A" recordReadings={readingsA}/>);
  expect((document.querySelector(`details[data-session-id="${target.sessionId}"]`) as HTMLDetailsElement).open).toBe(false);
  expect(readingsA.get(target.sessionId)?.visited).toBe(true);
  expect(readingsA.has(b.sessionId)).toBe(false);
});

it("does not consume another source's selection or share expansion with a new account's slot",async()=>{
  const value=detail();value.project!.tasks![0].runs!.push({session_id:"p#A#tA#2",status:"running"});
  const first=new Map<string,{expanded:boolean;visited:boolean}>([[target.sessionId,{expanded:true,visited:true}]]);
  const second=new Map<string,{expanded:boolean;visited:boolean}>(),positioned=vi.fn();
  const view=render(<EmployeeView key="account-one" detail={value} memberId="A" recordReadings={first}/>);
  expect((document.querySelector(`details[data-session-id="${target.sessionId}"]`) as HTMLDetailsElement).open).toBe(true);
  view.rerender(<EmployeeView key="account-two" detail={value} memberId="A" recordReadings={second}
    recordSelection={{...target,sessionId:"p#B#tA#1",key:30}} onRecordPositioned={positioned}/>);
  expect((document.querySelector(`details[data-session-id="${target.sessionId}"]`) as HTMLDetailsElement).open).toBe(false);
  expect(positioned).not.toHaveBeenCalled();expect(first.get(target.sessionId)?.expanded).toBe(true);
});
