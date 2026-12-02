import {readingState} from './state-model.mjs';

const targetKey=target=>typeof target?.kind==='string'&&target.kind&&typeof target.id==='string'&&target.id?JSON.stringify([target.kind,target.id]):null;
const rowCollections=['components','sources','examples','dependencies','expansions','assetSources','materialEntries','sharedDeclarations','sourceUseEntries','revisions','resources','foundationEntries'];
function operationSignal(lifetime,external){
  if(!external)return {signal:lifetime,dispose:()=>{}};
  const controller=new AbortController(),abort=()=>controller.abort();
  for(const signal of [lifetime,external]){if(signal.aborted)abort();else signal.addEventListener('abort',abort,{once:true});}
  return {signal:controller.signal,dispose:()=>{lifetime.removeEventListener('abort',abort);external.removeEventListener('abort',abort);}};
}
function visitExpansionRows(view,visit){
  if(!view)return;
  for(const key of rowCollections)if(Array.isArray(view[key]))for(const row of view[key])if(row&&typeof row==='object')visit(row);
  if(Array.isArray(view.judgments))for(const judgment of view.judgments)visitExpansionRows(judgment,visit);
}

// Capability-free UI session. Generation and AbortSignal both guard late work.
export function createReadSession(source) {
  let generation=0,selectionGeneration=0,controller=new AbortController(),opened=null,current=null,whole=null,state=readingState();
  // A handle identifies the original selection/anchor as well as the target.
  // Never make a different handle look supplied just because its target id matches.
  const expanded=new Map(),judgmentCache=new Map();
  const result=(status,data=null)=>({status,data});
  function restoreExpanded(view,{replaceHandle}={}){
    visitExpansionRows(view,row=>{
      const saved=expanded.get(row.expansionId);
      if(!saved)return;
      const rowTarget=targetKey(row.target);
      if(rowTarget&&saved.target&&rowTarget!==saved.target)return;
      if(row.body!=null&&row.expansionId!==replaceHandle)return;
      row.body=saved.body;row.state='supplied';row.stateLabel='已加载';
      if(saved.context)row.expansionContext=saved.context;
    });
    return view;
  }
  function retainExpansion(expansionId,data){
    if(typeof expansionId!=='string'||!expansionId||data?.body==null)return;
    const bodyTarget=targetKey(data.body.target),contextTarget=targetKey(data.expansionContext?.target);
    // A response with inconsistent identity cannot supply a row in this session.
    if(bodyTarget&&contextTarget&&bodyTarget!==contextTarget)return;
    expanded.set(expansionId,{body:data.body,target:bodyTarget||contextTarget,context:data.expansionContext});
    restoreExpanded(current,{replaceHandle:expansionId});restoreExpanded(whole,{replaceHandle:expansionId});
    for(const cached of judgmentCache.values())restoreExpanded(cached,{replaceHandle:expansionId});
  }
  async function open(file,context={}) {
    const previous=opened;opened=null;current=null;whole=null;state=readingState();expanded.clear();judgmentCache.clear();controller.abort();controller=new AbortController();const signal=controller.signal,g=++generation;++selectionGeneration;
    if(previous)await source.close(previous.sessionId);
    if(g!==generation||signal.aborted)return result('cancelled');
    let r;try {r=await source.open(file,{...context,signal});} catch {return result(g!==generation||signal.aborted?'cancelled':'failed');}
    if(g!==generation||signal.aborted){if(r?.status==='available')await source.close(r.data.sessionId);return result('cancelled');}
    // A protected (licensed) asset is a distinct reading state, not an unknown failure.
    // Sources that hold the container bytes (the native shell claims them behind the
    // file-selection boundary) attach them so the lock dialog can list slots and unlock.
    if(r.status==='failed'&&r.error?.code==='PROTECTION_BINDING_UNIMPLEMENTED')return {status:'locked',error:{code:'reader.asset-protected'},bytes:r.error?.bytes instanceof Uint8Array?r.error.bytes:null};
    if(r.status==='available'){opened=r.data;state=readingState({assetId:opened.asset.id,judgmentId:opened.asset.catalog[0]?.id});}return r;
  }
  // Second phase of the protected flow: open with the host-unlocked material
  // {containerBytes, plaintextEntryBytes, observation}. The admission semantics
  // stay in the registered browser entry; until a source implements openUnlocked
  // the reader reports the capability as unavailable and fabricates nothing.
  async function openUnlocked(file, material, context={}) {
    const previous=opened;opened=null;current=null;whole=null;state=readingState();expanded.clear();judgmentCache.clear();controller.abort();controller=new AbortController();const signal=controller.signal,g=++generation;++selectionGeneration;
    if(previous)await source.close(previous.sessionId);
    if(g!==generation||signal.aborted)return result('cancelled');
    if(typeof source.openUnlocked!=='function')return {status:'unavailable',error:{code:'READER_PROTECTED_READ_UNAVAILABLE'}};
    if(!material||!(material.containerBytes instanceof Uint8Array)||!(material.plaintextEntryBytes instanceof Uint8Array)||!material.observation||typeof material.observation!=='object')return {status:'failed',error:{code:'READER_PROTECTED_MATERIAL_INVALID'}};
    let r;try {r=await source.openUnlocked(file, material, {...context, signal});} catch {return {status:g!==generation||signal.aborted?'cancelled':'failed',error:{code:'READER_PROTECTED_READ_FAILED'}};}
    if(g!==generation||signal.aborted){if(r?.status==='available')await source.close(r.data.sessionId);return result('cancelled');}
    if(r.status==='available'){opened=r.data;state=readingState({assetId:opened.asset.id,judgmentId:opened.asset.catalog[0]?.id});}return r;
  }
  async function select(judgmentId) {
    if(!opened)return result('unavailable');const g=generation,s=++selectionGeneration,signal=controller.signal,sessionId=opened.sessionId;current=null;
    state=readingState({...state,judgmentId});const r=await source.select(sessionId,judgmentId,{signal});
    if(g!==generation||s!==selectionGeneration||signal.aborted)return result('cancelled');if(r.status==='available'){current=restoreExpanded(r.data);judgmentCache.set(judgmentId,current);}return r;
  }
  // Background inspection has its own request and does not move the reader's
  // selected judgment or invalidate the handles belonging to that selection.
  async function readJudgment(judgmentId,{signal:external}={}){
    if(!opened)return result('unavailable');const g=generation,operation=operationSignal(controller.signal,external),{signal}=operation;
    try{if(signal.aborted)return result('cancelled');const r=await source.select(opened.sessionId,judgmentId,{signal});if(g!==generation||signal.aborted)return result('cancelled');if(r.status==='available'){const restored=restoreExpanded(r.data);judgmentCache.set(judgmentId,restored);return result('available',restored);}return r;}
    finally{operation.dispose();}
  }
  async function readAsset({signal:external}={}){
    if(!opened)return result('unavailable');const g=generation,operation=operationSignal(controller.signal,external),{signal}=operation;
    try{if(signal.aborted)return result('cancelled');const r=await source.readAsset(opened.sessionId,{signal});if(g!==generation||signal.aborted)return result('cancelled');if(r.status==='available'){whole=whole||restoreExpanded(r.data);return result('available',whole);}whole=null;return r;}
    finally{operation.dispose();}
  }
  async function readSpecimenProfiles(ids,{signal:external}={}){
    if(!opened||!whole||typeof source.readSpecimenProfiles!=='function')return result('unavailable');
    const byJudgment=new Map((whole.expansions||[])
      .filter(row=>row.target?.kind==='judgment'&&row.expansionId)
      .map(row=>[row.target.id,row.expansionId]));
    const requests=ids.filter(id=>byJudgment.has(id)).map(judgmentId=>({judgmentId,expansionId:byJudgment.get(judgmentId)}));
    if(!requests.length)return result('unavailable');
    const g=generation,operation=operationSignal(controller.signal,external),{signal}=operation;
    try{
      if(signal.aborted)return result('cancelled');
      const received=await source.readSpecimenProfiles(opened.sessionId,requests,{signal});
      return g!==generation||signal.aborted?result('cancelled'):received;
    }finally{operation.dispose();}
  }
  async function readAssetContext(page,{signal:external}={}){
    const initial=await readAsset({signal:external});if(initial.status!=='available')return initial;
    return readAssetDetails(page,{signal:external});
  }
  async function readAssetDetails(page,{signal:external}={}){
    if(!opened||!whole)return result('unavailable');
    const g=generation,signal=controller.signal,view=whole;
    // Whole-asset indexes do not reveal semantic scope. Read the original asset
    // handles before classifying shared statements and materials for these pages.
    // This never selects a judgment or borrows a selection's closure/handle.
    const rows=(page==='kernel'||page==='view')?[...(view.materialEntries||[]),...(view.sharedDeclarations||[])]:page==='boundary'?(view.sharedDeclarations||[]):[];
    for(const row of rows){
      if(g!==generation||signal.aborted||external?.aborted)return result('cancelled');
      if(row.body||!row.expansionId)continue;
      const loaded=await readExpansion(row.expansionId,{signal:external});
      if(loaded.status!=='available')return loaded;
    }
    return g!==generation||signal.aborted||external?.aborted?result('cancelled'):result('available',view);
  }
  async function loadExpansion(expansionId,{signal:external}={},selectionBound=true){
    if(!opened)return result('unavailable');const g=generation,s=selectionGeneration,operation=operationSignal(controller.signal,external),{signal}=operation;
    try{if(signal.aborted)return result('cancelled');const r=await source.expand(opened.sessionId,expansionId,{signal});
      if(g!==generation||selectionBound&&s!==selectionGeneration||signal.aborted)return result('cancelled');
      if(r.status==='available')retainExpansion(expansionId,r.data);
      return r;
    }finally{operation.dispose();}
  }
  const expand=(id,options)=>loadExpansion(id,options,true);
  // The background reader uses the original supplied handle, independently of
  // later UI selection. It still belongs to this session and cancellation scope.
  const readExpansion=(id,options)=>loadExpansion(id,options,false);
  async function close(){const id=opened?.sessionId;controller.abort();++generation;++selectionGeneration;opened=null;current=null;whole=null;state=readingState();expanded.clear();judgmentCache.clear();return id?source.close(id):result('available');}
  return {open,openUnlocked,select,readJudgment,readExpansion,readAsset,readAssetContext,readAssetDetails,readSpecimenProfiles,expand,close,catalog:()=>opened?source.catalog(opened.sessionId):Promise.resolve(result('unavailable')),
    exportOriginal:()=>opened?source.exportOriginal(opened.sessionId):Promise.resolve(result('unavailable')),
    cachedJudgments:()=>new Map(judgmentCache),
    snapshot:()=>({opened,current,whole,state:readingState(state)}),setReadingState:next=>(state=readingState(next)),
  };
}
