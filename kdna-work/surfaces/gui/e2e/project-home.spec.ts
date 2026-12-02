import {test,expect} from './fixtures';
import {assertSubpageChrome} from './subpage-contract';
import path from 'node:path';

const capture=process.env.KDNA_SUBPAGE_CAPTURE||'test-results/project-home';
const first='pa123456789ab',second='pb123456789ab';
const firstTitle='秋季社区筹备：场地、材料与志愿者安排';
const secondTitle='冬季阅读计划';
const attempt=`${first}#editor#brief#012345abcdef`;
const file='筹备说明-秋季社区讲习日.md';

function fixture(id:string,title:string,empty=false){
  const members=[
    {id:'lead',name:`${id===first?'秋季':'冬季'}负责人`,role:'coordinator',kind:'coordinator',status:'active',tenure:'project',artifacts:0,conversation_session_id:`${id}#lead#conversation`,conversation_writable:true},
    {id:'editor',name:`${id===first?'筹备':'阅读'}编辑`,role:'editor',role_title:'内容编辑',kind:'cowork',status:'active',tenure:'project',artifacts:empty?0:1,conversation_session_id:`${id}#editor#conversation`,conversation_writable:true},
  ];
  const tasks=empty?[]:[{id:'brief',title:'阅读三份材料，整理有出处的筹备说明，保留源文件并按照反馈持续修改',status:'reported',assignee:'editor',criteria:['可追到每条费用的原材料'],instructions:'不添加未经确认的活动事实。',runs:[{session_id:attempt,status:'reported',artifact:file}],report:{summary:'初稿待用户确认',artifacts:['a1'],evidence:{session_id:attempt}}},
    ...Array.from({length:12},(_,i)=>({id:`pending-${i}`,title:`后续安排 ${i+1}：核对场地、材料与志愿者的实际情况`,status:'queued',assignee:'editor',criteria:[],instructions:'先核实事实',runs:[]}))];
  const artifacts=empty?[]:[{id:'a1',path:file,task_id:'brief',produced_by:'editor',kind:'text/markdown',sha256:'a'.repeat(64)}];
  const overview={id,title,goal:empty?'制定冬季阅读安排':'把会议材料整理成可编辑筹备说明，核对已确认事项、费用和待定问题。保留材料出处。',workspace:`/synthetic/${id}`,status:'active',scope:'project',coordinator_agent_id:'lead',coordinator_may_add_members:false,members,archived_members:[],tasks:empty?{}:{reported:1,queued:12},task_items:tasks,queued_tasks:tasks.slice(1),interrupted_tasks:[],artifacts:artifacts.length,needs_you:empty?[]:[{kind:'task',id:'brief',text:'请确认活动日期和场地费用，再由筹备编辑修改。'}]};
  return {overview,detail:{ok:true,assistant_managed:false,project:{...overview,tasks,artifacts},members,archived_members:[],tasks:overview.tasks,artifacts:artifacts.length,needs_you:overview.needs_you}};
}

