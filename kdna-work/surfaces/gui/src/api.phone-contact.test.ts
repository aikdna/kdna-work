import { afterEach, expect, it, vi } from "vitest";
import { setAssistantContext, getAssistantPhoneDevices, createAssistantPhoneTask, changeAssistantPhoneConsent, type AssistantPhoneDevice } from "./api";
afterEach(()=>{setAssistantContext();vi.unstubAllGlobals();});
it("rejects missing and changed account context without revealing an old response",async()=>{
 const mock=vi.fn();vi.stubGlobal("fetch",mock);
 await expect(getAssistantPhoneDevices()).rejects.toThrow("account_context_changed");expect(mock).not.toHaveBeenCalled();
 let done!:(response:Response)=>void;mock.mockReturnValue(new Promise<Response>(resolve=>done=resolve));
 setAssistantContext("synthetic-a");const pending=getAssistantPhoneDevices();setAssistantContext("synthetic-b");
 done(new Response(JSON.stringify({ok:true,devices:[{display_name:"A-private"}]})));
 await expect(pending).rejects.toThrow("account_context_changed");
});
it("keeps context in the header and sends only mechanical request fields",async()=>{
 const mock=vi.fn().mockResolvedValue(new Response(JSON.stringify({ok:true,created:true,task:{}})));
 vi.stubGlobal("fetch",mock);setAssistantContext("synthetic-current");
 await createAssistantPhoneTask({device_id:"device",revision:"revision",task_id:"t123456789abc",text:"request"});
 const [url,init]=mock.mock.calls[0];expect(url).not.toContain("synthetic-current");
 expect(new Headers(init.headers).get("X-Assistant-Context")).toBe("synthetic-current");
 expect(JSON.parse(init.body)).toEqual({device_id:"device",revision:"revision",task_id:"t123456789abc",text:"request"});
});
it("does not replay a refused consent mutation",async()=>{
 const mock=vi.fn().mockResolvedValue(new Response(JSON.stringify({ok:false,code:"assistant_device_revision_changed"}),{status:409}));
 vi.stubGlobal("fetch",mock);setAssistantContext("synthetic-current");
 await expect(changeAssistantPhoneConsent({device_id:"d",revision:"old"} as AssistantPhoneDevice)).rejects.toThrow("assistant_device_revision_changed");
 expect(mock).toHaveBeenCalledTimes(1);
});
