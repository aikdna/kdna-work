import { StrictMode } from "react";
import { conversationVoiceOwner } from "../dictationDraft";
// §37 voice input — the composer's side of the contract, driven through a mocked
// __TAURI__ global (the mic is native-only; the browser build renders no mic at all).
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Composer } from "./Composer";
import { initI18n } from "../i18n";

initI18n();

const OWNER=conversationVoiceOwner("","A");
const READY = {
  owner:null as string|null, phase:"idle",
  recording: false,
  model_installed: true,
  model_verified: true,
  test_passed: true,
  download_in_progress: false,
  model_name: "Whisper Base English (local)",
  model_bytes: 147964211,
  supported: true,
  device_summary: "macOS 15 · Apple Silicon",
  compatibility_reason: null,
};
const NOT_READY = { ...READY, model_verified: false, test_passed: false };
const RECORDING = { ...READY, recording: true, owner:OWNER,phase:"recording" };
const FINISHED={...READY,owner:OWNER,phase:"ready"};
let nativeStatus: any;

let invoke: ReturnType<typeof vi.fn>;

const props = (extra: Partial<Parameters<typeof Composer>[0]> = {}) => ({
  sessionId:"A",
  mode: "interactive",
  model: "gpt-5.6-sol",
  running: false,
  connected: true,
  onSend: vi.fn(),
  onInterrupt: vi.fn(),
  onModeChange: vi.fn(),
  onModelChange: vi.fn(),
  ...extra,
});

beforeEach(() => {
  nativeStatus=READY;
  invoke = vi.fn(async (cmd: string) => {
    if (cmd === "get_dictation_status") return nativeStatus;
    if (cmd === "start_dictation") return nativeStatus=RECORDING;
    if (cmd === "stop_dictation") return nativeStatus=FINISHED;
    if (cmd === "dictation_result") return {id:1,text:"hello from the mic",error:null};
    if (cmd === "acknowledge_dictation_result" || cmd === "cancel_dictation")nativeStatus=READY;
    return null;
  });
  (globalThis as any).__TAURI__ = { core: { invoke }, event: { listen: async () => () => {} } };
});

afterEach(() => {
  cleanup();
  delete (globalThis as any).__TAURI__;
});

describe("Composer voice input (§37)", () => {
  // Step 5 (D16): starting a recording moved behind the composer's 更多 button (the owner's read
  // was that a standing mic beside Send is clutter). Stopping stays inline — a live recording must
  // never be behind a menu.
  const openMore = () => fireEvent.click(screen.getByTestId("composer-more"));

  it("renders no mic at all outside the desktop app", () => {
    delete (globalThis as any).__TAURI__;
    render(<Composer {...props()} />);
    openMore();
    expect(screen.queryByTestId("composer-more-voice")).toBeNull();
    expect(screen.queryByLabelText(/dictation|Voice Input/)).toBeNull();
  });

  it("not ready → muted mic deep-links to Settings instead of recording", async () => {
    invoke.mockImplementation(async (cmd: string) =>
      cmd === "get_dictation_status" ? NOT_READY : null,
    );
    const onConfigureVoiceInput = vi.fn();
    render(<Composer {...props({ onConfigureVoiceInput })} />);

    openMore();
    const mic = await screen.findByLabelText("在设置中配置语音输入");
    expect(mic.getAttribute("aria-disabled")).toBe("true");
    fireEvent.click(mic);
    await waitFor(() => expect(onConfigureVoiceInput).toHaveBeenCalled());
    expect(invoke).not.toHaveBeenCalledWith("start_dictation", undefined);
  });

  it("ready → record shows the waveform and protects Send; stop inserts an editable draft", async () => {
    render(<Composer {...props()} />);

    openMore();
    fireEvent.click(await screen.findByLabelText("开始语音输入"));
    const stop = await screen.findByLabelText("停止语音输入");
    expect(document.querySelector(".voice-wave-bars")).toBeTruthy();
    expect(screen.getByLabelText("发送").hasAttribute("disabled")).toBe(true);

    fireEvent.click(stop);
    await waitFor(() => expect(screen.queryByLabelText("停止语音输入")).toBeNull());
    const box = screen.getByRole<HTMLTextAreaElement>("textbox");
    await waitFor(()=>expect(box.value).toBe("hello from the mic")); // a DRAFT — nothing auto-sent
    expect(document.querySelector(".voice-wave-bars")).toBeNull();
    // …and the door is a menu item again, not a standing button.
    openMore();
    await screen.findByLabelText("开始语音输入");
  });

  it("a start failure surfaces the error and never wedges the mic", async () => {
    invoke.mockImplementation(async (cmd: string) => {
      if (cmd === "get_dictation_status") return READY;
      if (cmd === "start_dictation") throw new Error("No microphone is available.");
      return null;
    });
    render(<Composer {...props()} />);

    openMore();
    fireEvent.click(await screen.findByLabelText("开始语音输入"));
    expect((await screen.findByRole("alert")).textContent).toContain("No microphone is available.");
    openMore();
    expect(screen.getByLabelText("开始语音输入").hasAttribute("disabled")).toBe(false);
  });
});


