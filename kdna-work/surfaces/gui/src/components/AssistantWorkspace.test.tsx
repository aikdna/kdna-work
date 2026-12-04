import {StrictMode,useState} from "react";
import {act,cleanup,fireEvent,render,screen,waitFor,within} from '@testing-library/react';
import {afterEach,describe,expect,it,vi} from 'vitest';
import {AssistantEntryState,AssistantSessionPanel,AssistantWorkspace} from './AssistantWorkspace';
import {AssistantWelcome} from './AssistantWelcome';
import {initI18n} from '../i18n';
import {getAssistantWorkspace,getSuperAssistantStatus,saveAssistantEntry,deleteAssistantEntry,type AssistantEntry,type SuperAssistantStatus} from '../api';
vi.mock('../api',()=>({
  AUTOMATIONS_CHANGED:'kdna:automations-changed',
  INBOX_CHANGED:'kdna:inbox-changed',
  WALL_CHANGED:'kdna:wall-changed',
  getAssistantWorkspace:vi.fn(),
  getSuperAssistantStatus:vi.fn(),
  saveAssistantEntry:vi.fn(),
  deleteAssistantEntry:vi.fn(),
}));
initI18n();
const defaultStatus:SuperAssistantStatus={
  ok:true,
  identity:{id:'sa-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',name:'小王',created_at:1,updated_at:1},
  local_mode:true,
  authenticated:true,
  machine:{hostname:'MacBook-Pro.local',os:'macOS',arch:'arm64'},
  model:{model:'gpt-5',label:'GPT-5',ready:true,has_key:true,connected_providers:['openai']},
  workspace:{current:'/synthetic/conversations/58759366-ef5',base_space:null},
  counts:{active_plans:1,assistant_memories:2,local_memories:3,active_automations:1,pending_inbox:0,active_projects:0,paired_devices:0},
  recent_activity:[{id:'s1',kind:'session',title:'整理周报草稿',status:'idle',updated_at:'2026-12-02T10:00:00Z'}],
};
afterEach(()=>{
  cleanup();
  localStorage.removeItem('kdna-assistant-card-open');
  Object.defineProperty(window,'innerWidth',{configurable:true,writable:true,value:1024});
  vi.clearAllMocks();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});
