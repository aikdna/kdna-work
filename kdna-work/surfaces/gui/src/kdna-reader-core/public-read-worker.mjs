// This module is packaged beside the pinned public Read bundle.
import {createPublicReadSource,PUBLIC_READ_POLICY} from './read-source.mjs';

const source=createPublicReadSource({policy:{fileBytes:PUBLIC_READ_POLICY.fileBytes}});
const operations=new Map();
const methods=new Set(['open','openUnlocked','catalog','select','readAsset','expand','exportOriginal','close','dispose','readSpecimenProfiles']);

const rows=value=>Array.isArray(value)?value:[];
const term=value=>typeof value==='string'?value:value?.term;
const itemCount=entries=>entries?.state==='provided'?rows(entries.value).filter(item=>item&&typeof item==='object').length:0;

async function readSpecimenProfiles(sessionId,requests,{signal}){
  const profiles=[];
  for(const {judgmentId,expansionId} of requests){
    if(signal.aborted)return {status:'cancelled'};
    const expanded=await source.expand(sessionId,expansionId,{signal});
    if(expanded.status!=='available')continue;
    const {body}=expanded.data;
    const value=body.assetEntry?.data;
    const nodes=body.data?.nodes;
    const tuple=body.data?.tuple;
    if(body.kind!=='public-current-expansion'||body.target?.kind!=='judgment'||body.target.id!==judgmentId||
      tuple?.container!=='0.6.0'||tuple.payload_version!=='0.5.1'||
      value?.id!==judgmentId||!term(value.form)||!term(value.answer_kind)||!term(value.method?.method)||!Array.isArray(nodes))continue;
    const reasonIds=new Set(rows(value.reason_refs).map(ref=>typeof ref==='string'?ref:ref?.id));
    profiles.push({
      id:judgmentId,
      parentRef:value.parent_ref,
      statement:typeof value.core_expression?.statement==='string'?value.core_expression.statement:(typeof value.statement==='string'?value.statement:''),
      form:{term:term(value.form)},
      answer:{term:term(value.answer_kind)},
      method:{term:term(value.method.method),componentCount:rows(value.method.components).length},
      boundaries:{state:value.boundaries?.state},
      misuse:{state:value.misuse?.state},
      exceptions:{state:value.exceptions?.state},
      specimenCounts:{
        boundaries:itemCount(value.boundaries),
        misuses:itemCount(value.misuse),
        reasons:nodes.filter(node=>node.role==='reason'&&(node.value.judgment_ref===judgmentId||reasonIds.has(node.value.id))).length
      }
    });
  }
  return {status:'available',data:profiles};
}

self.addEventListener('message',async ({data})=>{
  const {id,method,args,options}=data;
  if(method==='cancel'){operations.get(id)?.abort();return;}
  if(!methods.has(method))return;
  const controller=new AbortController();
  operations.set(id,controller);
  try{
    const handler=method==='readSpecimenProfiles'?readSpecimenProfiles:source[method].bind(source);
    const result=await handler(...args,{...options,signal:controller.signal});
    const transfer=result?.status==='available'&&result?.data?.bytes instanceof Uint8Array&&result.data.bytes.buffer instanceof ArrayBuffer
      ?[result.data.bytes.buffer]
      :[];
    self.postMessage({id,result},transfer);
  }catch{
    self.postMessage({id,result:{status:'failed',error:{code:'reader.line-operation-failed'}}});
  }finally{
    if(method==='openUnlocked'&&args?.[1]?.plaintextEntryBytes instanceof Uint8Array){
      args[1].plaintextEntryBytes.fill(0);
    }
    operations.delete(id);
  }
});
self.postMessage({ready:true,policy:source.policy});
