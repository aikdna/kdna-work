import {type Page} from '@playwright/test';
import {test, expect, sendAppEvent, openRailView} from './fixtures';
import {assertSubpageChrome} from './subpage-contract';
import path from 'node:path';

const capture = process.env.KDNA_SUBPAGE_CAPTURE || 'test-results/employee-work-records';
const projectId = 'pc123456789ab';
const projectTitle = '社区活动资料核对';
const taskId = 'source-check';
const taskTitle = '核对原材料并整理说明';
const sidA = `${projectId}#editor-a#conversation`;
const sidB = `${projectId}#editor-b#conversation`;
const attemptA = `${projectId}#editor-a#${taskId}#012345abcdef`;
const attemptB = `${projectId}#editor-b#${taskId}#fedcba543210`;
const file = '材料核对说明.md';
const progressA = '小林已读取原材料，正在逐项核对日期。';
const finishedA = '小林已完成核对，原执行记录与文件继续保留。';
const progressB = '小周接手后正在核对新增场地信息。';
const draftA = '给小林的未发送反馈：先保留已确认日期。';
const draftB = '给小周的未发送反馈：只核对新增场地。';
const conversationTailA = '小林持续交流末尾：这里不是所选执行记录。';

type Phase = 'running' | 'reported' | 'handed-off' | 'interrupted';

async function setupRecords(page:Page, initial:Phase, includeDeferredRecord=false) {
  let phase = initial;
  let holdReported = false;
  let releaseReported = () => {};
  let pendingReportedReads = 0;
  const reportedGate = new Promise<void>(resolve => {releaseReported = resolve;});
  let holdConversationA = false;
  let pendingConversationReads = 0;
  let releaseConversationA = () => {};
  const conversationGate = new Promise<void>(resolve => {releaseConversationA = resolve;});
  const reads:{sessionId:string;path:string}[] = [];
  const sockets:string[] = [];
  const sends:{sessionId:string;text:string;clientMessageId:string}[] = [];
  const mutations:string[] = [];
  const pendingModes:(()=>void)[]=[];
  const members = [
    {id:'lead',name:'资料负责人',role:'coordinator',kind:'coordinator',status:'active',tenure:'project',artifacts:0,
      conversation_session_id:`${projectId}#lead#conversation`,conversation_writable:true},
    {id:'editor-a',name:'小林',role:'editor',role_title:'资料编辑',kind:'cowork',status:'active',tenure:'project',artifacts:1,
      conversation_session_id:sidA,conversation_writable:true},
    {id:'editor-b',name:'小周',role:'reviewer',role_title:'场地核对',kind:'cowork',status:'active',tenure:'project',artifacts:0,
      conversation_session_id:sidB,conversation_writable:true},
  ];
  const snapshot = () => {
    const complete = phase === 'reported' || phase === 'handed-off';
    const status = phase === 'reported' ? 'reported' : phase === 'interrupted' ? 'interrupted' : 'running';
    const task = {id:taskId,title:taskTitle,status,assignee:phase==='handed-off'?'editor-b':'editor-a',
      instructions:'只使用已确认的原材料。',criteria:['每个日期有原材料出处'],
      runs:[{session_id:attemptA,status:phase==='interrupted'?'interrupted':complete?'reported':'running',...(complete?{artifact:file}:{})},
        ...(phase==='handed-off'?[{session_id:attemptB,status:'running'}]:[])],
      ...(complete?{report:{summary:'原稿已提交，尚待用户确认。',artifacts:['source-report'],evidence:{session_id:attemptA}}}:{}),
      ...(phase==='handed-off'?{handoff:{from:'editor-a',to:'editor-b',reason:'核对新增场地',at:1790640000}}:{}),
    };
    const extraTasks = includeDeferredRecord ? [{id:'older-notes',title:'尚未展开的补充记录',status:'reported',assignee:'editor-a',
      instructions:'阅读已有补充记录。',criteria:[],
      runs:[{session_id:`${projectId}#editor-a#older-notes#123456abcdee`,status:'reported'}]}] : [];
    const artifacts = complete?[{id:'source-report',path:file,task_id:taskId,produced_by:'editor-a',kind:'text/markdown',sha256:'a'.repeat(64)}]:[];
    const overview = {id:projectId,title:projectTitle,goal:'保留原材料及每次工作的出处。',workspace:'/synthetic/work-records',
      scope:'project',status:'active',coordinator_agent_id:'lead',coordinator_may_add_members:false,members,archived_members:[],
      tasks:{[status]:1,...(includeDeferredRecord?{reported:1}:{})},task_items:[task,...extraTasks],queued_tasks:[],interrupted_tasks:phase==='interrupted'?[{id:taskId,title:taskTitle,attempts:1,reason:'执行进程已退出'}]:[],artifacts:artifacts.length,needs_you:[]};
    return {overview,detail:{ok:true,assistant_managed:false,project:{...overview,tasks:[task,...extraTasks],artifacts},
      members,archived_members:[],tasks:overview.tasks,artifacts:artifacts.length,needs_you:[]}};
  };
  await page.addInitScript(() => {
    localStorage.setItem('openwork-language','zh');
    localStorage.setItem('openwork-theme','light');
    localStorage.setItem('coworker:rail-open:v1','0');
  });
  page.on('request',request => {
    if(request.method()==='POST' && request.url().includes('/v1/projects/')) mutations.push(new URL(request.url()).pathname);
  });
  await page.route('**/v1/projects?**',route=>route.fulfill({json:{ok:true,projects:[snapshot().overview],residents:[],team:[]}}));
  await page.route(`**/v1/projects/${projectId}`,route=>route.fulfill({json:snapshot().detail}));
  await page.route(`**/v1/projects/${projectId}/members/*/conversation`,route=>{
    const memberId = new URL(route.request().url()).pathname.split('/')[5];
    return route.fulfill({json:{ok:true,project_id:projectId,member_id:memberId,session_id:`${projectId}#${memberId}#conversation`,
      workspace:'/synthetic/work-records',agent:'cowork',created:false}});
  });
  await page.route(/\/v1\/sessions\/[^/?]+$/,route=>{
    const sid = decodeURIComponent(new URL(route.request().url()).pathname.split('/')[3]);
    if(!sid.startsWith(`${projectId}#`)) return route.fallback();
    return route.fulfill({json:{session_id:sid,title:sid===sidA?'小林持续交流':'小周持续交流',workspace:'/synthetic/work-records',
      agent:'cowork',model:'anthropic:claude-opus-4-8',mode:'interactive',messages:2,pinned:false}});
  });
  await page.route('**/v1/sessions/*/messages',async route=>{
    const sid = decodeURIComponent(new URL(route.request().url()).pathname.split('/')[3]);
    if(!sid.startsWith(`${projectId}#`)) return route.fallback();
    const requestedPhase = phase;
    if(sid===attemptA && requestedPhase==='reported' && holdReported) {
      pendingReportedReads++;
      await reportedGate;
    }
    if(sid===sidA && holdConversationA) {
      pendingConversationReads++;
      await conversationGate;
    }
    const messages = sid===attemptA
      ? [{role:'assistant',content:progressA},
        ...(requestedPhase!=='running'?[{role:'assistant',content:`${finishedA}\n\n[原执行文件](artifact:${file})`}]:[])]
      : sid===sidA && initial==='handed-off'
      ? [...Array.from({length:20},(_,index)=>[
        {role:'user',content:`历史交流 ${index+1}：请保留已确认事项及材料出处，不把待定场地写成事实。`},
        {role:'assistant',content:`小林历史答复 ${index+1}：已区分确定事项与待核信息。${'后续修改继续沿用原材料出处，先核对再更新说明。'.repeat(3)}`},
      ]).flat(),{role:'assistant',content:conversationTailA}]
      : [{role:'assistant',content:sid===attemptB?progressB:sid===sidA?'这里是小林的持续交流。':'这里是小周的持续交流。'}];
    return route.fulfill({json:{messages}});
  });
  await page.route(/\/v1\/inbox(?:\?|$)/,route=>route.fulfill({json:{items:[]}}));
  await page.route('**/v1/sessions/*/artifacts/read?**',route=>{
    const url=new URL(route.request().url());
    const sessionId=decodeURIComponent(url.pathname.split('/')[3]);
    reads.push({sessionId,path:url.searchParams.get('path')||''});
    // Distinct bytes make an incorrectly routed request fail the visible-content assertion too.
    return route.fulfill({json:{ok:true,path:file,kind:'markdown',size:120,
      content:sessionId===attemptA?'# 小林原执行文件\n\n日期来自小林交接前的那次执行。':'# 错误来源\n\n不得从当前接手人或持续交流读取原文件。'}});
  });
  // Synthetic transport only: ACK receipts prove the input destination; no model/backend runs.
  await page.routeWebSocket(/\/ws\/session\//,ws=>{
    const sid=decodeURIComponent(new URL(ws.url()).pathname.split('/').pop()!);
    sockets.push(sid);
    ws.send(JSON.stringify({type:'ready',data:{session_id:sid,mode:'interactive'}}));
    ws.onMessage(raw=>{
      const message=JSON.parse(String(raw));
      if(message.type==='set_mode') {pendingModes.push(()=>ws.send(JSON.stringify({type:'mode_changed',data:{session_id:sid,mode:message.mode,request_id:message.request_id}})));return;}
      if(message.type!=='user_message') return;
      sends.push({sessionId:sid,text:message.text,clientMessageId:message.client_message_id||''});
      ws.send(JSON.stringify({type:'user_message_accepted',data:{session_id:sid,client_message_id:message.client_message_id}}));
    });
  });
  await page.goto('/');
  return {reads,sockets,sends,mutations,
    interrupt:()=>{phase='interrupted';},
    confirmModes:()=>{pendingModes.splice(0).forEach(confirm=>confirm());},
    async report() {holdReported=true;phase='reported';await sendAppEvent(page,{type:'data_changed',data:{scope:'projects'}});},
    pendingReportedReads:()=>pendingReportedReads,
    releaseReported:()=>{holdReported=false;releaseReported();},
    delayConversationA:()=>{holdConversationA=true;},
    pendingConversationReads:()=>pendingConversationReads,
    releaseConversationA:()=>{holdConversationA=false;releaseConversationA();},
  };
}

