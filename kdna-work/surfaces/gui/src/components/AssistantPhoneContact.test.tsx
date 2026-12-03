import { useState } from "react";
import { useAssistantPhoneRequests } from "../useAssistantPhoneRequests";
import { SuperAssistantView } from "./SuperAssistantView";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { initI18n } from "../i18n";
import * as api from "../api";
import { AssistantPhoneContact } from "./AssistantPhoneContact";
vi.mock("../api", async () => ({ ...(await vi.importActual("../api")), getAssistantPhoneDevices:vi.fn(),
  getAssistantPhoneTasks:vi.fn(), changeAssistantPhoneConsent:vi.fn(), createAssistantPhoneTask:vi.fn(), cancelTask:vi.fn() }));
initI18n();
// Match App ownership: navigating away destroys the view, not account request memory.
function Harness({ onOpenInbox, fullPage = false, identityId = "assistant-a" }: { onOpenInbox?: (id: string) => void; fullPage?: boolean; identityId?: string }) {
 const requests=useAssistantPhoneRequests(identityId), [visible,setVisible]=useState(true);
 return <><button onClick={()=>setVisible(value=>!value)}>{visible ? "离开页面" : "返回页面"}</button>
 {visible && (fullPage ? <SuperAssistantView snapshot={{ok:true,authenticated:true,identity:{id:identityId,name:"向北",created_at:1,updated_at:1}}}
 loading={false} error={false} onRetry={()=>{}} onSave={async()=>({id:identityId,name:"向北",created_at:1,updated_at:1})} onNewConversation={()=>{}} phoneRequests={requests} configuration={{state:"configured",model:"synthetic"}}
 companionEdge={{ state: "ready", show_sidebar_entry: true, show_assistant_phone_tab: true, edge_mode: "sealed", protocol_doc: "docs/protocols/companion-edge.md", notice: null }}/> :
 <AssistantPhoneContact name="向北" onOpenInbox={onOpenInbox} requests={requests} configuration={{state:"configured",model:"synthetic"}} onRefreshModel={()=>{}}/>)}</>;
}
const d = { device_id:"phone-a", display_name:"合成手机",platform:"iOS",state:"active",consent_state:"ungranted" as const,revision:"r1" };
const authorized={...d,consent_state:"authorized" as const,revision:"r2"};
const task={task_id:"t123456789abc",text:"测试任务",state:"answered",source:"desktop",device_id:d.device_id,
  result:"确定性结果",inbox_item_id:"task:t123456789abc",delivery_pending:false,delivery_retired:false} as api.AssistantPhoneTask;
