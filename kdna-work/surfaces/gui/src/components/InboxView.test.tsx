import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { InboxView } from "./InboxView";
import { initI18n } from "../i18n";

initI18n(); // zh default so t() resolves real strings

// AsyncState migration: the Pending tab must show loading first, an honest
// error (with retry) when the fetch fails — never a fake "nothing pending" —
// and the Unrouted badge keeps null = unknown on failure: it hides rather
// than silently claiming 0.

function stubFetch(opts: { inboxFail?: boolean; unroutedFail?: boolean; unrouted?: number }) {
  const fn = vi.fn(async (url: string) => {
    const u = String(url);
    if (u.includes("/v1/inbox/routing")) {
      return { ok: true, json: async () => ({ bindings: [] }) } as Response;
    }
    if (u.includes("/v1/unrouted")) {
      if (opts.unroutedFail) throw new Error("backend down");
      return {
        ok: true,
        json: async () => ({
          items: Array.from({ length: opts.unrouted ?? 0 }, (_, i) => ({
            source: `src-${i}`,
            sender: "x",
            text: "t",
            reason: "r",
            ts: 0,
          })),
        }),
      } as Response;
    }
    if (u.includes("/v1/inbox")) {
      if (opts.inboxFail) throw new Error("backend down");
      return { ok: true, json: async () => ({ items: [] }) } as Response;
    }
    return { ok: true, json: async () => ({}) } as Response;
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("InboxView honest async states (AsyncState migration)", () => {
  it("shows loading before the first fetch settles", () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {}))); // never settles
    render(<InboxView onOpenSession={() => {}} />);
    expect(screen.getByTestId("inbox-pending-loading")).toBeTruthy();
    expect(screen.queryByText("没有待处理事项。")).toBeNull();
  });

  it("a failed pending-list fetch renders an error with retry, never a fake empty", async () => {
    stubFetch({ inboxFail: true });
    render(<InboxView onOpenSession={() => {}} />);
    await waitFor(() => {
      expect(screen.getByTestId("inbox-pending-error")).toBeTruthy();
    });
    expect(screen.queryByText("没有待处理事项。")).toBeNull();

    // retry re-runs the same loader
    stubFetch({});
    fireEvent.click(screen.getByTestId("inbox-pending-error-retry"));
    await waitFor(() => {
      expect(screen.getByText("没有待处理事项。")).toBeTruthy();
    });
  });

  it("a known unrouted count shows the ⚠ badge", async () => {
    stubFetch({ unrouted: 3 });
    render(<InboxView onOpenSession={() => {}} />);
    await waitFor(() => {
      expect(screen.getByText(/⚠\s*3/)).toBeTruthy();
    });
  });

  it("a failed unrouted-count fetch hides the badge (null = unknown), never shows 0", async () => {
    stubFetch({ unroutedFail: true });
    render(<InboxView onOpenSession={() => {}} />);
    // the pending list still settles (its fetch is independent)
    await waitFor(() => {
      expect(screen.getByText("没有待处理事项。")).toBeTruthy();
    });
    expect(screen.queryByText(/⚠/)).toBeNull();
  });
});

it('opens private worker attention in its project, never as an editable conversation',async()=>{
 const onOpenProject=vi.fn(),onOpenSession=vi.fn();
 vi.stubGlobal('fetch',vi.fn(async(url:string)=>({ok:true,json:async()=>String(url).includes('/v1/inbox?')?{items:[{id:'owned-item',session_id:'worker',kind:'approval',title:'允许写说明？',body:'说明',state:'pending',resolution:null,inbox:'default',created_at:'',resolved_at:null,session_navigation:'project',assistant_project:{project_id:'p123456789abc',task_id:'task-one',project_title:'说明项目',task_title:'核对说明',member_name:'编辑',source_session:'main'}}]}:{}})));
 render(<InboxView onOpenSession={onOpenSession} onOpenProject={onOpenProject}/>);
 fireEvent.click(await screen.findByRole('button',{name:/说明项目 · 编辑/}));
 expect(onOpenProject).toHaveBeenCalledWith('p123456789abc','task-one');expect(onOpenSession).not.toHaveBeenCalled();
});