const inputOf=(page:Page)=>page.getByTestId('composer-dock-full').locator('textarea');
test('a running attempt keeps its exact approval beside the composer when the work record is folded',async({page})=>{
  await page.setViewportSize({width:980,height:720});
  const fixture=await setupRecords(page,'running');
  let resolved=false;
  const decisions:{path:string;body:unknown}[]=[];
  const approval={id:'attempt-approval',session_id:attemptA,kind:'approval',title:'核对原材料后写入说明',body:'只更新本次执行的说明文件',
    state:'pending',resolution:null,inbox:'default',created_at:'',resolved_at:null};
  const conversationApproval={...approval,id:'conversation-approval',session_id:sidA,title:'持续交流里另一个待确认事项'};
  await page.route(/\/v1\/inbox(?:\?|$)/,route=>{
    const sid=new URL(route.request().url()).searchParams.get('session_id');
    return route.fulfill({json:{items:sid===sidA?[conversationApproval]:!resolved&&sid===attemptA?[approval]:[]}});
  });
  await page.route('**/v1/inbox/attempt-approval/resolve',route=>{
    decisions.push({path:new URL(route.request().url()).pathname,body:route.request().postDataJSON()});
    if(decisions.length<=2)return route.fulfill({status:409,json:{ok:false,error:'审批暂未保存，请重试。'}});
    resolved=true;return route.fulfill({json:{ok:true}});
  });
  await enterMember(page,'editor-a');
  await inputOf(page).fill(draftA);
  const allow=page.getByTestId('project-work-responses').getByRole('button',{name:'批准',exact:true});
  await expect(allow).toBeVisible();
  expect(await allow.evaluate(el=>!!el.closest('.main-scroll'))).toBe(false);
  await page.getByTestId(`employee-work-record-${taskId}`).click();
  await expect(recordOf(page,attemptA)).toBeHidden();
  // **930 续**：记录卡自己就是视口（卡头钉卡顶、动作行钉卡底）。同一条回应区里还挂着当前
  // 回应卡时，回应区本身会滚动，要把记录这一条先滚进可视范围才够得着。旧断言之所以直接成立，
  // 是因为动作行**飘到回应区底部盖住了卡里的正文**（实测：记录卡 433..580，动作行 480..524
  // 压在正文 492..512 上）——那正是本单修掉的形状，所以这里改成显式滚动再断言。
  await page.getByTestId('conversation-response-dock').evaluate(el => { el.scrollTop = el.scrollHeight; });
  await expect(allow).toBeInViewport();
  await expect(page.getByTestId('project-work-response-source')).toContainText(taskTitle);
  await expect(page.getByTestId('project-work-response-source')).toContainText('第 1 次执行');
  const history=page.locator('.main-chat .main-scroll');
  const reading=await history.evaluate(el=>el.scrollTop);
  for(let retry=0;retry<2;retry++) {
    await page.getByTestId('conversation-response-dock').evaluate(el=>{el.scrollTop=0;});
    await allow.click();
    const error=page.getByRole('alert').filter({hasText:'审批暂未保存，请重试。'});
    await expect(error).toBeInViewport();
    await expect(error).not.toBeFocused();
    await expect.poll(()=>history.evaluate(el=>el.scrollTop)).toBeCloseTo(reading,0);
  }
  await expect(inputOf(page)).toHaveValue(draftA);
  await page.screenshot({path:path.join(capture,'attempt-approval-folded-retry.png')});
  await enterMember(page,'editor-b');
  await expect(allow).toHaveCount(0);
  await enterMember(page,'editor-a');
  await page.getByTestId('conversation-response-dock').evaluate(el => { el.scrollTop = el.scrollHeight; });
  await expect(allow).toBeInViewport();
  await allow.click();
  await expect(allow).toHaveCount(0);
  await expect(page.getByText(conversationApproval.title,{exact:true})).toBeVisible();
  await expect(page.getByTestId('conversation-response-dock').getByRole('button',{name:'批准',exact:true})).toHaveCount(1);
  expect(decisions).toEqual(Array.from({length:3},()=>({path:'/v1/inbox/attempt-approval/resolve',body:{resolution:'allow'}})));
  expect(fixture.sends).toEqual([]);
  expect(fixture.sockets).not.toContain(attemptA);
  await expect(inputOf(page)).toHaveValue(draftA);
});
const recordOf=(page:Page,sid:string)=>page.locator(`.main-chat [data-testid="project-work-record"][data-session-id="${sid}"]`);
async function enterMember(page:Page,member:'editor-a'|'editor-b') {
  await page.locator(`[data-testid="project-employee-line"][data-member-id="${member}"]`).click();
  await expect(page.getByTestId('employee-surface')).toHaveAttribute('data-member-id',member);
  await expect(page.getByTestId('employee-conversation')).toHaveAttribute('data-session-id',member==='editor-a'?sidA:sidB);
  await expect(inputOf(page)).toBeEditable();
}
async function expectVisibleSplit(page:Page) {
  await expect(page.locator('.right-rail')).toBeVisible();
  await expect(page.locator('.right-rail')).not.toHaveAttribute('aria-modal','true');
  await expect(inputOf(page)).toBeInViewport();
  await expect.poll(()=>page.evaluate(()=>{
    const chat=document.querySelector('.main-chat')!,rail=document.querySelector('.right-rail')!;
    const input=document.querySelector('[data-testid="composer-dock-full"] textarea')!;
    const c=chat.getBoundingClientRect(),r=rail.getBoundingClientRect(),i=input.getBoundingClientRect();
    return c.width>0&&r.width>0&&i.width>0&&i.height>0&&c.right<=r.left+1&&i.left>=c.left&&i.right<=r.left+1&&i.top>=c.top&&i.bottom<=innerHeight
      &&!input.closest('[inert]')&&document.elementFromPoint(i.left+i.width/2,i.top+i.height/2)===input
      &&document.documentElement.scrollWidth<=innerWidth+1;
  }),{message:'The work record, send field and right viewer must occupy separate visible regions.'}).toBe(true);
}

