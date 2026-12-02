import {test,expect} from './fixtures';
import {assertSubpageChrome} from './subpage-contract';
import path from 'node:path';
const out='test-results/project-detail';

test('coordinator judgment card opens the same planned task and executes the version the user selects',async({page},testInfo)=>{
 await page.setViewportSize({width:1200,height:820});
 await page.addInitScript(()=>{localStorage.setItem('openwork-language','zh');localStorage.setItem('openwork-theme','dark');});
 const pid='p123456789abc',lead='j-coordinator',author='j-author',taskId='t-brief',workspace='/synthetic/bookclub';
 const sid=`${pid}#${lead}#conversation`,assetId='asset:community-magazine-returns';
 const prompt={prompt_id:'project-judgment-choice',prompt_kind:'approval',session_id:sid};
 const task={id:taskId,project_id:pid,title:'起草活动交接简报',status:'queued',assignee:author,role_id:'writer',
  criteria:['保留已确认时间'],runs:[] as {session_id:string;status:string}[],startable:true};
 const member=(id:string,name:string,role:string,kind:string)=>({id,name,role,role_title:role,kind,tenure:'project',
  status:'active',archived:false,resident_ref:'',conversation_session_id:`${pid}#${id}#conversation`,conversation_writable:true,
  progress:{done:0,total:1},artifacts:0});
 const members=[member(lead,'项目负责人','coordinator','coordinator'),member(author,'李岚','writer','specialist')];
 const project={id:pid,title:'活动交接',goal:'准备活动交接简报',workspace,status:'active',scope:'project',
  assistant_managed:false,coordinator_agent_id:lead,members,archived_members:[],tasks:{queued:1},
  task_items:[task],queued_tasks:[task],interrupted_tasks:[],artifacts:0,needs_you:[]};
 const full={ok:true,assistant_managed:false,project:{...project,tasks:[task],artifacts:[]},members,tasks:{queued:1},artifacts:0,needs_you:[]};
 const asset={asset_id:assetId,title:'活动材料归还约定',state:'enabled',language:'zh',domain:'',summary:'',keywords:[],source:'import'};
 const responses:unknown[]=[],runs:unknown[]=[],catalog:unknown[]=[];
 await page.route('**/v1/projects?**',route=>route.fulfill({json:{ok:true,projects:[project],residents:[],team:[]}}));
 await page.route(`**/v1/projects/${pid}`,route=>route.fulfill({json:full}));
 await page.route(`**/v1/projects/${pid}/members/${lead}/conversation`,route=>route.fulfill({json:{ok:true,
  session_id:sid,project_id:pid,member_id:lead,workspace,agent:'cowork',created:false}}));
 await page.route('**/v1/tasks',route=>route.fulfill({json:{tasks:[],counts:{},pending:[],running:[],max_judgment_ids:2}}));
 await page.route('**/v1/library/assets?**',route=>route.fulfill({json:{ok:true,assets:[{...asset,version:'1.0.0'},{...asset,version:'1.1.0'}]}}));
 await page.route('**/v1/library/native-read',route=>{
  catalog.push(route.request().postDataJSON());return route.fulfill({json:{ok:true,catalog:[{judgment_id:'judgment:return-time',focus:'何时归还材料？'}]}});
 });
 await page.route(`**/v1/projects/${pid}/tasks/${taskId}/run`,route=>{
  runs.push(route.request().postDataJSON());task.status='reported';task.runs=[{session_id:`${pid}#${author}#${taskId}#abcdef123456`,status:'reported'}];
  return route.fulfill({json:{ok:true,run_once:true,status:'reported'}});
 });
 await page.routeWebSocket(new RegExp(`/ws/session/${encodeURIComponent(sid)}`,'i'),ws=>{
  const send=(type:string,data:object={})=>ws.send(JSON.stringify({type,data}));
  send('ready',{session_id:sid,mode:'interactive',snapshot:{messages:[],running:false}});
  ws.onMessage(raw=>{
   const message=JSON.parse(String(raw));
   if(message.type==='user_message'){
    send('user_message_accepted',{session_id:sid,client_message_id:message.client_message_id});
    send('turn_start',{input:message.text,client_message_id:message.client_message_id});
    send('permission_required',{...prompt,name:'start_planned_project_task',category:'project',
     reason:'project_planned_task_judgment_selection_required',arguments:{task_id:taskId,expected_assignee:author,expected_attempt:''}});
   }else if(message.type==='approval'){
    responses.push(message);send('prompt_response_accepted',{...prompt,resolution:message.decision});send('turn_done');
   }
  });
 });

 await page.goto('/');await page.getByTestId('project-owner-line').click();
 const composer=page.getByTestId('composer-wrap').getByRole('textbox');
 await composer.fill('由李岚用版本 1.0.0 和判断 judgment:return-time 起草。');await composer.press('Enter');
 const select=page.getByRole('button',{name:'前往任务选择判断',exact:true});await expect(select).toBeVisible();
 await expect(page.getByRole('button',{name:'允许一次',exact:true})).toHaveCount(0);
 await page.screenshot({animations:'disabled',path:testInfo.outputPath('coordinator-judgment-card.png')});
 await select.click();
 await expect.poll(()=>responses).toEqual([{type:'approval',decision:'deny',prompt_id:prompt.prompt_id}]);
 const detail=page.getByTestId('project-detail'),picker=detail.getByTestId('project-task-judgment-panel');
 await expect(detail.getByRole('heading',{name:task.title,exact:true})).toBeVisible();
 await expect(detail.getByRole('button',{name:'执行',exact:true})).toHaveCount(0);
 await expect(picker.getByText('这次选择只用于 李岚 执行这一项任务。')).toBeVisible();
 await assertSubpageChrome(page,'planned-task-judgment','required');
 await picker.getByRole('radio',{name:'使用判断',exact:true}).click();
 await expect(picker.getByTestId(`project-judgment-asset-${assetId}@1.1.0`)).toBeVisible();
 await picker.getByTestId(`project-judgment-asset-${assetId}@1.0.0`).click();
 await picker.getByRole('checkbox',{name:/何时归还材料/}).check();
 expect(runs).toEqual([]);expect(catalog).toEqual([{asset_id:assetId,version:'1.0.0',mode:'catalog',budget:1000000}]);
 await page.screenshot({animations:'disabled',path:testInfo.outputPath('coordinator-task-exact-selection.png')});
 await picker.getByRole('button',{name:'执行此任务',exact:true}).click();
 await expect.poll(()=>runs.length).toBe(1);
 expect(runs[0]).toEqual({workspace,selection:{asset_id:assetId,asset_version:'1.0.0',judgment_ids:['judgment:return-time']},
  expected_assignee:author,expected_attempt:''});
});

