import {act,cleanup,fireEvent,render,screen,waitFor} from "@testing-library/react";
import {afterEach,expect,it,vi} from "vitest";
import {AssistantProjectUpdates} from "./AssistantProjectUpdates";
import {continueProject,getAssistantProjectUpdates,PROJECTS_CHANGED,type AssistantProjectUpdate} from "../api";
import {initI18n} from "../i18n";
vi.mock("../api",()=>({getAssistantProjectUpdates:vi.fn(),continueProject:vi.fn(),PROJECTS_CHANGED:"projects_changed",INBOX_CHANGED:"inbox_changed"}));
initI18n();afterEach(()=>{cleanup();vi.clearAllMocks();});
const update:AssistantProjectUpdate={id:"p",project_id:"p",title:"费用工具",task_id:"task",attempt_id:"attempt",phase:"implementation",state:"running",summary:"实现员工正在制作汇总网页",review_status:null,accepted:false,waiting_for:[]};
it("project notifications replace the same card, and opening it uses the actual project/task",async()=>{
 vi.mocked(getAssistantProjectUpdates).mockResolvedValueOnce([update]).mockResolvedValueOnce([{...update,phase:"review_reported",state:"reported",summary:"检查者发现边界问题",review_status:"needs_work"}]);
 const open=vi.fn();render(<AssistantProjectUpdates connected onOpen={open}/>);
 await screen.findByText(update.summary);await act(async()=>{window.dispatchEvent(new Event(PROJECTS_CHANGED));});
 await screen.findByText("检查者发现边界问题");expect(screen.queryByText(update.summary)).toBeNull();
 expect(document.querySelectorAll('[data-project-id="p"]')).toHaveLength(1);
 fireEvent.click(screen.getByRole("button",{name:/费用工具/}));expect(open).toHaveBeenCalledWith("p","task");
 expect(screen.getByTestId("assistant-project-updates").textContent).toContain("待验收");
});

it("keeps review evidence distinct from a recorded decision on the current draft", async () => {
  const reviewed: AssistantProjectUpdate = {...update, phase:"review_reported", state:"reported", review_status:"unverified"};
  vi.mocked(getAssistantProjectUpdates).mockResolvedValueOnce([{
    ...reviewed, summary:"你已退回当前稿", owner_decision:{attempt:"current", status:"returned", accepted:0, returned:1, undecided:0},
  }]).mockResolvedValueOnce([{...reviewed, summary:"已有下一份稿件"}]);
  render(<AssistantProjectUpdates connected onOpen={()=>{}}/>);
  await screen.findByText("你已退回当前稿");
  expect(screen.getByTestId("assistant-project-updates").textContent).toContain("验证不足 · 已退回");
  expect(screen.getByTestId("assistant-project-updates").textContent).not.toContain("待验收");
  await act(async()=>{window.dispatchEvent(new Event(PROJECTS_CHANGED));});
  await screen.findByText("已有下一份稿件");
  expect(screen.getByTestId("assistant-project-updates").textContent).toContain("验证不足 · 待验收");
});
it("offline refresh retains last records as stale and a reconnect refreshes from the server",async()=>{
 vi.mocked(getAssistantProjectUpdates).mockResolvedValueOnce([update]).mockRejectedValueOnce(Error("offline")).mockResolvedValueOnce([{...update,state:"interrupted",summary:"项目已停止"}]);
 const {rerender}=render(<AssistantProjectUpdates connected onOpen={()=>{}}/>);await screen.findByText(update.summary);
 await act(async()=>{window.dispatchEvent(new Event(PROJECTS_CHANGED));});await screen.findByRole("alert");expect(screen.getByText(update.summary)).toBeTruthy();
 rerender(<AssistantProjectUpdates connected={false} onOpen={()=>{}}/>);await act(async()=>{window.dispatchEvent(new Event(PROJECTS_CHANGED));});expect(getAssistantProjectUpdates).toHaveBeenCalledTimes(2);
 rerender(<AssistantProjectUpdates connected onOpen={()=>{}}/>);await screen.findByText("项目已停止");await waitFor(()=>expect(screen.queryByRole("alert")).toBeNull());
});
it("a failed run shows the real reason and continues the project in one click",async()=>{
 // WF-30: the row already carries `failed_reason`／`next_action` (the record's own words). Before
 // this, the strip rendered only `summary`, so the person read a project that had stopped with no
 // separated reason and no action next to it — this is the surface V re-walks.
 const failed:AssistantProjectUpdate={...update,state:"interrupted",summary:"上次执行失败：模型端点读超时｜检查已返回，验证仍不足。",failed_reason:"模型端点读超时",next_action:{action:"continue_project",project_id:"p",task_id:"task"}};
 vi.mocked(getAssistantProjectUpdates).mockResolvedValueOnce([failed]).mockResolvedValueOnce([{...failed,state:"running",summary:"实现员工正在制作汇总网页",failed_reason:null,next_action:null}]);
 vi.mocked(continueProject).mockResolvedValueOnce({ok:false,error:"项目当前不可续工"});
 render(<AssistantProjectUpdates connected onOpen={()=>{}}/>);
 expect((await screen.findByTestId("project-failure-reason")).textContent).toContain("模型端点读超时");
 fireEvent.click(screen.getByTestId("project-continue"));
 await waitFor(()=>expect(vi.mocked(continueProject)).toHaveBeenCalledWith("p","task"));
 // A refusal is visible on the row and changes nothing: no refetch, the reason stays.
 await screen.findByText("项目当前不可续工");
 expect(vi.mocked(getAssistantProjectUpdates)).toHaveBeenCalledTimes(1);
 expect(screen.getByTestId("project-failure-reason").textContent).toContain("模型端点读超时");
 // Success refetches, and the reason/action leave with the failure.
 vi.mocked(continueProject).mockResolvedValueOnce({ok:true});
 fireEvent.click(screen.getByTestId("project-continue"));
 await waitFor(()=>expect(vi.mocked(getAssistantProjectUpdates)).toHaveBeenCalledTimes(2));
 await screen.findByText("实现员工正在制作汇总网页");
 await waitFor(()=>expect(screen.queryByTestId("project-failure-reason")).toBeNull());
});