test('980: running work remains in the middle through report refresh without changing the employee draft or send source',async({page})=>{
  await page.setViewportSize({width:980,height:820});
  const fixture=await setupRecords(page,'running');
  try {
    await enterMember(page,'editor-a');
    const record=recordOf(page,attemptA),input=inputOf(page);
    await expect(record.getByText(progressA,{exact:true})).toBeVisible();
    await expect(page.getByTestId('employee-surface')).toHaveAttribute('data-activity','running');
    await expect(page.getByTestId(`employee-work-record-${taskId}`)).toContainText('进行中');
    await input.fill(draftA);
    const original=await record.elementHandle();
    if(!original) throw new Error('The original running record was not mounted.');
    await fixture.report();
    await expect(page.getByTestId('employee-surface')).toHaveAttribute('data-activity','reported');
    await expect(page.getByTestId(`employee-work-record-${taskId}`)).toContainText('待验收');
    await expect.poll(fixture.pendingReportedReads).toBeGreaterThan(0);
    // Delayed HTTP is deliberate: a refresh must not blank the previously observed process.
    await expect(record.getByText(progressA,{exact:true})).toBeVisible();
    expect(await record.evaluate((node,retained)=>node===retained,original)).toBe(true);
    await expect(input).toHaveValue(draftA);
    await expect(page.getByTestId('employee-conversation')).toHaveAttribute('data-session-id',sidA);
    fixture.releaseReported();
    await expect(record.getByText(finishedA,{exact:true})).toBeVisible();
    await expect(record.getByText(progressA,{exact:true})).toBeVisible();
    expect(await record.evaluate((node,retained)=>node===retained,original)).toBe(true);
    await record.getByTestId('artifact-chip').click();
    await expect(page.locator('.right-rail').getByRole('heading',{name:'小林原执行文件',exact:true})).toBeVisible();
    await record.getByText(finishedA,{exact:true}).scrollIntoViewIfNeeded();
    await expect(record.getByText(finishedA,{exact:true})).toBeInViewport({ratio:1});
    await expect(input).toHaveValue(draftA);
    await expectVisibleSplit(page);
    await page.screenshot({animations:'disabled',path:path.join(capture,'employee-work-record-file-980-light.png')});
    expect(fixture.reads.length).toBeGreaterThan(0);
    expect(fixture.reads.every(read=>read.sessionId===attemptA&&read.path===file)).toBe(true);
    await expect(page.getByTestId('composer-dock-full').getByRole('button',{name:'发送',exact:true})).toBeEnabled();
    await input.press('Enter');
    await expect.poll(()=>fixture.sends.length).toBe(1);
    expect(fixture.sends[0]).toMatchObject({sessionId:sidA,text:draftA});
    expect(fixture.sends[0].clientMessageId).not.toBe('');
    await expect(input).toHaveValue('');
    const employeeSockets=fixture.sockets.filter(sid=>sid.startsWith(`${projectId}#`));
    expect(employeeSockets.length).toBeGreaterThan(0);
    expect(employeeSockets.every(sid=>sid===sidA)).toBe(true);
    expect(fixture.mutations.every(url=>url.endsWith('/conversation'))).toBe(true);
  } finally {fixture.releaseReported();}
});

