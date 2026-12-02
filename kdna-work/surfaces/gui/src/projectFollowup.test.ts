import {expect,it} from "vitest";
import {projectFollowupMembers,projectFollowupSource} from "./projectFollowup";
import type {ProjectDetail} from "./api";
const sid="p123456789abc#j-author#t-source#abcdef123456";
export function followupFixture():ProjectDetail{
 const member=(id:string,name:string,resident_ref=""):ProjectDetail["members"][number]=>({id,name,resident_ref,role_title:"编辑",tenure:"project",role:"editor",domain:"writing",kind:"cowork",icon:"",archived:false,status:"active",reports_to:"",progress:{done:0,total:1},artifacts:1});
 return {ok:true,assistant_managed:false,project:{id:"p123456789abc",title:"社区活动",goal:"原稿和独立检查分开",workspace:"/synthetic/社区活动",status:"active",tasks:[{id:"t-source",project_id:"p123456789abc",title:"活动预算原稿",status:"reported",assignee:"j-reviewer",criteria:["18人的合计准确"],source_author:"j-author",source_attempt:sid,source_report_sha256:"a".repeat(64),runs:[{session_id:"p123456789abc#j-author#t-source#older",status:"reported"},{session_id:sid,status:"reported"}],report:{detail:"原稿内容保留",evidence:{session_id:sid}}}],artifacts:[
 {id:"a-current",task_id:"t-source",path:".project-artifacts/source/预算第二稿.md",source_path:"预算.md",kind:"text/markdown",sha256:"b".repeat(64),produced_by:"j-author",source_session_id:sid},
 {id:"a-old",task_id:"t-source",path:".project-artifacts/source/预算旧稿.md",kind:"text/markdown",sha256:"c".repeat(64),produced_by:"j-author",source_session_id:"p123456789abc#j-author#t-source#older"}]},members:[member("j-author","原作者","resident-a"),member("j-reviewer","真正检查人"),member("j-clone","同一作者的分身","resident-a")],tasks:{reported:1},needs_you:[],artifacts:2};
}
it("binds the real author and attempt after handoff, and excludes earlier registered files",()=>{
 const data=followupFixture(),source=projectFollowupSource(data,data.project.tasks[0])!;
 expect(source.authorId).toBe("j-author");expect(source.author?.name).toBe("原作者");expect(source.attemptNumber).toBe(2);
 expect(source.artifacts.map(row=>row.id)).toEqual(["a-current"]);
 expect(projectFollowupMembers(data,source,"review").map(row=>row.id)).toEqual(["j-reviewer"]);
 expect(projectFollowupMembers(data,source,"revision").map(row=>row.id)).toEqual(["j-author","j-reviewer","j-clone"]);
});
it("legacy report evidence may be absent, but an explicitly conflicting SID is rejected",()=>{
 const data=followupFixture(),task=data.project.tasks[0];task.report!.evidence=undefined;expect(projectFollowupSource(data,task)).not.toBeNull();
 task.report!.evidence={session_id:"foreign"};expect(projectFollowupSource(data,task)).toBeNull();
});
it("does not invent provenance or independent identity for an unknown author",()=>{
 const data=followupFixture();data.members=data.members.filter(row=>row.id!=="j-author");
 const source=projectFollowupSource(data,data.project.tasks[0])!;expect(source.author).toBeUndefined();expect(projectFollowupMembers(data,source,"review")).toEqual([]);
 data.project.tasks[0].source_author=undefined;expect(projectFollowupSource(data,data.project.tasks[0])).toBeNull();
});
it("finds the actual archived author rather than the current assignee",()=>{
 const data=followupFixture();data.archived_members=[{...data.members[0],archived:true}];data.members=data.members.slice(1);
 expect(projectFollowupSource(data,data.project.tasks[0])?.author?.name).toBe("原作者");
});
