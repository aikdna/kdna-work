import {useCallback,useLayoutEffect,useRef} from "react";
import {act,cleanup,fireEvent,render,screen} from "@testing-library/react";
import {afterEach,beforeEach,describe,expect,it,vi} from "vitest";
import {useConversationReading} from "./useConversationReading";

type Controller=ReturnType<typeof useConversationReading>;
let controller:Controller;
class TestResizeObserver{
  static instances:TestResizeObserver[]=[];
  target?:Element;active=true;
  constructor(private callback:ResizeObserverCallback){TestResizeObserver.instances.push(this);}
  observe(target:Element){this.target=target;}
  unobserve(){this.target=undefined;}
  disconnect(){this.active=false;}
  deliver(){this.callback([],this as unknown as ResizeObserver);}
}
beforeEach(()=>{TestResizeObserver.instances=[];vi.stubGlobal("ResizeObserver",TestResizeObserver);});
function resizePort(){
  const observer=[...TestResizeObserver.instances].reverse().find(row=>row.active&&row.target===port());
  expect(observer).toBeTruthy();act(()=>observer!.deliver());
}
type ContentGate={source:string;started:(release:()=>void)=>void};
function PendingContent({account,sid,gate}:{account:string;sid:string;gate:ContentGate}){
  useLayoutEffect(()=>{
    const release=controller.deferContent(account,sid,gate.source);gate.started(release);return release;
  },[account,sid,gate]);
  return null;
}
type Props={content?:ContentGate;sid?:string;account?:string;visible?:boolean;height?:number;viewport?:number;revision?:number;position?:number;ready?:boolean};
function Harness({sid="A",account="owner",visible=true,height=1200,viewport=200,revision=0,position,ready=true,content}:Props){
  const ref=useRef<HTMLDivElement|null>(null);
  const attach=useCallback((element:HTMLDivElement|null)=>{
    ref.current=element;
    if(!element)return;
    let top=0;
    const maximum=()=>Math.max(0,Number(element.dataset.height)-Number(element.dataset.viewport));
    Object.defineProperties(element,{
      clientHeight:{configurable:true,get:()=>element.dataset.visible==="true"?Number(element.dataset.viewport):0},
      scrollHeight:{configurable:true,get:()=>element.dataset.visible==="true"?Number(element.dataset.height):0},
      scrollTop:{configurable:true,get:()=>element.dataset.visible==="true"?Math.min(top,maximum()):0,
        set:(value:number)=>{top=Math.max(0,Math.min(value,maximum()));}},
    });
    element.getClientRects=()=>element.dataset.visible==="true"?[{width:600,height:200}] as unknown as DOMRectList:[] as unknown as DOMRectList;
    element.scrollTo=((options:ScrollToOptions)=>{element.scrollTop=options.top??0;}) as typeof element.scrollTo;
  },[]);
  controller=useConversationReading({account,sessionId:sid,visible,ready,scrollRef:ref,items:`${sid}:${height}:${revision}`,streaming:"",explicitPosition:position});
  return <><div ref={attach} data-testid="scroll" data-visible={visible} data-height={height} data-viewport={viewport} onScroll={controller.handleScroll} onWheel={controller.handleWheel} onKeyDown={controller.handleKeyDown} onTouchStart={controller.handleTouchStart} onTouchMove={controller.handleTouchMove}><textarea aria-label="local draft"/><div data-testid="nested-scroll" style={{overflowY:"auto"}}/>{content&&<PendingContent account={account} sid={sid} gate={content}/>}</div><output>{String(controller.following)}</output></>;
}
const port=()=>screen.getByTestId("scroll");
function readAt(top:number){port().scrollTop=top;fireEvent.scroll(port());}
afterEach(()=>{cleanup();vi.unstubAllGlobals();});