const entry:AssistantEntry={id:'one',kind:'plan',title:'课程分享',content:'带来源的提纲',status:'active',due_at:'2026-09-25T12:00:00Z',revision:'r1',created_at:1,updated_at:1};
describe('assistant entry states',()=>{
 it('shows account unavailability without offering a retry or mounting identity content',()=>{
  const retry=vi.fn();
  render(<AssistantEntryState name="助手" state="unavailable" onRetry={retry}><input aria-label="name form"/></AssistantEntryState>);
  expect(screen.getByRole('status').textContent).toBe('当前没有可用于超级助手的账号身份，此入口暂不可用。你仍可使用普通任务和项目员工。');
  expect(screen.queryByRole('button',{name:'重试'})).toBeNull();expect(screen.queryByRole('textbox')).toBeNull();expect(retry).not.toHaveBeenCalled();
 });
 it('renders caller naming content and retains its draft instead of swallowing it',()=>{
  const child=<input aria-label="name form" defaultValue="我的助手"/>;
  const {rerender}=render(<AssistantEntryState name="助手" state="needs-name" onRetry={()=>{}}>{child}</AssistantEntryState>);
  fireEvent.change(screen.getByRole('textbox',{name:'name form'}),{target:{value:'保留的名字'}});
  rerender(<AssistantEntryState name="助手" state="needs-name" onRetry={()=>{}}>{child}</AssistantEntryState>);
  expect((screen.getByRole('textbox',{name:'name form'}) as HTMLInputElement).value).toBe('保留的名字');
  expect(screen.queryByTestId('assistant-entry-state')).toBeNull();
 });
 it('keeps retryable failures distinct from pending loading and leaves task content reachable',()=>{
  const retry=vi.fn();const props={name:'助手',onRetry:retry};
  const {rerender}=render(<AssistantEntryState {...props} state="loading"/>);
  expect(screen.getByRole('status').textContent).toBe('加载中…');expect(screen.queryByRole('button')).toBeNull();
  rerender(<AssistantEntryState {...props} state="error"/>);
  expect(screen.getByRole('alert').textContent).toContain('暂时无法打开这段对话');
  fireEvent.click(screen.getByRole('button',{name:'重试'}));expect(retry).toHaveBeenCalledTimes(1);
  rerender(<AssistantEntryState {...props} state="error" task><button>原任务</button></AssistantEntryState>);
  expect(screen.getByRole('button',{name:'原任务'})).toBeTruthy();expect(screen.queryByRole('alert')).toBeNull();
 });
});
it('a failed read stays a retryable error rather than an empty list',async()=>{
 vi.mocked(getAssistantWorkspace).mockRejectedValueOnce(Error('offline')).mockResolvedValueOnce([entry]);
 render(<AssistantWorkspace scope="one"/>);
 await screen.findByRole('alert');expect(screen.queryByText('把值得跟进的事留在这里')).toBeNull();
 fireEvent.click(screen.getByRole('button',{name:'刷新'}));await screen.findByText('课程分享');
});
it('failed editing preserves draft, inactive tabs retain it, then save and delete persist',async()=>{
 vi.mocked(getAssistantWorkspace).mockResolvedValue([entry]);
 vi.mocked(saveAssistantEntry).mockRejectedValueOnce(Error('offline')).mockResolvedValueOnce({...entry,title:'新标题',revision:'r2'});
 vi.mocked(deleteAssistantEntry).mockResolvedValue();
 render(<StrictMode><AssistantWorkspace scope="one"/></StrictMode>);
 fireEvent.click(await screen.findByRole('button',{name:/课程分享/}));fireEvent.click(screen.getByRole('button',{name:'编辑'}));
 fireEvent.change(screen.getByLabelText('名称'),{target:{value:'新标题'}});fireEvent.click(screen.getByRole('button',{name:'保存'}));await screen.findByRole('alert');
 expect((screen.getByLabelText('名称') as HTMLInputElement).value).toBe('新标题');
 fireEvent.click(screen.getByRole('tab',{name:'记忆'}));fireEvent.click(screen.getByRole('tab',{name:/日程\/计划/}));
 expect((screen.getByLabelText('名称') as HTMLInputElement).value).toBe('新标题');
 fireEvent.click(screen.getByRole('button',{name:'保存'}));await screen.findByRole('heading',{name:'新标题'});
 fireEvent.click(screen.getByRole('button',{name:'删除'}));fireEvent.click(screen.getByRole('button',{name:'删除'}));
 await screen.findByText('把值得跟进的事留在这里');expect(deleteAssistantEntry).toHaveBeenCalledWith(expect.objectContaining({revision:'r2'}));
});
it('ended plans remain discoverable and no pending number is invented',async()=>{
 vi.mocked(getAssistantWorkspace).mockResolvedValue([{...entry,status:'completed'}]);
 render(<AssistantWorkspace scope="one"/>);await screen.findByText('把值得跟进的事留在这里');
 fireEvent.click(screen.getByRole('button',{name:'已结束'}));await screen.findByText('课程分享');
 fireEvent.click(screen.getByRole('tab',{name:'待回应'}));expect(screen.getByText('暂时没有需要你回应的事')).toBeTruthy();
});
it('old owner read completion is discarded after unmount',async()=>{
 let resolve!:(e:AssistantEntry[])=>void;
 vi.mocked(getAssistantWorkspace).mockReturnValueOnce(new Promise(r=>{resolve=r;})).mockResolvedValueOnce([]);
 const {rerender}=render(<AssistantWorkspace key="a" scope="a"/>);
 rerender(<AssistantWorkspace key="b" scope="b"/>);await screen.findByText('把值得跟进的事留在这里');
 resolve([entry]);await waitFor(()=>expect(screen.queryByText('课程分享')).toBeNull());
});
it('refreshing a sibling list keeps an in-progress edit mounted',async()=>{
 vi.mocked(getAssistantWorkspace).mockResolvedValue([entry]);
 render(<AssistantWorkspace scope="one"/>);
 fireEvent.click(await screen.findByRole('button',{name:/课程分享/}));fireEvent.click(screen.getByRole('button',{name:'编辑'}));
 fireEvent.change(screen.getByLabelText('名称'),{target:{value:'未保存的想法'}});
 fireEvent.click(screen.getByRole('tab',{name:'记忆'}));
 vi.mocked(getAssistantWorkspace).mockRejectedValueOnce(Error('offline'));
 fireEvent.click(screen.getByRole('button',{name:'刷新'}));await screen.findByRole('alert');
 fireEvent.click(screen.getByRole('tab',{name:/日程\/计划/}));
 expect((screen.getByLabelText('名称') as HTMLInputElement).value).toBe('未保存的想法');
});
it('a stale edit can compare the latest record without replacing its draft',async()=>{
 vi.mocked(getAssistantWorkspace).mockResolvedValueOnce([entry]).mockResolvedValueOnce([{...entry,title:'别处修改',revision:'r2'}]);
 vi.mocked(saveAssistantEntry).mockRejectedValueOnce(Error('entry_changed')).mockResolvedValueOnce({...entry,title:'我的草稿',revision:'r3'});
 render(<AssistantWorkspace scope="one"/>);
 fireEvent.click(await screen.findByRole('button',{name:/课程分享/}));fireEvent.click(screen.getByRole('button',{name:'编辑'}));
 fireEvent.change(screen.getByLabelText('名称'),{target:{value:'我的草稿'}});fireEvent.click(screen.getByRole('button',{name:'保存'}));
 fireEvent.click(await screen.findByRole('button',{name:'读取最新记录，保留草稿'}));await screen.findByText('别处修改');
 expect((screen.getByLabelText('名称') as HTMLInputElement).value).toBe('我的草稿');
 fireEvent.click(screen.getByRole('button',{name:'保存'}));await screen.findByRole('heading',{name:'我的草稿'});
 expect(saveAssistantEntry).toHaveBeenLastCalledWith(expect.objectContaining({title:'我的草稿'}),expect.objectContaining({revision:'r2'}));
});
it('needs-response failure is not empty and refreshing keeps the real question draft',async()=>{
 vi.mocked(getAssistantWorkspace).mockResolvedValue([]);
 const {InboxItemCard}=await import('./InboxItemCard');
 const responses=<InboxItemCard item={{id:'q1',session_id:'s1',kind:'question',title:'你想补充什么？',body:'',state:'pending',resolution:null,inbox:'default',created_at:'',resolved_at:null,allow_text:true}} onResolve={()=>{}} compact/>;
 const {rerender}=render(<AssistantWorkspace scope="one" responseCount={1} responses={responses}/>);
 fireEvent.click(screen.getByRole('tab',{name:'待回应 1'}));
 fireEvent.change(screen.getByRole('textbox'),{target:{value:'正在输入的回答'}});
 for(const state of ['loading','failed','ready'] as const){
  rerender(<AssistantWorkspace scope="one" responseCount={1} responseState={state} responses={responses}/>);
  expect((screen.getByRole('textbox') as HTMLInputElement).value).toBe('正在输入的回答');
  expect(screen.queryByText('暂时没有需要你回应的事')).toBeNull();
 }
});

