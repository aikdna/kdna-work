import {artifactPathsOf, artifactReplyIdOf, type Item} from "./types";

export const RECONNECT_DELAYS=[1000,3000,8000] as const;
function turnStart(items:Item[]) {
  for(let index=items.length-1;index>=0;index--)if(items[index].kind==="user"||items[index].kind==="connector")return index+1;
  return 0;
}

const awaitingToolResult = (status: string) => status === "…" || status === "unconfirmed";

function latestCallIndex(items: Item[], id: string, name: unknown) {
  const start = turnStart(items);
  for (let index = items.length - 1; index >= start; index--) {
    const item = items[index];
    if (item.kind !== "tool") continue;
    if (id ? item.id === id && (typeof name !== "string" || name === item.name)
      : name === item.name && awaitingToolResult(item.status)) return index;
  }
  return -1;
}

// Providers can reuse a call id in a later assistant batch of the same user turn.
// A fresh proposal can follow a settled call. Starts and receipts only update the
// newest matching unfinished call, never an earlier call with the recycled id.
export function applyToolProposal(items:Item[], data:any):Item[] {
  const id=typeof data.tool_call_id==="string"?data.tool_call_id:"";
  const existing = id ? latestCallIndex(items, id, data.name) : -1;
  const item = items[existing];
  if (item?.kind === "tool" && awaitingToolResult(item.status)) {
    if (item.status !== "unconfirmed") return items;
    return items.map((value,index)=>index===existing?{...item,status:"…",phase:"proposed" as const}:value);
  }
  return [...items,{kind:"tool",id:id||crypto.randomUUID(),name:data.name,args:data.arguments,status:"…",phase:"proposed"}];
}

export function applyToolStarted(items:Item[], data:any):Item[] {
  const id=typeof data.tool_call_id==="string"?data.tool_call_id:"";
  if(!id)return items; // A same-name guess cannot prove which call actually started.
  const index = latestCallIndex(items, id, data.name);
  const item=items[index];
  if (item?.kind !== "tool" || !awaitingToolResult(item.status) || item.phase === "started") return items;
  return items.map((value,position)=>position===index?{...item,status:"…",phase:"started" as const}:value);
}

export function applyToolCompletion(items:Item[], data:any):Item[] {
  const id=typeof data.tool_call_id==="string"?data.tool_call_id:"";
  const index = latestCallIndex(items, id, data.name);
  const item = items[index];
  if (item?.kind !== "tool" || !awaitingToolResult(item.status)) return items;
  const replyId=id&&data.status==="ok"?artifactReplyIdOf(data.artifact_reply_id):undefined;
  const paths=replyId?artifactPathsOf(data.artifact_paths):[];
  return items.map((item,position)=>position===index&&item.kind==="tool"?{...item,status:data.status,phase:undefined,
    preview:data.result_preview||data.reason,...(data.display?.hidden_by_filters?{hidden:data.display.hidden_by_filters}:{}),
    ...(data.standing_rule?{standingRule:data.standing_rule}:{}),...(replyId?{artifactReplyId:replyId}:{}),
    ...(paths.length?{artifactPaths:paths}:{}),}:item);
}

// Losing a turn or its event stream is not proof that an individual tool succeeded
// or was cancelled. Stop claiming live execution until an authoritative receipt arrives.
export function settleUnfinishedTools(items:Item[]):Item[] {
  const start=turnStart(items);
  let changed=false;
  const next=items.map((item,index)=>{
    if(index<start||item.kind!=="tool"||item.status!=="…")return item;
    changed=true;
    return {...item,status:"unconfirmed",phase:undefined};
  });
  return changed?next:items;
}