test('project reports and retained files open in the exact attempt without a worker chat',async({page})=>{
 await page.setViewportSize({width:1280,height:860});
 await page.addInitScript(()=>{localStorage.setItem('openwork-language','zh');localStorage.setItem('openwork-theme','dark');});
 const identity={id:'sa-'+'c'.repeat(32),name:'专属助手',created_at:1,updated_at:1};
 const sid='p123456789abc#editor#write#abcdef123456';
 const goal='给社区读书会写一段活动介绍。面向第一次参加的人，保留周六下午这一事实，不承诺未确定的人数。';
 const task={id:'write',title:'准备读书会活动介绍',status:'reported',assignee:'editor',criteria:['活动时间与原始需求一致','说明适合谁以及需要准备什么'],instructions:goal,runs:[{session_id:sid,status:'reported',artifact:'reports/editor.md'}],report:{summary:'已整理活动介绍，保留时间与人数边界。',detail:'### 已完成\n\n写好一段面向第一次参加者的活动介绍，保留周六下午的时间，没有添加人数承诺。\n\n[查看活动介绍](artifact:content/活动介绍.txt)\n\n### 需要确认\n\n报名入口尚未提供，文中保留了可替换位置。',evidence:{session_id:sid}}};
 const member={id:'editor',name:'林溪',role_title:'内容编辑',role:'editor',tenure:'project',domain:'writing',resident_ref:'resident-1',kind:'cowork',status:'active',progress:{done:0,total:1},artifacts:1};
 const project={id:'p123456789abc',title:'周六读书会',goal,status:'active',scope:'project',workspace:'/synthetic/bookclub',assistant_managed:true,coordinator_agent_id:'coordinator',coordinator_may_add_members:false,members:[member],archived_members:[],tasks:{reported:1},task_items:[{id:task.id,title:task.title,status:task.status}],queued_tasks:[],interrupted_tasks:[],artifacts:1,needs_you:[]};
 const full={ok:true,assistant_managed:true,project:{...project,tasks:[task],artifacts:[{id:'a1',task_id:'write',path:'reports/editor.md',kind:'text/markdown',sha256:'a'.repeat(64),produced_by:'editor'}]},members:[member],tasks:{reported:1},artifacts:1,needs_you:[]};
 const reads:{sid:string,path:string,context:string}[]=[];const posts:string[]=[];const workerChats:string[]=[];
 page.on('websocket',ws=>{if(ws.url().includes(encodeURIComponent(sid)))workerChats.push(ws.url());});
 page.on('request',req=>{if(req.method()==='POST'&&req.url().includes('/artifacts/'))posts.push(req.url());});
 await page.route('**/v1/super-assistant',r=>r.fulfill({json:{ok:true,authenticated:true,identity,context:'synthetic-project-context',capabilities:{conversation:true}}}));
 await page.route('**/v1/projects?**',r=>r.fulfill({json:{ok:true,projects:[project],residents:[],team:[]}}));
 await page.route('**/v1/projects/p123456789abc',r=>r.fulfill({json:full}));
 await page.route('**/v1/sessions/*/artifacts/read?**',r=>{
  const u=new URL(r.request().url()),p=u.searchParams.get('path')||'';
  reads.push({sid:decodeURIComponent(u.pathname.split('/')[3]),path:p,context:r.request().headers()['x-assistant-context']||''});
  return r.fulfill({json:{ok:true,path:p,kind:p.endsWith('.md')?'markdown':'text',content:p.endsWith('.md')?'# 本次执行报告\n\n[活动文件](artifact:content/活动介绍.txt)':'周六下午，我们一起读一本书。欢迎第一次参加的朋友。',size:150}});
 });
 await page.route('**/v1/sessions/*/artifacts/stream?**',r=>r.fulfill({contentType:'text/plain',body:'合成下载文件'}));
 await page.goto('/');
 await page.getByTestId('project-navigation').getByRole('button',{name:'周六读书会 · 项目详情',exact:true}).click();
 await page.getByTestId('rail-door-project').click();
 await page.getByTestId('project-detail').getByRole('button',{name:new RegExp(task.title)}).click();
 await expect(page.getByRole('heading',{name:'执行报告',exact:true})).toBeVisible();await assertSubpageChrome(page,'project-task','required');
 await expect(page.getByTestId('project-detail').getByText(goal,{exact:true})).toBeHidden();await expect(page.getByText('在跑',{exact:true})).toHaveCount(0);await expect(page.getByRole('button',{name:'执行',exact:true})).toHaveCount(0);
 await page.screenshot({animations:"disabled",path:path.join(out,'report-dark.png')});
 await page.getByTestId('artifact-chip').click();await expect(page.getByText('周六下午，我们一起读一本书。欢迎第一次参加的朋友。',{exact:true})).toBeVisible();await assertSubpageChrome(page,'project-file','required');
 await expect(page.getByRole('button',{name:'打开原件',exact:true})).toHaveCount(0);await expect(page.locator('.right-rail').getByTestId('project-detail')).toBeVisible();
 const download=page.waitForEvent('download');await page.getByRole('button',{name:'下载原件',exact:true}).click();await download;
 expect(reads).toEqual([{sid,path:'content/活动介绍.txt',context:'synthetic-project-context'}]);expect(posts).toEqual([]);expect(workerChats).toEqual([]);
 await page.screenshot({animations:"disabled",path:path.join(out,'file-dark.png')});
 await page.getByRole('button',{name:'返回执行报告',exact:true}).click();await page.getByRole('button',{name:'editor.md 准备读书会活动介绍 · 林溪',exact:true}).click();await expect(page.getByRole('heading',{name:'本次执行报告',exact:true})).toBeVisible();await page.getByTestId('artifact-chip').click();await expect(page.getByText('周六下午，我们一起读一本书。欢迎第一次参加的朋友。',{exact:true})).toBeVisible();
 await page.getByRole('button',{name:'返回执行报告',exact:true}).click();await page.setViewportSize({width:760,height:800});await page.evaluate(()=>document.documentElement.setAttribute('data-theme','light'));await assertSubpageChrome(page,'project-narrow','required');await page.mouse.move(745,785);await page.waitForTimeout(250);await page.screenshot({animations:"disabled",path:path.join(out,'report-narrow-light.png')});expect(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)).toBe(false);
 await page.getByRole('button',{name:'返回项目',exact:true}).click();await page.getByRole('navigation',{name:'项目主页',exact:true}).getByRole('button',{name:'团队分工',exact:true}).click();await expect(page.getByText('在岗',{exact:true})).toBeVisible();await page.screenshot({animations:"disabled",path:path.join(out,'overview-light.png')});
});