describe("dictation ownership",()=>{
  it("never exposes another conversation's recording as this composer's Stop",async()=>{
    invoke.mockImplementation(async(cmd:string)=>cmd==="get_dictation_status"?{...RECORDING,owner:OWNER,phase:"recording"}:null);
    render(<Composer {...props({sessionId:"B"})}/>);
    await waitFor(()=>expect(invoke).toHaveBeenCalledWith("get_dictation_status",undefined));
    expect(screen.queryByLabelText("停止语音输入")).toBeNull();
    fireEvent.keyDown(window,{key:"Escape"});
    expect(invoke.mock.calls.some(([cmd])=>cmd==="cancel_dictation")).toBe(false);
  });
});


describe("voice result handoff",()=>{
  it("retains A's recording on unmount and B cannot cancel or start over it",async()=>{
    nativeStatus=RECORDING;
    const view=render(<Composer {...props()}/>);
    await screen.findByLabelText("停止语音输入");view.unmount();
    render(<Composer {...props({sessionId:"B"})}/>);
    await screen.findByTestId("dictation-other-owner");
    fireEvent.keyDown(window,{key:"Escape"});
    fireEvent.click(screen.getByTestId("composer-more"));
    expect(screen.getByTestId("composer-more-voice").hasAttribute("disabled")).toBe(true);
    expect(invoke.mock.calls.some(([cmd])=>["start_dictation","stop_dictation","cancel_dictation"].includes(cmd))).toBe(false);
  });
  it("does not claim an ownerless legacy recording",async()=>{
    nativeStatus={...RECORDING,owner:null};render(<Composer {...props()}/>);
    await screen.findByTestId("dictation-other-owner");
    expect(screen.queryByLabelText("停止语音输入")).toBeNull();
    fireEvent.keyDown(window,{key:"Escape"});
    expect(invoke.mock.calls.some(([cmd])=>cmd==="cancel_dictation")).toBe(false);
  });
  it("keeps transcribing locked after remount and recovers the result only into A",async()=>{
    nativeStatus={...FINISHED,phase:"transcribing"};
    const view=render(<Composer {...props({sessionId:"B"})}/>);
    await screen.findByTestId("dictation-other-owner");
    expect(invoke.mock.calls.some(([cmd])=>cmd==="dictation_result")).toBe(false);
    view.unmount();nativeStatus=FINISHED;
    render(<Composer {...props()}/>);
    await waitFor(()=>expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("hello from the mic"));
    expect(invoke).toHaveBeenCalledWith("dictation_result",{owner:OWNER});
    expect(invoke).toHaveBeenCalledWith("acknowledge_dictation_result",{owner:OWNER,id:1});
  });
  it("a claim resolving after A unmounts updates only A's retained draft",async()=>{
    let resolve!:(result:any)=>void;const claim=new Promise(done=>{resolve=done;});
    const base=invoke.getMockImplementation()!;invoke.mockImplementation((cmd:string,args:any)=>cmd==="dictation_result"?claim:base(cmd,args));
    nativeStatus=FINISHED;
    const a={current:{text:"A draft",attachments:[]}},b={current:{text:"B draft",attachments:[]}};
    const view=render(<Composer {...props({retainedDraft:a})}/>);
    await waitFor(()=>expect(invoke).toHaveBeenCalledWith("dictation_result",{owner:OWNER}));view.unmount();
    render(<Composer {...props({sessionId:"B",retainedDraft:b})}/>);
    await act(async()=>{resolve({id:9,text:"A speech",error:null});});
    expect(a.current.text).toBe("A draft A speech");expect(b.current.text).toBe("B draft");
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("B draft");
  });
  it("StrictMode and an acknowledgement retry cannot duplicate the draft",async()=>{
    nativeStatus=FINISHED;
    let fails=true;const base=invoke.getMockImplementation()!;
    invoke.mockImplementation(async(cmd:string,args:any)=>{if(cmd==="acknowledge_dictation_result"&&fails){fails=false;throw Error("temporary");}return base(cmd,args);});
    const draft={current:{text:"before",attachments:[]}};
    const view=render(<StrictMode><Composer {...props({retainedDraft:draft})}/></StrictMode>);
    await waitFor(()=>expect(draft.current.text).toBe("before hello from the mic"));view.unmount();
    render(<StrictMode><Composer {...props({retainedDraft:draft})}/></StrictMode>);
    await waitFor(()=>expect(nativeStatus).toBe(READY));
    expect(draft.current.text).toBe("before hello from the mic");
  });
});