function PanelHarness({scope="one",visible=true,railOpen=false,phoneReturnKey=0,onVisibility=()=>{},onConfigureModel=()=>{},model,models,modelLabels,modelLabel="GPT-5",onModelChange}:{scope?:string;visible?:boolean;railOpen?:boolean;phoneReturnKey?:number;onVisibility?:(visible:boolean)=>void;onConfigureModel?:()=>void;model?:string;models?:string[];modelLabels?:Record<string,string>;modelLabel?:string;onModelChange?:(next:string)=>void}) {
 const [actionsTarget,setActionsTarget]=useState<HTMLDivElement|null>(null);
 return <div data-testid="shared-main">
  <header className="session-head"><h1>共用会话标题</h1><div data-testid="shared-actions" ref={setActionsTarget}/></header>
  <div className="main-workspace" data-testid="shared-workspace">
   <div className="main-chat"><div className="main-chat-body">
    <div className="main-column" data-testid="conversation-column"><input aria-label="会话草稿" defaultValue="未发送的内容"/></div>
    <AssistantSessionPanel scope={scope} visible={visible} railOpen={railOpen} actionsTarget={actionsTarget}
     assistantName="小王" modelReady model={model} models={models} modelLabels={modelLabels} modelLabel={modelLabel}
     onModelChange={onModelChange} onConfigureModel={onConfigureModel}
     preferences={<label>配置草稿<input defaultValue="待保存配置"/></label>} responses={null} responseCount={0} responseState="ready"
     phoneReturnKey={phoneReturnKey} onPreferencesVisibilityChange={onVisibility}/>
   </div></div>
   <aside data-testid="shared-browser"><button>浏览区操作</button></aside>
  </div>
 </div>;
}