// Interrupted retry is an explicit acknowledgement of this observed attempt. It only
// requeues work; neither opening/cancelling the dialog nor a failed acknowledgement runs it.
test('interrupted task retry uses an app confirmation bound to the observed attempt',async({page})=>{
 await page.setViewportSize({width:1280,height:860});
 await page.addInitScript(()=>{localStorage.setItem('openwork-language','zh');localStorage.setItem('openwork-theme','dark');});
 const id='p123456789abc',sid=`${id}#editor#write#abcdef123456`;
 const task={id:'write',title:'检查已保留的读书会介绍',status:'interrupted',assignee:'editor',criteria:['先检查已有结果'],instructions:'保留已有活动介绍，核实后再决定是否继续。',runs:[{session_id:sid,status:'interrupted',artifact:'reports/retained.md',reason:'执行进程已退出'}],report:{summary:'原稿已经保留，尚未完成。',detail:'原稿已经保留，尚未完成。',evidence:{session_id:sid}}};
 const member={id:'editor',name:'林溪',role_title:'内容编辑',role:'editor',tenure:'project',domain:'writing',resident_ref:'',kind:'cowork',status:'active',progress:{done:0,total:1},artifacts:0};
 const project={id,title:'中断后的读书会筹备',goal:task.instructions,status:'active',scope:'project',workspace:'/synthetic/bookclub',assistant_managed:false,coordinator_agent_id:'coordinator',coordinator_may_add_members:false,members:[member],archived_members:[],tasks:{interrupted:1},task_items:[{id:task.id,title:task.title,status:task.status}],queued_tasks:[],interrupted_tasks:[{id:task.id,title:task.title,attempts:1,reason:'执行进程已退出',artifact:'reports/retained.md'}],artifacts:0,needs_you:[]};
 const full={ok:true,assistant_managed:false,project:{...project,tasks:[task],artifacts:[]},members:[member],tasks:{interrupted:1},artifacts:0,needs_you:[]};
 const acknowledgements:unknown[]=[],runs:string[]=[],nativeDialogs:string[]=[];
 // Dismiss a regression's native dialog so the failing test cannot wedge the browser.
 page.on('dialog',dialog=>{nativeDialogs.push(dialog.type());void dialog.dismiss();});
 await page.route('**/v1/projects?**',r=>r.fulfill({json:{ok:true,projects:[project],residents:[],team:[]}}));
 await page.route(`**/v1/projects/${id}`,r=>r.fulfill({json:full}));
 let release!:()=>void;
 const pending=new Promise<void>(resolve=>{release=resolve;});
 await page.route(`**/v1/projects/${id}/tasks/write/retry`,async r=>{
  expect(r.request().method()).toBe('POST');
  acknowledgements.push(r.request().postDataJSON());
  await pending;
  return r.fulfill({status:409,json:{ok:false,error:'合成恢复拒绝：已有结果尚未核实'}});
 });
 await page.route(`**/v1/projects/${id}/tasks/write/run`,r=>{
  runs.push(r.request().url());return r.fulfill({status:409,json:{ok:false,error:'此用例不应执行任务'}});
 });
 try{
  await page.goto('/');
  await page.getByTestId('project-navigation').getByRole('button',{name:`${project.title} · 项目详情`,exact:true}).click();
  await page.getByTestId('rail-door-project').click();
  await page.getByTestId('project-detail').getByRole('button',{name:new RegExp(task.title)}).click();
  await assertSubpageChrome(page,'interrupted-task-wide','required');
  const trigger=page.getByTestId('project-detail').getByRole('button',{name:'已检查并重试',exact:true});
  const dialog=page.getByRole('alertdialog',{name:'已检查并重试',exact:true});
  await trigger.click();await expect(dialog).toBeVisible();
  await expect(dialog).toContainText(`任务「${task.title}」已中断，可能已有外部副作用尚未登记`);
  const cancel=dialog.getByRole('button',{name:'取消',exact:true});
  const confirm=dialog.getByRole('button',{name:'已检查并重试',exact:true});
  await expect(cancel).toBeFocused();
  await page.keyboard.press('Shift+Tab');await expect(confirm).toBeFocused();
  await page.keyboard.press('Tab');await expect(cancel).toBeFocused();
  await page.keyboard.press('Escape');await expect(dialog).toHaveCount(0);await expect(trigger).toBeFocused();
  expect(acknowledgements).toEqual([]);expect(runs).toEqual([]);expect(nativeDialogs).toEqual([]);
  await expect(page.getByText('原稿已经保留，尚未完成。',{exact:true})).toBeVisible();

  await page.setViewportSize({width:900,height:600});
  await assertSubpageChrome(page,'interrupted-task-narrow','required');
  await trigger.click();await expect(cancel).toBeFocused();
  const buttonBox=await confirm.boundingBox();expect(buttonBox).not.toBeNull();
  expect(buttonBox!.x).toBeGreaterThanOrEqual(0);expect(buttonBox!.y).toBeGreaterThanOrEqual(0);
  expect(buttonBox!.x+buttonBox!.width).toBeLessThanOrEqual(900);
  expect(buttonBox!.y+buttonBox!.height).toBeLessThanOrEqual(600);
  await page.keyboard.press('Tab');await expect(confirm).toBeFocused();
  await page.keyboard.press('Enter');
  await expect.poll(()=>acknowledgements.length).toBe(1);
  await expect(page.getByTestId('project-retry-confirm-yes')).toBeDisabled();
  await page.keyboard.press('Enter');
  expect(acknowledgements).toEqual([{decided_by:'user',acknowledge_possible_side_effects:true,expected_attempt:sid,expected_assignee:'editor'}]);
  expect(runs).toEqual([]);expect(nativeDialogs).toEqual([]);
  release();
  await expect(dialog.getByRole('alert')).toContainText('合成恢复拒绝：已有结果尚未核实');
  await expect(page.getByTestId('project-retry-confirm-yes')).toBeEnabled();
  await expect(dialog).toBeVisible();
  await expect(page.getByRole('button',{name:'执行',exact:true})).toHaveCount(0);
  await cancel.click();await expect(dialog).toHaveCount(0);await expect(trigger).toBeFocused();
  await expect(page.getByText('原稿已经保留，尚未完成。',{exact:true})).toBeVisible();
  expect(acknowledgements).toHaveLength(1);expect(runs).toEqual([]);expect(nativeDialogs).toEqual([]);
 }finally{release();}
});

