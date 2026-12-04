import {expect} from '@playwright/test';
import {test} from './fixtures';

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
    await expect(page.getByTestId('turn-narration')).toHaveText('I will check the source notes before updating the draft.');
    const first=page.locator('summary.stepgroup-head').first();
    await expect(first).toContainText('Proposed');
    await expect(first.locator('.spinner')).toHaveCount(0);
    emit!('tool_started',{name:'read_file',tool_call_id:'read-notes'});
    await expect(first.locator('.spinner')).toHaveCount(1);
    await first.click();
    const readDetails=page.getByRole('button',{name:/^(View|Hide) operation details: Read file · source-notes\.md$/});
    await readDetails.focus();
    await readDetails.press('Enter');
    await expect(readDetails).toHaveAttribute('aria-expanded','true');
    await expect(page.locator('.operation-details')).toContainText('source-notes.md');
    await readDetails.press('Enter');
    emit!('tool_finished',{name:'read_file',tool_call_id:'read-notes',status:'ok',result_preview:'18 attendees; October 16.'});
    emit!('assistant_message',{text:'The notes are readable. I will check whether an earlier draft already exists.'});
    emit!('tool_proposed',{name:'run_shell',arguments:{description:'Check the earlier draft',command:'private-command-sentinel --verbose'},tool_call_id:'check-draft'});
    emit!('tool_started',{name:'run_shell',tool_call_id:'check-draft'});
    emit!('tool_finished',{name:'run_shell',tool_call_id:'check-draft',status:'error',result_preview:'No matching file'});
    emit!('assistant_message',{text:'I could read the notes, but the earlier draft was not found.'});
    emit!('turn_done');
    await expect(page.getByTestId('assistant-answer')).toHaveText(/earlier draft was not found/);
    await expect(page.locator('summary.stepgroup-head').last()).toContainText('Failed');
    await expect(page.getByTestId('turn-narration')).toHaveCount(2);
    await expect(page.locator('.msg-avatar,.msg-author')).toHaveCount(0);
    await expect(page.locator('.main-scroll')).not.toContainText('private-command-sentinel');
    await page.locator('summary.stepgroup-head').last().click();
    const commandDetails=page.getByRole('button',{name:/^(View|Hide) operation details: Run command · Check the earlier draft$/});
    await commandDetails.click();
    await expect(page.locator('.operation-details')).toContainText('private-command-sentinel --verbose');
    await expect(page.locator('.operation-details')).toContainText('No matching file');
    expect(await page.locator('.main-scroll').evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBe(true);
    await page.screenshot({path:testInfo.outputPath('process-expanded.png'),fullPage:false});
    await commandDetails.click();
    await page.locator('summary.stepgroup-head').last().click();
    await page.screenshot({path:testInfo.outputPath('process-folded.png'),fullPage:false});
  });
}