test('project home remains an independent viewer while conversations, widths and reading locations change',async({page})=>{
  test.setTimeout(120000);
  await page.setViewportSize({width:1440,height:900});
  await page.addInitScript(()=>{localStorage.setItem('openwork-language','zh');localStorage.setItem('openwork-theme','dark');});
  const a=fixture(first,firstTitle),b=fixture(second,secondTitle,true);
  const mutations:string[]=[],reads:string[]=[];
  page.on('request',request=>{if(request.method()==='POST'&&request.url().includes('/v1/projects/'))mutations.push(new URL(request.url()).pathname);});
  await page.route('**/v1/projects?**',r=>r.fulfill({json:{ok:true,projects:[a.overview,b.overview],residents:[],team:[]}}));
  for(const value of [a,b])await page.route(`**/v1/projects/${value.overview.id}`,r=>r.fulfill({json:value.detail}));
  await page.route('**/v1/projects/*/members/*/conversation',r=>{
    const parts=new URL(r.request().url()).pathname.split('/'),id=parts[3],member=parts[5];
    return r.fulfill({json:{ok:true,project_id:id,member_id:member,session_id:`${id}#${member}#conversation`,workspace:`/synthetic/${id}`,agent:'cowork',created:false}});
  });
  await page.route('**/v1/sessions/*/messages',r=>{
    const sid=decodeURIComponent(new URL(r.request().url()).pathname.split('/')[3]);
    return r.fulfill({json:{messages:sid===attempt?[{role:'assistant',content:'此次执行已核对材料，等待日期确认。'}]:[{role:'assistant',content:'这里保留与这位员工的持续交流。'}]}});
  });
  await page.route('**/v1/sessions/*/artifacts/read?**',r=>{
    reads.push(decodeURIComponent(new URL(r.request().url()).pathname.split('/')[3]));
    return r.fulfill({json:{ok:true,path:file,kind:'markdown',content:'# 秋季社区讲习日\n\n来源仍是秋季项目的这次执行。\n\n| 项目 | 内容 |\n|---|---|\n| 日期 | 等待确认 |',size:160}});
  });
  await page.goto('/');
  const aGroup=page.locator('.project-nav-group').filter({has:page.getByRole('button',{name:firstTitle,exact:true})});
  const bGroup=page.locator('.project-nav-group').filter({has:page.getByRole('button',{name:secondTitle,exact:true})});
  await aGroup.getByTestId('project-owner-line').click();
  const draft=page.getByTestId('composer-dock-full').locator('textarea');
  await expect(draft).toBeEditable();
  await draft.fill('先保留这段尚未发送的筹备反馈。');
  await page.getByTestId('project-home-open').click();
  await expect(page.getByTestId('rail-tab-project')).toContainText(firstTitle);
  await expect(page.getByTestId('employee-panel')).toBeHidden();
  await assertSubpageChrome(page,'project-home-wide','required');
  await page.screenshot({animations:'disabled',path:path.join(capture,'project-home-overview-dark.png')});
  const nav=page.getByRole('navigation',{name:'项目主页',exact:true});
  await nav.getByRole('button',{name:'计划进展',exact:true}).click();
  await page.getByTestId('project-home-plan').locator('.project-task-entry').last().scrollIntoViewIfNeeded();
  const scroll=await page.locator('.project-home-root .page-scroll').evaluate(el=>el.scrollTop);
  expect(scroll).toBeGreaterThan(100);
  await page.getByTestId('rail-close-panel').click();
  await expect(draft).toHaveValue('先保留这段尚未发送的筹备反馈。');
  await page.getByTestId('project-home-open').click();
  await expect(page.getByTestId('project-home-plan')).toBeVisible();
  await expect.poll(()=>page.locator('.project-home-root .page-scroll').evaluate(el=>el.scrollTop)).toBeGreaterThan(scroll-3);
  await nav.getByRole('button',{name:'团队分工',exact:true}).click();
  await page.getByTestId('project-home-team').getByRole('button',{name:'筹备编辑 内容编辑',exact:true}).click();
  await expect(page.getByTestId('employee-surface')).toHaveAttribute('data-member-id','editor');
  await expect(page.getByTestId('project-home-team')).toBeVisible();
  await expect(page.getByTestId('rail-tab-project')).toContainText(firstTitle);
  await nav.getByRole('button',{name:'成果资料',exact:true}).click();
  await page.getByTestId('project-home-artifacts').locator('.project-delivery').click();
  await expect(page.getByRole('heading',{name:'秋季社区讲习日',exact:true})).toBeVisible();
  await assertSubpageChrome(page,'project-home-file','required');
  await bGroup.getByTestId('project-owner-line').click();
  await expect(page.locator('.main-chat h1')).toHaveText('冬季负责人');
  await expect(page.getByTestId('rail-tab-project')).toContainText(firstTitle);
  await expect(page.getByText('来源仍是秋季项目的这次执行。',{exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'向当前员工提出修改',exact:true})).toBeDisabled();
  await expect(page.getByRole('button',{name:'向当前员工提出修改',exact:true})).toHaveCSS('text-decoration-line','none');
  const handle=page.getByTestId('rail-resize-handle');
  await handle.press('End');
  await expect(page.getByTestId('employee-panel')).toBeHidden();
  await page.screenshot({animations:'disabled',path:path.join(capture,'project-home-independent-file-dark.png')});
  await page.setViewportSize({width:900,height:600});
  await expect(page.locator('.right-rail')).not.toHaveAttribute('aria-modal','true');
  await expect(page.locator('.sidebar')).toBeVisible();
  await expect(handle).toBeVisible();
  await expect.poll(async()=>Number(await handle.getAttribute('aria-valuemax'))-Number(await handle.getAttribute('aria-valuemin'))).toBeGreaterThanOrEqual(24);
  await expect(draft).toBeEditable();
  await expect.poll(()=>page.evaluate(()=>{
    const input=document.querySelector('.main-chat textarea') as HTMLTextAreaElement;
    const r=input.getBoundingClientRect(),rail=document.querySelector('.right-rail')!.getBoundingClientRect();
    return !input.closest('[inert]')&&r.right<=rail.left+1&&r.bottom<=innerHeight
      &&document.elementFromPoint(r.left+r.width/2,r.top+r.height/2)===input;
  })).toBe(true);
  await assertSubpageChrome(page,'project-home-file-narrow','required');
  await page.screenshot({animations:'disabled',path:path.join(capture,'project-home-file-narrow-dark.png')});
  await page.getByTestId('rail-close-panel').click();
  await page.setViewportSize({width:1440,height:820});
  if(await page.locator('.app.nav-collapsed').count())await page.keyboard.press('Meta+b');
  await aGroup.getByTestId('project-owner-line').click();
  await expect(draft).toHaveValue('先保留这段尚未发送的筹备反馈。');
  await page.getByTestId('project-home-open').click();
  await expect(page.getByRole('heading',{name:'秋季社区讲习日',exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'返回执行报告',exact:true})).toHaveCount(0);
  await page.getByRole('button',{name:'返回项目',exact:true}).click();
  await expect(page.getByTestId('project-home-artifacts')).toBeVisible();
  await page.getByTestId('rail-close-panel').click();
  await page.getByTestId('project-home-open').click();
  await expect(page.getByTestId('project-home-artifacts')).toBeVisible();
  expect(reads.length).toBeGreaterThan(0);expect(reads.every(sid=>sid===attempt)).toBe(true);
  expect(mutations.every(url=>url.endsWith('/conversation'))).toBe(true);
  await page.evaluate(()=>document.documentElement.setAttribute('data-theme','light'));
  await nav.getByRole('button',{name:'设置',exact:true}).click();
  await expect(page.getByTestId('project-home-settings')).toContainText('已启用');
  await assertSubpageChrome(page,'project-home-settings-light','required');
  await page.screenshot({animations:'disabled',path:path.join(capture,'project-home-settings-light.png')});
});