// Synthetic API fixtures exercise real App list -> detail -> exact file -> return navigation.
// This is browser rendering coverage, not a real delivery journey or backend cold persistence.
test('task supplements keep current feedback separate from the selected source version through App navigation',async({page})=>{
 const pid='p123456789abc',oldSid=`${pid}#j-writer#t-original#abcdef123456`,laterSid=`${pid}#j-writer#t-original#abcdef123457`;
 const revisionSid=`${pid}#j-reviewer#t-current#abcdef123458`;
 const capture=process.env.KDNA_SUBPAGE_CAPTURE||path.join(out,'supplements');
 await page.setViewportSize({width:1200,height:820});
 await page.addInitScript(()=>{localStorage.setItem('openwork-language','zh');localStorage.setItem('openwork-theme','dark');});
 const frozenQuote='预算上限800元。\n🎯 这条补充属于所选旧版本。保留换行与中文，长行仍应在窄栏里完整换行。'.repeat(3);
 const currentQuote='本轮补充：旧稿和修改稿都保留，供读者比较。';
 const hiddenQuote='跨项目记录中的这段合成原话必须隐藏。';
 const feedback='本轮反馈：改为900元；原稿保留，修改稿另存。';
 const quote=(text:string,target:string,member:string,n:string)=>({id:`s-${n.repeat(32)}`,target_task_id:target,
  quote:text,source_session_id:`${pid}#${member}#conversation`,source_turn_id:n.repeat(32),source_member_id:member,
  source_text_sha256:'a'.repeat(64),quote_start:0,quote_end:Array.from(text).length,created_at:1});
 const frozenRows=[quote(frozenQuote,'t-original','j-writer','1')];
 const {createHash}=await import('node:crypto');
 const sorted=frozenRows.map(row=>Object.fromEntries(Object.keys(row).sort().map(key=>[key,row[key as keyof typeof row]])));
 const ascii=JSON.stringify(sorted).replace(/[\u0080-\uffff]/g,char=>`\\u${char.charCodeAt(0).toString(16).padStart(4,'0')}`);
 const frozenHash=createHash('sha256').update(ascii).digest('hex');
 const member=(id:string,name:string,archived=false)=>({id,name,role_title:'编辑',role:'editor',tenure:'project',domain:'writing',
  resident_ref:'',kind:'cowork',archived,status:archived?'ended':'active',progress:{done:1,total:1},artifacts:1});
 const writer=member('j-writer','原编辑',true),reviewer=member('j-reviewer','修改成员');
 const oldFile={id:'a-original',task_id:'t-original',path:'/synthetic/.project-artifacts/selected/预算旧版.md',
  source_path:'/synthetic/材料/预算旧版.md',kind:'text/markdown',sha256:'b'.repeat(64),produced_by:writer.id,
  source_session_id:oldSid,source_turn_id:'4'.repeat(32),source_kind:'task_attempt'};
 const newFile={id:'a-current',task_id:'t-current',path:'/synthetic/.project-artifacts/current/预算修改版.md',
  source_path:'/synthetic/材料/预算修改版.md',kind:'text/markdown',sha256:'c'.repeat(64),produced_by:reviewer.id,
  source_session_id:revisionSid,source_turn_id:'5'.repeat(32),source_kind:'task_attempt'};
 const original={id:'t-original',project_id:pid,title:'原计划',status:'reported',assignee:writer.id,criteria:[],instructions:'原任务说明',
  supplements:[quote('后来补充1000元。','t-original',writer.id,'3')],
  runs:[{session_id:oldSid,status:'reported',artifact:'reports/selected.md'},{session_id:laterSid,status:'reported',artifact:'reports/later.md'}],
  report:{detail:'后来原任务的报告采用1000元。',evidence:{session_id:laterSid}}};
 const revision={id:'t-current',project_id:pid,title:'本轮修改',status:'reported',assignee:reviewer.id,criteria:[],instructions:feedback,
  supplements:[quote(currentQuote,'t-current',reviewer.id,'2')],runs:[{session_id:revisionSid,status:'reported'}],
  report:{detail:'### 本轮执行报告\n\n已按本轮反馈保留不同版本。',evidence:{session_id:revisionSid}},
  followup:{kind:'revision',request_id:'synthetic-request',source_task_id:original.id,source_attempt:oldSid,source_author:writer.id,
   source_report_sha256:'d'.repeat(64),source_manifest:[{artifact_id:oldFile.id,path:oldFile.path,bytes:12,sha256:oldFile.sha256}],
   source_sha256:'e'.repeat(64),supplemental_manifest:[],supplemental_sha256:'f'.repeat(64),request_sha256:'a'.repeat(64),
   source_requirements:frozenRows,source_requirements_sha256:frozenHash}};
 const unreadable={id:'t-unreadable',project_id:'pffffffffffff',title:'不可读关联样例',status:'reported',assignee:reviewer.id,
  criteria:[],instructions:'合成不可读样例说明',runs:[],supplements:[quote(hiddenQuote,'t-unreadable',reviewer.id,'6')],
  report:{detail:'合成报告仍可阅读。'}};
 const legacy={id:'t-legacy',project_id:pid,title:'旧格式任务',status:'reported',assignee:reviewer.id,
  criteria:[],instructions:'旧格式完整说明保持折叠',runs:[],report:{detail:'旧格式报告原文。'}};
 const tasks=[original,revision,unreadable,legacy];
 const project={id:pid,title:'合成补充要求展示',goal:'显示不同来源，保留所选旧版',status:'active',scope:'project',workspace:'/synthetic',
  assistant_managed:false,members:[reviewer],archived_members:[writer],tasks:{reported:tasks.length},
  task_items:tasks.map(task=>({id:task.id,title:task.title,status:task.status})),queued_tasks:[],interrupted_tasks:[],artifacts:2,needs_you:[]};
 const full={ok:true,assistant_managed:false,project:{...project,tasks,artifacts:[oldFile,newFile]},
  members:[reviewer],archived_members:[writer],tasks:{reported:tasks.length},artifacts:2,needs_you:[]};
 const reads:{sid:string;path:string;context:string}[]=[],taskMutations:string[]=[];
 page.on('request',request=>{if(request.method()==='POST'&&request.url().includes(`/v1/projects/${pid}/tasks/`))taskMutations.push(request.url());});
 await page.route('**/v1/super-assistant',route=>route.fulfill({json:{ok:true,authenticated:true,
  identity:{id:'sa-'+'c'.repeat(32),name:'合成专属助手',created_at:1,updated_at:1},context:'synthetic-source-display-context',capabilities:{conversation:true}}}));
 await page.route('**/v1/projects?**',route=>route.fulfill({json:{ok:true,projects:[project],residents:[],team:[]}}));
 await page.route(`**/v1/projects/${pid}`,route=>route.fulfill({json:full}));
 await page.route('**/v1/sessions/*/artifacts/read?**',route=>{
  const url=new URL(route.request().url()),file=url.searchParams.get('path')||'';
  reads.push({sid:decodeURIComponent(url.pathname.split('/')[3]),path:file,context:route.request().headers()['x-assistant-context']||''});
  return route.fulfill({json:{ok:true,path:file,kind:'markdown',content:'# 已选旧版预算\n\n预算上限800元。',size:80}});
 });
 await page.goto('/');
 await page.getByTestId('project-navigation').getByRole('button',{name:`${project.title} · 项目详情`,exact:true}).click();
 await page.getByTestId('rail-door-project').click();
 const home=page.getByTestId('project-detail');
 const openTask=async(title:string)=>{await home.getByRole('button',{name:new RegExp(title)}).click();await expect(home.getByRole('heading',{name:title,exact:true})).toBeVisible();};
 await openTask(revision.title);
 const current=home.getByRole('region',{name:'已关联的补充要求',exact:true});
 const source=home.getByRole('region',{name:'所选来源版本的补充要求',exact:true});
 const feedbackFold=home.locator('details').filter({has:page.getByText('本轮反馈（完整任务说明）',{exact:true})});
 await expect(feedbackFold).toHaveJSProperty('open',true);
 await expect(feedbackFold.getByText(feedback,{exact:true})).toBeVisible();
 await expect(current.locator('blockquote')).toHaveText(currentQuote);
 await expect(source.locator('blockquote')).toHaveText(frozenQuote);
 await expect(source).toContainText('原编辑');await expect(source).toContainText('已归档');
 await expect(source).not.toContainText('900');await expect(source).not.toContainText('1000');await expect(current).not.toContainText('800');
 expect(await feedbackFold.evaluate((element)=>{
  const selected=element.closest('[data-testid="project-detail"]')?.querySelector('[data-testid="project-supplements-source"]');
  return !!selected&&!!(element.compareDocumentPosition(selected)&Node.DOCUMENT_POSITION_FOLLOWING);
 })).toBe(true);
 await assertSubpageChrome(page,'supplements-wide-dark','required');
 await feedbackFold.scrollIntoViewIfNeeded();await page.screenshot({animations:'disabled',path:path.join(capture,'feedback-source-wide-dark.png')});
 const coordinates=source.locator('details');await expect(coordinates).toHaveJSProperty('open',false);
 await coordinates.locator('summary').focus();await page.keyboard.press('Enter');await expect(coordinates).toHaveJSProperty('open',true);
 await expect(coordinates).toContainText(`${pid}#j-writer#conversation`);
 await page.keyboard.press('Enter');await expect(coordinates).toHaveJSProperty('open',false);
 await home.getByTestId('project-followup-origin').getByRole('button',{name:'预算旧版.md',exact:true}).click();
 await expect(page.getByRole('heading',{name:'已选旧版预算',exact:true})).toBeVisible();
 await assertSubpageChrome(page,'supplements-selected-file','required');
 expect(reads).toEqual([{sid:oldSid,path:oldFile.path,context:'synthetic-source-display-context'}]);
 await page.getByRole('button',{name:'返回执行报告',exact:true}).click();
 await expect(home.getByRole('heading',{name:revision.title,exact:true})).toBeVisible();
 await expect(home.getByTestId('project-followup-origin')).toContainText('第 1 次执行');
 await expect(source.locator('blockquote')).toHaveText(frozenQuote);await expect(feedbackFold).toHaveJSProperty('open',true);
 await page.setViewportSize({width:740,height:700});await page.evaluate(()=>document.documentElement.setAttribute('data-theme','light'));
 await feedbackFold.scrollIntoViewIfNeeded();await assertSubpageChrome(page,'supplements-narrow-light','required');
 await page.screenshot({animations:'disabled',path:path.join(capture,'feedback-source-narrow-light.png')});
 await source.scrollIntoViewIfNeeded();await page.screenshot({animations:'disabled',path:path.join(capture,'selected-source-narrow-light.png')});
 expect(await source.locator('blockquote').evaluate(element=>element.scrollWidth<=element.clientWidth)).toBe(true);
 expect(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)).toBe(false);
 await page.getByRole('button',{name:'返回项目',exact:true}).click();await openTask(unreadable.title);
 await expect(current).toContainText('不能据此判断有无补充');await expect(current.locator('blockquote')).toHaveCount(0);
 await expect(home.getByText(hiddenQuote,{exact:true})).toHaveCount(0);await expect(current).not.toContainText('列表为空');
 await expect(source).toHaveCount(0);await assertSubpageChrome(page,'supplements-unreadable','required');
 await page.getByRole('button',{name:'返回项目',exact:true}).click();await openTask(legacy.title);
 await expect(current).toHaveCount(0);await expect(source).toHaveCount(0);
 await expect(home.getByText('完整任务说明',{exact:true}).locator('..')).toHaveJSProperty('open',false);
 await expect(home.getByText('本轮反馈（完整任务说明）',{exact:true})).toHaveCount(0);
 await page.getByRole('button',{name:'返回项目',exact:true}).click();await openTask(revision.title);
 await expect(source.locator('blockquote')).toHaveText(frozenQuote);await expect(feedbackFold.getByText(feedback,{exact:true})).toBeVisible();
 expect(reads).toHaveLength(1);expect(taskMutations).toEqual([]);
});
