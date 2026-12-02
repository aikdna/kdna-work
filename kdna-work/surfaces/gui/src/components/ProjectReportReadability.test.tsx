// Display-only controls for the db422bb5 report/registered-file reading defects.
// Use the old public ProjectDetailView entry: old source fails behavior, not imports.
import {afterEach,beforeEach,expect,it,vi} from "vitest";
import {cleanup,fireEvent,render,screen,waitFor,within} from "@testing-library/react";
import {initI18n} from "../i18n";
import * as api from "../api";
import {ProjectDetailView} from "./ProjectDetailView";

initI18n();
const pid="p123456abcdef",sourceSid=`${pid}#j-author#t-source#original`,sid=`${pid}#j-reviewer#t-review#checked`;
const saved="/synthetic/private/state/projects/.followups/project/task/attempt/.project-artifacts/deliveries/turn/long-digest/检查报告.md";
const original="/synthetic/private/work/检查报告.md";
const sha="b".repeat(64);
function member(id:string,name:string):api.ProjectMemberRow{return {id,name,role:"writer",role_title:"成员",tenure:"project",domain:"",resident_ref:"",kind:"cowork",icon:"",archived:false,status:"active",reports_to:"",progress:{done:0,total:1},artifacts:1};}
function scene():api.ProjectDetail {
  const checks=Array.from({length:14},(_,index)=>({criterion:`判据 ${index+1}`,method:index%2?"inspection":"execution",expected:`预期 ${index+1}`,observed:`盘上观察 ${index+1}`,evidence_ids:[`call-${index+1}`]}));
  const findings=["场地费用仍需负责人确认"];
  const detail=JSON.stringify({verdict:"pass",checks,findings});
  return {ok:true,assistant_managed:false,project:{id:pid,title:"社区活动",goal:"分别检查已保存版本",status:"active",workspace:"/synthetic/private/work",tasks:[
    {id:"t-source",project_id:pid,title:"预算原稿",assignee:"j-author",status:"reported",criteria:[],runs:[{session_id:sourceSid,status:"reported"}]},
    {id:"t-review",project_id:pid,title:"独立复核预算",assignee:"j-reviewer",status:"reported",criteria:checks.map(row=>row.criterion),
      runs:[{session_id:sid,status:"reported",artifact:original}],report:{detail,evidence:{session_id:sid},artifacts:["saved-review"]},
      followup:{kind:"review",request_id:"readable-review-request",request_sha256:"e".repeat(64),source_task_id:"t-source",source_attempt:sourceSid,source_author:"j-author",
        source_report_sha256:"a".repeat(64),source_manifest:[{artifact_id:"saved-source",path:"budget.md",bytes:10,sha256:"f".repeat(64)}],source_sha256:"c".repeat(64),supplemental_manifest:[],supplemental_sha256:"d".repeat(64)},
      review:{verdict:"assessment_recorded",accepted:false,machine_verified:false,evidence_linked:true,independent:true,reviewer:"j-reviewer",reviewer_name:"实际检查人",reviewer_session:sid,
        review_task_id:"t-review",source_task_id:"t-source",assignee_session:sourceSid,source_report_sha256:"a".repeat(64),source_sha256:"c".repeat(64),supplemental_sha256:"d".repeat(64),detail,checks,findings}},
  ],artifacts:[{id:"saved-review",task_id:"t-review",path:saved,source_path:original,kind:"text/markdown",sha256:sha,produced_by:"j-reviewer",source_session_id:sid,source_turn_id:"a".repeat(32),source_kind:"task_attempt"}]},
  members:[member("j-author","原作者"),member("j-reviewer","实际检查人")],needs_you:[],tasks:{reported:2},artifacts:1};
}
beforeEach(()=>{
  vi.spyOn(api,"getProjectDetail").mockResolvedValue(scene());
  vi.spyOn(api,"readArtifact").mockResolvedValue({ok:true,path:saved,abs_path:saved,kind:"markdown",content:"原件正文保持不变"});
  vi.spyOn(api,"revealArtifact").mockResolvedValue({ok:true});
  vi.spyOn(api,"runProjectTask");
});
afterEach(()=>{cleanup();vi.restoreAllMocks();});

it("collapses registered paths and version identity while preserving body and original-file actions",async()=>{
  render(<ProjectDetailView selection={{id:pid,taskId:"t-review"}}/>);
  fireEvent.click(await screen.findByRole("button",{name:/检查报告.md 独立复核预算/}));
  await screen.findByText("原件正文保持不变");
  const details=screen.getByText(saved).closest("details") as HTMLDetailsElement;
  expect(details).not.toBeNull();expect(details.open).toBe(false);
  expect(within(details).getByText(sha,{exact:false})).toBeTruthy();
  expect(screen.getByText("原件正文保持不变").closest("details")).toBeNull();
  fireEvent.click(screen.getByRole("button",{name:"打开原件"}));
  await waitFor(()=>expect(api.revealArtifact).toHaveBeenCalledWith(sid,saved,"open"));
  expect(api.readArtifact).toHaveBeenCalledWith(sid,saved);
  fireEvent.click(within(details).getByText("查看来源版本详情"));
  expect(details.open).toBe(true);expect(within(details).getByText(original,{exact:false})).toBeTruthy();
  expect(api.runProjectTask).not.toHaveBeenCalled();
});