test('1440: a handed-off task opens its original employee record in the middle while the right project view stays a viewer',async({page})=>{
  test.setTimeout(60000);
  await page.setViewportSize({width:1440,height:900});
  const fixture=await setupRecords(page,'handed-off');
  try {
  await enterMember(page,'editor-a');
  await inputOf(page).fill(draftA);
  await enterMember(page,'editor-b');
  await inputOf(page).fill(draftB);
  await expect(recordOf(page,attemptB).getByText(progressB,{exact:true})).toBeVisible();
  // Both project-home doors belong to the coordinator. Open that existing UI door first,
  // then return to B with the independent project viewer still open; do not invent a B door.
  await page.getByTestId('project-owner-line').filter({hasText:'资料负责人'}).click();
  await expect(page.getByTestId('employee-surface')).toHaveAttribute('data-member-id','lead');
  if(!await page.getByTestId('employee-panel').isVisible()) await page.getByTestId('hud-toggle').click();
  await page.getByTestId('employee-panel').getByTestId('rail-door-project').click();
  await enterMember(page,'editor-b');
  await expect(inputOf(page)).toHaveValue(draftB);
  const rail=page.locator('.right-rail');
  await rail.getByRole('navigation',{name:'项目主页',exact:true}).getByRole('button',{name:'计划进展',exact:true}).click();
  await rail.locator('.project-task-entry').filter({hasText:taskTitle}).click();
  await expect(rail.locator('.project-task-heading')).toContainText('小周');
  await rail.locator('summary').filter({hasText:/^执行记录$/}).click();
  const originalAttempt=rail.locator('.project-attempt').filter({hasText:'第 1 次执行'});
  await expect(originalAttempt).toContainText('待验收');
  fixture.delayConversationA();
  await originalAttempt.getByRole('button',{name:'查看工作记录',exact:true}).click();
  await expect(page.getByTestId('employee-surface')).toHaveAttribute('data-member-id','editor-a');
  await expect(page.locator('.main-chat h1')).toHaveText('小林');
  await expect.poll(fixture.pendingConversationReads).toBeGreaterThan(0);
  const summary=page.locator(`.main-chat details[data-session-id="${attemptA}"] > summary`);
  // No scrollIntoView/click/focus helper here: the application must locate the selected record.
  await expect(summary).toBeInViewport({ratio:1});
  await expect(page.getByTestId('employee-conversation')).toHaveCount(0);
  fixture.releaseConversationA();
  await expect(page.getByTestId('employee-conversation')).toHaveAttribute('data-session-id',sidA);
  await expect(page.getByTestId('employee-conversation').getByText(conversationTailA,{exact:true})).toHaveCount(1);
  await expect(summary).toBeInViewport({ratio:1});
  // Sample across the browser's smooth-scroll frames after the long history has hydrated.
  // A transient correct location followed by auto-following to the chat tail must fail.
  const positions=await summary.evaluate(async node=>{
    const scroll=node.closest('.main-scroll') as HTMLElement;
    if(!scroll) throw new Error('The selected work summary has no central scroll region.');
    const samples=[];
    for(let frame=0;frame<48;frame++) {
      await new Promise<void>(resolve=>requestAnimationFrame(()=>resolve()));
      const r=node.getBoundingClientRect(),viewport=scroll.getBoundingClientRect();
      samples.push({inside:r.width>0&&r.height>0&&r.top>=viewport.top-1&&r.bottom<=viewport.bottom+1,
        remaining:scroll.scrollHeight-scroll.scrollTop-scroll.clientHeight,
        viewportHeight:scroll.clientHeight,contentHeight:scroll.scrollHeight});
    }
    return samples;
  });
  expect(positions.every(sample=>sample.contentHeight>sample.viewportHeight*3)).toBe(true);
  expect(positions.every(sample=>sample.inside&&sample.remaining>sample.viewportHeight)).toBe(true);
  await expect(page.getByTestId('employee-conversation').getByText(conversationTailA,{exact:true})).not.toBeInViewport();
  await expect(inputOf(page)).toHaveValue(draftA);
  await expect(recordOf(page,attemptA).getByText(finishedA,{exact:true})).toBeVisible();
  await expect(recordOf(page,attemptB)).toHaveCount(0);
  await expect(page.locator('.main-chat').getByText(progressB,{exact:true})).toHaveCount(0);
  await expect(page.getByTestId('employee-surface')).toHaveAttribute('data-activity','idle');
  await expect(rail.locator('.transcript')).toHaveCount(0);
  await expect(rail.getByTestId('project-work-record')).toHaveCount(0);
  await expect(rail.locator('.project-task-heading')).toContainText('小周');
  await expect(page.getByTestId('rail-tab-project')).toContainText(projectTitle);
  // Keep the actual navigation result in the screenshot; do not repair its scroll position.
  await expect(summary).toBeInViewport({ratio:1});
  await expect(recordOf(page,attemptA).getByText(finishedA,{exact:true})).toBeInViewport({ratio:1});
  await expectVisibleSplit(page);
  // The shared subpage checker applies to this actual right-side ProjectDetail PageShell only.
  await assertSubpageChrome(page,'employee-original-record-with-project-home','required');
  await page.screenshot({animations:'disabled',path:path.join(capture,'employee-original-record-project-1440-light.png')});
  await recordOf(page,attemptA).getByTestId('artifact-chip').click();
  await expect(rail.getByRole('heading',{name:'小林原执行文件',exact:true})).toBeVisible();
  await expect(rail.getByText('日期来自小林交接前的那次执行。',{exact:true})).toBeVisible();
  await expect(rail.getByTestId('rail-tabbar')).toBeVisible();
  await expect(rail.getByTestId('rail-tab-file')).toBeInViewport({ratio:1});
  await expect(rail.locator('.artifact-toolbar.compact')).toBeInViewport({ratio:1});
  await expect(rail.getByTestId('rail-close-panel')).toBeInViewport({ratio:1});
  await expect(inputOf(page)).toHaveValue(draftA);
  await expectVisibleSplit(page);
  await page.screenshot({animations:'disabled',path:path.join(capture,'employee-original-record-file-1440-light.png')});
  expect(fixture.reads.length).toBeGreaterThan(0);
  expect(fixture.reads.every(read=>read.sessionId===attemptA&&read.path===file)).toBe(true);
  await page.getByTestId('rail-close-panel').click();
  // The explicit original-record jump has been consumed. Reading somewhere else afterwards
  // is now the user's intent, including on a normal employee doorway after visiting B.
  const centralReading=page.locator('.main-chat .main-scroll');
  await centralReading.evaluate(el=>{el.scrollTop=720;el.dispatchEvent(new Event('scroll'));});
  const returnedTop=await centralReading.evaluate(el=>el.scrollTop);
  await expect(summary).not.toBeInViewport();
  await enterMember(page,'editor-b');
  await expect(inputOf(page)).toHaveValue(draftB);
  await enterMember(page,'editor-a');
  await expect(inputOf(page)).toHaveValue(draftA);
  await expect.poll(()=>centralReading.evaluate(el=>el.scrollTop)).toBeCloseTo(returnedTop,0);
  await expect(summary).not.toBeInViewport();
  await expect(page.locator(`.main-chat details[data-session-id="${attemptA}"]`)).toHaveAttribute('open','');
  await expect(page.getByTestId('composer-dock-full').getByRole('button',{name:'发送',exact:true})).toBeEnabled();
  await inputOf(page).press('Enter');
  await expect.poll(()=>fixture.sends.length).toBe(1);
  expect(fixture.sends[0]).toMatchObject({sessionId:sidA,text:draftA});
  expect(fixture.sends[0].clientMessageId).not.toBe('');
  expect(fixture.sockets.filter(sid=>sid.startsWith(`${projectId}#`)).every(sid=>[sidA,sidB,`${projectId}#lead#conversation`].includes(sid))).toBe(true);
  expect(fixture.mutations.every(url=>url.endsWith('/conversation'))).toBe(true);
  } finally {fixture.releaseConversationA();}
});

test('returning to an employee waits for expanded attempt history before restoring a deep reading position',async({page})=>{
  await page.setViewportSize({width:1280,height:800});
  await setupRecords(page,'handed-off');
  let holdAttempt=false,pendingAttempt=0,releaseAttempt=()=>{};
  const gate=new Promise<void>(resolve=>{releaseAttempt=resolve;});
  const lastParagraph='原执行长记录的最后一段：内容与来源保持原样。';
  const longRecord=Array.from({length:90},(_,i)=>`原执行核对第 ${i+1} 项：${'已确认事项保留原材料出处，后续阅读不能因切换员工丢失位置。'.repeat(4)}`).join('\n\n')+'\n\n'+lastParagraph;
  await page.route('**/v1/sessions/*/messages',async route=>{
    const sid=decodeURIComponent(new URL(route.request().url()).pathname.split('/')[3]);
    if(sid===sidA)return route.fulfill({json:{messages:[{role:'assistant',content:'小林简短的持续交流。'}]}});
    if(sid!==attemptA)return route.fallback();
    if(holdAttempt){pendingAttempt++;await gate;}
    return route.fulfill({json:{messages:[{role:'assistant',content:longRecord}]}});
  });
  try {
    await enterMember(page,'editor-a');
    await expect(recordOf(page,attemptA)).toContainText(lastParagraph);
    const reading=page.locator('.main-chat .main-scroll');
    await reading.evaluate(el=>{el.scrollTop=1800;el.dispatchEvent(new Event('scroll'));});
    const saved=await reading.evaluate(el=>el.scrollTop);
    expect(saved).toBe(1800);
    await enterMember(page,'editor-b');
    holdAttempt=true;
    await enterMember(page,'editor-a'); // the short stable conversation is already hydrated
    await expect.poll(()=>pendingAttempt).toBeGreaterThan(0);
    await expect.poll(()=>reading.evaluate(el=>el.scrollHeight-el.clientHeight)).toBeLessThan(saved);
    await expect(page.locator(`.main-chat details[data-session-id="${attemptA}"]`)).toHaveAttribute('open','');
    releaseAttempt();holdAttempt=false;
    await expect(recordOf(page,attemptA)).toContainText(lastParagraph);
    await expect.poll(()=>reading.evaluate(el=>el.scrollTop)).toBeCloseTo(saved,0);
  } finally {releaseAttempt();}
});

