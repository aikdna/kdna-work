import {afterEach,expect,it,vi} from "vitest";
import {createHash} from "node:crypto";
import {cleanup,render,screen,within} from "@testing-library/react";
import {initI18n} from "../i18n";
import * as api from "../api";
import {ProjectDetailView} from "./ProjectDetailView";
initI18n();
const pid="p123456789abc",sid=`${pid}#j-writer#t-original#attempt`;
function quote(text="预算上限800元。",target="t-original",n="1"):api.ProjectTaskSupplement {
  return {id:`s-${n.repeat(32)}`,target_task_id:target,quote:text,source_session_id:`${pid}#j-writer#conversation`,
    source_turn_id:n.repeat(32),source_member_id:"j-writer",source_text_sha256:"a".repeat(64),quote_start:0,quote_end:Array.from(text).length,created_at:1};
}
function requirementsHash(rows:api.ProjectTaskSupplement[]) {
  const sorted=rows.map(row=>Object.fromEntries(Object.keys(row).sort().map(key=>[key,row[key as keyof api.ProjectTaskSupplement]])));
  const ascii=JSON.stringify(sorted).replace(/[\u0080-\uffff]/g,char=>`\\u${char.charCodeAt(0).toString(16).padStart(4,"0")}`);
  return createHash("sha256").update(ascii).digest("hex");
}
function fixture():api.ProjectDetail {
  const member:api.ProjectMemberRow={id:"j-writer",name:"原编辑",tenure:"project",role:"writer",role_title:"编辑",domain:"writing",resident_ref:"",kind:"cowork",icon:"",archived:true,status:"ended",reports_to:"",progress:{done:1,total:1},artifacts:1};
  return {ok:true,assistant_managed:false,project:{id:pid,title:"活动计划",goal:"保留新旧成果",status:"active",workspace:"/synthetic",tasks:[
    {id:"t-original",project_id:pid,title:"原计划",status:"reported",assignee:"j-writer",instructions:"旧任务原说明",criteria:[],runs:[{session_id:sid}],supplements:[quote("后来补充1000元。")],report:{detail:"旧报告原文"}},
    {id:"t-current",project_id:pid,title:"本轮修改",status:"queued",assignee:"j-reviewer",instructions:"本轮反馈：改为900元。",criteria:[],runs:[{session_id:`${pid}#j-reviewer#t-current#old`,reason:"旧执行原记录"}],supplements:[],
      followup:{kind:"revision",request_id:"request",source_task_id:"t-original",source_attempt:sid,source_author:"j-writer",source_report_sha256:"b".repeat(64),source_manifest:[{artifact_id:"a-original",path:"/synthetic/.project-artifacts/original.md",bytes:1,sha256:"c".repeat(64)}],source_sha256:"d".repeat(64),supplemental_manifest:[],supplemental_sha256:"e".repeat(64),request_sha256:"f".repeat(64),source_requirements:[quote()],source_requirements_sha256:requirementsHash([quote()])}},
    {id:"t-other",project_id:pid,title:"其它任务",status:"queued",criteria:[],supplements:[quote("其它任务私有原话", "t-other","2")]}],artifacts:[]},members:[],archived_members:[member],needs_you:[],tasks:{queued:2,reported:1},artifacts:0};
}
function show(data:api.ProjectDetail,taskId="t-current") {
  vi.spyOn(api,"getProjectDetail").mockResolvedValue(data);
  return render(<ProjectDetailView selection={{id:pid,taskId}}/>);
}
afterEach(()=>{cleanup();vi.restoreAllMocks();});

it("actual task detail displays current associations without calling execution or reading chat",async()=>{
  const data=fixture();data.project.tasks[0].supplements=[quote()];
  const read=vi.spyOn(api,"readArtifact"),run=vi.spyOn(api,"runProjectTask"),retry=vi.spyOn(api,"retryProjectTask"),create=vi.spyOn(api,"createProjectTaskFollowup");
  const before=JSON.stringify(data);show(data,"t-original");
  const section=await screen.findByRole("region",{name:"已关联的补充要求"});
  expect(within(section).getByText("预算上限800元。")).toBeTruthy();
  expect(section.textContent).toContain("原编辑");expect(section.textContent).toContain("已归档");expect(section.textContent).toContain(`${pid}#j-writer#conversation`);
  expect(screen.queryByText("其它任务私有原话")).toBeNull();expect(screen.queryByTestId("project-supplements-source")).toBeNull();
  expect(read).not.toHaveBeenCalled();expect(run).not.toHaveBeenCalled();expect(retry).not.toHaveBeenCalled();expect(create).not.toHaveBeenCalled();expect(JSON.stringify(data)).toBe(before);
});

