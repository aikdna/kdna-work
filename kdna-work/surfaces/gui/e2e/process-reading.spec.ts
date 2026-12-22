import {expect} from '@playwright/test';
import {SETTINGS,test} from './fixtures';
import {readFileSync} from 'node:fs';

for (const view of [{width:1280,height:820,theme:'light'},{width:760,height:760,theme:'dark'}]) {
  test(`process reading stays truthful, ordered and accessible at ${view.width} / ${view.theme}`,async({page},testInfo)=>{
    await page.setViewportSize({width:view.width,height:view.height});
    await page.addInitScript(theme=>localStorage.setItem('openwork-theme',theme),view.theme);
    let emit:((type:string,data?:Record<string,unknown>)=>void)|undefined;
    await page.routeWebSocket(/\/ws\/session\//,ws=>{
      const sid=new URL(ws.url()).pathname.split('/').pop()!;
      const send=(type:string,data:Record<string,unknown>={})=>ws.send(JSON.stringify({type,data}));
      emit=send;
      send('ready',{session_id:sid,mode:'interactive'});
      ws.onMessage(raw=>{
        const message=JSON.parse(String(raw));
        if(message.type!=='user_message')return;
        send('user_message_accepted',{session_id:sid,client_message_id:message.client_message_id});
        send('turn_start',{input:message.text,client_message_id:message.client_message_id});
        send('assistant_message',{text:'I will check the source notes before updating the draft.'});
        send('tool_proposed',{name:'read_file',arguments:{path:'source-notes.md'},tool_call_id:'read-notes'});
      });
    });
    await page.goto('/');
    await page.getByText('Draft the launch note',{exact:true}).first().click();
    const input=page.getByTestId("composer-wrap").getByRole("textbox");
    await input.fill('Check the notes and keep the original draft.');
    await input.press('Enter');
    // Live Work state is presented as the compact turn-progress overview; the narration and
    // operation rows stay available inside its disclosure (5ec534a task-progress redesign).
    const progress=page.getByTestId('turn-progress');
    await expect(progress).toBeVisible();
    await expect(progress.getByRole('status')).toContainText('Proposed · Read file');
    await page.getByTestId('turn-progress-toggle').click();
    const progressDetails=page.locator('.turn-progress-details');
    await expect(progressDetails).toContainText('I will check the source notes before updating the draft.');
    const first=progressDetails.getByTestId('turn-process-step').first();
    await expect(first.locator(':scope > summary')).toContainText('I will check the source notes before updating the draft.');
    emit!('tool_started',{name:'read_file',tool_call_id:'read-notes'});
    await expect(progress.getByRole('status')).not.toContainText('Proposed');
    await expect(progress.getByRole('status')).toContainText('Read file');
    if (await first.getAttribute('open') === null) await first.locator(':scope > summary').click();
    await expect(progressDetails).toContainText('Read file');
    await expect(progressDetails).toContainText('Running');
    // The live overview is public/summary-only: raw tool paths and operation details stay out
    // until the completed-turn process is expanded after the turn ends.
    await expect(progressDetails).not.toContainText('source-notes.md');
    emit!('tool_finished',{name:'read_file',tool_call_id:'read-notes',status:'ok',result_preview:'18 attendees; October 16.'});
    emit!('assistant_message',{text:'The notes are readable. I will check whether an earlier draft already exists.'});
    emit!('tool_proposed',{name:'run_shell',arguments:{description:'Check the earlier draft',command:'private-command-sentinel --verbose'},tool_call_id:'check-draft'});
    emit!('tool_started',{name:'run_shell',tool_call_id:'check-draft'});
    emit!('tool_finished',{name:'run_shell',tool_call_id:'check-draft',status:'error',result_preview:'No matching file'});
    emit!('assistant_message',{text:'I could read the notes, but the earlier draft was not found.'});
    emit!('turn_done');
    await expect(page.getByTestId('assistant-answer')).toHaveText(/earlier draft was not found/);
    const process=page.getByTestId('completed-turn-process');
    await expect(process).not.toHaveAttribute('open','');
    await expect(page.getByTestId('message-completed')).toBeVisible();
    await expect(page.getByTestId('turn-narration')).toHaveCount(0);
    await expect(page.locator('.msg-avatar,.msg-author')).toHaveCount(0);
    await expect(page.locator('.main-scroll')).not.toContainText('private-command-sentinel');
    await process.locator(':scope > summary').click();
    await expect(page.getByTestId('turn-process-step')).toHaveCount(2);
    await expect(page.getByTestId('turn-step')).toHaveCount(0);
    await page.getByTestId('turn-process-step').last().locator('summary').click();
    await expect(page.getByTestId('turn-step')).toContainText('Failed');
    const commandDetails=page.getByRole('button',{name:/^(View|Hide) operation details: Run command · Check the earlier draft$/});
    await commandDetails.focus();
    await commandDetails.press('Enter');
    await expect(commandDetails).toHaveAttribute('aria-expanded','true');
    await expect(page.locator('.operation-details')).toContainText('private-command-sentinel --verbose');
    await expect(page.locator('.operation-details')).toContainText('No matching file');
    expect(await page.locator('.main-scroll').evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBe(true);
    await page.screenshot({path:testInfo.outputPath('process-expanded.png'),fullPage:false});
    await commandDetails.click();
    await process.locator(':scope > summary').click();
    await page.screenshot({path:testInfo.outputPath('process-folded.png'),fullPage:false});
  });
}

