import {test,expect,openWorkTool,mockCompanionReady,openProjectDetails} from './fixtures';
import {assertSubpageChrome} from './subpage-contract';
import path from 'node:path';
import fs from 'node:fs/promises';
import type {Page} from '@playwright/test';
import {installRealLibraryMock} from './real-library-mock';
const out=process.env.KDNA_SUBPAGE_CAPTURE || 'test-results/subpages-audit';
type AssistantAuditEntry={trigger:string;title:string;content:string;section?:string};
function assistantAuditEntry(name:string):AssistantAuditEntry|undefined {
 const tab=name==='assistant-日程-计划'?'plans':name==='assistant-记忆'?'memories':name==='assistant-待回应'?'responses':null;
 if(tab && tab!=='responses')return {trigger:'assistant-card-toggle',section:tab,title:tab==='plans'?'计划与提醒':'本机记忆',content:`#assistant-panel-${tab}`};
 if(['assistant-preferences','assistant-paired','assistant-capabilities','phone-revoke-confirm','phone-draft','phone-result'].includes(name))
  return {trigger:'assistant-more',title:'偏好设置',content:'.assistant-preferences'};
}
// Auxiliary information now belongs to the shared conversation body. Keep the
// header/title/control/overflow checks, using that real structure instead of PageShell.
async function assertAssistantAuxiliaryChrome(page:Page,name:string,entry:AssistantAuditEntry,modal=false) {
 const panel=page.locator('.assistant-session-panel');
 await expect(panel).toBeVisible();await expect(panel.locator(entry.content)).toBeVisible();
 await expect(panel.locator('.assistant-panel-heading h2')).toHaveText(entry.title);
 await expect(page.getByTestId(entry.trigger)).toHaveAttribute('aria-expanded','true');
 await expect.poll(()=>page.evaluate(({modal,content})=>{
  const issues:string[]=[];
  const visible=(el:Element)=>{const r=el.getBoundingClientRect(),s=getComputedStyle(el);return r.width>0&&r.height>0&&s.display!=='none'&&s.visibility!=='hidden';};
  const all=(selector:string,root:ParentNode=document)=>[...root.querySelectorAll<HTMLElement>(selector)].filter(visible);
  const chats=all('.main-chat');if(chats.length!==1)return [`CHAT_COUNT:${chats.length}`];
  const chat=chats[0],heads=all('[data-testid="session-head"]',chat),panels=all('.assistant-session-panel',chat);
  if(heads.length!==1||panels.length!==1)return [`CHAT_HEADER_COUNT:${heads.length}`,`CHAT_AUX_COUNT:${panels.length}`];
  const head=heads[0],panel=panels[0],c=chat.getBoundingClientRect(),h=head.getBoundingClientRect(),p=panel.getBoundingClientRect();
  if(chat.closest('.page-shell')||all('.assistant-conversation,.assistant-conversation-canvas').length)issues.push('CHAT_SEPARATE_SHELL');
  if(Math.abs(h.top-c.top)>1||Math.abs(h.height-48)>1||Math.abs(h.right-c.right)>1)issues.push('CHAT_HEADER_AXIS');
  const titles=all('[data-testid="session-title"]',head);if(titles.length!==1)issues.push(`CHAT_TITLE_COUNT:${titles.length}`);
  for(const title of titles){const r=title.getBoundingClientRect();if(!title.textContent?.trim()||r.top<h.top||r.bottom>h.bottom||r.left<h.left||r.right>h.right)issues.push('CHAT_TITLE_LOCATION');}
  const actions=all('.assistant-top-action');if(actions.length!==2||actions.some(action=>!head.contains(action)))issues.push('CHAT_ROLE_ACTIONS');
  if(all('[data-testid="session-action-panel"]',head).length!==1)issues.push('CHAT_BROWSER_DOOR');
  const body=chat.querySelector('.main-chat-body'),column=chat.querySelector('.main-column'),dock=chat.querySelector('.composer-dock');
  if(!body||!column||!dock||panel.parentElement!==body||column.parentElement!==body||!column.contains(dock))issues.push('CHAT_SHARED_BODY_DOCK');
  if(modal ? panel.getAttribute('role')!=='dialog'||panel.getAttribute('aria-modal')!=='true'
    : panel.getAttribute('role')==='dialog'||panel.getAttribute('aria-modal')==='true')issues.push('CHAT_AUX_MODAL');
  if(p.left<c.left-1||p.right>c.right+1||p.top<h.bottom-1||p.bottom>innerHeight+1)issues.push('CHAT_AUX_BOUNDS');
  const panelHeads=all('.assistant-panel-heading',panel),panelTitles=all('.assistant-panel-heading h2',panel);
  if(panelHeads.length!==1||panelTitles.length!==1)issues.push('CHAT_AUX_TITLE_COUNT');
  for(const title of panelTitles){const r=title.getBoundingClientRect(),header=panelHeads[0]?.getBoundingClientRect();if(!header||r.left<header.left-1||r.right>header.right+1||r.top<header.top-1||r.bottom>header.bottom+1)issues.push('CHAT_AUX_TITLE_LOCATION');}
  for(const [root,bounds,hit] of [[head,h,!modal],[panelHeads[0],panelHeads[0]?.getBoundingClientRect(),true]] as const){
   if(!root||!bounds)continue;
   for(const control of all('button,a[href],[role="button"]',root)){
    const r=control.getBoundingClientRect(),labelled=(control.getAttribute('aria-labelledby')||'').split(/\s+/).map(id=>document.getElementById(id)?.textContent||'').join(' ');
    if(!(control.getAttribute('aria-label')||labelled.trim()||control.textContent?.trim()||control.getAttribute('title'))?.trim())issues.push('CHAT_CONTROL_NAME');
    if(r.width<24||r.height<24)issues.push('CHAT_CONTROL_TARGET');
    if(r.left<bounds.left-1||r.right>bounds.right+1||r.top<bounds.top-1||r.bottom>bounds.bottom+1)issues.push('CHAT_CONTROL_LOCATION');
    if(hit&&!(control instanceof HTMLButtonElement&&control.disabled)){const target=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);if(!target||!control.contains(target))issues.push('CHAT_CONTROL_OCCLUDED');}
   }
  }
  // The modal intentionally makes the background header inert; its own title and
  // close control must remain in bounds and hit-testable in both layouts.
  for(const region of [...all('.main-scroll',chat),...all(content,panel)])if(region.scrollWidth>region.clientWidth+1)issues.push('CHAT_CONTENT_OVERFLOW');
  if(document.documentElement.scrollWidth>innerWidth+1)issues.push('CHAT_DOCUMENT_OVERFLOW');
  return [...new Set(issues)];
 },{modal,content:entry.content}),{message:name,timeout:5000}).toEqual([]);
}
async function assertAuditChrome(page:Page,name:string,back:'required'|'absent') {
 const entry=assistantAuditEntry(name);
 if(entry)await assertAssistantAuxiliaryChrome(page,name,entry);
 else await assertSubpageChrome(page,name,back,name.startsWith('kdna-manager')?'library':'header');
}
async function mockAssistantHistory(page:Page, sessionId:string) {
 const messages = [{role:'user',content:'合成验收请求'},{role:'assistant',content:'合成验收结果'}];
 await page.route(`**/v1/sessions/${sessionId}/messages`,route=>route.fulfill({json:{messages}}));
 await page.routeWebSocket(new RegExp(`/ws/session/${sessionId}$`),socket=>{
  socket.send(JSON.stringify({type:'ready',data:{
   session_id:sessionId,mode:'interactive',accepted_client_message_ids:[],snapshot:{messages,running:false},
  }}));
 });
}
async function enterAssistantAudit(page:Page) {
 await page.setViewportSize({width:1760,height:810});
 await page.getByTestId('nav-super-assistant').click();
 await expect(page.getByTestId('app-root')).toHaveAttribute('data-session','synthetic-assistant');
 const chat = page.getByTestId('super-assistant-page');
 await expect(chat).toContainText('合成验收结果');
 await expect(chat.getByTestId('assistant-card-toggle')).toBeVisible();
 await expect(chat.locator('.main-chat-body')).toBeVisible();
 await expect.poll(()=>chat.evaluate(el=>Math.round(el.getBoundingClientRect().width))).toBeGreaterThan(800);
}
async function revealCaptureTarget(page: import('@playwright/test').Page, name: string) {
 const selector = name === 'assistant-paired' ? '.phone-device' : name === 'phone-revoke-confirm' ? '.phone-confirm' : name === 'phone-result' ? '.phone-task-body' : name === 'assistant-capabilities' ? '.assistant-preferences > details:last-of-type' : null;
 if(selector) await page.locator(selector).first().scrollIntoViewIfNeeded();
}
// Exercise the same route in a second layout/theme without navigating away or
// replacing its content. Screenshots are review evidence, not an aesthetic pass.
async function captureNarrowSibling(page: import('@playwright/test').Page, name: string, expectedBack: 'required' | 'absent') {
 const viewport = page.viewportSize()!;
 const theme = await page.evaluate(()=>document.documentElement.getAttribute('data-theme'));
 const assistantEntry=assistantAuditEntry(name);
 await page.setViewportSize({width:740,height:680});
 await page.evaluate(()=>document.documentElement.setAttribute('data-theme','light'));
 if(assistantEntry){
  await expect(page.locator('.assistant-session-panel')).toBeHidden();
  await expect(page.getByTestId(assistantEntry.trigger)).toHaveAttribute('aria-expanded','false');
  await page.getByTestId(assistantEntry.trigger).click();
  if (assistantEntry.section) await page.getByTestId(`assistant-nav-${assistantEntry.section}`).click();
  await expect(page.locator('.assistant-session-panel')).toHaveAttribute('aria-modal','true');
 }
 await revealCaptureTarget(page,name);
 if(name==='inbox-configure')await expect.poll(()=>page.getByTestId('inbox-subscription-form').evaluate(form=>{
  const controls=[...form.querySelectorAll('input,select,button')].map(el=>el.getBoundingClientRect()).filter(r=>r.width&&r.height);
  return controls.some((a,i)=>controls.slice(i+1).some(b=>Math.min(a.right,b.right)>Math.max(a.left,b.left)+1&&Math.min(a.bottom,b.bottom)>Math.max(a.top,b.top)+1));
 })).toBe(false);
 if(assistantEntry)await assertAssistantAuxiliaryChrome(page,name+'-narrow-light',assistantEntry,true);
 else await assertSubpageChrome(page,name+'-narrow-light',expectedBack,name.startsWith('kdna-manager')?'library':'header');
 await page.screenshot({animations:"disabled",path:path.join(out,name+'-narrow-light.png')});
 if(name==='inbox-configure'){
  const card=page.getByTestId('inbox-subscriptions-card');
  const table=page.getByTestId('inbox-subscriptions-table');
  const remove=table.getByRole('button').first();
  await card.scrollIntoViewIfNeeded();
  const box=await card.boundingBox();
  if(!box)throw new Error('Subscription table scroll port is missing');
  await page.mouse.move(box.x+box.width/2,box.y+Math.min(box.height/2,80));
  await page.mouse.wheel(540,0);
  await expect.poll(()=>card.evaluate(el=>el.scrollLeft)).toBeGreaterThan(0);
  await page.mouse.wheel(-1000,0);
  await expect.poll(()=>card.evaluate(el=>el.scrollLeft)).toBeLessThan(1);
  // Follow native tab order into the off-screen action without invoking its mutation.
  await page.getByTestId('inbox-tab-configure').click();
  for(let step=0;step<40;step++){
   if(await remove.evaluate(el=>el===document.activeElement))break;
   await page.keyboard.press('Tab');
  }
  await expect(remove).toBeFocused();
  await expect(remove).toBeInViewport();
  await expect.poll(()=>remove.evaluate(el=>{
   const r=el.getBoundingClientRect(),port=el.closest('[data-testid="inbox-subscriptions-card"]')!.getBoundingClientRect();
   return r.left>=port.left&&r.right<=port.right;
  })).toBe(true);
  await page.screenshot({animations:'disabled',path:path.join(out,'inbox-configure-narrow-keyboard-action.png')});
  await page.keyboard.press('Shift+Tab');
  await expect(remove).not.toBeFocused();
 }
 await page.setViewportSize(viewport);
 await page.evaluate(value=>{ if(value)document.documentElement.setAttribute('data-theme',value); else document.documentElement.removeAttribute('data-theme'); },theme);
 if(assistantEntry)await assertAssistantAuxiliaryChrome(page,name+'-wide-return',assistantEntry);
}