function panelGeometry(initialWidth=1000) {
 let width=initialWidth;
 const observers=new Set<()=>void>();
 vi.stubGlobal('ResizeObserver',class {
  private callback:()=>void;
  constructor(callback:()=>void){this.callback=callback;}
  observe(){observers.add(this.callback);}
  disconnect(){observers.delete(this.callback);}
 });
 vi.spyOn(HTMLElement.prototype,'getBoundingClientRect').mockImplementation(function(this:HTMLElement){
  const measured=this.classList.contains('main-chat')?width:320;
  return {x:0,y:0,left:0,top:0,right:measured,bottom:100,width:measured,height:100,toJSON(){}} as DOMRect;
 });
 vi.spyOn(HTMLElement.prototype,'getClientRects').mockImplementation(function(this:HTMLElement){
  return (this.closest('[hidden]')?[]:[this.getBoundingClientRect()]) as unknown as DOMRectList;
 });
 return {resize:async(next:number)=>{width=next;await act(async()=>{for(const observe of observers)observe();});}};
}

it('the session panel uses the shared body and header without wrapping the conversation or browser',async()=>{
 panelGeometry();vi.mocked(getAssistantWorkspace).mockResolvedValue([]);vi.mocked(getSuperAssistantStatus).mockResolvedValue(defaultStatus);
 const {container}=render(<PanelHarness/>);
 const actions=screen.getByTestId('shared-actions');
 expect(within(actions).getByTestId('assistant-card-toggle')).toBeTruthy();
 expect(within(actions).getByTestId('assistant-more')).toBeTruthy();
 expect(screen.queryByTestId('assistant-rail')).toBeNull();
 expect(container.querySelector('.page-shell, .assistant-conversation, .assistant-conversation-canvas')).toBeNull();
 fireEvent.click(screen.getByTestId('assistant-card-toggle'));
 await screen.findByTestId('assistant-status-card');
 fireEvent.click(screen.getByTestId('assistant-nav-plans'));
 await screen.findByText('把值得跟进的事留在这里');
 const panel=container.querySelector('.assistant-session-panel')!;
 expect(panel.parentElement).toBe(screen.getByTestId('conversation-column').parentElement);
 expect(panel.contains(screen.getByTestId('shared-browser'))).toBe(false);
 expect(screen.queryByRole('dialog')).toBeNull();
 expect(screen.getAllByRole('heading',{level:1})).toHaveLength(1);
 expect(screen.getByTestId('conversation-column').inert).not.toBe(true);
 expect(screen.getByTestId('shared-browser').inert).not.toBe(true);
});