it('a parked folder request shows the same folder and scope as the live card (restored after a restart)',async()=>{
  // WF-23 (Owner 2026-09-25, advisor journey): after a restart the restored folder card lost the
  // path and the read/write scope the live card shows, and wore the backend's English one-liner.
  // The decision is the same one, so the information must be the same one.
  const posts:Array<{resolution?:string}>=[];
  vi.stubGlobal('fetch',vi.fn(async(url:string,init?:RequestInit)=>{
    const u=String(url);
    if(u.includes('/v1/inbox/routing')) return {ok:true,json:async()=>({bindings:[]})} as Response;
    if(u.includes('/v1/unrouted')) return {ok:true,json:async()=>({items:[]})} as Response;
    if(init?.method==='POST'){posts.push(JSON.parse(String(init.body||'{}')));return {ok:true,json:async()=>({ok:true})} as Response;}
    if(u.includes('/v1/inbox')) return {ok:true,json:async()=>({items:[{id:'parked-folder',session_id:'main',kind:'directory',title:'Grant access to a folder?',body:'你要把那一行写到这个目录里',state:'pending',resolution:null,inbox:'default',created_at:'',resolved_at:null,allow_text:true,data:{path:'/Users/example/experiment',writable:true}}]})} as Response;
    return {ok:true,json:async()=>({})} as Response;
  }));
  render(<InboxView onOpenSession={()=>{}}/>);
  expect(await screen.findByText('Agent 正在请求访问一个文件夹')).toBeTruthy();
  expect(screen.queryByText('Grant access to a folder?')).toBeNull();
  expect((await screen.findByTestId('inbox-directory-path')).textContent).toBe('/Users/example/experiment');
  expect((await screen.findByTestId('inbox-directory-access')).textContent).toBe('允许写入（读写）');
  fireEvent.click(screen.getByText('授权'));
  await waitFor(()=>expect(posts.some(p=>String(p.resolution||'').includes('"writable":true'))).toBe(true));
});

it('a parked project delegation keeps the project-scope answer (restored after a restart)',async()=>{
  // Owner 2026-09-25: a delegation parked in 待回应 — including one restored after the app was
  // quit and reopened — offered only "allow once / deny", so the same decision the live card
  // presents (authorize the project once) was silently missing from this copy.
  const posts:Array<{resolution?:string}>=[];
  vi.stubGlobal('fetch',vi.fn(async(url:string,init?:RequestInit)=>{
    const u=String(url);
    if(u.includes('/v1/inbox/routing')) return {ok:true,json:async()=>({bindings:[]})} as Response;
    if(u.includes('/v1/unrouted')) return {ok:true,json:async()=>({items:[]})} as Response;
    if(init?.method==='POST'){posts.push(JSON.parse(String(init.body||'{}')));return {ok:true,json:async()=>({ok:true})} as Response;}
    if(u.includes('/v1/inbox')) return {ok:true,json:async()=>({items:[{id:'parked-delegation',session_id:'main',kind:'approval',title:'启动项目 “费用汇总工具”',body:'new project scope needs your approval',state:'pending',resolution:null,inbox:'default',created_at:'',resolved_at:null,allow_text:true,data:{tool:'delegate_project_task',arguments:{title:'费用汇总工具',request_key:'expense-summary-cli-v1'},reason:'new project scope needs your approval'}}]})} as Response;
    return {ok:true,json:async()=>({})} as Response;
  }));
  render(<InboxView onOpenSession={()=>{}}/>);
  fireEvent.click(await screen.findByTestId('approval-project-scope'));
  await waitFor(()=>expect(posts.some(p=>p.resolution==='project_scope')).toBe(true));
});