test('a real upward wheel while an expanded attempt first-loads keeps the employee reading intent',async({page},testInfo)=>{
  await page.setViewportSize({width:1440,height:900});
  const fixture=await setupRecords(page,'running',true);
  const slowAttempt=`${projectId}#editor-a#older-notes#123456abcdee`;
  let pendingSlow=0,completedSlow=0,releaseSlow=()=>{};
  const gate=new Promise<void>(resolve=>{releaseSlow=resolve;});
  const longRecord=Array.from({length:55},(_,index)=>
    `已经显示的工作历史第 ${index+1} 段。${'这部分内容在展开补充记录前已经读到，滚轮阅读应保持用户选中的位置。'.repeat(3)}`
  ).join('\n\n');
  const delayedTail='补充记录已经加载完成。';
  const delayedRecord=Array.from({length:12},(_,index)=>
    `迟到的补充记录第 ${index+1} 段。${'这一内容位于当前阅读点之后，不应强制跳到最下面。'.repeat(3)}`
  ).join('\n\n')+'\n\n'+delayedTail;
  await page.route('**/v1/sessions/*/messages',async route=>{
    const sid=decodeURIComponent(new URL(route.request().url()).pathname.split('/')[3]);
    if(sid===attemptA)return route.fulfill({json:{messages:[{role:'assistant',content:longRecord}]}});
    if(sid===sidA)return route.fulfill({json:{messages:[{role:'assistant',content:'这里是已加载的简短持续交流。'}]}});
    if(sid!==slowAttempt)return route.fallback();
    pendingSlow++;
    await gate;
    completedSlow++;
    await route.fulfill({json:{messages:[{role:'assistant',content:delayedRecord}]}});
  });
  const reading=page.locator('.main-chat .main-scroll');
  const measure=()=>reading.evaluate(el=>({top:el.scrollTop,gap:el.scrollHeight-el.clientHeight-el.scrollTop,
    height:el.scrollHeight,viewport:el.clientHeight}));
  try {
    await enterMember(page,'editor-a');
    await expect(recordOf(page,attemptA)).toContainText('已经显示的工作历史第 55 段。');
    await expect(page.getByTestId('employee-conversation')).toContainText('这里是已加载的简短持续交流。');
    await expect.poll(()=>measure().then(x=>x.height/x.viewport)).toBeGreaterThan(3);
    await expect.poll(()=>measure().then(x=>x.gap)).toBeLessThan(2);
    const before=await measure();
    const details=page.locator(`.main-chat details[data-session-id="${slowAttempt}"]`);
    const summary=details.locator(':scope > summary');
    await expect(details).not.toHaveAttribute('open','');
    await expect(summary).toBeInViewport({ratio:1});
    expect(pendingSlow).toBe(0); // This must be an initial read, not a later refresh.
    const entryBox=await summary.boundingBox();
    if(!entryBox)throw new Error('The pending record doorway is not visible.');
    expect(await summary.evaluate(el=>{
      const r=el.getBoundingClientRect();
      const hit=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);
      return !!hit&&(hit===el||el.contains(hit));
    })).toBe(true);
    // Explicit coordinates avoid a locator action silently repairing scroll position.
    await page.mouse.click(entryBox.x+entryBox.width/2,entryBox.y+entryBox.height/2);
    await expect(details).toHaveAttribute('open','');
    await expect.poll(()=>pendingSlow).toBeGreaterThan(0);
    expect(completedSlow).toBe(0);
    await expect(recordOf(page,slowAttempt).getByRole('status')).toBeVisible();

    const port=await reading.boundingBox();
    if(!port)throw new Error('The real central scroll port is not visible.');
    // The pointer targets the central history, outside auxiliary panels and the dock.
    const x=port.x+port.width/2,y=port.y+port.height/2;
    expect(await reading.evaluate((el,point)=>{
      const hit=document.elementFromPoint(point.x,point.y);return !!hit&&el.contains(hit);
    },{x,y})).toBe(true);
    const pendingStart=await measure();
    await page.mouse.move(x,y);
    await page.mouse.wheel(0,-620);
    await expect.poll(()=>measure().then(x=>pendingStart.top-x.top),{
      message:'A real wheel must move the already visible history while the attempt is still pending.',
    }).toBeGreaterThan(200);
    expect(completedSlow).toBe(0);
    // Wheel delivery is asynchronous. Observe stable animation frames without writing layout.
    const userPosition=await reading.evaluate(async el=>{
      let previous=el.scrollTop,stable=0;
      for(let frame=0;frame<90;frame++){
        await new Promise<void>(resolve=>requestAnimationFrame(()=>resolve()));
        const top=el.scrollTop;
        stable=Math.abs(top-previous)<1?stable+1:0;previous=top;
        if(stable>=8)return top;
      }
      throw new Error('The user wheel did not settle before releasing history.');
    });
    expect(userPosition).toBeLessThan(pendingStart.top-200);
    const pendingReading=await measure();
    expect(pendingReading.gap).toBeGreaterThan(200);
    releaseSlow();
    await expect(recordOf(page,slowAttempt)).toContainText(delayedTail);
    const after=await reading.evaluate(async el=>{
      const samples=[];
      for(let frame=0;frame<60;frame++){
        await new Promise<void>(resolve=>requestAnimationFrame(()=>resolve()));
        samples.push({top:el.scrollTop,gap:el.scrollHeight-el.clientHeight-el.scrollTop});
      }
      return samples;
    });
    await testInfo.attach('pending-reading-intent-observations',{contentType:'application/json',
      body:Buffer.from(JSON.stringify({before,pendingStart,userPosition,pendingReading,after,pendingSlow,completedSlow},null,2))});
    expect(after.every(sample=>Math.abs(sample.top-userPosition)<4),
      'The late content is below the user’s reading point; it must not pull the central view to the bottom.').toBe(true);
    expect(after.every(sample=>sample.gap>200)).toBe(true);
    expect(fixture.sends).toEqual([]);
    expect(fixture.mutations.every(url=>url.endsWith('/conversation'))).toBe(true);
  } finally {releaseSlow();}
});