it('defaults closed on desktop widths and opens live local status when clicking the person button',async()=>{
 Object.defineProperty(window,'innerWidth',{configurable:true,writable:true,value:1280});
 panelGeometry(1100);vi.mocked(getAssistantWorkspace).mockResolvedValue([]);vi.mocked(getSuperAssistantStatus).mockResolvedValue(defaultStatus);
 const onConfigureModel=vi.fn();
 const {container,unmount}=render(<PanelHarness onConfigureModel={onConfigureModel}/>);
 const panel=container.querySelector<HTMLElement>('.assistant-session-panel')!;
 expect(panel.hidden).toBe(true);
 fireEvent.click(screen.getByTestId('assistant-card-toggle'));
 expect(panel.hidden).toBe(false);
 await screen.findByText('MacBook-Pro.local');
 expect(screen.getByTestId('assistant-machine-block').textContent).not.toContain('58759366-ef5');
 expect(screen.getByTestId('assistant-status-pill').textContent).toContain('本机待命');
 expect(screen.getByTestId('assistant-card-model').textContent).toContain('GPT-5');
 expect(screen.getByTestId('assistant-recent-activity').textContent).toContain('整理周报草稿');
 fireEvent.click(screen.getByTestId('assistant-card-model'));
 expect(onConfigureModel).toHaveBeenCalledTimes(1);
 fireEvent.click(screen.getByTestId('assistant-nav-memories'));
 await screen.findByTestId('assistant-card-back');
 fireEvent.click(screen.getByTestId('assistant-card-back'));
 expect(screen.getByTestId('assistant-machine-block')).toBeTruthy();
 fireEvent.click(screen.getByRole('button',{name:'关闭'}));
 expect(panel.hidden).toBe(true);
 unmount();
 const second=render(<PanelHarness/>);
 expect(second.container.querySelector<HTMLElement>('.assistant-session-panel')!.hidden).toBe(true);
});

it('switches models inline inside the right status card without jumping to Settings',async()=>{
 Object.defineProperty(window,'innerWidth',{configurable:true,writable:true,value:1280});
 panelGeometry(1100);vi.mocked(getAssistantWorkspace).mockResolvedValue([]);vi.mocked(getSuperAssistantStatus).mockResolvedValue(defaultStatus);
 const onConfigureModel=vi.fn(), onModelChange=vi.fn();
 render(
  <PanelHarness
   model="deepseek:v4-flash"
   models={["deepseek:v4-flash","deepseek:v4-pro"]}
   modelLabels={{"deepseek:v4-flash":"DeepSeek V4 Flash · DeepSeek","deepseek:v4-pro":"DeepSeek V4 Pro · DeepSeek"}}
   modelLabel="DeepSeek V4 Flash · DeepSeek"
   onModelChange={onModelChange}
   onConfigureModel={onConfigureModel}
  />
 );
 fireEvent.click(screen.getByTestId('assistant-card-toggle'));
 const row=screen.getByTestId('assistant-card-model');
 expect(row.textContent).toContain('DeepSeek V4 Flash');
 expect(row.textContent).not.toContain('· DeepSeek');
 fireEvent.click(row);
 expect(onConfigureModel).not.toHaveBeenCalled();
 const picker=screen.getByTestId('assistant-model-picker');
 expect(picker.textContent).toContain('DeepSeek V4 Pro');
 expect(picker.textContent).not.toContain('· DeepSeek');
 fireEvent.keyDown(picker,{key:'Escape'});
 expect(screen.queryByTestId('assistant-model-picker')).toBeNull();
 expect(document.activeElement).toBe(row);
 fireEvent.click(row);
 fireEvent.click(screen.getByTestId('assistant-model-opt-deepseek:v4-pro'));
 expect(onModelChange).toHaveBeenCalledWith('deepseek:v4-pro');
 expect(onConfigureModel).not.toHaveBeenCalled();
 fireEvent.click(row);
 fireEvent.click(screen.getByTestId('assistant-card-manage-models'));
 expect(onConfigureModel).toHaveBeenCalledTimes(1);
});

