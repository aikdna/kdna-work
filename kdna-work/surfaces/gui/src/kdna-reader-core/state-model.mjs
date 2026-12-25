import {pages} from './labels.mjs';
const pageIds=new Set([...pages.map(p=>p.id),'view']);
const mobileScreens=new Set(['issues','judgment','assets','asset','example']);
const position=value=>Number.isFinite(value)?Math.max(0,value):0;
export function mobileReadingState(input){
  if(!input||!mobileScreens.has(input.screen))return undefined;
  return {screen:input.screen,issuePage:Math.floor(position(input.issuePage)),issueScroll:position(input.issueScroll),assetsScroll:position(input.assetsScroll),examplesScroll:position(input.examplesScroll),entryScroll:position(input.entryScroll),exampleId:typeof input.exampleId==='string'?input.exampleId:null};
}
export function readingState(input={}) {
  const mobile=mobileReadingState(input.mobile);
  const fallbackPage='overview';
  return {page:pageIds.has(input.page)?input.page:fallbackPage,assetId:typeof input.assetId==='string'?input.assetId:null,judgmentId:typeof input.judgmentId==='string'?input.judgmentId:null,
    scrollY:position(input.scrollY),expanded:Array.isArray(input.expanded)?input.expanded.filter(id=>typeof id==='string'):[],issueQuery:typeof input.issueQuery==='string'?input.issueQuery:'',...(mobile?{mobile}:{})};
}
export function routeFor(state) {const s=readingState(state),p=new URLSearchParams({page:s.page});if(s.assetId)p.set('asset',s.assetId);if(s.judgmentId)p.set('question',s.judgmentId);if(s.page==='overview'&&s.issueQuery.trim())p.set('q',s.issueQuery);if(s.mobile){p.set('screen',s.mobile.screen);if(s.mobile.screen==='issues'&&s.mobile.issuePage)p.set('p',String(s.mobile.issuePage));if(s.mobile.screen==='example'&&s.mobile.exampleId)p.set('entry',s.mobile.exampleId);}return '#'+p;}
export function stateFromRoute(hash) {
  const p=new URLSearchParams(hash.replace(/^#/,''));
  const explicitPage=p.get('page');
  const page=pageIds.has(explicitPage)?explicitPage:'overview';
  return readingState({page,assetId:p.get('asset'),judgmentId:p.get('question'),issueQuery:page==='overview'?p.get('q'):'',mobile:{screen:p.get('screen'),issuePage:Number(p.get('p')),exampleId:p.get('entry')}});
}

// The URL owns overview q, including an explicit clear. Other pages retain the
// same asset's saved overview query without exposing it in their URL.
export function restoreReadingRoute(hash,previous={},entry={}) {
  const route=stateFromRoute(hash),saved=entry?.assetId===route.assetId?readingState(entry):previous?.assetId===route.assetId?readingState(previous):readingState();
  const mobile=route.mobile?{...saved.mobile,screen:route.mobile.screen,issuePage:route.mobile.screen==='issues'?route.mobile.issuePage:saved.mobile?.issuePage,exampleId:route.mobile.screen==='example'?route.mobile.exampleId:saved.mobile?.exampleId}:saved.mobile?(route.judgmentId&&!entry?.mobile?{...saved.mobile,screen:route.page==='overview'?'judgment':'asset'}:saved.mobile):undefined;
  return readingState({...saved,page:route.page,assetId:route.assetId,judgmentId:route.judgmentId,issueQuery:route.page==='overview'?route.issueQuery:saved.issueQuery,mobile});
}

// Exact text navigation only. Rows always carry their original index and id.
export function questionNavigation(catalog,selectedId,input='',options={}) {
  const searchable=catalog.length>1,query=searchable&&typeof input==='string'?input:'',needle=query.trim().toLowerCase();
  const brakesOnly=Boolean(options?.brakesOnly);
  const brakeIds=options?.brakeIds instanceof Set?options.brakeIds:null;
  const searchableTextById=options?.searchableTextById instanceof Map?options.searchableTextById:null;
  const rows=catalog.flatMap((issue,index)=>{
    if(brakesOnly&&brakeIds&&!brakeIds.has(issue.id))return [];
    if(needle){
      const qMatch=issue.question.toLowerCase().includes(needle);
      const extraText=searchableTextById?.get(issue.id)||'';
      if(!qMatch&&!extraText.includes(needle))return [];
    }
    return [{issue,index}];
  });
  const filtering=Boolean(needle||brakesOnly);
  const selectedIndex=rows.findIndex(row=>row.issue.id===selectedId),originalIndex=catalog.findIndex(issue=>issue.id===selectedId);
  return {searchable,query,filtering,brakesOnly,rows,selectedIndex,focusId:rows[Math.max(0,selectedIndex)]?.issue.id,
    progress:filtering?`${rows.length} 个匹配`:catalog.length===1?'1 个问题':`${originalIndex+1} / ${catalog.length}`,
    description:filtering?`找到 ${rows.length} 个匹配问题，共 ${catalog.length} 个问题`:`共 ${catalog.length} 个问题`};
}
export function questionDestination(rows,currentId,key) {
  if(!rows.length||!['ArrowDown','ArrowUp','Home','End'].includes(key))return null;
  const index=rows.findIndex(row=>row.issue.id===currentId);
  if(key==='Home')return rows[0];if(key==='End')return rows.at(-1);
  if(index<0)return key==='ArrowUp'?rows.at(-1):rows[0];
  return rows[(index+(key==='ArrowDown'?1:-1)+rows.length)%rows.length];
}