test('subpage inventory',async({page})=>{
 test.setTimeout(180000);
 page.setDefaultTimeout(15000);
 await page.setViewportSize({width:1200,height:810});
 await page.addInitScript(()=>{localStorage.setItem('openwork-language','zh');localStorage.setItem('openwork-theme','dark');});
 await page.addInitScript(()=>localStorage.setItem('coworker:rail-open:v1','0'));
 const identity={id:'sa-'+'a'.repeat(32),name:'向北 · 合成验收',created_at:1,updated_at:1};
 const session={session_id:'synthetic-assistant',title:'合成助手会话',workspace:'',agent:'cowork',model:'synthetic',mode:'interactive',messages:2,updated_at:null,assistant_id:identity.id};
 await page.route('**/v1/super-assistant',r=>r.fulfill({json:{ok:true,authenticated:true,identity,context:'synthetic-audit',capabilities:{conversation:true,memory:false,judgment:false,learning:false}}}));
 await page.route('**/v1/super-assistant/**',r=>r.fulfill({json:{ok:true,sessions:[session],devices:[],tasks:[],requests:[]}}));
 await page.route('**/v1/super-assistant/conversation',r=>r.fulfill({json:{ok:true,session_id:session.session_id,workspace:''}}));
 await mockAssistantHistory(page,session.session_id);
 await page.route('**/v1/super-assistant/workspace',r=>r.fulfill({json:{ok:true,entries:[]}}));
 await mockCompanionReady(page);
 const library = await installRealLibraryMock(page);
 library.put({asset_id:"asset:reading-room-fixture",version:"1.0.0",title:"Reading room rules",judgments:[]});
 await page.goto('/');
 await expect(page.getByTestId('nav-super-assistant')).toBeVisible();
 const results:unknown[]=[];
 const shot=async(name:string)=>{await page.waitForTimeout(200);await assertAuditChrome(page,name,['kdna-create'].includes(name) ? 'required' : 'absent');await page.mouse.move(1180,790);await page.screenshot({animations:"disabled",path:path.join(out,name+'.png')});await captureNarrowSibling(page,name,['kdna-create'].includes(name) ? 'required' : 'absent');results.push({name,headings:await page.getByRole('heading').allTextContents(),overflow:await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)});};
 for(const [id,name] of [['nav-employees','employees'],['rail-top-phone','phone'],['nav-goals','goals'],['nav-automations','automations'],['nav-connectors','connectors']] as const){
  if (id==='rail-top-phone') await page.getByTestId(id).click();
  else await openWorkTool(page,id);
  await shot(name);
  if(name==='employees'){await page.getByTestId('employee-row-ops-desk').click();await shot('employee-detail');}
 }
 await page.getByRole('button',{name:'MCP 服务器',exact:true}).click();await shot('mcp');
 await page.getByTestId('account-row').click();await page.getByTestId('account-menu').getByRole('button',{name:/设置/}).click();
 for(const tab of ['appearance','memory','channels','models','skills','voice']){await page.getByTestId('settings-tab-'+tab).click();await shot('settings-'+tab);}
 await page.setViewportSize({width:740,height:700});await shot('settings-narrow');await page.setViewportSize({width:1200,height:810});
 await openWorkTool(page,'nav-audit');await shot('activity');
 await page.getByTestId('rail-top-notify').click();await page.getByTestId('notify-menu-inbox').click();await shot('inbox');
 await page.getByTestId('inbox-tab-configure').click();await shot('inbox-configure');
 await page.getByTestId('rail-top-notify').click();await page.getByTestId('notify-menu-updates').click();await shot('updates');
 await enterAssistantAudit(page);
 for (const [name,section] of [['assistant-日程-计划','plans'],['assistant-记忆','memories']] as const) {
  await page.getByTestId('assistant-card-toggle').click();
  await page.getByTestId(`assistant-nav-${section}`).click();
  await shot(name);
  await page.locator('.assistant-panel-heading').getByRole('button',{name:'关闭',exact:true}).click();
 }
 await page.getByTestId('assistant-more').click();await shot('assistant-preferences');
 await page.getByTestId('rail-mode-kdna').click();await shot('kdna-manager');
 await expect(page.getByTestId('kdna-library-catalog')).toBeVisible();
 await page.getByTestId('kdna-real-asset-row').click();
 await expect(page.getByTestId('kdna-reader-entry-asset')).toBeVisible({timeout:15000});
 await page.screenshot({animations:"disabled",path:path.join(out,'kdna-detail.png')});
 await page.getByTestId('nav-kdna-create').click();await shot('kdna-create');
 await fs.writeFile(path.join(out,'inventory.json'),JSON.stringify(results,null,2));
});