test('employee bottom following and manual reading survive composer growth and transient input status',async({page})=>{
  await page.setViewportSize({width:980,height:640});
  const fixture=await setupRecords(page,'handed-off');
  await enterMember(page,'editor-a');
  const scroll=page.locator('.main-chat .main-scroll');
  const gap=()=>scroll.evaluate(el=>el.scrollHeight-el.scrollTop-el.clientHeight);
  await expect.poll(gap).toBeLessThan(2);
  const text=Array.from({length:12},(_,i)=>`未发送草稿第 ${i+1} 行：保留原材料。`).join('\n');
  await inputOf(page).fill(text);
  await expect.poll(gap,{message:'Growing the shared composer must keep an already-following reader at the latest record.'}).toBeLessThan(2);
  await page.getByTestId('permission-menu').click();
  await page.getByTestId('mode-menu').getByRole('button',{name:/仅讨论/}).click();
  const status=page.getByTestId('permission-mode-status');
  await expect(status).toBeVisible();
  expect(await status.evaluate(el=>!!el.closest('.main-scroll'))).toBe(false);
  await expect.poll(gap).toBeLessThan(2);
  await expect(inputOf(page)).toHaveValue(text);
  await expect(inputOf(page)).toBeInViewport({ratio:1});
  await expect(status).toBeInViewport({ratio:1});
  await expect(page.getByTestId('composer-dock-full').getByRole('button',{name:'发送',exact:true})).toBeDisabled();
  await page.screenshot({animations:'disabled',path:path.join(capture,'employee-short-input-permission-pending.png')});
  fixture.confirmModes();
  await expect(status).toHaveCount(0);
  await expect.poll(gap).toBeLessThan(2);
  await scroll.hover();await page.mouse.wheel(0,-650);
  await expect.poll(gap).toBeGreaterThan(200);
  const previous=await scroll.evaluate(el=>el.scrollTop);
  await page.getByTestId('permission-menu').click();
  await page.getByTestId('mode-menu').getByRole('button',{name:/每步先问我/}).click();
  await expect(status).toBeVisible();
  await expect.poll(()=>scroll.evaluate(el=>el.scrollTop)).toBeCloseTo(previous,0);
  fixture.confirmModes();await expect(status).toHaveCount(0);
  await expect.poll(()=>scroll.evaluate(el=>el.scrollTop)).toBeCloseTo(previous,0);
  await expect(inputOf(page)).toHaveValue(text);
  expect(fixture.sends).toHaveLength(0);
});


// ── **930 续（记录卡同形残余，2026-09-30）· 工作记录的卡也必须落在回应区里** ─────────────────────
// `bbf1e0b1` 修的是「回应区里**当前回应卡**」的几何；员工工作记录经 portal 挂进
// `.conversation-record-responses` 的卡当时**没有任何上限**，按内容长高，同一个
// `.conversation-response-dock{max-height:320px}` 只能滚动 ⇒ 卡头被滚出回应区，动作行
// （sticky 到底）盖住卡里「显示全部 N 行」那颗开关。实测 1360×900／右查看区打开／中列 466：
// 卡 442×343 内于 466×320 的回应区（卡底低 54px），折叠态开关 hit=false；展开后回应区滚到
// 末尾时卡头在回应区上方 936px。现在这一条记录与当前回应卡**共用同一个** `--response-dock-max`：
// 记录那一条自己就是有界视口（来源行在外、卡片取剩下的高度），卡头钉在卡顶、动作行钉在卡底，
// 预览才是滚过去的内容；回应区自己不滚，所以卡头滚不出回应区。

const RECORD_LINES = 40;
const recordCommand = (n: number) =>
  Array.from({length: n}, (_, i) => `step ${i + 1}: verify the staged artifact before publishing it`).join('\n');

const recordCard = (page: Page) => page.getByTestId('conversation-record-responses').locator('.inbox-item-card');

/** Push the record card's own scrollport to its end (the card IS the viewport since 930 续). */
async function scrollRecordCardToEnd(page: Page) {
  await page.evaluate(() => {
    const card = document.querySelector<HTMLElement>('.conversation-record-responses .inbox-item-card');
    if (card) card.scrollTop = card.scrollHeight;
  });
  await page.waitForTimeout(50);
}

/** Everything the record-card counterexample is judged on, measured in the real layout. */
async function recordCardSnapshot(page: Page) {
  return page.evaluate(() => {
    const rect = (el: Element | null | undefined) => {
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return {left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height};
    };
    const inside = (el: Element | null, area: Element | null) => {
      if (!el || !area) return false;
      const e = el.getBoundingClientRect(), a = area.getBoundingClientRect();
      return e.width > 0 && e.height > 0 && e.top >= a.top - 1 && e.bottom <= a.bottom + 1;
    };
    const scroll = (el: HTMLElement | null) =>
      el ? {top: Math.round(el.scrollTop), height: el.scrollHeight, client: el.clientHeight} : null;
    const hitTest = (el: Element | null) => {
      if (!el) return false;
      const r = el.getBoundingClientRect();
      const hit = document.elementFromPoint(r.left + Math.min(r.width / 2, 12), r.top + r.height / 2);
      return !!hit && (hit === el || el.contains(hit) || hit.contains(el));
    };
    const dock = document.querySelector<HTMLElement>('.conversation-response-dock');
    const entry = document.querySelector('.conversation-record-responses .conversation-record-response');
    const card = document.querySelector<HTMLElement>('.conversation-record-responses .inbox-item-card');
    const head = card?.firstElementChild ?? null;
    const preview = card?.querySelector<HTMLElement>('.approval-prev') ?? null;
    return {
      dock: rect(dock), dockScroll: scroll(dock), entry: rect(entry),
      card: rect(card), cardScroll: scroll(card), cardInsideDock: inside(card, dock),
      head: rect(head), headInsideDock: inside(head, dock),
      preview: rect(preview), previewMaxHeight: preview ? getComputedStyle(preview).maxHeight : '',
      previewText: preview?.textContent?.length ?? 0,
      buttons: card ? [...card.querySelectorAll<HTMLElement>('button')].map(b => ({label: b.textContent?.trim() || '',
        rect: rect(b), hit: hitTest(b), inViewport: (() => { const r = b.getBoundingClientRect();
          return r.top >= 0 && r.bottom <= innerHeight && r.left >= 0 && r.right <= innerWidth; })()})) : [],
      viewport: {width: innerWidth, height: innerHeight},
    };
  });
}

/** Drag the viewer's edge until the middle column is the owner's narrow one (≈466px). */
async function narrowMiddleColumn(page: Page, target = 466) {
  const grip = (await page.getByTestId('rail-resize-handle').boundingBox())!;
  const width = await page.getByTestId('conversation-response-dock').evaluate(el => el.getBoundingClientRect().width);
  const delta = Math.max(0, Math.round(width - target));
  const x = grip.x + grip.width / 2, y = grip.y + Math.min(150, grip.height / 2);
  await page.mouse.move(x, y); await page.mouse.down();
  await page.mouse.move(x - delta, y, {steps: 10}); await page.mouse.up();
  await expect.poll(async () => Math.round(await page.getByTestId('conversation-response-dock')
    .evaluate(el => el.getBoundingClientRect().width)), {message: 'middle column stays the narrow one'}
  ).toBeLessThanOrEqual(target + 24);
}

