import {afterEach,expect,it,vi} from "vitest";
import {openMemberConversation} from "./api";
const response={ok:true,session_id:"p#A#conversation",project_id:"p",member_id:"A",workspace:"/w",agent:"cowork",created:true};
afterEach(()=>vi.unstubAllGlobals());
it("initializes only the exact member and sends no draft or execution payload",async()=>{
  const fetch=vi.fn().mockResolvedValue({ok:true,json:async()=>response});vi.stubGlobal("fetch",fetch);
  await expect(openMemberConversation("p","A")).resolves.toEqual(response);
  expect(fetch.mock.calls[0][0]).toContain("/v1/projects/p/members/A/conversation");expect(fetch.mock.calls[0][1].method).toBe("POST");expect(fetch.mock.calls[0][1].body).toBeUndefined();
});
it.each(["p#A#task#attempt","p#B#conversation","other#A#conversation","p#A#other"])("rejects an unrelated or attempt sid %s",async sid=>{
  vi.stubGlobal("fetch",vi.fn().mockResolvedValue({ok:true,json:async()=>({...response,session_id:sid})}));
  await expect(openMemberConversation("p","A")).rejects.toThrow();
});
it("keeps protected-project refusal visible",async()=>{
  vi.stubGlobal("fetch",vi.fn().mockResolvedValue({ok:false,json:async()=>({ok:false,code:"assistant_project_execution_not_enabled",error:"项目尚未启用执行"})}));
  await expect(openMemberConversation("p","A")).rejects.toThrow("项目尚未启用执行");
});
