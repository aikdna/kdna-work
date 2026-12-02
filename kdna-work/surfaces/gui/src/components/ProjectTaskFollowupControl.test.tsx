import {afterEach,beforeEach,expect,it,vi} from "vitest";
import {act,cleanup,fireEvent,render,screen,waitFor,within} from "@testing-library/react";
import {initI18n} from "../i18n";
import * as api from "../api";
import {ProjectTaskFollowupControl} from "./ProjectTaskFollowupControl";
import {ProjectDetailView} from "./ProjectDetailView";
initI18n();
const pid="p123456789abc",sid=`${pid}#j-author#t-source#abcdef123456`;
const fixture=():api.ProjectDetail=>{
 const member=(id:string,name:string,resident_ref=""):api.ProjectMemberRow=>({id,name,resident_ref,role_title:"编辑",role:"editor",tenure:"project",domain:"writing",kind:"cowork",icon:"",archived:false,status:"active",reports_to:"",progress:{done:0,total:1},artifacts:1});
 return {ok:true,assistant_managed:false,project:{id:pid,title:"社区活动",goal:"原稿与检查分开",workspace:"/synthetic/社区活动",status:"active",tasks:[{id:"t-source",project_id:pid,title:"活动预算原稿",status:"reported",assignee:"j-reviewer",criteria:["18人的合计准确"],source_author:"j-author",source_attempt:sid,source_report_sha256:"a".repeat(64),runs:[{session_id:`${pid}#j-author#t-source#older`,status:"reported"},{session_id:sid,status:"reported"}],report:{detail:"原稿内容保留",evidence:{session_id:sid}}}],artifacts:[{id:"a-current",task_id:"t-source",path:".project-artifacts/source/预算第二稿.md",source_path:"预算.md",kind:"text/markdown",sha256:"b".repeat(64),produced_by:"j-author",source_session_id:sid},{id:"a-old",task_id:"t-source",path:".project-artifacts/source/预算旧稿.md",kind:"text/markdown",sha256:"c".repeat(64),produced_by:"j-author",source_session_id:`${pid}#j-author#t-source#older`}]},members:[member("j-author","原作者","resident-a"),member("j-reviewer","真正检查人"),member("j-clone","作者分身","resident-a")],tasks:{reported:1},needs_you:[],artifacts:2};
};
function result(request:api.CreateProjectTaskFollowupRequest):api.CreateProjectTaskFollowupResult{return {ok:true,idempotent:false,source_report_sha256:request.source_report_sha256,task:{id:"t-followup",project_id:pid,title:"新检查任务",status:"queued",assignee:request.assignee,runs:[],criteria:["18人的合计准确"],followup:{kind:request.kind,request_id:request.request_id,source_task_id:"t-source",source_attempt:sid,source_author:"j-author",source_author_resident_ref:"resident-a",source_report_sha256:request.source_report_sha256,source_manifest:[{artifact_id:"a-current",path:".project-artifacts/source/预算第二稿.md",bytes:12,sha256:"b".repeat(64)}],source_sha256:"c".repeat(64),supplemental_manifest:[],supplemental_sha256:"d".repeat(64),request_sha256:"e".repeat(64)}}};}
beforeEach(()=>{
 vi.spyOn(HTMLElement.prototype,"getClientRects").mockReturnValue([{}] as unknown as DOMRectList);
 vi.spyOn(crypto,"randomUUID").mockReturnValueOnce("12345678-1234-4234-8234-123456789abc").mockReturnValueOnce("22345678-1234-4234-8234-123456789abc").mockReturnValue("32345678-1234-4234-8234-123456789abc");
 vi.spyOn(api,"createProjectTaskFollowup").mockImplementation(async (_p,_t,request)=>result(request));
 vi.spyOn(api,"runProjectTask").mockResolvedValue({ok:true});
});
afterEach(()=>{cleanup();vi.restoreAllMocks();});
async function scene(kind:"review"|"revision"="review"){
 const data=fixture(),onCreated=vi.fn();
 const view=render(<ProjectTaskFollowupControl data={data} task={data.project.tasks[0]} loading={false} onCreated={onCreated}/>);
 const trigger=screen.getByRole("button",{name:kind==="review"?"请另一位成员检查":"根据反馈修改"});fireEvent.click(trigger);
 const dialog=await screen.findByRole("dialog");return {data,onCreated,view,trigger,dialog};
}
function select(dialog:HTMLElement){
 fireEvent.click(within(dialog).getByRole("checkbox",{name:/预算.md/}));
 fireEvent.change(within(dialog).getByLabelText("交给"),{target:{value:"j-reviewer"}});
}
it("uses the owner return on the exact current draft as prefilled revision feedback",async()=>{
 const data=fixture(),task=data.project.tasks[0],onCreated=vi.fn();
 const row:api.ProjectOwnerDelivery={task_id:task.id,task_title:task.title,attempt:sid,attempt_number:2,revision_number:1,
   artifact_id:"a-current",artifact_sha256:"b".repeat(64),report_sha256:"a".repeat(64),name:"预算.md",
   delivered_at:1,author_id:"j-author",author_name:"原作者",status:"returned",review:{status:"unverified"},
   review_token:"c".repeat(64),decision:{id:"e0012",task_id:task.id,attempt:sid,artifact_id:"a-current",
     artifact_sha256:"b".repeat(64),report_sha256:"a".repeat(64),verdict:"return",feedback:"核对第 18 人",
     at:2,review:{status:"unverified"},review_token:"c".repeat(64),decided_by:"user"}};
 render(<ProjectTaskFollowupControl data={data} task={task} loading={false} ownerRevision={row} onCreated={onCreated}/>);
 const form=within(await screen.findByRole("dialog"));
 expect(form.getByRole<HTMLInputElement>("checkbox",{name:/预算.md/}).checked).toBe(true);
 expect(form.getByLabelText<HTMLTextAreaElement>("修改反馈（必填）").value).toBe("核对第 18 人");
 expect(form.getByLabelText<HTMLSelectElement>("交给").value).toBe("j-author");
 expect(api.createProjectTaskFollowup).not.toHaveBeenCalled();
 fireEvent.click(form.getByTestId("project-followup-confirm"));
 await waitFor(()=>expect(api.createProjectTaskFollowup).toHaveBeenCalledWith(pid,task.id,expect.objectContaining({
   kind:"revision",source_attempt:sid,source_report_sha256:row.report_sha256,artifact_ids:[row.artifact_id],
   assignee:"j-author",feedback:"核对第 18 人",
 })));
 expect(api.runProjectTask).not.toHaveBeenCalled();
});
it("shows actual source author/attempt after handoff, requires explicit files, and cancels with focus return",async()=>{
 const {dialog,trigger,onCreated}=await scene();
 expect(within(dialog).getByTestId("project-followup-source").textContent).toContain("原作者 · 第 2 次执行");
 expect(within(dialog).queryByText(/预算旧稿/)).toBeNull();
 expect(within(dialog).queryByRole("option",{name:/作者分身/})).toBeNull();
 expect((within(dialog).getByTestId("project-followup-confirm") as HTMLButtonElement).disabled).toBe(true);
 const cancel=within(dialog).getByRole("button",{name:"取消"});expect(document.activeElement).toBe(cancel);
 fireEvent.keyDown(cancel,{key:"Tab",shiftKey:true});expect(dialog.contains(document.activeElement)).toBe(true);
 fireEvent.keyDown(document.activeElement!,{key:"Escape"});await waitFor(()=>expect(screen.queryByRole("dialog")).toBeNull());
 expect(document.activeElement).toBe(trigger);expect(api.createProjectTaskFollowup).not.toHaveBeenCalled();expect(onCreated).not.toHaveBeenCalled();expect(api.runProjectTask).not.toHaveBeenCalled();
});
it("creates one separate queued task on double click and never invokes execution",async()=>{
 const {dialog,onCreated}=await scene();select(dialog);
 let resolve!:(value:api.CreateProjectTaskFollowupResult)=>void;
 vi.mocked(api.createProjectTaskFollowup).mockImplementationOnce(()=>new Promise(done=>{resolve=done;}));
 const confirm=within(dialog).getByTestId("project-followup-confirm");
 act(()=>{fireEvent.click(confirm);fireEvent.click(confirm);});expect(api.createProjectTaskFollowup).toHaveBeenCalledTimes(1);
 const request=vi.mocked(api.createProjectTaskFollowup).mock.calls[0][2];expect(request).toMatchObject({kind:"review",artifact_ids:["a-current"],assignee:"j-reviewer",source_attempt:sid});
 expect(request).not.toHaveProperty("supplemental_paths");expect(request).not.toHaveProperty("source_author");
 expect((confirm as HTMLButtonElement).disabled).toBe(true);expect((within(dialog).getByRole("button",{name:"取消"}) as HTMLButtonElement).disabled).toBe(true);
 fireEvent.keyDown(dialog,{key:"Escape"});expect(screen.getByRole("dialog")).toBeTruthy();
 await act(async()=>resolve(result(request)));expect(onCreated).toHaveBeenCalledWith(expect.objectContaining({status:"queued",runs:[]}));expect(api.runProjectTask).not.toHaveBeenCalled();
});
it("preserves feedback and selection after refusal and reuses the same request ID for the same retry",async()=>{
 const {dialog}=await scene("revision");select(dialog);
 const feedback=within(dialog).getByLabelText("修改反馈（必填）");const confirm=within(dialog).getByTestId("project-followup-confirm");
 expect((confirm as HTMLButtonElement).disabled).toBe(true);fireEvent.change(feedback,{target:{value:"仅重算18人合计，原稿不要改"}});
 vi.mocked(api.createProjectTaskFollowup).mockRejectedValueOnce(new Error("source_changed: 请核对登记版本"));fireEvent.click(confirm);
 await within(dialog).findByRole("alert");expect((within(dialog).getByLabelText("修改反馈（必填）") as HTMLTextAreaElement).value).toBe("仅重算18人合计，原稿不要改");
 expect((within(dialog).getByRole("checkbox",{name:/预算.md/}) as HTMLInputElement).checked).toBe(true);
 await waitFor(()=>expect((confirm as HTMLButtonElement).disabled).toBe(false));fireEvent.click(confirm);
 await waitFor(()=>expect(api.createProjectTaskFollowup).toHaveBeenCalledTimes(2));
 const calls=vi.mocked(api.createProjectTaskFollowup).mock.calls;expect(calls[1][2].request_id).toBe(calls[0][2].request_id);expect(crypto.randomUUID).toHaveBeenCalledTimes(1);
});
it("sends supplemental relative paths only after an explicit opt-in",async()=>{
 const {dialog}=await scene();select(dialog);
 const toggle=within(dialog).getByRole("checkbox",{name:"另附项目目录中的文件"});fireEvent.click(toggle);
 const paths=within(dialog).getByLabelText("文件相对路径，每行一条");fireEvent.change(paths,{target:{value:"材料/核算依据.csv\n旧稿.md"}});
 fireEvent.click(toggle);vi.mocked(api.createProjectTaskFollowup).mockRejectedValueOnce(new Error("保留窗口"));fireEvent.click(within(dialog).getByTestId("project-followup-confirm"));
 await within(dialog).findByRole("alert");expect(vi.mocked(api.createProjectTaskFollowup).mock.calls[0][2]).not.toHaveProperty("supplemental_paths");
 fireEvent.click(toggle);fireEvent.click(within(dialog).getByTestId("project-followup-confirm"));
 await waitFor(()=>expect(api.createProjectTaskFollowup).toHaveBeenCalledTimes(2));expect(vi.mocked(api.createProjectTaskFollowup).mock.calls[1][2].supplemental_paths).toEqual(["材料/核算依据.csv","旧稿.md"]);
});
it.each(["resolve","reject"])("source-version refresh closes old confirmation, retains feedback, and ignores late %s",async outcome=>{
 const {dialog,data,view,onCreated}=await scene("revision");select(dialog);fireEvent.change(within(dialog).getByLabelText("修改反馈（必填）"),{target:{value:"仅修合计，保留原稿"}});
 let resolve!:(value:api.CreateProjectTaskFollowupResult)=>void,reject!:(reason:Error)=>void;
 vi.mocked(api.createProjectTaskFollowup).mockImplementationOnce(()=>new Promise((done,fail)=>{resolve=done;reject=fail;}));fireEvent.click(within(dialog).getByTestId("project-followup-confirm"));
 const old=vi.mocked(api.createProjectTaskFollowup).mock.calls[0][2];const next=structuredClone(data);next.project.tasks[0].source_report_sha256="f".repeat(64);
 view.rerender(<ProjectTaskFollowupControl data={next} task={next.project.tasks[0]} loading={false} onCreated={onCreated}/>);
 await waitFor(()=>expect(screen.queryByRole("dialog")).toBeNull());expect(screen.getByRole("alert").textContent).toContain("来源版本或成员已变化");
 await act(async()=>{if(outcome==="resolve")resolve(result(old));else reject(new Error("旧请求错误"));});expect(onCreated).not.toHaveBeenCalled();
 fireEvent.click(screen.getByRole("button",{name:"根据反馈修改"}));expect((screen.getByLabelText("修改反馈（必填）") as HTMLTextAreaElement).value).toBe("仅修合计，保留原稿");
 expect((screen.getByRole("checkbox",{name:/预算.md/}) as HTMLInputElement).checked).toBe(false);expect(api.runProjectTask).not.toHaveBeenCalled();
});
it.each([api.WALL_CHANGED,api.ASSISTANT_CONTEXT_CHANGED])("account boundary %s discards a late result and account-local draft",async event=>{
 const {dialog,onCreated}=await scene();select(dialog);let finish!:(value:api.CreateProjectTaskFollowupResult)=>void;
 vi.mocked(api.createProjectTaskFollowup).mockImplementationOnce(()=>new Promise(done=>{finish=done;}));fireEvent.click(within(dialog).getByTestId("project-followup-confirm"));const sent=vi.mocked(api.createProjectTaskFollowup).mock.calls[0][2];
 act(()=>window.dispatchEvent(new Event(event)));await waitFor(()=>expect(screen.queryByRole("dialog")).toBeNull());await act(async()=>finish(result(sent)));expect(onCreated).not.toHaveBeenCalled();expect(api.runProjectTask).not.toHaveBeenCalled();
});
it("does not confirm during a project refresh and disables legacy source without hiding the report",async()=>{
 const {data,view,dialog,onCreated}=await scene();select(dialog);
 view.rerender(<ProjectTaskFollowupControl data={data} task={data.project.tasks[0]} loading onCreated={onCreated}/>);
 expect((within(dialog).getByTestId("project-followup-confirm") as HTMLButtonElement).disabled).toBe(true);
 cleanup();const legacy=fixture();legacy.project.tasks[0].source_author=undefined;
 vi.spyOn(api,"getProjectDetail").mockResolvedValue(legacy);render(<ProjectDetailView selection={{id:pid,taskId:"t-source"}}/>);
 expect((await screen.findByRole("button",{name:"请另一位成员检查"}) as HTMLButtonElement).disabled).toBe(true);expect(screen.getByText("原稿内容保留")).toBeTruthy();
});
it("the actual project-detail producer opens the returned task and preserves source links without calling run",async()=>{
 const data=fixture();vi.spyOn(api,"getProjectDetail").mockImplementation(async()=>data);
 vi.mocked(api.createProjectTaskFollowup).mockImplementation(async (_p,_t,request)=>{const value=result(request);data.project.tasks.push(value.task);return value;});
 render(<ProjectDetailView selection={{id:pid,taskId:"t-source"}}/>);fireEvent.click(await screen.findByRole("button",{name:"请另一位成员检查"}));
 const dialog=screen.getByRole("dialog");select(dialog);fireEvent.click(within(dialog).getByTestId("project-followup-confirm"));
 await screen.findByRole("heading",{name:"新检查任务"});expect(screen.getByRole("button",{name:"执行"})).toBeTruthy();
 expect(screen.getByTestId("project-followup-origin").textContent).toContain("原作者");expect(api.runProjectTask).not.toHaveBeenCalled();
 fireEvent.click(screen.getByRole("button",{name:"查看原任务与报告"}));await screen.findByRole("heading",{name:"活动预算原稿"});expect(screen.getByText("原稿内容保留")).toBeTruthy();
});

