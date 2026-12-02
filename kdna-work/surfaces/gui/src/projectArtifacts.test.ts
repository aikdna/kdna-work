import { describe, expect, it } from "vitest";
import { projectArtifactsOf } from "./projectArtifacts";
import type { ProjectArtifactRecord, ProjectDetail, ProjectMemberRow } from "./api";

const sid = "P#editor#task#attempt";
function detail(): ProjectDetail {
  return {ok:true,project:{id:"P",title:"Project",goal:"",status:"active",workspace:"/project",tasks:[{id:"task",title:"Prepare brief",status:"reported",criteria:[],runs:[{session_id:sid,artifact:".project-artifacts/report.md"}]}],artifacts:[{id:"R",task_id:"task",produced_by:"editor",path:".project-artifacts/report.md",kind:"text/markdown",sha256:"hash"}]},members:[],tasks:{reported:1},artifacts:1,needs_you:[]};
}
describe("registered project provenance", () => {
  it("lists registered reports, including hidden paths, without scanning source materials", () => {
    const records = projectArtifactsOf(detail());
    expect(records).toHaveLength(1); expect(records[0].sourceSessionId).toBe(sid); expect(records[0].report).toBe(true);
    expect(projectArtifactsOf(detail(), "other")).toEqual([]);
  });
  it("does not guess the last attempt or accept another employee/task session", () => {
    for (const wrong of ["P#other#task#attempt", "P#editor#other#attempt", "ordinary-session"]) {
      const data = detail(); data.project.tasks[0].runs![0].session_id = wrong;
      expect(projectArtifactsOf(data)[0].sourceSessionId).toBeUndefined();
    }
  });
  it("leaves reused paths and conflicting report evidence unresolved", () => {
    const data = detail();
    data.project.tasks[0].runs!.push({session_id:"P#editor#task#second",artifact:".project-artifacts/report.md"});
    expect(projectArtifactsOf(data)[0].sourceSessionId).toBeUndefined();
    data.project.tasks[0].runs!.pop();
    data.project.tasks[0].report = {artifacts:["R"],evidence:{session_id:"P#editor#task#other"}};
    expect(projectArtifactsOf(data)[0].sourceSessionId).toBeUndefined();
  });
  it("uses a latest report's explicit record ID and evidence for registered non-report files", () => {
    const data = detail(); data.project.tasks[0].runs = [];
    data.project.tasks[0].report = {artifacts:["R"],evidence:{session_id:sid}};
    expect(projectArtifactsOf(data)[0].sourceSessionId).toBe(sid);
    data.project.tasks[0].report.artifacts = ["different-record"];
    expect(projectArtifactsOf(data)[0].sourceSessionId).toBeUndefined();
  });
});

function member(): ProjectMemberRow {
  return {id:"editor",name:"Original editor",tenure:"project",role:"editor",role_title:"Editor",domain:"",resident_ref:"resident-editor",kind:"cowork",icon:"",archived:false,status:"active",reports_to:"",progress:{done:0,total:0},artifacts:1,conversation_session_id:"P#editor#conversation",conversation_writable:true};
}
function delivery(kind:"member_conversation"|"task_attempt"="member_conversation"):ProjectDetail {
  const data=detail();data.members=[member()];
  data.project.artifacts=[{
    id:"delivery",task_id:kind==="task_attempt"?"task":"",produced_by:"editor",
    path:"/project/.project-artifacts/P/deliveries/turn/digest/说明.md",kind:"text/markdown",sha256:"a".repeat(64),
    source_session_id:kind==="task_attempt"?sid:"P#editor#conversation",source_turn_id:"b".repeat(32),source_kind:kind,source_path:"/project/说明.md",
  }];
  return data;
}