it('AssistantWelcome renders greeting and model nudge when unconfigured',()=>{
 const onConfigureModel=vi.fn();
 const {rerender}=render(<AssistantWelcome name="小王" modelReady={false} onConfigureModel={onConfigureModel}/>);
 expect(screen.getByRole('heading',{name:'你好，我是 小王'})).toBeTruthy();
 fireEvent.click(screen.getByTestId('assistant-welcome-model-nudge'));
 expect(onConfigureModel).toHaveBeenCalledTimes(1);
 rerender(<AssistantWelcome name="小王" modelReady onConfigureModel={onConfigureModel}/>);
 expect(screen.queryByTestId('assistant-welcome-model-nudge')).toBeNull();
});

it('narrowing closes the overview first; an explicit reopen is an auxiliary dialog and retains both drafts',async()=>{
 const geometry=panelGeometry();vi.mocked(getAssistantWorkspace).mockResolvedValue([entry]);vi.mocked(getSuperAssistantStatus).mockResolvedValue(defaultStatus);
 const {container}=render(<StrictMode><PanelHarness/></StrictMode>);
 fireEvent.click(screen.getByTestId('assistant-card-toggle'));
 fireEvent.click(screen.getByTestId('assistant-nav-plans'));
 fireEvent.click(await screen.findByRole('button',{name:/课程分享/}));fireEvent.click(screen.getByRole('button',{name:'编辑'}));
 fireEvent.change(screen.getByLabelText('名称'),{target:{value:'面板中的未保存修改'}});
 await geometry.resize(700);
 const panel=container.querySelector<HTMLElement>('.assistant-session-panel')!;
 expect(panel.hidden).toBe(true);expect(screen.queryByRole('dialog')).toBeNull();
 expect(screen.getByTestId('shared-browser').inert).not.toBe(true);
 fireEvent.click(screen.getByTestId('assistant-card-toggle'));
 const dialog=screen.getByRole('dialog');
 expect(dialog.getAttribute('aria-modal')).toBe('true');
 expect(dialog.contains(document.activeElement)).toBe(true);
 expect(screen.getByTestId('conversation-column').inert).toBe(true);
 // Only the real auxiliary dialog owns inert. There is no wrapper that disables
 // the main workspace merely because the assistant or shared browser is visible.
 expect(screen.getByTestId('shared-workspace').inert).not.toBe(true);
 fireEvent.click(screen.getByTestId('assistant-nav-plans'));
 expect((screen.getByLabelText('名称') as HTMLInputElement).value).toBe('面板中的未保存修改');
 fireEvent.keyDown(document.activeElement!,{key:'Escape'});
 await waitFor(()=>expect(screen.queryByRole('dialog')).toBeNull());
 expect(document.activeElement).toBe(screen.getByTestId('assistant-card-toggle'));
 expect(screen.getByTestId('conversation-column').inert).not.toBe(true);
 expect(screen.getByTestId('shared-browser').inert).not.toBe(true);
 expect((screen.getByLabelText('会话草稿') as HTMLInputElement).value).toBe('未发送的内容');
 fireEvent.click(screen.getByTestId('assistant-card-toggle'));
 fireEvent.click(screen.getByTestId('assistant-nav-plans'));
 expect((screen.getByLabelText('名称') as HTMLInputElement).value).toBe('面板中的未保存修改');
});

it('opening the shared browser yields space once and never reopens the panel on close',async()=>{
 panelGeometry();vi.mocked(getAssistantWorkspace).mockResolvedValue([]);vi.mocked(getSuperAssistantStatus).mockResolvedValue(defaultStatus);
 const {container,rerender}=render(<PanelHarness/>);
 fireEvent.click(screen.getByTestId('assistant-card-toggle'));
 await screen.findByTestId('assistant-status-card');
 const panel=container.querySelector<HTMLElement>('.assistant-session-panel')!;
 rerender(<PanelHarness railOpen/>);expect(panel.hidden).toBe(true);
 expect(screen.queryByRole('dialog')).toBeNull();expect(screen.getByTestId('shared-browser').inert).not.toBe(true);
 fireEvent.click(screen.getByTestId('assistant-card-toggle'));expect(panel.hidden).toBe(false);
 rerender(<PanelHarness railOpen/>);expect(panel.hidden).toBe(false);
 fireEvent.click(screen.getByRole('button',{name:'关闭'}));expect(panel.hidden).toBe(true);
 rerender(<PanelHarness/>);expect(panel.hidden).toBe(true);
});