const plannedReview:api.ProjectTaskDetail={id:"t-planned",project_id:pid,title:"独立核对实际初稿",status:"queued",
 assignee:"j-reviewer",runs:[],instructions:"核对记录并留出处。",criteria:["核对地点与报名状态"],can_edit_contract:true};

it("uses the selected existing task and assigned member and reopens that exact task",async()=>{
 const data=fixture();data.project.tasks.push(plannedReview,
  {...plannedReview,id:"t-self",title:"由作者复查",assignee:"j-author"},
  {...plannedReview,id:"t-started",title:"已有执行",runs:[{status:"interrupted"}]});
 const original=data.project.artifacts[0];
 Object.assign(original,{source_kind:"task_attempt",source_turn_id:"b".repeat(32),
  source_path:`${data.project.workspace}/材料/预算.md`,path:`${data.project.workspace}/.project-artifacts/登记预算.md`});
 vi.spyOn(api,"readArtifact").mockResolvedValue({ok:true,kind:"markdown",path:original.path,content:"核对用的登记快照"});
 vi.spyOn(api,"getProjectDetail").mockImplementation(async()=>data);
 vi.mocked(api.createProjectTaskFollowup).mockImplementation(async (_project,_source,request)=>{
  const value=result(request);value.task.followup!.source_manifest[0].path="材料/预算.md";
  value.task={...plannedReview,followup:{...value.task.followup!,target_plan_task_id:plannedReview.id},can_edit_contract:false};
  data.project.tasks[1]=value.task;return value;
 });
 render(<ProjectDetailView selection={{id:pid,taskId:"t-source"}}/>);
 fireEvent.click(await screen.findByRole("button",{name:"请另一位成员检查"}));
 const dialog=screen.getByRole("dialog");const target=within(dialog).getByLabelText("检查任务");
 expect(within(dialog).getByRole("option",{name:"独立核对实际初稿 · 真正检查人"})).toBeTruthy();
 expect(within(dialog).queryByRole("option",{name:/由作者复查|已有执行/})).toBeNull();
 fireEvent.change(target,{target:{value:"t-planned"}});
 expect(within(dialog).queryByLabelText("交给")).toBeNull();
 expect(within(dialog).getByText("核对地点与报名状态")).toBeTruthy();
 fireEvent.click(within(dialog).getByRole("checkbox",{name:/预算.md/}));
 fireEvent.click(within(dialog).getByRole("button",{name:"绑定到计划任务"}));
 await screen.findByRole("heading",{name:plannedReview.title});
 expect(api.createProjectTaskFollowup).toHaveBeenCalledWith(pid,"t-source",expect.objectContaining({
  kind:"review",target_plan_task_id:"t-planned",assignee:"j-reviewer",source_attempt:sid,artifact_ids:["a-current"],
 }));
 expect(api.runProjectTask).not.toHaveBeenCalled();
 fireEvent.click(screen.getByRole("button",{name:"执行"}));
 await waitFor(()=>expect(api.runProjectTask).toHaveBeenCalledWith(pid,"t-planned",undefined));
 fireEvent.click(within(screen.getByTestId("project-followup-origin")).getByRole("button",{name:"预算.md"}));
 await waitFor(()=>expect(api.readArtifact).toHaveBeenCalledWith(sid,original.path));
});