afterEach(()=>{cleanup();vi.clearAllMocks();});
beforeEach(()=>{vi.mocked(api.getAssistantPhoneDevices).mockResolvedValue([d]);vi.mocked(api.getAssistantPhoneTasks).mockResolvedValue([]);});
const deferred=<T,>()=>{let resolve!:(value:T)=>void, reject!:(reason:unknown)=>void; const promise=new Promise<T>((r,j)=>{resolve=r;reject=j;});return{promise,resolve,reject};};
it("waits for server authorization, blocks duplicate clicks and confirms revocation",async()=>{
 const response=deferred<api.AssistantPhoneDevice>();vi.mocked(api.changeAssistantPhoneConsent).mockReturnValue(response.promise);
 render(<Harness/>);
 const button=await screen.findByRole("button",{name:"授权联系"});fireEvent.click(button);fireEvent.click(button);
 expect(api.changeAssistantPhoneConsent).toHaveBeenCalledTimes(1);expect(screen.queryByText("服务器已确认授权。")).toBeNull();
 response.resolve(authorized);await screen.findByText("服务器已确认授权。");
 fireEvent.click(screen.getByRole("button",{name:"撤销授权"}));expect(api.changeAssistantPhoneConsent).toHaveBeenCalledTimes(1);
 vi.mocked(api.changeAssistantPhoneConsent).mockResolvedValue({...d,consent_state:"revoked",revision:"r3"});
 fireEvent.click(screen.getByRole("button",{name:"确认撤销"}));await screen.findByText("服务器已撤销授权。");
});
it("stale consent refreshes without automatic replay and focuses the error",async()=>{
 vi.mocked(api.changeAssistantPhoneConsent).mockRejectedValue(new Error("assistant_device_revision_changed"));
 render(<Harness/>);fireEvent.click(await screen.findByRole("button",{name:"授权联系"}));
 const alert=await screen.findByRole("alert");await waitFor(()=>expect(document.activeElement).toBe(alert));
 expect(api.changeAssistantPhoneConsent).toHaveBeenCalledTimes(1);expect(api.getAssistantPhoneDevices).toHaveBeenCalledTimes(2);
});
it("dispatches once, reconciles a lost response and opens actual Inbox item",async()=>{
 vi.mocked(api.getAssistantPhoneDevices).mockResolvedValue([authorized]);vi.mocked(api.createAssistantPhoneTask).mockRejectedValue(new Error("network_unknown"));
 const inbox=vi.fn();render(<Harness onOpenInbox={inbox}/>);
 fireEvent.click(await screen.findByRole("radio"));fireEvent.click(screen.getByText("从电脑发起任务",{selector:"summary"}));fireEvent.change(screen.getByRole("textbox"),{target:{value:task.text}});
 const send=screen.getByRole("button",{name:"从电脑发起任务"});fireEvent.click(send);fireEvent.click(send);
 await screen.findByRole("alert");expect(api.createAssistantPhoneTask).toHaveBeenCalledTimes(1);
 const request=vi.mocked(api.createAssistantPhoneTask).mock.calls[0][0];expect(request).toMatchObject({device_id:d.device_id,text:task.text,revision:"r2"});
 expect(Object.keys(request).sort()).toEqual(["device_id","revision","task_id","text"].sort());
 vi.mocked(api.getAssistantPhoneTasks).mockResolvedValue([{...task,task_id:request.task_id}]);
 fireEvent.click(screen.getByRole("button",{name:"查询原任务"}));await screen.findByText("确定性结果");expect(api.createAssistantPhoneTask).toHaveBeenCalledTimes(1);
 fireEvent.click(screen.getByText(task.text,{selector:"summary span"}));fireEvent.click(screen.getByRole("button",{name:"查看结果与审批"}));expect(inbox).toHaveBeenCalledWith(task.inbox_item_id,request.task_id);
 expect(screen.getByText(/这里没有手机接收确认/)).toBeTruthy();
});
it("drops old account draft and delayed server mutation response",async()=>{
 const response=deferred<api.AssistantPhoneDevice>();vi.mocked(api.changeAssistantPhoneConsent).mockReturnValue(response.promise);
 render(<Harness/>);fireEvent.click(await screen.findByRole("button",{name:"授权联系"}));
 fireEvent(window,new Event(api.WALL_CHANGED));response.resolve(authorized);
 await waitFor(()=>expect(screen.queryByText("合成手机")).toBeNull());expect(screen.queryByText("服务器已确认授权。")).toBeNull();
});
it("renders a truthful empty state without a fake pairing button",async()=>{
 vi.mocked(api.getAssistantPhoneDevices).mockResolvedValue([]);render(<Harness/>);
 await screen.findByText(/还没有配对的手机/);expect(screen.queryByRole("textbox")).toBeNull();expect(screen.queryByRole("button",{name:"配对"})).toBeNull();
});
it("never dispatches after a delayed reconciliation outlives its account",async()=>{
 vi.mocked(api.getAssistantPhoneDevices).mockResolvedValue([authorized]);vi.mocked(api.createAssistantPhoneTask).mockRejectedValue(new Error("network_unknown"));
 render(<Harness/>);fireEvent.click(await screen.findByRole("radio"));fireEvent.click(screen.getByText("从电脑发起任务",{selector:"summary"}));
 fireEvent.change(screen.getByRole("textbox"),{target:{value:"原账号草稿"}});fireEvent.click(screen.getByRole("button",{name:"从电脑发起任务"}));await screen.findByRole("alert");
 const rows=deferred<api.AssistantPhoneTask[]>();vi.mocked(api.getAssistantPhoneTasks).mockReturnValue(rows.promise);
 fireEvent.click(screen.getByRole("button",{name:"查询原任务"}));fireEvent(window,new Event(api.WALL_CHANGED));rows.resolve([]);
 await waitFor(()=>expect(screen.queryByRole("textbox")).toBeNull());expect(api.createAssistantPhoneTask).toHaveBeenCalledTimes(1);
});

