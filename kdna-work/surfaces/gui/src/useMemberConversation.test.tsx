import {act,cleanup,renderHook,waitFor} from "@testing-library/react";
import {afterEach,beforeEach,expect,it,vi} from "vitest";
import {useMemberConversation} from "./useMemberConversation";
const api=vi.hoisted(()=>({open:vi.fn()}));
vi.mock("./api",()=>({openMemberConversation:api.open}));
const result=(member:string)=>({ok:true,project_id:"p",member_id:member,session_id:`p#${member}#conversation`,agent:"cowork",workspace:"/p",created:true});
beforeEach(()=>vi.resetAllMocks());afterEach(cleanup);
it("deduplicates re-renders and a late A binding never changes the selected B",async()=>{
  let resolveA!:(v:any)=>void;api.open.mockImplementation((_p:string,m:string)=>m==="A"?new Promise(done=>{resolveA=done;}):Promise.resolve(result(m)));
  const view=renderHook(({member})=>useMemberConversation("account","p",member,true),{initialProps:{member:"A"}});
  view.rerender({member:"A"});expect(api.open).toHaveBeenCalledTimes(1);
  view.rerender({member:"B"});await waitFor(()=>expect(view.result.current.conversation?.member_id).toBe("B"));
  await act(async()=>resolveA(result("A")));expect(view.result.current.conversation?.member_id).toBe("B");
});
it("keeps a failed binding explicit and retries only that member",async()=>{
  api.open.mockRejectedValueOnce(new Error("项目已暂停")).mockResolvedValue(result("A"));
  const view=renderHook(()=>useMemberConversation("account","p","A",true));
  await waitFor(()=>expect(view.result.current.status).toBe("failed"));expect(view.result.current.error).toBe("项目已暂停");
  act(()=>view.result.current.retry());await waitFor(()=>expect(view.result.current.status).toBe("ready"));
  expect(api.open.mock.calls).toEqual([["p","A"],["p","A"]]);
});
it("never initializes an inactive member and ignores an active request that resolves after pausing",async()=>{
  let finish!:(v:any)=>void;api.open.mockImplementation(()=>new Promise(done=>{finish=done;}));
  const view=renderHook(({writable})=>useMemberConversation("account","p","A",true,writable),{initialProps:{writable:false}});
  expect(api.open).not.toHaveBeenCalled();expect(view.result.current.status).toBe("readonly");
  view.rerender({writable:true});expect(api.open).toHaveBeenCalledTimes(1);
  view.rerender({writable:false});await act(async()=>finish(result("A")));
  expect(view.result.current.status).toBe("readonly");expect(view.result.current.conversation).toBeUndefined();
});

it("withdraws a ready same-key binding while inactive and reinitializes before exposing it again",async()=>{
  api.open.mockResolvedValueOnce(result("A"));
  const view=renderHook(({active})=>useMemberConversation("account","p","A",active),{initialProps:{active:true}});
  await waitFor(()=>expect(view.result.current.status).toBe("ready"));
  view.rerender({active:false});
  expect(view.result.current.status).not.toBe("ready");expect(view.result.current.conversation).toBeUndefined();
  let finish!:(v:any)=>void;api.open.mockImplementationOnce(()=>new Promise(done=>{finish=done;}));
  view.rerender({active:true});
  expect(view.result.current.status).toBe("loading");expect(view.result.current.conversation).toBeUndefined();
  expect(api.open).toHaveBeenCalledTimes(2);
  await act(async()=>finish(result("A")));expect(view.result.current.conversation?.member_id).toBe("A");
});
it("does not adopt a pending same-member binding after that member becomes inactive",async()=>{
  let finish!:(v:any)=>void;api.open.mockImplementation(()=>new Promise(done=>{finish=done;}));
  const view=renderHook(({active})=>useMemberConversation("account","p","A",active),{initialProps:{active:true}});
  view.rerender({active:false});await act(async()=>finish(result("A")));
  expect(view.result.current.status).not.toBe("ready");expect(view.result.current.conversation).toBeUndefined();
  expect(api.open).toHaveBeenCalledTimes(1);
});
it("does not expose a prior account's same-member binding or accept its late response",async()=>{
  let finishOld!:(v:any)=>void;api.open.mockImplementationOnce(()=>new Promise(done=>{finishOld=done;})).mockResolvedValueOnce(result("A"));
  const view=renderHook(({account})=>useMemberConversation(account,"p","A",true),{initialProps:{account:"old-account"}});
  view.rerender({account:"new-account"});await waitFor(()=>expect(view.result.current.status).toBe("ready"));
  const current=view.result.current.conversation;
  await act(async()=>finishOld({...result("A"),session_id:"old-account-session"}));
  expect(view.result.current.conversation).toBe(current);expect(view.result.current.conversation?.session_id).toBe("p#A#conversation");
});
