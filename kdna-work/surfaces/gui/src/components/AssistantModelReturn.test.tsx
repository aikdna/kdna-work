import { useState } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import * as api from "../api";
import { initI18n } from "../i18n";
import { useAssistantPhoneRequests } from "../useAssistantPhoneRequests";
import { useAssistantModelSetup } from "../useAssistantModelSetup";
import { SuperAssistantView } from "./SuperAssistantView";
import { AssistantTaskDetail, isModelUnavailableAssistantTask } from "./AssistantTaskDetail";
import { SettingsView } from "./SettingsView";

vi.mock("../api", async () => ({ ...(await vi.importActual("../api")), getSettings:vi.fn(),
  getTasks:vi.fn(), getAssistantPhoneDevices:vi.fn(), getAssistantPhoneTasks:vi.fn(), createAssistantPhoneTask:vi.fn(), cancelTask:vi.fn() }));
// This package navigates the real Settings shell; provider configuration itself is existing work.
vi.mock("./ManageTabs", () => ({ ModelsTab: () => <p>合成模型设置内容</p> }));
initI18n();
const d:api.AssistantPhoneDevice={device_id:"phone-a",display_name:"合成手机",platform:"iOS",state:"active",consent_state:"authorized",revision:"revision-a"};
const failed={task_id:"t111111111111",session_id:"__task__t111111111111",device_id:d.device_id,text:"原失败任务的需求",source:"desktop",state:"failed",failure_kind:"assistant_model_unavailable",error:"未启动",attempts:0,
  session_navigation:"task",assistant_task:{task_id:"t111111111111",assistant_name:"向北",source:"desktop",recipient_name:d.display_name}} as api.DispatchedTask;
const settings=(ready=true)=>({model:"synthetic",model_ready:ready,models:["synthetic"]} as api.ModelSettings);
const deferred=<T,>()=>{let resolve!:(value:T)=>void;const promise=new Promise<T>(r=>{resolve=r});return{promise,resolve};};
beforeEach(()=>{vi.mocked(api.getSettings).mockResolvedValue(settings());vi.mocked(api.getTasks).mockResolvedValue({tasks:[failed],counts:{},pending:[],running:[]});vi.mocked(api.getAssistantPhoneDevices).mockResolvedValue([d]);vi.mocked(api.getAssistantPhoneTasks).mockResolvedValue([]);});
afterEach(()=>{cleanup();vi.clearAllMocks();});

function Harness({identityId="assistant-a", startTask=false}:{identityId?:string;startTask?:boolean}) {
  const [surface,setSurface]=useState("super-assistant"),[taskId,setTaskId]=useState<string|null>(startTask?failed.task_id:null),[key,setKey]=useState(0);
  const requests=useAssistantPhoneRequests(identityId),flow=useAssistantModelSetup(identityId,surface);
  const phone=()=>{if(flow.isCurrent()){setTaskId(null);setKey(n=>n+1);setSurface("super-assistant");}};
  const configure=(id?:string)=>{if(flow.beginSettings(id?{taskId:id}:{}))setSurface("settings");};
  const back=()=>{const target=flow.takeReturn();if(target){if(target.taskId){setTaskId(target.taskId);setSurface("super-assistant");}else phone();}};
  const prepare=(task:api.DispatchedTask,replace=false)=>{if(!flow.isCurrent()||!isModelUnavailableAssistantTask(task))return "unavailable" as const;const out=requests.prepareDraft(task.text,replace);if(out==="ready")phone();return out;};
  return <><button onClick={()=>setSurface("other")}>其他工作</button><button onClick={()=>{flow.discardReturn();setSurface("settings");}}>普通设置</button>
    <button onClick={()=>{setTaskId(failed.task_id);setSurface("super-assistant");}}>打开失败任务</button>
    <output data-testid="surface">{surface}</output>
    {surface==="settings"?<SettingsView initialTab="models" returnAction={flow.returnTarget?{label:flow.returnTarget.taskId?"返回原任务":"返回手机联系",onReturn:back}:undefined}/>:surface==="super-assistant"?
      <SuperAssistantView key={identityId+key} snapshot={{ok:true,authenticated:true,identity:{id:identityId,name:"向北",created_at:1,updated_at:1}}} loading={false} error={false} onRetry={()=>{}} onSave={vi.fn()} onNewConversation={()=>{}}
        phoneRequests={requests} initialTab="phone" taskId={taskId} onCloseTask={()=>setTaskId(null)} configuration={flow.configuration} onRefreshModel={flow.refresh}
        companionEdge={{ state: "ready", show_sidebar_entry: true, show_assistant_phone_tab: true, edge_mode: "sealed", protocol_doc: "docs/protocols/companion-edge.md", notice: null }}
        onConfigureModel={configure} onPrepareTask={prepare} onKeepDraft={phone}/>:null}</>;
}