it("keeps the version and files selected if a refresh invalidates the chosen plan destination",async()=>{
 const data=fixture(),onCreated=vi.fn();data.project.tasks.push(plannedReview);
 const view=render(<ProjectTaskFollowupControl data={data} task={data.project.tasks[0]} loading={false} onCreated={onCreated}/>);
 fireEvent.click(screen.getByRole("button",{name:"请另一位成员检查"}));
 const dialog=screen.getByRole("dialog");const file=within(dialog).getByRole("checkbox",{name:/预算.md/});
 fireEvent.click(file);fireEvent.change(within(dialog).getByLabelText("检查任务"),{target:{value:"t-planned"}});
 const next=structuredClone(data);next.project.tasks[1].runs=[{status:"running"}];next.project.tasks[1].status="running";
 view.rerender(<ProjectTaskFollowupControl data={next} task={next.project.tasks[0]} loading={false} onCreated={onCreated}/>);
 expect(within(dialog).getByRole("alert").textContent).toContain("计划任务已变化");
 expect((file as HTMLInputElement).checked).toBe(true);
 expect((within(dialog).getByTestId("project-followup-confirm") as HTMLButtonElement).disabled).toBe(true);
 expect(api.createProjectTaskFollowup).not.toHaveBeenCalled();
 fireEvent.change(within(dialog).getByLabelText("检查任务"),{target:{value:""}});
 fireEvent.change(within(dialog).getByLabelText("交给"),{target:{value:"j-reviewer"}});
 fireEvent.click(within(dialog).getByRole("button",{name:"创建检查任务"}));
 await waitFor(()=>expect(api.createProjectTaskFollowup).toHaveBeenCalledTimes(1));
 expect(vi.mocked(api.createProjectTaskFollowup).mock.calls[0][2]).not.toHaveProperty("target_plan_task_id");
});

