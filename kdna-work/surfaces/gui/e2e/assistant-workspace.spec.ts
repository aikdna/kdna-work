import {test,expect,sendAppEvent, openWorkTool } from './fixtures';
import type {Page,WebSocketRoute} from '@playwright/test';
import {assertSubpageChrome} from './subpage-contract';
import path from 'node:path';
const out=process.env.KDNA_ASSISTANT_CAPTURE || 'test-results/assistant-workspace';

async function openAssistantSection(page: Page, section: 'plans' | 'memories' | 'responses') {
  const item = page.getByTestId(`assistant-nav-${section}`);
  if (!await item.isVisible()) {
    const back = page.getByTestId('assistant-card-back');
    if (await back.isVisible()) {
      await back.click();
    } else {
      await page.getByTestId('assistant-card-toggle').click();
    }
  }
  await item.click();
}

test('project work updates the same disclosure, confirms scope, and opens a saved file after interruption', async ({page}) => {
  await page.setViewportSize({width:1280,height:830});
  await page.addInitScript(() => {
    localStorage.setItem('openwork-language','zh');
    localStorage.setItem('openwork-theme','dark');
  });
  const identity={id:'sa-'+'e'.repeat(32),name:'研发助手',created_at:1,updated_at:1};
  const sid='assistant-course-test';
  const project='p123456789abc';
  const attempt=project+'#j-writer#lesson#first';
  const file='课程大纲.md';
  let updates: object[]=[];
  let socket: WebSocketRoute | undefined;
  const sent: Record<string,unknown>[]=[];
  await page.route('**/v1/super-assistant',route=>route.fulfill({json:{ok:true,authenticated:true,identity,context:'course-test',capabilities:{conversation:true}}}));
  await page.route('**/v1/super-assistant/conversation',route=>route.fulfill({json:{ok:true,session_id:sid,workspace:''}}));
  await page.route('**/v1/super-assistant/project-updates',route=>route.fulfill({json:{updates}}));
  await page.route(`**/v1/sessions/${sid}/messages`,route=>route.fulfill({json:{messages:[{role:'user',content:'帮我建一个写作课程研发项目'}]}}));
  await page.route(`**/v1/sessions/${encodeURIComponent(attempt)}/artifacts`,route=>route.fulfill({json:{artifacts:[{path:file,name:file,kind:'text',size:70,modified_at:1}]}}));
  await page.route(`**/v1/sessions/${encodeURIComponent(attempt)}/artifacts/read?**`,route=>route.fulfill({json:{ok:true,path:file,kind:'markdown',content:'# 可继续使用的课程大纲'}}));
  await page.routeWebSocket(/\/ws\/session\//, ws => {
    if (!new URL(ws.url()).pathname.endsWith('/'+sid)) return;
    socket=ws;
    ws.onMessage(raw=>sent.push(JSON.parse(String(raw))));
    ws.send(JSON.stringify({type:'ready',data:{mode:'interactive'}}));
  });
  await page.goto('/');
  await page.getByTestId('nav-super-assistant').click();
  await expect(page.getByText('帮我建一个写作课程研发项目',{exact:true})).toBeVisible();
  await expect.poll(()=>!!socket).toBe(true);
  const emit=(type:string,data:object={})=>socket!.send(JSON.stringify({type,data}));
  const search={tool_call_id:'find',name:'search_tools',arguments:{query:'课程研发'}};
  emit('turn_start');
  emit('tool_proposed',search);
  emit('tool_started',search);
  const activity=page.getByTestId('assistant-turn-activity');
  const summary=activity.locator('summary');
  await expect(summary).toContainText('查找工具');
  await expect(activity).not.toHaveAttribute('open','');
  await summary.evaluate(node=>{node.dataset.testActivityAnchor='same';});
  emit('tool_finished',{...search,status:'ok',result_preview:'找到课程研发工具'});
  emit('assistant_message',{text:'我会准备项目目标和交付要求。'});
  const question={prompt_id:'audience',prompt_kind:'question',session_id:sid};
  emit('question_requested',{...question,question:'课程面向谁？',options:['职场新人'],allow_text:false});
  await expect(summary).toContainText('需要你补充');
  await expect(summary).toHaveAttribute('data-test-activity-anchor','same');
  await expect(page.getByTestId('composer-dock-full')).toBeHidden();
  await page.getByRole('button',{name:'职场新人',exact:true}).click();
  await expect.poll(()=>sent.filter(frame=>frame.type==='question_response').length).toBe(1);
  emit('prompt_response_accepted',{...question,resolution:'职场新人'});

  const launch={prompt_id:'launch',prompt_kind:'approval',session_id:sid};
  const delegation={tool_call_id:'delegate',name:'delegate_project_task',arguments:{
    title:'写作课程研发',instructions:'课程计划。\n'.repeat(64)+'最后一条验收要求。',
    role_title:'课程研发',independent_review:true,execution_policy:'project-local-trusted',
  }};
  emit('tool_proposed',delegation);
  emit('permission_required',{...delegation,...launch,reason:'new project scope needs your approval'});
  const consent=page.getByTestId('approval-project-scope');
  await expect(consent).toBeVisible();
  await expect(page.getByTestId('composer-dock-full')).toBeVisible();
  await expect(summary).toContainText('等待你确认启动项目');
  await expect(activity).toHaveCount(1);
  await expect(page.locator('.approval-plan-text')).toBeHidden();
  await page.screenshot({path:path.join(out,'project-approval-dark.png')});
  await page.setViewportSize({width:850,height:550});
  await page.locator('.approval-disclosure > summary').click();
  await expect(page.locator('.approval-plan-text')).toContainText('最后一条验收要求');
  await expect(consent).toBeInViewport();
  await consent.click();
  await expect(consent).toBeDisabled();
  await expect.poll(()=>sent.filter(frame=>frame.prompt_id==='launch').length).toBe(1);
  expect(sent.find(frame=>frame.prompt_id==='launch')).toMatchObject({decision:'project_scope'});
  emit('prompt_response_accepted',{...launch,resolution:'project_scope'});
  emit('tool_started',delegation);
  emit('tool_finished',{...delegation,status:'ok'});
  emit('turn_done');
  await expect(consent).toHaveCount(0);
  await expect(summary).toContainText('工作过程');
  await expect(summary).toHaveAttribute('data-test-activity-anchor','same');
  await summary.focus();
  await summary.press('Enter');
  await expect(activity.locator('.operation-row')).toHaveCount(3);
  await expect(activity.locator('.operation-row').first()).toContainText('查找工具');
  await expect(activity.locator('.operation-row').last()).toContainText('已批准');
  await page.setViewportSize({width:1280,height:830});
  await page.screenshot({path:path.join(out,'project-work-expanded.png')});

  updates=[{id:project,project_id:project,task_id:'lesson',attempt_id:attempt,title:'写作课程研发',
    state:'interrupted',phase:'implementation',summary:'技术详情',review_status:null,accepted:false,waiting_for:[],
    failed_reason:'isolated execution backend unavailable: fixture details'}];
  await sendAppEvent(page,{type:'data_changed',data:{scope:'projects'}});
  await expect(page.getByTestId('project-failure-reason')).toContainText('隔离执行环境不可用');
  await page.getByText('查看已保存的工作文件',{exact:true}).click();
  await page.getByRole('button',{name:file,exact:true}).click();
  await expect(page.getByText('可继续使用的课程大纲',{exact:true})).toBeVisible();
});