it("reads all 14 host-bound checks and findings without displaying a JSON wall or granting acceptance",async()=>{
  const value=scene(),raw=value.project.tasks[1].report!.detail!;
  render(<ProjectDetailView selection={{id:pid,taskId:"t-review"}}/>);
  const report=await screen.findByTestId("project-review-report");
  expect(within(report).getAllByTestId("project-review-check")).toHaveLength(14);
  expect(within(report).getByText("预期 14")).toBeTruthy();expect(within(report).getByText("盘上观察 14")).toBeTruthy();
  expect(within(report).getAllByText("执行检查")).toHaveLength(7);
  expect(within(report).getByText("场地费用仍需负责人确认")).toBeTruthy();
  expect(within(report).getByText("待验收")).toBeTruthy();
  const rawElement=within(report).getByText(raw),fold=rawElement.closest("details") as HTMLDetailsElement;
  expect(fold.open).toBe(false);fireEvent.click(within(fold).getByText("查看原始复核报告"));expect(fold.open).toBe(true);
  expect(value.project.tasks[1].report!.detail).toBe(raw);expect(value.project.tasks[1].review!.accepted).toBe(false);
  expect(api.runProjectTask).not.toHaveBeenCalled();expect(api.readArtifact).not.toHaveBeenCalled();
});

it("reads host-bound checks from a complete fenced report while preserving the original and pending decision", async () => {
  const value = scene(), task = value.project.tasks[1];
  const original = "```json\n" + task.report!.detail + "\n```";
  task.report!.detail = original;
  task.review!.detail = original;
  vi.mocked(api.getProjectDetail).mockResolvedValue(value);
  render(<ProjectDetailView selection={{id:pid,taskId:task.id}}/>);
  const report = await screen.findByTestId("project-review-report");
  expect(within(report).getAllByTestId("project-review-check")).toHaveLength(14);
  expect(within(report).getByText("以下检查有本次复核记录可对应。交付要求是否都已覆盖仍待确认。")).toBeTruthy();
  expect(within(report).getByText("待验收")).toBeTruthy();
  expect(within(report).getByText("查看原始复核报告").closest("details")?.textContent).toContain(original.split("\n")[1]);
  expect(task.review!.accepted).toBe(false);
});

it("keeps pending and explicitly withdrawn checks beside the corrected report", async () => {
  const value = scene(), task = value.project.tasks[1];
  const initial = "首次回复保留原检查的完整上下文。";
  task.review_correction = {
    initial_detail: initial,
    pending_checks: ["核对是否需要预订"],
    withdrawn_checks: [{criterion:"核对纸质凭证",reason:"该凭证属于另一个地点。"}],
  };
  vi.mocked(api.getProjectDetail).mockResolvedValue(value);
  render(<ProjectDetailView selection={{id:pid,taskId:task.id}}/>);
  const report = await screen.findByTestId("project-review-report");
  expect(within(report).getByRole("heading",{name:"有证据对应的检查"})).toBeTruthy();
  expect(within(report).getByRole("region",{name:"待补证的原检查"}).textContent).toContain("核对是否需要预订");
  const withdrawn=within(report).getByRole("region",{name:"复核人已明确撤回"});
  expect(within(withdrawn).getByText("核对纸质凭证")).toBeTruthy();
  expect(within(withdrawn).getByText("该凭证属于另一个地点。")).toBeTruthy();
  fireEvent.click(within(report).getByText("查看首次复核报告"));
  expect(within(report).getByText(initial).closest("details")?.open).toBe(true);
  expect(within(report).getByText("查看补正报告")).toBeTruthy();
  expect(within(report).getByText("待验收")).toBeTruthy();
});

it.each(["nonreview","empty_link","foreign_review","different_source","accepted","unlinked","missing_linkage","invalid_checks","invalid_findings","invalid_json"])("preserves raw report for %s rather than inventing a verified formal assessment",async mutation=>{
  const value=scene(),task=value.project.tasks[1];
  if(mutation==="nonreview")task.followup!.kind="revision";
  if(mutation==="empty_link")task.followup=undefined;
  if(mutation==="foreign_review")task.review!.reviewer_session=sourceSid;
  if(mutation==="different_source")task.review!.source_sha256="f".repeat(64);
  if(mutation==="accepted")task.review!.accepted=true;
  if(mutation==="unlinked")task.review!.evidence_linked=false;
  if(mutation==="missing_linkage")delete task.review!.evidence_linked;
  if(mutation==="invalid_checks")task.review!.checks=[{criterion:"looks convincing",observed:{unsafe:true}}];
  if(mutation==="invalid_findings")task.review!.findings=[{text:"unvalidated object"}];
  if(mutation==="invalid_json"){
    task.report!.detail="{未完成的 JSON；原说明仍可读";
    task.review!.detail=task.report!.detail; // even plausible host fields must not disguise broken original JSON
  }
  vi.mocked(api.getProjectDetail).mockResolvedValue(value);
  render(<ProjectDetailView selection={{id:pid,taskId:"t-review"}}/>);
  const raw=await screen.findByText(task.report!.detail!);
  expect(screen.queryByTestId("project-review-report")).toBeNull();expect(raw.closest("details")).toBeNull();
  expect(api.runProjectTask).not.toHaveBeenCalled();
});