it.each(["project","task"])("actual detail selection %s ignores the previous task's late success",async boundary=>{
 const data=fixture();vi.spyOn(api,"getProjectDetail").mockResolvedValue(data);
 let finish!:(value:api.CreateProjectTaskFollowupResult)=>void;
 vi.mocked(api.createProjectTaskFollowup).mockImplementationOnce(()=>new Promise(done=>{finish=done;}));
 const view=render(<ProjectDetailView selection={{id:pid,taskId:"t-source"}}/>);
 fireEvent.click(await screen.findByRole("button",{name:"请另一位成员检查"}));const dialog=screen.getByRole("dialog");select(dialog);fireEvent.click(within(dialog).getByTestId("project-followup-confirm"));
 const sent=vi.mocked(api.createProjectTaskFollowup).mock.calls[0][2];const next=fixture();next.project.title="另一项工作";next.project.tasks[0].title="新选择的任务";
 const nextProject=boundary==="project"?"p-other":pid,nextTask=boundary==="task"?"t-other":"t-source";
 next.project.id=nextProject;next.project.tasks[0].id=nextTask;
 vi.mocked(api.getProjectDetail).mockResolvedValue(next);view.rerender(<ProjectDetailView selection={{id:nextProject,taskId:nextTask}}/>);
 await screen.findByRole("heading",{name:"新选择的任务"});const reads=vi.mocked(api.getProjectDetail).mock.calls.length;
 await act(async()=>finish(result(sent)));expect(screen.queryByRole("heading",{name:"新检查任务"})).toBeNull();
 expect(screen.getByRole("heading",{name:"新选择的任务"})).toBeTruthy();expect(api.getProjectDetail).toHaveBeenCalledTimes(reads);expect(api.runProjectTask).not.toHaveBeenCalled();
});
it("a refreshed source assignee closes the old confirmation without losing feedback",async()=>{
 const {data,view,dialog,onCreated}=await scene("revision");
 fireEvent.change(within(dialog).getByLabelText("修改反馈（必填）"),{target:{value:"先保留原稿"}});
 const next=structuredClone(data);next.project.tasks[0].assignee="j-author";
 view.rerender(<ProjectTaskFollowupControl data={next} task={next.project.tasks[0]} loading={false} onCreated={onCreated}/>);
 await waitFor(()=>expect(screen.queryByRole("dialog")).toBeNull());fireEvent.click(screen.getByRole("button",{name:"根据反馈修改"}));
 expect((screen.getByLabelText("修改反馈（必填）") as HTMLTextAreaElement).value).toBe("先保留原稿");expect(api.createProjectTaskFollowup).not.toHaveBeenCalled();
});