// This is a conversation, not a PageShell subpage. Preserve the same strength of
// title/axis/control/hit-target/overflow checks on the shared session header and
// body, while allowing a real auxiliary dialog to own focus temporarily.
async function assertAssistantConversationChrome(page:Page,context:string,auxiliaryModal=false) {
 await expect.poll(()=>page.evaluate(modal=>{
  const issues:string[]=[];
  const visible=(element:Element)=>{const box=element.getBoundingClientRect(),style=getComputedStyle(element);return box.width>0&&box.height>0&&style.visibility!=="hidden"&&style.display!=="none";};
  const all=(selector:string,root:ParentNode=document)=>[...root.querySelectorAll<HTMLElement>(selector)].filter(visible);
  const chats=all('.main-chat');if(chats.length!==1)return [`CHAT_COUNT:${chats.length}`];
  const chat=chats[0],rect=chat.getBoundingClientRect(),heads=all('[data-testid="session-head"]',chat);
  if(heads.length!==1)return [`CHAT_HEADER_COUNT:${heads.length}`];
  const head=heads[0],header=head.getBoundingClientRect();
  if(chat.closest('.page-shell')||all('.assistant-conversation, .assistant-conversation-canvas').length)issues.push('CHAT_SEPARATE_SHELL');
  if(Math.abs(header.top-rect.top)>1||Math.abs(header.height-48)>1||Math.abs(header.right-rect.right)>1)issues.push('CHAT_HEADER_AXIS');
  const titles=all('[data-testid="session-title"]',head);if(titles.length!==1)issues.push(`CHAT_TITLE_COUNT:${titles.length}`);
  for(const title of titles){const r=title.getBoundingClientRect();if(!title.textContent?.trim()||r.top<header.top||r.bottom>header.bottom||r.left<header.left||r.right>header.right)issues.push('CHAT_TITLE_LOCATION');}
  const roles=all('.assistant-top-action');if(roles.length!==2)issues.push(`CHAT_ROLE_ACTIONS:${roles.length}`);
  for(const action of roles)if(!head.contains(action))issues.push('CHAT_ROLE_ACTION_LOCATION');
  if(all('[data-testid="session-action-panel"]',head).length!==1)issues.push('CHAT_BROWSER_DOOR');
  const dialogs=all('.assistant-session-panel[role="dialog"]');if(dialogs.length!==(modal?1:0))issues.push('CHAT_AUXILIARY_MODAL');
  for(const control of all('button, a[href], [role="button"]',head)){
   const r=control.getBoundingClientRect();
   const labelled=(control.getAttribute('aria-labelledby')||'').split(/\s+/).map(id=>document.getElementById(id)?.textContent||'').join(' ');
   const name=control.getAttribute('aria-label')||labelled.trim()||control.textContent?.trim()||control.getAttribute('title');
   if(!name?.trim())issues.push('CHAT_CONTROL_NAME');
   if(r.width<24||r.height<24)issues.push('CHAT_CONTROL_TARGET');
   if(r.top<header.top-1||r.bottom>header.bottom+1||r.left<header.left-1||r.right>header.right+1)issues.push('CHAT_CONTROL_LOCATION');
   if(!modal&&!(control instanceof HTMLButtonElement&&control.disabled)){
    const hit=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);if(!hit||!control.contains(hit))issues.push('CHAT_CONTROL_OCCLUDED');
   }
  }
  const body=chat.querySelector('.main-chat-body'),column=chat.querySelector('.main-column'),dock=chat.querySelector('.composer-dock');
  if(!body||!column||!dock||column.parentElement!==body||!column.contains(dock))issues.push('CHAT_SHARED_BODY_DOCK');
  if(column&&dock){const c=column.getBoundingClientRect(),d=dock.getBoundingClientRect();if(d.left<c.left-1||d.right>c.right+1||d.bottom>innerHeight+1)issues.push('CHAT_INPUT_BOUNDS');}
  for(const region of all('.main-scroll',chat))if(region.scrollWidth>region.clientWidth+1)issues.push('CHAT_CONTENT_OVERFLOW');
  if(document.documentElement.scrollWidth>innerWidth+1)issues.push('CHAT_DOCUMENT_OVERFLOW');
  return [...new Set(issues)];
 },auxiliaryModal),{message:context,timeout:5000}).toEqual([]);
}
test('reload resumes the continuous assistant without opening an ordinary thread, and respects a later ordinary selection',async({page})=>{
 const identity={id:'sa-'+'c'.repeat(32),name:'恢复验收助手',created_at:1,updated_at:1};
 const session={session_id:'assistant-reopen',title:'持续对话',workspace:'',agent:'cowork',model:'synthetic',mode:'interactive',messages:2,updated_at:null,assistant_id:identity.id};
 const ordinary={session_id:'ordinary-reopen',title:'普通工作记录',workspace:'',agent:'cowork',model:'synthetic',mode:'interactive',messages:2,updated_at:'2026-09-24'};
 let failOpen=false;const sockets:string[]=[];
 page.on('websocket',ws=>sockets.push(ws.url()));
 await page.addInitScript(()=>{localStorage.setItem('openwork-language','zh');});
 await page.route('**/v1/super-assistant',r=>r.fulfill({json:{ok:true,authenticated:true,identity,context:'synthetic-reopen-context',capabilities:{conversation:true}}}));
 await page.route('**/v1/super-assistant/conversation',r=>r.fulfill(failOpen?{status:503,json:{ok:false,code:'workspace_unavailable'}}:{json:{ok:true,session_id:session.session_id,workspace:''}}));
 await page.route('**/v1/super-assistant/workspace**',r=>r.fulfill({json:{ok:true,entries:[]}}));
 await page.route('**/v1/sessions',r=>r.fulfill({json:{sessions:[ordinary]}}));
 await page.route('**/v1/sessions/assistant-reopen/messages',r=>r.fulfill({json:{messages:[{role:'user',content:'保留我的持续对话'},...Array.from({length:16},(_,i)=>({role:'assistant',content:`历史第 ${i+1} 条：已经保存的进展和用户反馈需要保留，重新打开时仍能回到最后的消息。`})),{role:'assistant',content:'接着之前的事情。'}]}}));
 await page.route('**/v1/sessions/ordinary-reopen/messages',r=>r.fulfill({json:{messages:[{role:'assistant',content:'普通任务正文'}]}}));
 await page.goto('/');await page.getByTestId('nav-super-assistant').click();
 await expect(page.getByText('保留我的持续对话',{exact:true})).toBeVisible();
 sockets.length=0;await page.reload();
 await expect(page.getByText('保留我的持续对话',{exact:true})).toBeVisible();
 await expect(page.getByTestId('nav-super-assistant')).toHaveAttribute('aria-current','page');
 await expect(page.getByText('接着之前的事情。',{exact:true})).toBeInViewport();
 await page.screenshot({path:path.join(out,'reloaded-bottom.png')});
 expect(sockets.some(url=>url.includes(ordinary.session_id))).toBe(false);
 await assertAssistantConversationChrome(page,'assistant-reloaded');
 // Backend failure must stay at the named assistant entry with explicit Retry,
 // not silently select another conversation or send anything.
 failOpen=true;await page.reload();await expect(page.getByTestId('assistant-entry-state')).toBeVisible();
 await expect(page.getByText('普通任务正文',{exact:true})).toHaveCount(0);
 failOpen=false;await page.getByRole('button',{name:'重试',exact:true}).click();
 await expect(page.getByText('保留我的持续对话',{exact:true})).toBeVisible();
 await page.getByText('普通工作记录',{exact:true}).click();
 await expect(page.getByText('普通任务正文',{exact:true})).toBeVisible();
 await page.reload();await expect(page.getByText('普通任务正文',{exact:true})).toBeVisible();
 await expect(page.getByTestId('nav-super-assistant')).not.toHaveAttribute('aria-current','page');
});
test('continuous assistant, editable records, responses and compact navigation',async({page})=>{
 test.setTimeout(90000);
 await page.setViewportSize({width:1360,height:860});
 await page.addInitScript(()=>{localStorage.setItem('openwork-language','zh');localStorage.setItem('openwork-theme','dark');});
 const identity={id:'sa-'+'a'.repeat(32),name:'小零',created_at:1,updated_at:1};
 const session={session_id:'assistant-continuous',title:'连续对话',workspace:'',agent:'cowork',model:'synthetic',mode:'interactive',messages:2,updated_at:null,assistant_id:identity.id};
 let entries:any[]=[{id:'plan-one',kind:'plan',title:'准备周五的课程分享',content:'围绕“把问题说清楚”，准备三分钟开场。\n相关项目继续在工作区推进。',due_at:'2026-09-25T08:00:00Z',status:'active',revision:'r1',created_at:1,updated_at:1},{id:'old-plan',kind:'plan',title:'确认分享主题',content:'已经选定：把问题说清楚。',due_at:'2026-09-23T08:00:00Z',status:'completed',revision:'r1',created_at:1,updated_at:1},{id:'memory-one',kind:'memory',title:'给方案时明确推荐一个',content:'说明取舍，让我知道你为什么这样建议。',due_at:'',status:'active',revision:'r1',created_at:1,updated_at:1}];
 let opens=0,failed=false,failOpen=false;
 await page.route('**/v1/super-assistant',r=>r.fulfill({json:{ok:true,authenticated:true,identity,context:'synthetic-assistant-desk',capabilities:{conversation:true,memory:false,judgment:false,learning:false}}}));
 await page.route('**/v1/super-assistant/conversation',r=>{opens++;if(failOpen){failOpen=false;return r.fulfill({status:503,json:{ok:false,code:'workspace_unavailable'}});}return r.fulfill({json:{ok:true,session_id:session.session_id,workspace:''}});});
 await page.route('**/v1/super-assistant/workspace**',r=>{
  const method=r.request().method();if(method==='GET')return r.fulfill({json:{ok:true,entries}});
  const body=r.request().postDataJSON();const id=r.request().url().split('/').pop();
  if(method==='PATCH'&&!failed){failed=true;return r.fulfill({status:503,json:{ok:false,code:'workspace_unavailable'}});}
  if(method==='DELETE'){entries=entries.filter(e=>e.id!==id);return r.fulfill({json:{ok:true}});}
  const value={...body,id:method==='PATCH'?id:'new-record',revision:'r2',created_at:1,updated_at:2};entries=[value,...entries.filter(e=>e.id!==value.id)];return r.fulfill({json:{ok:true,entry:value}});
 });
 await page.route('**/v1/super-assistant/sessions',r=>r.fulfill({json:{sessions:[session]}}));
 await page.route('**/v1/sessions/assistant-continuous/messages',r=>r.fulfill({json:{messages:[{role:'user',content:'这周我想准备一场课程分享。'},{role:'assistant',content:'好，我们接着准备。先把想讲清楚的那个问题定下来，再安排内容。\n\n```text\n'+('待检查的长文件路径与完整命令_'.repeat(24))+'\n```'}]}}));
 await page.goto('/');await page.getByTestId('nav-super-assistant').click();
 await expect(page.locator('.assistant-session-panel')).toBeHidden();await expect(page.locator('.assistant-top-action')).toHaveCount(2);await expect(page.getByTestId('assistant-rail')).toHaveCount(0);await expect(page.getByTestId('session-action-panel')).toBeVisible();await assertAssistantConversationChrome(page,'assistant-conversation');
 await expect(page.getByText('这周我想准备一场课程分享。',{exact:true})).toBeVisible();
 await page.screenshot({path:path.join(out,'wide-dark.png')});
 await expect(page.getByTestId('composer-wrap').getByTestId('permission-menu')).toHaveCount(0);
 await expect(page.getByTestId('composer-wrap').locator('.dd')).toHaveCount(0);
 await page.getByTestId('assistant-card-toggle').click();
 await expect(page.getByTestId('assistant-nav-plans').locator('.assistant-card-nav-count')).toHaveText('1');
 await openAssistantSection(page, 'plans');
 const conversation=await page.locator('.main-chat .main-column').boundingBox();const floating=await page.locator('.assistant-session-panel').boundingBox();
 expect(conversation!.width).toBeGreaterThan(400);expect(conversation!.x+conversation!.width).toBeLessThanOrEqual(floating!.x);
 const message=await page.getByText('好，我们接着准备。先把想讲清楚的那个问题定下来，再安排内容。',{exact:true}).boundingBox();expect(message!.x+message!.width).toBeLessThanOrEqual(floating!.x);const code=await page.locator('.main-chat .main-column pre').boundingBox();expect(code!.x+code!.width).toBeLessThanOrEqual(floating!.x);const input=await page.locator('.main-chat .main-column .composer').boundingBox();expect(input!.x+input!.width).toBeLessThanOrEqual(floating!.x);await page.screenshot({path:path.join(out,'plans-floating.png')});
 await page.getByRole('button',{name:/准备周五的课程分享/}).click();await page.getByRole('button',{name:'编辑',exact:true}).click();
 await page.getByLabel('名称',{exact:true}).fill('周五分享：先讲清楚问题');await page.getByRole('button',{name:'保存',exact:true}).click();await expect(page.getByRole('alert')).toContainText('未能保存');
 await page.getByTestId('assistant-more').click();await expect(page.getByRole('heading',{name:'模型与权限',exact:true})).toBeVisible();await page.locator('.assistant-panel-heading').getByRole('button',{name:'关闭',exact:true}).click();await expect(page.locator('.assistant-session-panel')).toBeHidden();await expect(page.getByTestId('assistant-more')).toBeFocused();
 await openAssistantSection(page, 'plans');await expect(page.getByLabel('名称',{exact:true})).toHaveValue('周五分享：先讲清楚问题');await page.getByRole('button',{name:'保存',exact:true}).click();await expect(page.getByRole('heading',{name:'周五分享：先讲清楚问题'})).toBeVisible();
 await page.screenshot({path:path.join(out,'plan-detail.png')});
 await page.getByRole('button',{name:'返回列表',exact:true}).click();await page.getByRole('button',{name:'已结束',exact:true}).click();await expect(page.getByText('确认分享主题',{exact:true})).toBeVisible();
 await openAssistantSection(page, 'memories');await page.getByRole('button',{name:/给方案时明确推荐一个/}).click();await page.getByRole('button',{name:'编辑',exact:true}).click();
 await page.getByLabel('记住的内容').fill('对外正式，对内直接自然。');await page.getByRole('button',{name:'保存',exact:true}).click();await expect(page.getByText('对外正式，对内直接自然。',{exact:true})).toBeVisible();
 await page.screenshot({path:path.join(out,'memory-detail.png')});await page.getByRole('button',{name:'删除',exact:true}).click();await page.getByRole('button',{name:'删除',exact:true}).click();await expect(page.getByText('从一条值得记住的事开始',{exact:true})).toBeVisible();
 await openAssistantSection(page, 'responses');await expect(page.getByText('暂时没有需要你回应的事')).toBeVisible();
 const composer=page.getByTestId('composer-wrap').locator('textarea');await composer.fill('保留这段未发送的想法');
 await page.getByTestId('nav-super-assistant').click();await expect(composer).toHaveValue('保留这段未发送的想法');expect(opens).toBe(1);
 await page.getByTestId('composer-wrap').locator('input[type=file]').setInputFiles({name:'draft.txt',mimeType:'text/plain',buffer:Buffer.from('保留附件')});await expect(page.getByText('draft.txt',{exact:true})).toBeVisible();
 await openWorkTool(page, 'nav-employees');await expect(page.locator('.assistant-session-panel')).toBeHidden();await expect(page.getByTestId('assistant-card-toggle')).toBeHidden();failOpen=true;await page.getByTestId('nav-super-assistant').click();await expect(page.getByTestId('assistant-entry-state')).toBeVisible();await expect(page.getByRole('tab',{name:'历史',exact:true})).toHaveCount(0);await page.getByRole('button',{name:'重试',exact:true}).click();
 await expect(composer).toHaveValue('保留这段未发送的想法');await expect(page.getByText('draft.txt',{exact:true})).toBeVisible();expect(opens).toBe(3);
 await page.getByTestId('assistant-microphone').click();await expect(page.getByText('当前浏览器不支持录音。可使用桌面应用中已配置的语音输入。')).toBeVisible();
 await page.getByTestId('assistant-more').click();await expect(page.getByRole('heading',{name:'模型与权限',exact:true})).toBeVisible();await page.locator('.assistant-session-settings .dd > button').click();await expect(page.locator('.assistant-session-settings .dd-menu')).toBeVisible();await page.keyboard.press('Escape');await expect(page.locator('.assistant-session-settings .dd-menu')).toHaveCount(0);await expect(page.locator('.assistant-session-panel')).toBeVisible();await page.getByTestId('permission-menu').click();await expect(page.getByTestId('mode-menu')).toBeVisible();await page.keyboard.press('Escape');await expect(page.getByTestId('mode-menu')).toHaveCount(0);await expect(page.getByTestId('permission-menu')).toBeFocused();await page.getByTestId('permission-menu').click();await page.screenshot({path:path.join(out,'settings-permissions.png')});await page.getByTestId('mode-menu').getByRole('button',{name:/每步先问我/}).click();await page.screenshot({path:path.join(out,'settings-floating.png')});
 await expect(page.getByRole('heading',{name:'模型与权限',exact:true})).toBeVisible();
 await expect(page.locator('.assistant-tabs')).toHaveCount(0);
 await page.locator('.assistant-panel-heading').getByRole('button',{name:'关闭',exact:true}).click();await expect(composer).toHaveValue('保留这段未发送的想法');
 await openAssistantSection(page, 'plans');await page.getByTestId('rail-mode-kdna').click();await expect(page.getByTestId('nav-kdna-library')).toBeVisible();await page.keyboard.press('Escape');await expect(page.getByTestId('rail-mode-kdna')).toBeFocused();await page.getByTestId('rail-mode-work').click();await expect(composer).toHaveValue('保留这段未发送的想法');await assertAssistantConversationChrome(page,'assistant-mode-return');
 await page.setViewportSize({width:740,height:740});await expect(composer).toBeVisible();await assertAssistantConversationChrome(page,'assistant-narrow');await page.screenshot({path:path.join(out,'narrow-conversation.png')});
 await openAssistantSection(page, 'plans');await expect(page.locator('.assistant-session-panel')).toBeVisible();await expect(composer).toBeVisible();await assertAssistantConversationChrome(page,'assistant-narrow-panel',true);await expect(page.locator('.assistant-session-panel')).toHaveAttribute('role','dialog');await expect(page.locator('.assistant-session-panel')).toHaveAttribute('aria-modal','true');expect(await page.locator('.main-chat .main-column').evaluate(el=>(el as HTMLElement).inert)).toBe(true);await expect.poll(()=>page.locator('.assistant-session-panel').evaluate(el=>el.contains(document.activeElement))).toBe(true);await page.keyboard.press('Shift+Tab');await expect.poll(()=>page.locator('.assistant-session-panel').evaluate(el=>el.contains(document.activeElement))).toBe(true);await page.screenshot({path:path.join(out,'narrow-panel.png')});
 await page.keyboard.press('Escape');await expect(page.locator('.assistant-session-panel')).toBeHidden();await expect(page.getByTestId('assistant-card-toggle')).toBeFocused();expect(await page.locator('.main-chat .main-column').evaluate(el=>(el as HTMLElement).inert)).toBe(false);await expect(composer).toBeEditable();await expect(composer).toHaveValue('保留这段未发送的想法');
 await page.setViewportSize({width:1360,height:860});await page.evaluate(()=>document.documentElement.setAttribute('data-theme','light'));await openAssistantSection(page, 'plans');await page.getByRole('button',{name:'当前与接下来',exact:true}).click();await page.screenshot({path:path.join(out,'wide-light.png')});
});