async function dispatchUnknown() {
 vi.mocked(api.getAssistantPhoneDevices).mockResolvedValue([authorized]);
 vi.mocked(api.createAssistantPhoneTask).mockRejectedValue(new Error("network_unknown"));
 fireEvent.click(await screen.findByRole("radio"));fireEvent.click(screen.getByText("从电脑发起任务",{selector:"summary"}));
 fireEvent.change(screen.getByRole("textbox"),{target:{value:"原请求正文"}});
 fireEvent.click(screen.getByRole("button",{name:"从电脑发起任务"}));
 await screen.findByRole("alert");
 return vi.mocked(api.createAssistantPhoneTask).mock.calls[0][0];
}
it("retains the original receipt when its recipient disappears, and can end waiting without retargeting",async()=>{
 vi.mocked(api.getAssistantPhoneDevices).mockResolvedValue([authorized]);render(<Harness/>);const original=await dispatchUnknown();
 vi.mocked(api.getAssistantPhoneDevices).mockResolvedValue([{...authorized,device_id:"phone-b",display_name:"乙手机"}]);
 fireEvent.click(screen.getByRole("button",{name:"刷新手机列表"}));
 await screen.findByText("乙手机");expect(screen.getByText(original.task_id)).toBeTruthy();expect(screen.getByText("原请求正文")).toBeTruthy();
 await screen.findByText(/原接收端已不可用/);expect(screen.getByRole("button",{name:"查询原任务"})).toBeTruthy();
 fireEvent.click(screen.getByRole("radio"));expect((screen.getByRole("textbox") as HTMLTextAreaElement).disabled).toBe(true);
 fireEvent.click(screen.getByRole("button",{name:"结束等待，继续其他工作"}));expect((screen.getByRole("textbox") as HTMLTextAreaElement).disabled).toBe(false);
 expect(screen.getByRole("textbox").closest("details")?.open).toBe(true);expect(document.activeElement).toBe(screen.getByRole("textbox"));
 expect(screen.getByText(original.task_id)).toBeTruthy();expect(api.createAssistantPhoneTask).toHaveBeenCalledTimes(1);
 fireEvent.change(screen.getByRole("textbox"),{target:{value:"不同的工作"}});fireEvent.click(screen.getByRole("button",{name:"从电脑发起任务"}));
 await waitFor(()=>expect(api.createAssistantPhoneTask).toHaveBeenCalledTimes(2));
 expect(vi.mocked(api.createAssistantPhoneTask).mock.calls[1][0]).toMatchObject({device_id:"phone-b",text:"不同的工作"});
 expect(vi.mocked(api.createAssistantPhoneTask).mock.calls[0][0]).toEqual(original);expect(screen.getByText(original.task_id)).toBeTruthy();
});
it("keeps identity and text across actual assistant tabs and whole-view navigation",async()=>{
 vi.mocked(api.getAssistantPhoneDevices).mockResolvedValue([authorized]);render(<Harness fullPage/>);
 fireEvent.click(screen.getByRole("button",{name:"手机联系"}));const original=await dispatchUnknown();
 fireEvent.click(screen.getByRole("button",{name:"身份与权限"}));fireEvent.click(screen.getByRole("button",{name:"手机联系"}));
 await screen.findByText(original.task_id);expect(screen.getByText("原请求正文")).toBeTruthy();
 fireEvent.click(screen.getByRole("button",{name:"离开页面"}));fireEvent.click(screen.getByRole("button",{name:"返回页面"}));fireEvent.click(screen.getByRole("button",{name:"手机联系"}));
 await screen.findByText(original.task_id);expect(screen.getByText("原请求正文")).toBeTruthy();
 vi.mocked(api.getAssistantPhoneTasks).mockResolvedValue([{...task,task_id:original.task_id}]);
 fireEvent.click(screen.getByRole("button",{name:"查询原任务"}));await screen.findByText(/已找到服务器记录/);
 expect(api.createAssistantPhoneTask).toHaveBeenCalledTimes(1);
});
it("settles a POST response while the view is absent and never automatically posts again",async()=>{
 vi.mocked(api.getAssistantPhoneDevices).mockResolvedValue([authorized]);const response=deferred<{ok:true;task:api.AssistantPhoneTask;created:boolean}>();
 vi.mocked(api.createAssistantPhoneTask).mockReturnValue(response.promise);render(<Harness/>);
 fireEvent.click(await screen.findByRole("radio"));fireEvent.click(screen.getByText("从电脑发起任务",{selector:"summary"}));fireEvent.change(screen.getByRole("textbox"),{target:{value:"后台仍在等待"}});
 fireEvent.click(screen.getByRole("button",{name:"从电脑发起任务"}));const original=vi.mocked(api.createAssistantPhoneTask).mock.calls[0][0];
 fireEvent.click(screen.getByRole("button",{name:"离开页面"}));response.resolve({ok:true,task:{...task,task_id:original.task_id},created:true});
 fireEvent.click(screen.getByRole("button",{name:"返回页面"}));await screen.findByText(/已找到服务器记录/);expect(screen.getByText(original.task_id)).toBeTruthy();
 expect(api.createAssistantPhoneTask).toHaveBeenCalledTimes(1);
});
it("keeps an invalid-consent request inspectable, and missing queries never retry POST",async()=>{
 vi.mocked(api.getAssistantPhoneDevices).mockResolvedValue([authorized]);render(<Harness/>);const original=await dispatchUnknown();
 vi.mocked(api.getAssistantPhoneDevices).mockResolvedValue([{...authorized,consent_state:"revoked",revision:"new"}]);
 fireEvent.click(screen.getByRole("button",{name:"离开页面"}));fireEvent.click(screen.getByRole("button",{name:"返回页面"}));
 await screen.findByText(/原接收端已不可用/);
 vi.mocked(api.getAssistantPhoneTasks).mockRejectedValue(new Error("assistant_device_grant_revoked"));
 fireEvent.click(screen.getByRole("button",{name:"查询原任务"}));await screen.findByText("assistant_device_grant_revoked");
 fireEvent.click(screen.getByRole("button",{name:"结束等待，继续其他工作"}));expect(screen.getByText(original.task_id)).toBeTruthy();
 vi.mocked(api.getAssistantPhoneTasks).mockResolvedValue([]);fireEvent.click(screen.getByRole("button",{name:"查询原任务"}));await screen.findByText(/当前查询未找到原任务/);
 expect(api.createAssistantPhoneTask).toHaveBeenCalledTimes(1);expect(api.cancelTask).not.toHaveBeenCalled();
});
it("allows recovery from a named definite rejection while preserving the receipt",async()=>{
 vi.mocked(api.getAssistantPhoneDevices).mockResolvedValue([authorized]);vi.mocked(api.createAssistantPhoneTask).mockRejectedValue(new Error("assistant_device_revision_changed"));
 render(<Harness/>);fireEvent.click(await screen.findByRole("radio"));fireEvent.click(screen.getByText("从电脑发起任务",{selector:"summary"}));fireEvent.change(screen.getByRole("textbox"),{target:{value:"已拒绝请求"}});
 fireEvent.click(screen.getByRole("button",{name:"从电脑发起任务"}));await screen.findByText("assistant_device_revision_changed");
 const original=vi.mocked(api.createAssistantPhoneTask).mock.calls[0][0];
 fireEvent.click(screen.getByRole("button",{name:"结束等待，继续其他工作"}));
 expect((screen.getByRole("textbox") as HTMLTextAreaElement).disabled).toBe(false);expect(screen.getByText(original.task_id)).toBeTruthy();
 expect(api.createAssistantPhoneTask).toHaveBeenCalledTimes(1);
});
it("clears on logout even while absent; late POST cannot repopulate the next account",async()=>{
 vi.mocked(api.getAssistantPhoneDevices).mockResolvedValue([authorized]);const response=deferred<{ok:true;task:api.AssistantPhoneTask;created:boolean}>();vi.mocked(api.createAssistantPhoneTask).mockReturnValue(response.promise);
 const view=render(<Harness/>);fireEvent.click(await screen.findByRole("radio"));fireEvent.click(screen.getByText("从电脑发起任务",{selector:"summary"}));fireEvent.change(screen.getByRole("textbox"),{target:{value:"甲的保密请求"}});
 fireEvent.click(screen.getByRole("button",{name:"从电脑发起任务"}));const original=vi.mocked(api.createAssistantPhoneTask).mock.calls[0][0];
 fireEvent.click(screen.getByRole("button",{name:"离开页面"}));fireEvent(window,new Event(api.WALL_CHANGED));view.rerender(<Harness identityId="assistant-b"/>);
 response.resolve({ok:true,task:{...task,task_id:original.task_id},created:true});fireEvent.click(screen.getByRole("button",{name:"返回页面"}));
 await screen.findByRole("radio");expect(screen.queryByText(original.task_id)).toBeNull();expect(screen.queryByText("甲的保密请求")).toBeNull();
 expect(api.createAssistantPhoneTask).toHaveBeenCalledTimes(1);
});
it("clears even without a wall event when the verified identity changes",async()=>{
 vi.mocked(api.getAssistantPhoneDevices).mockResolvedValue([authorized]);const view=render(<Harness/>);const original=await dispatchUnknown();
 view.rerender(<Harness identityId="assistant-b"/>);expect(screen.queryByText(original.task_id)).toBeNull();expect(screen.queryByText("原请求正文")).toBeNull();
 view.rerender(<Harness identityId="assistant-a"/>);expect(screen.queryByText(original.task_id)).toBeNull();
});

