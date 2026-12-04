import {type Page} from '@playwright/test';
import {test, expect, openRailView} from './fixtures';
import path from 'node:path';

// One observable contract across hosts. HTTP/WebSocket fixtures supply existing records
// and synthetic message/prompt events; these tests never call a model or real backend.
type Host = 'ordinary' | 'assistant' | 'employee' | 'coordinator' | 'chat';
const projectId = 'pabcdef123456';
const mod = process.platform === 'darwin' ? 'Meta' : 'Control';
const capture = process.env.KDNA_SUBPAGE_CAPTURE || 'test-results/shared-conversation-shell';
const hostMessages=(host:Host)=>[
  ...Array.from({length:6},(_,i)=>({role:'assistant',content:`Existing work ${i+1}: keep the source and the previous decisions. `.repeat(4)})),
  {role:'user',content:`The existing ${host} conversation`},
  {role:'assistant',content:`Current ${host} record.\n\n[Open the source](artifact:source.md)`,artifact_reply_id:`reply-${host}-1`},
];

async function enterHost(page: Page, host: Host, queuedTask=false) {
  const member = host === 'coordinator' ? 'lead' : 'editor';
  const sid = host === 'employee' || host === 'coordinator'
    ? `${projectId}#${member}#conversation` : `shared-shell-${host}`;
  const title = `Shared shell ${host}`;
  const session = {session_id:sid,title,workspace:'/synthetic/shared-shell',agent:host==='chat'?'chat':'cowork',
    model:'synthetic',mode:'interactive',messages:8,updated_at:'2026-09-29',pinned:true};
  const members = [
    {id:'lead',name:'Shell lead',role:'coordinator',kind:'coordinator',status:'active',tenure:'project',
      conversation_session_id:`${projectId}#lead#conversation`,conversation_writable:true,artifacts:0},
    {id:'editor',name:'Shell editor',role:'editor',kind:'cowork',status:'active',tenure:'project',
      conversation_session_id:`${projectId}#editor#conversation`,conversation_writable:true,artifacts:0},
  ];
  const tasks=queuedTask?[{id:'unstarted-work',title:'Queued assignment without any execution',status:'queued',assignee:member,runs:[],instructions:'Read the source',criteria:[]}]:[];
  const project = {id:projectId,title:'Shared shell project',goal:'Read existing material',workspace:'/synthetic/shared-shell',
    scope:'project',status:'active',coordinator_agent_id:'lead',coordinator_may_add_members:false,
    members,archived_members:[],tasks:{},task_items:tasks,queued_tasks:tasks,interrupted_tasks:[],artifacts:0,needs_you:[]};
  await page.addInitScript(() => {
    localStorage.setItem('openwork-language','en');
    localStorage.setItem('openwork-theme','light');
    localStorage.setItem('coworker:rail-open:v1','0');
  });
  await page.route('**/v1/sessions',r=>r.fulfill({json:{sessions:[session]}}));
  await page.route(/\/v1\/sessions\/[^/?]+$/,r=>r.fulfill({json:{...session,
    session_id:decodeURIComponent(new URL(r.request().url()).pathname.split('/')[3])}}));
  await page.route('**/v1/sessions/*/messages',r=>r.fulfill({json:{messages:hostMessages(host)}}));
  await page.route('**/v1/sessions/*/artifacts',r=>r.fulfill({json:{artifacts:[
    {name:'source.md',path:'source.md',kind:'markdown',size:140,modified_at:1},
  ]}}));
  await page.route('**/v1/sessions/*/artifacts/read?**',r=>{
    const params=new URL(r.request().url()).searchParams;
    const replyId=params.get('reply_id');
    if(replyId && replyId!==`reply-${host}-1`) {
      return r.fulfill({status:404,json:{ok:false,path:params.get('path')||'',code:'task_artifact_version_unknown'}});
    }
    const historical=Boolean(replyId || params.get('history'));
    return r.fulfill({json:{ok:true,path:'source.md',kind:'markdown',...(historical?{historical:true}:{}),
      content:'# Shared source\n\nExisting material, opened without executing work.',size:140}});
  });
  await page.route('**/v1/projects?**',r=>r.fulfill({json:{ok:true,projects:[project],residents:[],team:[]}}));
  await page.route(`**/v1/projects/${projectId}`,r=>r.fulfill({json:{ok:true,project:{...project,tasks,artifacts:[]},
    members,archived_members:[],tasks:{},artifacts:0,needs_you:[]}}));
  await page.route(`**/v1/projects/${projectId}/members/*/conversation`,r=>{
    const id=new URL(r.request().url()).pathname.split('/')[5];
    return r.fulfill({json:{ok:true,project_id:projectId,member_id:id,session_id:`${projectId}#${id}#conversation`,
      workspace:project.workspace,agent:'cowork',created:false}});
  });
  await page.route('**/v1/super-assistant',r=>r.fulfill({json:{ok:true,authenticated:true,
    identity:{id:'sa-'+'a'.repeat(32),name:'Shell assistant',created_at:1,updated_at:1},
    context:'shared-shell-assistant',capabilities:{conversation:true}}}));
  await page.route('**/v1/super-assistant/conversation',r=>r.fulfill({json:{ok:true,session_id:sid,workspace:session.workspace}}));
  await page.route('**/v1/super-assistant/workspace**',r=>r.fulfill({json:{ok:true,entries:[
    {id:'shell-plan',kind:'plan',title:'Existing assistant plan',content:'Read the same source.',status:'active',
      due_at:'',revision:'one',created_at:1,updated_at:1},
  ]}}));
  await page.goto('/');
  if(host==='assistant') await page.getByTestId('nav-super-assistant').click();
  else if(host==='employee') await page.locator('[data-testid="project-employee-line"][data-member-id="editor"]').click();
  else if(host==='coordinator') await page.getByTestId('project-owner-line').filter({hasText:'Shell lead'}).click();
  else await page.getByText(title,{exact:true}).first().click();
  await expect(page.locator('.main-chat')).toContainText(`Current ${host} record.`);
  const input=page.locator('.main-chat textarea').last();
  await expect(input).toBeEditable();
  await input.fill(`Unsent ${host} draft.\nKeep this second line and its recipient.`);
  await expect(page.locator('.sidebar')).toBeVisible();
  await expect(page.locator('.app')).not.toHaveClass(/nav-collapsed/);
  return input;
}

