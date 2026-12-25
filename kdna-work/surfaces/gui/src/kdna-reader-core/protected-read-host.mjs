// The SDK is supplied by the bundle entry so an internal protected-browser
// candidate cannot silently replace the pinned ordinary reading packages.
// These are the genuine browser-admission tuples (base 0.5.0 and 0.6.0), not Node section-byte tuples.
export const PROTECTED_READ_TUPLE=Object.freeze({container:'0.5.0',payload_profile:'kdna.payload.judgment',payload_version:'0.5.1',core:'kdna.core/0.8.2',ir:'kdna.canonical-ir/0.6.1',runtime:'kdna.runtime-capsule/0.3.1',plan:'kdna.consumption-plan/0.3.1',host:'kdna.agent-host/0.3.1',trace:'kdna.judgment-trace/0.3.1',read:'kdna.read/0.6.4'});
export const PROTECTED_READ_TUPLE_06=Object.freeze({container:'0.6.0',payload_profile:'kdna.payload.judgment',payload_version:'0.5.1',core:'kdna.core/0.8.2',ir:'kdna.canonical-ir/0.6.1',runtime:'kdna.runtime-capsule/0.3.1',plan:'kdna.consumption-plan/0.3.1',host:'kdna.agent-host/0.3.1',trace:'kdna.judgment-trace/0.3.1',read:'kdna.read/0.7.0-candidate'});
const SUPPORTED_PROTECTED_TUPLES=Object.freeze([PROTECTED_READ_TUPLE,PROTECTED_READ_TUPLE_06]);
const defaults=Object.freeze({fileBytes:16*1024*1024,readBudgetBytes:4*1024*1024,controlBudgetBytes:4096,permissionMs:24*60*60*1000});
const MAX_PERMISSION_MS=7*24*60*60*1000;
const requiredSdk=['admitProtectedBrowser','admitProtectedPayloadRequestJson','createProtectedPayloadReadAuthorityJson','admitProtectedSectionBrowser','inspectProtectedPayloadSnapshot','bindProtectedPayloadRequest','disposeProtectedSectionOperation','createTrustedProtectedPayloadHostJson','readProtectedSectionBrowser','commitProtectedSectionTransport'];
const control=code=>({channel:'host_control',code});
const tupleEquals=(tuple,expected)=>Boolean(tuple&&expected&&Object.keys(tuple).length===Object.keys(expected).length&&Object.entries(expected).every(([key,value])=>tuple[key]===value));
const matchingProtectedTuple=tuple=>SUPPORTED_PROTECTED_TUPLES.find(candidate=>tupleEquals(tuple,candidate))||null;
const bytesToHex=bytes=>Array.from(bytes,byte=>byte.toString(16).padStart(2,'0')).join('');
function resolveSha256(cryptoAdapter) {
  if(cryptoAdapter==null)return async bytes=>bytesToHex(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)));
  if(typeof cryptoAdapter!=='object'||Array.isArray(cryptoAdapter))throw new TypeError('invalid-crypto-adapter');
  if(cryptoAdapter.sha256===undefined)return async bytes=>bytesToHex(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)));
  if(typeof cryptoAdapter.sha256!=='function')throw new TypeError('invalid-crypto-adapter-sha256');
  return async bytes=>{
    const value=await cryptoAdapter.sha256(bytes);
    if(value instanceof Uint8Array&&value.length===32)return bytesToHex(value);
    if(typeof value==='string'&&/^[a-fA-F0-9]{64}$/.test(value))return value.toLowerCase();
    throw Error('invalid-crypto-adapter-digest');
  };
}
const failureCode=result=>result?.diagnostic?.code||result?.core?.reason||result?.core?.diagnostics?.[0]?.code||'READ_CORE_CAPABILITY_UNAVAILABLE';