it('returning to a wide body releases modal focus and preserves the already opened panel',async()=>{
 const geometry=panelGeometry(700);vi.mocked(getAssistantWorkspace).mockResolvedValue([]);vi.mocked(getSuperAssistantStatus).mockResolvedValue(defaultStatus);
 const {container}=render(<PanelHarness/>);
 fireEvent.click(screen.getByTestId('assistant-card-toggle'));await screen.findByRole('dialog');
 await geometry.resize(1100);
 expect(screen.queryByRole('dialog')).toBeNull();
 expect(container.querySelector<HTMLElement>('.assistant-session-panel')!.hidden).toBe(false);
 expect(screen.getByTestId('conversation-column').inert).not.toBe(true);
 expect(screen.getByTestId('shared-browser').inert).not.toBe(true);
 screen.getByLabelText('会话草稿').focus();expect(document.activeElement).toBe(screen.getByLabelText('会话草稿'));
});

it('hiding the assistant removes its header actions while retaining preferences and their visibility contract',async()=>{
 panelGeometry();vi.mocked(getAssistantWorkspace).mockResolvedValue([]);vi.mocked(getSuperAssistantStatus).mockResolvedValue(defaultStatus);
 const onVisibility=vi.fn();
 const {rerender}=render(<PanelHarness onVisibility={onVisibility}/>);
 fireEvent.click(screen.getByTestId('assistant-more'));
 fireEvent.change(screen.getByLabelText('配置草稿'),{target:{value:'仍未保存'}});
 await waitFor(()=>expect(onVisibility).toHaveBeenLastCalledWith(true));
 rerender(<PanelHarness visible={false} onVisibility={onVisibility}/>);
 expect(screen.queryByTestId('assistant-more')).toBeNull();expect(onVisibility).toHaveBeenLastCalledWith(false);
 rerender(<PanelHarness onVisibility={onVisibility}/>);
 expect((screen.getByLabelText('配置草稿') as HTMLInputElement).value).toBe('仍未保存');
 fireEvent.click(screen.getByRole('button',{name:'关闭'}));
 expect(onVisibility).toHaveBeenLastCalledWith(false);
 rerender(<PanelHarness phoneReturnKey={1} onVisibility={onVisibility}/>);
 expect(screen.getByTestId('assistant-more').getAttribute('aria-expanded')).toBe('true');
 expect((screen.getByLabelText('配置草稿') as HTMLInputElement).value).toBe('仍未保存');
 expect(onVisibility).toHaveBeenLastCalledWith(true);
});

it('a new assistant scope resets its panel without accepting the previous scope response',async()=>{
 panelGeometry();let resolve!:(rows:AssistantEntry[])=>void;
 vi.mocked(getAssistantWorkspace).mockReturnValueOnce(new Promise(done=>{resolve=done;})).mockResolvedValueOnce([]);
 vi.mocked(getSuperAssistantStatus).mockResolvedValue(defaultStatus);
 const {rerender}=render(<PanelHarness scope="a"/>);
 fireEvent.click(screen.getByTestId('assistant-more'));
 fireEvent.change(screen.getByLabelText('配置草稿'),{target:{value:'A的配置草稿'}});
 rerender(<PanelHarness scope="b"/>);
 expect(screen.getByTestId('assistant-more').getAttribute('aria-expanded')).toBe('false');
 fireEvent.click(screen.getByTestId('assistant-nav-plans'));
 await screen.findByText('把值得跟进的事留在这里');
 await act(async()=>resolve([entry]));expect(screen.queryByText('课程分享')).toBeNull();
 fireEvent.click(screen.getByTestId('assistant-more'));
 expect((screen.getByLabelText('配置草稿') as HTMLInputElement).value).toBe('待保存配置');
});