// Owner's native counterexample: a real pending write was above all history while
// a queued assignment masqueraded as work already recorded. Exercise the event
// flow and usable controls, not only static split geometry.
for(const host of ['ordinary','assistant','employee','coordinator'] as const) {
  test(`${host}: pending authorization stays beside the input while history stays chronological`,async({page})=>{
    await page.setViewportSize({width:980,height:820});
    const decisions:Record<string,unknown>[]=[];
    let prompt:Record<string,unknown>={};
    await page.routeWebSocket(/\/ws\/session\//,ws=>{
      const sid=decodeURIComponent(new URL(ws.url()).pathname.split('/').pop()!);
      const send=(type:string,data:Record<string,unknown>={})=>ws.send(JSON.stringify({type,data}));
      send('ready',{session_id:sid,mode:'interactive',snapshot:{messages:hostMessages(host),running:false}});
      ws.onMessage(raw=>{
        const message=JSON.parse(String(raw));
        if(message.type==='user_message') {
          send('user_message_accepted',{session_id:sid,client_message_id:message.client_message_id});
          send('turn_start',{input:message.text,client_message_id:message.client_message_id});
          const args={path:'approval-order.md',content:Array.from({length:120},(_,i)=>`Verified source line ${i+1}`).join('\n')};
          send('tool_proposed',{name:'write_file',arguments:args,tool_call_id:'write-current'});
          prompt={session_id:sid,prompt_kind:'approval',prompt_id:`write-${host}`};
          send('permission_required',{...prompt,name:'write_file',arguments:args,reason:'Review this exact write.'});
        } else if(message.type==='approval') {
          decisions.push({...message,sourceSession:sid});
          send('prompt_response_accepted',{...prompt,resolution:message.decision});
          send('tool_finished',{name:'write_file',tool_call_id:'write-current',status:'denied'});
          send('assistant_message',{text:'The requested write was declined.'});send('turn_done');
        }
      });
    });
    const input=await enterHost(page,host,true);
    const request=`Please prepare the ${host} source summary.`;
    await input.fill(request);
    await expect(page.getByTestId('composer-dock-full').getByRole('button',{name:'Send',exact:true})).toBeEnabled();
    await input.press('Enter');
    const approval=page.getByTestId('approval-row');
    await expect(approval).toContainText('approval-order.md');
    await input.fill('Keep this unsent follow-up.');
    const history=page.locator('.main-chat .main-scroll');
    await expect.soft(history).not.toContainText('Queued assignment without any execution');
    if(host!=='ordinary') {
      const progressId = host === 'assistant' ? 'assistant-turn-activity' : 'turn-progress';
      await expect.soft(history.getByTestId(progressId).last()).toBeVisible();
      expect.soft(await page.getByText(request,{exact:true}).evaluate((el, id)=>{
        const activity=Array.from(document.querySelectorAll(`[data-testid="${id}"]`)).at(-1);
        return !!activity&&!!(el.compareDocumentPosition(activity)&Node.DOCUMENT_POSITION_FOLLOWING);
      }, progressId)).toBe(true);
    }
    expect.soft(await approval.evaluate(el=>!!el.closest('.main-scroll'))).toBe(false);
    const expectDock=async()=>{
      // A trigger can remain clickable while its label overflows its flex wrapper
      // and covers the next control. Check the actual child boundary as well.
      await expect.poll(()=>page.locator('[data-testid="composer-row"]').evaluate(row=>
        [...row.querySelectorAll<HTMLElement>('[data-testid="space-menu"], [data-testid="permission-menu"], .dd .pill')]
          .filter(el=>el.getBoundingClientRect().width>0)
          .filter(el=>{const r=el.getBoundingClientRect(),p=el.parentElement!.getBoundingClientRect();return r.left<p.left-1||r.right>p.right+1;})
          .map(el=>el.getAttribute('data-testid')||el.textContent?.trim())
      )).toEqual([]);
      await expect(approval.getByRole('button',{name:'Allow',exact:true})).toBeInViewport();
      await expect(approval.getByRole('button',{name:'Deny',exact:true})).toBeInViewport();
      await expect(input).toBeInViewport();
      expect(await approval.evaluate(el=>{
        const box=el.closest('.conversation-response-dock')?.getBoundingClientRect(),composer=document.querySelector('[data-testid="composer-dock-full"]')!.getBoundingClientRect();
        const buttons=[...el.querySelectorAll('button')].filter(b=>['Allow','Deny'].includes(b.textContent?.trim()||''));
        return !!box&&box.bottom<=composer.top+1&&buttons.length===2&&buttons.every(b=>{const r=b.getBoundingClientRect(),hit=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);return hit===b||!!hit&&b.contains(hit);});
      })).toBe(true);
    };
    // Pending must stay accessible at both ends of the history, with no automatic
    // jump to old messages when the user inspects or answers the card.
    await history.evaluate(el=>{el.scrollTop=el.scrollHeight;el.dispatchEvent(new Event('scroll'));});
    await expectDock();
    await history.evaluate(el=>{el.scrollTop=200;el.dispatchEvent(new Event('scroll'));});
    const reading=await history.evaluate(el=>el.scrollTop);
    await approval.getByRole('button',{name:/preview/i}).click();
    await expectDock();
    // Expanded authorization must expose enough text to assess the request, not
    // merely leave its buttons on screen above a one-line clipped preview.
    expect(await approval.locator('.approval-prev').evaluate(el=>{
      const r=el.getBoundingClientRect(),dock=el.closest('.conversation-response-dock')!.getBoundingClientRect();
      return Math.min(r.bottom,dock.bottom)-Math.max(r.top,dock.top);
    })).toBeGreaterThanOrEqual(96);
    await expect.poll(()=>history.evaluate(el=>el.scrollTop)).toBeCloseTo(reading,0);
    await page.screenshot({path:path.join(capture,`pending-${host}-expanded.png`)});
    if(host==='employee') {
      await page.setViewportSize({width:760,height:520});
      for(const lines of [4,7,12]) {
        const draft=Array.from({length:lines},(_,i)=>`Unsent follow-up line ${i+1}`).join('\n');
        await input.fill(draft);
        await expectDock();
        await expect(input).toHaveValue(draft);
        expect(await input.evaluate(el=>{const r=el.getBoundingClientRect();return r.height<=105&&['auto','scroll'].includes(getComputedStyle(el).overflowY);})).toBe(true);
        expect(await approval.locator('.approval-prev').evaluate(el=>{
          const r=el.getBoundingClientRect(),dock=el.closest('.conversation-response-dock')!.getBoundingClientRect();
          return Math.min(r.bottom,dock.bottom)-Math.max(r.top,dock.top);
        })).toBeGreaterThanOrEqual(64);
      }
      await page.screenshot({path:path.join(capture,'pending-employee-short-long-draft.png')});
      await page.setViewportSize({width:980,height:820});
      // Enlarging the window restores the shared draft height without losing text.
      await expect.poll(()=>input.evaluate(el=>el.getBoundingClientRect().height)).toBeGreaterThan(105);
      await input.fill('Keep this unsent follow-up.');
      await openRailView(page,'artifacts');
      await expectDock();
      await expectSplit(page);
      await page.screenshot({path:path.join(capture,'pending-employee-with-viewer.png')});
      await page.keyboard.press(`${mod}+Shift+B`);
    }
    await approval.getByRole('button',{name:'Deny',exact:true}).click();
    await expect.poll(()=>decisions.length).toBe(1);
    // The WebSocket itself binds the session; the wire response carries prompt_id.
    expect(decisions[0]).toMatchObject({sourceSession:prompt.session_id,prompt_id:prompt.prompt_id,type:'approval',decision:'deny'});
    await expect(approval).toHaveCount(0);
    await expect(input).toHaveValue('Keep this unsent follow-up.');
    await expect(history).toContainText('The requested write was declined.');
  });
}