test('owned project attention uses the existing panel and project navigation refreshes',async({page})=>{
 const {sendAppEvent}=await import('./fixtures');
 const identity={id:'sa-'+'b'.repeat(32),name:'专属助手',created_at:1,updated_at:1};
 const session={session_id:'project-controller',title:'连续对话',workspace:'',agent:'cowork',model:'synthetic',mode:'interactive',messages:2,updated_at:null,assistant_id:identity.id};
 const project={id:'p123456789abc',title:'讲稿项目',goal:'写好说明',status:'active',scope:'project',workspace:'',coordinator_agent_id:'coordinator',coordinator_may_add_members:false,assistant_managed:true,created_at:1,updated_at:1,archived_at:null,members:[],archived_members:[],tasks:{running:1},task_items:[{id:'task-one',title:'核对讲稿',status:'running',session_id:'p123456789abc#worker#task#attempt'}],queued_tasks:[],interrupted_tasks:[],artifacts:0,needs_you:[]};
 const item={id:'worker-approval',session_id:project.task_items[0].session_id,kind:'approval',title:'写入核对后的说明？',body:'仅写入本项目的说明文件。',data:{tool:'replace_in_file',arguments:{path:'docs/lesson.md',old:'旧说明：保留原始材料',new:'修订说明：'+('按照来源逐项核对并保留说明。'.repeat(40)),expected_replacements:1}},state:'pending',resolution:null,inbox:'default',created_at:'2026-09-24',resolved_at:null,session_navigation:'project',assistant_project:{project_id:project.id,task_id:'task-one',project_title:project.title,task_title:'核对讲稿',member_name:'编辑',source_session:session.session_id}};
 let present=false,pending=true,reject=true,projectReads=0;const resolutions:any[]=[];const workerSessionRequests:string[]=[];
 page.on('websocket',ws=>{if(ws.url().includes(encodeURIComponent(item.session_id))||ws.url().includes(item.session_id))workerSessionRequests.push(ws.url());});
 await page.addInitScript(()=>{localStorage.setItem('openwork-language','zh');localStorage.setItem('openwork-theme','dark');});
 await page.route('**/v1/super-assistant',r=>r.fulfill({json:{ok:true,authenticated:true,identity,context:'synthetic-project-owner',capabilities:{conversation:true}}}));
 await page.route('**/v1/super-assistant/conversation',r=>r.fulfill({json:{ok:true,session_id:session.session_id,workspace:''}}));
 await page.route('**/v1/super-assistant/workspace**',r=>r.fulfill({json:{ok:true,entries:[]}}));
 await page.route('**/v1/sessions/project-controller/messages',r=>r.fulfill({json:{messages:[{role:'user',content:'请安排编辑核对讲稿'},{role:'assistant',content:'已委派，重要动作仍请你确认。'}]}}));
 await page.route('**/v1/projects?**',r=>{projectReads++;return r.fulfill({json:{ok:true,readonly:true,include_archived:true,team_key:'domain',projects:present?[project]:[],residents:[],team:[],needs_you_total:0}});});
 await page.route('**/v1/projects/p123456789abc',r=>r.fulfill({json:{ok:true,assistant_managed:true,project:{...project,tasks:project.task_items.map(item=>({...item,criteria:[],instructions:'核对讲稿，不改变事实',runs:[]})),artifacts:[]},members:[],tasks:project.tasks,artifacts:0,needs_you:[]}}));
 await page.route('**/v1/inbox?**',r=>{const u=new URL(r.request().url());return r.fulfill({json:{items:pending&&present&&u.searchParams.get('session_id')===session.session_id&&u.searchParams.get('include_owned_projects')==='true'?[item]:[]}});});
 await page.route('**/v1/inbox/worker-approval/resolve',r=>{resolutions.push(r.request().postDataJSON());if(reject){reject=false;return r.fulfill({status:409,json:{ok:false,error:'执行状态已变化，请重试'}});}pending=false;return r.fulfill({json:{ok:true}});});
 await page.goto('/');await page.getByTestId('nav-super-assistant').click();
 await openAssistantSection(page, 'responses');await expect(page.getByText('暂时没有需要你回应的事')).toBeVisible();
 await page.locator('.assistant-panel-heading').getByRole('button',{name:'关闭',exact:true}).click();
 const before=projectReads;present=true;await sendAppEvent(page,{type:'data_changed',data:{scope:'projects'}});await sendAppEvent(page,{type:'data_changed',data:{scope:'inbox'}});
 // 左栏项目行**只列人**（负责人 ＋ 员工），任务标题不占一层 ⇒ 这条断言看项目行本身。
 await expect(page.getByTestId('project-navigation').getByRole('button',{name:'讲稿项目',exact:true})).toBeVisible();expect(projectReads).toBeGreaterThan(before);
 await expect(page.getByTestId('assistant-card-toggle').locator('.assistant-top-count')).toHaveText('1');
 await expect(page.getByTestId('conversation-response-dock').getByText('lesson.md',{exact:true})).toBeVisible();await expect(page.getByText('讲稿项目 · 编辑',{exact:true})).toBeVisible();await expect(page.getByTestId('conversation-response-dock').getByText('旧说明：保留原始材料',{exact:true})).toBeVisible();await page.screenshot({path:path.join(out,'owned-project-pending.png')});await page.setViewportSize({width:740,height:740});await page.evaluate(()=>document.documentElement.setAttribute('data-theme','light'));await expect(page.locator('.assistant-session-panel')).toBeHidden();await openAssistantSection(page, 'responses');await expect(page.locator('.assistant-session-panel')).toBeHidden();await expect(page.getByTestId('conversation-response-dock')).toBeFocused();await assertAssistantConversationChrome(page,'owned-project-attention-narrow',false);await page.screenshot({path:path.join(out,'owned-project-pending-narrow-light.png')});await page.getByTestId('conversation-response-dock').getByRole('button',{name:'允许一次',exact:true}).scrollIntoViewIfNeeded();await expect(page.getByTestId('conversation-response-dock').getByRole('button',{name:'允许一次',exact:true})).toBeInViewport();await page.screenshot({path:path.join(out,'owned-project-pending-narrow-action.png')});
 const panel=page.getByTestId('conversation-response-dock');await panel.getByRole('button',{name:'允许一次',exact:true}).click();await expect(page.getByTestId('prompt-response-error')).toContainText('执行状态已变化');await expect(page.getByTestId('conversation-response-dock').getByText('lesson.md',{exact:true})).toBeVisible();await page.setViewportSize({width:1280,height:720});await page.evaluate(()=>document.documentElement.setAttribute('data-theme','dark'));
 await panel.getByRole('button',{name:'允许一次',exact:true}).click();await expect(panel).toBeHidden();await openAssistantSection(page, 'responses');await expect(page.getByText('暂时没有需要你回应的事')).toBeVisible();expect(resolutions).toEqual([{resolution:'allow'},{resolution:'allow'}]);
 await page.getByTestId('project-navigation').getByRole('button',{name:'讲稿项目 · 项目详情',exact:true}).click();await expect(page.getByTestId('project-detail')).toBeVisible();await expect(page.getByTestId('project-detail').getByText('核对讲稿',{exact:true})).toBeVisible();await assertSubpageChrome(page,'assistant-owned-project','absent');await expect(page.getByTestId('project-feedback-'+project.id)).toHaveCount(0);expect(workerSessionRequests).toEqual([]);
 await page.screenshot({path:path.join(out,'owned-project-detail.png')});
 await expect(page.getByTestId('session-action-history')).toHaveCount(0);
 await page.getByTestId('nav-super-assistant').click();
 await expect(page.getByTestId('super-assistant-page')).toContainText('已委派，重要动作仍请你确认。');
 await expect(page.getByTestId('project-home-panel')).toBeHidden();
});
