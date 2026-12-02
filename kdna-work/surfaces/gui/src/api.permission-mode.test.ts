import { afterEach, describe, expect, it, vi } from "vitest";
import { Session } from "./api";

class Socket {
  static OPEN = 1;
  static CONNECTING = 0;
  readyState = 1;
  send = vi.fn();
  close = vi.fn();
}
afterEach(() => vi.unstubAllGlobals());
function setup(sid = "session-a") {
  vi.stubGlobal("WebSocket", Socket);
  const session = new Session(sid, "", "cowork", { onEvent: vi.fn() });
  return { session, socket: (session as unknown as { ws: Socket }).ws };
}

describe("permission-mode requests", () => {
  it.each(["discuss", "interactive", "auto", "plan", "custom"])("sends %s with a new bounded identity", (mode) => {
    const { session, socket } = setup();
    const first = session.setMode(mode);
    const second = session.setMode(mode);
    expect(typeof first).toBe("string");
    expect(first.length).toBeGreaterThan(0);
    expect(first.length).toBeLessThanOrEqual(128);
    expect(second).not.toBe(first);
    expect(JSON.parse(socket.send.mock.calls[0][0])).toEqual({ type: "set_mode", mode, request_id: first });
  });
  it.each([0, 2, 3])("rejects non-open socket state %s without queueing", (state) => {
    const { session, socket } = setup();
    socket.readyState = state;
    expect(() => session.setMode("discuss")).toThrow();
    expect(socket.send).not.toHaveBeenCalled();
    expect((session as unknown as { outbox: unknown[] }).outbox).toEqual([]);
  });
  it("rejects invalid modes and does not reuse an identity across sessions", () => {
    const a = setup("a");
    const b = setup("b");
    expect(() => a.session.setMode("unrestricted-new-mode")).toThrow();
    expect(a.socket.send).not.toHaveBeenCalled();
    expect(a.session.setMode("auto")).not.toBe(b.session.setMode("auto"));
  });
});
it.each([0,2,3])('user input in socket state %s fails synchronously and is never queued',state=>{
 const {session,socket}=setup();socket.readyState=state;
 expect(()=>session.userMessage('完整草稿',[{kind:'text',name:'账单.csv',text:'a,b'}],undefined,'example','stable-user-id')).toThrow();
 expect(socket.send).not.toHaveBeenCalled();expect((session as unknown as {outbox:unknown[]}).outbox).toEqual([]);
});

it('session frame IDs suppress duplicate/out-of-order events and never replay a user send on reopening',()=>{
 vi.stubGlobal('WebSocket',Socket);const onEvent=vi.fn();const session=new Session('recovery-a','','cowork',{onEvent});
 const socket=(session as unknown as {ws:Socket&{onmessage:(event:{data:string})=>void;onopen:()=>void}}).ws;
 socket.onmessage({data:JSON.stringify({type:'ready',event_seq:0,data:{mode:'interactive'}})});
 const finished={type:'tool_finished',event_seq:2,data:{tool_call_id:'a',status:'ok'}};
 socket.onmessage({data:JSON.stringify(finished)});socket.onmessage({data:JSON.stringify(finished)});
 socket.onmessage({data:JSON.stringify({type:'tool_proposed',event_seq:1,data:{tool_call_id:'a'}})});
 expect(onEvent).toHaveBeenCalledTimes(2);
 session.userMessage('一条消息');expect(socket.send).toHaveBeenCalledTimes(1);socket.onopen();expect(socket.send).toHaveBeenCalledTimes(1);
});