async function splitSnapshot(page: Page) {
  return page.evaluate(() => {
    const visible=(e:Element)=>{const r=e.getBoundingClientRect();return r.width>0&&r.height>0&&getComputedStyle(e).visibility!=='hidden';};
    const first=(s:string)=>[...document.querySelectorAll<HTMLElement>(s)].find(visible);
    const rect=(e?:HTMLElement)=>{if(!e)return null;const r=e.getBoundingClientRect();return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width,height:r.height};};
    const rail=first('.right-rail'),chat=first('.main-chat'),input=first('.main-chat textarea');
    const controls=[...document.querySelectorAll<HTMLButtonElement>('.main-chat [data-testid="composer-row"] button,.main-chat [data-testid="composer-model-hint"] button')].filter(visible).map(button=>{
      const r=button.getBoundingClientRect(),hit=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);
      return {name:button.getAttribute('aria-label')||button.title||button.textContent?.trim(),rect:rect(button)!,
        blocked:!!button.closest('[inert]'),disabled:button.disabled,hit:!!hit&&(hit===button||button.contains(hit)),
        dragShieldHit:!!hit?.closest('[data-testid="rail-resize-shield"]')};
    });
    // app-main-region is display:contents and deliberately has no layout box. The viewer
    // belongs against the actual app edge, even when an auxiliary aside is open.
    return {rail:rect(rail),chat:rect(chat),input:rect(input),workspace:rect(first('.main-workspace')),appRegion:rect(first('.app')),
      controls,
      sidebar:rect(first('.sidebar')),modal:rail?.getAttribute('aria-modal'),
      inputTextClipped:!!input && input.scrollHeight > input.clientHeight+1 && !['auto','scroll'].includes(getComputedStyle(input).overflowY),
      inputBlocked:!!input?.closest('[inert]'),inputHit:!!input&&(()=>{const r=input.getBoundingClientRect();
        const hit=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);return hit===input||!!hit&&input.contains(hit);})(),
      dragShieldHit:!!input&&(()=>{const r=input.getBoundingClientRect();
        return !!document.elementFromPoint(r.left+r.width/2,r.top+r.height/2)?.closest('[data-testid="rail-resize-shield"]');})(),
      documentOverflow:document.documentElement.scrollWidth>innerWidth+1,viewportHeight:innerHeight};
  });
}