test('nested routes, populated states and safe return controls',async({page})=>{
 test.setTimeout(180000);
 page.setDefaultTimeout(15000);
 const errors:string[]=[];page.on('pageerror',e=>errors.push(e.message));
 await page.setViewportSize({width:1200,height:810});
 await page.addInitScript(()=>{localStorage.setItem('openwork-language','zh');localStorage.setItem('openwork-theme','dark');localStorage.setItem('ocw.flag.personas','1');});
 await page.addInitScript(()=>localStorage.setItem('coworker:rail-open:v1','0'));
 const identity={id:'sa-'+'a'.repeat(32),name:'向北 · 合成验收',created_at:1,updated_at:1};
 const session={session_id:'synthetic-assistant',title:'合成助手会话',workspace:'',agent:'cowork',model:'synthetic',mode:'interactive',messages:2,updated_at:null,assistant_id:identity.id};
 const device={device_id:'synthetic-phone',display_name:'合成测试手机',platform:'iOS',state:'active',consent_state:'authorized',revision:'r2'};
 const task={task_id:'t123456789abc',text:'整理下周读书会的内容提纲',state:'answered',source:'desktop',device_id:device.device_id,result:'合成工作结果',inbox_item_id:'task:t123456789abc',delivery_pending:false,delivery_retired:false};
 await page.route('**/v1/super-assistant',r=>r.fulfill({json:{ok:true,authenticated:true,identity,context:'synthetic-audit',capabilities:{conversation:true,memory:false,judgment:false,learning:false}}}));
 await page.route('**/v1/super-assistant/**',r=>r.fulfill({json:{ok:true,sessions:[session],devices:[device],tasks:[task],requests:[]}}));
 const project={id:'course',title:'课程发布',goal:'做一套清楚的讲解材料',status:'active',scope:'project',workspace:'/synthetic/course',coordinator_agent_id:'coordinator',coordinator_may_add_members:true,created_at:0,updated_at:0,archived_at:null,members:[],archived_members:[],tasks:{queued:1,accepted:0},queued_tasks:[{id:'slides',title:'制作演示文稿',assignee:'',role_id:''}],interrupted_tasks:[],artifacts:0,needs_you:[],task_items:[{id:'slides',title:'制作演示文稿',status:'queued'}]};
 await page.route('**/v1/projects?**',r=>r.fulfill({json:{ok:true,readonly:true,include_archived:true,team_key:'domain',projects:[project],residents:[],team:[],needs_you_total:0}}));
 await page.route('**/v1/projects/course',r=>r.fulfill({json:{ok:true,assistant_managed:false,project:{...project,tasks:project.task_items.map(item=>({...item,criteria:[],instructions:'沿原始需求制作',runs:[]})),artifacts:[]},members:[],tasks:project.tasks,artifacts:0,needs_you:[]}}));
 const goal={goal_id:'goal-synthetic',title:'准备读书会',state:'PLAN',iteration:2,paused:false,updated_at:'2026-09-24T02:00:00Z',waste_suspect:false,parked_count:0,blocked_improvement_attempts:0,recommended_count:0,adopted_count:0,contract:{desired_end_state:'形成可讲述的读书会提纲',verification_evidence:'提纲与来源核对表'},budget:{max_rounds:10,max_tool_calls:50},usage:{rounds:2,tool_calls:4,tokens:{input:500,output:300,cache_read:0,cache_write:0}},verify_status:null,parking_lot:[],timeline:[]};
 await page.route('**/v1/kdna/goals**',r=>r.fulfill({json:new URL(r.request().url()).pathname.endsWith('/goals')?{goals:[goal]}:{goal}}));
 await page.route('**/v1/audit**',r=>r.fulfill({json:{events:[{id:'synthetic-event',tool:'read_file',connector:'files',stage:'done',timestamp:'2026-09-24 10:00',session_id:'synthetic-session',resource:'outline.md',args:{path:'outline.md'},result_preview:'读取提纲完成'}]}}));
 await page.route('**/v1/kdna/assets',r=>r.fulfill({json:{assets:[]}}));
 await page.route('**/v1/library/**',r=>r.fulfill({json:{ok:true,assets:[]}}));
 await page.route('**/v1/super-assistant/conversation',r=>r.fulfill({json:{ok:true,session_id:session.session_id,workspace:''}}));
 await mockAssistantHistory(page,session.session_id);
 await page.route('**/v1/super-assistant/workspace',r=>r.fulfill({json:{ok:true,entries:[]}}));
 await mockCompanionReady(page);
 await page.goto('/');
 const shot=async(name:string)=>{await revealCaptureTarget(page,name);await page.waitForTimeout(150);await assertAuditChrome(page,name,/^(automation-(detail|edit)|connector-detail|persona-detail|channels-return|back-collapsed)/.test(name) ? 'required' : 'absent');await page.screenshot({animations:"disabled",path:path.join(out,name+'.png')});await captureNarrowSibling(page,name,/^(automation-(detail|edit)|connector-detail|persona-detail|channels-return|back-collapsed)/.test(name) ? 'required' : 'absent');};
 await page.getByTestId('scheduled-task-1').click();await expect(page.getByRole('heading',{name:'Daily AI News'})).toBeVisible();await shot('automation-detail');
 const back=page.locator('.page-back');expect((await back.boundingBox())!.y).toBeLessThan(48);
 await page.getByRole('button',{name:'编辑',exact:true}).click();await shot('automation-edit');await page.setViewportSize({width:740,height:700});await shot('automation-edit-narrow');await page.setViewportSize({width:1200,height:810});await page.getByRole('button',{name:'取消',exact:true}).click();
 await page.locator('.page-back').click();await openWorkTool(page,'nav-connectors');await page.getByTestId('connector-gmail').click();await shot('connector-detail');await page.setViewportSize({width:740,height:700});await shot('connector-detail-narrow');await page.setViewportSize({width:1200,height:810});await page.getByTestId('connectors-breadcrumb').click();
 const goalScope=page.waitForRequest(r=>new URL(r.url()).pathname.endsWith('/v1/kdna/goals'));
 await openWorkTool(page,'nav-goals');expect(new URL((await goalScope).url()).searchParams.get('session_id')).toBeTruthy();await page.getByRole('button',{name:/准备读书会/}).click();await shot('goal-detail');
 await openProjectDetails(page,'course');await shot('project-detail');
 await openWorkTool(page,'nav-audit');await shot('activity-populated');await page.getByText('查看记录详情',{exact:true}).click();await shot('activity-expanded');
 await page.getByTestId('account-row').click();await page.getByTestId('account-menu').getByRole('button',{name:/设置/}).click();await page.getByTestId('settings-tab-personas').click();await shot('personas');await page.getByTestId('persona-configure-cowork').click();await shot('persona-detail');await page.setViewportSize({width:740,height:700});await shot('persona-detail-narrow');await page.setViewportSize({width:1200,height:810});
 await page.getByTestId('rail-top-phone').click();await page.getByTestId('remote-channels').click();await shot('channels-return');await page.locator('.page-back').click();await expect(page.getByTestId('phone-connections')).toBeVisible();
 await enterAssistantAudit(page);await page.getByTestId('assistant-more').click();await page.locator('summary').filter({hasText:'手机联系'}).click();await shot('assistant-paired');
 await page.getByRole('button',{name:'撤销授权',exact:true}).click();await shot('phone-revoke-confirm');await page.getByRole('button',{name:'取消',exact:true}).click();
 await page.getByRole('radio',{name:/合成测试手机/}).click();await page.locator('summary').filter({hasText:'从电脑发起任务'}).click();await page.locator('.assistant-preferences').getByRole('textbox').fill('保留草稿不发送');await shot('phone-draft');
 await page.locator('.phone-task summary').click();await page.locator('.phone-task-body').scrollIntoViewIfNeeded();await shot('phone-result');
 await page.locator('summary').filter({hasText:'判断与记忆上下文'}).click();await shot('assistant-capabilities');
 await page.getByTestId('rail-mode-kdna').click();await shot('kdna-manager-empty');await page.evaluate(()=>document.documentElement.setAttribute('data-theme','light'));await shot('kdna-manager-light');await page.evaluate(()=>document.documentElement.setAttribute('data-theme','dark'));
 await page.getByTestId('nav-kdna-create').click();
 await page.getByTestId('kdna-step1-next').click();
 await expect(page.getByTestId('kdna-create-step2')).toBeVisible();
 await page.keyboard.press('Meta+b');await expect(page.locator('.app')).toHaveClass(/nav-collapsed/);await page.mouse.move(700,650);
 for(const overlay of [false,true]){
  await page.locator('.app').evaluate((el,value)=>el.classList.toggle('tauri-overlay',value),overlay);
  const button=page.locator('.page-back:visible');await expect(button).toHaveCount(1);
  await expect.poll(()=>button.evaluate(el=>{const b=el.getBoundingClientRect();return el.contains(document.elementFromPoint(b.x+b.width/2,b.y+b.height/2))})).toBe(true);
  await shot('back-collapsed-'+overlay);
 }
 await page.locator('.page-back:visible').click();await expect(page.getByTestId('kdna-creation')).toBeVisible();
 expect(errors).toEqual([]);
});

