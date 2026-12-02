import {test,expect} from './fixtures';
import {assertSubpageChrome} from './subpage-contract';
import path from 'node:path';
const capture=process.env.KDNA_SUBPAGE_CAPTURE||'test-results/layout-interactions';
// A legal long filename / model identifier, not a multi-kilobyte stress payload.
const token='RecordedMaterial'.repeat(12);
test.beforeEach(async({page})=>{
  await page.setViewportSize({width:740,height:600});
  await page.addInitScript(()=>{localStorage.setItem('openwork-language','zh');localStorage.setItem('openwork-theme','dark');});
});

test('activity records wrap long file and diagnostic text within the page',async({page})=>{
  await page.route('**/v1/audit**',r=>r.fulfill({json:{events:[{id:'layout-audit',tool:'read_file',connector:'files',stage:'done',timestamp:'2026-09-29 18:00',session_id:'synthetic-session',resource:token+'.md',args:{path:token+'.md'},result_preview:token}]}}));
  await page.goto('/');
  await page.getByTestId('account-row').click();
  await page.getByTestId('account-menu').getByRole('button',{name:'活动',exact:true}).click();
  await page.getByText('查看记录详情',{exact:true}).click();
  await expect(page.getByText(token,{exact:true})).toBeVisible();
  await page.screenshot({animations:'disabled',path:path.join(capture,'activity-long-text.png')});
  await assertSubpageChrome(page,'activity-long-unbroken-filename');
});

test('goal details keep long verification commands readable at narrow widths',async({page})=>{
  const goal={goal_id:'goal-layout',title:'整理已确认的筹备说明',state:'PLAN',iteration:1,paused:false,updated_at:'2026-09-29T02:00:00Z',waste_suspect:false,parked_count:0,blocked_improvement_attempts:0,recommended_count:0,adopted_count:0,contract:{desired_end_state:'核对筹备说明',verification_evidence:'材料出处',verification_command:`python ${token}.py`},budget:{max_rounds:10,max_tool_calls:50},usage:{rounds:1,tool_calls:2,tokens:{input:50,output:30,cache_read:0,cache_write:0}},verify_status:null,parking_lot:[],timeline:[]};
  await page.route('**/v1/kdna/goals**',r=>r.fulfill({json:new URL(r.request().url()).pathname.endsWith('/goals')?{goals:[goal]}:{goal}}));
  await page.goto('/');await page.getByTestId('nav-goals').click();
  await page.getByRole('button',{name:/整理已确认的筹备说明/}).click();
  await expect(page.getByText(`python ${token}.py`,{exact:false})).toBeVisible();
  await page.screenshot({animations:'disabled',path:path.join(capture,'goal-long-command.png')});
  await assertSubpageChrome(page,'goal-long-command');
});

test('employee directory preserves readable long identifiers without pushing the page wider',async({page})=>{
  const employee={id:'layout-editor',name:'材料编辑',role_title:'编辑',persona:'cowork',role:'editor',icon:'person',source:'explicit',enabled:true,archived:false,workspace:'/synthetic/layout',extra_roots:[],model:{model:token,source:'pinned',ok:true,pinned:token,fallback_policy:'strict',problems:[],warnings:[]},recommended_models:[],mode:{value:'plan',source:'employee'},tools:{value:['files'],source:'persona'},channels:[],memory_namespace:'employee:layout',skills:{value:[],source:'none'},routines:[],work_hours:{enabled:false,timezone:'local',paused:false,windows:[]},budget:{max_tokens:null,max_calls:null,window:'day',on_exceed:'warn'},owner:'synthetic',problems:[],attention:0,liveness:'idle',sessions:0};
  await page.route('**/v1/employees**',r=>r.fulfill({json:{ok:true,readonly:true,count:1,employees:[employee]}}));
  await page.goto('/');await page.getByTestId('nav-employees').click();
  await expect(page.getByTestId('employee-row-layout-editor')).toBeVisible();
  await page.screenshot({animations:'disabled',path:path.join(capture,'employee-long-model.png')});
  await assertSubpageChrome(page,'employee-long-model');
});

