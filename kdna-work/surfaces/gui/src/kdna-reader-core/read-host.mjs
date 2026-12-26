import {admitBrowserSectionRequestJson,createNativeBrowserSectionReadAuthority,admitSectionBytesBrowser} from '@aikdna/kdna-core/sections-bytes-browser';
import {admitRetainedSectionRequestJson,createRetainedSectionReadAuthorityJson,prepareRetainedSectionRead} from '@aikdna/kdna-core/retained-sections-browser';
import {createTrustedHostReadProviderJson,readRetainedSection} from '@aikdna/kdna-read/retained-sections-browser';

// Exact public tuple of the pinned section-byte SDK, not an inferred file version.
export const PUBLIC_READ_TUPLE=Object.freeze({container:'0.6.0',payload_profile:'kdna.payload.judgment',payload_version:'0.5.1',core:'kdna.core/0.8.2',ir:'kdna.canonical-ir/0.6.1',runtime:'kdna.runtime-capsule/0.3.1',plan:'kdna.consumption-plan/0.3.1',host:'kdna.agent-host/0.3.1',trace:'kdna.judgment-trace/0.3.1',read:'kdna.read/0.7.0-candidate'});
// Reader policy, not protocol defaults. No judgment-count limit is imposed.
export const PUBLIC_READ_POLICY=Object.freeze({fileBytes:16*1024*1024,readBudgetBytes:4*1024*1024,controlBudgetBytes:4096,permissionMs:24*60*60*1000});
const MAX_PERMISSION_MS=7*24*60*60*1000;
const control=code=>({channel:'host_control',code});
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