test('model settings opened from a draft return to that draft', async ({ page }) => {
  await page.setViewportSize({ width: 1200, height: 810 });
  await page.addInitScript(() => localStorage.setItem("openwork-language", "zh"));
  await page.route("**/v1/settings", route => route.fulfill({
    json: { model: "", models: [], model_ready: false, onboarded: true },
  }));
  await page.goto("/");
  const app = page.getByTestId("app-root");
  const draft = page.getByTestId("composer-wrap").getByRole("textbox");
  const requirement = "请整理交接便笺，保留归还期限。";
  await draft.fill(requirement);
  const session = (await app.getAttribute("data-session"))!;
  expect(session).toBeTruthy();

  await page.getByRole("button", { name: "未连接模型 — 点击去连接" }).click();
  const back = page.getByRole("button", { name: "返回当前任务" });
  await expect(back).toBeVisible();
  await assertSubpageChrome(page, "Model settings from the ordinary draft", "required");
  await page.setViewportSize({ width: 740, height: 680 });
  await assertSubpageChrome(page, "Model settings from the ordinary draft at narrow width", "required");
  await back.focus();
  await page.keyboard.press("Enter");
  await expect(app).toHaveAttribute("data-surface", "session");
  await expect(app).toHaveAttribute("data-session", session);
  await expect(draft).toHaveValue(requirement);

  await page.setViewportSize({ width: 1200, height: 810 });
  await page.getByTestId("account-row").click();
  await page.getByTestId("account-menu").getByRole("button", { name: /设置/ }).click();
  await expect(back).toHaveCount(0);
  await assertSubpageChrome(page, "Settings from the global menu", "absent");
});

