import {afterEach,expect,it,vi} from "vitest";
import {createProjectTaskFollowup,setAssistantContext,type CreateProjectTaskFollowupRequest} from "./api";
const project="p123456789abc",attempt=`${project}#j-author#t-source#abcdef123456`;
const input:CreateProjectTaskFollowupRequest={kind:"review",request_id:"request-one",source_attempt:attempt,
 source_report_sha256:"a".repeat(64),artifact_ids:["artifact-one"],assignee:"j-reviewer",feedback:"核对18人的合计，不改原稿"};
function receipt(){return {ok:true,idempotent:false,source_report_sha256:input.source_report_sha256,
 task:{id:"t-review",project_id:project,title:"检查原稿",status:"queued",assignee:input.assignee,criteria:["合计准确"],runs:[],followup:{
 kind:input.kind,request_id:input.request_id,source_task_id:"t-source",source_attempt:attempt,source_author:"j-author",source_author_resident_ref:"",
 source_report_sha256:input.source_report_sha256,source_manifest:[{artifact_id:"artifact-one",path:".project-artifacts/source/report.md",bytes:12,sha256:"b".repeat(64)}],
 source_sha256:"c".repeat(64),supplemental_manifest:[],supplemental_sha256:"d".repeat(64),request_sha256:"e".repeat(64)}}};}
function stub(body=receipt(),ok=true){const calls:RequestInit[]=[];
 vi.stubGlobal("fetch",vi.fn(async (_url:string,init:RequestInit)=>{calls.push(init);return {ok,json:async()=>body} as Response;}));return calls;}
afterEach(()=>{setAssistantContext("");vi.unstubAllGlobals();});
it("sends only the explicit creation contract and validates the queued host receipt",async()=>{
 const calls=stub();const result=await createProjectTaskFollowup(project,"t-source",{...input,source_author:"forged",source_manifest:["forged"],path_authority:"/"} as never);
 expect(calls).toHaveLength(1);expect(calls[0].method).toBe("POST");expect(JSON.parse(String(calls[0].body))).toEqual(input);
 expect(result.task.id).toBe("t-review");expect(result.task.runs).toEqual([]);
 expect(vi.mocked(fetch).mock.calls[0][0]).toContain(`/v1/projects/${project}/tasks/t-source/followups`);
});
it("binds the observed review target and rejects a different task in the receipt",async()=>{
 const requested={...input,target_plan_task_id:"t-planned"};
 const body=receipt();const calls=stub(body);
 await expect(createProjectTaskFollowup(project,"t-source",requested)).rejects.toThrow();
 expect(JSON.parse(String(calls[0].body))).toEqual(requested);
 body.task.id=requested.target_plan_task_id;
 await expect(createProjectTaskFollowup(project,"t-source",requested)).rejects.toThrow();
 Object.assign(body.task.followup,{target_plan_task_id:requested.target_plan_task_id});
 await expect(createProjectTaskFollowup(project,"t-source",requested)).resolves.toMatchObject({task:{id:"t-planned"}});
});
it.each([
 {source_attempt:"p-other#j-author#t-source#abcdef"},{source_attempt:7}, {source_attempt:`${project}#j-author#t-other#abcdef`},
 {kind:"unknown"},{source_report_sha256:""},{request_id:""},{artifact_ids:[]},{artifact_ids:["artifact-one","artifact-one"]},
 {assignee:""},{kind:"revision",feedback:" "},{supplemental_paths:["../other.md"]},{supplemental_paths:["/other.md"]},
 {target_plan_task_id:null},{target_plan_task_id:"t-source"},{kind:"revision",target_plan_task_id:"t-planned"},
])("rejects incomplete or cross-source input before sending: %j",async change=>{
 const calls=stub();await expect(createProjectTaskFollowup(project,"t-source",{...input,...change} as never)).rejects.toThrow();expect(calls).toEqual([]);
});
it.each([
 (body:ReturnType<typeof receipt>)=>{body.source_report_sha256="f".repeat(64);},
 (body:ReturnType<typeof receipt>)=>{body.task.id="t-source";},
 (body:ReturnType<typeof receipt>)=>{body.task.project_id="p-other";},
 (body:ReturnType<typeof receipt>)=>{body.task.assignee="j-author";},
 (body:ReturnType<typeof receipt>)=>{body.task.followup.source_attempt=`${project}#j-author#t-source#older`;},
 (body:ReturnType<typeof receipt>)=>{body.task.followup.source_author="j-reviewer";},
 (body:ReturnType<typeof receipt>)=>{body.task.followup.request_id="other-request";},
 (body:ReturnType<typeof receipt>)=>{body.task.followup.source_manifest[0].artifact_id="other-artifact";},
 (body:ReturnType<typeof receipt>)=>{body.task.followup.source_manifest[0].bytes=-1;},
 (body:ReturnType<typeof receipt>)=>{body.task.status="running";},
 (body:ReturnType<typeof receipt>)=>{(body as {idempotent:unknown}).idempotent=undefined;},
])("does not turn an unrelated or already-running first receipt into success (%#)",async corrupt=>{
 const body=receipt();corrupt(body);stub(body);await expect(createProjectTaskFollowup(project,"t-source",input)).rejects.toThrow();
});
it("allows an idempotent task's real later status without restarting it",async()=>{
  const body=receipt();body.idempotent=true;body.task.status="reported";stub(body);
  const result=await createProjectTaskFollowup(project,"t-source",input);expect(result.task.status).toBe("reported");expect(fetch).toHaveBeenCalledTimes(1);
});
it("returns an idempotent task's actual later assignee after a handoff",async()=>{
 const body=receipt();body.idempotent=true;body.task.status="reported";body.task.assignee="j-later";stub(body);
 const result=await createProjectTaskFollowup(project,"t-source",input);
 expect(result.task.assignee).toBe("j-later");expect(result.task.status).toBe("reported");expect(fetch).toHaveBeenCalledTimes(1);
});
it("preserves a CAS refusal instead of manufacturing success",async()=>{
 stub({ok:false,error:"source_changed: 原报告已更新"} as never,false);
 await expect(createProjectTaskFollowup(project,"t-source",input)).rejects.toThrow("source_changed: 原报告已更新");
});
it("rejects a late receipt after the account changes",async()=>{
 let finish!:(value:Response)=>void;vi.stubGlobal("fetch",vi.fn(()=>new Promise<Response>(resolve=>{finish=resolve;})));
 const pending=createProjectTaskFollowup(project,"t-source",input);setAssistantContext("another-account");
 finish({ok:true,json:async()=>receipt()} as Response);await expect(pending).rejects.toThrow("account_context_changed");
});
