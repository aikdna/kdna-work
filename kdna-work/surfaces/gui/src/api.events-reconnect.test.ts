import {afterEach,beforeEach,expect,it,vi} from "vitest";
import {connectEvents,setAssistantContext} from "./api";
class Socket {
 static OPEN=1;static CONNECTING=0;
 readyState=0;onopen:(()=>void)|null=null;onclose:(()=>void)|null=null;onmessage:((event:{data:string})=>void)|null=null;
 sent:unknown[]=[];
 constructor(public url:string){sockets.push(this);}
 send(raw:string){this.sent.push(JSON.parse(raw));}
 close(){this.readyState=3;this.onclose?.();}
 open(){this.readyState=1;this.onopen?.();}
 event(value:unknown){this.onmessage?.({data:JSON.stringify(value)});}
}
let sockets:Socket[]=[];
beforeEach(()=>{sockets=[];vi.useFakeTimers({toFake:["setTimeout","clearTimeout"]});vi.stubGlobal("WebSocket",Socket);vi.stubGlobal("fetch",vi.fn());});
afterEach(()=>{setAssistantContext("");vi.useRealTimers();vi.unstubAllGlobals();});
it("announces current transport reconnection exactly once and sends no task mutations",async()=>{
 const events=vi.fn(),connected=vi.fn(),stop=connectEvents(events,connected);expect(sockets).toHaveLength(1);
 sockets[0].open();await Promise.resolve();expect(connected).toHaveBeenLastCalledWith({epoch:1,reconnected:false});
 sockets[0].close();sockets[0].onclose?.();vi.advanceTimersByTime(5000);expect(sockets).toHaveLength(2);
 sockets[1].open();await Promise.resolve();expect(connected).toHaveBeenCalledTimes(2);expect(connected).toHaveBeenLastCalledWith({epoch:2,reconnected:true});
 sockets[1].event({type:"data_changed",data:{scope:"projects"}});expect(events).toHaveBeenCalledOnce();expect(fetch).not.toHaveBeenCalled();
 expect(sockets.flatMap(socket=>socket.sent)).toEqual([]);stop();vi.advanceTimersByTime(10000);expect(sockets).toHaveLength(2);
});
it("does not accept old-socket frames or delayed open callbacks after a new connection",async()=>{
 const events=vi.fn(),connected=vi.fn(),stop=connectEvents(events,connected);sockets[0].open();await Promise.resolve();
 sockets[0].close();vi.advanceTimersByTime(5000);sockets[1].open();
 sockets[0].onopen?.();sockets[0].event({type:"data_changed",data:{scope:"projects"}});await Promise.resolve();
 expect(connected).toHaveBeenCalledTimes(2);expect(events).not.toHaveBeenCalled();stop();
});
it("an account switch invalidates a queued reconnect notice, late event and retry timer",async()=>{
 setAssistantContext("account-a");const events=vi.fn(),connected=vi.fn(),stop=connectEvents(events,connected);
 sockets[0].open();setAssistantContext("account-b");await Promise.resolve();expect(connected).not.toHaveBeenCalled();
 expect(sockets[0].sent).toEqual([{type:"assistant_context",context:"account-a"}]);
 sockets[0].event({type:"data_changed",data:{scope:"inbox"}});sockets[0].close();vi.advanceTimersByTime(10000);
 expect(events).not.toHaveBeenCalled();expect(sockets).toHaveLength(1);stop();
});
it("cleanup suppresses a queued connection notice and every later event",async()=>{
 const events=vi.fn(),connected=vi.fn(),stop=connectEvents(events,connected);sockets[0].open();stop();await Promise.resolve();
 sockets[0].event({type:"data_changed",data:{scope:"projects"}});vi.advanceTimersByTime(10000);
 expect(connected).not.toHaveBeenCalled();expect(events).not.toHaveBeenCalled();expect(sockets).toHaveLength(1);
});
it("a reconnect timer created for an earlier account cannot open the next account's socket",async()=>{
 setAssistantContext("account-a");const stop=connectEvents(vi.fn(),vi.fn());sockets[0].open();await Promise.resolve();sockets[0].close();
 setAssistantContext("account-b");vi.advanceTimersByTime(5000);expect(sockets).toHaveLength(1);stop();
});