test('narrow boot keeps one application shell across settings and KDNA routes',async({page})=>{
 await page.setViewportSize({width:740,height:680});
 await page.addInitScript(()=>{localStorage.setItem('openwork-language','zh');localStorage.setItem('openwork-theme','light');localStorage.setItem('ocw.flag.personas','1');});
 await mockCompanionReady(page);
 await page.goto('/');
 const capture=async(name:string,back:'required'|'absent')=>{
  await expect(page.locator('.app')).toHaveCount(1);
  await expect(page.locator('.sidebar')).toHaveCount(1);
  await assertAuditChrome(page,name,back);
  await page.screenshot({animations:'disabled',path:path.join(out,name+'.png')});
 };
 await page.getByTestId('account-row').click();await page.getByTestId('account-menu').getByRole('button',{name:/设置/}).click();
 await page.getByTestId('settings-tab-voice').click();await capture('settings-voice-narrow-boot','absent');
 await page.getByTestId('settings-tab-personas').click();await page.getByTestId('persona-configure-cowork').click();await capture('persona-detail-narrow-boot','required');
 await page.getByTestId('rail-top-phone').click();await page.getByTestId('remote-channels').click();await capture('channels-return-narrow-boot','required');
 await page.getByTestId('rail-mode-kdna').click();await capture('kdna-manager-narrow-boot','absent');
 await page.getByTestId('nav-kdna-create').click();await capture('kdna-create-narrow-boot','required');
});

