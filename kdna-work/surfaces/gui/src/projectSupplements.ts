import {projectTaskFollowupOf,type ProjectTaskDetail,type ProjectTaskSupplement} from "./api";

export type SupplementProjection = {state:"absent"}|{state:"unavailable"}|{state:"recorded";rows:ProjectTaskSupplement[]};
const owns=(value:object,key:string)=>Object.prototype.hasOwnProperty.call(value,key);
const objectOf=(value:unknown):Record<string,unknown>|undefined=>
  value!==null&&typeof value==="object"&&!Array.isArray(value)?value as Record<string,unknown>:undefined;
const digest=(value:unknown)=>typeof value==="string"&&/^[a-f0-9]{64}$/.test(value);
const fields=new Set(["id","target_task_id","quote","source_session_id","source_turn_id","source_member_id",
  "source_text_sha256","quote_start","quote_end","created_at","source_client_message_id"]);

/** Validate only the bounded host projection; never read conversations or infer missing rows. */
function rowsOf(value:unknown,projectId:string,targetTaskId?:string):SupplementProjection {
  if(!/^p[0-9a-f]{12}$/.test(projectId)||!Array.isArray(value)||value.length>20)return {state:"unavailable"};
  const ids=new Set<string>(),sources=new Set<string>();
  let total=0;
  for(const item of value){
    const row=objectOf(item);
    if(!row||Object.keys(row).some(key=>!fields.has(key))||typeof row.quote!=="string"
        ||!row.quote.trim()||typeof row.id!=="string"||!/^s-[0-9a-f]{32}$/.test(row.id)
        ||typeof row.target_task_id!=="string"||!row.target_task_id.trim()
        ||(targetTaskId!==undefined&&row.target_task_id!==targetTaskId)
        ||typeof row.source_member_id!=="string"||!/^(r|j)-[a-z0-9][a-z0-9_-]{0,47}$/.test(row.source_member_id)
        ||row.source_session_id!==`${projectId}#${row.source_member_id}#conversation`
        ||typeof row.source_turn_id!=="string"||!/^[0-9a-f]{32}$/.test(row.source_turn_id)
        ||!digest(row.source_text_sha256)||typeof row.quote_start!=="number"||!Number.isSafeInteger(row.quote_start)||row.quote_start<0
        ||typeof row.quote_end!=="number"||!Number.isSafeInteger(row.quote_end)
        ||typeof row.created_at!=="number"||!Number.isFinite(row.created_at)||row.created_at<=0
        ||(owns(row,"source_client_message_id")&&(typeof row.source_client_message_id!=="string"
          ||Array.from(row.source_client_message_id).length<1||Array.from(row.source_client_message_id).length>256)))return {state:"unavailable"};
    // Python provenance offsets count Unicode code points, rather than JS UTF-16 units.
    const length=Array.from(row.quote).length;
    const source=`${row.target_task_id}#${row.source_session_id}#${row.source_turn_id}`;
    if(length>4000||row.quote_end!==row.quote_start+length||ids.has(row.id)||sources.has(source))return {state:"unavailable"};
    total+=length;ids.add(row.id);sources.add(source);
    if(total>16000)return {state:"unavailable"};
  }
  return {state:"recorded",rows:value as ProjectTaskSupplement[]};
}

export function currentTaskSupplements(task:ProjectTaskDetail,projectId:string):SupplementProjection {
  if(!owns(task,"supplements"))return {state:"absent"};
  if(task.project_id!==projectId)return {state:"unavailable"};
  return rowsOf(task.supplements,projectId,task.id);
}

export function selectedSourceSupplements(task:ProjectTaskDetail,projectId:string):SupplementProjection {
  const raw=objectOf(task.followup);
  if(!raw||(!owns(raw,"source_requirements")&&!owns(raw,"source_requirements_sha256")))return {state:"absent"};
  const link=projectTaskFollowupOf(task);
  if(!link||task.project_id!==projectId||!owns(raw,"source_requirements")||!digest(raw.source_requirements_sha256))return {state:"unavailable"};
  // The hash's presence is metadata, not a new client-side verification/permission claim.
  return rowsOf(raw.source_requirements,projectId);
}
