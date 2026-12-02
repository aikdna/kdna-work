import type {ProjectArtifactRecord,ProjectDetail,ProjectMemberRow,ProjectTaskDetail} from "./api";

export interface ProjectFollowupSource {
  identity:string; attempt:string; reportSha256:string; authorId:string;
  author?:ProjectMemberRow; attemptNumber:number; artifacts:ProjectArtifactRecord[];
}
/** Use only explicit host provenance; historical files and current assignee are not authorship. */
export function projectFollowupSource(data:ProjectDetail,task:ProjectTaskDetail):ProjectFollowupSource|null {
  const attempt=task.source_attempt,authorId=task.source_author,reportSha256=task.source_report_sha256;
  if(typeof attempt!=="string"||typeof authorId!=="string"||!authorId
      ||typeof reportSha256!=="string"||!/^[a-f0-9]{64}$/.test(reportSha256))return null;
  const parts=attempt.split("#"),attemptIndex=task.runs?.findIndex(run=>run.session_id===attempt)??-1;
  if(parts.length!==4||parts[0]!==data.project.id||parts[1]!==authorId||parts[2]!==task.id||!parts[3]
      ||attemptIndex<0||(task.report?.evidence?.session_id!==undefined&&task.report.evidence.session_id!==attempt))return null;
  const artifacts=data.project.artifacts.filter(row=>row.task_id===task.id&&row.produced_by===authorId
    &&row.source_session_id===attempt&&typeof row.id==="string"&&!!row.id
    &&typeof row.path==="string"&&!!row.path&&typeof row.sha256==="string"&&/^[a-f0-9]{64}$/.test(row.sha256));
  if(!artifacts.length||new Set(artifacts.map(row=>row.id)).size!==artifacts.length)return null;
  const author=[...data.members,...data.archived_members||[]].find(member=>member.id===authorId);
  const identity=JSON.stringify([data.project.id,task.id,task.assignee,task.status,attempt,authorId,reportSha256,
    artifacts.map(row=>[row.id,row.path,row.sha256,row.source_session_id,row.produced_by]).sort((a,b)=>a[0]!.localeCompare(b[0]!))]);
  return {identity,attempt,authorId,author,reportSha256,attemptNumber:attemptIndex+1,artifacts};
}
export function projectFollowupMembers(data:ProjectDetail,source:ProjectFollowupSource,kind:"review"|"revision") {
  return data.members.filter(member=>!member.archived&&member.status!=="ended"&&(kind==="revision"
    ||(!!source.author&&member.id!==source.authorId&&(!source.author.resident_ref||member.resident_ref!==source.author.resident_ref))));
}

export function projectFollowupPlannedReviews(data:ProjectDetail,sourceTaskId:string,members:ProjectMemberRow[]) {
  const activeMembers=new Map(members.filter(member=>member.tenure==="project"&&member.status==="active")
    .map(member=>[member.id,member]));
  return data.project.tasks.flatMap(task=>{
    const member=activeMembers.get(task.assignee??"");
    if(!member||task.id===sourceTaskId||task.project_id!==data.project.id||task.status!=="queued"
        ||task.can_edit_contract!==true||!Array.isArray(task.runs)||task.runs.length
        ||(task.followup&&Object.keys(task.followup).length))return [];
    return [{task,member}];
  });
}

/** Display only the working name/path in file choices; saved snapshot authority stays unchanged. */
export function projectFollowupFileLabel(root:string,artifact:ProjectArtifactRecord):{name:string;relative?:string} {
  const original=(artifact.source_path||"").replace(/\\/g,"/");
  const saved=artifact.path.replace(/\\/g,"/");
  const name=(original||saved).split("/").filter(Boolean).pop()||artifact.id;
  const base=root.replace(/\\/g,"/").replace(/\/+$/,"");
  const relative=original.startsWith(base+"/")?original.slice(base.length+1)
    :original&&!original.startsWith("/")&&!/^[A-Za-z]:/.test(original)?original:undefined;
  return {name,...(relative&&relative!==name?{relative}:{})};
}