test('channel catalogue distinguishes unavailable data from a genuine empty service',async({page})=>{
 await page.setViewportSize({width:740,height:680});
 await page.addInitScript(()=>{localStorage.setItem('openwork-language','zh');localStorage.setItem('openwork-theme','light');});
 let failed=false;
 await page.route('**/v1/channels',r=>r.fulfill({status:failed?503:200,json:failed?{error:'synthetic unavailable'}:{channels:[],unsupported:[]}}));
 for(const state of ['empty','error']){
  if(state==='empty')await page.goto('/');else{failed=true;await page.reload();}
  await page.getByTestId('account-row').click();await page.getByTestId('account-menu').getByRole('button',{name:/设置/}).click();
  await page.getByTestId('settings-tab-channels').click();
  if(state==='empty')await expect(page.getByTestId('channels-empty')).toBeVisible();
  else{await expect(page.getByTestId('channels-empty')).toHaveCount(0);await expect(page.getByRole('button',{name:'重试',exact:true})).toBeVisible();}
  await assertSubpageChrome(page,'channels-'+state,'absent');
  await page.screenshot({animations:'disabled',path:path.join(out,'channels-'+state+'-narrow-light.png')});
 }
});

test('a Chinese artifact link opens the closed viewer on the first click', async ({page})=>{
 await page.addInitScript(()=>{localStorage.setItem('openwork-language','zh');localStorage.setItem('openwork-theme','dark');localStorage.setItem('openwork-rail-hidden','true');});
 const artifactPath='office-revision/会议纪要.docx';const reads:string[]=[];
 await page.route('**/v1/sessions/pinned-cowork-1/messages',r=>r.fulfill({json:{messages:[{role:'user',content:'整理会议纪要'},{role:'assistant',content:`[修订版会议纪要](artifact:${artifactPath})`,artifact_reply_id:'reply-office-1'}]}}));
 await page.route('**/v1/sessions/pinned-cowork-1/artifacts',r=>r.fulfill({json:{artifacts:[{name:'会议纪要.docx',path:artifactPath,kind:'office',size:1234,modified_at:0}]}}));
 await page.route('**/v1/sessions/pinned-cowork-1/artifacts/read?**',r=>{const u=new URL(r.request().url()).searchParams;const p=u.get('path')||'';const historical=Boolean(u.get('reply_id')||u.get('history'));reads.push(p);return r.fulfill({json:p===artifactPath?{ok:true,path:p,kind:'office',...(historical?{historical:true}:{})}:{ok:false,path:p,kind:'office',error:'wrong path'}});});
 await page.route('**/v1/files/office-preview?**',r=>r.fulfill({status:503,json:{ok:false,code:'office_preview_unavailable',error:'synthetic unavailable'}}));
 await page.goto('/');await expect(page.getByTestId('artifact-chip')).toBeVisible();await expect(page.locator('.right-rail')).toHaveCount(0);
 await page.getByTestId('artifact-chip').click();await expect(page.locator('.artifact-viewer')).toBeVisible();await expect(page.getByTestId('rail-tab-file')).toHaveAttribute('title',artifactPath);await expect(page.getByTestId('rail-tabbar')).toBeVisible();await expect(page.getByText('此 Word 文件无法在此预览。')).toBeVisible();expect(reads).toEqual([artifactPath]);
 await page.waitForTimeout(350); // Finish the existing navigation-collapse transition before recording pixels.
 await page.screenshot({animations:"disabled",path:path.join(out,'chinese-artifact-first-click.png')});
 await page.getByRole('button',{name:'关闭会议纪要.docx'}).click();await page.getByTestId('artifact-row').hover();await page.getByTestId('artifact-menu-'+artifactPath).click();await expect(page.getByTestId('artifact-ppt-'+artifactPath)).toContainText('Word');await expect(page.getByTestId('artifact-ppt-'+artifactPath)).not.toContainText('PPT');
});