it("a serialized remount preserves frozen800 separately from feedback900 and the source task's later1000",async()=>{
  const data=fixture(),before=JSON.stringify(data);const view=show(data);
  const source=await screen.findByRole("region",{name:"所选来源版本的补充要求"});
  expect(within(source).getByText("预算上限800元。")).toBeTruthy();
  expect(source.textContent).not.toContain("900");expect(source.textContent).not.toContain("1000");
  expect(screen.getByText("本轮反馈：改为900元。")).toBeTruthy();expect(screen.getByText("旧执行原记录")).toBeTruthy();
  const feedback=screen.getByText("本轮反馈（完整任务说明）").closest("details");
  expect(feedback?.open).toBe(true);expect(feedback!.compareDocumentPosition(source)&Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(screen.queryByText("后来补充1000元。")).toBeNull();expect(screen.queryByText("其它任务私有原话")).toBeNull();expect(JSON.stringify(data)).toBe(before);
  view.unmount();vi.restoreAllMocks();show(JSON.parse(before) as api.ProjectDetail);
  expect(await screen.findByText("预算上限800元。")).toBeTruthy();expect(screen.getByText("本轮反馈：改为900元。")).toBeTruthy();
});

it("legacy absent fields keep the old page and explicit empty lists remain recorded empty",async()=>{
  const data=fixture(),task=data.project.tasks[1];delete task.supplements;delete task.followup!.source_requirements;delete task.followup!.source_requirements_sha256;
  const view=show(data);await screen.findByRole("heading",{name:"本轮修改"});
  expect(screen.queryByTestId("project-supplements-current")).toBeNull();expect(screen.queryByTestId("project-supplements-source")).toBeNull();expect(screen.getByText("本轮反馈：改为900元。")).toBeTruthy();
  expect(screen.getByText("完整任务说明").closest("details")?.open).toBe(false);expect(screen.queryByText("本轮反馈（完整任务说明）")).toBeNull();
  view.unmount();vi.restoreAllMocks();task.supplements=[];task.followup!.source_requirements=[];task.followup!.source_requirements_sha256=requirementsHash([]);show(data);
  expect(await screen.findByText("已记录的关联列表为空。")).toBeTruthy();expect(screen.getByText("所选来源版本记录的补充列表为空。")).toBeTruthy();
});

it("an assistant-managed original retains the same readonly association display",async()=>{
  const data=fixture();data.assistant_managed=true;data.project.tasks[0].supplements=[quote()];show(data,"t-original");
  const section=await screen.findByRole("region",{name:"已关联的补充要求"});
  expect(within(section).getByText("预算上限800元。")).toBeTruthy();expect(screen.queryByRole("button",{name:"执行"})).toBeNull();
});

it.each(["null","wrong-task","foreign-conversation","duplicate","over-count","over-quote","over-total","extra-private-field"])("%s current metadata is unreadable, never empty or partly exposed",async fault=>{
  const data=fixture(),task=data.project.tasks[1];let rows:unknown=[quote("不能部分展示的原话",task.id)];
  const row=(rows as Record<string,unknown>[])[0];
  if(fault==="null")rows=null;
  if(fault==="wrong-task")row.target_task_id="t-other";
  if(fault==="foreign-conversation")row.source_session_id="pffffffffffff#j-writer#conversation";
  if(fault==="duplicate")rows=[row,{...row}];
  if(fault==="over-count")rows=Array.from({length:21},(_,n)=>({...quote("原话",task.id),id:`s-${n.toString(16).padStart(32,"0")}`,source_turn_id:n.toString(16).padStart(32,"0")}));
  if(fault==="over-quote")rows=[quote("字".repeat(4001),task.id)];
  if(fault==="over-total")rows=Array.from({length:5},(_,n)=>quote("字".repeat(4000),task.id,String(n)));
  if(fault==="extra-private-field")row.private_chat="不要泄露的私聊";
  task.supplements=rows as api.ProjectTaskSupplement[];show(data);
  const section=await screen.findByRole("region",{name:"已关联的补充要求"});
  expect(section.textContent).toContain("不能据此判断有无补充");expect(section.querySelector("blockquote")).toBeNull();expect(section.textContent).not.toContain("列表为空");expect(section.textContent).not.toContain("不要泄露的私聊");
});

it.each(["missing-hash","missing-rows","null-rows","bad-hash","foreign-link"])("%s frozen metadata remains visibly unreadable",async fault=>{
  const data=fixture(),link=data.project.tasks[1].followup!;
  if(fault==="missing-hash")delete link.source_requirements_sha256;
  if(fault==="missing-rows")delete link.source_requirements;
  if(fault==="null-rows")link.source_requirements=null as unknown as api.ProjectTaskSupplement[];
  if(fault==="bad-hash")link.source_requirements_sha256="bad";
  if(fault==="foreign-link")link.source_attempt="pffffffffffff#j-writer#t-original#attempt";
  show(data);const section=await screen.findByRole("region",{name:"所选来源版本的补充要求"});
  expect(section.textContent).toContain("不能据此判断有无补充");expect(section.querySelector("blockquote")).toBeNull();
});

it.each([undefined,null,"",0,"pffffffffffff"])("existing associations with invalid task project identity %j are unreadable",async projectId=>{
  const data=fixture(),task=data.project.tasks[1];task.project_id=projectId as unknown as string;
  show(data);const section=await screen.findByRole("region",{name:"已关联的补充要求"});
  expect(section.textContent).toContain("不能据此判断有无补充");expect(section.textContent).not.toContain("列表为空");
});

it("Unicode original quotes stay plain text and unknown source members keep coordinates",async()=>{
  const data=fixture(),task=data.project.tasks[1],text="🎉\n<img src=x onerror=alert(1)> [原话](https://example.invalid)";
  task.followup!.source_requirements=[quote(text,"t-ancestor")];task.followup!.source_requirements_sha256=requirementsHash(task.followup!.source_requirements);data.archived_members=[];show(data);
  const section=await screen.findByRole("region",{name:"所选来源版本的补充要求"});
  expect(section.querySelector("blockquote")?.textContent).toBe(text);expect(section.querySelector("img,a,button")).toBeNull();expect(section.textContent).toContain("来源交流成员不可核（j-writer）");expect(section.textContent).not.toContain("作者");expect(section.textContent).toContain("t-ancestor");expect(section.textContent).not.toContain("无法读取");
});