it("a late A1 claim updates the remounted A2 input before A2's redundant read fails",async()=>{
  let finishFirst!:(result:any)=>void,rejectSecond!:(error:Error)=>void;
  const first=new Promise(done=>{finishFirst=done;});
  const second=new Promise((_done,fail)=>{rejectSecond=fail;});
  let reads=0;const base=invoke.getMockImplementation()!;
  invoke.mockImplementation((cmd:string,args:any)=>cmd==="dictation_result"?(++reads===1?first:second):base(cmd,args));
  nativeStatus=FINISHED;
  const draft={current:{text:"A original",attachments:[]}};
  const firstView=render(<Composer {...props({retainedDraft:draft})}/>);
  await waitFor(()=>expect(reads).toBe(1));firstView.unmount();
  render(<Composer {...props({retainedDraft:draft})}/>);
  await waitFor(()=>expect(reads).toBe(2));
  await act(async()=>{finishFirst({id:10,text:"retained speech",error:null});});
  await act(async()=>{rejectSecond(new Error("already acknowledged"));});
  expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("A original retained speech");
  expect(screen.queryByRole("alert")).toBeNull();
  fireEvent.change(screen.getByRole("textbox"),{target:{value:"A original retained speech edited"}});
  expect(draft.current.text).toBe("A original retained speech edited");
});

it("binding a member's first real session preserves their editable draft and attachment",async()=>{
  const retained={current:{text:"first member message",attachments:[{kind:"text" as const,name:"notes.txt",text:"material"}]}};
  const view=render(<Composer {...props({sessionId:"",draftIdentity:"account/p/A",retainedDraft:retained,connected:false})}/>);
  fireEvent.change(screen.getByRole("textbox"),{target:{value:"edited before connected"}});
  view.rerender(<Composer {...props({sessionId:"p#A#conversation",draftIdentity:"account/p/A",retainedDraft:retained,connected:true})}/>);
  expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("edited before connected");
  expect(retained.current.attachments).toHaveLength(1);
  expect(screen.getByText("notes.txt")).toBeTruthy();
});