test('goal page keeps one full-height shell through repeated viewport and theme changes', async ({page}) => {
 await page.addInitScript(()=>{localStorage.setItem('openwork-language','zh');localStorage.setItem('openwork-theme','dark');});
 await page.setViewportSize({width:1200,height:810});
 await mockCompanionReady(page);
 await page.goto('/');
 const observations:unknown[]=[];
 for(const [index,entry] of (['nav-employees','rail-top-phone','nav-goals','nav-automations','nav-goals'] as const).entries()) {
  if (entry==='rail-top-phone') await page.getByTestId(entry).click();
  else await openWorkTool(page,entry);
  for(const [size,theme] of [[{width:740,height:680},'light'],[{width:1200,height:810},'dark']] as const) {
   await page.setViewportSize(size);
   await page.evaluate(value=>document.documentElement.setAttribute('data-theme',value),theme);
   await assertSubpageChrome(page,`${entry}-${theme}`);
   await expect(page.locator('.app')).toHaveCount(1);
   await expect(page.locator('.sidebar')).toHaveCount(1);
   await expect.poll(()=>page.locator('.app').evaluate(el=>{
    const r=el.getBoundingClientRect();return {x:r.x,y:r.y,width:r.width,height:r.height,viewportWidth:innerWidth,viewportHeight:innerHeight};
   })).toEqual({x:0,y:0,width:size.width,height:size.height,viewportWidth:size.width,viewportHeight:size.height});
   if(entry==='nav-goals') {
    observations.push(await page.evaluate(()=>({theme:document.documentElement.getAttribute('data-theme'),width:innerWidth,height:innerHeight,apps:document.querySelectorAll('.app').length,sidebars:document.querySelectorAll('.sidebar').length,headerRects:[...document.querySelectorAll('.page-drag-strip,.sidebar > header')].map(el=>({text:el.textContent,rect:el.getBoundingClientRect().toJSON()})),bottomHit:document.elementFromPoint(300,620)?.outerHTML,documentHeight:document.documentElement.scrollHeight})));
    await page.screenshot({animations:'disabled',path:path.join(out,`goals-resize-${index}-${theme}.png`)});
    await page.screenshot({animations:'disabled',path:path.join(out,`goals-resize-${index}-${theme}-repeat.png`)});
   }
  }
 }
 await fs.writeFile(path.join(out,'goals-resize-dom.json'),JSON.stringify(observations,null,2));
});
