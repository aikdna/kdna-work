import {afterEach, expect, it, vi} from 'vitest';
import {act, cleanup, renderHook, waitFor} from '@testing-library/react';
import {useProjectOverview} from './projectView';
import {PROJECTS_CHANGED, setAssistantContext} from './api';
const response=(title:string)=>({ok:true,json:async()=>({ok:true,projects:[{id:title}],residents:[],team:[]})}) as Response;
afterEach(()=>{cleanup();vi.unstubAllGlobals();setAssistantContext('');});
it('refreshes the same mounted project consumer after lifecycle events',async()=>{
 let title='queued';const fetch=vi.fn(async()=>response(title));vi.stubGlobal('fetch',fetch);
 const {result}=renderHook(useProjectOverview);await waitFor(()=>expect(result.current.overview?.projects[0].id).toBe('queued'));
 title='reported';act(()=>window.dispatchEvent(new Event(PROJECTS_CHANGED)));
 await waitFor(()=>expect(result.current.overview?.projects[0].id).toBe('reported'));expect(fetch).toHaveBeenCalledTimes(2);
 fetch.mockRejectedValueOnce(new Error('unavailable'));act(()=>window.dispatchEvent(new Event(PROJECTS_CHANGED)));
 await waitFor(()=>expect(result.current.state).toBe('error'));expect(result.current.overview).toBeNull();
});
it('clears account data and reloads without accepting a late former response',async()=>{
 setAssistantContext('owner-a');let finish!:(value:Response)=>void;
 const fetch=vi.fn().mockImplementationOnce(()=>new Promise<Response>(resolve=>{finish=resolve;})).mockResolvedValue(response('owner-b-project'));
 vi.stubGlobal('fetch',fetch);const {result}=renderHook(useProjectOverview);
 act(()=>setAssistantContext('owner-b'));
 await waitFor(()=>expect(result.current.overview?.projects[0].id).toBe('owner-b-project'));
 await act(async()=>{finish(response('former-private-project'));await Promise.resolve();});
 expect(result.current.overview?.projects[0].id).toBe('owner-b-project');expect(fetch).toHaveBeenCalledTimes(2);
});
it('loads existing private projects when identity arrives after the initial empty response',async()=>{
 const fetch=vi.fn().mockResolvedValueOnce({ok:true,json:async()=>({ok:true,projects:[],residents:[],team:[]})}).mockResolvedValue(response('existing-private-project'));
 vi.stubGlobal('fetch',fetch);const {result}=renderHook(useProjectOverview);
 await waitFor(()=>expect(result.current.state).toBe('ready'));expect(result.current.overview?.projects).toEqual([]);
 act(()=>setAssistantContext('arrived-after-projects'));
 await waitFor(()=>expect(result.current.overview?.projects[0].id).toBe('existing-private-project'));
 expect(fetch).toHaveBeenCalledTimes(2);
});