it("retains an unknown response that arrives only after leaving the view",async()=>{
 vi.mocked(api.getAssistantPhoneDevices).mockResolvedValue([authorized]);const response=deferred<{ok:true;task:api.AssistantPhoneTask;created:boolean}>();vi.mocked(api.createAssistantPhoneTask).mockReturnValue(response.promise);
 render(<Harness/>);fireEvent.click(await screen.findByRole("radio"));fireEvent.click(screen.getByText("从电脑发起任务",{selector:"summary"}));fireEvent.change(screen.getByRole("textbox"),{target:{value:"离开时尚未确认"}});
 fireEvent.click(screen.getByRole("button",{name:"从电脑发起任务"}));const original=vi.mocked(api.createAssistantPhoneTask).mock.calls[0][0];
 fireEvent.click(screen.getByRole("button",{name:"离开页面"}));response.reject(new Error("late_network_failure"));
 fireEvent.click(screen.getByRole("button",{name:"返回页面"}));await screen.findByText("late_network_failure");
 expect(screen.getByText(original.task_id)).toBeTruthy();expect(screen.getByText("离开时尚未确认")).toBeTruthy();
 vi.mocked(api.getAssistantPhoneTasks).mockResolvedValue([]);fireEvent.click(screen.getByRole("button",{name:"查询原任务"}));await screen.findByText(/当前查询未找到原任务/);
 expect(api.createAssistantPhoneTask).toHaveBeenCalledTimes(1);
});
it("does not let a released old POST settle into the new account after logout and return",async()=>{
 vi.mocked(api.getAssistantPhoneDevices).mockResolvedValue([authorized]);const response=deferred<{ok:true;task:api.AssistantPhoneTask;created:boolean}>();vi.mocked(api.createAssistantPhoneTask).mockReturnValue(response.promise);
 const view=render(<Harness/>);fireEvent.click(await screen.findByRole("radio"));fireEvent.click(screen.getByText("从电脑发起任务",{selector:"summary"}));fireEvent.change(screen.getByRole("textbox"),{target:{value:"旧生命周期原文"}});
 fireEvent.click(screen.getByRole("button",{name:"从电脑发起任务"}));const original=vi.mocked(api.createAssistantPhoneTask).mock.calls[0][0];
 fireEvent.click(screen.getByRole("button",{name:"结束等待，继续其他工作"}));fireEvent(window,new Event(api.WALL_CHANGED));
 view.rerender(<Harness identityId=""/>);view.rerender(<Harness identityId="assistant-a"/>);
 response.resolve({ok:true,task:{...task,task_id:original.task_id},created:true});
 await waitFor(()=>expect(screen.queryByText(original.task_id)).toBeNull());expect(screen.queryByText("旧生命周期原文")).toBeNull();
 expect(api.createAssistantPhoneTask).toHaveBeenCalledTimes(1);
});