async function expectSplit(page: Page, leftOpen=true, dragging=false) {
  await expect(page.locator('.right-rail')).not.toHaveAttribute('aria-modal','true');
  await expect(page.getByTestId('rail-resize-handle')).toBeVisible();
  await expect.poll(async()=>{
    const s=await splitSnapshot(page),issues:string[]=[];
    const missing=Object.entries({rail:s.rail,chat:s.chat,input:s.input,workspace:s.workspace,app:s.appRegion})
      .filter(([,rect])=>!rect).map(([name])=>`missing visible split region: ${name}`);
    if(!s.rail||!s.chat||!s.input||!s.workspace||!s.appRegion)return missing;
    if(s.modal==='true'||s.inputBlocked)issues.push('browsing made the conversation modal/inert');
    if(Math.abs(s.rail.right-s.workspace.right)>2)issues.push('viewer moved away from workspace edge');
    if(Math.abs(s.workspace.right-s.appRegion.right)>2)issues.push('auxiliary panel shrank the whole browsing workspace');
    if(s.chat.right>s.rail.left+1||s.input.right>s.rail.left+1)issues.push('viewer overlaps conversation/input');
    // The temporary pointer shield keeps an in-flight drag alive across iframes. It may own
    // hit testing only while the pointer is down; geometry and non-inert input still apply.
    if(s.input.left<s.chat.left-1||s.input.bottom>s.viewportHeight+1||!(s.inputHit||(dragging&&s.dragShieldHit)))issues.push('input clipped or not hit-testable');
    if(s.inputTextClipped)issues.push('draft text is clipped without a scrollable input');
    if(s.controls.length===0)issues.push('composer controls missing');
    for(const control of s.controls) {
      const r=control.rect;
      if(r.left<s.chat.left-1||r.right>Math.min(s.chat.right,s.rail.left)+1||r.top<s.chat.top-1||r.bottom>s.viewportHeight+1)
        issues.push(`composer control outside conversation: ${control.name}`);
      if(control.blocked||(!control.disabled&&!(control.hit||(dragging&&control.dragShieldHit))))
        issues.push(`composer control not hit-testable: ${control.name}`);
    }
    if(s.chat.width<=0||s.input.width<=0||s.documentOverflow)issues.push('collapsed/overflowing content');
    if(leftOpen&&(!s.sidebar||s.sidebar.width<100||s.workspace.left<s.sidebar.right-1))issues.push('expanded left navigation lost');
    return issues;
  }).toEqual([]);
}

