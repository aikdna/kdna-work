import {useCallback,useLayoutEffect,useRef,useState,type RefObject,type WheelEvent,type KeyboardEvent,type TouchEvent} from "react";

type Position={top:number;following:boolean};
type HistoryRead={account:string;sessionId:string;generation:number;ready:boolean};
type ManualScroll={key:string;direction:number;top:number;height:number;viewport:number};
type Options={account:string;sessionId:string;visible:boolean;ready?:boolean;scrollRef:RefObject<HTMLDivElement>;
  items:unknown;streaming:string;explicitPosition?:number};

/** In-memory reading intent for the existing shared scroll port, never a second route. */
export function useConversationReading(options:Options){
  const latest=useRef(options);latest.current=options;
  const memory=useRef({account:options.account,positions:new Map<string,Position>()});
  const history=useRef<HistoryRead|null>(null),generation=useRef(0);
  const contentReads=useRef(new Map<string,{owner:string}>());
  const committed=useRef<{key:string;restored:boolean;intent?:number}|null>(null);
  const autoScrolling=useRef(false),lastTop=useRef(0),atBottom=useRef(true);
  const manualScroll=useRef<ManualScroll|null>(null),touchY=useRef<number|null>(null);
  const [following,setFollowing]=useState(true),[historyRevision,setHistoryRevision]=useState(0);
  if(memory.current.account!==options.account){
    memory.current={account:options.account,positions:new Map()};
    history.current=null;contentReads.current.clear();++generation.current;committed.current=null;
    autoScrolling.current=false;manualScroll.current=null;touchY.current=null;
  }
  const keyOf=(account:string,sid:string)=>JSON.stringify([account,sid]);
  const current=()=>{
    const value=latest.current,element=value.scrollRef.current;
    const key=keyOf(value.account,value.sessionId),load=history.current;
    const ready=value.ready!==false&&(!load||load.account!==value.account||load.sessionId!==value.sessionId||load.ready)
      &&![...contentReads.current.values()].some(read=>read.owner===key);
    return {value,element,key,ready,visible:!!value.sessionId&&value.visible&&!!element&&element.clientHeight>0&&element.getClientRects().length>0};
  };
  const capture=useCallback(()=>{
    const state=current();
    const manual=manualScroll.current,el=state.element;
    const manualRange=manual?.key===state.key&&el?.scrollHeight===manual.height&&el?.clientHeight===manual.viewport;
    if(!state.visible||(!state.ready&&!manualRange)||committed.current?.key!==state.key||!committed.current.restored)return;
    memory.current.positions.set(state.key,{top:state.element!.scrollTop,following:atBottom.current});
  },[]);
  const clear=useCallback(()=>{
    memory.current.positions.clear();history.current=null;contentReads.current.clear();++generation.current;committed.current=null;
    autoScrolling.current=false;manualScroll.current=null;touchY.current=null;atBottom.current=true;setFollowing(true);
  },[]);
  // Called before selectSession replaces the shared DOM. The ticket is only a hydration
  // marker: existing HTTP/WS ownership gates remain responsible for the actual messages.
  const beginHistory=useCallback((sessionId:string):HistoryRead=>{
    capture();manualScroll.current=null;
    const ticket={account:latest.current.account,sessionId,generation:++generation.current,ready:false};
    history.current=ticket;
    if(committed.current?.key===keyOf(ticket.account,sessionId)&&latest.current.explicitPosition===undefined)committed.current.restored=false;
    setHistoryRevision(value=>value+1);
    return ticket;
  },[capture]);
  const finishHistory=useCallback((ticket:HistoryRead)=>{
    if(ticket.account!==latest.current.account||history.current!==ticket||ticket.generation!==generation.current)return;
    history.current={...ticket,ready:true};setHistoryRevision(value=>value+1);
  },[]);
  const snapshotReady=useCallback((account:string,sessionId:string)=>{
    const load=history.current;
    if(account!==latest.current.account||sessionId!==latest.current.sessionId)return;
    if(load&&load.account===account&&load.sessionId===sessionId){
      // An ordered ready snapshot wins over the earlier HTTP read. Reconnect snapshots
      // update content without scheduling a second restoration of an already visible view.
      history.current={...load,generation:++generation.current,ready:true};
      setHistoryRevision(value=>value+1);
    }
  },[]);
  // Expanded task records join the same scroll port. Register in the child's layout effect,
  // before this hook can restore against a short loading DOM. Only the first visible read
  // participates; regular live refreshes never hold an already restored reader.
  const deferContent=useCallback((account:string,sessionId:string,source:string)=>{
    const state=current();
    if(account!==state.value.account||sessionId!==state.value.sessionId)return ()=>{};
    const key=JSON.stringify([account,sessionId,source]),ticket={owner:state.key};
    contentReads.current.set(key,ticket);
    return ()=>{
      if(contentReads.current.get(key)!==ticket)return;
      contentReads.current.delete(key);setHistoryRevision(value=>value+1);
    };
  },[]);
  const holdPosition=useCallback(()=>{
    autoScrolling.current=false;manualScroll.current=null;atBottom.current=false;setFollowing(false);
    capture();
  },[capture]);
  const followLatest=useCallback(()=>{
    const state=current();manualScroll.current=null;atBottom.current=true;setFollowing(true);
    if(!state.visible)return;
    const load=history.current;
    if(load&&load.account===state.value.account&&load.sessionId===state.value.sessionId&&!load.ready){
      history.current={...load,generation:++generation.current,ready:true};setHistoryRevision(value=>value+1);
    }
    autoScrolling.current=true;
    state.element!.scrollTo({top:state.element!.scrollHeight,behavior:"smooth"});
    if(committed.current?.key===state.key){
      committed.current.restored=true;
      memory.current.positions.set(state.key,{top:state.element!.scrollTop,following:true});
    }
  },[]);
  // Scroll events alone cannot distinguish a user from a short loading DOM clamping
  // scrollTop. Only a gesture that can reach this port may supersede pending restoration.
  const noteScrollIntent=useCallback((target:EventTarget|null,direction:number)=>{
    const state=current(),el=state.element;
    if(!state.visible||state.ready||!el||!direction||committed.current?.key!==state.key)return;
    const canMove=(node:Element)=>direction<0?node.scrollTop>0:node.scrollHeight-node.clientHeight-node.scrollTop>1;
    for(let node=target instanceof Element?target:null;node&&node!==el;node=node.parentElement){
      const css=getComputedStyle(node);
      if(/auto|scroll/.test(css.overflowY)&&node.scrollHeight>node.clientHeight&&
        (canMove(node)||/contain|none/.test(css.overscrollBehaviorY)))return;
    }
    if(!canMove(el))return;
    manualScroll.current={key:state.key,direction,top:el.scrollTop,height:el.scrollHeight,viewport:el.clientHeight};
    committed.current!.restored=true;autoScrolling.current=false;atBottom.current=false;setFollowing(false);
    memory.current.positions.set(state.key,{top:el.scrollTop,following:false});
  },[]);
  const handleWheel=useCallback((event:WheelEvent<HTMLDivElement>)=>{
    if(!event.defaultPrevented&&!event.ctrlKey&&Math.abs(event.deltaY)>=Math.abs(event.deltaX))noteScrollIntent(event.target,Math.sign(event.deltaY));
  },[noteScrollIntent]);
  const handleKeyDown=useCallback((event:KeyboardEvent<HTMLDivElement>)=>{
    if(event.defaultPrevented||event.altKey||event.ctrlKey||event.metaKey)return;
    const target=event.target instanceof Element?event.target:null;
    if(target?.closest('input,textarea,select,[contenteditable]:not([contenteditable="false"]),[role="textbox"]'))return;
    if(event.key===" "&&target?.closest('button,summary,a[href],[role="button"]'))return;
    const direction=["ArrowUp","PageUp","Home"].includes(event.key)?-1
      :["ArrowDown","PageDown","End"].includes(event.key)?1:event.key===" "?(event.shiftKey?-1:1):0;
    noteScrollIntent(event.target,direction);
  },[noteScrollIntent]);
  const handleTouchStart=useCallback((event:TouchEvent<HTMLDivElement>)=>{
    touchY.current=event.touches.length===1?event.touches[0].clientY:null;
  },[]);
  const handleTouchMove=useCallback((event:TouchEvent<HTMLDivElement>)=>{
    const previous=touchY.current;touchY.current=event.touches.length===1?event.touches[0].clientY:null;
    if(!event.defaultPrevented&&previous!==null&&touchY.current!==null)noteScrollIntent(event.target,Math.sign(previous-touchY.current));
  },[noteScrollIntent]);
  const handleScroll=useCallback(()=>{
    const state=current();
    if(!state.visible||committed.current?.key!==state.key||!committed.current.restored)return;
    const el=state.element!,top=el.scrollTop,bottom=el.scrollHeight-top-el.clientHeight<48;
    if(!state.ready){
      const manual=manualScroll.current;
      if(!manual||manual.key!==state.key)return;
      if(el.scrollHeight<manual.height||el.clientHeight!==manual.viewport){
        // A later loading/layout clamp still cannot overwrite the user's saved point.
        committed.current.restored=false;manualScroll.current=null;return;
      }
      if(el.scrollHeight!==manual.height||Math.sign(top-manual.top)!==manual.direction)return;
      manual.top=top;
    }
    if(autoScrolling.current){
      if(bottom)autoScrolling.current=false;
      else if(top>=lastTop.current){lastTop.current=top;capture();return;}
      else autoScrolling.current=false;
    }
    lastTop.current=top;atBottom.current=bottom;setFollowing(bottom);capture();
  },[capture]);
  useLayoutEffect(()=>{
    const state=current();
    if(!state.value.sessionId)return;
    if(committed.current?.key!==state.key){
      committed.current={key:state.key,restored:false};autoScrolling.current=false;manualScroll.current=null;touchY.current=null;
    }
    const view=committed.current;
    if(!state.visible){view.restored=false;return;}
    // The employee record owns explicit navigation, including when its stable history is
    // still loading. Its child effect performs the source-specific focus/scroll itself.
    if(state.value.explicitPosition!==undefined&&view.intent!==state.value.explicitPosition){
      view.intent=state.value.explicitPosition;view.restored=true;manualScroll.current=null;
      autoScrolling.current=false;atBottom.current=false;setFollowing(false);return;
    }
    if(!state.ready)return;
    manualScroll.current=null;
    const el=state.element!;
    if(!view.restored){
      const saved=memory.current.positions.get(state.key);
      atBottom.current=saved?.following??true;setFollowing(atBottom.current);
      autoScrolling.current=false;
      el.scrollTo({top:atBottom.current?el.scrollHeight:saved!.top,behavior:"auto"});
      lastTop.current=el.scrollTop;view.restored=true;capture();
    }else if(atBottom.current){
      autoScrolling.current=true;el.scrollTo({top:el.scrollHeight,behavior:"smooth"});
    }else capture(); // A one-off explicit jump may finish while history is still loading.

  },[options.account,options.sessionId,options.visible,options.ready,options.items,options.streaming,options.explicitPosition,historyRevision,capture]);
  useLayoutEffect(()=>{
    const element=options.scrollRef.current;
    if(!element||typeof ResizeObserver==="undefined")return;
    const key=keyOf(options.account,options.sessionId);
    let active=true;
    const observer=new ResizeObserver(()=>{
      const state=current();
      if(!active||state.element!==element||state.key!==key||!state.visible||!state.ready||
        committed.current?.key!==key||!committed.current.restored||!atBottom.current)return;
      // Input/status height and split width change the existing viewport without adding
      // messages. Continue following only for a ready reader already following the end.
      autoScrolling.current=false;
      element.scrollTo({top:element.scrollHeight,behavior:"auto"});
      lastTop.current=element.scrollTop;capture();
    });
    observer.observe(element);
    return()=>{active=false;observer.disconnect();};
  },[options.account,options.sessionId,options.visible,options.scrollRef,capture]);
  return {following,capture,handleScroll,handleWheel,handleKeyDown,handleTouchStart,handleTouchMove,followLatest,holdPosition,beginHistory,finishHistory,snapshotReady,deferContent,clear};
}
