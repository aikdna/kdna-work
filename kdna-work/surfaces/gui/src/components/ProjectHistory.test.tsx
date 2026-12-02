import {afterEach,beforeEach,expect,it,vi} from "vitest";
import {act,cleanup,fireEvent,render,screen,waitFor,within} from "@testing-library/react";
import * as api from "../api";
import {initI18n} from "../i18n";
import {EmployeeRosterView} from "./EmployeeRosterView";
import {ProjectDetailView} from "./ProjectDetailView";

initI18n();
vi.mock("./RightRail",()=>({ArtifactViewer:(props:any)=><div data-testid="history-file-content">{props.content?.content}</div>}));

const archivedRow:api.ProjectRow={id:"p111111111111",title:"去年那期课程",goal:"保留完整历史",status:"archived",scope:"project",workspace:"/archive",
  coordinator_agent_id:"writer",coordinator_may_add_members:false,created_at:1,updated_at:2,archived_at:3,
  members:[],archived_members:[],tasks:{reported:1},artifacts:1,needs_you:[]};
const overview=():api.ProjectOverview=>({ok:true,include_archived:true,team_key:"domain",
  projects:[{...archivedRow,id:"p222222222222",title:"当前课程",status:"active",archived_at:null},archivedRow],residents:[],team:[],needs_you_total:0});
const detail=():api.ProjectDetail=>({ok:true,assistant_managed:false,project:{id:archivedRow.id,title:archivedRow.title,goal:archivedRow.goal,
  status:"archived",workspace:"/archive",tasks:[{id:"t1",title:"旧讲稿",status:"reported",assignee:"writer",criteria:[],instructions:"原始要求",
    runs:[{session_id:`${archivedRow.id}#writer#t1#old`,status:"reported",artifact:"report.md"}],
    report:{detail:"原始报告内容",evidence:{session_id:`${archivedRow.id}#writer#t1#old`}}}],
  artifacts:[{id:"a1",task_id:"t1",path:"report.md",kind:"text/markdown",sha256:"a".repeat(64),produced_by:"writer"}]},
  members:[],archived_members:[],tasks:{reported:1},artifacts:1,needs_you:[]});

beforeEach(()=>{
  vi.spyOn(api,"getEmployees").mockResolvedValue([]);
  vi.spyOn(api,"getProjects").mockResolvedValue(overview());
  vi.spyOn(api,"getProjectDetail").mockResolvedValue(detail());
  vi.spyOn(api,"readArtifact").mockResolvedValue({ok:true,path:"report.md",kind:"text",content:"完整旧文件"});
  vi.spyOn(api,"getProjectBoundedWork").mockRejectedValue(new Error("history must not request an authority control"));
  vi.spyOn(api,"getAssistantProjectAuthorities").mockRejectedValue(new Error("history must not request an authority control"));
  vi.spyOn(api,"runProjectTask");vi.spyOn(api,"retryProjectTask");vi.spyOn(api,"handoffProjectTask");
  vi.spyOn(api,"pauseProject");vi.spyOn(api,"resumeProject");vi.spyOn(api,"openMemberConversation");
});
afterEach(()=>{cleanup();vi.restoreAllMocks();});

async function openHistory(){
  const team=await screen.findByTestId("project-teams-disclosure");
  expect((team as HTMLDetailsElement).open).toBe(false);
  fireEvent.click(within(team).getByTestId("project-teams-summary"));
  const history=screen.getByTestId("project-history-disclosure");
  expect((history as HTMLDetailsElement).open).toBe(false);
  fireEvent.click(within(history).getByTestId("project-history-summary"));
  return screen.findByTestId("project-history-open");
}

it("opens only an exact archived project, reads its report/file and returns to the expanded list and original focus",async()=>{
  render(<EmployeeRosterView onOpenInbox={vi.fn()}/>);
  const trigger=await openHistory();
  expect(screen.getAllByTestId("project-history-open")).toHaveLength(1);
  expect(trigger.textContent).toBe("去年那期课程");expect(trigger.getAttribute("data-project-id")).toBe(archivedRow.id);
  expect(screen.queryByText("当前课程")).toBeNull();expect(api.getProjects).toHaveBeenCalledWith(true);
  fireEvent.click(trigger);
  expect(await screen.findByTestId("project-detail")).toBeTruthy();
  expect(api.getProjectDetail).toHaveBeenCalledWith(archivedRow.id);
  fireEvent.click(await screen.findByRole("button",{name:/旧讲稿/}));
  expect(await screen.findByText("原始报告内容")).toBeTruthy();
  fireEvent.click(within(screen.getByRole("region",{name:"已登记文件"})).getByRole("button",{name:"report.md 旧讲稿"}));
  expect(await screen.findByText("完整旧文件")).toBeTruthy();
  expect(api.readArtifact).toHaveBeenCalledWith(`${archivedRow.id}#writer#t1#old`,"report.md");
  fireEvent.click(screen.getByRole("button",{name:"返回执行报告"}));
  fireEvent.click(screen.getByRole("button",{name:"返回项目"}));
  fireEvent.click(screen.getByRole("button",{name:"返回员工"}));
  const restored=await screen.findByTestId("project-history-open");
  expect((screen.getByTestId("project-teams-disclosure") as HTMLDetailsElement).open).toBe(true);
  expect((screen.getByTestId("project-history-disclosure") as HTMLDetailsElement).open).toBe(true);
  expect(document.activeElement).toBe(restored);
  expect(api.getProjects).toHaveBeenCalledTimes(1);
  for(const fn of [api.runProjectTask,api.retryProjectTask,api.handoffProjectTask,api.pauseProject,api.resumeProject,api.openMemberConversation])expect(fn).not.toHaveBeenCalled();
});

