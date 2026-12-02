import {test, expect, openRailView} from './fixtures';
import path from 'node:path';

const capture = process.env.KDNA_SUBPAGE_CAPTURE || 'test-results/subpages-audit';
const projectId = 'p123456789abc';
const sid = `${projectId}#editor#write#abcdef123456`;
const file = '筹备说明.md';
const taskTitle = '阅读三份材料，整理有出处的筹备说明，保留源文件并按照反馈持续修改';

test('employee and coordinator keep conversation primary across previews and narrow windows', async ({page}) => {
  test.setTimeout(120000);
  page.setDefaultTimeout(7000);
  await page.setViewportSize({width:1440,height:900});
  await page.addInitScript(() => { localStorage.setItem('openwork-language','zh'); localStorage.setItem('openwork-theme','dark'); });
  const members = [
    {id:'lead',name:'项目负责人',role:'coordinator',kind:'coordinator',status:'active',tenure:'project',artifacts:0,session_id:''},
    {id:'editor',name:'筹备编辑',role:'editor',role_title:'项目执行专员',kind:'cowork',status:'active',tenure:'project',artifacts:1,session_id:sid},
  ];
  const task = {id:'write',title:taskTitle,status:'reported',assignee:'editor',criteria:[],instructions:taskTitle,
    runs:[{session_id:sid,status:'reported',artifact:file}],report:{summary:'已完成并保留原材料',artifacts:['a1'],evidence:{session_id:sid}}};
  const project = {id:projectId,title:'秋季志愿者筹备',goal:taskTitle,workspace:'/synthetic/community',status:'active',scope:'project',
    coordinator_agent_id:'lead',coordinator_may_add_members:false,members,archived_members:[],tasks:{reported:1},task_items:[task],queued_tasks:[],interrupted_tasks:[],artifacts:1,needs_you:[]};
  const full = {ok:true,project:{...project,tasks:[task],artifacts:[{id:'a1',path:file,task_id:'write',produced_by:'editor',kind:'text/markdown',sha256:'a'.repeat(64)}]},members,tasks:{reported:1},artifacts:1,needs_you:[]};
  const reads:string[] = [];
  await page.route('**/v1/projects?**',r=>r.fulfill({json:{ok:true,projects:[project],residents:[],team:[]}}));
  await page.route(`**/v1/projects/${projectId}`,r=>r.fulfill({json:full}));
  await page.route(`**/v1/projects/${projectId}/members/*/conversation`,r=>{
    const memberId=new URL(r.request().url()).pathname.split('/')[5];
    return r.fulfill({json:{ok:true,project_id:projectId,member_id:memberId,session_id:`${projectId}#${memberId}#conversation`,workspace:'/synthetic/community',agent:'cowork',created:false}});
  });
  await page.route('**/v1/sessions/*/messages',r=>r.fulfill({json:{messages:[
    {role:'user',content:'请整理会议材料，保留出处。'},
    {role:'assistant',content:'已读取材料并核对费用、人数和待确认事项。\n\n[筹备说明](artifact:筹备说明.md)'},
  ]}}));
  await page.route('**/v1/sessions/*/artifacts',r=>r.fulfill({json:{artifacts:[{name:'原始会议记录.txt',path:'原始会议记录.txt',kind:'text',size:500,modified_at:1},{name:file,path:file,kind:'markdown',size:500,modified_at:1}]}}));
  await page.route('**/v1/sessions/*/artifacts/read?**',r=>{
    reads.push(decodeURIComponent(new URL(r.request().url()).pathname.split('/')[3]));
    return r.fulfill({json:{ok:true,path:file,kind:'markdown',content:'# 秋季社区讲习日\n\n已核对来源。\n\n| 项目 | 内容 |\n| --- | --- |\n| 活动日期 | 10 月 18 日 |',size:200}});
  });
  await page.goto('/');
  await page.locator('[data-testid="project-employee-line"][data-member-id="editor"]').click();
  const panel = page.getByTestId('employee-panel');
  await expect(page.getByTestId('employee-conversation')).toContainText('已读取材料');
  await expect(panel).toBeVisible();
  await expect(page.locator('.main-chat h1')).toHaveCount(1);
  await expect(page.getByTestId('employee-view').locator('h1')).toHaveCount(0);
  await page.screenshot({animations:"disabled",path:path.join(capture,'employee-wide-dark.png')});

  // Hidden retained panels preserve edits; visibility is the user-facing contract.
  await page.setViewportSize({width:1000,height:680});
  await expect(panel).toBeHidden();
  await page.getByTestId('hud-toggle').click();
  await expect(panel).toHaveAttribute('aria-modal','true');
  await page.keyboard.press('Escape');
  await expect(panel).toBeHidden();
  await expect(page.getByTestId('hud-toggle')).toBeFocused();
  await expect(page.getByTestId('employee-composer-open')).toHaveCount(0);
  await page.getByTestId('composer-dock-full').locator('textarea').fill('继续保留这段未提交的反馈。\n核对人数，不覆盖原件。');
  const dock = page.getByTestId('composer-dock-full');
  const assertDock = async () => {
    await expect.poll(async () => page.evaluate(() => {
      const dock = document.querySelector('[data-testid="composer-dock-full"]')?.getBoundingClientRect();
      const column = document.querySelector('.main-chat .main-column')?.getBoundingClientRect();
      if (!dock || !column) return false;
      return dock.x >= column.x && dock.right <= column.right + 1 && dock.bottom <= innerHeight
        && document.documentElement.scrollWidth <= innerWidth;
    })).toBe(true);
  };
  await assertDock();
  await page.screenshot({animations:"disabled",path:path.join(capture,'employee-narrow-draft-dark.png')});
  await page.getByTestId('employee-conversation').getByTestId('artifact-chip').click();
  await expect(page.locator('.artifact-viewer')).toBeVisible();
  await expect(panel).toBeHidden();
  await page.screenshot({animations:"disabled",path:path.join(capture,'employee-narrow-preview-dark.png')});
  await page.getByTestId('rail-close-panel').click();
  await expect(dock.locator('textarea')).toHaveValue(/未提交的反馈/);
  await assertDock();

  await page.setViewportSize({width:1200,height:740});
  await page.evaluate(()=>document.documentElement.setAttribute('data-theme','light'));
  await page.getByTestId('employee-conversation').getByTestId('artifact-chip').click();
  await expect(page.locator('.artifact-viewer')).toBeVisible();
  await expect(panel).toBeHidden();
  await page.screenshot({animations:"disabled",path:path.join(capture,'employee-preview-light.png')});
  // A preview is part of the same resizable viewer, with the same return controls.
  await page.setViewportSize({width:1440,height:820});
  const handle = page.getByTestId('rail-resize-handle');
  await expect(handle).toBeVisible();
  const start = (await handle.boundingBox())!;
  await page.mouse.move(start.x + start.width / 2, 250);
  await page.mouse.down();
  await page.mouse.move(start.x - 120, 250, {steps:12});
  await page.mouse.up();
  const chosen = (await page.locator('.right-rail').boundingBox())!.width;
  await expect(page.locator('.artifact-viewer'),'after resize').toBeVisible();
  expect((await page.locator('.main-chat').boundingBox())!.width).toBeGreaterThanOrEqual(439);
  await expect(panel).toBeHidden();
  await page.getByTestId('rail-maximize-toggle').click();
  await expect(page.locator('.main-chat')).toBeHidden();
  await expect(page.locator('.artifact-viewer'),'while maximized').toBeVisible();
  await expect(page.locator('.sidebar')).toBeVisible();
  await expect.poll(()=>page.evaluate(()=>{
    const rail=document.querySelector('.right-rail')!.getBoundingClientRect();
    const room=document.querySelector('.main-workspace')!.getBoundingClientRect();
    return Math.abs(rail.left-room.left)<=2&&Math.abs(rail.width-room.width)<=2;
  })).toBe(true);
  await page.getByTestId('rail-maximize-toggle').click();
  await expect.poll(async()=>Math.abs((await page.locator('.right-rail').boundingBox())!.width-chosen)).toBeLessThan(2);
  await expect(page.locator('.artifact-viewer'),'after restore').toBeVisible();
  await page.setViewportSize({width:900,height:680});
  await expect(page.locator('.right-rail')).not.toHaveAttribute('aria-modal','true');
  await expect(page.locator('.sidebar')).toBeVisible();
  await expect(handle).toBeVisible();
  await expect.poll(async()=>Number(await handle.getAttribute('aria-valuemax'))-Number(await handle.getAttribute('aria-valuemin'))).toBeGreaterThanOrEqual(24);
  await expect(dock.locator('textarea')).toBeEditable();
  await assertDock();
  await expect.poll(()=>page.evaluate(()=>{
    const input=document.querySelector('.main-chat textarea') as HTMLTextAreaElement;
    const r=input.getBoundingClientRect(),rail=document.querySelector('.right-rail')!.getBoundingClientRect();
    return !input.closest('[inert]')&&r.right<=rail.left+1&&document.elementFromPoint(r.left+r.width/2,r.top+r.height/2)===input;
  })).toBe(true);
  await page.setViewportSize({width:1440,height:820});
  await expect(page.locator('.right-rail')).not.toHaveAttribute('aria-modal','true');
  await expect.poll(async()=>Math.abs((await page.locator('.right-rail').boundingBox())!.width-chosen)).toBeLessThan(2);
  await expect(page.locator('.artifact-viewer'),'after restore').toBeVisible();
  await expect(page.locator('.app')).not.toHaveClass(/nav-collapsed/);
  await page.keyboard.press('Meta+b');
  await expect(page.locator('.artifact-viewer'),'after sidebar toggle').toBeVisible();
  await expect(page.locator('.app')).toHaveClass(/nav-collapsed/);
  await page.keyboard.press('Meta+b');
  await expect(page.locator('.artifact-viewer'),'after sidebar toggle').toBeVisible();
  await expect(page.locator('.app')).not.toHaveClass(/nav-collapsed/);
  await page.getByTestId('rail-maximize-toggle').click();
  await page.getByTestId('rail-maximize-toggle').click();
  await expect(page.locator('.app')).not.toHaveClass(/nav-collapsed/);
  await page.screenshot({animations:"disabled",path:path.join(capture,'employee-preview-resized-restored-light.png')});
  await page.getByRole('button',{name:'返回工作文件',exact:true}).click();
  await expect(dock.locator('textarea')).toHaveValue(/未提交的反馈/);
  await openRailView(page,'browser');
  await expect(page.getByTestId('browser-address')).toBeVisible();
  await expect(handle).toBeVisible();
  await handle.press('Home');
  await expect.poll(async()=>Math.abs((await page.locator('.right-rail').boundingBox())!.width-Number(await handle.getAttribute('aria-valuemin')))).toBeLessThanOrEqual(2);
  await page.screenshot({animations:"disabled",path:path.join(capture,'employee-browser-min-width-light.png')});
  await page.getByTestId('rail-close-panel').click();
  // Opening a coordinator without its own session must not expose the worker's scanned files.
  if (await page.locator('.app.nav-collapsed').count()) await page.keyboard.press('Meta+b');
  await page.getByTestId('project-navigation').getByRole('button',{name:'项目负责人',exact:true}).click();
  await expect(page.getByTestId('employee-surface')).toHaveAttribute('data-member-id','lead');
  await expect(page.locator('.main-chat h1')).toHaveText('项目负责人');
  // The wide person-switch effect opens this overview after the new heading renders.
  // Wait for that state before testing manual toggles; reading false and then clicking
  // raced the effect and closed the panel that had just opened.
  await expect(panel).toBeVisible();
  const overviewToggle = page.getByTestId('hud-toggle');
  await overviewToggle.click();
  await expect(panel).toBeHidden();
  await overviewToggle.click();
  await expect(panel).toBeVisible();
  await expect(page.getByTestId('rail-door-artifacts-count')).toHaveText('1');
  await page.screenshot({animations:"disabled",path:path.join(capture,'coordinator-overview-light.png')});
  await page.getByTestId('rail-door-artifacts').click();
  await expect(page.locator('.artifact-list')).toContainText(file);
  await expect(page.locator('.artifact-list')).not.toContainText('原始会议记录');
  await page.getByTestId('artifact-row').click();
  await expect(page.getByRole('heading',{name:'秋季社区讲习日',exact:true})).toBeVisible();
  expect(reads).toEqual([`${projectId}#editor#conversation`,`${projectId}#editor#conversation`,sid]);
  await page.screenshot({animations:"disabled",path:path.join(capture,'coordinator-own-project-result-light.png')});
});