test.describe('narrow Word conversation', () => {
test.use({hasTouch:true});
test('a saved Word turn keeps its final response, exact delivery and two levels of process at narrow width', async ({page}, info) => {
  const sample: {
    path: string; prompt: string; plan: string; write: string; verify: string;
    answer: string; paragraphs: [string, string]; model?: string;
  } = process.env.KDNA_WORD_TURN_REPLAY ? JSON.parse(readFileSync(process.env.KDNA_WORD_TURN_REPLAY,'utf8')) : {
    path: 'memo.docx', prompt: '生成一份 Word 会议说明。', plan: '我会先查找 Word 文档工具。',
    write: '我会生成 Word 文件。', verify: '我会读取并核对 Word 正文。',
    answer: '已生成并核对 `memo.docx`。\n\n- **标题** 会议说明\n- **正文** 请带上记录。',
    paragraphs: ['会议说明','请带上记录。'],
  };
  await page.setViewportSize({width:760,height:760});
  await page.addInitScript(()=>{
    localStorage.setItem('openwork-language','zh');
    localStorage.setItem('openwork-theme','dark');
    localStorage.setItem('coworker:nav-collapsed:v1','1');
  });
  const session='pinned-cowork-1';
  const reply='c'.repeat(32);
  const model=sample.model ?? SETTINGS.model;
  await page.route('**/v1/settings', route=>route.fulfill({json:{...SETTINGS,model,models:[model]}}));
  await page.route(/\/v1\/sessions(?:\?.*)?$/, route=>route.fulfill({json:{sessions:[{
    session_id:session,title:sample.prompt,workspace:'/tmp/work-fixture/Workspace',model,agent:'cowork',mode:'interactive',
    updated_at:'2026-01-01 00:00:00',messages:12,pinned:true,archived:false,attention:0,liveness:'idle',subscriptions:[],
  }]}}));
  const assistant=(content:string, id:string, name:string, args:object)=>({
    role:'assistant', content, tool_calls:[{id,function:{name,arguments:JSON.stringify(args)}}],
  });
  const tool=(id:string, content:string, extra:object={})=>({
    role:'tool', tool_call_id:id, content, _display:{tool_status:'ok'}, ...extra,
  });
  await page.route(`**/v1/sessions/${session}/messages`, route=>route.fulfill({json:{messages:[
    {role:'user',content:sample.prompt},
    assistant(sample.plan,'plan','todo_write',{todos:[{content:sample.write,status:'pending'},{content:sample.verify,status:'pending'}]}),
    tool('plan','Plan saved'),
    assistant('','find','search_tools',{query:'Word'}),
    tool('find','office_document'),
    assistant(sample.write,'write','office_document',{action:'create_docx',path:sample.path}),
    tool('write',sample.path,{artifact_reply_id:reply,artifact_paths:[sample.path]}),
    assistant(sample.verify,'verify','office_document',{action:'read_docx',path:sample.path}),
    tool('verify',sample.paragraphs.join('\n')),
    assistant('','done','todo_write',{todos:[{content:sample.write,status:'done'},{content:sample.verify,status:'done'}]}),
    tool('done','Plan updated'),
    {role:'assistant',content:sample.answer},
  ]}}));
  await page.route(`**/v1/sessions/${session}/artifacts/read?**`, route=>route.fulfill({json:{
    ok:true,path:sample.path,kind:'office',historical:true,
  }}));
  const previewReads: URLSearchParams[]=[];
  await page.route('**/v1/files/office-preview?**', route=>{
    previewReads.push(new URL(route.request().url()).searchParams);
    return route.fulfill({json:{ok:true,kind:'docx',filename:sample.path,historical:true,truncated:false,
      stats:{paragraphs:2,tables:0,characters:sample.paragraphs.join('').length},
      blocks:sample.paragraphs.map((text,index)=>index===0 ? {type:'heading',level:1,text} : {type:'paragraph',text}),
    }});
  });
  await page.goto('/');
  const answer=page.getByTestId('assistant-answer');
  const processLog=page.getByTestId('completed-turn-process');
  const summary=processLog.locator(':scope > summary');
  const artifact=page.getByTestId('artifact-chip');
  const actions=page.getByTestId('message-actions');
  await expect(answer).toHaveCount(1);
  await expect(answer).toContainText(sample.paragraphs[1]);
  await expect(artifact).toHaveCount(1);
  await expect(artifact).toBeVisible();
  await expect(artifact).toHaveAttribute('title',sample.path);
  await expect(summary).toHaveText('本轮过程');
  await expect(page.getByTestId('turn-progress')).toHaveCount(0);
  await expect(page.getByTestId('turn-process-step')).toHaveCount(0);
  await expect(page.getByTestId('bubble-quote')).toBeHidden();
  await page.screenshot({path:info.outputPath('01-closed.png'),animations:'disabled'});

  await summary.focus();
  await summary.press('Enter');
  const steps=page.getByTestId('turn-process-step');
  await expect(steps.locator(':scope > summary')).toHaveText([sample.plan,sample.write,sample.verify]);
  await expect(page.getByTestId('turn-step')).toHaveCount(0);
  await page.screenshot({path:info.outputPath('02-steps.png'),animations:'disabled'});

  const write=steps.nth(1);
  await write.locator(':scope > summary').press('Enter');
  const writeDetails=write.locator(':scope > .stepgroup-body');
  await expect(writeDetails.getByText(sample.write,{exact:true})).toBeHidden();
  await expect(writeDetails.getByTestId('turn-step')).toContainText(`写入文件 · ${sample.path}`);
  await page.screenshot({path:info.outputPath('03-write-operations.png'),animations:'disabled'});
  await write.locator(':scope > summary').press('Enter');

  const verify=steps.last().locator(':scope > summary');
  await verify.focus();
  await verify.press('Space');
  await expect(page.getByTestId('turn-step').first()).toContainText(`读取文件 · ${sample.path}`);
  await expect(page.getByTestId('turn-step').first()).toContainText('已完成');
  expect(await page.locator('.main-scroll').evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBe(true);
  await page.screenshot({path:info.outputPath('03-operations.png'),animations:'disabled'});

  await summary.click();
  const menu=actions.locator('summary');
  await menu.focus();
  await menu.press('Enter');
  await expect(page.getByTestId('bubble-quote')).toBeVisible();
  await page.getByTestId('bubble-quote').press('Escape');
  await expect(menu).toBeFocused();
  await expect(page.getByTestId('bubble-quote')).toBeHidden();
  await menu.tap();
  await page.getByTestId('bubble-quote').tap();
  await expect(page.getByTestId('composer-wrap').getByRole('textbox')).toHaveValue(/> /);
  await page.getByTestId('composer-wrap').getByRole('textbox').clear();

  await artifact.click();
  const preview=page.getByTestId('office-docx-preview');
  await expect(preview).toContainText(sample.paragraphs[0]);
  await expect(preview).toContainText(sample.paragraphs[1]);
  expect(previewReads.some(query=>query.get('path')===sample.path && query.get('session_id')===session && query.get('reply_id')===reply)).toBe(true);
  await page.screenshot({path:info.outputPath('04-word-preview.png'),animations:'disabled'});
});
});

test('expanded steps preserve clipped, multiline and formatted narration and its evidence', async ({page}) => {
  await page.setViewportSize({width:634,height:900});
  await page.addInitScript(()=>localStorage.setItem('coworker:nav-collapsed:v1','1'));
  const clipped=`${'核对所有条目及原始材料并标注对应的出处。'.repeat(9)}末尾的出处也须查明。`;
  const source='读到可核对的来源。';
  await page.route('**/v1/sessions/pinned-cowork-1/messages', route=>route.fulfill({json:{messages:[
    {role:'user',content:'核对项目材料。'},
    {role:'assistant',content:source,read_trace:{mode:'custom',assets:[{
      asset_id:'asset:guide',asset_version:'1.0.0',title:'核对指南',
      read_judgment_ids:['judgment:source'],cited_judgment_ids:['judgment:source'],
    }]}},
    {role:'assistant',content:clipped},
    {role:'assistant',content:'第一行。\n\n保留第二行。'},
    {role:'assistant',content:'参阅[原文](https://example.invalid/source)，保留**加粗文本**。'},
    {role:'assistant',content:'材料已核对。'},
  ]}}));
  await page.goto('/');
  await page.getByTestId('completed-turn-process').locator(':scope > summary').click();
  const steps=page.getByTestId('turn-process-step');
  await expect(steps).toHaveCount(4);
  for (const step of await steps.all()) await step.locator(':scope > summary').click();
  const details=steps.locator(':scope > .stepgroup-body');
  await expect(details.nth(0).getByText(source,{exact:true})).toBeHidden();
  await expect(details.nth(0).getByTestId('read-trace-citation-card')).toBeVisible();
  expect(await steps.nth(1).locator('.stepgroup-title').evaluate(label=>label.scrollHeight>label.clientHeight)).toBe(true);
  await expect(details.nth(1).getByText(clipped,{exact:true})).toBeVisible();
  await expect(details.nth(2).getByText('保留第二行。',{exact:true})).toBeVisible();
  await expect(details.nth(3).getByRole('link',{name:'原文'})).toHaveAttribute('href','https://example.invalid/source');
  await expect(details.nth(3).locator('strong')).toHaveText('加粗文本');
});