describe('wide auxiliary Escape ownership',()=>{
 it.each(['header','conversation','document'] as const)('closes from %s and returns to its visible trigger without changing the draft',async(origin)=>{
  panelGeometry();vi.mocked(getAssistantWorkspace).mockResolvedValue([]);vi.mocked(getSuperAssistantStatus).mockResolvedValue(defaultStatus);
  const {container}=render(<PanelHarness/>);
  const trigger=screen.getByTestId('assistant-card-toggle');fireEvent.click(trigger);
  await screen.findByTestId('assistant-status-card');
  const draft=screen.getByLabelText('会话草稿');
  fireEvent.change(draft,{target:{value:'Esc不得发送或清空的草稿'}});
  if(origin==='conversation')draft.focus();
  if(origin==='document')(document.activeElement as HTMLElement).blur();
  fireEvent.keyDown(origin==='document'?document:origin==='header'?trigger:draft,{key:'Escape'});
  expect(container.querySelector<HTMLElement>('.assistant-session-panel')!.hidden).toBe(true);
  expect(document.activeElement).toBe(trigger);
  expect((draft as HTMLInputElement).value).toBe('Esc不得发送或清空的草稿');
 });

 it('yields to a visible menu or dialog, even when that layer closes before the document handler',async()=>{
  panelGeometry();vi.mocked(getAssistantWorkspace).mockResolvedValue([]);vi.mocked(getSuperAssistantStatus).mockResolvedValue(defaultStatus);
  let child:HTMLElement|null=null;
  const removeChild=(event:KeyboardEvent)=>{if(event.key==='Escape')child?.remove();};
  // Register before opening the panel so this handler runs first in the bubble phase.
  document.addEventListener('keydown',removeChild);
  try{
   const {container}=render(<PanelHarness/>);
   fireEvent.click(screen.getByTestId('assistant-card-toggle'));
   await screen.findByTestId('assistant-status-card');
   const panel=container.querySelector<HTMLElement>('.assistant-session-panel')!;
   for(const role of ['menu','dialog']){
    child=document.createElement('div');child.setAttribute('role',role);
    if(role==='dialog')child.setAttribute('aria-modal','true');
    document.body.append(child);
    fireEvent.keyDown(document,{key:'Escape'});
    expect(child.isConnected).toBe(false);expect(panel.hidden).toBe(false);
   }
   child=document.createElement('div');child.setAttribute('role','menu');child.hidden=true;document.body.append(child);
   fireEvent.keyDown(document,{key:'Escape'});
   expect(panel.hidden).toBe(true);
  }finally{child?.remove();document.removeEventListener('keydown',removeChild);}
 });

 it('does not consume handled, composing, foreign-view or hidden-panel Escape events',async()=>{
  panelGeometry();vi.mocked(getAssistantWorkspace).mockResolvedValue([]);vi.mocked(getSuperAssistantStatus).mockResolvedValue(defaultStatus);
  const {container,rerender}=render(<PanelHarness/>);
  fireEvent.click(screen.getByTestId('assistant-card-toggle'));await screen.findByTestId('assistant-status-card');
  const panel=container.querySelector<HTMLElement>('.assistant-session-panel')!;
  const handled=new KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true});handled.preventDefault();
  fireEvent(document,handled);expect(panel.hidden).toBe(false);
  const composing=new KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true,isComposing:true});
  fireEvent(document,composing);expect(panel.hidden).toBe(false);expect(composing.defaultPrevented).toBe(false);
  const browser=screen.getByRole('button',{name:'浏览区操作'});browser.focus();
  const foreign=new KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true});
  fireEvent(browser,foreign);expect(panel.hidden).toBe(false);expect(foreign.defaultPrevented).toBe(false);
  rerender(<PanelHarness visible={false}/>);
  const hidden=new KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true});
  fireEvent(document,hidden);expect(hidden.defaultPrevented).toBe(false);expect(document.activeElement).toBe(browser);
 });
});
