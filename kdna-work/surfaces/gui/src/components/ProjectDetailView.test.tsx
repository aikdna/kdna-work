import {afterEach,beforeEach,expect,it,vi} from "vitest";
import {act,cleanup,fireEvent,render,screen,waitFor,within} from "@testing-library/react";
import i18n,{initI18n} from "../i18n";
import * as api from "../api";
import {ProjectDetailView} from "./ProjectDetailView";
initI18n();
vi.mock("./RightRail",()=>({ArtifactViewer:(p:any)=><div data-testid="file-view" data-private={String(p.protectedSession)}>{p.content?.content || p.content?.error}<button onClick={()=>p.onOpenEntry('other.txt')}>linked file</button></div>}));
const snapshot=():api.ProjectDetail=>({ok:true,assistant_managed:true,project:{id:"p1",title:"活动说明",goal:"很长的原需求",workspace:"/sample",status:"active",tasks:[{id:"t1",title:"整理活动文字",status:"reported",assignee:"writer",criteria:["原字符串必须保持"],instructions:"完整任务说明不能挤掉报告",runs:[{session_id:"p1#writer#t1#old",artifact:"report-old.md",status:"reported"},{session_id:"p1#writer#t1#new",artifact:"report.md",status:"reported"}],report:{detail:"已生成可继续编辑的内容。\n\n[活动文字](artifact:content/活动.txt)",evidence:{session_id:"p1#writer#t1#new"}}}],artifacts:[{id:"a1",task_id:"t1",path:"report.md",kind:"text/markdown",sha256:"a".repeat(64),produced_by:"writer"},{id:"a0",task_id:"t1",path:"report-old.md",kind:"text/markdown",sha256:"b".repeat(64),produced_by:"writer"}]},members:[{id:"writer",name:"编辑",role_title:"内容编辑",role:"editor",tenure:"project",domain:"writing",resident_ref:"",kind:"cowork",icon:"",archived:false,status:"active",reports_to:"",progress:{done:1,total:1},artifacts:2}],tasks:{reported:1},needs_you:[],artifacts:2});
beforeEach(()=>{vi.spyOn(api,"getProjectDetail").mockResolvedValue(snapshot());vi.spyOn(api,"readArtifact").mockResolvedValue({ok:true,path:"",kind:"text",content:"实际内容"});});
afterEach(()=>{cleanup();vi.restoreAllMocks();});

it("decides only the named draft version and shows the verified review state and retained decisions on reopen",async()=>{
  const value=snapshot();value.assistant_managed=false;
  const author=value.project.tasks[0];
  value.project.tasks=[{...author,id:"t-first",title:"修改简报"},{...author,id:"t-second",title:"修改简报"},
    {...author,id:"t-check",title:"陈实原有复核",report:{detail:"员工声明通过，宿主证据不足"}}];
  const drafts:api.ProjectOwnerDelivery[]=["first","second"].map((id,index)=>({task_id:`t-${id}`,task_title:"修改简报",
    attempt:`p1#writer#t-${id}#run`,attempt_number:1,report_sha256:String(index+1).repeat(64),
    artifact_id:`record-${id}`,artifact_sha256:String(index+3).repeat(64),name:"稿件.md",revision_number:index+1,
    delivered_at:1795920000+index,author_id:"writer",author_name:"李岚",status:"pending",
    review:index?{status:"unverified",reviewer_name:"陈实",task_id:"t-check"}:{status:"not_reviewed"},
    review_token:String(index+5).repeat(64),decision:null}));
  value.owner_deliveries=drafts;
  value.project.artifacts=drafts.map(row=>({id:row.artifact_id,task_id:row.task_id,path:`${row.artifact_id}/稿件.md`,
    kind:"text/markdown",sha256:row.artifact_sha256,produced_by:"writer",source_session_id:row.attempt,
    source_turn_id:"f".repeat(32),source_kind:"task_attempt",source_path:"/sample/work/稿件.md"}));
  for(const [i,row] of drafts.entries()){
    value.project.tasks[i].runs=[{session_id:row.attempt,status:"reported",artifact:"host-report.md"}];
    value.project.tasks[i].report={artifacts:[row.artifact_id],evidence:{session_id:row.attempt}};
  }
  vi.mocked(api.getProjectDetail).mockResolvedValue(value);
  const decide=vi.spyOn(api,"decideProjectOwnerDelivery").mockImplementation(async(_id,row,verdict,feedback)=>{
    const decision={id:`e-${row.artifact_id}`,at:1795920002,decided_by:"user" as const,task_id:row.task_id,
      attempt:row.attempt,artifact_id:row.artifact_id,artifact_sha256:row.artifact_sha256,report_sha256:row.report_sha256,
      review:row.review,review_token:row.review_token,verdict,feedback};
    value.owner_deliveries=value.owner_deliveries!.map(current=>current.artifact_id===row.artifact_id
      ? {...current,status:verdict==="accept"?"accepted":"returned",decision}:current);
    return decision;
  });
  render(<ProjectDetailView selection={{id:"p1"}}/>);
  const first=within(await screen.findByTestId("owner-delivery-record-first"));
  const second=within(screen.getByTestId("owner-delivery-record-second"));
  expect(first.getByText(/修改稿 1/)).toBeTruthy();
  expect(first.getByText("尚未独立复核")).toBeTruthy();
  expect(second.getByText(/修改稿 2/)).toBeTruthy();
  expect(second.getByText(/陈实.*验证不足/)).toBeTruthy();
  fireEvent.click(first.getByRole("button",{name:"接受"}));
  const accept=within(screen.getByRole("dialog"));
  expect(accept.getByText(/修改稿 1/)).toBeTruthy();
  expect(decide).not.toHaveBeenCalled();
  fireEvent.click(accept.getByRole("button",{name:"接受这份稿件"}));
  expect(await first.findByText("你已接受")).toBeTruthy();
  expect(second.getByText("待你决定")).toBeTruthy();
  fireEvent.click(second.getByRole("button",{name:"退回"}));
  const sendBack=within(screen.getByRole("dialog"));
  const confirm=sendBack.getByRole<HTMLButtonElement>("button",{name:"退回这份稿件"});
  expect(confirm.disabled).toBe(true);
  fireEvent.change(sendBack.getByLabelText("退回反馈"),{target:{value:"核对报名截止日"}});
  fireEvent.click(confirm);
  expect(await second.findByText("已退回")).toBeTruthy();
  expect(decide).toHaveBeenNthCalledWith(1,"p1",drafts[0],"accept","");
  expect(decide).toHaveBeenNthCalledWith(2,"p1",drafts[1],"return","核对报名截止日");
  cleanup();
  render(<ProjectDetailView selection={{id:"p1"}}/>);
  expect(within(await screen.findByTestId("owner-delivery-record-first")).getByText("你已接受")).toBeTruthy();
  expect(within(screen.getByTestId("owner-delivery-record-second")).getByText("核对报名截止日")).toBeTruthy();
});