test('automation destructive control is visible on keyboard focus without hover',async({page})=>{
  await page.goto('/');await page.getByTestId('nav-automations').click();
  await page.mouse.move(2,2);
  const card=page.locator('.sched-card').first();await card.focus();await page.keyboard.press('Tab');
  const button=card.locator('.sched-card-del');await expect(button).toBeFocused();
  await expect(button).toHaveCSS('opacity','1');
  await page.screenshot({animations:'disabled',path:path.join(capture,'automation-delete-keyboard-focus.png')});
});

test('manual connection form remains reachable and keyboard-contained in a short window',async({page})=>{
  await page.setViewportSize({width:740,height:420});
  await page.addInitScript(()=>localStorage.setItem('openwork-language','en'));
  await page.goto('/');await page.getByTestId('nav-connectors').click();
  const button=page.getByRole('button',{name:'Connect HubSpot',exact:true});
  await button.click();const modal=page.getByTestId('add-connection-modal');
  await modal.getByTestId('modal-pane-manual').click();
  const input=modal.locator('input').first();await input.fill('synthetic-not-a-real-credential');
  const connect=modal.getByRole('button',{name:'Connect',exact:true});await connect.scrollIntoViewIfNeeded();
  await expect(connect).toBeInViewport();await expect(modal.getByRole('dialog')).toHaveAttribute('aria-modal','true');
  for(let i=0;i<8;i++){
    await page.keyboard.press('Tab');
    expect(await modal.evaluate(el=>el.contains(document.activeElement))).toBe(true);
  }
  await page.screenshot({animations:'disabled',path:path.join(capture,'connection-short-keyboard.png')});
  await page.keyboard.press('Escape');await expect(modal).toHaveCount(0);await expect(button).toBeFocused();
});

test('settings announce the selected values and do not announce a failed save as selected',async({page})=>{
  await page.addInitScript(()=>localStorage.setItem('openwork-language','en'));
  let fail=true;
  await page.route('**/v1/settings/pdf',r=>r.fulfill({json:fail?{ok:false,error:'synthetic save failure'}:{ok:true,...r.request().postDataJSON()}}));
  await page.goto('/');await page.getByTestId('account-row').click();
  await page.getByRole('button',{name:'Settings',exact:true}).click();
  const theme=page.getByRole('group',{name:'Theme',exact:true});
  await expect(theme.getByRole('button',{name:'Dark',pressed:true})).toBeVisible();
  await theme.getByRole('button',{name:'Light',exact:true}).focus();await page.keyboard.press('Enter');
  await expect(theme.getByRole('button',{name:'Light',pressed:true})).toBeVisible();
  await expect(page.locator('html')).toHaveAttribute('data-theme','light');
  const language=page.getByRole('group',{name:'Language / 语言',exact:true});
  await expect(language.getByRole('button',{name:'English',pressed:true})).toBeVisible();
  await page.getByTestId('settings-tab-models').click();
  const fallback=page.getByTestId('pdf-fallback');
  await expect(fallback.getByRole('button',{name:'Extract text',pressed:true})).toBeVisible();
  await fallback.getByRole('button',{name:'Send page images',exact:true}).click();
  await expect(page.getByTestId('token-savings-card').getByRole('alert')).toBeVisible();
  await expect(fallback.getByRole('button',{name:'Extract text',pressed:true})).toBeVisible();
  await expect(fallback.getByRole('button',{name:'Send page images',pressed:false})).toBeVisible();
  fail=false;
  await fallback.getByRole('button',{name:'Send page images',exact:true}).click();
  await expect(fallback.getByRole('button',{name:'Send page images',pressed:true})).toBeVisible();
  await assertSubpageChrome(page,'settings-saved-selection');
});