test('project home distinguishes a failed load from an empty project and recovers in a short window',async({page})=>{
  await page.setViewportSize({width:1000,height:560});
  await page.addInitScript(()=>{localStorage.setItem('openwork-language','zh');localStorage.setItem('openwork-theme','light');});
  const value=fixture(second,secondTitle,true);let fail=false;
  await page.route('**/v1/projects?**',r=>r.fulfill({json:{ok:true,projects:[value.overview],residents:[],team:[]}}));
  await page.route(`**/v1/projects/${second}`,r=>fail?r.fulfill({status:503,json:{error:'synthetic_unavailable'}}):r.fulfill({json:value.detail}));
  await page.route('**/v1/projects/*/members/*/conversation',r=>r.fulfill({json:{ok:true,project_id:second,member_id:'lead',session_id:`${second}#lead#conversation`,workspace:`/synthetic/${second}`,agent:'cowork',created:false}}));
  await page.goto('/');
  await page.getByTestId('project-owner-line').click();
  await expect(page.getByTestId('composer-dock-full').locator('textarea')).toBeEditable();
  fail=true;
  await page.getByTestId('project-home-open').click();
  await expect(page.getByRole('alert')).toContainText('项目暂时无法读取');
  await expect(page.getByTestId('project-home-overview')).toHaveCount(0);
  fail=false;
  await page.getByTestId('project-detail-refresh').click();
  await expect(page.getByTestId('project-home-overview')).toBeVisible();
  await assertSubpageChrome(page,'project-home-empty-short','required');
  await page.getByRole('navigation',{name:'项目主页',exact:true}).getByRole('button',{name:'成果资料',exact:true}).click();
  await expect(page.getByTestId('project-home-artifacts')).toContainText('尚未登记交付文件');
  await page.screenshot({animations:'disabled',path:path.join(capture,'project-home-empty-short-light.png')});
});

