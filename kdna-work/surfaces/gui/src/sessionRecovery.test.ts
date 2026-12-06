import {describe,expect,it} from "vitest";
import {applyToolCompletion,applyToolProposal,applyToolStarted,settleUnfinishedTools,RECONNECT_DELAYS} from "./sessionRecovery";
import {itemsFromMessages} from "./itemsFromMessages";
import type {Item} from "./types";

describe("session event recovery",()=>{
  const calls:Item[]=[
    {kind:"tool",id:"call-a",name:"write_file",args:{path:"a"},status:"unconfirmed"},
    {kind:"tool",id:"call-b",name:"write_file",args:{path:"b"},status:"unconfirmed"},
  ];
  it("adopts a proposed call already present in the snapshot without adding a row",()=>{
    const next=applyToolProposal(calls,{tool_call_id:"call-a",name:"write_file",arguments:{path:"a"}});
    expect(next).toHaveLength(2);expect(next[0]).toMatchObject({id:"call-a",status:"…"});
    expect(applyToolProposal(next,{tool_call_id:"call-a",name:"write_file"})).toBe(next);
  });
  it("finishes the exact restored call, not the last same-name call",()=>{
    const next=applyToolCompletion(calls,{tool_call_id:"call-a",name:"write_file",status:"ok",result_preview:"a saved"});
    expect(next[0]).toMatchObject({id:"call-a",status:"ok"});expect(next[1]).toMatchObject({id:"call-b",status:"unconfirmed"});
    expect(applyToolCompletion(calls,{tool_call_id:"unknown",name:"write_file",status:"ok"})).toBe(calls);
  });
  it("preserves the legacy single-call fallback and caps retry delays",()=>{
    expect(applyToolCompletion(calls,{name:"write_file",status:"denied"})[1]).toMatchObject({status:"denied"});
    expect(RECONNECT_DELAYS).toEqual([1000,3000,8000]);expect((RECONNECT_DELAYS as readonly number[])[3]).toBeUndefined();
  });
  it("allows a provider to reuse a call id in a later user turn without changing the earlier call",()=>{
    const history:Item[]=[{kind:"tool",id:"call-a",name:"write_file",args:{path:"old"},status:"ok"},{kind:"user",text:"下一项需求"}];
    const next=applyToolProposal(history,{tool_call_id:"call-a",name:"write_file",arguments:{path:"new"}});
    expect(next).toHaveLength(3);const done=applyToolCompletion(next,{tool_call_id:"call-a",name:"write_file",status:"denied"});
    expect(done[0]).toMatchObject({status:"ok",args:{path:"old"}});expect(done[2]).toMatchObject({status:"denied",args:{path:"new"}});
  });
  it("keeps earlier receipts when a provider reuses a completed id and name in the same turn", () => {
    const call = { tool_call_id: "reused", name: "read_file" };
    const history = applyToolCompletion(applyToolProposal([], { ...call, arguments: { path: "earlier.md" } }),
      { ...call, status: "ok", result_preview: "first receipt" });
    const proposal = { ...call, arguments: { path: "current.md" } };
    const pending = applyToolProposal(history, proposal);
    expect(applyToolProposal(pending, proposal)).toBe(pending);
    const stale = { ...call, name: "todo_write", status: "ok" };
    expect(applyToolStarted(pending, stale)).toBe(pending);
    expect(applyToolCompletion(pending, stale)).toBe(pending);
    const started = applyToolStarted(pending, call);
    const settled = applyToolCompletion(started, { ...call, status: "denied", reason: "second receipt" });
    expect(settled[0]).toBe(history[0]);
    expect(settled[1]).toMatchObject({ status: "denied", args: { path: "current.md" }, preview: "second receipt" });
    expect(applyToolCompletion(settled, { ...call, status: "ok" })).toBe(settled);
  });
});