describe("explicit project delivery provenance",()=>{
  it("opens a taskless snapshot only through its bound member conversation, with no task inferred",()=>{
    const data=delivery();const record=projectArtifactsOf(data,"editor")[0];
    expect(record.sourceSessionId).toBe("P#editor#conversation");expect(record.path).toBe(data.project.artifacts[0].path);
    expect(record.name).toBe("说明.md");expect(record.report).toBe(false);expect(record.provenance).toBe("Original editor");
    expect(data.project.artifacts[0].task_id).toBe("");expect(projectArtifactsOf(data,"other")).toEqual([]);
    data.project.tasks=[];expect(projectArtifactsOf(data)[0].sourceSessionId).toBe("P#editor#conversation");
  });
  it("keeps a real archived member's historical conversation source readable",()=>{
    const data=delivery();data.project.status="archived";
    data.archived_members=[{...data.members[0],archived:true,status:"ended",conversation_writable:false}];data.members=[];
    expect(projectArtifactsOf(data)[0].sourceSessionId).toBe("P#editor#conversation");
    expect(projectArtifactsOf(data)[0].provenance).toBe("Original editor");
  });
  it("uses the original attempt after handoff and distinguishes its report snapshot from its delivered file",()=>{
    const data=delivery("task_attempt");data.project.tasks[0].assignee="replacement";
    data.project.tasks[0].runs![0].artifact="/project/.project-artifacts/report.md";
    data.archived_members=[{...data.members[0],archived:true,status:"ended"}];data.members=[];
    data.project.tasks[0].report={artifacts:["delivery","execution-report"],evidence:{session_id:sid}};
    data.project.artifacts.push({...data.project.artifacts[0],id:"execution-report",path:"/project/.project-artifacts/P/deliveries/turn/report/report.md",source_path:"/project/.project-artifacts/report.md"});
    const [file,report]=projectArtifactsOf(data);
    expect(file.sourceSessionId).toBe(sid);expect(file.report).toBe(false);
    expect(report.sourceSessionId).toBe(sid);expect(report.report).toBe(true);expect(report.name).toBe("report.md");
  });
  it.each(["source_session_id","source_turn_id","source_kind","source_path"] as const)("does not fall back to a valid legacy report when explicit %s is missing",field=>{
    const data=delivery("task_attempt");const record=data.project.artifacts[0];
    record.path=data.project.tasks[0].runs![0].artifact!;record[field]="";
    const mapped=projectArtifactsOf(data);expect(mapped).toHaveLength(1);expect(mapped[0].registered).toBe(true);
    expect(mapped[0].sourceSessionId).toBeUndefined();expect(mapped[0].path).toBe(record.path);
  });
  it.each([
    ["source_turn_id","not-a-turn"],["source_kind","unknown"],["source_path","relative/说明.md"],
    ["source_path","/project/\0file"],["source_session_id","other#editor#conversation"],
    ["source_session_id","P#other#conversation"],["source_session_id",sid],
  ] as const)("rejects malformed or conflicting %s=%s",(field,value)=>{
    const data=delivery();data.project.artifacts[0][field]=value;
    expect(projectArtifactsOf(data)[0].sourceSessionId).toBeUndefined();
  });
  it("requires the producer's actual stable binding, never a resident alias or inferred task",()=>{
    for(const change of [
      (data:ProjectDetail)=>{data.members[0].conversation_session_id="P#other#conversation";},
      (data:ProjectDetail)=>{data.members[0].conversation_session_id=undefined;},
      (data:ProjectDetail)=>{data.members=[];},
      (data:ProjectDetail)=>{data.project.artifacts[0].produced_by="resident-editor";},
      (data:ProjectDetail)=>{data.project.artifacts[0].task_id="task";},
    ]){const data=delivery();change(data);expect(projectArtifactsOf(data)[0].sourceSessionId).toBeUndefined();}
  });
  it("requires a real exact task attempt and refuses contradictory report evidence",()=>{
    for(const change of [
      (data:ProjectDetail)=>{data.project.tasks=[];},
      (data:ProjectDetail)=>{data.project.tasks[0].runs=[];},
      (data:ProjectDetail)=>{data.project.artifacts[0].source_session_id="P#other#task#attempt";},
      (data:ProjectDetail)=>{data.project.artifacts[0].source_session_id="P#editor#other#attempt";},
      (data:ProjectDetail)=>{data.project.tasks[0].report={artifacts:["delivery"],evidence:{session_id:"P#editor#task#second"}};},
    ]){const data=delivery("task_attempt");change(data);expect(projectArtifactsOf(data)[0].sourceSessionId).toBeUndefined();}
  });
  it("only all-empty source fields keep legacy behavior; malformed explicit values never opt into fallback",()=>{
    const data=detail();Object.assign(data.project.artifacts[0],{source_session_id:"",source_turn_id:"",source_kind:"",source_path:""});
    expect(projectArtifactsOf(data)[0].sourceSessionId).toBe(sid);
    Object.assign(data.project.artifacts[0],{source_turn_id:null} as unknown as Partial<ProjectArtifactRecord>);
    expect(projectArtifactsOf(data)[0].sourceSessionId).toBeUndefined();
  });
});
