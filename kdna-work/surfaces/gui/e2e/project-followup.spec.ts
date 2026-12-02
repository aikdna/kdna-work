import {test,expect} from './fixtures';
import {assertSubpageChrome} from './subpage-contract';
import path from 'node:path';

// Synthetic HTTP fixtures exercise real App navigation. They do not stand in for a real
// employee's source-read evidence, independent assessment or Owner acceptance.
test('ordinary delivery can queue separate followups or link its frozen version to a planned check',async({page})=>{
 const pid='p123456789abc',sid=`${pid}#j-author#t-source#abcdef123456`;
 await page.setViewportSize({width:1200,height:820});
 await page.addInitScript(()=>{localStorage.setItem('openwork-language','zh');localStorage.setItem('openwork-theme','dark');});
 const member=(id:string,name:string,resident_ref='')=>({id,name,resident_ref,role_title:'编辑',role:'editor',tenure:'project',domain:'writing',kind:'cowork',status:'active',archived:false,progress:{done:0,total:1},artifacts:1});
 const members=[member('j-author','原作者','resident-a'),member('j-reviewer','真正检查人'),member('j-clone','作者分身','resident-a')];
 const workspace='/synthetic/接受现场/社区活动项目/'+('固定来源'.repeat(12));
 const source={followup:{},id:'t-source',project_id:pid,title:'活动预算原稿',status:'reported',assignee:'j-reviewer',criteria:['18人的合计准确'],instructions:'保留原稿，另行检查',source_author:'j-author',source_attempt:sid,source_report_sha256:'a'.repeat(64),runs:[{session_id:`${pid}#j-author#t-source#older`,status:'reported'},{session_id:sid,status:'reported'}],report:{detail:'原稿内容保留',evidence:{session_id:sid}}};
 const planned={id:'t-planned',project_id:pid,title:'独立核对实际初稿',status:'queued',assignee:'j-reviewer',
  criteria:['核对地点与报名状态'],instructions:'核对实际初稿，注明采用的版本。',runs:[],can_edit_contract:true};
 const current={id:'a-current',task_id:'t-source',path:workspace+'/.project-artifacts/'+('b'.repeat(64))+'/预算第二稿.md',source_path:workspace+'/材料/预算.md',kind:'text/markdown',sha256:'b'.repeat(64),produced_by:'j-author',source_session_id:sid};
 const artifacts=[current,{...current,id:'a-old',path:'.project-artifacts/source/预算旧稿.md',source_path:'预算旧稿.md',source_session_id:`${pid}#j-author#t-source#older`},
  ...Array.from({length:24},(_,index)=>({...current,id:`a-extra-${index}`,path:`.project-artifacts/source/附表${index}.md`,source_path:`附表${index}.md`}))];
 const project={id:pid,title:'社区活动',goal:'原稿与真正检查分开',workspace,status:'active',scope:'project',assistant_managed:false,members,archived_members:[],tasks:{reported:1},task_items:[{id:source.id,title:source.title,status:source.status}],queued_tasks:[],interrupted_tasks:[],artifacts:artifacts.length,needs_you:[]};
 const tasks:any[]=[source,planned],full={ok:true,assistant_managed:false,project:{...project,tasks,artifacts},members,tasks:{reported:1,queued:1},needs_you:[],artifacts:artifacts.length};
 const sent:any[]=[],runs:{url:string;body:Record<string,unknown>}[]=[],nativeDialogs:string[]=[];
 page.on('dialog',dialog=>{nativeDialogs.push(dialog.type());void dialog.dismiss();});
 await page.route('**/v1/projects?**',route=>route.fulfill({json:{ok:true,projects:[project],residents:[],team:[]}}));
 await page.route(`**/v1/projects/${pid}`,route=>route.fulfill({json:full}));
 await page.route(`**/v1/projects/${pid}/tasks/*/run`,route=>{
  runs.push({url:route.request().url(),body:route.request().postDataJSON()});
  const task=tasks.find(row=>route.request().url().endsWith(`/tasks/${row.id}/run`));
  if(task){task.status='running';task.runs=[{session_id:`${pid}#${task.assignee}#${task.id}#explicit-run`,status:'running'}];}
  return route.fulfill({json:{ok:true,run_once:true,status:'running'}});
 });
 await page.route(`**/v1/projects/${pid}/tasks/t-source/followups`,route=>{
  const body=route.request().postDataJSON();sent.push(body);
  if(sent.length===1)return route.fulfill({status:409,json:{ok:false,error:'source_changed: 合成拒绝，原稿仍保留'}});
  const target=body.target_plan_task_id===planned.id?planned:null;
  const task={id:body.kind==='review'?'t-check':'t-revision',project_id:pid,title:body.kind==='review'?'检查活动预算':'修改活动预算',status:'queued',assignee:body.assignee,criteria:source.criteria,runs:[],instructions:body.feedback,
   ...(target?{...target,can_edit_contract:false}:{}),
   followup:{kind:body.kind,request_id:body.request_id,source_task_id:source.id,source_attempt:sid,source_author:'j-author',source_author_resident_ref:'resident-a',source_report_sha256:source.source_report_sha256,
    ...(target?{target_plan_task_id:target.id}:{}),
    source_manifest:[{artifact_id:current.id,path:'材料/预算.md',bytes:12,sha256:current.sha256}],source_sha256:'c'.repeat(64),supplemental_manifest:(body.supplemental_paths||[]).map((p:string)=>({path:p,bytes:12,sha256:'e'.repeat(64)})),supplemental_sha256:'d'.repeat(64),request_sha256:'f'.repeat(64)}};
  if(target)tasks[tasks.indexOf(target)]=task;else tasks.push(task);
  return route.fulfill({json:{ok:true,task,idempotent:false,source_report_sha256:source.source_report_sha256}});
 });
 await page.goto('/');await page.getByTestId('project-navigation').getByRole('button',{name:'社区活动 · 项目详情',exact:true}).click();
 await page.getByTestId('rail-door-project').click();await page.getByTestId('project-detail').getByRole('button',{name:/活动预算原稿/}).click();
 await expect(page.getByTestId('project-followup-origin')).toHaveCount(0);
 await assertSubpageChrome(page,'ordinary-followup-source','required');
 const trigger=page.getByRole('button',{name:'请另一位成员检查',exact:true});await trigger.click();
 let dialog=page.getByTestId('project-followup-dialog'),cancel=dialog.getByRole('button',{name:'取消',exact:true});
 await expect(cancel).toBeFocused();await expect(dialog.getByTestId('project-followup-source')).toContainText('原作者 · 第 2 次执行');
 await expect(dialog.getByText('预算旧稿.md',{exact:true})).toHaveCount(0);await expect(dialog.getByRole('option',{name:/作者分身/})).toHaveCount(0);
 const fileChoice=dialog.getByRole('checkbox',{name:/^预算.md/});
 const label=await fileChoice.locator('..').innerText();expect(label).toContain('材料/预算.md');expect(label).not.toContain(workspace);expect(label).not.toContain('.project-artifacts');
 const version=dialog.getByTestId('project-followup-version');
 await expect(version).toHaveJSProperty('open',false);
 await expect(dialog.getByText(current.source_path,{exact:true})).toBeHidden();await expect(dialog.getByText(current.path,{exact:true})).toBeHidden();
 await version.getByText('查看来源版本详情',{exact:true}).click();await expect(version).toHaveJSProperty('open',true);
 await expect(version.getByText(current.source_path,{exact:true})).toBeVisible();await expect(version.getByText(current.path,{exact:true})).toBeVisible();
 await version.getByText('查看来源版本详情',{exact:true}).click();await expect(version).toHaveJSProperty('open',false);
 await expect(dialog.getByTestId('project-followup-confirm')).toBeDisabled();await page.keyboard.press('Escape');await expect(dialog).toHaveCount(0);await expect(trigger).toBeFocused();expect(sent).toEqual([]);expect(runs).toEqual([]);

 await page.setViewportSize({width:900,height:600});await page.evaluate(()=>document.documentElement.setAttribute('data-theme','light'));await trigger.click();dialog=page.getByTestId('project-followup-dialog');cancel=dialog.getByRole('button',{name:'取消',exact:true});
 await dialog.getByRole('checkbox',{name:/^预算.md/}).check();await dialog.getByLabel('交给',{exact:true}).selectOption('j-reviewer');
 await dialog.getByLabel('检查要求（可不填）',{exact:true}).fill('核对18人的合计，原稿不要改');
 const confirm=dialog.getByTestId('project-followup-confirm');await expect(confirm).toBeEnabled();
 // The long file list may scroll, but its action row must remain inside the viewport and hit.
 const box=await confirm.boundingBox();expect(box).not.toBeNull();expect(box!.y+box!.height).toBeLessThanOrEqual(600);
 const hit=await confirm.evaluate(button=>{const r=button.getBoundingClientRect();return button.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));});expect(hit).toBe(true);
 await confirm.focus();await page.keyboard.press('Tab');await expect(dialog.getByRole('checkbox',{name:/^预算.md/})).toBeFocused();await page.keyboard.press('Shift+Tab');await expect(confirm).toBeFocused();
 await confirm.click();await expect(dialog.getByRole('alert')).toContainText('source_changed: 合成拒绝');
 await expect(dialog.getByLabel('检查要求（可不填）',{exact:true})).toHaveValue('核对18人的合计，原稿不要改');await expect(dialog.getByRole('checkbox',{name:/^预算.md/})).toBeChecked();
 await confirm.click();await expect(page.getByRole('heading',{name:'检查活动预算',exact:true})).toBeVisible();
 expect(sent).toHaveLength(2);expect(sent[1]).toEqual(sent[0]);expect(sent[1]).not.toHaveProperty('source_author');expect(sent[1]).not.toHaveProperty('supplemental_paths');expect(runs).toEqual([]);
 await expect(page.getByRole('button',{name:'执行',exact:true})).toBeVisible();await expect(page.getByTestId('project-followup-origin')).toContainText('原作者');await assertSubpageChrome(page,'ordinary-followup-queued','required');
 await page.screenshot({animations:'disabled',path:path.join('test-results/project-followup','queued-narrow-light.png')});
 // Creation remains queued/runs=0 until the user explicitly clicks the real Execute button.
 await page.getByRole('button',{name:'执行',exact:true}).click();await expect.poll(()=>runs.length).toBe(1);
 expect(runs[0].url).toContain(`/tasks/t-check/run`);expect(runs[0].body).toEqual({});
 expect(runs[0].body).not.toHaveProperty('workspace');expect(runs[0].body).not.toHaveProperty('chain');
 expect(source.runs).toHaveLength(2);expect(source.report.detail).toBe('原稿内容保留');
 await page.getByRole('button',{name:'查看原任务与报告',exact:true}).click();await expect(page.getByText('原稿内容保留',{exact:true})).toBeVisible();
 await page.getByRole('button',{name:'根据反馈修改',exact:true}).click();dialog=page.getByTestId('project-followup-dialog');
 await dialog.getByRole('checkbox',{name:/^预算.md/}).check();await dialog.getByLabel('交给',{exact:true}).selectOption('j-author');
 await expect(dialog.getByTestId('project-followup-confirm')).toBeDisabled();await dialog.getByLabel('修改反馈（必填）',{exact:true}).fill('只调整18人的计算，原登记稿保留，另存修改稿。');
 await dialog.getByRole('checkbox',{name:'另附项目目录中的文件',exact:true}).check();await dialog.getByLabel('文件相对路径，每行一条',{exact:true}).fill('材料/复核依据.md');
 await dialog.getByTestId('project-followup-confirm').click();await expect(page.getByRole('heading',{name:'修改活动预算',exact:true})).toBeVisible();
 expect(sent[2]).toMatchObject({kind:'revision',assignee:'j-author',supplemental_paths:['材料/复核依据.md']});expect(sent[2].request_id).not.toBe(sent[1].request_id);
 expect(runs).toHaveLength(1);expect(nativeDialogs).toEqual([]);await expect(page.getByTestId('project-followup-origin')).toContainText('待验收');
 expect(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)).toBe(false);

 await page.getByRole('button',{name:'查看原任务与报告',exact:true}).click();
 await page.setViewportSize({width:1200,height:820});await page.evaluate(()=>document.documentElement.setAttribute('data-theme','dark'));
 await page.getByRole('button',{name:'请另一位成员检查',exact:true}).click();dialog=page.getByTestId('project-followup-dialog');
 const plannedSelect=dialog.getByRole('combobox',{name:'检查任务',exact:true});
 await plannedSelect.selectOption({label:'独立核对实际初稿 · 真正检查人'});
 await dialog.getByRole('checkbox',{name:/^预算.md/}).check();
 await expect(dialog.getByLabel('交给',{exact:true})).toHaveCount(0);
 await expect(dialog.getByText('核对地点与报名状态',{exact:true})).toBeVisible();
 const bind=dialog.getByRole('button',{name:'绑定到计划任务',exact:true});
 await expect(bind).toBeEnabled();
 await page.screenshot({animations:'disabled',path:path.join('test-results/project-followup','planned-wide-dark.png')});
 await page.setViewportSize({width:900,height:600});await page.evaluate(()=>document.documentElement.setAttribute('data-theme','light'));
 await expect(bind).toBeInViewport();
 await page.screenshot({animations:'disabled',path:path.join('test-results/project-followup','planned-narrow-light.png')});
 await bind.click();
 await expect(page.getByRole('heading',{name:planned.title,exact:true})).toBeVisible();
 expect(sent[3]).toMatchObject({kind:'review',target_plan_task_id:planned.id,assignee:planned.assignee,source_attempt:sid,artifact_ids:[current.id]});
 expect(tasks.map(task=>task.id)).toEqual(['t-source',planned.id,'t-check','t-revision']);
 expect(runs).toHaveLength(1);
 await assertSubpageChrome(page,'ordinary-followup-bound-plan','required');
 await page.getByRole('button',{name:'执行',exact:true}).click();await expect.poll(()=>runs.length).toBe(2);
 expect(runs[1].url).toContain(`/tasks/${planned.id}/run`);expect(runs[1].body).toEqual({});
});
