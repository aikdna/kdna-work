import {expect,it} from "vitest";
import {projectTaskFollowupOf,type ProjectTaskSpec} from "./api";
const project="p123456789abc",attempt=`${project}#j-author#t-source#abcdef123456`;
const source:ProjectTaskSpec={project_id:project,task_id:"t-source",attempt,title:"原任务",instructions:"保留此前900字反馈"};
function task(rows:ProjectTaskSpec[],complete:boolean){return {id:"t-review",project_id:project,followup:{
 kind:"review",request_id:"request-one",source_task_id:"t-source",source_attempt:attempt,source_author:"j-author",
 source_report_sha256:"a".repeat(64),source_manifest:[{artifact_id:"artifact-one",path:".project-artifacts/source/report.md",bytes:12,sha256:"b".repeat(64)}],
 source_sha256:"c".repeat(64),supplemental_manifest:[],supplemental_sha256:"d".repeat(64),request_sha256:"e".repeat(64),
 source_task_specs:rows,source_task_specs_sha256:"f".repeat(64),source_task_specs_complete:complete}};}
it("accepts complete history ending in the selected source attempt",()=>{expect(projectTaskFollowupOf(task([source],true))).toBeDefined();});
it("keeps explicitly incomplete empty legacy history readable",()=>{expect(projectTaskFollowupOf(task([],false))).toBeDefined();});
it("refuses complete empty history",()=>{expect(projectTaskFollowupOf(task([],true))).toBeUndefined();});
it("refuses complete history ending in another task",()=>{expect(projectTaskFollowupOf(task([{...source,task_id:"t-other",attempt:`${project}#j-author#t-other#abcdef123456`}],true))).toBeUndefined();});
it("refuses complete history ending in another attempt of the same task",()=>{expect(projectTaskFollowupOf(task([{...source,attempt:`${project}#j-author#t-source#older123456`}],true))).toBeUndefined();});
it("refuses a partially supplied history group",()=>{const value=task([source],true);delete (value.followup as {source_task_specs_sha256?:string}).source_task_specs_sha256;expect(projectTaskFollowupOf(value)).toBeUndefined();});
