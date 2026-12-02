import {afterEach,beforeEach,expect,it,vi} from "vitest";
import {cleanup,fireEvent,render,screen,waitFor} from "@testing-library/react";
import {SettingsView} from "./SettingsView";
import i18n,{initI18n} from "../i18n";
import {VOICE_TEST_OWNER,conversationVoiceOwner} from "../dictationDraft";
initI18n();
const ready={recording:false,owner:null as string|null,phase:"idle",supported:true,model_verified:true,model_installed:true,test_passed:true,model_name:"local",model_bytes:1,download_in_progress:false,device_summary:"local",compatibility_reason:null};
let invoke:ReturnType<typeof vi.fn>,status:any;
beforeEach(()=>{
  status=ready;
  invoke=vi.fn(async(cmd:string)=>{
    if(cmd==="get_dictation_status")return status;
    if(cmd==="start_dictation")return status={...ready,recording:true,owner:VOICE_TEST_OWNER,phase:"recording"};
    if(cmd==="stop_dictation")return status={...ready,owner:VOICE_TEST_OWNER,phase:"ready"};
    if(cmd==="dictation_result")return{id:8,text:"test words",error:null};
    if(cmd==="mark_dictation_test_passed")return status;
    if(cmd==="acknowledge_dictation_result")status=ready;
    return null;
  });
  vi.stubGlobal("__TAURI__",{core:{invoke},event:{listen:async()=>()=>{}}});
  vi.stubGlobal("fetch",vi.fn(async()=>({ok:true,json:async()=>({})})));
});
afterEach(()=>{cleanup();vi.unstubAllGlobals();vi.restoreAllMocks();});
it("microphone test cannot stop a conversation's live recording",async()=>{
  status={...ready,recording:true,owner:conversationVoiceOwner("","A"),phase:"recording"};
  render(<SettingsView initialTab="voice"/>);
  await screen.findByText(i18n.t("shell.voiceInUse"));
  const button=screen.getByRole("button",{name:i18n.t("shell.voiceTestAgain")});
  expect(button.hasAttribute("disabled")).toBe(true);fireEvent.click(button);
  expect(invoke.mock.calls.some(([cmd])=>cmd==="stop_dictation")).toBe(false);
});
it("Settings uses its own owner and acknowledges only its own completed test",async()=>{
  render(<SettingsView initialTab="voice"/>);
  fireEvent.click(await screen.findByRole("button",{name:i18n.t("shell.voiceTestAgain")}));
  fireEvent.click(await screen.findByRole("button",{name:i18n.t("shell.voiceStopCheck")}));
  await screen.findByText("“test words”");
  await waitFor(()=>expect(invoke).toHaveBeenCalledWith("acknowledge_dictation_result",{owner:VOICE_TEST_OWNER,id:8}));
  expect(invoke).toHaveBeenCalledWith("start_dictation",{owner:VOICE_TEST_OWNER});
  expect(invoke).toHaveBeenCalledWith("stop_dictation",{owner:VOICE_TEST_OWNER});
  expect(invoke).toHaveBeenCalledWith("mark_dictation_test_passed",{owner:VOICE_TEST_OWNER,id:8});
});