export function createPublicReadHost({policy=PUBLIC_READ_POLICY,now=Date.now,cryptoAdapter=null}={}) {
  const digest=resolveSha256(cryptoAdapter);
  const limits={...PUBLIC_READ_POLICY,...policy};
  for(const key of Object.keys(PUBLIC_READ_POLICY))if(!Number.isSafeInteger(limits[key])||limits[key]<0)throw Error('invalid-reader-policy');
  if(!limits.permissionMs||limits.permissionMs>MAX_PERMISSION_MS)throw Error('invalid-permission-duration');
  const hostId='reader:'+crypto.randomUUID(),epoch='epoch:'+crypto.randomUUID();
  let snapshot=null,original=null,asset=null,grant=null,closed=false,opening=false;
  const requests=new Map();
  const permitted=signal=>!closed&&grant&&now()<grant.expiresAt&&!signal?.aborted;
  const access=signal=>permitted(signal)?null:control(closed?'reader.closed':'reader.permission-unavailable');
  const active=request=>requests.has(request.request_id)&&permitted(requests.get(request.request_id));
  const authority=createRetainedSectionReadAuthorityJson(({request})=>Boolean(active(request)));
  const provider=createTrustedHostReadProviderJson(({request,snapshot:current,preparation})=>{
    const intent=preparation.intent;
    // Explicit local file consent covers the Core-owned requested closure and
    // possible expansions. No renderer-supplied node or recreated snapshot is used.
    const scope=[...new Set([...intent.projection_node_ids,...intent.descriptor_node_ids,...intent.issuable_handle_scopes.flatMap(target=>target.scope)])];
    const currentMs=now(),obsIssuedAt=grant?(currentMs<=grant.issuedAt?grant.issuedAt:Math.max(grant.issuedAt,currentMs-60000)):currentMs,obsExpiresAt=grant?(grant.expiresAt<=obsIssuedAt?grant.expiresAt:Math.min(grant.expiresAt,obsIssuedAt+3600000)):currentMs+1;
    return JSON.stringify({host_id:hostId,host_epoch:epoch,decision_id:'decision:'+crypto.randomUUID(),operation_id:intent.operation_id,
      request_id:request.request_id,request_digest:preparation.request_digest,origin:preparation.origin,intent_digest:preparation.intent_digest,
      asset:preparation.asset,tuple:preparation.tuple,scope,issued_at:obsIssuedAt,expires_at:obsExpiresAt,
      decision:active(request)&&snapshot===current?'allow':'deny',policy_id:'reader:explicit-selected-file',current_ms:currentMs});
  },result=>{
    const id=result.envelope?.request_id??result.admission_rejection?.correlation.request_id??result.control?.correlation.request_id??result.transport_failure?.correlation.request_id;
    return Boolean(requests.has(id)&&permitted(requests.get(id)));
  });
  return Object.freeze({
    policy:Object.freeze(limits),
    checkAccess({signal}={}){return access(signal);},
    async grantSelectedFile(bytes,{permission,signal}={}) {
      if(closed||opening||snapshot||permission!=='explicit-file-selection'||signal?.aborted)return {status:'denied'};
      if(!(bytes instanceof Uint8Array)||!bytes.length||bytes.length>limits.fileBytes)return {status:'failed',code:'reader.file-size-or-type'};
      opening=true;let accepted=false;original=new Uint8Array(bytes);const issuedAt=now();grant={issuedAt,expiresAt:issuedAt+limits.permissionMs};
      try {
        const request=admitBrowserSectionRequestJson(JSON.stringify({request_id:'request:'+crypto.randomUUID(),tuple:PUBLIC_READ_TUPLE,budget_bytes:limits.readBudgetBytes,mode:'whole_asset',selection:null,handle:null}));
        const byteAuthority=createNativeBrowserSectionReadAuthority(context=>{
          if(!permitted(signal))return false;
          asset=context.manifest_identity;return true;
        });
        const admitted=await admitSectionBytesBrowser(original,request,byteAuthority);
        if(!permitted(signal))return {status:'denied',code:'reader.permission-unavailable'};
        if(admitted.status!=='accepted')return {status:'failed',code:admitted.reason};
        snapshot=admitted.snapshot;
        const sha256=await digest(original);
        if(!permitted(signal))return {status:'denied',code:'reader.permission-unavailable'};
        accepted=true;return {status:'available',data:{expiresAt:grant.expiresAt,sha256,bytes:original.length}};
      } catch {return {status:'failed',code:'READ_CORE_CAPABILITY_UNAVAILABLE'};}
      finally {opening=false;if(!accepted){snapshot=null;original=null;asset=null;grant=null;}}
    },
    async read(mode,{judgmentId,judgmentIds=judgmentId?[judgmentId]:null,handle,signal,budgetBytes=limits.readBudgetBytes}={}) {
      const denied=access(signal);if(denied)return denied;
      if(!snapshot)return control('reader.permission-unavailable');
      const selection=mode==='expand'?(handle?.anchor?.kind==='selection_set'?handle.anchor.selection:null):judgmentIds?{asset_id:asset.asset_id,asset_version:asset.asset_version,judgment_ids:judgmentIds}:null;
      const request={request_id:'request:'+crypto.randomUUID(),tuple:PUBLIC_READ_TUPLE,budget_bytes:budgetBytes,mode,selection,handle:handle||null};
      requests.set(request.request_id,signal);
      try {
        const admitted=admitRetainedSectionRequestJson(JSON.stringify(request));
        if(admitted.status!=='admitted_request')return control(admitted.diagnostic?.code||'READ_INPUT_INVALID');
        const prepared=await prepareRetainedSectionRead(snapshot,admitted.request,authority);
        if(prepared.status!=='prepared')return control(prepared.diagnostic?.code||'READ_CORE_CAPABILITY_UNAVAILABLE');
        const result=await readRetainedSection(prepared.prepared,provider);
        return access(signal)||result;
      } catch {return control('READ_CORE_CAPABILITY_UNAVAILABLE');}
      finally {requests.delete(request.request_id);}
    },
    originalBytes(){return permitted()&&snapshot&&original?new Uint8Array(original):null;},
    close(){closed=true;original=null;snapshot=null;asset=null;grant=null;requests.clear();},
  });
}