it.each(["error","unknown","unconfigured"])("%s configuration cannot be mistaken for configured or dispatch",async(kind)=>{
 if(kind==="error")vi.mocked(api.getSettings).mockRejectedValue(new Error("offline"));
 else vi.mocked(api.getSettings).mockResolvedValue(kind==="unknown"?{} as api.ModelSettings:settings(false));
 render(<Harness/>);fireEvent.click(await screen.findByRole("radio"));fireEvent.change(screen.getByRole("textbox"),{target:{value:"需求"}});
 await waitFor(()=>expect(screen.queryByText(/正在读取模型配置/)).toBeNull());expect(screen.queryByText(/默认模型已配置/)).toBeNull();
 expect((screen.getByRole("button",{name:"从电脑发起任务"}) as HTMLButtonElement).disabled).toBe(true);expect(api.createAssistantPhoneTask).not.toHaveBeenCalled();
});
it("keeps unsent text through Settings, does not navigate on configuration save, and requires fresh device selection",async()=>{
 vi.mocked(api.getSettings).mockResolvedValue(settings(false));render(<Harness/>);
 fireEvent.click(await screen.findByRole("radio"));fireEvent.change(screen.getByRole("textbox"),{target:{value:"不要丢失的草稿"}});
 fireEvent.click(screen.getByRole("button",{name:"配置模型"}));await screen.findByText("合成模型设置内容");
 vi.mocked(api.getSettings).mockResolvedValue(settings());
 expect(screen.getByTestId("surface").textContent).toBe("settings");expect(api.createAssistantPhoneTask).not.toHaveBeenCalled();
 vi.mocked(api.getAssistantPhoneDevices).mockResolvedValue([{...d,revision:"revision-b"}]);
 fireEvent.click(screen.getByRole("button",{name:"返回手机联系"}));await screen.findByText("默认模型已配置：synthetic");
 expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("不要丢失的草稿");expect((screen.getByRole("radio") as HTMLInputElement).checked).toBe(false);
 expect((screen.getByRole("button",{name:"从电脑发起任务"}) as HTMLButtonElement).disabled).toBe(true);
 fireEvent.click(screen.getByRole("radio"));vi.mocked(api.createAssistantPhoneTask).mockResolvedValue({ok:true,created:true,task:failed} as never);
 fireEvent.click(screen.getByRole("button",{name:"从电脑发起任务"}));await waitFor(()=>expect(api.createAssistantPhoneTask).toHaveBeenCalledTimes(1));
 expect(vi.mocked(api.createAssistantPhoneTask).mock.calls[0][0]).toMatchObject({revision:"revision-b",text:"不要丢失的草稿"});
});
it("keeps the original failure after Settings and prepares only an explicit new draft/new ID",async()=>{
 render(<Harness startTask/>);await screen.findByText("原失败任务的需求");fireEvent.click(screen.getByRole("button",{name:"配置模型"}));
 await screen.findByText("合成模型设置内容");fireEvent.click(screen.getByRole("button",{name:"返回原任务"}));await screen.findByText("原失败任务的需求");
 expect(screen.getByText("未启动")).toBeTruthy();expect(api.createAssistantPhoneTask).not.toHaveBeenCalled();
 fireEvent.click(screen.getByRole("button",{name:"用此需求准备新任务"}));await screen.findByRole("textbox");
 expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe(failed.text);expect((screen.getByRole("radio") as HTMLInputElement).checked).toBe(false);
 expect(api.createAssistantPhoneTask).not.toHaveBeenCalled();fireEvent.click(screen.getByRole("radio"));
 fireEvent.change(screen.getByRole("textbox"),{target:{value:"修改后的新需求"}});vi.mocked(api.createAssistantPhoneTask).mockResolvedValue({ok:true,created:true,task:failed} as never);
 fireEvent.click(screen.getByRole("button",{name:"从电脑发起任务"}));fireEvent.click(screen.getByRole("button",{name:"从电脑发起任务"}));
 await waitFor(()=>expect(api.createAssistantPhoneTask).toHaveBeenCalledTimes(1));const sent=vi.mocked(api.createAssistantPhoneTask).mock.calls[0][0];expect(sent.task_id).not.toBe(failed.task_id);expect(sent.text).toBe("修改后的新需求");expect(failed.state).toBe("failed");expect(api.cancelTask).not.toHaveBeenCalled();
});
it("preserves a conflicting draft until a clear replace/keep decision",async()=>{
 render(<Harness/>);await screen.findByRole("textbox");fireEvent.change(screen.getByRole("textbox"),{target:{value:"我已有的不同草稿"}});
 fireEvent.click(screen.getByRole("button",{name:"打开失败任务"}));await screen.findByText(failed.text);fireEvent.click(screen.getByRole("button",{name:"用此需求准备新任务"}));
 const conflict=await screen.findByText(/已有一份不同的未提交草稿/);expect(document.activeElement).toBe(conflict.parentElement);
 fireEvent.click(screen.getByRole("button",{name:"取消"}));expect(document.activeElement).toBe(screen.getByRole("button",{name:"用此需求准备新任务"}));
 fireEvent.click(screen.getByRole("button",{name:"用此需求准备新任务"}));
 fireEvent.click(screen.getByRole("button",{name:"保留当前草稿"}));await screen.findByRole("textbox");expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("我已有的不同草稿");
 fireEvent.click(screen.getByRole("button",{name:"打开失败任务"}));await screen.findByText(failed.text);fireEvent.click(screen.getByRole("button",{name:"用此需求准备新任务"}));fireEvent.click(screen.getByRole("button",{name:"替换为此需求"}));
 await screen.findByRole("textbox");expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe(failed.text);expect(api.createAssistantPhoneTask).not.toHaveBeenCalled();
});
it("an unknown POST stays a receipt and cannot be copied or replayed through Settings",async()=>{
 vi.mocked(api.createAssistantPhoneTask).mockRejectedValue(new Error("response_lost"));render(<Harness/>);fireEvent.click(await screen.findByRole("radio"));
 await screen.findByText("默认模型已配置：synthetic");fireEvent.change(screen.getByRole("textbox"),{target:{value:"原不确定请求"}});fireEvent.click(screen.getByRole("button",{name:"从电脑发起任务"}));await screen.findByText("原不确定请求");
 fireEvent.click(screen.getByRole("button",{name:"配置模型"}));await screen.findByText("合成模型设置内容");fireEvent.click(screen.getByRole("button",{name:"返回手机联系"}));await screen.findByText("原不确定请求");
 fireEvent.click(screen.getByRole("button",{name:"打开失败任务"}));await screen.findByText(failed.text);fireEvent.click(screen.getByRole("button",{name:"用此需求准备新任务"}));await screen.findByText(/尚有未确认请求/);expect(api.createAssistantPhoneTask).toHaveBeenCalledTimes(1);
});
it("returning after device revocation does not reuse its previous selection",async()=>{
 render(<Harness/>);fireEvent.click(await screen.findByRole("radio"));fireEvent.change(screen.getByRole("textbox"),{target:{value:"原文"}});fireEvent.click(screen.getByRole("button",{name:"配置模型"}));
 vi.mocked(api.getAssistantPhoneDevices).mockResolvedValue([{...d,revision:"revoked",consent_state:"revoked"}]);fireEvent.click(await screen.findByRole("button",{name:"返回手机联系"}));
 await screen.findByText(/授权已撤销/);fireEvent.click(screen.getByRole("radio"));expect((screen.getByRole("button",{name:"从电脑发起任务"}) as HTMLButtonElement).disabled).toBe(true);expect(api.createAssistantPhoneTask).not.toHaveBeenCalled();
});
it("leaving Settings for another entry drops the return route, including stale callbacks",async()=>{
 const hook=renderHook(({surface})=>useAssistantModelSetup("assistant-a",surface),{initialProps:{surface:"super-assistant"}});
 act(()=>{expect(hook.result.current.beginSettings({taskId:failed.task_id})).toBe(true);});hook.rerender({surface:"settings"});const back=hook.result.current.takeReturn;
 hook.rerender({surface:"other"});expect(back()).toBeNull();hook.rerender({surface:"settings"});expect(hook.result.current.returnTarget).toBeNull();
});
it("account change and A→B→A drop draft, return and late configuration",async()=>{
 const late=deferred<api.ModelSettings>();vi.mocked(api.getSettings).mockReturnValue(late.promise);
 const hook=renderHook(({id,surface})=>({flow:useAssistantModelSetup(id,surface),requests:useAssistantPhoneRequests(id)}),{initialProps:{id:"assistant-a",surface:"super-assistant"}});
 act(()=>{hook.result.current.requests.setDraft("账号A草稿");hook.result.current.flow.beginSettings({taskId:failed.task_id});});hook.rerender({id:"assistant-a",surface:"settings"});
 const oldReturn=hook.result.current.flow.takeReturn,oldDraft=hook.result.current.requests.setDraft,oldPrepare=hook.result.current.requests.prepareDraft;
 act(()=>{window.dispatchEvent(new Event(api.WALL_CHANGED));});hook.rerender({id:"assistant-b",surface:"settings"});hook.rerender({id:"assistant-a",surface:"settings"});
 await act(async()=>late.resolve(settings()));expect(oldReturn()).toBeNull();act(()=>oldDraft("不应出现"));expect(oldPrepare("不应出现")).toBe("unavailable");expect(hook.result.current.requests.draft).toBe("");expect(hook.result.current.flow.returnTarget).toBeNull();expect(hook.result.current.flow.configuration.state).toBe("unknown");
});
it("late configuration cannot navigate out of settings and a recheck replaces an error",async()=>{
 const late=deferred<api.ModelSettings>();vi.mocked(api.getSettings).mockReturnValueOnce(late.promise);
 const hook=renderHook(({surface})=>useAssistantModelSetup("assistant-a",surface),{initialProps:{surface:"super-assistant"}});
 act(()=>hook.result.current.beginSettings({}));hook.rerender({surface:"settings"});await act(async()=>late.resolve(settings()));expect(hook.result.current.returnTarget).toEqual({});
 vi.mocked(api.getSettings).mockRejectedValueOnce(new Error("offline"));hook.rerender({surface:"super-assistant"});await waitFor(()=>expect(hook.result.current.configuration.state).toBe("error"));
 vi.mocked(api.getSettings).mockResolvedValue(settings());await act(async()=>hook.result.current.refresh());expect(hook.result.current.configuration.state).toBe("configured");
});
it("logout followed by the same account cannot revive old callbacks or drafts",async()=>{
 const hook=renderHook(({id,surface})=>({flow:useAssistantModelSetup(id,surface),requests:useAssistantPhoneRequests(id)}),{initialProps:{id:"assistant-a",surface:"super-assistant"}});
 act(()=>{hook.result.current.requests.setDraft("旧登录的草稿");hook.result.current.flow.beginSettings({});});hook.rerender({id:"assistant-a",surface:"settings"});
 const staleBack=hook.result.current.flow.takeReturn,staleSend=hook.result.current.requests.send;
 act(()=>window.dispatchEvent(new Event(api.WALL_CHANGED)));hook.rerender({id:"",surface:"settings"});hook.rerender({id:"assistant-a",surface:"settings"});
 expect(staleBack()).toBeNull();await act(async()=>staleSend(d,"旧点击"));expect(api.createAssistantPhoneTask).not.toHaveBeenCalled();expect(hook.result.current.requests.draft).toBe("");
 hook.rerender({id:"assistant-a",surface:"super-assistant"});await waitFor(()=>expect(hook.result.current.flow.configuration.state).toBe("configured"));
 act(()=>hook.result.current.requests.setDraft("新登录的草稿"));expect(hook.result.current.requests.draft).toBe("新登录的草稿");
});
it("a configured read is not execution success when dispatch returns the actual model-unavailable failure",async()=>{
 vi.mocked(api.createAssistantPhoneTask).mockResolvedValue({ok:true,created:true,task:failed} as never);
 vi.mocked(api.getAssistantPhoneTasks).mockResolvedValue([{...failed,inbox_item_id:"",delivery_pending:false,delivery_retired:false}]);render(<Harness/>);await screen.findByText("默认模型已配置：synthetic");fireEvent.click(await screen.findByRole("radio"));
 fireEvent.change(screen.getByRole("textbox"),{target:{value:"开始前配置已失效"}});fireEvent.click(screen.getByRole("button",{name:"从电脑发起任务"}));
 await waitFor(()=>expect(api.createAssistantPhoneTask).toHaveBeenCalledTimes(1));expect((await screen.findAllByText("失败")).length).toBeGreaterThan(0);expect(screen.queryByText("已完成")).toBeNull();expect(api.cancelTask).not.toHaveBeenCalled();
});
it.each([{...failed,session_navigation:undefined,assistant_task:undefined},{...failed,failure_kind:"different"},{...failed,state:"answered"}])("does not infer recovery from error text or ordinary tasks",task=>{
 render(<AssistantTaskDetail task={task} onCancel={vi.fn()} onConfigureModel={vi.fn()} onPrepareTask={vi.fn()}/>);expect(screen.queryByRole("button",{name:"配置模型"})).toBeNull();expect(screen.queryByRole("button",{name:"用此需求准备新任务"})).toBeNull();
});
