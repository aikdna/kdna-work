import {createPublicReadHost,PUBLIC_READ_POLICY} from './read-host.mjs';
import {createProtectedReadHost} from './protected-read-host.mjs';
import {assetView,judgmentView,searchJudgmentViews,wholeView,expansionView} from './current-view-model.mjs';
import {protectedBrowserSdk} from './public-read-protected.mjs';
import {compactReadResult,COMPACT_READ_CONTRACT,projectAssetOverview,OVERVIEW_READ_CONTRACT} from '@aikdna/kdna-read/compact-view';
export {projectModelView,MODEL_VIEW_CONTRACT} from '@aikdna/kdna-read';
export {compactReadResult,COMPACT_READ_CONTRACT,projectAssetOverview,OVERVIEW_READ_CONTRACT};
export {PUBLIC_READ_POLICY};
export {createPublicReadHost};
const permissionMessage='本次读取许可不可用，请重新选择原文件。';
const expansionMessage='这个展开入口已不可用，请重新选择原文件和问题，再展开内容。';
const failureMessages=Object.freeze({
  READER_PROTECTED_MATERIAL_INVALID:'受保护内容未被接受：解锁材料不完整。请重新解锁后重试。',
  READER_PROTECTED_READ_UNAVAILABLE:'当前读取组件尚不能打开受保护内容。请联系应用维护者。',
  READER_PROTECTED_READ_FAILED:'受保护内容未能打开，具体原因尚不明确。请重新解锁后重试。',
  PROTECTION_INPUT_INVALID:'本次受保护读取材料未获准。请重新选择原文件并解锁。',
  PROTECTION_OBSERVATION_INVALID:'本次解锁观察不完整，未打开受保护内容。请重新解锁。',
  PROTECTION_OBSERVATION_BINDING_INVALID:'本次解锁材料与文件不匹配，未打开内容。请重新选择原文件并解锁。',
  PROTECTION_NOT_DECLARED:'这个文件没有受保护内容的有效声明，未打开内容。请联系文件提供者。',
  PROTECTION_DECLARATION_INVALID:'文件的许可声明不完整或已损坏。请联系文件提供者。',
  PROTECTION_DECLARATION_CONFLICT:'文件的许可声明存在冲突。请联系文件提供者。',
  PROTECTION_PROFILE_UNSUPPORTED:'当前读取组件不支持此文件的许可标准。请联系应用维护者。',
  PROTECTION_ENVELOPE_INVALID:'文件的加密信息不完整或已损坏。请重新选择完整的原文件。',
  PROTECTION_KDF_UNAVAILABLE:'当前读取组件不支持所需的解锁方式。请联系应用维护者。',
  PROTECTION_CREDENTIAL_REQUIRED:'本次读取需要解锁凭据。请重新解锁。',
  PROTECTION_AUTHENTICATION_FAILED:'本次解锁未通过验证。请重新选择原文件并解锁。',
  PROTECTION_CHECKSUMS_INVALID:'文件的完整性校验失败。请重新选择完整的原文件。',
  PROTECTION_SIGNATURE_INVALID:'文件的签名校验失败。请联系文件提供者。',
  PROTECTION_SIGNATURE_PIN_MISMATCH:'文件的签名与当前读取许可不匹配。请重新选择原文件。',
  PROTECTION_GRANT_INVALID:permissionMessage,
  PROTECTION_GRANT_BINDING_MISMATCH:permissionMessage,
  PROTECTION_AUTHORIZATION_EXPIRED:permissionMessage,
  PROTECTION_AUTHORIZATION_REVOKED:permissionMessage,
  PROTECTION_REFRESH_REQUIRED:permissionMessage,
  PROTECTION_STATE_ROLLBACK:permissionMessage,
  PROTECTION_PROVIDER_FAILED:'本次受保护读取未完成。请重新解锁后重试。',
  PROTECTION_OPERATION_UNTRUSTED:permissionMessage,
  PROTECTION_OPERATION_DISPOSED:permissionMessage,
  READ_CORE_INVALID:'这个文件未通过 KDNA 格式校验，无法打开。请重新选择完整的 .kdna 文件；仍无法打开时，请联系文件提供者。',
  READ_CORE_CAPABILITY_UNAVAILABLE:'本次读取无法完成，未取得可确认的内容。请重新选择完整的 .kdna 文件；仍失败时，请向应用维护者提供诊断代码。',
  READ_INTERPRETATION_INCOMPLETE:'当前阅读器无法完整解释这个文件，未打开内容。请使用支持该文件的阅读器，或联系文件提供者。',
  READ_UNSUPPORTED_VERSION:'当前阅读器不支持此文件或读取请求的版本。请使用兼容的阅读器，或联系文件提供者。',
  READ_MIXED_VERSION_TUPLE:'读取组件的版本不匹配，无法继续。请向应用维护者提供诊断代码。',
  READ_INPUT_INVALID:'本次读取请求未获准。请重新选择原文件后重试；仍失败时，请向应用维护者提供诊断代码。',
  READ_BUDGET_INSUFFICIENT:'本次读取超出正文大小限制，未取得所需内容。请尝试读取单个问题；仍失败时，请联系应用维护者。',
  READ_RESPONSE_BUDGET_TOO_SMALL:'本次读取的响应空间不足，未取得正文。请尝试读取单个问题；仍失败时，请联系应用维护者。',
  READ_ADMISSION_RESPONSE_TOO_SMALL:'本次读取请求的响应空间不足，未取得正文。请向应用维护者提供诊断代码。',
  READ_TRANSPORT_FAILURE:'本次读取未完成，未取得可确认的内容。请重试；仍失败时，请向应用维护者提供诊断代码。',
  READ_HANDLE_STALE:expansionMessage,
  READ_HANDLE_EXPIRED:expansionMessage,
  READ_HANDLE_UNTRUSTED:expansionMessage,
  READ_HOST_CONTEXT_EXPIRED:permissionMessage,
  READ_HOST_DENIED:permissionMessage,
  READ_SCOPE_DENIED:'本次读取许可不包含所需内容。请重新选择原文件后重试。',
  'reader.file-size-or-type':'未取得可读取的文件内容：文件可能为空或超过本阅读器的大小限制。请选择大小符合限制的非空 .kdna 文件。',
  'reader.explicit-file-selection-required':'请通过“打开文件”重新选择 .kdna 文件，授予本次读取许可。',
  'reader.permission-unavailable':permissionMessage,
  'reader.session-closed':'本次阅读会话已不可用，请重新选择原文件。',
  'reader.closed':'本次阅读会话已不可用，请重新选择原文件。',
  'reader.source-disposed':'当前阅读器已关闭，请重新打开阅读器后选择文件。',
  'reader.expansion-handle-unavailable':expansionMessage,
  'reader.selection-mismatch':'本次读取返回的判断集合与请求不一致，请重试。',
});
function failureMessage(code) {
  const codes=typeof code==='string'?code.split(','):[];
  // Only known codes supply explanations; never expose diagnostic reasons or file contents.
  const messages=codes.map(value=>Object.hasOwn(failureMessages,value)?failureMessages[value]:null);
  const message=messages.length&&messages.every(Boolean)?[...new Set(messages)].join(' '):'本次读取未完成，具体原因尚不明确。请重新选择文件重试；仍失败时，请联系应用维护者。';
  const diagnostic=codes.length&&codes.every(value=>/^(?:READ_[A-Z0-9_]{1,80}|reader\.[a-z0-9-]{1,80})$/.test(value)||Object.hasOwn(failureMessages,value))?codes.join(','):'reader.unknown-error';
  return message+'（诊断代码：'+diagnostic+'）';
}
const fail=(status,code,channel)=>({status,error:{code,message:failureMessage(code),channel}});
export function readOutcome(result) {
  if(result.channel==='read_envelope') {
    if(result.envelope.status==='ready'||result.envelope.status==='catalog_only'&&result.envelope.mode==='catalog')return {status:'available',data:result.envelope};
    const codes=result.envelope.diagnostics.map(row=>row.code),code=codes.join(',')||'READ_REJECTED';
    return fail(codes.some(c=>c.includes('DENIED'))?'denied':'failed',code,result.channel);
  }
  if(result.channel==='admission_rejection')return fail('failed',result.admission_rejection.code,result.channel);
  if(result.channel==='no_body_control')return fail('unavailable',result.control.code,result.channel);
  if(result.channel==='transport_failure')return fail('failed',result.transport_failure.code,result.channel);
  return fail('denied',result.code||'reader.unknown-error',result.channel);
}
// RFC-0018 supplies two envelope-profile fields in addition to Core's four-field
// observation input. This explicit consumer projection removes only that known
// transport metadata; unknown fields and a different profile fail closed.
export function projectUnlockObservation(value){
  const fields=['kind','proof','checked_at_ms','selection'],extra=['profile','profile_version'];
  if(!value||typeof value!=='object'||Array.isArray(value)||Object.keys(value).some(key=>![...fields,...extra].includes(key))||fields.some(key=>!Object.hasOwn(value,key)))return null;
  const profiled=extra.some(key=>Object.hasOwn(value,key));
  if(profiled&&(value.profile!=='kdna.envelope.aead'||value.profile_version!=='0.1.0'))return null;
  return Object.fromEntries(fields.map(key=>[key,value[key]]));
}
const loadDefaultProtectedSdk=async()=>protectedBrowserSdk;
export function createPublicReadSource({policy,now,protectedSdk=null,cryptoAdapter=null}={}) {
  if(cryptoAdapter!=null&&(typeof cryptoAdapter!=='object'||Array.isArray(cryptoAdapter)||(cryptoAdapter.sha256!==undefined&&typeof cryptoAdapter.sha256!=='function')))throw new TypeError('invalid-crypto-adapter');
  const sessions=new Map();let disposed=false;
  const get=id=>sessions.get(id);
  function access(s,options={}) {
    if(options.signal?.aborted)return {status:'cancelled'};
    if(!s||disposed||s.closed)return fail('unavailable','reader.session-closed');
    const denied=s.host.checkAccess(options);return denied?readOutcome(denied):null;
  }
  function retainHandles(s,envelope) {
    for(const handle of envelope.content.expansion_handles||[])s.handles.set(handle.handle_id,{handle});
  }
  async function call(s,mode,options={}) {
    const denied=access(s,options);if(denied)return denied;
    const result=readOutcome(await s.host.read(mode,options));
    if(options.signal?.aborted||s.closed||disposed)return {status:'cancelled'};
    return result;
  }
  async function finishOpen(host,file,permission,context,meta={}){
    if(disposed||context.signal?.aborted){host.close();return {status:'cancelled'};}
    const s={host,closed:false,file:{name:typeof file.name==='string'?file.name:'selected.kdna',bytes:permission.data.bytes,sha256:permission.data.sha256},handles:new Map(),judgments:new Map(),expiresAt:permission.data.expiresAt};
    const id='session:'+crypto.randomUUID();sessions.set(id,s);
    s.abort=()=>{void source.close(id);};s.signal=context.signal;s.signal?.addEventListener('abort',s.abort,{once:true});
    const result=await call(s,'whole_asset',{signal:context.signal});
    if(result.status!=='available'){await source.close(id);return result;}
    s.wholeEnvelope=result.data;retainHandles(s,result.data);
    const baseAsset=assetView(result.data,s.file,s.expiresAt);
    s.asset=meta.protected?{...baseAsset,protected:true,protectionProfile:meta.protectionProfile||'kdna.envelope.aead'}:baseAsset;
    s.catalog=result.data.content.catalog;
    return {status:'available',data:{sessionId:id,asset:s.asset}};
  }
  const source={
    kind:'public-read',policy:Object.freeze({...PUBLIC_READ_POLICY,...policy}),
    async open(file,context={}) {
      if(disposed)return fail('unavailable','reader.source-disposed');
      const host=createPublicReadHost({policy,now,cryptoAdapter}),permission=await host.grantSelectedFile(file?.bytes,context);
      if(permission.status!=='available'){host.close();return fail(permission.status,permission.code||'reader.explicit-file-selection-required');}
      return finishOpen(host,file,permission,context);
    },
    async openUnlocked(file,material,context={}){
      if(disposed)return fail('unavailable','reader.source-disposed');
      const observation=projectUnlockObservation(material?.observation),bytes=material?.containerBytes;
      if(!observation||!(bytes instanceof Uint8Array)||!(material?.plaintextEntryBytes instanceof Uint8Array)||file?.bytes instanceof Uint8Array&&(file.bytes.length!==bytes.length||file.bytes.some((byte,index)=>byte!==bytes[index])))return fail('failed','READER_PROTECTED_MATERIAL_INVALID');
      const host=createProtectedReadHost({sdk:protectedSdk??await loadDefaultProtectedSdk(),policy:{...PUBLIC_READ_POLICY,...policy},now,cryptoAdapter});
      const permission=await host.grantUnlockedFile(bytes,{plaintextEntryBytes:material.plaintextEntryBytes,observation},context);
      if(permission.status!=='available'){host.close();return fail(permission.status,permission.code||'READ_CORE_CAPABILITY_UNAVAILABLE');}
      return finishOpen(host,file||{},permission,context,{protected:true,protectionProfile:material?.observation?.profile||'kdna.envelope.aead'});
    },
    async catalog(id,options={}) {
      const result = await call(get(id), 'catalog', options);
      if (result.status !== 'available') return result;
      const {catalog, catalog_overview: overview} = result.data.content;
      return {
        status: 'available',
        data: catalog.map(item => ({id: item.judgment_id, question: item.focus})),
        ...(overview?.sections?.length ? {sections: structuredClone(overview.sections)} : {}),
      };
    },
    async select(id,judgmentId,options={}){
      const s=get(id),denied=access(s,options);if(denied)return denied;
      if(s.judgments.has(judgmentId))return {status:'available',data:s.judgments.get(judgmentId)};
      const r=await call(s,'exact_selection',{...options,judgmentId});if(r.status!=='available')return r;
      retainHandles(s,r.data);const view=judgmentView(r.data,s.asset);s.judgments.set(judgmentId,view);
      return {status:'available',data:view};
    },
    async readCatalogEnvelope(id,options={}) {
      const s=get(id),denied=access(s,options);if(denied)return denied;
      return call(s,'catalog',options);
    },
    async readWholeEnvelope(id,options={}) {
      const s=get(id),denied=access(s,options);if(denied)return denied;
      return {status:'available',data:s.wholeEnvelope};
    },
    async readOverview(id,options={}) {
      const s=get(id),denied=access(s,options);if(denied)return denied;
      try {
        const overviewOptions={envelope:s.wholeEnvelope};
        if(options?.maxBytes!==undefined)overviewOptions.maxBytes=options.maxBytes;
        if(options?.budgetStrategy!==undefined)overviewOptions.budgetStrategy=options.budgetStrategy;
        if(options?.includeHandles!==undefined)overviewOptions.includeHandles=options.includeHandles;
        if(options?.orientation!==undefined)overviewOptions.orientation=options.orientation;
        const data=projectAssetOverview({channel:'read_envelope',envelope:s.wholeEnvelope},overviewOptions);
        const expired=access(s,options);
        return expired||{status:'available',data};
      } catch (error) {
        if(error?.code==='READ_BUDGET_INSUFFICIENT') {
          return {
            status:'failed',
            error:{
              code:'READ_BUDGET_INSUFFICIENT',
              message:failureMessage('READ_BUDGET_INSUFFICIENT'),
              channel:'read_envelope',
              requiredBytes:error.requiredBytes,
              floorBytes:error.floorBytes,
              limitBytes:error.limitBytes,
              truncation_diagnostic:error.truncation_diagnostic,
            },
          };
        }
        if(error instanceof TypeError)return fail('failed','READ_INPUT_INVALID');
        return fail('failed','READ_CORE_CAPABILITY_UNAVAILABLE');
      }
    },
    async expandEnvelope(id,expansionId,options={}) {
      const s=get(id),record=s?.handles.get(expansionId);if(!record)return fail('unavailable','reader.expansion-handle-unavailable');
      const r=await call(s,'expand',{...options,...record});if(r.status!=='available')return r;
      retainHandles(s,r.data);return {status:'available',data:{envelope:r.data,target:record.handle.target}};
    },
    async readSelection(id,judgmentIds,options={}) {
      const s=get(id),denied=access(s,options);if(denied)return denied;
      if(!Array.isArray(judgmentIds)||!judgmentIds.length||new Set(judgmentIds).size!==judgmentIds.length)return fail('failed','READ_INPUT_INVALID');
      const catalogIds=new Set(s.catalog.map(item=>item.judgment_id));
      if(judgmentIds.some(item=>typeof item!=='string'||!catalogIds.has(item)))return fail('failed','READ_INPUT_INVALID');
      const r=await call(s,'exact_selection',{...options,judgmentIds});
      if(r.status==='available')retainHandles(s,r.data);
      return r;
    },
    async searchJudgments(id,judgmentIds,options={}) {
      const s=get(id),denied=access(s,options);if(denied)return denied;
      if(s.asset.protected)return fail('denied','READ_SCOPE_DENIED');
      const result=await source.readSelection(id,judgmentIds,options);
      if(result.status!=='available')return result;
      const selected=result.data.content.selected?.judgment_ids;
      if(!Array.isArray(selected)||selected.length!==judgmentIds.length||!judgmentIds.every(value=>selected.includes(value)))return fail('failed','reader.selection-mismatch');
      try {
        return {status:'available',data:searchJudgmentViews(result.data,s.asset)};
      } catch {return fail('failed','reader.read-unavailable');}
    },
    async readAsset(id,options={}) {
      const s=get(id),denied=access(s,options);if(denied)return denied;
      // The admitted whole envelope already supplies the global declarations,
      // index and its own handles. Opening an asset page never selects questions.
      const view=wholeView(s.wholeEnvelope),expired=access(s,options);
      return expired||{status:'available',data:view};
    },
    async expand(id,expansionId,options={}) {
      const s=get(id),record=s?.handles.get(expansionId);if(!record)return fail('unavailable','reader.expansion-handle-unavailable');
      const r=await call(s,'expand',{...options,...record});if(r.status!=='available')return r;
      retainHandles(s,r.data);return {status:'available',data:{body:expansionView(r.data,s.asset,record.handle.target),expansionContext:{handleId:record.handle.handle_id,anchor:record.handle.anchor,target:record.handle.target,snapshotId:r.data.snapshot_id}}};
    },
    async exportOriginal(id,options={}) {
      const s=get(id),r=await call(s,'catalog',options);if(r.status!=='available')return r;
      const bytes=s.host.originalBytes();return bytes?{status:'available',data:{name:s.file.name,bytes,sha256:s.file.sha256}}:fail('denied','reader.permission-unavailable');
    },
    async close(id){const s=get(id);if(s){s.closed=true;s.signal?.removeEventListener('abort',s.abort);s.host.close();s.handles.clear();sessions.delete(id);}return {status:'available'};},
    async dispose(){disposed=true;await Promise.all([...sessions.keys()].map(id=>source.close(id)));},
  };
  return Object.freeze(source);
}