async function expectMaximized(page: Page) {
  await expect(page.locator('.main-chat')).toBeHidden();
  await expect(page.locator('.employee-panel:visible,.assistant-session-panel:visible')).toHaveCount(0);
  await expect(page.locator('.sidebar')).toBeVisible();
  await expect(page.locator('.app')).not.toHaveClass(/nav-collapsed/);
  await expect.poll(async()=>{
    const s=await splitSnapshot(page);
    return !!s.rail&&!!s.workspace&&!!s.sidebar&&s.workspace.left>=s.sidebar.right-1
      &&Math.abs(s.rail.left-s.workspace.left)<=2&&Math.abs(s.rail.width-s.workspace.width)<=2;
  }).toBe(true);
  // A hidden auxiliary aside must not leave an invisible modal making both regions inert.
  const navigation=page.locator('.sidebar button:visible').first();
  const restore=page.getByTestId('rail-maximize-toggle');
  for(const button of [navigation,restore]) {
    await expect.poll(()=>button.evaluate(el=>{
      const r=el.getBoundingClientRect(),hit=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);
      return !el.closest('[inert]')&&!!hit&&(hit===el||el.contains(hit));
    })).toBe(true);
    await button.focus();
    await expect(button).toBeFocused();
  }
}

async function dragThroughPositions(page: Page) {
  const handle=page.getByTestId('rail-resize-handle');
  await handle.press('Home');
  await expectSplit(page);
  const minimum=Number(await handle.getAttribute('aria-valuemin'));
  const maximum=Number(await handle.getAttribute('aria-valuemax'));
  // A nonzero ARIA range alone is insufficient: subsequent points must move the actual edge.
  expect(maximum-minimum).toBeGreaterThanOrEqual(24);
  await expect.poll(async()=>Math.abs((await splitSnapshot(page)).rail!.width-minimum)).toBeLessThanOrEqual(2);
  const before=(await splitSnapshot(page)).rail!.width;
  const grip=(await handle.boundingBox())!;
  const x=grip.x+grip.width/2,y=grip.y+Math.min(150,grip.height/2);
  await page.locator('.main-chat textarea').last().click();
  await page.mouse.move(0,0);
  await page.mouse.move(x,y);
  await expect.poll(()=>handle.evaluate(el=>{
    const r=el.getBoundingClientRect(),hit=document.elementFromPoint(r.left+r.width/2,r.top+Math.min(150,r.height/2));
    const color=getComputedStyle(el,'::after').backgroundColor;
    return {hit:!!hit&&(hit===el||el.contains(hit)),hover:el.matches(':hover'),cursor:getComputedStyle(el).cursor,
      highlight:color!=='transparent'&&color!=='rgba(0, 0, 0, 0)'};
  })).toEqual({hit:true,hover:true,cursor:'col-resize',highlight:true});
  const distance=Math.min(64,maximum-minimum-2);
  const points=[distance/3,distance*2/3,distance,distance/2];
  await page.mouse.down();
  try {
    for(const delta of points) {
      await page.mouse.move(x-delta,y);
      await expect.poll(async()=>Math.abs((await splitSnapshot(page)).rail!.width-(before+delta))).toBeLessThanOrEqual(3);
      await expectSplit(page,true,true);
    }
  } finally { await page.mouse.up(); }
  await expect(page.getByTestId('rail-resize-shield')).toHaveCount(0);
  await expectSplit(page);
  const chosen=(await splitSnapshot(page)).rail!.width;
  expect(chosen-before).toBeGreaterThan(8);
  await page.mouse.move(x+40,y);
  await expect.poll(async()=>Math.abs((await splitSnapshot(page)).rail!.width-chosen)).toBeLessThanOrEqual(2);
  return chosen;
}