it('R3: a refused resolution shows the reason without the String(error) prefix',async()=>{
  // R3 语言一致（读于 378cb4d9）：`setResponseError(String(error))` 把 JS 的 `Error: ` 前缀
  // 一起摆到 alert 里。断言人看到的是**服务器那句原因本身**。
  vi.stubGlobal('fetch',vi.fn(async(url:string,init?:RequestInit)=>{
    const u=String(url);
    if(u.includes('/v1/inbox/routing')) return {ok:true,json:async()=>({bindings:[]})} as Response;
    if(u.includes('/v1/unrouted')) return {ok:true,json:async()=>({items:[]})} as Response;
    if(init?.method==='POST') return {ok:false,status:500,json:async()=>({ok:false,error:'处理没有成功'})} as Response;
    if(u.includes('/v1/inbox')) return {ok:true,json:async()=>({items:[{id:'parked-delegation',session_id:'main',kind:'approval',title:'启动项目 “费用汇总工具”',body:'new project scope needs your approval',state:'pending',resolution:null,inbox:'default',created_at:'',resolved_at:null,allow_text:true,data:{tool:'delegate_project_task',arguments:{title:'费用汇总工具',request_key:'expense-summary-cli-v1'},reason:'new project scope needs your approval'}}]})} as Response;
    return {ok:true,json:async()=>({})} as Response;
  }));
  render(<InboxView onOpenSession={()=>{}}/>);
  fireEvent.click(await screen.findByTestId('approval-project-scope'));
  const alert = await screen.findByRole('alert');
  expect(alert.textContent).toContain('处理没有成功');
  expect(alert.textContent).not.toContain('Error: ');
});

it('WF-29: the restart notice carries a one-click resume, and a refusal is visible',async()=>{
  // The notice used to end with "请在对话里说「接着把它做完」" — a sentence the person had to retype.
  // Owner's judgement: making the continuation one action. The click must really call the route,
  // and a refusal must show its reason on the card instead of doing nothing.
  const posts:Array<{url:string,body:string}>=[];
  let fail = true;
  vi.stubGlobal('fetch',vi.fn(async(url:string,init?:RequestInit)=>{
    const u=String(url);
    if(u.includes('/v1/inbox/routing')) return {ok:true,json:async()=>({bindings:[]})} as Response;
    if(u.includes('/v1/unrouted')) return {ok:true,json:async()=>({items:[]})} as Response;
    if(u.includes('/v1/projects/') && u.endsWith('/continue')){
      posts.push({url:u,body:String(init?.body||'')});
      return fail ? {ok:false,status:403,json:async()=>({ok:false,error:'项目当前不可续工'})} as Response
                  : {ok:true,json:async()=>({ok:true,started:true})} as Response;
    }
    if(init?.method==='POST')return {ok:true,json:async()=>({ok:true})} as Response;
    if(u.includes('/v1/inbox')) return {ok:true,json:async()=>({items:[{id:'n1',session_id:'main',kind:'notification',title:'项目「费用汇总」已因 Work 重启停止',body:'要接着做，请在对话里说「接着把它做完」——项目文件和已完成的部分都还在。',state:'pending',resolution:null,inbox:'default',created_at:'',resolved_at:null,allow_text:true,data:{action:'continue_project',project_id:'p59ea75d56867',task_id:'t-1'}}]})} as Response;
    return {ok:true,json:async()=>({})} as Response;
  }));
  render(<InboxView onOpenSession={()=>{}}/>);
  fireEvent.click(await screen.findByTestId('continue-project'));
  await waitFor(()=>expect(posts.some(p=>p.url.includes('/v1/projects/p59ea75d56867/continue'))).toBe(true));
  expect(await screen.findByText('项目当前不可续工')).toBeTruthy();
  fail = false;
  fireEvent.click(screen.getByTestId('continue-project'));
  await waitFor(()=>expect(posts.length).toBe(2));
  await waitFor(()=>expect(screen.queryByText('项目当前不可续工')).toBeNull());
});