it("opens three protected versions then accepts the older revision and returns the unverified latest", async () => {
  const value = snapshot();
  const task = value.project.tasks[0];
  const paths = ["周六 14:00", "周日 15:00", "周日 16:00"];
  const drafts: api.ProjectOwnerDelivery[] = paths.map((_, index) => ({
    task_id: task.id, task_title: task.title, attempt: `p1#writer#t1#draft-${index}`,
    attempt_number: index + 1, report_sha256: String(index + 1).repeat(64),
    artifact_id: `frozen-${index}`, artifact_sha256: String(index + 4).repeat(64),
    name: "读书会通知.md", draft: { path: "读书会通知.md", bytes: 36 },
    revision_number: index, delivered_at: 1795920000 + index, author_id: "writer", author_name: "编辑",
    status: index === 2 ? "pending" : "superseded", review_token: String(index + 7).repeat(64), decision: null,
    allowed_decisions: index === 2 ? ["return"] : ["accept", "return"],
    review: { status: index === 2 ? "unverified" : "assessment_recorded", reviewer_name: "独立审阅人",
      reviewer_session: `p1#reviewer#t1#check-${index}` },
  }));
  value.owner_deliveries = drafts;
  task.runs = drafts.flatMap((row, index) => [
    { session_id: row.attempt, status: "reported", artifact: `author-${index}.md` },
    { session_id: row.review.reviewer_session!, status: "reported", artifact: `check-${index}.md` },
  ]);
  vi.mocked(api.getProjectDetail).mockResolvedValue(value);
  const file = vi.mocked(api.readArtifact).mockImplementation(async (session, path) => {
    const index = Number(session.slice(-1));
    return { ok: true, kind: "text", path, content: path.startsWith("check-") ? `核对了 ${paths[index]}` : paths[index] };
  });
  const decide = vi.spyOn(api, "decideProjectOwnerDelivery").mockImplementation(async (_project, row, verdict, feedback) => {
    const decision = { id: "saved", decided_by: "user" as const, at: 1795920003, task_id: row.task_id,
      attempt: row.attempt, artifact_id: row.artifact_id, artifact_sha256: row.artifact_sha256,
      report_sha256: row.report_sha256, review_token: row.review_token, review: row.review, verdict, feedback };
    value.owner_deliveries = value.owner_deliveries!.map(draft => draft.artifact_id === row.artifact_id
      ? { ...draft, status: verdict === "accept" ? "accepted" : "returned", decision, allowed_decisions: [] } : draft);
    return decision;
  });
  render(<ProjectDetailView selection={{ id: "p1" }} />);
  // Superseded historical drafts are collapsed by default; latest pending draft is shown up front.
  expect(await screen.findByTestId("owner-delivery-frozen-2")).toBeTruthy();
  expect(screen.queryByTestId("owner-delivery-frozen-0")).toBeNull();
  expect(screen.queryByTestId("owner-delivery-frozen-1")).toBeNull();
  const expandSuperseded = async () => {
    const toggle = screen.queryByTestId("owner-deliveries-superseded-toggle");
    if (toggle && toggle.getAttribute("aria-expanded") === "false") fireEvent.click(toggle);
  };
  for (const [index, row] of drafts.entries()) {
    await expandSuperseded();
    const card = within(await screen.findByTestId(`owner-delivery-${row.artifact_id}`));
    fireEvent.click(card.getByRole("button", { name: "查看稿件" }));
    await waitFor(() => expect(screen.getByTestId("file-view").textContent).toContain(paths[index]));
    expect(screen.getByTestId("file-view").getAttribute("data-private")).toBe("true");
    expect(file).toHaveBeenLastCalledWith(row.attempt, row.draft!.path);
    fireEvent.click(screen.getByTestId("project-detail-back"));
  }
  await expandSuperseded();
  const old = within(await screen.findByTestId("owner-delivery-frozen-1"));
  fireEvent.click(old.getByRole("button", { name: "查看复核" }));
  await waitFor(() => expect(file).toHaveBeenLastCalledWith(drafts[1].review.reviewer_session, "check-1.md"));
  fireEvent.click(screen.getByTestId("project-detail-back"));
  await expandSuperseded();
  fireEvent.click(within(await screen.findByTestId("owner-delivery-frozen-1")).getByRole("button", { name: "接受" }));
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "接受这份稿件" }));
  await waitFor(() => expect(decide).toHaveBeenCalledWith("p1", drafts[1], "accept", ""));
  const latest = within(await screen.findByTestId("owner-delivery-frozen-2"));
  expect(latest.getByText(/独立审阅人.*验证不足/)).toBeTruthy();
  expect(latest.queryByRole("button", { name: "接受" })).toBeNull();
  await waitFor(() => expect(latest.getByRole<HTMLButtonElement>("button", { name: "退回" }).disabled).toBe(false));
  fireEvent.click(latest.getByRole("button", { name: "退回" }));
  const confirmation = within(screen.getByRole("dialog"));
  fireEvent.change(confirmation.getByLabelText("退回反馈"), { target: { value: "请补上实际的时间核对记录" } });
  fireEvent.click(confirmation.getByRole("button", { name: "退回这份稿件" }));
  await waitFor(() => expect(decide).toHaveBeenCalledWith("p1", drafts[2], "return", "请补上实际的时间核对记录"));
  cleanup();
  render(<ProjectDetailView selection={{ id: "p1" }} />);
  expect(within(await screen.findByTestId("owner-delivery-frozen-1")).getByText("你已接受")).toBeTruthy();
  const returned = within(screen.getByTestId("owner-delivery-frozen-2"));
  expect(returned.getByText("已退回")).toBeTruthy();
  expect(returned.getByText(/独立审阅人.*验证不足/)).toBeTruthy();
});