describe("shared conversation reading positions",()=>{
  it("captures A before replacing the shared port and restores only after A history is hydrated",()=>{
    const view=render(<Harness/>);
    expect(port().scrollTop).toBe(1000);
    readAt(340);
    let b:ReturnType<Controller["beginHistory"]>;
    act(()=>{b=controller.beginHistory("B");});
    view.rerender(<Harness sid="B" height={200}/>);
    fireEvent.scroll(port()); // transient empty history must not become B's saved position
    act(()=>{controller.finishHistory(b!);view.rerender(<Harness sid="B" height={1500}/>);});
    expect(port().scrollTop).toBe(1300);
    readAt(120);
    let a:ReturnType<Controller["beginHistory"]>;
    act(()=>{a=controller.beginHistory("A");});
    view.rerender(<Harness height={200}/>);
    expect(port().scrollTop).toBe(0);
    act(()=>{controller.finishHistory(a!);view.rerender(<Harness height={1700}/>);});
    expect(port().scrollTop).toBe(340);
    expect(screen.getByText("false")).toBeTruthy();
    view.rerender(<Harness height={2100} revision={1}/>);
    expect(port().scrollTop).toBe(340); // appended work never steals a restored reading position
  });

  it("waits for the selected member's history even before its selectSession effect starts",()=>{
    const view=render(<Harness/>);readAt(310);
    view.rerender(<Harness sid="member" ready={false} height={200}/>);
    fireEvent.scroll(port());
    view.rerender(<Harness sid="member" ready height={1400}/>);
    expect(port().scrollTop).toBe(1200);
    readAt(440);
    view.rerender(<Harness/>);
    expect(port().scrollTop).toBe(310);
    view.rerender(<Harness sid="member" ready={false} height={200}/>);
    view.rerender(<Harness sid="member" ready height={1600}/>);
    expect(port().scrollTop).toBe(440);
  });

  it("lets an ordered snapshot finish hydration once without an older HTTP read undoing later user scrolling",()=>{
    const view=render(<Harness/>);readAt(250);
    let ticket:ReturnType<Controller["beginHistory"]>;
    act(()=>{ticket=controller.beginHistory("A");});
    view.rerender(<Harness height={200}/>);
    act(()=>{controller.snapshotReady("owner","A");view.rerender(<Harness height={1400}/>);});
    expect(port().scrollTop).toBe(250);
    readAt(410);
    act(()=>{controller.finishHistory(ticket!);});
    view.rerender(<Harness height={1600} revision={1}/>);
    expect(port().scrollTop).toBe(410);
  });

  it("keeps explicit execution positioning ahead of stable conversation hydration",()=>{
    const view=render(<Harness/>);readAt(330);
    let ticket:ReturnType<Controller["beginHistory"]>;
    act(()=>{ticket=controller.beginHistory("member-conversation");});
    view.rerender(<Harness sid="member-conversation" position={8} height={1600}/>);
    port().scrollTop=620; // the original attempt component performs its own source-specific jump
    act(()=>{controller.finishHistory(ticket!);});
    expect(port().scrollTop).toBe(620);
    view.rerender(<Harness sid="member-conversation" position={8} height={1900} revision={1}/>);
    expect(port().scrollTop).toBe(620);
    expect(screen.getByText("false")).toBeTruthy();
    // No native/user scroll event occurs after the explicit jump. Ready must still
    // retain it before maximize makes the port zero-sized.
    view.rerender(<Harness sid="member-conversation" visible={false} position={8} height={1900}/>);
    view.rerender(<Harness sid="member-conversation" position={8} height={1900}/>);
    expect(port().scrollTop).toBe(620);
  });

  it("ignores zero-size scroll events while maximized and restores the visible position",()=>{
    const view=render(<Harness/>);readAt(370);
    view.rerender(<Harness visible={false}/>);
    fireEvent.scroll(port());expect(port().scrollTop).toBe(0);
    view.rerender(<Harness visible={false} height={1900} revision={1}/>);
    view.rerender(<Harness height={1900} revision={1}/>);
    expect(port().scrollTop).toBe(370);
  });

  it("separates the same SID across accounts and discards old hydration after sign-out",()=>{
    const view=render(<Harness/>);readAt(270);
    let old:ReturnType<Controller["beginHistory"]>;
    act(()=>{old=controller.beginHistory("A");});
    view.rerender(<Harness account="other" height={1500}/>);
    expect(port().scrollTop).toBe(1300);
    readAt(180);
    act(()=>{controller.finishHistory(old!);});
    expect(port().scrollTop).toBe(180);
    act(()=>{controller.clear();});
    view.rerender(<Harness account="other" height={1500} revision={1}/>);
    expect(port().scrollTop).toBe(1300);
    view.rerender(<Harness account="owner"/>);
    expect(port().scrollTop).toBe(1000);
  });

  it("does not let A's late read finish B's pending history",()=>{
    const view=render(<Harness/>);readAt(200);
    let a:ReturnType<Controller["beginHistory"]>,b:ReturnType<Controller["beginHistory"]>;
    act(()=>{a=controller.beginHistory("A");b=controller.beginHistory("B");});
    view.rerender(<Harness sid="B" height={200}/>);
    act(()=>{controller.finishHistory(a!);});
    view.rerender(<Harness sid="B" height={1300}/>);
    expect(port().scrollTop).toBe(200);
    act(()=>{controller.finishHistory(b!);});
    expect(port().scrollTop).toBe(1100);
  });

  it("waits for expanded attempt content registered before the parent's restoration layout",()=>{
    const view=render(<Harness height={3200}/>);readAt(1800);
    act(()=>controller.capture());view.rerender(<Harness sid="B" height={500}/>);
    let release!:()=>void;
    const content={source:"p#member#task#1",started:(finish:()=>void)=>{release=finish;}};
    view.rerender(<Harness height={200} content={content}/>);
    port().scrollTop=0;fireEvent.scroll(port()); // stable history is ready but expanded attempt is still short
    expect(port().scrollTop).toBe(0);
    view.rerender(<Harness height={4000} content={content}/>);
    expect(port().scrollTop).toBe(0);
    act(()=>release());
    expect(port().scrollTop).toBe(1800);
    view.rerender(<Harness height={4500} content={content} revision={1}/>);
    expect(port().scrollTop).toBe(1800);
  });

  it("does not let a retired read of the same source or another account release the current wait",()=>{
    const view=render(<Harness/>);readAt(380);act(()=>controller.capture());
    view.rerender(<Harness sid="B" height={500}/>);
    let old!:()=>void,next!:()=>void;
    const content={source:"p#member#task#1",started:(finish:()=>void)=>{old=finish;}};
    view.rerender(<Harness height={200} content={content}/>);
    port().scrollTop=0;fireEvent.scroll(port());
    act(()=>{
      next=controller.deferContent("owner","A",content.source);
      controller.deferContent("other","A",content.source)();
      old();
    });
    view.rerender(<Harness height={1600} content={content}/>);
    expect(port().scrollTop).toBe(0);
    act(()=>next());expect(port().scrollTop).toBe(380);
  });

  it("honors an upward wheel while expanded content is pending instead of following its late bottom",()=>{
    const view=render(<Harness height={3200}/>);expect(port().scrollTop).toBe(3000);
    let release!:()=>void;act(()=>{release=controller.deferContent("owner","A","expanded-attempt");});
    fireEvent.wheel(port(),{deltaY:-620});readAt(2380);
    expect(screen.getByText("false")).toBeTruthy();
    view.rerender(<Harness height={4200}/>);act(()=>release());
    expect(port().scrollTop).toBe(2380);
    view.rerender(<Harness height={4500} revision={1}/>);expect(port().scrollTop).toBe(2380);
  });

  it.each(["keyboard","touch"])("honors explicit %s reading while expanded content is pending",gesture=>{
    const view=render(<Harness height={3200}/>);
    let release!:()=>void;act(()=>{release=controller.deferContent("owner","A","expanded-attempt");});
    if(gesture==="keyboard")fireEvent.keyDown(port(),{key:"PageUp"});
    else{fireEvent.touchStart(port(),{touches:[{clientY:200}]});fireEvent.touchMove(port(),{touches:[{clientY:500}]});}
    readAt(2200);act(()=>{view.rerender(<Harness height={4200}/>);release();});
    expect(port().scrollTop).toBe(2200);expect(screen.getByText("false")).toBeTruthy();
  });

  it.each(["editor key","nested wheel","horizontal wheel"])("does not mistake %s for scrolling the pending main history",gesture=>{
    const view=render(<Harness height={3200}/>);readAt(1800);act(()=>controller.capture());
    view.rerender(<Harness sid="B" height={500}/>);
    let release!:()=>void;const content={source:"expanded-attempt",started:(finish:()=>void)=>{release=finish;}};
    view.rerender(<Harness height={1200} content={content}/>);
    if(gesture==="editor key")fireEvent.keyDown(screen.getByRole("textbox",{name:"local draft"}),{key:"PageUp"});
    else if(gesture==="nested wheel"){
      const nested=screen.getByTestId("nested-scroll");
      Object.defineProperties(nested,{scrollHeight:{value:900},clientHeight:{value:200},scrollTop:{value:300,writable:true}});
      fireEvent.wheel(nested,{deltaY:-100});
    }else fireEvent.wheel(port(),{deltaX:100,deltaY:0});
    // A plain scroll event from the pending layout is still not a user gesture.
    readAt(100);view.rerender(<Harness height={4000} content={content}/>);act(()=>release());
    expect(port().scrollTop).toBe(1800);
  });

  it("does not turn a later short-DOM clamp into manual reading after a genuine gesture",()=>{
    const view=render(<Harness height={3200}/>);
    let release!:()=>void;act(()=>{release=controller.deferContent("owner","A","expanded-attempt");});
    fireEvent.wheel(port(),{deltaY:-620});readAt(2380);
    view.rerender(<Harness height={200}/>);readAt(0);
    view.rerender(<Harness height={4200}/>);act(()=>release());
    expect(port().scrollTop).toBe(2380);
  });

  it("keeps following when only the input/status viewport height changes",()=>{
    const view=render(<Harness/>);expect(port().scrollTop).toBe(1000);
    view.rerender(<Harness viewport={110}/>);
    // No items/history dependency changes: only the existing port's resize can fill this gap.
    expect(port().scrollTop).toBe(1000);resizePort();expect(port().scrollTop).toBe(1090);
    view.rerender(<Harness viewport={260}/>);resizePort();expect(port().scrollTop).toBe(940);
    expect(screen.getByText("true")).toBeTruthy();
  });

  it("does not move a reader or explicit record target when the input viewport changes",()=>{
    const view=render(<Harness/>);readAt(330);
    view.rerender(<Harness viewport={110}/>);resizePort();expect(port().scrollTop).toBe(330);
    view.rerender(<Harness viewport={110} position={9}/>);port().scrollTop=450;
    view.rerender(<Harness viewport={260} position={9}/>);resizePort();expect(port().scrollTop).toBe(450);
    expect(screen.getByText("false")).toBeTruthy();
  });

  it.each(["history","expanded content"])("does not follow a resized viewport while %s is still pending",pending=>{
    const view=render(<Harness/>);
    let finish!:()=>void;
    act(()=>{
      if(pending==="history"){const ticket=controller.beginHistory("A");finish=()=>controller.finishHistory(ticket);}
      else finish=controller.deferContent("owner","A","pending-attempt");
    });
    view.rerender(<Harness viewport={110}/>);resizePort();expect(port().scrollTop).toBe(1000);
    act(()=>finish());expect(port().scrollTop).toBe(1090);
  });

  it("rejects hidden, retired-account and unrestored resize callbacks",()=>{
    const view=render(<Harness/>);
    const old=[...TestResizeObserver.instances].reverse().find(row=>row.active)!;
    view.rerender(<Harness account="other"/>);expect(old.active).toBe(false);
    port().dataset.viewport="110";
    act(()=>old.deliver());expect(port().scrollTop).toBe(1000);
    resizePort();expect(port().scrollTop).toBe(1090);
    view.rerender(<Harness account="other" visible={false} viewport={110}/>);resizePort();expect(port().scrollTop).toBe(0);
    view.rerender(<Harness account="other" viewport={110}/>);resizePort();expect(port().scrollTop).toBe(1090);
    act(()=>controller.clear());port().dataset.viewport="80";resizePort();expect(port().scrollTop).toBe(1090);
    const current=[...TestResizeObserver.instances].reverse().find(row=>row.active)!;view.unmount();expect(current.active).toBe(false);
  });

  it("follows the first hydrated history only after the real scroll port becomes visible",()=>{
    const view=render(<Harness visible={false} height={3200}/>);
    expect(port().scrollTop).toBe(0);
    view.rerender(<Harness height={3200}/>);
    expect(port().scrollTop).toBe(3000);
  });

  it("follows first visits and explicit sending/latest, while preserving a user's later scroll",()=>{
    const view=render(<Harness/>);expect(port().scrollTop).toBe(1000);
    readAt(160);
    act(()=>{controller.followLatest();});
    expect(port().scrollTop).toBe(1000);
    view.rerender(<Harness height={1700} revision={1}/>);
    expect(port().scrollTop).toBe(1500);
    fireEvent.scroll(port()); // native scrollTo emits the landed scroll event before the next gesture
    readAt(400);
    view.rerender(<Harness height={1900} revision={2}/>);
    expect(port().scrollTop).toBe(400);
  });
});