it("keeps the full device identity with a separately named revocation confirmation", async () => {
 vi.mocked(api.getAssistantPhoneDevices).mockResolvedValue([{...authorized,display_name:"合成测试手机用于确认完整身份"}]);
 render(<Harness/>);
 fireEvent.click(await screen.findByRole("button", {name:"撤销授权"}));
 const confirm=screen.getByRole("group", {name:"确认撤销 · 合成测试手机用于确认完整身份"});
 expect(confirm.contains(screen.getByRole("button", {name:"确认撤销"}))).toBe(true);
 expect(screen.getByRole("radio").closest("label")?.textContent).toContain("合成测试手机用于确认完整身份");
 expect(confirm.contains(screen.getByRole("radio"))).toBe(false);
 expect(api.changeAssistantPhoneConsent).not.toHaveBeenCalled();
});

it("shows one task title and status, then the result and the matching known recipient", async () => {
 vi.mocked(api.getAssistantPhoneDevices).mockResolvedValue([authorized]);
 vi.mocked(api.getAssistantPhoneTasks).mockResolvedValue([task]);
 render(<Harness/>);
 fireEvent.click(await screen.findByRole("radio"));
 const result=await screen.findByText("确定性结果");
 fireEvent.click(screen.getByText(task.text,{selector:"summary span"}));
 expect(screen.getAllByText(task.text)).toHaveLength(1);
 expect(screen.getAllByText("已完成")).toHaveLength(1);
 const body=result.closest(".phone-task-body")!;
 expect(body.querySelector("p")?.textContent).toBe("确定性结果");
 expect(body.textContent).toContain("本机 · 接收端：合成手机");
 expect(body.textContent).toContain("任务完成不等于手机已收到");
});
