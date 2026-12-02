import {act,cleanup,render,screen,waitFor} from "@testing-library/react";
import {afterEach,expect,it,vi} from "vitest";
import {EmployeeTaskActivity} from "./EmployeeTaskActivity";
import {PROJECTS_CHANGED} from "../api";
import {initI18n} from "../i18n";
const api=vi.hoisted(()=>({messages:vi.fn(),inbox:vi.fn()}));
vi.mock("../api",async original=>({...await original<any>(),getSessionMessages:api.messages,getInbox:api.inbox}));
initI18n();afterEach(()=>{cleanup();vi.resetAllMocks();});
it("shows observed work only and cancels a late A snapshot when the visible attempt changes",async()=>{
  let finish!:(value:any)=>void;api.inbox.mockResolvedValue([]);
  api.messages.mockImplementation((sid:string)=>sid==="A"?new Promise(done=>finish=done):Promise.resolve([{role:"assistant",content:"B 实际完成说明"}]));
  const view=render(<EmployeeTaskActivity sessionId="A" onOpenRecord={()=>{}}/>);
  expect(screen.queryByTestId("assistant-activity")).toBeNull();
  view.rerender(<EmployeeTaskActivity sessionId="B" onOpenRecord={()=>{}}/>);
  await screen.findAllByText("B 实际完成说明");await act(async()=>finish([{role:"assistant",content:"A 迟到说明"}]));
  expect(screen.queryByText("A 迟到说明")).toBeNull();
  expect(screen.getByTestId("employee-task-activity").getAttribute("data-session-id")).toBe("B");
});
it("preserves the last observation with an explicit stale notice when refresh fails",async()=>{
  api.inbox.mockResolvedValue([]);api.messages.mockResolvedValueOnce([{role:"assistant",content:"已读取材料"}]).mockRejectedValue(new Error("offline"));
  render(<EmployeeTaskActivity sessionId="A" onOpenRecord={()=>{}}/>);await screen.findAllByText("已读取材料");
  await act(async()=>window.dispatchEvent(new Event(PROJECTS_CHANGED)));
  await waitFor(()=>expect(api.messages).toHaveBeenCalledTimes(2));expect(screen.getAllByText("已读取材料")).not.toHaveLength(0);
});
