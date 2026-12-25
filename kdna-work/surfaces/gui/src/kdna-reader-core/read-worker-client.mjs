// Retain the public Read sessions in one worker so validation and judgment
// extraction do not compete with painting or with the native window's input.
export async function startPublicReadWorker(urlOrWorker){
  const worker=typeof urlOrWorker==='function'
    ?urlOrWorker()
    :(typeof Worker!=='undefined'&&urlOrWorker instanceof Worker)
      ?urlOrWorker
      :new Worker(urlOrWorker,{type:'module',name:'KDNA Public Read'});
  const pending=new Map();
  let serial=0,stopped=false;
  const unavailable=()=>({status:'failed',error:{code:'reader.line-operation-failed'}});
  function stop(){
    if(stopped)return;
    stopped=true;
    worker.terminate();
    for(const finish of pending.values())finish(unavailable());
  }
  const policy=await new Promise((resolve,reject)=>{
    const timeout=setTimeout(()=>fail(),8000);
    function fail(){
      stop();
      clearTimeout(timeout);
      reject(Error('reader.public-worker-unavailable'));
    }
    worker.addEventListener('error',fail);
    worker.addEventListener('messageerror',fail);
    worker.addEventListener('message',({data})=>{
      if(data.ready){clearTimeout(timeout);resolve(data.policy);return;}
      pending.get(data.id)?.(data.result);
    });
  });
  function request(method,args,{signal,transfer=[],...options}={}){
    if(signal?.aborted)return Promise.resolve({status:'cancelled'});
    if(stopped)return Promise.resolve(unavailable());
    const id=++serial;
    return new Promise(resolve=>{
      const cancel=()=>worker.postMessage({id,method:'cancel'});
      pending.set(id,result=>{
        pending.delete(id);
        signal?.removeEventListener('abort',cancel);
        resolve(result);
      });
      signal?.addEventListener('abort',cancel,{once:true});
      try{worker.postMessage({id,method,args,options},transfer);}
      catch{pending.get(id)(unavailable());}
    });
  }
  return Object.freeze({
    kind:'public-read',policy,offMainThread:true,
    open:(file,options)=>request('open',[file],options),
    openUnlocked:(file,material,options)=>request('openUnlocked',[file,material],options),
    catalog:(id,options)=>request('catalog',[id],options),
    select:(id,judgmentId,options)=>request('select',[id,judgmentId],options),
    readAsset:(id,options)=>request('readAsset',[id],options),
    readSpecimenProfiles:(id,requests,options)=>request('readSpecimenProfiles',[id,requests],options),
    expand:(id,expansionId,options)=>request('expand',[id,expansionId],options),
    exportOriginal:(id,options)=>request('exportOriginal',[id],options),
    close:id=>request('close',[id]),
    async dispose(){try{return await request('dispose',[]);}finally{stop();}},
  });
}