/** Enter the employee, open the right viewer and dock the live attempt's pending approval. */
async function dockRecordApproval(page: Page, command: string) {
  await setupRecords(page, 'running');
  await page.route(/\/v1\/inbox(?:\?|$)/, route => {
    const sid = new URL(route.request().url()).searchParams.get('session_id');
    return route.fulfill({json: {items: sid === attemptA ? [{
      id: 'record-approval', session_id: attemptA, kind: 'approval', title: '核对原材料后写入说明',
      body: '只更新本次执行的说明文件', state: 'pending', resolution: null, inbox: 'default',
      created_at: '', resolved_at: null, data: {tool: 'run_shell', arguments: {command}, reason: ''},
    }] : []}});
  });
  await enterMember(page, 'editor-a');
  // The right viewer open is what narrows the middle column to the owner's window.
  await openRailView(page, 'artifacts');
  await narrowMiddleColumn(page);
  await expect(recordCard(page)).toHaveCount(1);
}

test('930: a work record pending card stays inside the response area at the narrow middle column', async ({page}) => {
  await page.setViewportSize({width: 1360, height: 900});
  await dockRecordApproval(page, recordCommand(RECORD_LINES));

  const collapsed = await recordCardSnapshot(page);
  console.log('[record-card-930] collapsed', JSON.stringify(collapsed));
  await page.screenshot({path: path.join(capture, 'record-card-collapsed-466.png')});
  expect(Math.round(collapsed.dock!.width), 'middle column is the narrow one the owner used').toBeGreaterThan(360);
  expect(Math.round(collapsed.dock!.width), 'middle column is the narrow one the owner used').toBeLessThanOrEqual(496);
  // ① 整张卡落在回应区里（修前：卡 343 内于 320，卡底低 54px）。
  expect(collapsed.cardInsideDock, 'collapsed: the record card must sit inside the response area').toBe(true);
  expect(collapsed.headInsideDock, 'collapsed: the card head must stay inside the response area').toBe(true);
  expect(collapsed.dockScroll!.height, 'the response area must not scroll its own card').toBe(collapsed.dockScroll!.client);
  // ② 折叠开关点得中：卡自己滚到末尾后，那颗开关的命中点就是它自己（修前卡比回应区高，
  //    开关被「飘」到回应区底部的动作行盖住，命中落到动作行上）。
  const expand = page.getByRole('button', {name: `显示全部 ${RECORD_LINES} 行`});
  await expect(expand).toBeInViewport();
  await scrollRecordCardToEnd(page);
  const toggle = (await recordCardSnapshot(page)).buttons.find(b => b.label === `显示全部 ${RECORD_LINES} 行`);
  expect(toggle?.hit, 'the collapsed toggle must be hit-testable, not covered by the action row').toBe(true);
  await expand.click();
  await expect(recordCard(page).getByRole('button', {name: '收起'})).toBeVisible();

  const expanded = await recordCardSnapshot(page);
  console.log('[record-card-930] expanded', JSON.stringify(expanded));
  await page.screenshot({path: path.join(capture, 'record-card-expanded-466.png')});
  expect(expanded.previewText, 'expanding must reveal the hidden lines, not hide content').toBeGreaterThan(collapsed.previewText);
  expect(expanded.previewMaxHeight, 'the preview must not carry its own viewport cap').toBe('none');
  expect(expanded.cardInsideDock, 'expanded: the card must still sit inside the response area').toBe(true);
  expect(expanded.headInsideDock, 'expanded: the card head must stay inside the response area').toBe(true);
  expect(expanded.cardScroll!.height, 'a long record must still scroll inside its own card').toBeGreaterThan(expanded.cardScroll!.client);

  // ③ 滚到卡底：长内容看得完，卡头与动作行都还在回应区里、都够得着。
  await page.evaluate(() => {
    const card = document.querySelector<HTMLElement>('.conversation-record-responses .inbox-item-card');
    const dock = document.querySelector<HTMLElement>('.conversation-response-dock');
    for (const el of [dock, card]) if (el) el.scrollTop = el.scrollHeight;
  });
  await page.waitForTimeout(50);
  const scrolled = await recordCardSnapshot(page);
  console.log('[record-card-930] expanded+scrolled', JSON.stringify(scrolled));
  expect(scrolled.cardInsideDock, 'scrolled: the record card must stay inside the response area').toBe(true);
  expect(scrolled.preview!.bottom, 'the end of the expanded preview must be reachable').toBeLessThanOrEqual(scrolled.dock!.bottom + 1);
  expect(scrolled.headInsideDock, 'scrolling to the end must not carry the head out of the area').toBe(true);
  for (const button of scrolled.buttons) {
    expect(button.inViewport, `${button.label} must stay in the viewport`).toBe(true);
    expect(button.hit, `${button.label} must stay reachable`).toBe(true);
  }

  // ④ 折叠语义不变：收起后回到折叠态的那张卡。
  await recordCard(page).getByRole('button', {name: '收起'}).click();
  await expect(expand).toBeVisible();
  expect((await recordCardSnapshot(page)).previewText).toBe(collapsed.previewText);
});

