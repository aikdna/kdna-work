import {afterEach,expect,it,vi} from "vitest";
import {cleanup,fireEvent,render,screen,waitFor} from "@testing-library/react";
import {initI18n} from "../i18n";
import * as api from "../api";
import {ProjectDetailView} from "./ProjectDetailView";
import {ProjectsBand} from "./ProjectsRail";
import {deriveRailView} from "../projectView";
initI18n();
const pid="p123456789abc",sourceSid=`${pid}#j-author#t-source#abcdef123456`,workspace="/synthetic/社区活动";
function link():api.ProjectTaskFollowup{return {kind:"review",request_id:"request-one",source_task_id:"t-source",source_attempt:sourceSid,source_author:"j-author",source_author_resident_ref:"",
 source_report_sha256:"a".repeat(64),source_manifest:[{artifact_id:"a-source",path:workspace+"/.project-artifacts/source/原稿.md",bytes:12,sha256:"b".repeat(64)}],source_sha256:"c".repeat(64),supplemental_manifest:[],supplemental_sha256:"d".repeat(64),request_sha256:"e".repeat(64)};}
function fixture(followup:unknown,status="queued"):api.ProjectDetail{return {ok:true,assistant_managed:false,project:{id:pid,title:"社区活動",goal:"独立检查",status:"active",workspace,tasks:[
 {id:"t-source",project_id:pid,title:"原稿",status:"reported",assignee:"j-author",criteria:[],runs:[{session_id:sourceSid}],report:{detail:"原稿保留"}},
 {id:"t-current",project_id:pid,title:"当前工作",status,assignee:"j-reviewer",criteria:[],runs:[],followup:followup as api.ProjectTaskFollowup,report:{detail:"普通任务的实际报告"}}],artifacts:[]},members:[],needs_you:[],tasks:{queued:1},artifacts:0};}
function routes(data:api.ProjectDetail){const bodies:Record<string,unknown>[]=[];
 vi.stubGlobal("fetch",vi.fn(async(url:RequestInfo|URL,init?:RequestInit)=>{
  const path=new URL(String(url)).pathname;
  if(path.endsWith("/tasks/t-current/run")){bodies.push(JSON.parse(String(init?.body)));return {ok:true,json:async()=>({ok:true,run_once:true,status:"running"})} as Response;}
  return {ok:true,json:async()=>data} as Response;
 }));return bodies;}
afterEach(()=>{cleanup();api.setAssistantContext("");vi.restoreAllMocks();vi.unstubAllGlobals();});
it("serializes explicit project judgment selection and the observed claim coordinates",async()=>{
 const bodies=routes(fixture({}));
 const selected={asset_id:"asset:work:test",asset_version:"1.0.0",judgment_ids:["opening","scope"]};
 await api.runProjectTask(pid,"t-current",workspace,false,{selection:selected,expected_assignee:"j-reviewer",expected_attempt:""});
 expect(bodies).toEqual([{workspace,selection:selected,expected_assignee:"j-reviewer",expected_attempt:""}]);
});
it("raw normal TaskRecord.followup={} remains absent at the API boundary and in actual detail",async()=>{
 const data=fixture({},"reported");routes(data);
 const read=await api.getProjectDetail(pid);expect(read.project.tasks[1].followup).toBeUndefined();
 // Also protect a direct/legacy producer that bypasses API normalization.
 data.project.tasks[1].followup={} as api.ProjectTaskFollowup;
 vi.spyOn(api,"getProjectDetail").mockResolvedValue(data);render(<ProjectDetailView selection={{id:pid,taskId:"t-current"}}/>);
 await screen.findByRole("heading",{name:"当前工作"});expect(screen.queryByTestId("project-followup-origin")).toBeNull();
 expect(screen.queryByRole("button",{name:"查看原任务与报告"})).toBeNull();expect(screen.getByText("普通任务的实际报告")).toBeTruthy();
});
it.each(["review","revision"])("actual detail POST for a valid ordinary %s sends neither workspace nor chain",async kind=>{
 const followup=link();followup.kind=kind as "review"|"revision";const data=fixture(followup),bodies=routes(data);
 render(<ProjectDetailView selection={{id:pid,taskId:"t-current"}}/>);fireEvent.click(await screen.findByRole("button",{name:"执行"}));
 await waitFor(()=>expect(bodies).toHaveLength(1));expect(bodies[0]).toEqual({});expect(bodies[0]).not.toHaveProperty("workspace");expect(bodies[0]).not.toHaveProperty("chain");
});
it.each([{}, {kind:"review"}, {...link(),source_attempt:"foreign#j-author#t-source#attempt"}])("ordinary empty/incomplete/cross-project linkage retains the original workspace request (%#)",async followup=>{
 const bodies=routes(fixture(followup));render(<ProjectDetailView selection={{id:pid,taskId:"t-current"}}/>);
 fireEvent.click(await screen.findByRole("button",{name:"执行"}));await waitFor(()=>expect(bodies).toHaveLength(1));expect(bodies[0]).toEqual({workspace});
});
it("managed work does not acquire the ordinary followup workspace exemption",async()=>{
 const data=fixture(link());data.assistant_managed=true;const bodies=routes(data);render(<ProjectDetailView selection={{id:pid,taskId:"t-current"}}/>);
 await screen.findByRole("heading",{name:"当前工作"});expect(screen.queryByRole("button",{name:"执行"})).toBeNull();expect(bodies).toEqual([]);
});
it("the queued Rail entrance uses the actual public POST without workspace or chain",async()=>{
 const bodies=routes(fixture(link()));const row={id:pid,title:"社区活动",goal:"独立检查",status:"active",workspace,scope:"project",coordinator_agent_id:"",coordinator_may_add_members:false,created_at:1,updated_at:1,archived_at:null,members:[],archived_members:[],tasks:{queued:1},queued_tasks:[{id:"t-current",title:"当前工作",assignee:"j-reviewer",role_id:"reviewer"}],needs_you:[],artifacts:0};
 const overview:api.ProjectOverview={ok:true,include_archived:false,team_key:"domain",projects:[row],residents:[],team:[],needs_you_total:0};
 render(<ProjectsBand state="ready" view={deriveRailView(overview)} onRefresh={()=>{}}/>);fireEvent.click(screen.getByTestId(`project-run-next-${pid}`));
 await waitFor(()=>expect(bodies).toHaveLength(1));expect(bodies[0]).toEqual({});
});