for(const host of ['ordinary','assistant','employee','coordinator'] as const) {
  test(`${host}: the same split remains draggable beside expanded navigation at 980 and 900`,async({page})=>{
    test.setTimeout(90000);
    await page.setViewportSize({width:1440,height:820});
    const input=await enterHost(page,host),draft=await input.inputValue();
    await page.getByTestId('composer-wrap').locator('input[type=file]').setInputFiles({name:'retained-note.txt',mimeType:'text/plain',buffer:Buffer.from('Keep the unsent source')});
    await expect(page.getByText('retained-note.txt',{exact:true})).toBeVisible();
    if(host==='assistant') {
      await page.getByTestId('assistant-card-toggle').click();
      await page.getByTestId('assistant-nav-plans').click();
      await expect(page.locator('.assistant-session-panel')).toBeVisible();
    }
    // The assistant must use the common entry too; its auxiliary panel may not own the viewer.
    await page.getByTestId('session-action-panel').click();
    if (host==='employee'||host==='coordinator') {
      await openRailView(page,'files');
      await expect(page.getByTestId('rail-tab-files')).toBeVisible();
      await expect(page.getByTestId('rail-tab-browser')).toHaveCount(0);
    } else {
      await openRailView(page,'browser');
      await expect(page.getByTestId('browser-address')).toBeVisible();
    }
    await expectSplit(page);
    if(host==='assistant') {
      // Opening the shared viewer yields auxiliary space. At a genuinely wide center,
      // the user can explicitly reopen that aside without moving the viewer itself.
      await expect(page.locator('.assistant-session-panel')).toBeHidden();
      await expect.poll(()=>page.locator('.main-chat').evaluate(el=>el.getBoundingClientRect().width)).toBeGreaterThanOrEqual(800);
      await page.getByTestId('assistant-card-toggle').click();
      await page.getByTestId('assistant-nav-plans').click();
      // Keep the auxiliary aside genuinely open before maximizing, so hiding the chat cannot
      // silently turn its zero-width measurement into an invisible modal over the whole app.
      await expect(page.locator('.assistant-session-panel')).toBeVisible();
      await expect(page.locator('.assistant-session-panel')).not.toHaveAttribute('aria-modal','true');
      await expectSplit(page);
      await page.getByTestId('rail-maximize-toggle').click();
      await expectMaximized(page);
      await page.screenshot({animations:'disabled',path:path.join(capture,'shared-shell-assistant-wide-aux-max.png')});
      await page.getByTestId('rail-maximize-toggle').click();
      await expect(page.locator('.assistant-session-panel')).toBeVisible();
      await expect(page.locator('.assistant-session-panel')).not.toHaveAttribute('aria-modal','true');
      await expectSplit(page);
      await expect(input).toHaveValue(draft);
      await page.screenshot({animations:'disabled',path:path.join(capture,'shared-shell-assistant-wide-aux-restored.png')});
    }
    for(const width of [980,900]) {
      await page.setViewportSize({width,height:740});
      await expectSplit(page);
      await dragThroughPositions(page);
    }
    await page.screenshot({animations:'disabled',path:path.join(capture,`shared-shell-${host}-900-split.png`)});
    // Reclaiming/restoring space is a manual nav action, never an implicit preview side effect.
    await page.keyboard.press(`${mod}+b`);
    await expect(page.locator('.app')).toHaveClass(/nav-collapsed/);
    await expectSplit(page,false);
    await page.keyboard.press(`${mod}+b`);
    await expect(page.locator('.app')).not.toHaveClass(/nav-collapsed/);
    await expectSplit(page);
    const chosen=(await splitSnapshot(page)).rail!.width;
    const reading=page.locator('.main-chat .main-scroll');
    await reading.evaluate(el=>{el.scrollTop=(el.scrollHeight-el.clientHeight)*0.4;el.dispatchEvent(new Event('scroll'));});
    const readingTop=await reading.evaluate(el=>el.scrollTop);
    expect(readingTop).toBeGreaterThan(80);
    await page.getByTestId('rail-maximize-toggle').click();
    await expectMaximized(page);
    await page.screenshot({animations:'disabled',path:path.join(capture,`shared-shell-${host}-900-max.png`)});
    await page.getByTestId('rail-maximize-toggle').click();
    await expectSplit(page);
    await expect.poll(async()=>Math.abs((await splitSnapshot(page)).rail!.width-chosen)).toBeLessThanOrEqual(2);
    await expect(input).toHaveValue(draft);
    await expect.poll(()=>reading.evaluate(el=>el.scrollTop)).toBeCloseTo(readingTop,0);
    await expect(page.getByText('retained-note.txt',{exact:true})).toBeVisible();
    await page.screenshot({animations:'disabled',path:path.join(capture,`shared-shell-${host}-900-restored.png`)});
    await page.getByTestId('rail-close-panel').click();
    await expect(page.locator('.right-rail')).toBeHidden();
    await expect(input).toHaveValue(draft);
    await page.getByTestId('session-action-panel').click();
    await expectSplit(page);
    await expect.poll(async()=>Math.abs((await splitSnapshot(page)).rail!.width-chosen)).toBeLessThanOrEqual(2);
    await expect(input).toHaveValue(draft);
    // An actual file preview must preserve the same left-nav choice and input, not just a tab.
    await page.getByTestId('artifact-chip').click();
    await expect(page.getByRole('heading',{name:'Shared source',exact:true})).toBeVisible();
    await expect(page.locator('.app')).not.toHaveClass(/nav-collapsed/);
    await expectSplit(page);
    await expect(input).toHaveValue(draft);
  });
}