describe("tool execution phase",()=>{
  const proposal={tool_call_id:"call-a",name:"write_file",arguments:{path:"draft.txt"}};
  it("keeps a proposal distinct from actual execution while approval is still pending",()=>{
    const items=applyToolProposal([],proposal);
    expect(items[0]).toMatchObject({id:"call-a",status:"…",phase:"proposed"});
    expect(items[0]).not.toMatchObject({phase:"started"});
  });
  it("starts only the exact call id among same-name calls",()=>{
    const items=applyToolProposal(applyToolProposal([],proposal),{...proposal,tool_call_id:"call-b"});
    const started=applyToolStarted(items,{tool_call_id:"call-a",name:"write_file"});
    expect(started[0]).toMatchObject({id:"call-a",status:"…",phase:"started"});
    expect(started[1]).toMatchObject({id:"call-b",status:"…",phase:"proposed"});
    expect(applyToolStarted(started,{tool_call_id:"call-a",name:"write_file"})).toBe(started);
    expect(applyToolStarted(started,{tool_call_id:"missing",name:"write_file"})).toBe(started);
    expect(applyToolStarted(started,{name:"write_file"})).toBe(started);
  });
  it("adopts a real start after a ready snapshot without inventing a start during replay",()=>{
    const restored=itemsFromMessages([{role:"assistant",tool_calls:[{
      id:"call-a",function:{name:"write_file",arguments:'{"path":"draft.txt"}'},
    }]}]);
    expect(restored[0]).toMatchObject({status:"unconfirmed"});
    expect(restored[0]).not.toHaveProperty("phase");
    const started=applyToolStarted(restored,{tool_call_id:"call-a",name:"write_file"});
    expect(started[0]).toMatchObject({status:"…",phase:"started"});
    expect(started).toHaveLength(1);
  });
  it("does not regress a started call when its proposal is replayed",()=>{
    const started=applyToolStarted(applyToolProposal([],proposal),{tool_call_id:"call-a",name:"write_file"});
    expect(applyToolProposal(started,proposal)).toBe(started);
  });
  it.each(["ok","error","denied","interrupted","hook_blocked"])("clears the live phase on %s and ignores a late start",status=>{
    const started=applyToolStarted(applyToolProposal([],proposal),{tool_call_id:"call-a",name:"write_file"});
    const done=applyToolCompletion(started,{tool_call_id:"call-a",name:"write_file",status});
    expect(done[0]).toMatchObject({status});
    expect((done[0] as any).phase).toBeUndefined();
    expect(applyToolStarted(done,{tool_call_id:"call-a",name:"write_file"})).toBe(done);
  });
  it("denies a proposed call without ever claiming execution",()=>{
    const denied=applyToolCompletion(applyToolProposal([],proposal),{
      tool_call_id:"call-a",name:"write_file",status:"denied",reason:"user declined",
    });
    expect(denied[0]).toMatchObject({status:"denied",preview:"user declined"});
    expect((denied[0] as any).phase).toBeUndefined();
  });
  it("scopes starts to the current user turn when a provider reuses an id",()=>{
    const old:Item[]=[{kind:"tool",id:"call-a",name:"write_file",args:{path:"old.txt"},status:"ok"},{kind:"user",text:"Next task"}];
    expect(applyToolStarted(old,{tool_call_id:"call-a",name:"write_file"})).toBe(old);
    const next=applyToolStarted(applyToolProposal(old,proposal),{tool_call_id:"call-a",name:"write_file"});
    expect(next[0]).toMatchObject({status:"ok",args:{path:"old.txt"}});
    expect(next[2]).toMatchObject({status:"…",phase:"started",args:{path:"draft.txt"}});
  });
});

describe("unfinished tool settlement",()=>{
  it("marks unresolved current-turn calls unknown while preserving terminal receipts",()=>{
    const items:Item[]=[{kind:"user",text:"Prepare notes"},
      {kind:"tool",id:"proposed",name:"write_file",args:{},status:"…",phase:"proposed"},
      {kind:"tool",id:"started",name:"read_file",args:{},status:"…",phase:"started"},
      {kind:"tool",id:"done",name:"read_file",args:{},status:"ok",preview:"read"},
      {kind:"tool",id:"denied",name:"write_file",args:{},status:"denied"},
    ];
    const next=settleUnfinishedTools(items);
    expect(next.slice(1,3)).toMatchObject([{status:"unconfirmed"},{status:"unconfirmed"}]);
    expect(next.slice(1,3).every(item=>item.kind==="tool"&&item.phase===undefined)).toBe(true);
    expect(next[3]).toBe(items[3]);expect(next[4]).toBe(items[4]);
    expect(settleUnfinishedTools(next)).toBe(next);
    // A later authoritative receipt can still replace the unknown result.
    expect(applyToolCompletion(next,{tool_call_id:"started",name:"read_file",status:"ok"})[2]).toMatchObject({status:"ok"});
  });
  it.each(["user","connector"] as const)("does not rewrite history before a %s boundary",kind=>{
    const previous:Item={kind:"tool",id:"previous",name:"read_file",args:{},status:"…",phase:"started"};
    const boundary:Item=kind==="user"?{kind:"user",text:"Next request"}:{kind:"connector",source:{connector:"slack",text:"Next request",ts:1} as any};
    const history:Item[]=[previous,boundary];
    expect(settleUnfinishedTools(history)).toBe(history);
    const current=applyToolProposal(history,{tool_call_id:"current",name:"read_file",arguments:{}});
    const next=settleUnfinishedTools(current);
    expect(next[0]).toBe(previous);expect(next[2]).toMatchObject({status:"unconfirmed"});
  });
  it("does not settle another parallel tool when one call finishes",()=>{
    const items:Item[]=[
      {kind:"tool",id:"first",name:"read_file",args:{},status:"…",phase:"started"},
      {kind:"tool",id:"second",name:"read_file",args:{},status:"…",phase:"started"},
    ];
    const next=applyToolCompletion(items,{tool_call_id:"first",name:"read_file",status:"ok"});
    expect(next[0]).toMatchObject({status:"ok"});expect(next[1]).toBe(items[1]);
  });
});
