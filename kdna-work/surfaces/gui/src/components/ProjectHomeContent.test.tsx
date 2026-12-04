import {cleanup,fireEvent,render,screen,waitFor,within} from "@testing-library/react";
import {afterEach,expect,it,vi} from "vitest";
import {ProjectHomeContent,activeProjectNeedsOf} from "./ProjectHomeContent";
import type {ProjectDetail} from "../api";
import {getProjectBoundedWork,updateProjectContract} from "../api";
import {initI18n} from "../i18n";
vi.mock("../api",async(importOriginal)=>({...await importOriginal<typeof import("../api")>(),getAssistantProjectAuthorities:vi.fn().mockResolvedValue([]),grantAssistantProjectAuthority:vi.fn(),revokeAssistantProjectAuthority:vi.fn(),getProjectBoundedWork:vi.fn().mockResolvedValue({ok:true,project_id:"p123456abcdef",rows:[]}),updateProjectContract:vi.fn()}));
initI18n();afterEach(()=>{cleanup();vi.clearAllMocks();});
const detail=(managed:boolean):ProjectDetail=>({ok:true,assistant_managed:managed,project:{id:"p123456abcdef",title:"活动说明",goal:"目标",status:"active",workspace:"/sample",tasks:[],artifacts:[]},members:[],needs_you:[],tasks:{reported:0},artifacts:0});

// 930 第 05 线：连续作业授权在工作现场给出，它的状态与撤回也要在项目主页的“设置”里可发现。
it("the project home settings carry the continuous-work authorization control for a managed project",async()=>{
 render(<ProjectHomeContent data={detail(true)} section="settings" onTask={()=>{}} onArtifact={()=>{}} onTogglePause={()=>{}} onDecision={()=>{}} busy={false}/>);
 expect(await screen.findByTestId("project-authority")).toBeTruthy();
 expect(screen.getByRole("heading",{name:"连续作业授权"})).toBeTruthy();
 expect(getProjectBoundedWork).not.toHaveBeenCalled();
});

it("an ordinary project uses the live current-work control, without a managed-project authorization",async()=>{
 render(<ProjectHomeContent data={detail(false)} section="settings" onTask={()=>{}} onArtifact={()=>{}} onTogglePause={()=>{}} onDecision={()=>{}} busy={false}/>);
 expect(screen.queryByTestId("project-authority")).toBeNull();
 expect(await screen.findByTestId("project-bounded-work")).toBeTruthy();
 expect(await screen.findByText("此项目目前没有本轮工作授权。")).toBeTruthy();
 expect(getProjectBoundedWork).toHaveBeenCalledWith("p123456abcdef");
});

function settings(data:ProjectDetail){
 return <ProjectHomeContent data={data} section="settings" onTask={()=>{}} onArtifact={()=>{}} onTogglePause={()=>{}} onDecision={()=>{}} busy={false}/>;
}

function editingDetail(){
 const data=detail(false);
 data.project.revision=19;
 data.project.goal="周六下午开始，无需发言稿";
 data.project.criteria=["原始验收要求"];
 data.project.tasks=[
  {id:"notice",title:"撰写活动通知",status:"queued",can_edit_contract:true,instructions:"周六下午",criteria:["原始通知格式"]},
  {id:"previous",title:"旧版已经归档",status:"accepted",can_edit_contract:false,instructions:"保留旧版",criteria:[]},
 ];
 return data;
}

it("confirms exact changes to the project and selected pending task in Settings",async()=>{
 vi.mocked(updateProjectContract).mockResolvedValue({ok:true,revision:20,changed:true});
 render(settings(editingDetail()));
 expect(screen.getByText("原始验收要求")).toBeTruthy();
 fireEvent.click(screen.getByRole("button",{name:"编辑项目需求"}));
 expect(screen.queryByText("旧版已经归档")).toBeNull();
 const form=screen.getByRole("form",{name:"项目需求"});
 fireEvent.change(within(form).getByRole("textbox",{name:"项目目标"}),{target:{value:"周日开始，发言稿待确认"}});
 const task=within(form).getByRole("group",{name:"撰写活动通知"});
 fireEvent.change(within(task).getByRole("textbox",{name:"任务说明"}),{target:{value:"请按周日另写通知"}});
 fireEvent.click(within(form).getByRole("button",{name:"确认保存需求"}));
 await screen.findByText("项目需求已保存。");
 expect(updateProjectContract).toHaveBeenCalledTimes(1);
 expect(updateProjectContract).toHaveBeenCalledWith("p123456abcdef",{
  expected_revision:19,goal:"周日开始，发言稿待确认",tasks:[{task_id:"notice",instructions:"请按周日另写通知"}],
 });
});

it("preserves an edited form and refuses to silently resubmit after a conflict",async()=>{
 vi.mocked(updateProjectContract).mockResolvedValue({ok:false,code:"project_revision_conflict"});
 const observed=editingDetail();
 const view=render(settings(observed));
 fireEvent.click(screen.getByRole("button",{name:"编辑项目需求"}));
 const goal=screen.getByRole("textbox",{name:"项目目标"}) as HTMLTextAreaElement;
 fireEvent.change(goal,{target:{value:"我手写的需求"}});
 const save=screen.getByRole("button",{name:"确认保存需求"}) as HTMLButtonElement;
 fireEvent.click(save);
 await waitFor(()=>expect(save.disabled).toBe(true));
 expect((await screen.findByRole("alert")).textContent).toContain("你的输入仍在此表单中");
 view.rerender(settings({...observed,project:{...observed.project,revision:20,goal:"另一窗口确认的项目需求"}}));
 expect(goal.value).toBe("我手写的需求");
 expect(screen.getByText("另一窗口确认的项目需求")).toBeTruthy();
 expect(save.disabled).toBe(true);
 expect(updateProjectContract).toHaveBeenCalledTimes(1);
});