test('Chat keeps the shared browsing entry and a usable nonmodal split',async({page})=>{
  await page.setViewportSize({width:980,height:740});
  const input=await enterHost(page,'chat'),draft=await input.inputValue();
  await expect(page.getByTestId('session-action-panel')).toBeVisible();
  await page.getByTestId('session-action-panel').click();
  await openRailView(page,'browser');
  await expect(page.getByTestId('browser-address')).toBeVisible();
  await expectSplit(page);
  await dragThroughPositions(page);
  await page.getByTestId('rail-close-panel').click();
  await expect(input).toHaveValue(draft);
});

test('the ordinary welcome keeps its input beside the same narrow browsing split',async({page})=>{
  await page.setViewportSize({width:900,height:680});
  await page.goto('/');
  await expect(page.getByTestId('session-intro')).toBeVisible();
  await expect(page.locator('.sidebar')).toBeVisible();
  const input=page.locator('.main-chat textarea').last();
  await input.fill('An unsent first request.\nKeep the welcome input reachable.');
  const draft=await input.inputValue();
  // The existing shortcut also works before a history-derived session title exists.
  await openRailView(page,'browser');
  await expectSplit(page);
  await dragThroughPositions(page);
  await page.screenshot({animations:'disabled',path:path.join(capture,'shared-shell-welcome-900-split.png')});
  await page.getByTestId('rail-maximize-toggle').click();
  await expect(page.locator('.main-chat')).toBeHidden();
  await expect(page.locator('.sidebar')).toBeVisible();
  await page.getByTestId('rail-maximize-toggle').click();
  await expectSplit(page);
  await expect(input).toHaveValue(draft);
  await page.getByTestId('rail-close-panel').click();
  await expect(page.getByTestId('session-intro')).toBeVisible();
  await expect(input).toHaveValue(draft);
});

test('a session webpage uses the shared divider and keeps its document when the viewer is folded',async({page})=>{
  let stopped=false;
  await page.route('**/v1/sessions/*/preview',r=>r.fulfill({json:{available:true,port:5199,running:!stopped,
    url:stopped?null:'http://127.0.0.1:5199/synthetic-preview'}}));
  await page.route('**/v1/sessions/*/preview/stop',r=>{stopped=true;return r.fulfill({json:{ok:true}});});
  await page.route('**/synthetic-preview',r=>r.fulfill({contentType:'text/html',body:
    '<!doctype html><html><body><h1>Preview document</h1><button onclick="this.textContent=Number(this.textContent)+1">0</button></body></html>'}));
  await page.setViewportSize({width:1440,height:820});
  const input=await enterHost(page,'ordinary'),draft=await input.inputValue();
  const frame=page.getByTestId('session-preview-frame');
  await expect(frame).toBeVisible();
  await expect(page.locator('.main-chat [data-testid="session-preview-panel"]')).toHaveCount(0);
  await expectSplit(page);
  const button=page.frameLocator('[data-testid="session-preview-frame"]').getByRole('button');
  await button.click();await expect(button).toHaveText('1');
  const handle=page.getByTestId('rail-resize-handle');
  await handle.focus();await page.keyboard.press('End');
  const initial=(await splitSnapshot(page)).rail!.width,box=(await handle.boundingBox())!;
  const x=box.x+box.width/2,y=box.y+Math.max(150,box.height*.45);
  await page.mouse.move(x,y);await page.mouse.down();
  try {
    // Move through the iframe's original bounds in both directions without losing capture.
    for(const delta of [110,190,70]) {
      await page.mouse.move(x+delta,y,{steps:8});
      await expect.poll(async()=>Math.abs((await splitSnapshot(page)).rail!.width-(initial-delta))).toBeLessThanOrEqual(3);
      await expectSplit(page,true,true);
    }
  } finally {await page.mouse.up();}
  await expect(page.getByTestId('rail-resize-shield')).toHaveCount(0);
  await button.click();await expect(button).toHaveText('2');
  await page.getByTestId('rail-close-panel').click();
  await expect(frame).toBeHidden();
  await page.getByTestId('session-action-panel').click();
  await expect(frame).toBeVisible();await expect(button).toHaveText('2');
  await expect(input).toHaveValue(draft);await expectSplit(page);
  await page.screenshot({animations:'disabled',path:path.join(capture,'shared-shell-live-page-restored.png')});
  await page.getByTestId('rail-maximize-toggle').click();await expectMaximized(page);
  await page.screenshot({animations:'disabled',path:path.join(capture,'shared-shell-live-page-max.png')});
  await page.getByTestId('rail-maximize-toggle').click();
  await page.getByTestId('session-preview-stop').click();
  await expect(frame).toHaveCount(0);
  await expect(page.getByTestId('rail-tab-preview')).toHaveCount(0);
  await expect(input).toHaveValue(draft);
});