export function createProtectedReadHost({sdk,policy,now=Date.now,cryptoAdapter=null}={}) {
  const digest=resolveSha256(cryptoAdapter);
  const limits={...defaults,...policy};
  for(const key of Object.keys(defaults))if(!Number.isSafeInteger(limits[key])||limits[key]<0)throw Error('invalid-reader-policy');
  if(!limits.permissionMs||limits.permissionMs>MAX_PERMISSION_MS)throw Error('invalid-permission-duration');
  const capable=requiredSdk.every(key=>typeof sdk?.[key]==='function');
  const hostId='reader:'+crypto.randomUUID(),epoch='epoch:'+crypto.randomUUID();
  let operation=null,original=null,asset=null,activeTuple=null,grant=null,closed=false,opening=false,queue=Promise.resolve();
  const requests=new Map(),handles=new Map();
  const clock=()=>{const value=now();if(!Number.isSafeInteger(value)||value<0)throw Error('invalid-reader-clock');return value;};
  const permitted=signal=>{try{return Boolean(!closed&&grant&&clock()<grant.expiresAt&&!signal?.aborted);}catch{return false;}};
  const access=signal=>permitted(signal)?null:control(closed?'reader.closed':'reader.permission-unavailable');
  const active=request=>Boolean(request&&requests.has(request.request_id)&&permitted(requests.get(request.request_id)));
  const authority=capable?sdk.createProtectedPayloadReadAuthorityJson(({request,tuple,asset:identity})=>Boolean(active(request)&&activeTuple&&tupleEquals(tuple,activeTuple)&&(!asset||identity.asset_id===asset.asset_id&&identity.asset_version===asset.asset_version))):null;
  const observe=context=>{
    const {request,binding,projection_scope,issued_handle_scopes}=context;
    const scope=[...new Set([...projection_scope,...issued_handle_scopes.flatMap(handle=>handle.scope)])];
    const currentMs=clock(),obsIssuedAt=grant?(currentMs<=grant.issuedAt?grant.issuedAt:Math.max(grant.issuedAt,currentMs-60000)):currentMs,obsExpiresAt=grant?(grant.expiresAt<=obsIssuedAt?grant.expiresAt:Math.min(grant.expiresAt,obsIssuedAt+3600000)):currentMs+1;
    // HostObservation is closed: source_request_digest belongs to binding only.
    return JSON.stringify({host_id:hostId,host_epoch:epoch,decision_id:'decision:'+crypto.randomUUID(),
      operation_id:binding.operation_id,snapshot_id:binding.snapshot_id,capture_id:binding.capture_id,
      request_id:binding.request_id,request_digest:binding.request_digest,read_intent_digest:binding.read_intent_digest,
      tuple:binding.tuple,asset:binding.asset,A:binding.A,C:binding.C,E:binding.E,scope,
      issued_at:obsIssuedAt,expires_at:obsExpiresAt,current_ms:currentMs,
      decision:active(request)?'allow':'deny',policy_id:'reader:explicit-selected-file'});
  };
  const host=capable?sdk.createTrustedProtectedPayloadHostJson(observe,async(result,token)=>{
    // The protected SDK invokes delivery only for ready/catalog_only envelopes.
    // Admission, budget/control and rejected results return before this callback.
    const id=result.envelope?.request_id;
    if(!id||!active({request_id:id})||!operation)return false;
    const committed=await sdk.commitProtectedSectionTransport(operation,token,observe,current=>{
      // This acknowledgement must be a synchronous literal true. The renderer
      // receives nothing here; publication waits for the final current check.
      return current===result&&active({request_id:id});
    });
    return committed.status==='committed'&&active({request_id:id});
  }):null;
  function release() {
    const current=operation;operation=null;
    if(current)sdk.disposeProtectedSectionOperation(current);
    original=null;asset=null;activeTuple=null;grant=null;requests.clear();handles.clear();
  }
  function requestData(mode,{judgmentId,judgmentIds=judgmentId?[judgmentId]:null,handle,budgetBytes=limits.readBudgetBytes}={}) {
    const selection=mode==='expand'?(handle?.anchor?.kind==='selection_set'?handle.anchor.selection:null):judgmentIds?{asset_id:asset.asset_id,asset_version:asset.asset_version,judgment_ids:judgmentIds}:null;
    return {request_id:'request:'+crypto.randomUUID(),tuple:activeTuple||PROTECTED_READ_TUPLE,budget_bytes:budgetBytes,mode,selection,handle:handle||null};
  }
  return Object.freeze({
    policy:Object.freeze(limits),
    checkAccess({signal}={}){return access(signal);},
    async grantUnlockedFile(bytes,material,{permission,signal}={}) {
      if(closed||opening||operation||permission!=='explicit-file-selection'||signal?.aborted)return {status:'denied',code:'reader.explicit-file-selection-required'};
      if(!capable)return {status:'failed',code:'READ_CORE_CAPABILITY_UNAVAILABLE'};
      if(!(bytes instanceof Uint8Array)||!bytes.length||bytes.length>limits.fileBytes||!(material?.plaintextEntryBytes instanceof Uint8Array)||!material.plaintextEntryBytes.length||material.plaintextEntryBytes.length>limits.fileBytes||!material.observation)return {status:'failed',code:'READER_PROTECTED_MATERIAL_INVALID'};
      opening=true;let accepted=false;
      try {
        const issuedAt=clock();if(!Number.isSafeInteger(issuedAt+limits.permissionMs))throw Error('invalid-reader-clock');
        grant={issuedAt,expiresAt:issuedAt+limits.permissionMs};original=new Uint8Array(bytes);
        // Core validates the supplied triple and copies/clears its own plaintext.
        // No password-authenticity claim or Node operation is created here.
        const admitted=await sdk.admitProtectedBrowser({bytes:original,plaintextPayload:material.plaintextEntryBytes,observation:material.observation},{kind:'local',clock});
        if(!permitted(signal))return {status:'denied',code:'reader.permission-unavailable'};
        if(admitted.status!=='accepted')return {status:'failed',code:failureCode(admitted)};
        const declaredTuple=admitted.snapshot?.tuple;
        const resolvedTuple=declaredTuple===undefined?PROTECTED_READ_TUPLE:matchingProtectedTuple(declaredTuple);
        if(!resolvedTuple)return {status:'failed',code:'READ_UNSUPPORTED_VERSION'};
        activeTuple=resolvedTuple;
        const request=requestData('whole_asset');requests.set(request.request_id,signal);
        const initial=sdk.admitProtectedPayloadRequestJson(JSON.stringify(request));
        if(initial.channel!=='admitted_request')return {status:'failed',code:initial.admission_rejection?.code||initial.control?.code||'READ_INPUT_INVALID'};
        const retained=await sdk.admitProtectedSectionBrowser(admitted.snapshot,initial.request,authority);
        if(retained.status!=='accepted')return {status:'failed',code:failureCode(retained)};
        operation=retained.operation;
        if(!permitted(signal))return {status:'denied',code:'reader.permission-unavailable'};
        const current=sdk.inspectProtectedPayloadSnapshot(retained.snapshot);
        if(!current||!tupleEquals(current.tuple,activeTuple)||retained.physical_reads!=='none'||retained.disclosure?.provenance!=='host_supplied_triple'||retained.disclosure?.observation_not_authority!==true)return {status:'failed',code:'READ_CORE_CAPABILITY_UNAVAILABLE'};
        asset=current.asset;
        const sha256=await digest(original);
        if(!permitted(signal))return {status:'denied',code:'reader.permission-unavailable'};
        accepted=true;return {status:'available',data:{expiresAt:grant.expiresAt,sha256,bytes:original.length,disclosure:retained.disclosure}};
      } catch {return {status:'failed',code:'READ_CORE_CAPABILITY_UNAVAILABLE'};}
      finally {opening=false;requests.clear();if(!accepted)release();}
    },
    read(mode,options={}) {
      // One Core operation owns its checkpoints. Serialize its projections so
      // independent callers cannot invalidate one another's current checkpoint.
      const work=queue.then(async()=>{
        const denied=access(options.signal);if(denied)return denied;
        if(!operation)return control('reader.permission-unavailable');
        if(mode==='expand'&&(!options.handle||handles.get(options.handle.handle_id)!==options.handle))return control('READ_HANDLE_UNTRUSTED');
        const request=requestData(mode,options);requests.set(request.request_id,options.signal);
        try {
          const admitted=sdk.bindProtectedPayloadRequest(operation,JSON.stringify(request));
          if(admitted.channel!=='admitted_request')return admitted;
          const result=await sdk.readProtectedSectionBrowser(operation,admitted.request,authority,host);
          const expired=access(options.signal);if(expired)return expired;
          if(result.status==='read_result'||result.status==='request_failed') {
            const output=result.result;
            // Register only the exact handles returned by a current delivery.
            if(result.status==='read_result')for(const handle of output.envelope?.content?.expansion_handles||[])handles.set(handle.handle_id,handle);
            return output;
          }
          return control(result.status==='delivery_failed'?'READ_TRANSPORT_FAILURE':failureCode(result));
        } catch {return control('READ_CORE_CAPABILITY_UNAVAILABLE');}
        finally {requests.delete(request.request_id);}
      });
      queue=work.then(()=>undefined,()=>undefined);return work;
    },
    originalBytes(){return permitted()&&operation&&original?new Uint8Array(original):null;},
    close(){closed=true;release();},
  });
}