it("folds superseded historical drafts and filters stale owner-delivery items out of active needs",()=>{
 const data=detail(false);
 const sha1="1".repeat(64),sha2="2".repeat(64);
 data.project.tasks=[
  {id:"t-draft2",title:"修订读书会通知",status:"reported",assignee:"writer",criteria:[],runs:[{session_id:"p123456abcdef#writer#t-draft2#r2",status:"reported"}]},
  {id:"t-review2",title:"独立复核",status:"reported",assignee:"reviewer",criteria:["改为周日 15:00"],
   review:{verdict:"assessment_recorded",evidence_linked:true,reviewer_name:"陈实",evidence_catalog:[{short_id:"E1",raw_call_id:"call_01",tool_name:"read_file",kind:"source_read",target_path:"读书会通知.md",sha256:sha2,bytes:140,summary_zh:"读取交付稿「读书会通知.md」",summary_en:"Read draft"}]} as any},
 ];
 data.project.artifacts=[
  {id:"a-old",task_id:"t-draft1",path:"old/读书会通知.md",kind:"text/markdown",sha256:sha1,produced_by:"writer",source_session_id:"p123456abcdef#writer#t-draft1#r1"},
  {id:"a-new",task_id:"t-draft2",path:"new/读书会通知.md",kind:"text/markdown",sha256:sha2,produced_by:"writer",source_session_id:"p123456abcdef#writer#t-draft2#r2"},
 ];
 data.owner_deliveries=[
  {task_id:"t-draft1",task_title:"初稿",attempt:"p123456abcdef#writer#t-draft1#r1",attempt_number:1,report_sha256:"a".repeat(64),artifact_id:"a-old",artifact_sha256:sha1,name:"读书会通知.md",revision_number:0,delivered_at:1795920000,author_id:"writer",author_name:"李岚",status:"superseded",review:{status:"assessment_recorded",reviewer_name:"陈实"},review_token:"b".repeat(64),decision:null},
  {task_id:"t-draft2",task_title:"修订读书会通知",attempt:"p123456abcdef#writer#t-draft2#r2",attempt_number:1,report_sha256:"c".repeat(64),artifact_id:"a-new",artifact_sha256:sha2,name:"读书会通知.md",revision_number:1,delivered_at:1795923600,author_id:"writer",author_name:"李岚",status:"pending",review:{status:"assessment_recorded",reviewer_name:"陈实",task_id:"t-review2"},review_token:"d".repeat(64),decision:null},
 ];
 data.needs_you=[
  {kind:"owner-delivery",id:"a-old",text:"旧稿噪音"},
  {kind:"owner-delivery",id:"a-new",text:"「读书会通知.md」等你验收"},
  {kind:"task-interrupted",id:"t-err",text:"有任务中断"},
 ];
 // activeProjectNeedsOf strips superseded owner-delivery noise while preserving active pending & other needs
 expect(activeProjectNeedsOf(data).map(item=>item.id)).toEqual(["a-new","t-err"]);

 const openArtifact=vi.fn();
 const shared={data,onTask:()=>{},onArtifact:openArtifact,onTogglePause:()=>{},onDecision:()=>{},busy:false};
 const {rerender}=render(<ProjectHomeContent {...shared} section="overview"/>);
 expect(screen.getByTestId("owner-delivery-a-new")).toBeTruthy();
 expect(screen.queryByTestId("owner-delivery-a-old")).toBeNull();
 expect(screen.getByTestId("owner-deliveries-superseded-toggle").textContent).toContain("已折叠 1 份被替代稿件");
 // E1 host evidence chip renders and opens SHA-256 detail on click
 const chipBtn=within(screen.getByTestId("delivery-evidence-chips-a-new")).getByRole("button",{name:"E1"});
 fireEvent.click(chipBtn);
 expect(screen.getByTestId("delivery-evidence-detail-a-new").textContent).toContain(sha2.slice(0,16));

 rerender(<ProjectHomeContent {...shared} section="artifacts" onNavigate={()=>{}}/>);
 const draft=within(screen.getByTestId("owner-delivery-a-new"));
 const evidence=draft.getByText("复核依据 · 1 项").closest("details")!;
 expect(evidence.open).toBe(false);
 expect(screen.getAllByText("读书会通知.md",{exact:true})).toHaveLength(1);
 fireEvent.click(draft.getByText("复核依据 · 1 项"));
 expect(evidence.open).toBe(true);
 fireEvent.click(draft.getByRole("button",{name:"E1 读取交付稿「读书会通知.md」"}));
 expect(draft.getByTestId("delivery-evidence-detail-a-new").textContent).toContain(sha2.slice(0,16));
 fireEvent.click(draft.getByRole("button",{name:"查看稿件"}));
 expect(openArtifact).toHaveBeenCalledWith(data.project.artifacts[1]);
});