test('930: the record card stays usable in a short window', async ({page}) => {
  await page.setViewportSize({width: 1360, height: 620});
  await dockRecordApproval(page, recordCommand(RECORD_LINES));
  const snapshot = await recordCardSnapshot(page);
  console.log('[record-card-930] short-window', JSON.stringify(snapshot));
  await page.screenshot({path: path.join(capture, 'record-card-short-window-620.png')});
  expect(snapshot.cardInsideDock, 'short window: the record card must sit inside the response area').toBe(true);
  expect(snapshot.headInsideDock, 'short window: the card head must stay inside the response area').toBe(true);
  expect(snapshot.dockScroll!.height, 'short window: the response area must not scroll its own card').toBe(snapshot.dockScroll!.client);
  // The decision itself is always on screen: the action row is pinned to the card's bottom.
  for (const button of snapshot.buttons.filter(b => /^(允许一次|拒绝)$/.test(b.label))) {
    expect(button.inViewport, `short window: ${button.label} must stay in the viewport`).toBe(true);
    expect(button.hit, `short window: ${button.label} must stay reachable`).toBe(true);
  }
  // Nothing is hidden: the rest of the card (the preview's own toggle) is one scroll away.
  expect(snapshot.cardScroll!.height, 'short window: the card must scroll its own content').toBeGreaterThan(snapshot.cardScroll!.client);
  await page.evaluate(() => {
    const card = document.querySelector<HTMLElement>('.conversation-record-responses .inbox-item-card');
    if (card) card.scrollTop = card.scrollHeight;
  });
  await page.waitForTimeout(50);
  const scrolled = await recordCardSnapshot(page);
  console.log('[record-card-930] short-window+scrolled', JSON.stringify(scrolled));
  const expand = scrolled.buttons.find(b => b.label === `显示全部 ${RECORD_LINES} 行`);
  expect(expand, 'the collapsed toggle must still be in the card').toBeTruthy();
  expect(scrolled.cardInsideDock, 'short window: scrolling must not carry the card out of the area').toBe(true);
  expect(scrolled.headInsideDock, 'short window: scrolling must not carry the head out of the area').toBe(true);
  // New work-scope controls share this scrollable content. Its last position no
  // longer proves that every earlier control is reachable: move to that content
  // and verify the real hit, expansion and collapse while the decisions stay pinned.
  const card = page.locator('.conversation-record-responses .inbox-item-card');
  const toggle = card.getByRole('button', {name: `显示全部 ${RECORD_LINES} 行`, exact: true});
  const centerControl = async (control: ReturnType<typeof card.getByRole>) => {
    await control.evaluate(node => {
      const scroller = node.closest<HTMLElement>('.inbox-item-card')!;
      scroller.scrollTop += node.getBoundingClientRect().top - scroller.getBoundingClientRect().top
        - scroller.clientHeight / 2 + node.getBoundingClientRect().height / 2;
    });
  };
  await centerControl(toggle);
  // Negative control: the same sticky header really covering the control must
  // make the geometric hit check fail, even though the button is on screen.
  await card.evaluate(node => {
    const head = node.firstElementChild as HTMLElement;
    head.dataset.hitNegativeStyle = head.getAttribute('style') || '';
    head.style.minHeight = `${node.clientHeight}px`;
    node.scrollTop = node.scrollHeight;
  });
  const blocked = (await recordCardSnapshot(page)).buttons.find(b => b.label === `显示全部 ${RECORD_LINES} 行`)!;
  expect(blocked.inViewport, 'negative control must remain on screen').toBe(true);
  expect(blocked.hit, 'negative control: a sticky header covering the toggle must fail hit testing').toBe(false);
  await card.evaluate(node => {
    const head = node.firstElementChild as HTMLElement;
    head.setAttribute('style', head.dataset.hitNegativeStyle || '');
    delete head.dataset.hitNegativeStyle;
  });
  await centerControl(toggle);
  const reachable = await recordCardSnapshot(page);
  expect(reachable.buttons.find(b => b.label === `显示全部 ${RECORD_LINES} 行`)!.hit, 'the preview toggle must be reachable at its reading position').toBe(true);
  await toggle.click();
  const collapse = card.getByRole('button', {name: '收起', exact: true});
  await centerControl(collapse);
  const expanded = await recordCardSnapshot(page);
  expect(expanded.buttons.find(b => b.label === '收起')!.hit, 'the expanded preview must remain collapsible').toBe(true);
  for (const button of expanded.buttons.filter(b => /^(允许一次|拒绝)$/.test(b.label))) expect(button.hit, `${button.label} must remain reachable`).toBe(true);
  expect(expanded.cardInsideDock).toBe(true); expect(expanded.headInsideDock).toBe(true);
  await collapse.click();
  await expect(toggle).toBeAttached();
});


// Real App reconnect must invalidate its cached running projection. The host fixture
// retires only the closed task attempt's approval; the member conversation stays recoverable.
test('transport reconnect re-reads the interrupted attempt and retires only its stale actionable card',async({page})=>{
  await page.setViewportSize({width:1440,height:900});
  let connections=0,closeEvents=async()=>{},closed=false;
  await page.routeWebSocket(/\/ws\/events$/,ws=>{connections++;closeEvents=()=>ws.close({code:1012,reason:'synthetic server restart'});});
  const fixture=await setupRecords(page,'running');
  const approval={id:'closed-attempt-request',session_id:attemptA,kind:'approval',state:'pending',title:'旧执行尝试中的写入',body:'旧任务写入',data:{tool:'write_file',arguments:{path:'说明.md',content:'合成材料'}},inbox:'default',created_at:'',resolved_at:null,resolution:null};
  const memberFile='持续交流说明.md';
  const memberApproval={...approval,id:'member-recovery-request',session_id:sidA,title:'持续交流里仍需确认的事项',
    data:{tool:'write_file',arguments:{path:memberFile,content:'待确认的持续交流材料'}}};
  const resolutions:string[]=[];
  await page.route(/\/v1\/inbox(?:\?|$)/,route=>{
    const sid=new URL(route.request().url()).searchParams.get('session_id');
    return route.fulfill({json:{items:sid===sidA?[memberApproval]:sid===attemptA&&!closed?[approval]:[]}});
  });
  await page.route('**/v1/inbox/*/resolve',route=>{resolutions.push(route.request().url());return route.fulfill({status:409,json:{ok:false,error:'此用例不应作出审批'}});});
  await enterMember(page,'editor-a');await inputOf(page).fill(draftA);
  const attemptResponses=page.locator(`[data-testid="project-work-responses"][data-session-id="${attemptA}"]`);
  const attemptAllow=attemptResponses.getByRole('button',{name:'允许一次',exact:true});
  const memberResponses=page.locator(`.conversation-current-responses[data-session-id="${sidA}"]`);
  const memberAllow=memberResponses.getByRole('button',{name:'允许一次',exact:true});
  // Tool approvals render the actual write target and one-time action; both
  // exact session-bound cards must exist before the simulated interruption.
  await expect(attemptResponses.getByText(approval.data.arguments.path,{exact:true})).toBeVisible();
  await expect(attemptAllow).toBeVisible();
  await expect(memberResponses.getByText(memberFile,{exact:true})).toBeVisible();
  await expect(memberAllow).toBeVisible();
  // Open the existing coordinator project door, then return to the original author.
  await page.getByTestId('project-owner-line').filter({hasText:'资料负责人'}).click();
  if(!await page.getByTestId('employee-panel').isVisible())await page.getByTestId('hud-toggle').click();
  await page.getByTestId('employee-panel').getByTestId('rail-door-project').click();await enterMember(page,'editor-a');
  const detail=page.getByTestId('project-detail');
  await detail.getByRole('navigation',{name:'项目主页',exact:true}).getByRole('button',{name:'计划进展',exact:true}).click();
  await detail.locator('.project-task-entry').filter({hasText:taskTitle}).click();
  await expect(detail.locator('.project-task-heading')).toContainText('进行中');
  const before=connections;closed=true;fixture.interrupt();await closeEvents();
  // Production waits 5000 ms before reconnecting. Leave room for the actual
  // socket open event; the following UI freshness assertions keep their limits.
  await expect.poll(()=>connections,{timeout:10000}).toBeGreaterThan(before);
  // No explicit project-detail refresh, work-record refresh, new user message or run click.
  await expect(detail.locator('.project-task-heading')).toContainText('已中断');
  await expect(detail.getByRole('button',{name:'已检查并重试',exact:true})).toBeVisible();
  await expect(attemptAllow).toHaveCount(0);
  await expect(attemptResponses).toHaveCount(0);
  await expect(memberResponses.getByText(memberFile,{exact:true})).toBeVisible();
  await expect(memberAllow).toBeVisible();
  await expect(inputOf(page)).toHaveValue(draftA);
  expect(fixture.sends).toEqual([]);expect(fixture.sockets).not.toContain(attemptA);
  expect(fixture.mutations.filter(url=>/\/(run|retry|followups)$/.test(url))).toEqual([]);expect(resolutions).toEqual([]);
  await assertSubpageChrome(page,'reconnected-interrupted-task','required');
  await page.screenshot({path:path.join(capture,'reconnected-interrupted-approval.png')});
});