it("keeps a failed historical overview distinct from empty and retries its exact read",async()=>{
  vi.mocked(api.getProjects).mockRejectedValueOnce(new Error("offline"));
  render(<EmployeeRosterView onOpenInbox={vi.fn()}/>);
  fireEvent.click(await screen.findByTestId("project-teams-summary"));
  fireEvent.click(screen.getByTestId("project-history-summary"));
  const history=screen.getByTestId("project-history-disclosure");
  expect((await within(history).findByRole("status")).textContent).toContain("取不到项目");
  expect(within(history).queryByText("暂无历史项目")).toBeNull();
  vi.mocked(api.getProjects).mockResolvedValue({...overview(),projects:[]});
  fireEvent.click(within(history).getByRole("button",{name:"重试"}));
  expect(await within(history).findByText("暂无历史项目")).toBeTruthy();
  expect(within(history).queryByRole("status")).toBeNull();
});

it.each([api.WALL_CHANGED,api.ASSISTANT_CONTEXT_CHANGED])("invalidates the historical selection and ignores late detail without rereading it on %s",async event=>{
  let resolve!:(value:api.ProjectDetail)=>void;
  vi.mocked(api.getProjectDetail).mockReturnValue(new Promise(done=>{resolve=done;}));
  render(<EmployeeRosterView onOpenInbox={vi.fn()}/>);
  fireEvent.click(await openHistory());
  await waitFor(()=>expect(api.getProjectDetail).toHaveBeenCalledTimes(1));
  await act(async()=>{window.dispatchEvent(new Event(event));window.dispatchEvent(new Event(api.PROJECTS_CHANGED));});
  expect(await screen.findByTestId("employee-roster")).toBeTruthy();
  await act(async()=>resolve(detail()));
  expect(screen.queryByTestId("project-detail")).toBeNull();
  expect(api.getProjectDetail).toHaveBeenCalledTimes(1);
  expect((screen.getByTestId("project-teams-disclosure") as HTMLDetailsElement).open).toBe(false);
  expect((screen.getByTestId("project-history-disclosure") as HTMLDetailsElement).open).toBe(false);
});

it.each([false,true])("keeps explicit history read-only when detail is now active (managed=%s), including settings and task actions",async managed=>{
  const value=detail();value.assistant_managed=managed;value.project.status="active";
  value.project.tasks.push({id:"queued",title:"排队旧任务",status:"queued",assignee:"writer",can_handoff:true,criteria:[],instructions:"旧任务"});
  vi.mocked(api.getProjectDetail).mockResolvedValue(value);
  const member=vi.fn(),record=vi.fn(),compose=vi.fn(),modify=vi.fn();
  render(<ProjectDetailView selection={{id:archivedRow.id}} readOnly onMember={member} onOpenRecord={record} onComposeFeedback={compose} onComposeArtifact={modify}/>);
  fireEvent.click(await screen.findByRole("button",{name:"设置"}));
  expect(screen.queryByTestId("project-bounded-work")).toBeNull();expect(screen.queryByTestId("project-authority")).toBeNull();
  expect(api.getProjectBoundedWork).not.toHaveBeenCalled();expect(api.getAssistantProjectAuthorities).not.toHaveBeenCalled();
  expect(screen.queryByRole("button",{name:"暂停项目"})).toBeNull();expect(screen.queryByRole("button",{name:"作品意见"})).toBeNull();
  fireEvent.click(screen.getByRole("button",{name:"计划进展"}));
  fireEvent.click(screen.getByRole("button",{name:/排队旧任务/}));
  expect(screen.queryByTestId("handoff-open")).toBeNull();expect(screen.queryByRole("button",{name:"执行"})).toBeNull();
  fireEvent.click(screen.getByRole("button",{name:"返回项目"}));
  fireEvent.click(screen.getByRole("button",{name:/旧讲稿/}));
  expect(screen.queryByRole("button",{name:"请另一位成员检查"})).toBeNull();
  expect(screen.queryByRole("button",{name:"根据反馈修改"})).toBeNull();
  expect(await screen.findByText("原始报告内容")).toBeTruthy();
  fireEvent.click(within(screen.getByRole("region",{name:"已登记文件"})).getByRole("button",{name:"report.md 旧讲稿"}));
  expect(await screen.findByText("完整旧文件")).toBeTruthy();
  expect(screen.queryByRole("button",{name:"向当前员工提出修改"})).toBeNull();
  for(const fn of [api.runProjectTask,api.retryProjectTask,api.handoffProjectTask,api.pauseProject,api.resumeProject,api.openMemberConversation,member,record,compose,modify])expect(fn).not.toHaveBeenCalled();
});