it("starts the named queued project task with the explicitly chosen judgment mode", async () => {
  const value = snapshot();
  value.assistant_managed = false;
  value.project.tasks[0].status = "queued";
  vi.mocked(api.getProjectDetail).mockResolvedValue(value);
  vi.spyOn(api, "getTasks").mockResolvedValue({tasks:[],counts:{},pending:[],running:[],max_judgment_ids:2});
  vi.spyOn(api, "libraryAssets").mockResolvedValue({ok:true,assets:[]});
  const run = vi.spyOn(api, "runProjectTask").mockResolvedValue({ok:true,run_once:true});
  render(<ProjectDetailView selection={{id:"p1",taskId:"t1"}} />);
  expect(await screen.findByRole("button", {name:"执行"})).toBeTruthy();
  fireEvent.click(screen.getByRole("button", {name:"选择判断后执行"}));
  const picker = within(screen.getByTestId("project-task-judgment-panel"));
  expect((picker.getByRole("button", {name:"执行此任务"}) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(picker.getByRole("radio", {name:"不使用判断"}));
  expect(run).not.toHaveBeenCalled();
  fireEvent.click(picker.getByRole("button", {name:"执行此任务"}));
  await waitFor(() => expect(run).toHaveBeenCalledWith("p1", "t1", "/sample", false, {
    selection:"none", expected_assignee:"writer", expected_attempt:"p1#writer#t1#new",
  }));
});

it("uses the exact enabled asset version and retains project selections after a budget refusal", async () => {
  const value = snapshot();
  value.assistant_managed = false;
  value.project.tasks[0].status = "queued";
  value.project.tasks[0].runs = [];
  vi.mocked(api.getProjectDetail).mockResolvedValue(value);
  vi.spyOn(api, "getTasks").mockResolvedValue({tasks:[],counts:{},pending:[],running:[],max_judgment_ids:2});
  const asset = {asset_id:"asset:work:test",title:"活动文案判断",domain:"",summary:"",language:"zh",keywords:[],state:"enabled",source:"work-authoring"};
  vi.spyOn(api, "libraryAssets").mockResolvedValue({ok:true,assets:[{...asset,version:"1.0.0"},{...asset,version:"1.1.0"}]});
  const read = vi.spyOn(api, "libraryNativeRead").mockResolvedValue({ok:true,catalog:[
    {judgment_id:"opening",focus:"先写什么？"}, {judgment_id:"scope",focus:"适用于谁？"},
  ]});
  const run = vi.spyOn(api, "runProjectTask")
    .mockRejectedValueOnce(new api.ProjectTaskRunError("internal budget message", "KDNA_TASK_CONTEXT_TOO_LARGE"))
    .mockResolvedValue({ok:true,run_once:true});
  render(<ProjectDetailView selection={{id:"p1",taskId:"t1"}} />);
  fireEvent.click(await screen.findByRole("button", {name:"选择判断后执行"}));
  const picker = within(screen.getByTestId("project-task-judgment-panel"));
  fireEvent.click(picker.getByRole("radio", {name:"使用判断"}));
  fireEvent.click(await picker.findByTestId("project-judgment-asset-asset:work:test@1.1.0"));
  const opening = await picker.findByRole<HTMLInputElement>("checkbox", {name:/先写什么/});
  const scope = picker.getByRole<HTMLInputElement>("checkbox", {name:/适用于谁/});
  fireEvent.click(opening);
  fireEvent.click(scope);
  expect(read).toHaveBeenCalledWith(expect.objectContaining({asset_id:asset.asset_id,version:"1.1.0",mode:"catalog"}));
  expect(run).not.toHaveBeenCalled();
  fireEvent.click(picker.getByRole("button", {name:"执行此任务"}));
  expect((await picker.findByRole("alert")).textContent).toContain("请减少选择");
  expect(picker.queryByText("internal budget message")).toBeNull();
  expect(opening.checked && scope.checked).toBe(true);
  expect(run).toHaveBeenLastCalledWith("p1","t1","/sample",false,{
    selection:{asset_id:asset.asset_id,asset_version:"1.1.0",judgment_ids:["opening","scope"]},
    expected_assignee:"writer",expected_attempt:"",
  });
  fireEvent.click(scope);
  fireEvent.click(picker.getByRole("button", {name:"执行此任务"}));
  await waitFor(() => expect(run).toHaveBeenCalledTimes(2));
  expect(run).toHaveBeenLastCalledWith("p1","t1","/sample",false,{
    selection:{asset_id:asset.asset_id,asset_version:"1.1.0",judgment_ids:["opening"]},
    expected_assignee:"writer",expected_attempt:"",
  });
  await waitFor(() => expect(screen.queryByTestId("project-task-judgment-panel")).toBeNull());
});

it("opens the judgment picker on the exact queued task from a coordinator card and uses only the version the user chooses",async()=>{
  const value=snapshot();value.assistant_managed=false;value.project.tasks[0].status="queued";value.project.tasks[0].runs=[];
  vi.mocked(api.getProjectDetail).mockResolvedValue(value);
  vi.spyOn(api,"getTasks").mockResolvedValue({tasks:[],counts:{},pending:[],running:[],max_judgment_ids:2});
  const asset={asset_id:"asset:work:test",title:"活动文案判断",domain:"",summary:"",language:"zh",keywords:[],state:"enabled",source:"work-authoring"};
  vi.spyOn(api,"libraryAssets").mockResolvedValue({ok:true,assets:[{...asset,version:"1.0.0"},{...asset,version:"1.1.0"}]});
  vi.spyOn(api,"libraryNativeRead").mockResolvedValue({ok:true,catalog:[{judgment_id:"judgment:return-time",focus:"何时归还？"}]});
  const run=vi.spyOn(api,"runProjectTask").mockResolvedValue({ok:true,run_once:true});
  render(<ProjectDetailView selection={{id:"p1",taskId:"t1",openKey:1,
    judgmentIntent:{assignee:"writer",attempt:"",reference:{title:asset.title,version_mode:"latest"}}}}/>);
  const picker=within(await screen.findByTestId("project-task-judgment-panel"));
  expect(screen.getByRole("heading",{name:"整理活动文字"})).toBeTruthy();
  expect(screen.queryByRole("button",{name:/^执行$/})).toBeNull();
  expect((picker.getByRole("button",{name:"执行此任务"}) as HTMLButtonElement).disabled).toBe(true);
  expect(await picker.findByText(/你指定了《活动文案判断》的最新版/)).toBeTruthy();
  fireEvent.click(picker.getByRole("radio",{name:"使用判断"}));
  expect(await picker.findByTestId("project-judgment-asset-asset:work:test@1.0.0")).toBeTruthy();
  fireEvent.click(await picker.findByTestId("project-judgment-asset-asset:work:test@1.1.0"));
  fireEvent.click(await picker.findByRole("checkbox",{name:/何时归还/}));expect(run).not.toHaveBeenCalled();
  fireEvent.click(picker.getByRole("button",{name:"执行此任务"}));
  await waitFor(()=>expect(run).toHaveBeenCalledWith("p1","t1","/sample",false,{
    expected_assignee:"writer",expected_attempt:"",selection:{asset_id:asset.asset_id,asset_version:"1.1.0",judgment_ids:["judgment:return-time"]},
  }));
});

it("keeps a stale coordinator card from opening a picker or starting the newly assigned task",async()=>{
  const value=snapshot();value.assistant_managed=false;value.project.tasks[0].status="queued";value.project.tasks[0].runs=[];
  vi.mocked(api.getProjectDetail).mockResolvedValue(value);
  const library=vi.spyOn(api,"libraryAssets"),run=vi.spyOn(api,"runProjectTask");
  render(<ProjectDetailView selection={{id:"p1",taskId:"t1",openKey:1,
    judgmentIntent:{assignee:"previous-member",attempt:""}}}/>);
  expect(await screen.findByRole("alert")).toBeTruthy();
  expect(screen.queryByTestId("project-task-judgment-panel")).toBeNull();
  expect(screen.queryByRole("button",{name:/^执行$/})).toBeNull();
  expect(library).not.toHaveBeenCalled();expect(run).not.toHaveBeenCalled();
});

it("closes an open judgment selection when the project refreshes to another assignee", async () => {
  const value = snapshot();
  value.assistant_managed = false;
  value.project.tasks[0].status = "queued";
  vi.mocked(api.getProjectDetail).mockResolvedValue(value);
  vi.spyOn(api, "getTasks").mockResolvedValue({tasks:[],counts:{},pending:[],running:[]});
  vi.spyOn(api, "libraryAssets").mockResolvedValue({ok:true,assets:[]});
  const run = vi.spyOn(api, "runProjectTask").mockResolvedValue({ok:true});
  render(<ProjectDetailView selection={{id:"p1",taskId:"t1"}} />);
  fireEvent.click(await screen.findByRole("button", {name:"选择判断后执行"}));
  fireEvent.click(screen.getByRole("radio", {name:"不使用判断"}));
  const next = structuredClone(value);
  next.members.push({...value.members[0],id:"reviewer",name:"复查员"});
  next.project.tasks[0].assignee = "reviewer";
  vi.mocked(api.getProjectDetail).mockResolvedValue(next);
  act(() => window.dispatchEvent(new Event(api.PROJECTS_CHANGED)));
  await screen.findByText("待开始 · 复查员");
  expect(screen.queryByTestId("project-task-judgment-panel")).toBeNull();
  expect(run).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", {name:"选择判断后执行"}));
  expect((screen.getByRole("button", {name:"执行此任务"}) as HTMLButtonElement).disabled).toBe(true);
});

it("shows judgment evidence per recorded run and leaves legacy runs unclassified", async () => {
  const value = snapshot();
  const runs = value.project.tasks[0].runs!;
  const selected = {asset_id:"asset:work:test",asset_version:"1.1.0",judgment_ids:["opening"]};
  runs[1].judgment = {
    mode:"selected", explicit:true, selection:selected,
    asset:{asset_id:selected.asset_id,version:selected.asset_version,title:"活动文案判断",state:"enabled",asset_sha256:"c".repeat(64)},
    hashes:{content_sha256:"d".repeat(64),prepared_block_sha256:"e".repeat(64),bytes:1234},
    attempts:[{n:2,at:"",session_id:runs[1].session_id,read:{receipt_id:"read-receipt-current"}}],
  };
  runs.push({session_id:"p1#writer#t1#none",status:"reported",judgment:{mode:"none",explicit:true}});
  vi.mocked(api.getProjectDetail).mockResolvedValue(value);
  render(<ProjectDetailView selection={{id:"p1",taskId:"t1"}} />);
  fireEvent.click(await screen.findByText("执行记录"));
  const bound = within(screen.getByTestId("project-attempt-judgment-selected"));
  expect(bound.getByText("已选择判断 · 活动文案判断 · 1.1.0")).toBeTruthy();
  expect(bound.getByText("opening")).toBeTruthy();
  expect(bound.getByText("read-receipt-current")).toBeTruthy();
  expect(bound.getByText("e".repeat(64))).toBeTruthy();
  expect(screen.getByTestId("project-attempt-judgment-none").textContent).toBe("本次不使用判断");
  expect(screen.queryByText(/旧任务：无任务级判断绑定/)).toBeNull();
});

const interrupted=()=>{
 const value=snapshot();value.assistant_managed=false;
 value.project.tasks[0].status="interrupted";
 value.project.tasks[0].runs![1].status="interrupted";
 return value;
};

it("explains when a revision only referenced the original after executing the task",async()=>{
 const value=interrupted();value.project.tasks[0].status="queued";
 vi.mocked(api.getProjectDetail).mockResolvedValue(value);
 vi.spyOn(api,"runProjectTask").mockRejectedValue(new api.ProjectTaskRunError(
   "project_delivery_registration_failed","delivery_revision_output_required"));
 render(<ProjectDetailView selection={{id:"p1",taskId:"t1"}}/>);
 fireEvent.click(await screen.findByRole("button",{name:"执行"}));
 expect((await screen.findByRole("alert")).textContent).toBe("这次只引用了原稿。保存修改后的文件后，再作为成果交付。");
});

it("explains an original-only revision in English after reopening the interrupted task",async()=>{
 const value=interrupted();value.project.tasks[0].runs![1].reason="delivery_revision_output_required";
 vi.mocked(api.getProjectDetail).mockResolvedValue(value);
 await i18n.changeLanguage("en");
 try {
  render(<ProjectDetailView selection={{id:"p1",taskId:"t1"}}/>);
  expect((await screen.findByRole("alert")).textContent).toBe("This revision only referenced the original. Save the revised file, then deliver it.");
  expect(screen.queryByText("delivery_revision_output_required")).toBeNull();
 } finally {
  cleanup();
  await i18n.changeLanguage("zh");
 }
});

const retryScene=async()=>{
 vi.mocked(api.getProjectDetail).mockResolvedValue(interrupted());
 vi.spyOn(HTMLElement.prototype,"getClientRects").mockReturnValue([{}] as unknown as DOMRectList);
 const native=vi.spyOn(window,"confirm").mockReturnValue(false);
 const retry=vi.spyOn(api,"retryProjectTask").mockResolvedValue({ok:true,run_once:false});
 const run=vi.spyOn(api,"runProjectTask").mockResolvedValue({ok:true,run_once:true});
 const view=render(<ProjectDetailView selection={{id:"p1",taskId:"t1"}}/>);
 const trigger=await screen.findByRole("button",{name:"已检查并重试"});
 fireEvent.click(trigger);
 const dialog=await screen.findByRole("alertdialog");
 return {...view,trigger,dialog,native,retry,run};
};

it("retry confirmation stays in the app, cancels by keyboard, and preserves the original attempt",async()=>{
 const {trigger,dialog,native,retry,run}=await retryScene();
 expect(native).not.toHaveBeenCalled();
 expect(dialog.textContent).toContain("任务「整理活动文字」已中断，可能已有外部副作用尚未登记");
 const cancel=within(dialog).getByRole("button",{name:"取消"});
 const confirm=within(dialog).getByRole("button",{name:"已检查并重试"});
 expect(document.activeElement).toBe(cancel);
 fireEvent.keyDown(cancel,{key:"Tab",shiftKey:true});expect(document.activeElement).toBe(confirm);
 fireEvent.keyDown(confirm,{key:"Tab"});expect(document.activeElement).toBe(cancel);
 fireEvent.keyDown(cancel,{key:"Escape"});
 await waitFor(()=>expect(screen.queryByRole("alertdialog")).toBeNull());
 expect(document.activeElement).toBe(trigger);
 expect(retry).not.toHaveBeenCalled();expect(run).not.toHaveBeenCalled();
 expect(screen.getByRole("heading",{name:"整理活动文字"})).toBeTruthy();
 expect(screen.getByText("已生成可继续编辑的内容。")).toBeTruthy();
 fireEvent.click(trigger);fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button",{name:"取消"}));
 expect(screen.queryByRole("alertdialog")).toBeNull();expect(retry).not.toHaveBeenCalled();
});

it("retry confirmation sends one acknowledgement, retains failure, and never automatically runs the queued task",async()=>{
 const {dialog,retry,run}=await retryScene();
 let reject!:(error:Error)=>void;
 retry.mockReturnValueOnce(new Promise((_,fail)=>{reject=fail;}));
 const confirm=within(dialog).getByRole("button",{name:"已检查并重试"});
 act(()=>{fireEvent.click(confirm);fireEvent.click(confirm);});
 expect(retry).toHaveBeenCalledTimes(1);expect(retry).toHaveBeenCalledWith("p1","t1",true,{attemptSessionId:"p1#writer#t1#new",assignee:"writer"});
 expect((confirm as HTMLButtonElement).disabled).toBe(true);
 expect(run).not.toHaveBeenCalled();
 await act(async()=>reject(new Error("已有结果尚未核实")));
 expect(within(screen.getByRole("alertdialog")).getByRole("alert").textContent).toContain("已有结果尚未核实");
 expect(screen.getByText("已生成可继续编辑的内容。")).toBeTruthy();
 await waitFor(()=>expect((confirm as HTMLButtonElement).disabled).toBe(false));
 const queued=interrupted();queued.project.tasks[0].status="queued";
 vi.mocked(api.getProjectDetail).mockResolvedValue(queued);
 fireEvent.click(confirm);
 await screen.findByRole("button",{name:"执行"});
 expect(screen.queryByRole("alertdialog")).toBeNull();
 expect(retry).toHaveBeenCalledTimes(2);expect(run).not.toHaveBeenCalled();
});

it.each(["resolve","reject"])("retry confirmation ignores a late %s after switching projects",async outcome=>{
 const {dialog,retry,rerender,run}=await retryScene();
 let resolve!:(value:api.RetryProjectTaskResult)=>void,reject!:(error:Error)=>void;
 retry.mockReturnValueOnce(new Promise((done,fail)=>{resolve=done;reject=fail;}));
 fireEvent.click(within(dialog).getByRole("button",{name:"已检查并重试"}));
 const next=interrupted();next.project.id="p2";next.project.title="另一个项目";next.project.tasks[0].title="另一个项目的任务";
 vi.mocked(api.getProjectDetail).mockResolvedValue(next);
 rerender(<ProjectDetailView selection={{id:"p2",taskId:"t1"}}/>);
 await screen.findByRole("heading",{name:"另一个项目的任务"});
 const reads=vi.mocked(api.getProjectDetail).mock.calls.length;
 await act(async()=>{if(outcome==="resolve")resolve({ok:true,run_once:false});else reject(new Error("旧项目请求失败"));});
 expect(screen.queryByRole("alertdialog")).toBeNull();expect(screen.queryByText(/旧项目请求失败/)).toBeNull();
 expect(api.getProjectDetail).toHaveBeenCalledTimes(reads);expect(run).not.toHaveBeenCalled();
 expect(retry).toHaveBeenCalledTimes(1);expect(retry).toHaveBeenCalledWith("p1","t1",true,{attemptSessionId:"p1#writer#t1#new",assignee:"writer"});
});

it.each(["assignee","attempt"])("a server-side changed %s rejects the observed retry without automatic execution",async change=>{
 const {dialog,retry,run}=await retryScene();
 const next=interrupted();
 if(change==="assignee")next.project.tasks[0].assignee="editor2";
 else next.project.tasks[0].runs!.push({session_id:"p1#writer#t1#newer",status:"interrupted"});
 vi.mocked(api.getProjectDetail).mockResolvedValue(next);
 retry.mockRejectedValueOnce(new Error("任务的执行记录或接手人已变化，请刷新后检查并重新确认"));
 fireEvent.click(within(dialog).getByRole("button",{name:"已检查并重试"}));
 await waitFor(()=>expect(screen.queryByRole("alertdialog")).toBeNull());
 expect(screen.getByRole("alert").textContent).toContain("任务的执行记录或接手人已变化，请刷新后检查并重新确认");
 expect(retry).toHaveBeenCalledWith("p1","t1",true,{attemptSessionId:"p1#writer#t1#new",assignee:"writer"});
 expect(run).not.toHaveBeenCalled();
 const trigger=screen.getByRole("button",{name:"已检查并重试"});
 fireEvent.click(trigger);
 expect(screen.getByRole("alertdialog")).toBeTruthy();expect(retry).toHaveBeenCalledTimes(1);
});

it.each([undefined,""])("does not send a retry for a task without a known assignee: %s",async assignee=>{
 const value=interrupted();value.project.tasks[0].assignee=assignee;
 vi.mocked(api.getProjectDetail).mockResolvedValue(value);
 const retry=vi.spyOn(api,"retryProjectTask");
 render(<ProjectDetailView selection={{id:"p1",taskId:"t1"}}/>);
 const trigger=await screen.findByRole("button",{name:"已检查并重试"});
 expect((trigger as HTMLButtonElement).disabled).toBe(true);fireEvent.click(trigger);
 expect(retry).not.toHaveBeenCalled();expect(screen.queryByRole("alertdialog")).toBeNull();
});

it.each(["assignee","attempt","account"])("retry confirmation is invalidated by a changed %s before approval",async change=>{
 const {retry,run}=await retryScene();
 const next=interrupted();
 if(change==="assignee")next.project.tasks[0].assignee="editor2";
 if(change==="attempt")next.project.tasks[0].runs!.push({session_id:"p1#writer#t1#newer",status:"interrupted"});
 vi.mocked(api.getProjectDetail).mockResolvedValue(next);
 await act(async()=>{window.dispatchEvent(new Event(change==="account"?api.WALL_CHANGED:api.PROJECTS_CHANGED));});
 await waitFor(()=>expect(screen.queryByRole("alertdialog")).toBeNull());
 expect(retry).not.toHaveBeenCalled();expect(run).not.toHaveBeenCalled();
 fireEvent.click(screen.getByRole("button",{name:"已检查并重试"}));
 expect(screen.getByRole("alertdialog")).toBeTruthy();expect(retry).not.toHaveBeenCalled();
});

it.each([['assessment_recorded','独立评估已记录'],['needs_work','复核发现问题'],['unverified','验证不足']])('renders %s as a review result, not acceptance or rejection',async(verdict,label)=>{
 const value=snapshot();value.project.tasks[0].review={verdict,reviewer_name:'独立检查者',reason:'真实复核说明',accepted:false};vi.mocked(api.getProjectDetail).mockResolvedValue(value);
 render(<ProjectDetailView selection={{id:'p1',taskId:'t1'}}/>);const status=await screen.findByTestId('project-review-status');
 expect(status.textContent).toContain(label);expect(status.textContent).toContain('待验收');
});
it('marks an older review as stale after the deliverable changes',async()=>{
 const value=snapshot();value.project.tasks[0].review={verdict:'assessment_recorded',reviewer_name:'检查者',stale:true,reason:'上一版本说明'};vi.mocked(api.getProjectDetail).mockResolvedValue(value);
 render(<ProjectDetailView selection={{id:'p1',taskId:'t1'}}/>);const status=await screen.findByTestId('project-review-status');
 expect(status.textContent).toContain('当前版本已变化');expect(status.textContent).not.toContain('独立评估已记录');
});

it("shows the real report first and binds linked/old registered files to exact attempts",async()=>{
 render(<ProjectDetailView selection={{id:"p1",taskId:"t1"}}/>);
 await screen.findByText("已生成可继续编辑的内容。");
 expect(screen.getByText("完整任务说明不能挤掉报告").closest("details")?.open).toBe(false);
 expect(screen.queryByText("在跑")).toBeNull();
 expect(screen.queryByRole("button",{name:"执行"})).toBeNull();
 fireEvent.click(screen.getByTestId("artifact-chip"));
 await screen.findByText("实际内容");
 expect(api.readArtifact).toHaveBeenLastCalledWith("p1#writer#t1#new","content/活动.txt");
 expect(screen.getByTestId("file-view").getAttribute("data-private")).toBe("true");
 fireEvent.click(screen.getByRole("button",{name:"返回执行报告"}));
 fireEvent.click(screen.getByRole("button",{name:/report-old.md 整理活动文字/}));
 await screen.findByText("实际内容");
 expect(api.readArtifact).toHaveBeenLastCalledWith("p1#writer#t1#old","report-old.md");
});

it("report links without a durable run never fall back to the current chat",async()=>{
 const value=snapshot();value.project.tasks[0].report!.evidence={session_id:"foreign"};
 vi.mocked(api.getProjectDetail).mockResolvedValue(value);
 render(<ProjectDetailView selection={{id:"p1",taskId:"t1"}}/>);
 await screen.findByTestId("artifact-chip");
 fireEvent.click(screen.getByTestId("artifact-chip"));
 expect(api.readArtifact).not.toHaveBeenCalled();
 expect((await screen.findByRole("alert")).textContent).toContain("未记录可读取的执行来源");
});

it("identity changes drop an already pending file response",async()=>{
 let finish!:(value:api.ArtifactContent)=>void;
 vi.mocked(api.readArtifact).mockReturnValue(new Promise(resolve=>{finish=resolve;}));
 render(<ProjectDetailView selection={{id:"p1",taskId:"t1"}}/>);
 await screen.findByTestId("artifact-chip");
 fireEvent.click(screen.getByTestId("artifact-chip"));
 vi.mocked(api.getProjectDetail).mockRejectedValue(new Error("denied"));
 window.dispatchEvent(new Event(api.ASSISTANT_CONTEXT_CHANGED));
 await screen.findByRole("alert");
 finish({ok:true,path:"private.txt",kind:"text",content:"old identity bytes"});
 await waitFor(()=>expect(screen.queryByTestId("file-view")).toBeNull());
 expect(screen.queryByText("old identity bytes")).toBeNull();
});

it("switching project drops old detail and file requests",async()=>{
 let finish!:(value:api.ProjectDetail)=>void;
 vi.mocked(api.getProjectDetail).mockReturnValueOnce(new Promise(resolve=>{finish=resolve;}));
 const view=render(<ProjectDetailView selection={{id:"p1"}}/>);
 const next=snapshot();next.project={...next.project,id:"p2",title:"另一个项目",tasks:[]};
 vi.mocked(api.getProjectDetail).mockResolvedValue(next);
 view.rerender(<ProjectDetailView selection={{id:"p2"}}/>);
 await screen.findByRole("heading",{name:"另一个项目"});finish(snapshot());
 await waitFor(()=>expect(screen.queryByRole("heading",{name:"活动说明"})).toBeNull());
});

it("ordinary task run errors survive refresh; private tasks expose no run",async()=>{
 const value=snapshot();value.assistant_managed=false;value.project.tasks[0].status="queued";
 vi.mocked(api.getProjectDetail).mockResolvedValue(value);
 vi.spyOn(api,"runProjectTask").mockRejectedValue(new Error("workspace unavailable"));
 render(<ProjectDetailView selection={{id:"p1",taskId:"t1"}}/>);
 fireEvent.click(await screen.findByRole("button",{name:"执行"}));
 await waitFor(()=>expect(api.runProjectTask).toHaveBeenCalledWith("p1","t1","/sample"));
 await waitFor(()=>expect(screen.getByRole("alert").textContent).toContain("workspace unavailable"));
});

it("a message-less run failure shows the product sentence, never the bare word Error",async()=>{
 const value=snapshot();value.assistant_managed=false;value.project.tasks[0].status="queued";
 vi.mocked(api.getProjectDetail).mockResolvedValue(value);
 vi.spyOn(api,"runProjectTask").mockRejectedValue(new Error());
 render(<ProjectDetailView selection={{id:"p1",taskId:"t1"}}/>);
 fireEvent.click(await screen.findByRole("button",{name:"执行"}));
 await waitFor(()=>expect(api.runProjectTask).toHaveBeenCalledWith("p1","t1","/sample"));
 const alert=await screen.findByRole("alert");
 await waitFor(()=>expect(alert.textContent).toContain("执行失败"));
 expect(alert.textContent).not.toBe("Error");
});

it("an active assignment is assigned, never declared to be running",async()=>{
 render(<ProjectDetailView selection={{id:"p1"}}/>);
 fireEvent.click(await screen.findByRole("button",{name:"团队分工"}));
 expect(screen.getByText("在岗")).toBeTruthy();expect(screen.queryByText("在跑")).toBeNull();
 expect(screen.queryByText("很长的原需求")).toBeNull();
});

 it("retains readable interrupted-attempt files even when report registration failed",async()=>{
 const value=snapshot();value.project.tasks[0].status="interrupted";value.project.tasks[0].report=undefined;value.project.tasks[0].runs=[{session_id:"p1#writer#t1#interrupted",artifact:"retained.md",status:"interrupted",reason:"report failed"}];value.project.artifacts=[];
 vi.mocked(api.getProjectDetail).mockResolvedValue(value);
 render(<ProjectDetailView selection={{id:"p1",taskId:"t1"}}/>);
 fireEvent.click(await screen.findByText("执行记录"));
 fireEvent.click(screen.getByRole("button",{name:/retained.md/}));
 await screen.findByText("实际内容");expect(api.readArtifact).toHaveBeenLastCalledWith("p1#writer#t1#interrupted","retained.md");
 });


it("does not guess a registered file's attempt when multiple runs share its path",async()=>{
 const value=snapshot();value.project.tasks[0].runs![0].artifact="report.md";value.project.artifacts=[value.project.artifacts[0]];
 vi.mocked(api.getProjectDetail).mockResolvedValue(value);
 render(<ProjectDetailView selection={{id:"p1",taskId:"t1"}}/>);
 await screen.findByText("已生成可继续编辑的内容。");
 const registered=within(screen.getByRole("region",{name:"已登记文件"})).getByRole("button",{name:/^report.md /});
 expect((registered as HTMLButtonElement).disabled).toBe(true);
 fireEvent.click(registered);expect(api.readArtifact).not.toHaveBeenCalled();
 // An explicit attempt remains available; ambiguity does not remove old records.
 fireEvent.click(screen.getByText("执行记录"));
 fireEvent.click(screen.getAllByRole("button",{name:/report.md · 执行时保留的文件/})[1]);
 await screen.findByText("实际内容");expect(api.readArtifact).toHaveBeenLastCalledWith("p1#writer#t1#new","report.md");
});

// G5 display layer: "who handed it to whom", the entry, and the fail-closed gate.
// The server projects the latest hand-over from the existing DISPATCH events and answers
// `can_handoff` with the same judgement the backend refuses on (running ⇒ false).
const handedOver=()=>{
 const value=snapshot();value.assistant_managed=false;
 value.project.tasks[0].status="queued";value.project.tasks[0].can_handoff=true;
 value.project.tasks[0].handoff={from:"writer",to:"editor2",reason:"原负责人已离场",at:1758800000};
 value.members.push({...value.members[0],id:"editor2",name:"编辑二"});
 return value;
};

it("shows who handed the task over, with the reason and the time",async()=>{
 vi.mocked(api.getProjectDetail).mockResolvedValue(handedOver());
 render(<ProjectDetailView selection={{id:"p1"}}/>);
 const line=await screen.findByTestId("handoff-line-t1");
 expect(line.textContent).toContain("编辑 转给 编辑二");
 expect(line.textContent).toContain("原负责人已离场");
 expect(line.textContent).toContain("2025");
});

it("lets the user hand a non-running task on again",async()=>{
 vi.mocked(api.getProjectDetail).mockResolvedValue(handedOver());
 render(<ProjectDetailView selection={{id:"p1",taskId:"t1"}}/>);
 fireEvent.click(await screen.findByTestId("handoff-open"));
 fireEvent.change(screen.getByLabelText("交给"),{target:{value:"editor2"}});
 fireEvent.change(screen.getByLabelText("原因（可不填）"),{target:{value:"甲去休假"}});
 const confirm=vi.spyOn(api,"handoffProjectTask").mockResolvedValue({ok:true});
 fireEvent.click(screen.getByTestId("handoff-confirm"));
 await waitFor(()=>expect(confirm).toHaveBeenCalledWith("p1","t1","editor2","甲去休假"));
});

it("offers no hand-over entry on a running task",async()=>{
 const value=snapshot();value.assistant_managed=false;
 value.project.tasks[0].status="running";value.project.tasks[0].can_handoff=false;
 vi.mocked(api.getProjectDetail).mockResolvedValue(value);
 render(<ProjectDetailView selection={{id:"p1",taskId:"t1"}}/>);
 await screen.findByRole("heading",{name:"整理活动文字"});
 expect(screen.queryByTestId("handoff-open")).toBeNull();
});

it("offers no hand-over entry when the server did not permit one",async()=>{
 const value=snapshot();value.assistant_managed=false;
 value.project.tasks[0].status="queued";value.project.tasks[0].can_handoff=false;
 vi.mocked(api.getProjectDetail).mockResolvedValue(value);
 render(<ProjectDetailView selection={{id:"p1",taskId:"t1"}}/>);
 await screen.findByRole("heading",{name:"整理活动文字"});
 expect(screen.queryByTestId("handoff-open")).toBeNull();
});

it("shows no hand-over line for a task nobody handed over",async()=>{
 render(<ProjectDetailView selection={{id:"p1"}}/>);
 await screen.findByText("整理活动文字");
 expect(screen.queryByTestId("handoff-line-t1")).toBeNull();
});

// Owner 定位清单第 1 条着力点："判据与验收的可见性——唯一别家没有的字段；若在界面上是
// '要展开才找得到'的折叠，就等于没做。" 这条断言就是那句话的可核形式：合格线与复查结论
// **不许落在任何 <details> 里**（本笔之前它是 `project-detail-fold` 里的最后一个折叠块 ⇒ 本测必红）。
it("合格线与复查结论直接可见：不在任何折叠里（Owner：折叠＝等于没做）",async()=>{
 render(<ProjectDetailView selection={{id:'p1',taskId:'t1'}}/>);
 const block=await screen.findByTestId('project-criteria');
 expect(block.closest('details')).toBeNull();
 expect(block.textContent).toContain("验收判据与复查记录");
 expect(block.textContent).toContain("原字符串必须保持");
});

// 批次 1（定稿 §11.1 / 规格 §1.13）：**标题行＝项目名＋状态 chip＋`需要你 N`（有事才出）**。
// 四态由既有读数推导（`projectBoard.ts: projectStateOf`），**未加后台字段**。
it("标题行状态 chip：已报告而未验收 ⇒「待验收」",async()=>{
 render(<ProjectDetailView selection={{id:'p1',taskId:'t1'}}/>);
 expect((await screen.findByTestId('project-state-chip')).textContent).toBe("待验收");
});

it("keeps the same project state and response count in the body slot used by a narrow viewer",async()=>{
 const value=snapshot();value.needs_you=[{kind:"task",id:"t1",text:"请核对日期"},{kind:"task",id:"t2",text:"请确认场地"}];
 vi.mocked(api.getProjectDetail).mockResolvedValue(value);
 render(<ProjectDetailView selection={{id:"p1"}} onBack={()=>{}}/>);
 const inline=await screen.findByTestId("project-status-inline");
 expect(inline.closest(".page-scroll")).toBeTruthy();
 expect(inline.closest(".page-drag-strip")).toBeNull();
 expect(inline.textContent).toContain("待验收");
 expect(inline.textContent).toContain("需要你 2 件");
 expect(screen.getByTestId("project-state-chip").textContent).toBe("待验收");
 expect(screen.getByTestId("project-needs-you").textContent).toBe("需要你 2 件");
 expect(screen.getByRole("heading",{name:"活动说明"}).className).toBe("page-title");
 expect(screen.getByTestId("project-detail").closest(".page-shell")?.classList.contains("project-home-shell")).toBe(true);
});

it("does not carry project status into a file preview's body or header",async()=>{
 render(<ProjectDetailView selection={{id:"p1",taskId:"t1"}}/>);
 await screen.findByTestId("project-status-inline");
 fireEvent.click(screen.getByTestId("artifact-chip"));
 await screen.findByTestId("file-view");
 expect(screen.queryByTestId("project-status-inline")).toBeNull();
 expect(screen.queryByTestId("project-state-chip")).toBeNull();
});
it("标题行状态 chip：一件都没跑过 ⇒「已建好·未运行」",async()=>{
 const value=snapshot();for(const t of value.project.tasks){t.runs=[];t.status="queued";}
 vi.mocked(api.getProjectDetail).mockResolvedValue(value);
 render(<ProjectDetailView selection={{id:'p1',taskId:'t1'}}/>);
 expect((await screen.findByTestId('project-state-chip')).textContent).toBe("已建好·未运行");
});
it("标题行状态 chip：归档 ⇒ 复用既有「已归档」（不另立同义词）",async()=>{
 const value=snapshot();(value.project as any).status="archived";
 vi.mocked(api.getProjectDetail).mockResolvedValue(value);
 render(<ProjectDetailView selection={{id:'p1',taskId:'t1'}}/>);
 expect((await screen.findByTestId('project-state-chip')).textContent).toBe("已归档");
});
it("`需要你 N` 有事才出（空的时候不出现）",async()=>{
 render(<ProjectDetailView selection={{id:'p1',taskId:'t1'}}/>);
 await screen.findByTestId('project-state-chip');
 expect(screen.queryByTestId('project-needs-you')).toBeNull();
 cleanup();
 const value=snapshot();(value as any).needs_you=[{kind:'approval',id:'n1',text:'请批准'}];
 vi.mocked(api.getProjectDetail).mockResolvedValue(value);
 render(<ProjectDetailView selection={{id:'p1',taskId:'t1'}}/>);
 expect((await screen.findByTestId('project-needs-you')).textContent).toContain("需要你 1 件");
});
it("keeps a paused member's real state and all five project-home sections",async()=>{
 const value=snapshot();value.members[0].status="paused";value.members[0].conversation_writable=false;vi.mocked(api.getProjectDetail).mockResolvedValue(value);
 const member=vi.fn();render(<ProjectDetailView selection={{id:"p1"}} onMember={member}/>);
 fireEvent.click(await screen.findByRole("button",{name:"团队分工"}));
 expect(screen.getByText("已暂停")).toBeTruthy();expect(screen.queryByText("在岗")).toBeNull();
 fireEvent.click(screen.getByRole("button",{name:/编辑 内容编辑/}));expect(member).toHaveBeenCalledWith("writer");
 expect(screen.getByRole("navigation",{name:"项目主页"}).querySelectorAll("button")).toHaveLength(5);
});
it("preserves the selected project section and reading position across a rail remount",async()=>{
 const reading={current:{} as import("./ProjectDetailView").ProjectReadingState};
 const first=render(<ProjectDetailView selection={{id:"p1"}} readingState={reading}/>);
 fireEvent.click(await screen.findByRole("button",{name:"成果资料"}));
 const scroll=document.querySelector(".page-scroll") as HTMLElement;scroll.scrollTop=120;fireEvent.scroll(scroll);
 first.unmount();render(<ProjectDetailView selection={{id:"p1"}} readingState={reading}/>);
 await screen.findByTestId("project-home-artifacts");
 expect((document.querySelector(".page-scroll") as HTMLElement).scrollTop).toBe(120);
 expect(screen.queryByTestId("project-home-overview")).toBeNull();
});
it("navigates retained records to their original employee in the middle, including ended members",async()=>{
 const value=snapshot();const original={...value.members[0],status:"ended",conversation_writable:false};
 value.archived_members=[original];value.members=[{...original,id:"new",name:"新成员",status:"active",conversation_writable:true}];value.project.tasks[0].assignee="new";
 vi.mocked(api.getProjectDetail).mockResolvedValue(value);const messages=vi.spyOn(api,"getSessionMessages").mockResolvedValue([]),inbox=vi.spyOn(api,"getInbox").mockResolvedValue([]);
 const open=vi.fn();render(<ProjectDetailView selection={{id:"p1",taskId:"t1",recordSessionId:"p1#writer#t1#old"}} onOpenRecord={open}/>);
 await screen.findByTestId("project-criteria");fireEvent.click(screen.getByText("执行记录"));
 fireEvent.click(screen.getAllByRole("button",{name:"查看工作记录"})[0]);
 expect(open).toHaveBeenCalledWith({projectId:"p1",memberId:"writer",taskId:"t1",sessionId:"p1#writer#t1#old"});
 expect(screen.queryByTestId("project-work-record")).toBeNull();expect(messages).not.toHaveBeenCalled();expect(inbox).not.toHaveBeenCalled();
 expect(screen.queryByRole("textbox")).toBeNull();expect(screen.getByTestId("project-criteria")).toBeTruthy();
});
it("registered artifact revisions carry record identity and source without changing the recipient",async()=>{
 const compose=vi.fn();render(<ProjectDetailView selection={{id:"p1"}} onComposeArtifact={compose}/>);
 fireEvent.click(await screen.findByRole("button",{name:"成果资料"}));
 fireEvent.click(screen.getByRole("button",{name:/^report.md /}));await screen.findByText("实际内容");
 fireEvent.click(screen.getByRole("button",{name:"向当前员工提出修改"}));
 expect(compose).toHaveBeenCalledWith(expect.objectContaining({id:"a1",task_id:"t1",sha256:"a".repeat(64)}),"p1#writer#t1#new","整理活动文字");
});
it("opens both taskless snapshots by the archived producer's stable source from the existing project home",async()=>{
 const value=snapshot();value.assistant_managed=false;value.project.tasks=[];value.project.status="archived";
 value.archived_members=[{...value.members[0],archived:true,status:"ended",conversation_session_id:"p1#writer#conversation",conversation_writable:false}];value.members=[];
 value.project.artifacts=["a".repeat(32),"b".repeat(32)].map((turn,index)=>({id:`delivery-${index}`,task_id:"",produced_by:"writer",path:`/sample/.project-artifacts/p1/deliveries/${turn}/digest/说明.md`,kind:"text/markdown",sha256:String(index).repeat(64),source_session_id:"p1#writer#conversation",source_turn_id:turn,source_kind:"member_conversation",source_path:"/sample/说明.md"}));
 vi.mocked(api.getProjectDetail).mockResolvedValue(value);
 render(<ProjectDetailView selection={{id:"p1"}}/>);
 fireEvent.click(await screen.findByRole("button",{name:"成果资料"}));
 const records=screen.getAllByRole("button",{name:/^说明.md 登记文件/});expect(records).toHaveLength(2);
 fireEvent.click(records[0]);await screen.findByText("实际内容");
 expect(api.readArtifact).toHaveBeenLastCalledWith("p1#writer#conversation",value.project.artifacts[0].path);
 fireEvent.click(screen.getByRole("button",{name:"返回项目"}));
 fireEvent.click(screen.getAllByRole("button",{name:/^说明.md 登记文件/})[1]);await screen.findByText("实际内容");
 expect(api.readArtifact).toHaveBeenLastCalledWith("p1#writer#conversation",value.project.artifacts[1].path);
});
it("keeps an incomplete new-source record visible but disabled even when the old report lookup would open it",async()=>{
 const value=snapshot();value.assistant_managed=false;value.project.artifacts=[{...value.project.artifacts[0],source_session_id:"p1#writer#t1#new"}];
 vi.mocked(api.getProjectDetail).mockResolvedValue(value);
 render(<ProjectDetailView selection={{id:"p1"}}/>);
 fireEvent.click(await screen.findByRole("button",{name:"成果资料"}));
 const record=screen.getByRole("button",{name:/^report.md /});expect(record.textContent).toContain("未记录可读取的执行来源");
 expect((record as HTMLButtonElement).disabled).toBe(true);fireEvent.click(record);expect(api.readArtifact).not.toHaveBeenCalled();
});
it("restores a legacy record location as task facts and keeps an explicit return to the project",async()=>{
 const messages=vi.spyOn(api,"getSessionMessages").mockResolvedValue([]);const open=vi.fn();
 const reading={current:{intent:4,taskId:"t1",recordSession:"p1#writer#t1#old"} as import("./ProjectDetailView").ProjectReadingState};
 const selection={id:"p1",taskId:"t1",recordSessionId:"p1#writer#t1#old",openKey:4};
 let view=render(<ProjectDetailView selection={selection} readingState={reading} onOpenRecord={open}/>);
 await screen.findByTestId("project-criteria");expect(screen.queryByTestId("project-work-record")).toBeNull();expect(messages).not.toHaveBeenCalled();expect(open).not.toHaveBeenCalled();
 fireEvent.click(screen.getByRole("button",{name:"返回项目"}));await screen.findByTestId("project-home-overview");
 view.unmount();view=render(<ProjectDetailView selection={selection} readingState={reading} onOpenRecord={open}/>);
 await screen.findByTestId("project-home-overview");expect(screen.queryByTestId("project-criteria")).toBeNull();expect(open).not.toHaveBeenCalled();
});
it("shows and retries project failure before restoring a saved file's exact source",async()=>{
 const reading={current:{section:"artifacts",file:{session:"p1#writer#t1#new",path:"report.md",recordId:"a1"}} as import("./ProjectDetailView").ProjectReadingState};
 vi.mocked(api.getProjectDetail).mockRejectedValueOnce(new Error("offline"));
 render(<ProjectDetailView selection={{id:"p1"}} readingState={reading}/>);
 await screen.findByRole("alert");expect(api.readArtifact).not.toHaveBeenCalled();expect(screen.queryByTestId("file-view")).toBeNull();
 fireEvent.click(screen.getByTestId("project-detail-refresh"));await screen.findByText("实际内容");
 expect(api.readArtifact).toHaveBeenCalledWith("p1#writer#t1#new","report.md");
});

it("does not redirect a malformed or unowned record to the current assignee",async()=>{
 const value=snapshot();value.project.tasks[0].runs=[{session_id:"wrong#writer#t1#1"},{session_id:"p1#missing#t1#2"},{session_id:"p1#writer#other#3"}];
 vi.mocked(api.getProjectDetail).mockResolvedValue(value);const open=vi.fn();
 render(<ProjectDetailView selection={{id:"p1",taskId:"t1"}} onOpenRecord={open}/>);
 fireEvent.click(await screen.findByText("执行记录"));
 const buttons=screen.getAllByRole("button",{name:"查看工作记录"});expect(buttons).toHaveLength(3);
 for(const button of buttons){expect((button as HTMLButtonElement).disabled).toBe(true);fireEvent.click(button);}
 expect(open).not.toHaveBeenCalled();
});