// 930 第 05 线：连续作业授权是在项目会话里给出的 ⇒ 它的状态与撤回必须**在项目现场同一处可发现**，
// 不是只在助手设置里。这条聚焦用例从项目主页「设置」进入，核状态与撤回真的打到同一条后端合同。
test('the project home settings carry the continuous-work authorization and its revoke',async({page})=>{
  await page.setViewportSize({width:1440,height:900});
  await page.addInitScript(()=>{localStorage.setItem('openwork-language','zh');localStorage.setItem('openwork-theme','light');});
  const managed=fixture(first,firstTitle);managed.detail.assistant_managed=true;
  let policy:'project-local-trusted'|'ask'='project-local-trusted';
  const revokes:string[]=[];
  await page.route('**/v1/projects?**',r=>r.fulfill({json:{ok:true,projects:[managed.overview],residents:[],team:[]}}));
  await page.route(`**/v1/projects/${first}`,r=>r.fulfill({json:managed.detail}));
  await page.route('**/v1/projects/*/members/*/conversation',r=>r.fulfill({json:{ok:true,project_id:first,member_id:'lead',session_id:`${first}#lead#conversation`,workspace:`/synthetic/${first}`,agent:'cowork',created:false}}));
  await page.route('**/v1/super-assistant/project-authorities',r=>r.fulfill({json:{ok:true,projects:[{project_id:first,title:firstTitle,workspace:`/synthetic/${first}`,execution_policy:policy,running:false,phase:null,can_revoke:policy==='project-local-trusted',scope:{writable_roots:[`/synthetic/${first}`],read_only_roots:[],network:'none',backend:'synthetic'}}]}}));
  await page.route(`**/v1/super-assistant/project-authorities/${first}/revoke`,r=>{revokes.push(r.request().method());policy='ask';return r.fulfill({json:{ok:true,project_id:first,execution_policy:'ask'}});});
  await page.goto('/');
  await page.getByTestId('project-owner-line').click();
  await page.getByTestId('project-home-open').click();
  await page.getByRole('navigation',{name:'项目主页',exact:true}).getByRole('button',{name:'设置',exact:true}).click();
  const control=page.getByTestId('project-authority');
  await expect(control).toContainText('连续作业授权');
  await expect(control).toContainText('已授权');
  await page.screenshot({animations:'disabled',path:path.join(capture,'project-home-authority-trusted-light.png')});
  await control.getByRole('button',{name:'撤回连续作业授权'}).click();
  await expect(control).toContainText('撤回会停止当前项目的执行');
  await control.getByRole('button',{name:'停止并撤回'}).click();
  await expect(control).toContainText('授权已撤回');
  await expect(control).toContainText('这个项目目前每条操作都会先问你。');
  expect(revokes).toEqual(['POST']);
  await page.screenshot({animations:'disabled',path:path.join(capture,'project-home-authority-light.png')});
});