it("file choices keep working names compact and expose exact saved version only on expansion",async()=>{
 const data=fixture(),root="/synthetic/接受现场/社区活动项目/固定来源-"+"x".repeat(48);
 data.project.workspace=root;
 const artifact=data.project.artifacts[0];artifact.source_path=root+"/材料/预算.md";
 artifact.path=root+"/.project-artifacts/"+"b".repeat(64)+"/预算第二稿.md";
 render(<ProjectTaskFollowupControl data={data} task={data.project.tasks[0]} loading={false} onCreated={vi.fn()}/>);
 fireEvent.click(screen.getByRole("button",{name:"请另一位成员检查"}));const dialog=await screen.findByRole("dialog");
 const choice=within(dialog).getByRole("checkbox",{name:/预算.md/});
 expect(choice.closest("label")!.textContent).toContain("预算.md");expect(choice.closest("label")!.textContent).toContain("材料/预算.md");
 expect(choice.closest("label")!.textContent).not.toContain(root);expect(choice.closest("label")!.textContent).not.toContain(".project-artifacts");
 const details=within(dialog).getByTestId("project-followup-version") as HTMLDetailsElement;
 expect(details.open).toBe(false);expect(within(details).getByText(artifact.source_path,{exact:true})).toBeTruthy();
 expect(within(details).getByText(artifact.path,{exact:true})).toBeTruthy();
 fireEvent.click(within(details).getByText("查看来源版本详情"));
 await waitFor(()=>expect(details.open).toBe(true));expect(within(details).getByText(artifact.sha256!,{exact:true})).toBeTruthy();
 fireEvent.click(choice);fireEvent.change(within(dialog).getByLabelText("交给"),{target:{value:"j-reviewer"}});
 fireEvent.click(within(dialog).getByTestId("project-followup-confirm"));
 await waitFor(()=>expect(api.createProjectTaskFollowup).toHaveBeenCalledTimes(1));
 expect(vi.mocked(api.createProjectTaskFollowup).mock.calls[0][2].artifact_ids).toEqual(["a-current"]);
});