test('ordinary conversations restore reading after delayed history without following new work until sending',async({page})=>{
  await page.setViewportSize({width:1280,height:800});
  await page.addInitScript(()=>{
    localStorage.setItem('openwork-language','en');
    localStorage.setItem('coworker:rail-open:v1','0');
    localStorage.setItem('kdnawork:last-conversation-kind','ordinary');
  });
  const sessions=['A','B'].map((letter,index)=>({session_id:`reading-${letter}`,title:`Reading ${letter}`,
    workspace:`/synthetic/reading-${letter}`,agent:'cowork',model:'synthetic',mode:'interactive',
    messages:index?1:24,updated_at:index?'2026-09-28':'2026-09-29',pinned:true}));
  const messagesA=Array.from({length:24},(_,i)=>({role:'assistant',content:`Retained A paragraph ${i+1}. `+'Read this existing work in its original conversation. '.repeat(5)}));
  let holdA=false,releaseA:(()=>void)|undefined,requestedA=false;
  const sockets=new Map<string,(type:string,data?:Record<string,unknown>)=>void>();
  await page.route('**/v1/sessions',r=>r.fulfill({json:{sessions}}));
  await page.route(/\/v1\/sessions\/[^/?]+$/,r=>{
    const sid=decodeURIComponent(new URL(r.request().url()).pathname.split('/')[3]);
    return r.fulfill({json:sessions.find(row=>row.session_id===sid)||sessions[0]});
  });
  await page.route('**/v1/sessions/*/messages',async r=>{
    const sid=decodeURIComponent(new URL(r.request().url()).pathname.split('/')[3]);
    if(sid==='reading-A'&&holdA){requestedA=true;await new Promise<void>(resolve=>{releaseA=resolve;});}
    await r.fulfill({json:{messages:sid==='reading-A'?messagesA:[{role:'assistant',content:'The shorter B conversation.'}]}});
  });
  await page.routeWebSocket(/\/ws\/session\//,ws=>{
    const sid=decodeURIComponent(new URL(ws.url()).pathname.split('/').pop()!);
    const send=(type:string,data:Record<string,unknown>={})=>ws.send(JSON.stringify({type,data}));
    sockets.set(sid,send);send('ready',{session_id:sid,mode:'interactive'});
    ws.onMessage(raw=>{
      const message=JSON.parse(String(raw));
      if(message.type!=='user_message')return;
      send('user_message_accepted',{session_id:sid,client_message_id:message.client_message_id});
      send('turn_start',{input:message.text,client_message_id:message.client_message_id});
      send('assistant_message',{text:'The new submitted turn.'});send('turn_done');
    });
  });
  await page.goto('/');
  await page.locator('.sidebar').getByText('Reading A',{exact:true}).click();
  const reading=page.locator('.main-chat .main-scroll');
  await expect(reading).toContainText('Retained A paragraph 24.');
  await expect.poll(()=>reading.evaluate(el=>el.scrollHeight-el.clientHeight-el.scrollTop)).toBeLessThan(2);
  await reading.evaluate(el=>{el.scrollTop=540;el.dispatchEvent(new Event('scroll'));});
  const saved=await reading.evaluate(el=>el.scrollTop);
  const input=page.locator('.main-chat textarea').last();
  await input.fill('Retained A draft.');
  await page.locator('.sidebar').getByText('Reading B',{exact:true}).click();
  await expect(reading).toContainText('The shorter B conversation.');
  await input.fill('Retained B draft.');
  holdA=true;
  try {
    await page.locator('.sidebar').getByText('Reading A',{exact:true}).click();
    await expect.poll(()=>requestedA).toBe(true);
    // The target owns its loading state; the previous conversation must not appear
    // under A's heading or overwrite A's saved reading position.
    await expect(reading.getByRole('status')).toHaveText('Loading…');
    await expect(reading).not.toContainText('The shorter B conversation.');
    await expect(page.getByRole('heading',{name:'Reading A',exact:true})).toBeVisible();
    releaseA!();holdA=false;
    await expect(reading).toContainText('Retained A paragraph 24.');
    await expect.poll(()=>reading.evaluate(el=>el.scrollTop)).toBeCloseTo(saved,0);
    await expect(input).toHaveValue('Retained A draft.');
    sockets.get('reading-A')!('assistant_message',{text:'Later background work. '.repeat(100)});
    await expect(reading).toContainText('Later background work.');
    await expect.poll(()=>reading.evaluate(el=>el.scrollTop)).toBeCloseTo(saved,0);
    await input.fill('Continue from this conversation.');await input.press('Enter');
    await expect(reading).toContainText('The new submitted turn.');
    await expect.poll(()=>reading.evaluate(el=>el.scrollHeight-el.clientHeight-el.scrollTop)).toBeLessThan(2);
    await page.locator('.sidebar').getByText('Reading B',{exact:true}).click();
    await expect(input).toHaveValue('Retained B draft.');
  } finally {releaseA?.();}
});