for(const appearance of [
 {name:'narrow-dark',width:740,height:600,theme:'dark'},
 {name:'wide-light',width:1440,height:900,theme:'light'},
] as const) {
 test(`global project welcome, custom and assistant pages retain their origin and drafts in ${appearance.name}`,async({page})=>{
  test.setTimeout(90000);
  const writes:string[]=[];
  const messages:string[]=[];
  page.on('request',request=>{if(request.method()==='POST'&&new URL(request.url()).pathname.startsWith('/v1/projects'))writes.push(request.url());});
  page.on('websocket',socket=>socket.on('framesent',frame=>{
   try { const message=JSON.parse(String(frame.payload));if(message.type==='user_message')messages.push(message.text||message.content||'sent'); } catch { /* Other frames carry no submitted request. */ }
  }));
  // Logged-out users can write a project request; this never pretends there is an assistant binding.
  await page.route('**/v1/super-assistant',route=>route.fulfill({json:{ok:true,authenticated:false,identity:null}}));
  await page.setViewportSize({width:appearance.width,height:appearance.height});
  await page.addInitScript(theme=>localStorage.setItem('openwork-theme',theme),appearance.theme);
  await page.goto('/');
  await expect(page.locator('html')).toHaveAttribute('data-theme',appearance.theme);
  for(const route of ['goals','connectors','settings','session']) {
   if(route==='settings') {
    await page.getByTestId('account-row').click();await page.getByTestId('account-menu').getByRole('button',{name:'设置',exact:true}).click();
   } else if(route==='session') await page.getByTestId('rail-new-task').click();
   else if(route==='goals') await page.getByTestId('nav-goals').click();
   else await page.getByTestId('nav-'+route).click();
   const originTitle=route==='session'?null:await page.locator('.page-title').innerText();
   const trigger=page.getByTestId('project-new');await trigger.click();
   const welcome=page.getByTestId('project-creation-welcome');
   await expect(welcome).toBeVisible();await expect(welcome).toHaveClass(/page-content/);
   await expect(page.getByTestId('project-wizard')).toHaveCount(0);
   const recommended=page.getByTestId('project-creation-assistant'),custom=page.getByTestId('project-creation-custom');
   await expect(welcome.getByRole('heading',{name:'把一件事，持续做好'})).toBeInViewport();
   if(route==='goals')await page.screenshot({animations:'disabled',path:path.join(capture,`project-welcome-${appearance.name}-entry.png`)});
   await recommended.scrollIntoViewIfNeeded();await expect(recommended).toBeInViewport();
   await custom.scrollIntoViewIfNeeded();await expect(custom).toBeInViewport();
   await expect(page.getByTestId('wizard-create')).toHaveCount(0);
   await assertSubpageChrome(page,`project-welcome-${appearance.name}-${route}`,'required');
   if(route==='goals')await page.screenshot({animations:'disabled',path:path.join(capture,`project-welcome-${appearance.name}.png`)});
   await trigger.click();await expect(welcome).toBeVisible();
   await custom.click();
   const content=page.getByTestId('project-wizard');
   await expect(content).toBeVisible();await expect(content).toHaveCount(1);
   await expect(content).toHaveClass(/page-content/);
   await expect(page.getByRole('dialog',{name:'新建项目',exact:true})).toHaveCount(0);
   await expect(page.locator('.page-title')).toHaveText('新建项目');
   await expect(page.locator('.main-chat')).toHaveCount(0);
   const create=content.getByTestId('wizard-create');
   const back=page.locator('.page-drag-strip').getByTestId('wizard-back');
   await expect(back).toHaveAttribute('aria-label','返回');
   await expect(page.locator('.page-drag-strip').getByTestId('wizard-create')).toHaveCount(0);
   await content.getByTestId('wizard-step-project').click();
   await expect(create).toHaveCount(0);
   await content.getByTestId('wizard-name').fill('仅保存界面草稿');
   await content.getByTestId('wizard-goal').fill('不启动模型和任务');
   await content.getByTestId('wizard-workspace').fill('/synthetic/project-draft');
   await content.getByTestId('wizard-goal').scrollIntoViewIfNeeded();
   await expect(content.getByTestId('wizard-goal')).toBeInViewport();
   const next=content.getByTestId('wizard-next');
   await expect(next).toBeEnabled();await next.scrollIntoViewIfNeeded();await expect(next).toBeInViewport();
   await page.keyboard.press('Escape');await expect(content).toBeVisible();
   await assertSubpageChrome(page,`project-create-${appearance.name}-${route}`,'required');
   await page.screenshot({animations:'disabled',path:path.join(capture,`project-create-${appearance.name}-${route}.png`)});
   if(route==='goals') {
    await next.click();
    await expect(content.getByTestId('wizard-step-employees')).toHaveAttribute('aria-selected','true');
    await expect(create).toHaveCount(0);
    await content.getByTestId('wizard-employee-name-0').fill('材料编辑');
    await content.getByTestId('wizard-employee-duty-0').fill('核对出处，保留已确认内容');
    await content.getByTestId('wizard-custom-role').fill('不确定时先问清楚');
    await expect(content.getByTestId('wizard-employee-tenure-0')).toContainText('项目员工');
    await expect(content.getByRole('combobox')).toHaveCount(0);
    const previous=content.getByTestId('wizard-previous');
    await previous.scrollIntoViewIfNeeded();await expect(previous).toBeInViewport();
    await assertSubpageChrome(page,`project-create-${appearance.name}-employees`,'required');
    await previous.click();
    await expect(content.getByTestId('wizard-name')).toHaveValue('仅保存界面草稿');
    await expect(content.getByTestId('wizard-goal')).toHaveValue('不启动模型和任务');
    await next.click();
    await expect(content.getByTestId('wizard-employee-name-0')).toHaveValue('材料编辑');
    await next.click();
    const later=content.getByRole('radio',{name:/稍后开始/}),afterCreation=content.getByRole('radio',{name:/创建后开始/});
    await expect(later).toBeChecked();await expect(afterCreation).not.toBeChecked();
    await afterCreation.check();await expect(afterCreation).toBeChecked();await expect(later).not.toBeChecked();
    await afterCreation.focus();await page.keyboard.press('ArrowLeft');await expect(later).toBeChecked();
    await page.keyboard.press('ArrowRight');await expect(afterCreation).toBeChecked();
    await expect(create).toHaveCount(1);await expect(create).toHaveText('创建项目');
    await expect(page.locator('.page-drag-strip').getByTestId('wizard-create')).toHaveCount(0);
    await expect(content.getByTestId('wizard-next')).toHaveCount(0);
    await expect(content.getByRole('tabpanel')).toContainText('仅保存界面草稿');
    await expect(content.getByRole('tabpanel')).toContainText('不启动模型和任务');
    await expect(content.getByRole('tabpanel')).toContainText('材料编辑');
    await expect(content.getByRole('tabpanel')).toContainText('/synthetic/project-draft');
    await create.scrollIntoViewIfNeeded();await expect(create).toBeInViewport();await expect(create).toBeEnabled();
    expect(writes).toEqual([]);
    await assertSubpageChrome(page,`project-create-${appearance.name}-run`,'required');
    await page.screenshot({animations:'disabled',path:path.join(capture,`project-create-${appearance.name}-run.png`)});
    await previous.click();await expect(content.getByTestId('wizard-custom-role')).toHaveValue('不确定时先问清楚');
    await next.click();await expect(afterCreation).toBeChecked();
   }
   await back.click();await expect(content).toHaveCount(0);await expect(welcome).toBeVisible();
   await recommended.click();
   const assistant=page.getByTestId('project-assistant-creation');
   await expect(assistant).toBeVisible();await expect(assistant).toHaveClass(/page-content/);
   await expect(content).toHaveCount(0);await expect(welcome).toHaveCount(0);
   const request=assistant.getByRole('textbox');
   await expect(request).toHaveAttribute('placeholder','说说你想做什么，我来帮你创建项目');
   await request.fill(`让助手配置项目，保留来自 ${route} 的需求。`);
   await expect(assistant.getByRole('button',{name:'发送',exact:true})).toBeDisabled();
   await page.keyboard.press('Escape');await expect(assistant).toBeVisible();
   await assertSubpageChrome(page,`project-assistant-${appearance.name}-${route}`,'required');
   if(route==='goals')await page.screenshot({animations:'disabled',path:path.join(capture,`project-assistant-${appearance.name}.png`)});
   await page.getByTestId('project-assistant-back').click();await expect(welcome).toBeVisible();
   await recommended.click();await expect(request).toHaveValue(`让助手配置项目，保留来自 ${route} 的需求。`);
   await trigger.click();await expect(welcome).toBeVisible();
   await custom.click();await content.getByTestId('wizard-step-project').click();
   await expect(content.getByTestId('wizard-name')).toHaveValue('仅保存界面草稿');
   await expect(content.getByTestId('wizard-goal')).toHaveValue('不启动模型和任务');
   await expect(content.getByTestId('wizard-workspace')).toHaveValue('/synthetic/project-draft');
   await trigger.click();await expect(welcome).toBeVisible();
   await page.getByTestId('project-creation-back').click();
   if(originTitle) await expect(page.locator('.page-title')).toHaveText(originTitle);
   else await expect(page.locator('.main-chat')).toBeVisible();
   await expect(trigger).toBeFocused();
  }
  // The sidebar remains usable while creating. Returning through + resumes the
  // unsent fields, while Back belongs to this new entry's Goals destination.
  await page.getByTestId('project-new').click();
  await page.getByTestId('nav-goals').click();
  await expect(page.getByTestId('project-wizard')).toHaveCount(0);
  const goalsTitle=await page.locator('.page-title').innerText();
  await page.getByTestId('project-new').click();
  await page.getByTestId('project-creation-custom').click();
  await page.getByTestId('wizard-step-project').click();
  await expect(page.getByTestId('wizard-name')).toHaveValue('仅保存界面草稿');
  await expect(page.getByTestId('wizard-goal')).toHaveValue('不启动模型和任务');
  await expect(page.getByTestId('wizard-workspace')).toHaveValue('/synthetic/project-draft');
  await page.getByTestId('wizard-step-employees').click();
  await expect(page.getByTestId('wizard-employee-name-0')).toHaveValue('材料编辑');
  await expect(page.getByTestId('wizard-employee-duty-0')).toHaveValue('核对出处，保留已确认内容');
  await expect(page.getByTestId('wizard-custom-role')).toHaveValue('不确定时先问清楚');
  await page.getByTestId('wizard-next').click();
  await expect(page.getByTestId('wizard-run-create-and-run')).toBeChecked();
  await page.getByTestId('wizard-back').click();
  await expect(page.getByTestId('project-creation-welcome')).toBeVisible();
  await page.getByTestId('project-creation-back').click();
  await expect(page.locator('.page-title')).toHaveText(goalsTitle);
  expect(writes).toEqual([]);
  expect(messages).toEqual([]);
 });
}

test('composer menus dismiss with Escape when native-style clicks leave page focus',async({page})=>{
 await page.goto('/');
 const more=page.getByTestId('composer-more');await more.click();
 await expect(page.getByTestId('composer-more-menu')).toBeVisible();
 // macOS WebKit can retain body/textarea focus after clicking a button.
 await page.evaluate(()=>{(document.activeElement as HTMLElement)?.blur();});
 await page.keyboard.press('Escape');await expect(page.getByTestId('composer-more-menu')).toHaveCount(0);await expect(more).toBeFocused();
 const space=page.getByTestId('space-menu');await space.click();
 await expect(page.getByTestId('space-popover')).toBeVisible();
 await page.evaluate(()=>{(document.activeElement as HTMLElement)?.blur();});
 await page.keyboard.press('Escape');await expect(page.getByTestId('space-popover')).toHaveCount(0);await expect(space).toBeFocused();
});
