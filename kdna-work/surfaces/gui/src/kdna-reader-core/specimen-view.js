// Whole-Asset Structural Atlas Stage (资产 -> 视图).
// Strictly factual structural projections derived dynamically from the opened .kdna asset:
// zero invented quality scores, zero bio-jargon, and zero individual issue questions/summaries.
import {getLanguage,t} from './i18n.mjs';
import {label as termLabel} from './labels-i18n.mjs';
import {onViewStyleChange as onSettingsChange,resolveViewStyle} from './view-styles.mjs';

const EXTRA_TERM_ZH=Object.freeze({
  comparison:'比较判断',
  recommendation:'建议指引',
  explanation:'机制解释',
  procedure:'操作流程',
  criteria:'判准条件',
  scope_boundary:'范围边界',
  hypothesis:'研究假设'
});

const REL_SHORT_ZH=Object.freeze({
  complement:'补充',
  qualify:'限定',
  support:'支持',
  conflict:'分歧'
});

const REL_SHORT_EN=Object.freeze({
  complement:'Complement',
  qualify:'Qualification',
  support:'Support',
  conflict:'Conflict'
});

const localizeTerm=v=>v?(Object.hasOwn(EXTRA_TERM_ZH,v)?t(EXTRA_TERM_ZH[v]):(termLabel(v)||String(v))):'';
const localizeRelShort=kind=>{
  if(getLanguage()==='en'&&Object.hasOwn(REL_SHORT_EN,kind))return REL_SHORT_EN[kind];
  if(Object.hasOwn(REL_SHORT_ZH,kind))return REL_SHORT_ZH[kind];
  return localizeTerm(kind)||String(kind||'');
};

const pad2=v=>String(v).padStart(2,'0');
const E=v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const clamp=(v,lo,hi)=>Math.max(lo,Math.min(hi,v));
const fmt1=v=>{
  const r=Math.round((Number(v)||0)*10)/10;
  return Number.isInteger(r)?String(r):r.toFixed(1);
};

function extractLeadSentence(jView){
  const core=typeof jView?.coreExpression==='string'
    ?jView.coreExpression
    :(jView?.coreExpression?.rows?.find?.(r=>r?.label==='statement')?.value?.text||'');
  const text=(typeof jView?.statement==='string'&&jView.statement.trim())?jView.statement:core;
  const raw=String(text||'').replace(/\s+/g,' ').trim();
  if(!raw)return '';
  if(raw.length<=210)return raw;
  const cut=raw.slice(0,210);
  const lastStop=Math.max(cut.lastIndexOf('。'),cut.lastIndexOf('！'),cut.lastIndexOf('？'),cut.lastIndexOf('. '));
  if(lastStop>=72)return cut.slice(0,lastStop+1).trim();
  return cut.trimEnd()+'…';
}

const FS_EXPAND_SVG='<span class="specimen-fs-icon is-expand" aria-hidden="true"><i></i><i></i></span>';
const FS_EXIT_SVG='<span class="specimen-fs-icon is-exit" aria-hidden="true"><i></i><i></i></span>';

function modeHintText(model){
  if(model.archetype==='prism')return t('层级结构视图 · {parents} 个层级关系',{parents:model.nonNullParents});
  if(model.archetype==='helix')return t('关联网络 · {edges} 条议题关联',{edges:model.relations.length});
  return t('独立条目 · {count} 条判断',{count:model.n});
}

function locusTelemetryText(row,total){
  return t('第 {idx}/{total} 条 · 关联 {deg} · 理由 {reasons} · 误用提醒 {misuses}',{
    idx:pad2(row.idx),
    total:pad2(total),
    deg:row.deg,
    reasons:row.reasonCount,
    misuses:row.misuseCount
  });
}

function extractEntryData(row){
  if(!row||typeof row!=='object')return null;
  if(row.body?.data?.data&&typeof row.body.data.data==='object')return row.body.data.data;
  if(Array.isArray(row.body?.data?.nodes)){
    const node=row.body.data.nodes.find(n=>n?.role==='material'||n?.role==='shared_declaration');
    if(node?.value&&typeof node.value==='object')return node.value;
  }
  if(row.body?.data&&typeof row.body.data==='object')return row.body.data;
  if(row.data&&typeof row.data==='object')return row.data;
  return row;
}

function resolveReadingSections(asset,whole,idToIdx){
  const candidates=[];
  const exts=whole?.data?.assetDeclaration?.extensions;
  if(Array.isArray(exts)){
    const node=exts.find(e=>e?.id==='extension:reading-sections'||e?.definition==='kdna.reading-sections/1');
    if(Array.isArray(node?.value?.sections))candidates.push(...node.value.sections);
    else if(Array.isArray(node?.sections))candidates.push(...node.sections);
  }
  if(!candidates.length&&Array.isArray(asset?.sections))candidates.push(...asset.sections);
  if(!candidates.length&&Array.isArray(asset?.data?.assetDeclaration?.sections))candidates.push(...asset.data.assetDeclaration.sections);
  if(!candidates.length&&Array.isArray(whole?.sections))candidates.push(...whole.sections);
  const out=[];
  for(const sec of candidates){
    if(!sec||typeof sec!=='object')continue;
    const rawIds=Array.isArray(sec.judgment_ids)?sec.judgment_ids:Array.isArray(sec.judgmentIds)?sec.judgmentIds:[];
    const indices=rawIds.map(id=>idToIdx.get(id)).filter(Boolean).sort((a,b)=>a-b);
    if(!indices.length)continue;
    const rawTitle=String(sec.title||'').trim();
    const cleaned=rawTitle
      .replace(/^\s*(?:第[一二三四五六七八九十百\d]+[部分章节篇]|[一二三四五六七八九十]+[、.·]|[IVXLCDM]+\.|Part\s+\d+\s*[·:\-])\s*/i,'')
      .split(/\s*[—–]\s*/)[0]
      .trim()||rawTitle;
    out.push({title:cleaned.length>36?cleaned.slice(0,33)+'...':cleaned,indices});
  }
  return out;
}

function parseOrganizationAspects(whole){
  const entries=[...(whole?.materialEntries||[]),...(whole?.assetMaterials||[])];
  const org=entries.find(m=>m?.id==='material:common-organization'||extractEntryData(m)?.id==='material:common-organization')
    ||entries.find(m=>{
      const d=extractEntryData(m);
      return d?.kind==='foundation'&&typeof d?.statement==='string'&&/[；;]/.test(d.statement)&&/[：:]/.test(d.statement);
    });
  const statement=extractEntryData(org)?.statement;
  if(typeof statement!=='string'||!statement.trim())return [];
  const firstSentence=statement.split(/[。.]\s*/)[0]||statement;
  const colonIdx=firstSentence.search(/[：:]/);
  const body=colonIdx>=0?firstSentence.slice(colonIdx+1):firstSentence;
  const clauses=body.split(/[；;]/).map(s=>s.trim().replace(/^(?:and|与|及)\s+/i,'')).filter(Boolean);
  if(clauses.length<2)return [];
  return clauses.map(clause=>{
    const stripped=clause.replace(/(?:解释|阐明).*$/,'').replace(/\s+explains\b.*$/i,'').trim();
    const label=stripped||clause;
    return label.length>44?label.slice(0,41)+'...':label;
  });
}

function parentRefId(raw){
  if(!raw)return null;
  if(typeof raw==='string')return raw;
  if(typeof raw==='object'){
    if(typeof raw.id==='string')return raw.id;
    if(typeof raw.judgment_ref==='string')return raw.judgment_ref;
    if(raw.target?.kind==='judgment'&&typeof raw.target.id==='string')return raw.target.id;
  }
  return null;
}

function resolveTermsFromView(jView){
  if(!jView)return {form:null,answer:null,method:null,decoded:false};
  const form=jView.form?.term||jView.declaredForm||(jView.formation?.conditions?.length?'rule':null);
  const answer=jView.answer?.term||jView.answer?.id||null;
  const method=jView.method?.term||jView.method?.id||null;
  return {form,answer,method,decoded:Boolean(form||answer||method)};
}

function tallyCategories(values){
  const counts=new Map();
  let total=0;
  for(const v of values){
    if(!v)continue;
    total++;
    counts.set(v,(counts.get(v)||0)+1);
  }
  const ranked=[...counts.entries()].sort((a,b)=>b[1]-a[1]);
  return {total,ranked,rankMap:new Map(ranked.map(([k],i)=>[k,i]))};
}

function roundPercentages(ranked,total){
  if(!total||!ranked.length)return [];
  const raw=ranked.map(([key,count])=>({
    key,count,
    exact:(count/total)*100,
    pct:Math.round((count/total)*100)
  }));
  let sum=raw.reduce((s,item)=>s+item.pct,0);
  if(sum>100){
    const order=[...raw].sort((a,b)=>(a.exact-Math.floor(a.exact))-(b.exact-Math.floor(b.exact))||a.count-b.count);
    for(const item of order){
      if(sum<=100)break;
      if(item.pct>1&&(item.exact%1)===0.5){item.pct--;sum--;}
    }
    for(const item of order){
      if(sum<=100)break;
      if(item.pct>1){item.pct--;sum--;}
    }
  }
  return raw;
}

export function buildSpecimenModel(asset,snap,whole,cachedJudgments){
  const catalog=Array.isArray(asset?.catalog)?asset.catalog:[];
  const n=catalog.length;
  const idToIdx=new Map(catalog.map((item,i)=>[item.id,i+1]));
  const wholeJudgments=new Map((whole?.judgments||[]).map(j=>[j.id,j]));
  const cached=new Map();
  if(cachedJudgments instanceof Map){
    for(const [k,v] of cachedJudgments.entries())cached.set(k,v);
  }else if(Array.isArray(cachedJudgments)){
    for(const [k,v] of cachedJudgments)cached.set(k,v);
  }
  if(snap?.current?.id)cached.set(snap.current.id,snap.current);

  const indexCounts=new Map();
  for(const entry of (whole?.data?.assetIndex||[])){
    if(entry?.owner?.kind!=='judgment'||typeof entry.owner.id!=='string')continue;
    let rec=indexCounts.get(entry.owner.id);
    if(!rec){
      rec={comp:0,bnd:0,mis:0,exc:0,rsn:0};
      indexCounts.set(entry.owner.id,rec);
    }
    const kind=entry.target?.kind;
    if(kind==='component')rec.comp++;
    else if(kind==='boundary')rec.bnd++;
    else if(kind==='misuse')rec.mis++;
    else if(kind==='exception')rec.exc++;
    else if(kind==='reason')rec.rsn++;
  }

  const relations=[];
  const deg=new Array(n+1).fill(0);
  const relByIdx=Array.from({length:n+1},()=>({qualify:0,support:0,complement:0,conflict:0}));
  const neighborsByIdx=Array.from({length:n+1},()=>[]);
  const edgeKeys=new Set();
  for(const rel of (whole?.relations||[])){
    const participants=Array.isArray(rel?.data?.participants)&&rel.data.participants.length
      ?rel.data.participants.map(p=>p.judgment_ref)
      :Array.isArray(rel?.owners)?rel.owners:[];
    const ids=participants.filter(id=>idToIdx.has(id));
    if(ids.length<2)continue;
    const fromIdx=idToIdx.get(ids[0]),toIdx=idToIdx.get(ids[1]);
    if(!fromIdx||!toIdx||fromIdx===toIdx)continue;
    const kind=rel?.data?.kind?.term||(rel?.content?.rows||[]).find(r=>r.label==='关系')?.value?.text||'complement';
    const key=`${Math.min(fromIdx,toIdx)}:${Math.max(fromIdx,toIdx)}:${kind}`;
    if(edgeKeys.has(key))continue;
    edgeKeys.add(key);
    relations.push({fromIdx,toIdx,kind});
    deg[fromIdx]++;deg[toIdx]++;
    if(Object.hasOwn(relByIdx[fromIdx],kind))relByIdx[fromIdx][kind]++;
    if(Object.hasOwn(relByIdx[toIdx],kind))relByIdx[toIdx][kind]++;
    neighborsByIdx[fromIdx].push({idx:toIdx,id:catalog[toIdx-1]?.id||'',kind,question:String(catalog[toIdx-1]?.question||'').trim()});
    neighborsByIdx[toIdx].push({idx:fromIdx,id:catalog[fromIdx-1]?.id||'',kind,question:String(catalog[fromIdx-1]?.question||'').trim()});
  }
  for(const list of neighborsByIdx)list.sort((a,b)=>a.idx-b.idx);

  const parentLinks=[];
  const parentOfIdx=new Array(n+1).fill(0);
  for(let i=0;i<n;i++){
    const item=catalog[i];
    const jView=cached.get(item.id)||wholeJudgments.get(item.id)||null;
    const pId=parentRefId(item.parentRef)||parentRefId(jView?.parentRef)||parentRefId(jView?.data?.parentRef);
    const pIdx=pId?idToIdx.get(pId)||0:0;
    if(pIdx&&pIdx!==i+1){
      parentOfIdx[i+1]=pIdx;
      parentLinks.push({fromIdx:pIdx,toIdx:i+1});
    }
  }
  const nonNullParents=parentLinks.length;

  const rows=catalog.map((item,i)=>{
    const idx=i+1;
    const jView=cached.get(item.id)||wholeJudgments.get(item.id)||null;
    const idxC=indexCounts.get(item.id);
    const {form,answer,method,decoded}=resolveTermsFromView(jView);
    const compCount=jView?(jView.components?.length??jView.method?.componentCount??idxC?.comp??0):(idxC?.comp??0);
    const boundItems=jView?.specimenCounts?.boundaries??jView?.boundaries?.items?.length;
    const boundCount=jView?(Number.isFinite(boundItems)?boundItems:(jView.boundaries?.state==='provided'?Math.max(1,idxC?.bnd||0):0)):(idxC?.bnd??0);
    const misItems=jView?.specimenCounts?.misuses??jView?.misuse?.items?.length;
    const misuseCount=jView?(Number.isFinite(misItems)?misItems:(jView.misuse?.state==='provided'?Math.max(1,idxC?.mis||0):0)):(idxC?.mis??0);
    const exceptionProvided=jView?jView.exceptions?.state==='provided':(idxC?.exc??0)>0;
    const reasonCount=jView?(jView.specimenCounts?.reasons??jView.reasons?.length??idxC?.rsn??0):(idxC?.rsn??0);
    const hasGuard=jView
      ?(jView.boundaries?.state==='provided'||jView.misuse?.state==='provided'||boundCount>0||misuseCount>0)
      :(boundCount>0||misuseCount>0);
    const degree=deg[idx];
    const relMix=relByIdx[idx];
    const dominantRel=Object.entries(relMix).sort((a,b)=>b[1]-a[1]).find(([,c])=>c>0)?.[0]||null;
    const coupling=boundCount+misuseCount+2*degree;
    const reasoningDepth=compCount+reasonCount+(exceptionProvided?1:0);
    const weight=compCount+boundCount+misuseCount+reasonCount+2*degree;
    return {
      idx,id:item.id,
      question:String(item.question||'').trim(),
      statementLead:extractLeadSentence(jView),
      form,answer,method,decoded,
      compCount,boundCount,misuseCount,exceptionProvided,reasonCount,hasGuard,
      deg:degree,dominantRel,relCounts:{...relMix},neighbors:neighborsByIdx[idx],parentIdx:parentOfIdx[idx],
      coupling,reasoningDepth,weight,
      isHub:false,ch:1
    };
  });

  const maxDeg=rows.reduce((m,r)=>Math.max(m,r.deg),0);
  const hubMin=maxDeg>=3?(maxDeg>=6?maxDeg-1:maxDeg):Infinity;
  for(const row of rows)row.isHub=row.deg>=hubMin;
  const hubCount=rows.filter(r=>r.isHub).length;
  const maxCoupling=Math.max(1,...rows.map(r=>r.coupling));
  const maxReasoning=Math.max(1,...rows.map(r=>r.reasoningDepth));
  const maxReasonDepth=Math.max(1,...rows.map(r=>r.reasonCount+r.compCount));
  const maxGuardDepth=Math.max(1,...rows.map(r=>r.boundCount+r.misuseCount));
  const maxWeight=Math.max(1,...rows.map(r=>r.weight));

  const chapters=[];
  const readingSections=resolveReadingSections(asset,whole,idToIdx);
  if(readingSections.length>=2){
    let chNum=1;
    for(const sec of readingSections){
      for(const idx of sec.indices){
        if(rows[idx-1])rows[idx-1].ch=chNum;
      }
      chapters.push({
        id:chNum,
        start:sec.indices[0],
        end:sec.indices[sec.indices.length-1],
        title:sec.title||t('结构段落 {num}',{num:pad2(chNum)}),
      });
      chNum++;
    }
  }else if(nonNullParents>0){
    const rootOf=idx=>{
      let cur=idx;
      const seen=new Set();
      while(parentOfIdx[cur]&&!seen.has(cur)){seen.add(cur);cur=parentOfIdx[cur];}
      return cur;
    };
    const byRoot=new Map();
    for(const r of rows){
      const root=rootOf(r.idx);
      let list=byRoot.get(root);
      if(!list){list=[];byRoot.set(root,list);}
      list.push(r);
    }
    let chNum=1;
    for(const groupRows of byRoot.values()){
      const title=t('层级群组 {num}',{num:pad2(chNum)});
      for(const r of groupRows)r.ch=chNum;
      chapters.push({id:chNum,start:groupRows[0].idx,end:groupRows[groupRows.length-1].idx,title});
      chNum++;
    }
  }else{
    const orgAspects=parseOrganizationAspects(whole);
    const k=orgAspects.length>=2&&n>=orgAspects.length
      ?orgAspects.length
      :n===0?1:clamp(Math.ceil(n/9),1,8);
    for(let i=0;i<k;i++){
      const start=n===0?0:Math.floor((i*n)/k)+1;
      const end=n===0?0:Math.floor(((i+1)*n)/k);
      const title=orgAspects[i]||t('主题段落 {num}',{num:pad2(i+1)});
      for(let idx=start;idx<=end;idx++)if(rows[idx-1])rows[idx-1].ch=i+1;
      chapters.push({id:i+1,start,end,title});
    }
  }

  const decodedRows=rows.filter(r=>r.decoded);
  const decodedCount=decodedRows.length;
  const formTally=tallyCategories(decodedRows.map(r=>r.form));
  const answerTally=tallyCategories(decodedRows.map(r=>r.answer));
  const methodTally=tallyCategories(decodedRows.map(r=>r.method));
  const relTally=tallyCategories(relations.map(r=>r.kind));

  const ruleCount=decodedRows.filter(r=>r.form==='rule').length;
  const archetype=nonNullParents>0||(decodedCount>0&&ruleCount/decodedCount>=0.5)
    ?'prism'
    :relations.length>0?'helix':'astrolabe';

  const sharedDecls=whole?.sharedDeclarations||[];
  const matEntries=[...(whole?.materialEntries||[]),...(whole?.assetMaterials||[])];
  const foundations=matEntries.filter(m=>{const d=extractEntryData(m);return d?.kind==='foundation'||d?.kind==='premise';});
  const definitions=[...new Set([...(whole?.definitions||[]),...matEntries.filter(m=>extractEntryData(m)?.kind==='definition')])];
  const kernelTotal=sharedDecls.length+foundations.length+definitions.length;
  const hasSharedKernel=kernelTotal>0;

  const guardedCount=rows.filter(r=>r.hasGuard).length;
  const supportedCount=rows.filter(r=>r.decoded&&(r.reasonCount>0||r.compCount>0)).length;
  const totalComponents=rows.reduce((s,r)=>s+r.compCount,0);
  const totalReasons=rows.reduce((s,r)=>s+r.reasonCount,0);
  const totalLimits=rows.reduce((s,r)=>s+r.boundCount,0);
  const totalMisuses=rows.reduce((s,r)=>s+r.misuseCount,0);
  const totalGuards=totalLimits+totalMisuses;
  const connectedCount=rows.filter(r=>r.deg>0).length;
  const isolatedCount=Math.max(0,n-connectedCount);
  const exampleCount=(whole?.examples||[]).length;

  const assetIdLabel=String(asset?.id||asset?.metadata?.assetId||asset?.data?.assetDeclaration?.asset_id||'ASSET').toUpperCase();
  const assetTitle=String(asset?.title||asset?.metadata?.title||asset?.data?.assetDeclaration?.title||asset?.file?.name?.replace(/\.kdna$/i,'')||assetIdLabel).trim();
  const coreState=asset?.states?.core||asset?.readStates?.rows?.find?.(r=>r.label==='core')?.value?.text||'valid';
  const shortSha=String(asset?.file?.sha256||'').slice(0,8).toUpperCase()||'--------';

  return {
    n,rows,relations,parentLinks,chapters,archetype,hasSharedKernel,
    maxCoupling,maxReasoning,maxReasonDepth,maxGuardDepth,maxWeight,maxDeg,hubCount,nonNullParents,
    sharedCount:sharedDecls.length,foundationCount:foundations.length,defCount:definitions.length,kernelTotal,
    decodedCount,supportedCount,guardedCount,
    totalComponents,totalReasons,totalLimits,totalMisuses,totalGuards,
    connectedCount,isolatedCount,exampleCount,
    formTally,answerTally,methodTally,relTally,
    assetIdLabel,assetTitle,coreState,shortSha
  };
}

function buildTraitCallouts(model,{activeChapterId=0,focusedIdx=null}={}){
  const focusRow=focusedIdx?model.rows[focusedIdx-1]:null;
  const activeCh=activeChapterId>0?model.chapters.find(c=>c.id===activeChapterId):null;
  const scopeRows=activeCh?model.rows.filter(r=>r.ch===activeCh.id):model.rows;
  const n=scopeRows.length;
  const decodedRows=scopeRows.filter(r=>r.decoded);
  const decodedCount=decodedRows.length;
  const formTally=activeCh?tallyCategories(decodedRows.map(r=>r.form)):model.formTally;
  const answerTally=activeCh?tallyCategories(decodedRows.map(r=>r.answer)):model.answerTally;
  const methodTally=activeCh?tallyCategories(decodedRows.map(r=>r.method)):model.methodTally;
  const scopeIdxSet=activeCh?new Set(scopeRows.map(r=>r.idx)):null;
  const scopeRelations=activeCh
    ?model.relations.filter(rel=>scopeIdxSet.has(rel.fromIdx)||scopeIdxSet.has(rel.toIdx))
    :model.relations;
  const relTally=activeCh?tallyCategories(scopeRelations.map(r=>r.kind)):model.relTally;
  const nonNullParents=activeCh?scopeRows.filter(r=>r.parentIdx>0).length:model.nonNullParents;
  const connectedCount=scopeRows.filter(r=>r.deg>0).length;
  const pendingTxt=t('读取结构中 ({decoded}/{total})',{decoded:decodedCount,total:n});

  // 01 Form
  let formMain=pendingTxt,formSub='—';
  if(decodedCount>0&&formTally.total>0){
    const pcts=roundPercentages(formTally.ranked,formTally.total);
    const pending=n-decodedCount;
    if(pcts.length===1){
      const only=pcts[0];
      if(only.key==='conclusion'){
        formMain=t('结论型 100%');
        formSub=t('{count} 条结论',{count:only.count})+(pending>0?` · ${pending} ${t('待读取')}`:'');
      }else if(only.key==='rule'){
        formMain=t('规则型 100%');
        formSub=t('{count} 条规则',{count:only.count})+(pending>0?` · ${pending} ${t('待读取')}`:'');
      }else{
        formMain=`${localizeTerm(only.key)} 100%`;
        formSub=`${only.count}/${n}`;
      }
    }else{
      formMain=pcts.slice(0,2).map(x=>`${localizeTerm(x.key)} ${x.pct}%`).join(' · ');
      const cCnt=formTally.ranked.find(([k])=>k==='conclusion')?.[1]||0;
      const rCnt=formTally.ranked.find(([k])=>k==='rule')?.[1]||0;
      formSub=(cCnt||rCnt)
        ?t('{cCount} 结论 · {rCount} 规则',{cCount:cCnt,rCount:rCnt})+(pending>0?` · ${pending} ${t('待读取')}`:'')
        :pcts.map(x=>`${localizeTerm(x.key)} ${x.count}`).join(' · ');
    }
  }

  // 02 Answers
  let ansMain=pendingTxt,ansSub='—';
  if(decodedCount>0&&answerTally.total>0){
    const pcts=roundPercentages(answerTally.ranked,answerTally.total);
    ansMain=pcts.slice(0,2).map(x=>`${localizeTerm(x.key)} ${x.pct}%`).join(' · ');
    ansSub=pcts.slice(2,5).map(x=>`${localizeTerm(x.key)} ${x.pct}%`).join(' · ')||`${answerTally.total}/${n}`;
  }

  // 03 Basis / Method
  let mtdMain=pendingTxt,mtdSub='—';
  if(decodedCount>0&&methodTally.total>0){
    const pcts=roundPercentages(methodTally.ranked,methodTally.total);
    mtdMain=pcts.slice(0,2).map(x=>`${localizeTerm(x.key)} ${x.pct}%`).join(' · ');
    mtdSub=pcts.slice(2,5).map(x=>`${localizeTerm(x.key)} ${x.pct}%`).join(' · ')||`${methodTally.total}/${n}`;
  }

  // 04 Coupling / Relations
  let relMain,relSub;
  if(scopeRelations.length===0){
    if(nonNullParents>0){
      const pct=n?Math.round((nonNullParents/n)*100):0;
      relMain=t('层级派生 {pct}%',{pct});
      relSub=t('共 {count} 条父子关系',{count:nonNullParents});
    }else{
      relMain=t('独立结构');
      relSub=t('0 条跨判断关系');
    }
  }else{
    const pcts=roundPercentages(relTally.ranked,scopeRelations.length);
    relMain=pcts.slice(0,2).map(x=>`${localizeRelShort(x.key)} ${x.pct}%`).join(' · ');
    const tail=pcts.slice(2).map(x=>`${localizeRelShort(x.key)} ${x.pct}%`).join(' · ');
    relSub=tail
      ?`${tail}${t('（共 {count} 条关系）',{count:scopeRelations.length})}`
      :t('共 {count} 条关系 · {connected}/{total} 连通',{count:scopeRelations.length,connected:connectedCount,total:n});
  }

  const base=[
    {num:'01',kicker:t('01 表达形式'),main:formMain,sub:formSub,domTone:(formTally.ranked[0]?.[0]==='rule'?'is-tone-2':'is-form-conclusion')},
    {num:'02',kicker:t('02 回答类型'),main:ansMain,sub:ansSub,domTone:'is-tone-0'},
    {num:'03',kicker:t('03 判断依据'),main:mtdMain,sub:mtdSub,domTone:'is-tone-0'},
    {num:'04',kicker:t('04 议题关联'),main:relMain,sub:relSub,domTone:(scopeRelations.length>0?'is-tone-0':'is-isolated')}
  ];

  if(!focusRow)return base;

  const fFormTag=focusRow.decoded&&focusRow.form?localizeTerm(focusRow.form):t('待读取');
  const fFormTone=!focusRow.decoded?'is-pending':(focusRow.form==='rule'?'is-tone-2':'is-form-conclusion');
  const fAnsTag=focusRow.decoded&&focusRow.answer?localizeTerm(focusRow.answer):t('待读取');
  const fAnsTone=!focusRow.decoded?'is-pending':bandToneClass(model.answerTally.rankMap.get(focusRow.answer)??4);
  const fMtdTag=focusRow.decoded&&focusRow.method?localizeTerm(focusRow.method):t('待读取');
  const fMtdTone=!focusRow.decoded?'is-pending':bandToneClass(model.methodTally.rankMap.get(focusRow.method)??4);
  let fRelTag,fRelTone;
  if(focusRow.deg>0){
    fRelTag=focusRow.isHub
      ?t('枢纽 · {count} 关联',{count:focusRow.deg})
      :t('{count} 关联',{count:focusRow.deg});
    fRelTone=focusRow.isHub?'is-tone-2':(focusRow.dominantRel==='qualify'||focusRow.dominantRel==='support'?'is-tone-0':'is-tone-1');
  }else if(focusRow.parentIdx>0){
    fRelTag=`#${pad2(focusRow.parentIdx)}`;
    fRelTone='is-tone-1';
  }else{
    fRelTag=t('独立条目');
    fRelTone='is-isolated';
  }

  const focusMeta=[
    {tag:fFormTag,tone:fFormTone},
    {tag:fAnsTag,tone:fAnsTone},
    {tag:fMtdTag,tone:fMtdTone},
    {tag:fRelTag,tone:fRelTone}
  ];
  return base.map((row,i)=>({
    ...row,
    isFocus:true,
    focusTag:focusMeta[i].tag,
    focusTone:focusMeta[i].tone
  }));
}

function spectrumStatusText(model,{activeChapterId=0,focusedIdx=null,pending=false}={}){
  if(pending)return t('正在整理结构…');
  if(focusedIdx&&model.rows[focusedIdx-1])return t('#{idx} 特征',{idx:pad2(focusedIdx)});
  if(activeChapterId>0){
    const count=model.rows.filter(r=>r.ch===activeChapterId).length;
    return t('段落 {num} · {count} 条',{num:pad2(activeChapterId),count});
  }
  return t('内容分布');
}

function bandToneClass(rank,isPending=false){
  if(isPending)return 'is-pending';
  if(rank===0)return 'is-tone-0';
  if(rank===1)return 'is-tone-1';
  if(rank===2)return 'is-tone-2';
  if(rank===3)return 'is-tone-3';
  return 'is-tone-4';
}

function spectrumColumnTooltip(colIdx,model){
  const summarize=(tally,translateFn)=>tally.ranked.length
    ?tally.ranked.map(([k,c])=>`${translateFn(k)} ${c}`).join(' · ')
    :t('尚未读取');
  if(colIdx===1)return t('01 表达形式：{summary}',{summary:summarize(model.formTally,localizeTerm)});
  if(colIdx===2)return t('02 回答类型：{summary}',{summary:summarize(model.answerTally,localizeTerm)});
  if(colIdx===3)return t('03 判断依据：{summary}',{summary:summarize(model.methodTally,localizeTerm)});
  const relSummary=model.relations.length
    ?`${t('共 {count} 条关系 · {connected}/{total} 连通',{count:model.relations.length,connected:model.connectedCount,total:model.n})} (${summarize(model.relTally,localizeRelShort)})`
    :model.nonNullParents>0
      ?t('共 {count} 条父子关系',{count:model.nonNullParents})
      :t('0 条跨判断关系');
  return t('04 议题关联：{summary}',{summary:relSummary});
}

function overviewNeedsDetails(model,whole){
  return model.decodedCount<model.n||[...(whole?.materialEntries||[]),...(whole?.sharedDeclarations||[])].some(row=>row.expansionId&&!row.body);
}

function spectrumInnerHTML(model,{activeChapterId=0,focusedIdx=null,pending=false}={}){
  const callouts=buildTraitCallouts(model,{activeChapterId,focusedIdx});
  const activeCh=activeChapterId>0?model.chapters.find(c=>c.id===activeChapterId):null;

  const calloutsHtml=`<div class="specimen-trait-list">${callouts.map((c,i)=>
    `<div class="specimen-trait-row${c.isFocus?' is-focus-row':''}" data-specimen-callout="${i}">`
      +`<div class="specimen-trait-head">`
        +`<span class="specimen-mono specimen-trait-kicker">${E(c.kicker)}</span>`
        +(c.isFocus
          ?`<span class="specimen-trait-badge"><i class="specimen-trait-dot ${c.focusTone}" aria-hidden="true"></i>${E(c.focusTag)}</span>`
          :`<i class="specimen-trait-dot ${pending?'is-pending':c.domTone}" aria-hidden="true"></i>`)
      +`</div>`
      +`<strong class="specimen-trait-main">${pending?'—':E(c.main)}</strong>`
      +`<span class="specimen-trait-sub">${pending?'—':E(c.sub)}</span>`
      +`</div>`
  ).join('')}</div>`;

  const cols=[
    {num:'01',label:t('图谱·形态'),tip:spectrumColumnTooltip(1,model),clsFor:r=>{
      if(!r.decoded)return 'is-pending';
      return r.form==='rule'?'is-tone-2':'is-form-conclusion';
    }},
    {num:'02',label:t('图谱·回答'),tip:spectrumColumnTooltip(2,model),clsFor:r=>{
      if(!r.decoded)return 'is-pending';
      const rank=model.answerTally.rankMap.get(r.answer);
      return bandToneClass(rank??4);
    }},
    {num:'03',label:t('图谱·依据'),tip:spectrumColumnTooltip(3,model),clsFor:r=>{
      if(!r.decoded)return 'is-pending';
      const rank=model.methodTally.rankMap.get(r.method);
      return bandToneClass(rank??4);
    }},
    {num:'04',label:t('图谱·关系'),tip:spectrumColumnTooltip(4,model),clsFor:r=>{
      if(r.deg===0&&r.parentIdx===0)return 'is-isolated';
      if(r.isHub)return 'is-tone-2';
      if(r.dominantRel==='qualify'||r.dominantRel==='support')return 'is-tone-0';
      if(r.deg>0||r.parentIdx>0)return 'is-tone-1';
      return 'is-isolated';
    }}
  ];

  const probeTopPct=focusedIdx&&model.n>0
    ?(((focusedIdx-0.5)/model.n)*100).toFixed(3)
    :null;

  const bandsHtml=`<div class="specimen-bands-rack${focusedIdx?' has-focus':''}">`
    +`<div class="specimen-bands-nums">${cols.map(col=>`<span class="specimen-mono specimen-band-num">${col.num}</span>`).join('')}</div>`
    +`<div class="specimen-bands-cols">`
      +cols.map(col=>{
        const description=pending?t('正在整理结构…'):col.tip;
        const cells=model.rows.map(r=>{
          const dim=activeCh&&(r.idx<activeCh.start||r.idx>activeCh.end)?' is-dim':'';
          const foc=focusedIdx===r.idx?' is-focused':'';
          return `<i class="specimen-band-cell ${pending?'is-pending':col.clsFor(r)}${dim}${foc}" data-row-idx="${r.idx}"></i>`;
        }).join('');
        return `<div class="specimen-band-col" role="img" title="${E(description)}" aria-label="${E(description)}">${cells}</div>`;
      }).join('')
      +`<div class="specimen-band-probe" data-specimen-band-probe style="top:${probeTopPct??0}%"${probeTopPct===null?' hidden':''} aria-hidden="true"></div>`
    +`</div>`
    +`<div class="specimen-bands-lbls">${cols.map(col=>`<span class="specimen-mono specimen-band-lbl">${E(col.label)}</span>`).join('')}</div>`
  +`</div>`;

  return `${calloutsHtml}${bandsHtml}`;
}

function synthesizeAssetSignature(model){
  const isEn=getLanguage()==='en';
  let formTag;
  if(model.decodedCount===0){
    formTag=t('结构读取中');
  }else{
    const cCnt=model.formTally.ranked.find(([k])=>k==='conclusion')?.[1]||0;
    const rCnt=model.formTally.ranked.find(([k])=>k==='rule')?.[1]||0;
    if(cCnt/model.decodedCount>=0.85)formTag=t('结论主导');
    else if(rCnt/model.decodedCount>=0.85)formTag=t('规则主导');
    else formTag=t('结论与规则混合');
  }

  let ansTag;
  if(model.decodedCount===0||model.answerTally.ranked.length===0){
    ansTag=t('读取回答分布中');
  }else{
    const top=model.answerTally.ranked.slice(0,2).map(([k])=>localizeTerm(k));
    ansTag=top.length>=2?t('{a}与{b}',{a:top[0],b:top[1]}):top[0];
    if(isEn)ansTag=ansTag.toUpperCase();
  }

  const guardRate=model.n?model.guardedCount/model.n:0;
  let topoTag;
  if(model.relations.length>0&&guardRate>=0.7)topoTag=t('含边界的关联体系');
  else if(model.relations.length>0)topoTag=t('关联判断体系');
  else if(model.nonNullParents>0&&guardRate>=0.7)topoTag=t('含边界的层级体系');
  else if(model.nonNullParents>0)topoTag=t('层级判断体系');
  else if(guardRate>=0.7)topoTag=t('含边界的独立判断');
  else if(model.n<=2)topoTag=t('精简独立判断');
  else topoTag=t('独立判断条目');

  const headline=`${formTag} · ${ansTag} · ${topoTag}`;
  const metricsLine=t('{n} 判断 · {relations} 关联 · {reasons} 理由 · {guards} 边界与提醒',{
    n:model.n,
    relations:model.relations.length,
    reasons:model.totalReasons,
    guards:model.totalGuards
  });
  return {headline,metricsLine};
}

function topbarStatsText(model){
  const parts=[
    t('{count} 判断',{count:model.n}),
    t('{count} 关联',{count:model.relations.length}),
  ];
  if(model.totalReasons>0)parts.push(t('{count} 理由',{count:model.totalReasons}));
  if(model.totalGuards>0)parts.push(t('{count} 边界与提醒',{count:model.totalGuards}));
  return parts.join(' · ');
}

function plateStackInnerHTML(model){
  const sig=synthesizeAssetSignature(model);
  return `<div class="specimen-mono specimen-signature-kicker">`
    +`<span>${E(t('资产结构摘要'))}</span>`
    +`</div>`
    +`<div class="specimen-plate-black specimen-sig-primary">${E(sig.headline)}</div>`
    +`<div class="specimen-plate-black specimen-mono specimen-sig-metrics">${E(sig.metricsLine)}</div>`;
}

function globalTopologyTitle(model){
  if(model.archetype==='prism')return t('层级结构视图');
  if(model.archetype==='helix')return t('议题关联网络');
  return t('独立判断条目');
}

function headerKickerText(model,activeChapterId){
  if(activeChapterId===0)return `${t('整份资产结构')} // ${t('全局总览')}`;
  return `${t('整份资产结构')} // ${t('段落 {num} / {total}',{num:pad2(activeChapterId),total:pad2(model.chapters.length)})}`;
}

function headerTitleText(model,activeChapterId){
  if(activeChapterId===0)return globalTopologyTitle(model);
  return model.chapters.find(c=>c.id===activeChapterId)?.title||globalTopologyTitle(model);
}

function waveLegendHTML(model,focusedIdx){
  const row=focusedIdx?model.rows[focusedIdx-1]:null;
  if(row){
    const grounds=row.reasonCount+row.compCount;
    const guards=row.boundCount+row.misuseCount;
    return `<i class="specimen-dot-blue"></i>${E(t('本条依据'))} ${grounds} · <i class="specimen-dot-ink"></i>${E(t('本条边界'))} ${guards}`;
  }
  return `<i class="specimen-dot-blue"></i>${E(t('蓝=依据'))} · <i class="specimen-dot-ink"></i>${E(t('灰=边界'))}`;
}

function telemetryMetrics(model,{activeChapterId=0}={}){
  const activeCh=activeChapterId>0?model.chapters.find(c=>c.id===activeChapterId):null;
  const scopeRows=activeCh?model.rows.filter(r=>r.ch===activeCh.id):model.rows;
  const sn=scopeRows.length||1;
  const scopeConnected=scopeRows.filter(r=>r.deg>0).length;
  const scopeHubs=scopeRows.filter(r=>r.isHub).length;
  const scopeParents=scopeRows.filter(r=>r.parentIdx>0).length;
  const scopeReasons=scopeRows.reduce((s,r)=>s+r.reasonCount,0);
  const scopeComps=scopeRows.reduce((s,r)=>s+r.compCount,0);
  const scopeLimits=scopeRows.reduce((s,r)=>s+r.boundCount,0);
  const scopeMisuses=scopeRows.reduce((s,r)=>s+r.misuseCount,0);
  const avgReasons=scopeReasons/sn;
  const avgComps=scopeComps/sn;
  const avgLimits=scopeLimits/sn;
  const avgMisuses=scopeMisuses/sn;

  let firstLabel,firstSummary,firstPct;
  if(model.relations.length>0){
    firstLabel=activeCh?t('段落连通'):t('议题连通率');
    firstSummary=scopeHubs>0
      ?t('{connected}/{total} 连通 · {hubs} 枢纽',{connected:scopeConnected,total:scopeRows.length,hubs:scopeHubs})
      :t('{connected}/{total} 连通',{connected:scopeConnected,total:scopeRows.length});
    firstPct=scopeRows.length?Math.round((scopeConnected/scopeRows.length)*100):0;
  }else if(model.nonNullParents>0){
    firstLabel=t('层级派生');
    firstSummary=t('{parents}/{total} 派生关系',{parents:scopeParents,total:scopeRows.length});
    firstPct=scopeRows.length?Math.round((scopeParents/scopeRows.length)*100):0;
  }else{
    firstLabel=t('结构组成');
    firstSummary=t('{kernelTotal} 共同内核 · {examples} 示例',{kernelTotal:model.kernelTotal,examples:model.exampleCount});
    firstPct=model.n
      ?clamp(Math.round(((Math.min(model.n,model.exampleCount)+Math.min(13,model.kernelTotal))/(model.n+13))*100),14,100)
      :0;
  }

  const maxR=model.maxReasonDepth||1;
  const maxG=model.maxGuardDepth||1;
  const groundsAvg=avgReasons+avgComps;
  const guardsAvg=avgLimits+avgMisuses;
  const supportPct=groundsAvg>0?clamp(Math.round((groundsAvg/maxR)*100),10,100):0;
  const guardPct=guardsAvg>0?clamp(Math.round((guardsAvg/maxG)*100),10,100):0;

  const badge=model.decodedCount<model.n
    ?t('{decoded}/{total} 已读取',{decoded:model.decodedCount,total:model.n})
    :activeCh?t('段落 {num}',{num:pad2(activeCh.id)}):t('整份资产');

  return {
    badge,
    firstLabel,
    scaleSummary:firstSummary,
    scalePct:firstPct,
    reasoningLabel:activeCh?t('段落依据'):t('平均依据厚度'),
    reasoningSummary:t('均值 {reasons} 理由 · {components} 组件',{reasons:fmt1(avgReasons),components:fmt1(avgComps)}),
    supportPct,
    guardLabel:activeCh?t('段落边界'):t('平均边界密度'),
    guardSummary:t('均值 {limits} 限制 · {misuses} 提醒',{limits:fmt1(avgLimits),misuses:fmt1(avgMisuses)}),
    guardPct
  };
}

function focusCardInnerHTML(model,row,{locked=false,avgSupportPct=0,avgGuardPct=0}={}){
  const ch=model.chapters.find(c=>c.id===row.ch);
  const chLabel=ch?`${pad2(ch.id)} · ${ch.title}`:'';
  const grounds=row.reasonCount+row.compCount;
  const guards=row.boundCount+row.misuseCount;
  const groundsPct=grounds>0?clamp(Math.round((grounds/(model.maxReasonDepth||1))*100),10,100):0;
  const guardsPct=guards>0?clamp(Math.round((guards/(model.maxGuardDepth||1))*100),10,100):0;
  const neighbors=row.neighbors||[];
  const maxChips=3;
  const shownNeighbors=neighbors.slice(0,maxChips);
  const extraCount=Math.max(0,neighbors.length-maxChips);
  const chipsHtml=shownNeighbors.length
    ?`<div class="specimen-focus-rels"><div class="specimen-rel-chips" role="group" aria-label="${E(t('关联议题'))}">${shownNeighbors.map(nb=>
      `<button type="button" class="specimen-rel-chip" data-specimen-focus-jump="${nb.idx}" title="${E(`#${pad2(nb.idx)} ${nb.question}`)}" aria-label="${E(t('跳转至第 {idx} 条议题',{idx:pad2(nb.idx)}))}">`
      +`<span>${E(localizeRelShort(nb.kind))}</span><b>#${pad2(nb.idx)}</b></button>`
    ).join('')}${extraCount>0?`<span class="specimen-mono specimen-rel-more">+${extraCount}</span>`:''}</div></div>`
    :`<div class="specimen-focus-rels"><span class="specimen-rel-empty">${E(t('无直接跨议题关联'))}</span></div>`;

  const actionRight=locked
    ?`<button type="button" class="specimen-unlock-btn" data-specimen-unlock title="${E(t('取消锁定'))}" aria-label="${E(t('取消锁定'))}">×</button>`
    :`<span class="specimen-focus-hint">${E(t('点击锁定'))}</span>`;

  return `<div class="specimen-focus-card${locked?' is-locked':''}" data-specimen-focus-card="${row.idx}">`
    +`<div class="specimen-well-body">`
      +`<div class="specimen-mono specimen-section-head specimen-focus-head">`
        +`<div class="specimen-focus-meta">`
          +`<strong class="specimen-focus-id">#${pad2(row.idx)} / ${pad2(model.n)}</strong>`
          +(chLabel?`<span class="specimen-focus-chapter" title="${E(chLabel)}">${E(chLabel)}</span>`:'')
          +(row.isHub?`<span class="specimen-hub-badge">${E(t('核心枢纽'))}</span>`:'')
        +`</div>`
        +actionRight
      +`</div>`
      +`<h3 class="specimen-focus-question" title="${E(row.question)}">${E(row.question||`#${pad2(row.idx)}`)}</h3>`
      +(row.statementLead?`<p class="specimen-focus-lead">${E(row.statementLead)}</p>`:'')
      +chipsHtml
    +`</div>`
    +`<div class="specimen-bottom-dock" data-specimen-bottom-dock>`
      +`<div class="specimen-focus-bars">`
        +`<div class="specimen-tel-row">`
          +`<div class="specimen-tel-meta"><span class="specimen-tel-label">${E(t('本条依据'))}</span><strong class="specimen-mono specimen-tel-val is-accent">${E(t('{reasons} 理由 · {components} 组件',{reasons:row.reasonCount,components:row.compCount}))}</strong></div>`
          +`<div class="specimen-bar-track"><div class="specimen-bar-fill is-accent" style="width:${groundsPct}%"></div>${avgSupportPct>0?`<i class="specimen-bar-avg-tick" style="left:${avgSupportPct}%" title="${E(t('全资产均值'))}"></i>`:''}</div>`
        +`</div>`
        +`<div class="specimen-tel-row">`
          +`<div class="specimen-tel-meta"><span class="specimen-tel-label">${E(t('本条边界'))}</span><strong class="specimen-mono specimen-tel-val is-orange">${E(t('{limits} 限制 · {misuses} 提醒',{limits:row.boundCount,misuses:row.misuseCount}))}</strong></div>`
          +`<div class="specimen-bar-track"><div class="specimen-bar-fill is-orange" style="width:${guardsPct}%"></div>${avgGuardPct>0?`<i class="specimen-bar-avg-tick" style="left:${avgGuardPct}%" title="${E(t('全资产均值'))}"></i>`:''}</div>`
        +`</div>`
      +`</div>`
      +`<div class="specimen-dock-footer">`
        +`<span class="specimen-mono specimen-dock-status${locked?' is-locked':''}">${E(locked?t('已锁定 · Esc 返回'):t('点击条纹锁定'))}</span>`
        +`<button type="button" class="specimen-open-judgment-btn" data-specimen-open-judgment="${E(row.id)}" title="${E(t('点击进入判断全文'))}">${E(t('阅读此判断'))}<span aria-hidden="true"> →</span></button>`
      +`</div>`
    +`</div>`
  +`</div>`;
}

function lowerPanelInnerHTML(model,{activeChapterId=0,focusedIdx=null,locked=false}={}){
  const globalTel=telemetryMetrics(model,{activeChapterId:0});
  const focusRow=focusedIdx?model.rows[focusedIdx-1]:null;
  if(focusRow){
    return focusCardInnerHTML(model,focusRow,{
      locked,
      avgSupportPct:globalTel.supportPct,
      avgGuardPct:globalTel.guardPct
    });
  }
  const tel=activeChapterId===0?globalTel:telemetryMetrics(model,{activeChapterId});
  const activeCh=activeChapterId>0?model.chapters.find(c=>c.id===activeChapterId):null;
  const scopeRows=activeCh?model.rows.filter(r=>r.ch===activeCh.id):model.rows;
  const hubs=scopeRows.filter(r=>r.isHub).slice(0,4);
  const firstJudgmentId=scopeRows[0]?.id||model.rows[0]?.id||'';
  const hubChipsHtml=hubs.length
    ?`<div class="specimen-hub-strip"><span class="specimen-mono specimen-hub-label">${E(t('核心枢纽'))}</span><div class="specimen-rel-chips">${hubs.map(h=>
      `<button type="button" class="specimen-rel-chip" data-specimen-focus-jump="${h.idx}" aria-label="${E(t('跳转至第 {idx} 条议题',{idx:pad2(h.idx)}))}"><b>#${pad2(h.idx)}</b><span>${E(t('{count} 条关联',{count:h.deg}))}</span></button>`
    ).join('')}</div></div>`
    :'';
  return `<div class="specimen-global-card">`
    +`<div class="specimen-well-body">`
      +`<div class="specimen-mono specimen-section-head">`
        +`<strong>${E(t('规模与边界概览'))}</strong>`
        +`<span data-specimen-decoded-badge>${E(tel.badge)}</span>`
      +`</div>`
      +`<div class="specimen-tel-row">`
        +`<div class="specimen-tel-meta">`
          +`<span class="specimen-tel-label">${E(tel.firstLabel)}</span>`
          +`<strong class="specimen-mono specimen-tel-val" data-specimen-scale-summary>${E(tel.scaleSummary)}</strong>`
        +`</div>`
        +`<div class="specimen-bar-track"><div class="specimen-bar-fill" data-specimen-scale-bar style="width:${tel.scalePct}%"></div></div>`
      +`</div>`
      +hubChipsHtml
      +`<p class="specimen-global-hint">${E(t('滑过左侧条纹、波形或分布条带均可实时预览，点击锁定；拖拽中间螺旋可自由旋转'))}</p>`
    +`</div>`
    +`<div class="specimen-bottom-dock" data-specimen-bottom-dock>`
      +`<div class="specimen-focus-bars">`
        +`<div class="specimen-tel-row">`
          +`<div class="specimen-tel-meta">`
            +`<span class="specimen-tel-label">${E(tel.reasoningLabel)}</span>`
            +`<strong class="specimen-mono specimen-tel-val is-accent" data-specimen-reasoning-summary>${E(tel.reasoningSummary)}</strong>`
          +`</div>`
          +`<div class="specimen-bar-track"><div class="specimen-bar-fill is-accent" data-specimen-reasoning-bar style="width:${tel.supportPct}%"></div></div>`
        +`</div>`
        +`<div class="specimen-tel-row">`
          +`<div class="specimen-tel-meta">`
            +`<span class="specimen-tel-label">${E(tel.guardLabel)}</span>`
            +`<strong class="specimen-mono specimen-tel-val is-orange" data-specimen-guard-summary>${E(tel.guardSummary)}</strong>`
          +`</div>`
          +`<div class="specimen-bar-track"><div class="specimen-bar-fill is-orange" data-specimen-guard-bar style="width:${tel.guardPct}%"></div></div>`
        +`</div>`
      +`</div>`
      +`<div class="specimen-dock-footer">`
        +`<span class="specimen-mono specimen-dock-status">${E(t('{n} 条判断 · {edges} 条关联',{n:model.n,edges:model.relations.length}))}</span>`
        +(firstJudgmentId?`<button type="button" class="specimen-open-judgment-btn is-subtle" data-specimen-open-judgment="${E(firstJudgmentId)}" title="${E(t('点击进入判断全文'))}">${E(t('进入判断阅读'))}<span aria-hidden="true"> →</span></button>`:'')
      +`</div>`
    +`</div>`
  +`</div>`;
}

export function renderSpecimenPage(asset,whole,{snap=null,cachedJudgments=null,activeChapterId=0,focusedIdx=null,deferOverview=false}={}){
  const model=buildSpecimenModel(asset,snap,whole,cachedJudgments);
  const overviewPending=deferOverview&&overviewNeedsDetails(model,whole);
  const {n,rows,chapters}=model;
  const corePill=model.coreState==='valid'
    ?t('文件完整可读')
    :t('文件校验：{state}',{state:String(model.coreState).toUpperCase()});
  const modeHint=modeHintText(model);

  const chapterButtonsHtml=
    `<button type="button" class="specimen-chap-btn${activeChapterId===0?' is-active':''}" data-specimen-chapter-jump="0" title="${E(t('全局视图（全部 {total} 项判断）',{total:n}))}" aria-label="${E(t('全局视图（全部 {total} 项判断）',{total:n}))}">${E(t('全局'))}</button>`
    +chapters.map(ch=>`<button type="button" class="specimen-chap-btn${activeChapterId===ch.id?' is-active':''}" data-specimen-chapter-jump="${ch.id}" title="${E(`${pad2(ch.id)} ${ch.title}`)}" aria-label="${E(`${pad2(ch.id)} ${ch.title}`)}">${pad2(ch.id)}</button>`).join('');

  const counterText=activeChapterId===0
    ?`${t('全局')} / ${pad2(chapters.length)}`
    :`${pad2(activeChapterId)} / ${pad2(chapters.length)}`;

  const bodyHtml=n===0
    ?`<div class="specimen-topbar specimen-mono"><strong>${E(model.assetTitle)}</strong><span>0</span></div>`
    :`<canvas class="specimen-backdrop-canvas" id="specimenBackdropCanvas" aria-hidden="true"></canvas>
      <div class="specimen-topbar">
        <div class="specimen-mono specimen-topbar-id" data-specimen-topbar-drag>
          <strong>${E(model.assetTitle)}</strong>
          <span data-specimen-topbar-stats>${E(topbarStatsText(model))}</span>
          <span class="specimen-verify-pill">${E(corePill)}</span>
        </div>
        <div class="specimen-topbar-right">
          <span class="specimen-mono specimen-topbar-sha">SHA ${E(model.shortSha)}</span>
          <button type="button" class="specimen-fs-btn" data-specimen-fullscreen aria-pressed="false" aria-label="${E(t('全屏查看视图'))}" title="${E(t('全屏查看视图'))}">${FS_EXPAND_SVG}<span data-specimen-fs-label>${E(t('全屏'))}</span></button>
        </div>
      </div>
      <div class="specimen-grid-body">
        <div class="specimen-right">
          <div class="specimen-right-top">
            <div class="specimen-right-controls">
              <div class="specimen-stepper" role="group" aria-label="${E(modeHint)}">
                <button type="button" data-specimen-chapter="-1" aria-label="${E(t('上一结构段'))}">◀</button>
                <span class="specimen-mono specimen-stepper-label" data-specimen-chapter-counter>${E(counterText)}</span>
                <button type="button" data-specimen-chapter="1" aria-label="${E(t('下一结构段'))}">▶</button>
              </div>
            </div>
            <div style="min-width:0;text-align:right;">
              <div class="specimen-mono specimen-part-kicker" data-specimen-part-kicker>${E(headerKickerText(model,activeChapterId))}</div>
              <h2 class="specimen-part-title" data-specimen-part-title>${E(headerTitleText(model,activeChapterId))}</h2>
            </div>
          </div>
          <div class="specimen-canvas-row">
            <div class="specimen-barcode" role="listbox" aria-label="${E(t('条目位置索引'))}">
              ${rows.map(row=>{
                const wPct=Math.round(28+(row.weight/model.maxWeight)*72);
                const cls='specimen-vbar'+(row.idx===focusedIdx?' is-active':'')+(row.isHub?' is-hub':'');
                const stats=locusTelemetryText(row,n);
                return `<button type="button" class="${cls}" style="width:${wPct}%" data-specimen-select="${E(row.id)}" data-specimen-idx="${row.idx}" title="${E(stats)}" aria-label="${E(stats)}"></button>`;
              }).join('')}
            </div>
            <div class="specimen-canvas-col">
              <div class="specimen-canvas-box" id="specimenStageBox">
                <canvas class="specimen-helix-canvas" id="specimenHelixCanvas"></canvas>
              </div>
            </div>
          </div>
          <div class="specimen-right-footer">
            <div class="specimen-mono specimen-hover-readout" id="specimenHoverReadout">${E(t('拖拽旋转 · 捏合/滚轮缩放 · 滑过左侧条纹预览，点击锁定'))}</div>
          </div>
        </div>

        <div class="specimen-left">
          <div class="specimen-module specimen-telemetry specimen-focus-top" data-specimen-lower-panel>
            ${lowerPanelInnerHTML(model,{activeChapterId,focusedIdx,locked:false})}
          </div>

          <div class="specimen-module">
            <div class="specimen-mono specimen-section-head">
              <strong>${E(t('结构概览'))}</strong>
              <span data-specimen-overview-status>${E(spectrumStatusText(model,{activeChapterId,focusedIdx,pending:overviewPending}))}</span>
            </div>
            <div class="specimen-spectrum-wrap" data-specimen-spectrum aria-busy="${overviewPending}">
              ${spectrumInnerHTML(model,{activeChapterId,focusedIdx,pending:overviewPending})}
            </div>
          </div>

          <div class="specimen-module">
            <div class="specimen-mono specimen-section-head">
              <strong>${E(t('依据与边界分布'))}</strong>
              <span class="specimen-wave-legend" data-specimen-wave-legend>${waveLegendHTML(model,focusedIdx)}</span>
            </div>
            <div class="specimen-chrom-box">
              <canvas class="specimen-chrom-canvas" id="specimenChromCanvas"></canvas>
            </div>
            <div class="specimen-chapter-strip" role="group" aria-label="${E(t('整份资产结构'))}">
              ${chapterButtonsHtml}
            </div>
          </div>
        </div>
      </div>`;

  return `<div class="asset-view-panel reading-page view-view specimen-view" id="assetViewPanel" role="tabpanel" aria-labelledby="page-view">`
    +`<section class="specimen-stage" data-specimen-stage data-specimen-archetype="${E(model.archetype)}" data-specimen-count="${n}" aria-label="${E(t('整份资产结构图谱'))}">${bodyHtml}</section>`
    +`</div>`;
}

function readPalette(){
  const dark=typeof document!=='undefined'&&document.documentElement?.dataset?.theme==='dark';
  return {
    halo:dark?'#060913':'#ffffff',
    ink:dark?'#e0e7ff':'#17191c',
    muted:dark?'#a5b4fc':'#53565c',
    quiet:dark?'#818cf8':'#767b85',
    ring:dark?'rgba(148,163,224,0.16)':'rgba(23,25,28,0.14)',
    accent:dark?'#22d3ee':'#002fa7',
    accentDim:dark?'rgba(34,211,238,0.16)':'rgba(0,47,167,0.11)',
    accentSoftFill:dark?'rgba(34,211,238,0.09)':'rgba(0,47,167,0.06)',
    accentMid:dark?'rgba(34,211,238,0.48)':'rgba(0,47,167,0.38)',
    accentGlow:dark?'rgba(103,232,249,0.92)':'rgba(0,47,167,0.92)',
    compArc:dark?'rgba(224,231,255,0.34)':'rgba(23,25,28,0.28)',
    orange:dark?'#c084fc':'#ea580c',
    orangeHalo:dark?'rgba(192,132,252,0.22)':'rgba(234,88,12,0.18)',
    orangeTether:dark?'rgba(192,132,252,0.26)':'rgba(234,88,12,0.22)'
  };
}

const lerp=(a,b,tVal)=>a+(b-a)*tVal;
const subV=(a,b)=>({x:a.x-b.x,y:a.y-b.y,z:a.z-b.z});
const normV=v=>{const l=Math.hypot(v.x,v.y,v.z)||1;return {x:v.x/l,y:v.y/l,z:v.z/l};};
const crossV=(a,b)=>({x:a.y*b.z-a.z*b.y,y:a.z*b.x-a.x*b.z,z:a.x*b.y-a.y*b.x});
const mixRgb=(a,b,tVal)=>[Math.round(lerp(a[0],b[0],tVal)),Math.round(lerp(a[1],b[1],tVal)),Math.round(lerp(a[2],b[2],tVal))];
const rgba=(c,a)=>`rgba(${c[0]},${c[1]},${c[2]},${clamp(a,0,1).toFixed(3)})`;

function fnv1a32(str){
  let h=0x811c9dc5;
  for(let i=0;i<str.length;i++){
    h^=str.charCodeAt(i);
    h=Math.imul(h,0x01000193);
  }
  return h>>>0;
}

function mulberry32(seed){
  let a=(seed>>>0)||1;
  return ()=>{
    a|=0;a=(a+0x6d2b79f5)|0;
    let x=Math.imul(a^(a>>>15),1|a);
    x=(x+Math.imul(x^(x>>>7),61|x))^x;
    return ((x^(x>>>14))>>>0)/4294967296;
  };
}

function getScenePalette(isDark){
  if(!isDark){
    return {
      isDark:false,
      bg:'#ffffff',
      mist:[164,180,206],
      ink:[23,25,28],
      inkMesh:[62,76,99],
      primary:[0,47,167],
      primaryBright:[29,78,216],
      primaryMesh:[24,70,205],
      accent:[234,88,12],
      accentBright:[249,115,22],
      accentMesh:[224,82,10],
      streamBase:[29,78,216],
      streamInk:[71,85,105],
      reticleRing:'rgba(23,25,28,0.13)',
      reticleTick:'rgba(23,25,28,0.36)',
      reticleText:'rgba(23,25,28,0.52)',
      orbitDot:[100,116,139],
      additive:false
    };
  }
  return {
    isDark:true,
    bg:'#060913',
    mist:[49,46,129],
    ink:[224,231,255],
    inkMesh:[129,140,248],
    primary:[34,211,238],
    primaryBright:[103,232,249],
    primaryMesh:[56,189,248],
    accent:[192,132,252],
    accentBright:[216,180,254],
    accentMesh:[168,85,247],
    streamBase:[165,180,252],
    streamInk:[99,102,241],
    reticleRing:'rgba(148,163,224,0.16)',
    reticleTick:'rgba(165,180,252,0.42)',
    reticleText:'rgba(165,180,252,0.62)',
    orbitDot:[129,140,248],
    additive:true
  };
}

function roleRgb(pal,role,bright=false){
  if(role===2)return bright?pal.accentBright:pal.accent;
  if(role===0)return bright?pal.primaryBright:pal.primary;
  return pal.ink;
}

function roleMeshRgb(pal,role){
  if(role===2)return pal.accentMesh;
  if(role===0)return pal.primaryMesh;
  return pal.inkMesh;
}

const TILT_ROLL=-0.21;
const TILT_PITCH=0.17;
export function rotateVector(x,y,z,rotY,tiltX){
  const cy0=Math.cos(rotY),sy0=Math.sin(rotY);
  const x1=x*cy0+z*sy0,z1=-x*sy0+z*cy0;
  const cr=Math.cos(TILT_ROLL),sr=Math.sin(TILT_ROLL);
  const x2=x1*cr-y*sr,y2=x1*sr+y*cr;
  const pitch=TILT_PITCH+tiltX,cp=Math.cos(pitch),sp=Math.sin(pitch);
  const y3=y2*cp-z1*sp,z3=y2*sp+z1*cp;
  return {x:x2,y:y3,z:z3};
}
export function projectPoint(x,y,z,rotY,tiltX,cx,cy,scale,fov=3.65){
  const r=rotateVector(x,y,z,rotY,tiltX);
  const p=fov/(fov+r.z);
  return {sx:cx+r.x*scale*p,sy:cy+r.y*scale*p,z:r.z,p};
}

export function buildTopologyScene(model){
  const n=model?.n||0;
  const chapters=model?.chapters||[];
  const emptyFrame=()=>({
    c:{x:0,y:0,z:0,phi:0,R:0,tp:0,rsn:0,trd:0,halfW:0,s:0.5},
    T:{x:0,y:1,z:0},
    radial:{x:1,y:0,z:0},
    binorm:{x:0,y:0,z:1},
    across:{x:0,y:0,z:1},
    surfNorm:{x:1,y:0,z:0}
  });
  if(n<=0){
    return {
      asset:{n:0,turns:0,chapters,relations:[],maxReasoning:1,rows:[]},
      n:0,
      turns:0,
      initialRotY:0,
      evalFrame:emptyFrame,
      strands:[],
      tipWisps:[],
      crestNodes:[],
      subNodes:[],
      stalks:[],
      fanEdges:[],
      featherCurves:[],
      knnEdges:[],
      facets:[],
      particles:[],
      streamRelations:[],
      outerOrbits:[],
      locusS:[]
    };
  }

  const rawRows=model.rows||[];
  const maxReasoning=Math.max(1,model.maxReasoning||1);
  const seed=fnv1a32(`${model.shortSha||''}:${model.assetIdLabel||''}:${n}`);
  const rng=mulberry32(seed);

  // Deterministic 3-role semantic partition across loci (never jitters across background hydration).
  const kernelSlots=new Set();
  const kernelCap=model.kernelTotal>0?Math.min(model.kernelTotal,Math.max(1,Math.ceil(n*0.28))):0;
  if(kernelCap>0){
    const ranked=[...rawRows].sort((a,b)=>
      ((b.isHub?1:0)-(a.isHub?1:0))
      ||((b.method==='tradeoff'?1:0)-(a.method==='tradeoff'?1:0))
      ||(b.weight-a.weight)
      ||(b.coupling-a.coupling)
      ||(b.reasoningDepth-a.reasoningDepth)
      ||(a.idx-b.idx)
    );
    for(const rk of ranked){
      if(kernelSlots.size>=kernelCap)break;
      kernelSlots.add(rk.idx);
    }
  }

  const rows=rawRows.map(r=>{
    const subTotal=r.compCount+r.reasonCount+r.boundCount+r.misuseCount+(r.exceptionProvided?1:0);
    const guardDepth=r.boundCount+r.misuseCount;
    const isKernelFocal=kernelSlots.has(r.idx)||r.isHub||(r.method==='tradeoff'&&r.deg>=(n<=16?2:3));
    let role=1;
    if(isKernelFocal){
      role=2;
    }else if(['guidance','stance','recommendation','procedure'].includes(r.answer)){
      role=0;
    }
    return {...r,subTotal,guardDepth,kernel:isKernelFocal,role};
  });

  const avgRsnNorm=rows.reduce((s,r)=>s+r.reasoningDepth/maxReasoning,0)/Math.max(1,n);
  const rsnNormStd=Math.sqrt(rows.reduce((s,r)=>s+((r.reasoningDepth/maxReasoning)-avgRsnNorm)**2,0)/Math.max(1,n));
  const bimodalBoost=clamp((rsnNormStd-0.22)/0.20,0,1);
  const baseTurns=n<=1?1.0:Math.min(2.25,1.0+0.76*Math.log(n)/Math.log(45));
  const turns=n<=1?1.0:Number((baseTurns+0.38*bimodalBoost).toFixed(2));

  const halfH=0.88;
  const baseR=n<=16?0.61:0.60;
  const totalTwist=turns*Math.PI*2;
  const phase0=-0.36*Math.PI;

  const locusS=rows.map((_,i)=>n===1?0.5:0.065+0.87*(i/(n-1)));
  const rawRsn=rows.map(r=>r.reasoningDepth/maxReasoning);
  const rawTrade=rows.map(r=>r.role===2?1.0:0.15);

  const smoothProfile=(arr,s,sigma=0.085)=>{
    if(n<=1)return arr[0]||0.5;
    let sumW=0,sumV=0;
    for(let i=0;i<n;i++){
      const d=(s-locusS[i])/sigma;
      const w=Math.exp(-0.5*d*d);
      sumW+=w;
      sumV+=w*arr[i];
    }
    return sumW>1e-6?sumV/sumW:0.5;
  };

  const zoneRoleAt=s=>{
    if(n<=1)return rows[0]?.role??0;
    const weights=[0,0,0];
    for(let i=0;i<n;i++){
      const d=(s-locusS[i])/0.075;
      weights[rows[i].role]+=Math.exp(-0.5*d*d);
    }
    if(weights[2]>=weights[0]&&weights[2]>=weights[1])return 2;
    if(weights[0]>=weights[1])return 0;
    return 1;
  };

  const taperAt=s=>Math.pow(Math.max(0.0005,Math.sin(Math.PI*clamp(s,0.001,0.999))),0.60);

  const evalSpine=s=>{
    const tp=taperAt(s);
    const rsn=smoothProfile(rawRsn,s);
    const trd=smoothProfile(rawTrade,s);
    const phi=s*totalTwist+phase0;
    const pinchFlare=n>=60?(0.42+0.92*rsn):(0.76+0.32*rsn);
    const R=baseR*tp*clamp(pinchFlare+0.12*trd,0.38,1.30);
    const y=-halfH+s*2*halfH;
    const x=Math.cos(phi)*R;
    const z=Math.sin(phi)*R;
    const pinchWave=0.22+0.78*Math.pow(Math.abs(Math.sin(phi*0.5+0.42)),0.68);
    const halfW=(0.068+0.175*rsn)*pinchWave*Math.pow(tp,0.58);
    return {x,y,z,phi,R,tp,rsn,trd,halfW,s};
  };

  const evalFrame=s=>{
    const c=evalSpine(s);
    const eps=0.003;
    const c2=evalSpine(clamp(s+eps,0,1));
    const c0=evalSpine(clamp(s-eps,0,1));
    const T=normV(subV(c2,c0));
    const radial=normV({x:Math.cos(c.phi),y:0,z:Math.sin(c.phi)});
    const binorm=normV(crossV(T,radial));
    const tilt=0.44*Math.sin(c.phi*0.5+0.6);
    const ct=Math.cos(tilt),st=Math.sin(tilt);
    const across={
      x:binorm.x*ct+radial.x*st,
      y:binorm.y*ct+radial.y*st,
      z:binorm.z*ct+radial.z*st
    };
    const surfNorm=normV(crossV(T,across));
    return {c,T,radial,binorm,across,surfNorm};
  };

  // Layer 1 + 3A-1: 36 longitudinal silk filaments with pinched-and-flared envelope
  const STRAND_COUNT=36;
  const STRAND_SAMPLES=136;
  const strands=[];
  for(let f=0;f<STRAND_COUNT;f++){
    const tNorm=f/(STRAND_COUNT-1);
    const uSigned=Math.sin((tNorm-0.5)*Math.PI);
    const phaseDrift=(f/STRAND_COUNT)*Math.PI*2;
    const pts=[];
    for(let m=0;m<=STRAND_SAMPLES;m++){
      const s=m/STRAND_SAMPLES;
      const fr=evalFrame(s);
      const weave=Math.cos(s*Math.PI*3.0+phaseDrift)*0.17;
      const u=clamp(uSigned+weave*(1-Math.abs(uSigned)*0.4),-1.04,1.04);
      const wOff=u*fr.c.halfW;
      const curlVol=Math.cos(u*Math.PI*0.5)*0.028*Math.sin(phaseDrift+s*Math.PI*2.2);
      const nOff=(Math.sin(s*Math.PI*4.0+phaseDrift)*0.014+curlVol)*fr.c.tp;
      pts.push({
        x:fr.c.x+fr.across.x*wOff+fr.surfNorm.x*nOff,
        y:fr.c.y+fr.across.y*wOff+fr.surfNorm.y*nOff,
        z:fr.c.z+fr.across.z*wOff+fr.surfNorm.z*nOff,
        s,
        u:uSigned,
        role:zoneRoleAt(s)
      });
    }
    strands.push({f,u:uSigned,isCore:Math.abs(uSigned)<0.36,pts});
  }

  // Layer 1C: Tapered wispy tip dots at s~0 and s~1 poles
  const tipWisps=[];
  [0,1].forEach(pole=>{
    for(let d=0;d<4;d++){
      const sTip=pole===0?(0.048-d*0.014):(0.952+d*0.014);
      const fr=evalFrame(clamp(sTip,0.002,0.998));
      const role=rows[pole===0?0:n-1].role;
      tipWisps.push({
        x:fr.c.x+(rng()-0.5)*0.016,
        y:fr.c.y+(pole===0?-d*0.012:d*0.012),
        z:fr.c.z+(rng()-0.5)*0.016,
        r:1.55-d*0.28,
        alpha:0.72-d*0.16,
        role
      });
    }
  });

  // Layer 2: Crest nodes + diversity-balanced skyward canopy anchors + internal facet lattice
  const anchorBudget=n===1?1:n<=16?4:n>=60?11:9;
  const minCanopyGap=n<=16?0.17:n>=60?0.075:0.085;
  const rankedAnchors=rows.map((row,idx)=>({
    idx:row.idx,
    s:locusS[idx],
    role:row.role,
    score:(row.isHub?24:0)+row.subTotal*2.2+row.deg*2.8+(row.kernel?6:0)
  })).filter(c=>n<=2||(c.s>=0.14&&c.s<=0.87)).sort((a,b)=>b.score-a.score);

  const canopyAnchorSet=new Set();
  const pickedS=[];
  const rolePickedCount=[0,0,0];
  const remaining=[...rankedAnchors];
  while(canopyAnchorSet.size<anchorBudget&&remaining.length>0){
    let bestI=-1,bestAdj=-1e9;
    for(let q=0;q<remaining.length;q++){
      const cand=remaining[q];
      if(pickedS.some(ps=>Math.abs(ps-cand.s)<minCanopyGap))continue;
      const adj=cand.score-rolePickedCount[cand.role]*14;
      if(adj>bestAdj){bestAdj=adj;bestI=q;}
    }
    if(bestI<0)break;
    const chosen=remaining.splice(bestI,1)[0];
    canopyAnchorSet.add(chosen.idx);
    pickedS.push(chosen.s);
    rolePickedCount[chosen.role]++;
  }

  const crestNodes=[];
  const subNodes=[];
  const stalks=[];
  const fanEdges=[];
  const featherCurves=[];

  for(let i=0;i<n;i++){
    const row=rows[i];
    const s=locusS[i];
    const fr=evalFrame(s);
    const uCycle=[0.76,-0.64,0.30,-0.84,0.90,-0.26];
    const uCrest=canopyAnchorSet.has(row.idx)
      ?(0.48+rng()*0.42)*(i%2===0?1:-1)
      :clamp(uCycle[i%uCycle.length]+(rng()-0.5)*0.22,-0.92,0.96);
    const ridgeOffset=uCrest*fr.c.halfW;
    const vDepth=(rng()-0.5)*0.032*fr.c.tp;
    const outwardBump=canopyAnchorSet.has(row.idx)?0.022:0.008;
    const px=fr.c.x+fr.across.x*ridgeOffset+fr.radial.x*outwardBump+fr.surfNorm.x*vDepth;
    const py=fr.c.y+fr.across.y*ridgeOffset+(s-0.5)*0.008+fr.surfNorm.y*vDepth;
    const pz=fr.c.z+fr.across.z*ridgeOffset+fr.radial.z*outwardBump+fr.surfNorm.z*vDepth;

    const node={
      idx:row.idx,ch:row.ch,s,phi:fr.c.phi,R:fr.c.R,
      role:row.role,isHub:row.isHub,kernel:row.kernel,weight:row.weight,row,
      isCanopy:canopyAnchorSet.has(row.idx),
      x:px,y:py,z:pz,
      rx:fr.radial.x,ry:fr.radial.y,rz:fr.radial.z
    };
    crestNodes.push(node);

    // 4-6 internal lattice star-dust nodes per locus (0.72-1.16px)
    const internalCount=canopyAnchorSet.has(row.idx)?4:(n>=60?4:n<=16?6:5);
    const regRole=zoneRoleAt(s);
    for(let k=0;k<internalCount;k++){
      const uSub=clamp(-0.92+(k/Math.max(1,internalCount-1))*1.86+(rng()-0.5)*0.24,-0.95,0.98);
      const sOff=(rng()-0.5)*0.030;
      const fSub=evalFrame(clamp(s+sOff,0.03,0.97));
      const vSub=(rng()-0.5)*0.056*fSub.c.tp;
      const radLift=0.006+rng()*0.020;
      const sx=fSub.c.x+fSub.across.x*(uSub*fSub.c.halfW)+fSub.surfNorm.x*vSub+fSub.radial.x*radLift;
      const sy=fSub.c.y+fSub.across.y*(uSub*fSub.c.halfW)+fSub.surfNorm.y*vSub+(rng()-0.5)*0.016;
      const sz=fSub.c.z+fSub.across.z*(uSub*fSub.c.halfW)+fSub.surfNorm.z*vSub+fSub.radial.z*radLift;
      const isGuard=k===internalCount-1;
      const subRole=(rng()<0.72)?row.role:regRole;
      subNodes.push({
        idx:row.idx,ch:row.ch,s:clamp(s+sOff,0.03,0.97),
        phi:fSub.c.phi,R:fSub.c.R,rx:fSub.radial.x,rz:fSub.radial.z,
        role:subRole,isGuard,isFanTip:false,
        r:0.72+rng()*0.44,x:sx,y:sy,z:sz
      });
    }

    // Upgrade (C): tangential-flow S-curved cubic Bezier feather canopies
    if(canopyAnchorSet.has(row.idx)){
      const fanTotal=Math.max(7,Math.min(11,Math.round(row.subTotal*0.85)+(row.isHub?2:1)));
      const poleTaper=(s<0.09||s>0.91)?0.78:1.0;
      const maxReach=(0.165+0.082*clamp(row.guardDepth/6,0.2,1.0)+(row.isHub?0.025:0))*(0.68+0.32*fr.c.tp)*poleTaper;
      const flowT=fr.T;
      const flowDir=normV({
        x:flowT.x*0.72+fr.radial.x*0.28,
        y:flowT.y*0.72+fr.radial.y*0.28,
        z:flowT.z*0.72+fr.radial.z*0.28
      });
      const rawSide=crossV(flowDir,fr.surfNorm);
      const featherSide=Math.hypot(rawSide.x,rawSide.y,rawSide.z)>1e-5?normV(rawSide):normV(fr.across);
      const rawLift=crossV(featherSide,flowDir);
      const featherLift=Math.hypot(rawLift.x,rawLift.y,rawLift.z)>1e-5?normV(rawLift):normV(fr.surfNorm);
      const featherReach=maxReach*0.80;
      const ribCount=Math.max(6,Math.min(9,Math.round(fanTotal*0.8)));

      for(let fIdx=0;fIdx<ribCount;fIdx++){
        const frac=ribCount<=1?0:(fIdx/(ribCount-1))-0.5;
        const sweepAng=frac*0.48+(rng()-0.5)*0.08;
        const ribLen=featherReach*(0.38+0.62*(0.35+0.65*rng()))*(0.82+0.18*Math.cos(frac*Math.PI));
        const tip={
          x:px+flowDir.x*Math.cos(sweepAng)*ribLen+featherSide.x*Math.sin(sweepAng)*ribLen*0.52+featherLift.x*0.018*ribLen,
          y:py+flowDir.y*Math.cos(sweepAng)*ribLen+featherSide.y*Math.sin(sweepAng)*ribLen*0.44,
          z:pz+flowDir.z*Math.cos(sweepAng)*ribLen+featherSide.z*Math.sin(sweepAng)*ribLen*0.52+featherLift.z*0.018*ribLen
        };
        const c1={
          x:px+flowT.x*ribLen*0.44+flowDir.x*ribLen*0.12,
          y:py+flowT.y*ribLen*0.44+flowDir.y*ribLen*0.12,
          z:pz+flowT.z*ribLen*0.44+flowDir.z*ribLen*0.12
        };
        const c2={
          x:lerp(px,tip.x,0.72)+featherSide.x*Math.sin(sweepAng)*ribLen*0.14+featherLift.x*0.010,
          y:lerp(py,tip.y,0.72)+featherSide.y*Math.sin(sweepAng)*ribLen*0.10,
          z:lerp(pz,tip.z,0.72)+featherSide.z*Math.sin(sweepAng)*ribLen*0.14+featherLift.z*0.010
        };
        featherCurves.push({
          idx:row.idx,ch:row.ch,role:row.role,
          isPrimary:Math.abs(frac)<0.22,
          s,
          p0:{x:px,y:py,z:pz},
          c1,c2,p3:tip
        });
        const tipAlpha=clamp(0.40+0.32*(1-Math.abs(frac)*1.6),0.30,0.72);
        subNodes.push({
          idx:row.idx,ch:row.ch,s:clamp(s+(tip.y-py)*0.08,0.03,0.97),
          phi:fr.c.phi,R:fr.c.R,rx:fr.radial.x,rz:fr.radial.z,
          role:row.role,isGuard:fIdx>=Math.round(ribCount*0.65),isFanTip:true,
          tipAlpha,
          r:0.55+rng()*0.27,
          x:tip.x,y:tip.y,z:tip.z
        });
      }
    }
  }

  // Strict longitudinal k-NN facet crystal mesh (anti-chord guard prevents hollow cross-bay cuts)
  const meshPool=[
    ...crestNodes.map(c=>({x:c.x,y:c.y,z:c.z,s:c.s,R:c.R,rx:c.rx,rz:c.rz,role:c.role,idx:c.idx,ch:c.ch,isCrest:true})),
    ...subNodes.filter(sn=>!sn.isFanTip).map(s=>({x:s.x,y:s.y,z:s.z,s:s.s,R:s.R,rx:s.rx,rz:s.rz,role:s.role,idx:s.idx,ch:s.ch,isCrest:false}))
  ];
  const knnEdges=[];
  const knnPairs=[];
  const seenEdge=new Set();
  const dsMax=Math.max(0.105,(0.87/Math.max(1,n-1))*2.45);
  const dMax=n<=16?0.38:(n>=60?0.24:0.28);
  for(let i=0;i<meshPool.length;i++){
    const a=meshPool[i];
    const candidates=[];
    for(let j=0;j<meshPool.length;j++){
      if(i===j)continue;
      const b=meshPool[j];
      if(Math.abs(a.s-b.s)>dsMax)continue;
      if((a.rx*b.rx+a.rz*b.rz)<0.35)continue;
      const d=Math.hypot(a.x-b.x,a.y-b.y,a.z-b.z);
      if(d<0.008||d>dMax)continue;
      const mx=(a.x+b.x)*0.5,mz=(a.z+b.z)*0.5;
      const midR=Math.hypot(mx,mz);
      const targetR=(a.R+b.R)*0.5;
      if(midR<targetR*0.68)continue;
      candidates.push({j,d});
    }
    candidates.sort((u,v)=>u.d-v.d);
    const limitK=a.isCrest?6:4;
    for(let k=0;k<Math.min(limitK,candidates.length);k++){
      const j=candidates[k].j;
      const lo=Math.min(i,j),hi=Math.max(i,j);
      const key=`${lo}:${hi}`;
      if(seenEdge.has(key))continue;
      seenEdge.add(key);
      knnPairs.push([lo,hi]);
      const b=meshPool[j];
      knnEdges.push({
        ax:a.x,ay:a.y,az:a.z,bx:b.x,by:b.y,bz:b.z,
        sMid:(a.s+b.s)*0.5,
        role:a.role===2||b.role===2?2:a.role,
        alphaFactor:clamp(1-(candidates[k].d/dMax),0.20,1),
        idxA:a.idx,idxB:b.idx,chA:a.ch,chB:b.ch
      });
    }
  }

  // Upgrade (C) Part 2: Extract up to 132 translucent micro-crystal facets along the S-ribbon
  const adj=Array.from({length:meshPool.length},()=>[]);
  const adjSet=Array.from({length:meshPool.length},()=>new Set());
  for(const [lo,hi] of knnPairs){
    adj[lo].push(hi);
    adjSet[lo].add(hi);
  }
  const triCandidates=[];
  for(let i=0;i<meshPool.length;i++){
    const nbrs=adj[i];
    for(let aIdx=0;aIdx<nbrs.length;aIdx++){
      const j=nbrs[aIdx];
      for(let bIdx=aIdx+1;bIdx<nbrs.length;bIdx++){
        const k=nbrs[bIdx];
        const lo=Math.min(j,k),hi=Math.max(j,k);
        if(!adjSet[lo].has(hi))continue;
        const A=meshPool[i],B=meshPool[lo],C=meshPool[hi];
        const ab=subV(B,A),ac=subV(C,A);
        const cr=crossV(ab,ac);
        const area=0.5*Math.hypot(cr.x,cr.y,cr.z);
        if(area<0.0007)continue;
        const dMaxTri=Math.max(
          Math.hypot(ab.x,ab.y,ab.z),
          Math.hypot(ac.x,ac.y,ac.z),
          Math.hypot(C.x-B.x,C.y-B.y,C.z-B.z)
        );
        const regularity=area/(dMaxTri*dMaxTri);
        if(regularity<0.14)continue;
        const cxT=(A.x+B.x+C.x)/3,czT=(A.z+B.z+C.z)/3;
        const avgR=(A.R+B.R+C.R)/3;
        if(Math.hypot(cxT,czT)<avgR*0.65)continue;
        const sMid=(A.s+B.s+C.s)/3;
        const role=(A.role===2||B.role===2||C.role===2)?2:(A.role===0||B.role===0||C.role===0?0:1);
        triCandidates.push({
          a:A,b:B,c:C,sMid,role,
          nVec:normV(cr),
          regularity,
          idxA:A.idx,idxB:B.idx,idxC:C.idx,
          chA:A.ch,chB:B.ch,chC:C.ch
        });
      }
    }
  }
  const buckets=Array.from({length:8},()=>[]);
  for(const tc of triCandidates)buckets[clamp(Math.floor(tc.sMid*8),0,7)].push(tc);
  for(const b of buckets)b.sort((u,v)=>v.regularity-u.regularity);
  const facets=[];
  const targetFacets=Math.min(triCandidates.length,132);
  let cursor=0;
  while(facets.length<targetFacets){
    let pickedAny=false;
    for(let b=0;b<8&&facets.length<targetFacets;b++){
      if(cursor<buckets[b].length){
        facets.push(buckets[b][cursor]);
        pickedAny=true;
      }
    }
    if(!pickedAny)break;
    cursor++;
  }

  // Layer 3A-2: 380 ultra-fine in-stream micro-ions
  const PARTICLE_COUNT=380;
  const particles=[];
  for(let i=0;i<PARTICLE_COUNT;i++){
    const s0=0.02+rng()*0.96;
    const approxIdx=n<=1?0:clamp(Math.round(((s0-0.065)/0.87)*(n-1)),0,n-1);
    const locusApprox=rows[approxIdx];
    particles.push({
      s0,
      u:Math.sin((rng()-0.5)*Math.PI)*0.72,
      radialLift:(rng()-0.5)*0.014,
      speed:0.022+rng()*0.022,
      size:0.52+rng()*0.44,
      role:locusApprox.role,
      idx:locusApprox.idx,
      ch:locusApprox.ch
    });
  }

  // Layer 3B: In-stream relations (prism: relations + parentLinks; astrolabe: []; helix: relations)
  const rawRels=model.archetype==='astrolabe'
    ?[]
    :model.archetype==='prism'
      ?[
        ...(model.relations||[]).map(r=>({f:r.fromIdx,t:r.toIdx,k:r.kind||'support'})),
        ...(model.parentLinks||[]).map(l=>({f:l.fromIdx,t:l.toIdx,k:'parent'}))
      ]
      :(model.relations||[]).map(r=>({f:r.fromIdx,t:r.toIdx,k:r.kind||'support'}));

  const streamRelations=rawRels.map((rel,rIdx)=>{
    const a=crestNodes[rel.f-1];
    const b=crestNodes[rel.t-1];
    if(!a||!b)return null;
    const frA=evalFrame(a.s),frB=evalFrame(b.s);
    const offA=subV(a,frA.c),offB=subV(b,frB.c);
    const steps=Math.max(16,Math.min(48,Math.round(Math.abs(a.s-b.s)*85)+12));
    const pts=[];
    const uRel=((rIdx%5)-2)*0.25;
    for(let st=0;st<=steps;st++){
      const frac=st/steps;
      const s=lerp(a.s,b.s,frac);
      const fr=evalFrame(s);
      const env=Math.sin(Math.PI*frac);
      const sx=fr.c.x+lerp(offA.x,offB.x,frac)+fr.across.x*(uRel*fr.c.halfW*env)+fr.radial.x*(0.022*env);
      const sy=fr.c.y+lerp(offA.y,offB.y,frac);
      const sz=fr.c.z+lerp(offA.z,offB.z,frac)+fr.across.z*(uRel*fr.c.halfW*env)+fr.radial.z*(0.022*env);
      pts.push({x:sx,y:sy,z:sz,s});
    }
    return {
      f:rel.f,t:rel.t,k:rel.k,
      chA:a.ch,chB:b.ch,
      role:(a.role===2||b.role===2)?2:(rel.k==='complement'||rel.k==='parent'?1:0),
      pulsePhase:rng(),
      pts
    };
  }).filter(Boolean);

  // Layer 3C: 4 open sweeping helical companion stipple arcs
  const outerOrbits=[
    {sStart:0.08,sSpan:0.36,radMul:1.28,acrossBias:0.04,dots:42,satCount:2,speed:0.025,role:0},
    {sStart:0.28,sSpan:0.42,radMul:1.40,acrossBias:-0.05,dots:48,satCount:2,speed:-0.020,role:1},
    {sStart:0.52,sSpan:0.38,radMul:1.32,acrossBias:0.06,dots:44,satCount:1,speed:0.022,role:2},
    {sStart:0.16,sSpan:0.34,radMul:1.46,acrossBias:-0.03,dots:38,satCount:1,speed:-0.018,role:0}
  ];

  // Deterministic front-facing hero initial yaw w/ 8s look-ahead & wide S-silhouette span
  const spineSamples=[0.12,0.24,0.36,0.48,0.60,0.72,0.84,0.88].map(sv=>evalFrame(sv).c);
  const rmsXAt=yaw=>{
    let sumSq=0;
    for(const pt of spineSamples){
      const rv=rotateVector(pt.x,pt.y,pt.z,yaw,0.04);
      sumSq+=rv.x*rv.x;
    }
    return Math.sqrt(sumSq/spineSamples.length);
  };
  let maxRmsX=1e-6;
  for(let k=0;k<72;k++){
    const cand=(k/72)*Math.PI*2;
    const r=rmsXAt(cand);
    if(r>maxRmsX)maxRmsX=r;
  }
  const poseScore=yaw=>{
    let fgSum=0,wSum=0,cNum=0,cDen=0,allZ=0,allW=0;
    for(const cn of crestNodes){
      const wCenter=Math.exp(-Math.pow((cn.s-0.46)/0.25,2))*(1.0+(cn.isHub?1.3:0)+(cn.isCanopy?1.0:0)+(cn.kernel?0.6:0));
      const rv=rotateVector(cn.x,cn.y,cn.z,yaw,0.04);
      fgSum+=wCenter*(-rv.z);
      wSum+=wCenter;
      allZ+=wCenter*rv.z;
      allW+=wCenter;
      if(cn.s>=0.24&&cn.s<=0.68){
        cNum+=wCenter*rv.z;
        cDen+=wCenter;
      }
    }
    const baseFg=wSum>0?(fgSum/wSum):0;
    const centralZMean=cDen>0?(cNum/cDen):(allW>0?(allZ/allW):0);
    const spanRatio=rmsXAt(yaw)/maxRmsX;
    const centralPenalty=centralZMean>=-0.08?(8.0+(centralZMean+0.08)*10.0):0;
    const spanPenalty=spanRatio<0.84?(4.0*(0.84-spanRatio)):0;
    return baseFg*(0.65+0.35*spanRatio)+spanRatio*0.25-centralPenalty-spanPenalty;
  };
  let bestYaw=0,bestTotal=-Infinity;
  for(let k=0;k<72;k++){
    const cand=(k/72)*Math.PI*2;
    const total=0.56*poseScore(cand)+0.28*poseScore(cand+0.50)+0.16*poseScore(cand+1.05);
    if(total>bestTotal){
      bestTotal=total;
      bestYaw=cand;
    }
  }
  const initialRotY=Number(bestYaw.toFixed(4));

  return {
    asset:{n,turns,chapters,relations:rawRels,maxReasoning,rows},
    n,turns,initialRotY,evalFrame,strands,tipWisps,
    crestNodes,subNodes,stalks,fanEdges,featherCurves,knnEdges,facets,
    particles,streamRelations,outerOrbits,locusS
  };
}

function drawPolarReticle(ctx,cx,cy,radiusR,pal){
  ctx.save();
  ctx.strokeStyle=pal.reticleRing;
  ctx.lineWidth=1;
  ctx.beginPath();
  ctx.arc(cx,cy,radiusR,0,Math.PI*2);
  ctx.stroke();

  ctx.setLineDash([2.5,4]);
  ctx.beginPath();
  ctx.arc(cx,cy,radiusR*0.72,0,Math.PI*2);
  ctx.stroke();
  ctx.beginPath();
  ctx.moveTo(cx-radiusR*0.16,cy);ctx.lineTo(cx+radiusR*0.16,cy);
  ctx.moveTo(cx,cy-radiusR*0.16);ctx.lineTo(cx,cy+radiusR*0.16);
  ctx.stroke();
  ctx.setLineDash([]);

  for(let k=0;k<72;k++){
    const ang=(k/72)*Math.PI*2;
    const major=k%9===0;
    const r1=radiusR-(major?5.5:2.5);
    const r2=radiusR+(major?4:1);
    ctx.strokeStyle=major?pal.reticleTick:pal.reticleRing;
    ctx.beginPath();
    ctx.moveTo(cx+Math.cos(ang)*r1,cy+Math.sin(ang)*r1);
    ctx.lineTo(cx+Math.cos(ang)*r2,cy+Math.sin(ang)*r2);
    ctx.stroke();
  }
  ctx.font='9.5px "SFMono-Regular", ui-monospace, Menlo, monospace';
  ctx.fillStyle=pal.reticleText;
  ctx.textAlign='center';
  ctx.fillText('0° N',cx,cy-radiusR-7);
  ctx.fillText('180° S',cx,cy+radiusR+13);
  ctx.textAlign='left';
  ctx.fillText('90°',cx+radiusR+7,cy+3);
  ctx.textAlign='right';
  ctx.fillText('270°',cx-radiusR-7,cy+3);
  ctx.restore();
}

const HELIX_SKETCH_MS=2460;
const HELIX_REVEAL_MS=540;

function drawHelixArrival(ctx,scene,{cx,cy,scale,rotY,tiltX,pal},progress){
  const front=clamp(progress/.74,0,1);
  const reveal=front*front*(3-2*front);
  const fade=1-clamp((progress-.66)/.34,0,1);
  const strands=scene.strands||[];
  ctx.save();
  ctx.lineCap='round';
  for(let i=3;i<strands.length;i+=6){
    const points=strands[i].pts;
    const spread=reveal*(points.length-1)/2;
    const middle=(points.length-1)/2;
    const start=Math.floor(middle-spread);
    const end=Math.ceil(middle+spread);
    ctx.beginPath();
    for(let j=start;j<=end;j+=3){
      const point=points[j];
      const p=projectPoint(point.x,point.y,point.z,rotY,tiltX,cx,cy,scale);
      if(j===start)ctx.moveTo(p.sx,p.sy);
      else ctx.lineTo(p.sx,p.sy);
    }
    ctx.strokeStyle=rgba(pal.primary,.45*fade);
    ctx.lineWidth=.85;
    ctx.stroke();
    const head=points[i%12===3?start:end];
    const p=projectPoint(head.x,head.y,head.z,rotY,tiltX,cx,cy,scale);
    ctx.fillStyle=rgba(pal.primary,.85*fade);
    ctx.beginPath();
    ctx.arc(p.sx,p.sy,1.7,0,Math.PI*2);
    ctx.fill();
  }
  ctx.restore();
}

export function renderTopologicalHelix(ctx,w,h,scene,state={},nowSec=0){
  const tSec=Number.isFinite(nowSec)?nowSec:0;
  const pal=getScenePalette(state?.theme==='dark');
  ctx.clearRect(0,0,w,h);

  const cx=w*0.5;
  const cy=h*0.5;
  const minDim=Math.min(w,h);
  const tight=w<360;
  const reticleR=minDim*(tight?0.36:0.432);
  const scale=minDim*(tight?0.37:0.445);

  drawPolarReticle(ctx,cx,cy,reticleR,pal);
  if(!scene||scene.n<=0)return [];

  const {rotY=scene?.initialRotY??3.82,tiltX=0.04,activeChapterId=0,focusIdx=null,arrival=1}=state||{};
  if(arrival<1)drawHelixArrival(ctx,state.arrivalScene||scene,{cx,cy,scale,rotY,tiltX,pal},arrival);
  if(arrival<=.66)return [];
  ctx.save();
  if(arrival<1)ctx.globalAlpha=clamp((arrival-.66)/.34,0,1);
  const hasChap=activeChapterId>0;
  const hasFocus=focusIdx!==null;
  const focusMix=state?.focusMix!==undefined?clamp(state.focusMix,0,1):(hasFocus?1:0);
  const focusWeights=state?.focusWeights||null;
  const hasGrad=typeof ctx.createRadialGradient==='function';
  const hasBezier=typeof ctx.bezierCurveTo==='function';

  // Smooth per-locus spotlight weight + chapter focus factor
  const locusGain=idx=>{
    if(focusWeights&&focusWeights[idx]!==undefined)return clamp(focusWeights[idx],0.08,1.32);
    const cn=scene.crestNodes?.[idx-1];
    let sc=1.0;
    if(hasChap&&cn&&cn.ch!==activeChapterId)sc*=0.16;
    if(hasFocus&&idx!==focusIdx)sc*=0.34;
    return clamp(sc,0.08,1.32);
  };

  // Upgrade (E): Organic +/-1.4% harmonic radial breathing + ascending axial shimmer wave
  const breathPos=(x,y,z,s)=>{
    const br=1+0.014*Math.sin(tSec*1.2-s*4.5);
    return [x*br,y,z*br];
  };
  const proj=(x,y,z,s=0.5)=>{
    const [bx,by,bz]=breathPos(x,y,z,s);
    return projectPoint(bx,by,bz,rotY,tiltX,cx,cy,scale);
  };
  const sWave=(tSec*0.13)%1.35-0.17;
  const shimmerAt=s=>Math.exp(-Math.pow((s-sWave)/0.11,2));

  // Upgrade (A): True 3D Atmospheric Depth-of-Field (Aerial Perspective)
  const depthProps=z=>{
    const dT=clamp((0.68-z)/1.36,0,1);
    const alphaScale=pal.isDark
      ?(0.22+0.78*Math.pow(dT,1.35))
      :(0.58+0.42*Math.pow(dT,0.95));
    const widthScale=pal.isDark?(0.55+0.65*dT):(0.82+0.30*dT);
    const fogMix=(1-dT)*(pal.isDark?0.56:0.26);
    return {dT,alphaScale,widthScale,fogMix};
  };
  const fogRgb=(baseRgb,fogMix)=>mixRgb(baseRgb,pal.mist,fogMix);

  // Layer 3C: Open sweeping helical companion stipple arcs with zCam aerial depth
  ctx.save();
  for(const orb of (scene.outerOrbits||[])){
    for(let d=0;d<orb.dots;d++){
      const tArc=d/Math.max(1,orb.dots-1);
      const s=clamp(((orb.sStart+tArc*orb.sSpan+tSec*orb.speed)%0.90+0.90)%0.90+0.05,0.04,0.96);
      const fr=scene.evalFrame(s);
      const env=Math.sin(Math.PI*tArc);
      const lift=(orb.radMul-1.0)*fr.c.R*(0.65+0.35*env);
      const ox=fr.c.x+fr.radial.x*lift+fr.across.x*orb.acrossBias;
      const oy=fr.c.y+fr.across.y*orb.acrossBias;
      const oz=fr.c.z+fr.radial.z*lift+fr.across.z*orb.acrossBias;
      const pt=proj(ox,oy,oz,s);
      const dp=depthProps(pt.z);
      const isSat=d===Math.floor(orb.dots*0.36)||(orb.satCount>1&&d===Math.floor(orb.dots*0.72));
      const col=fogRgb(isSat?roleRgb(pal,orb.role,true):pal.orbitDot,dp.fogMix);
      const rad=(isSat?1.65:(d%2===0?0.84:0.56))*(0.75+0.35*dp.dT);
      ctx.fillStyle=rgba(col,dp.alphaScale*env*(isSat?(pal.isDark?0.84:0.90):(pal.isDark?0.40:0.44)));
      ctx.beginPath();
      ctx.arc(pt.sx,pt.sy,rad,0,Math.PI*2);
      ctx.fill();
    }
  }
  ctx.restore();

  ctx.save();
  if(pal.additive)ctx.globalCompositeOperation='lighter';

  // Layer 3A-1: 36 longitudinal silk spline filaments w/ shimmer wave & aerial depth
  for(const strand of (scene.strands||[])){
    const pts=strand.pts;
    for(let m=0;m<pts.length-1;m+=8){
      const endM=Math.min(pts.length-1,m+8);
      const midPt=pts[Math.floor((m+endM)/2)];
      const midS=midPt.s;
      const pMid=proj(midPt.x,midPt.y,midPt.z,midS);
      const dp=depthProps(pMid.z);
      const sh=shimmerAt(midS);
      let alpha=(pal.isDark?0.28:0.25)*Math.pow(Math.max(0.01,Math.sin(Math.PI*midS)),0.65)*(1-Math.abs(strand.u)*0.44);
      alpha*=(1+0.58*sh)*dp.alphaScale*(1-focusMix*0.45);
      if(hasChap){
        const chObj=scene.asset?.chapters?.find(c=>c.id===activeChapterId);
        if(chObj&&scene.locusS?.length){
          const sLo=scene.locusS[Math.max(0,(chObj.start||1)-1)]??0;
          const sHi=scene.locusS[Math.min(scene.locusS.length-1,(chObj.end||scene.locusS.length)-1)]??1;
          alpha*=(midS<sLo-0.04||midS>sHi+0.04)?0.24:1.38;
        }
      }
      const baseTone=mixRgb(
        strand.isCore?mixRgb(pal.streamBase,pal.primary,0.42):mixRgb(pal.streamInk,pal.primaryMesh,0.32),
        roleRgb(pal,midPt.role??0,sh>0.35),
        pal.isDark?0.44:0.34
      );
      const tone=fogRgb(mixRgb(baseTone,pal.primaryBright,sh*0.25),dp.fogMix);
      ctx.strokeStyle=rgba(tone,clamp(alpha,pal.isDark?0.012:0.035,pal.isDark?0.64:0.72));
      ctx.lineWidth=(pal.isDark?(strand.isCore?0.62:0.40):(strand.isCore?0.88:0.60))*dp.widthScale;
      ctx.beginPath();
      for(let k=m;k<=endM;k++){
        const pr=proj(pts[k].x,pts[k].y,pts[k].z,pts[k].s);
        if(k===m)ctx.moveTo(pr.sx,pr.sy);
        else ctx.lineTo(pr.sx,pr.sy);
      }
      ctx.stroke();
    }
  }

  // Upgrade (C) Part 2: ~130 translucent micro-crystal facets w/ grazing-angle normal shading
  for(const fc of (scene.facets||[])){
    const pA=proj(fc.a.x,fc.a.y,fc.a.z,fc.a.s);
    const pB=proj(fc.b.x,fc.b.y,fc.b.z,fc.b.s);
    const pC=proj(fc.c.x,fc.c.y,fc.c.z,fc.c.s);
    const zAvg=(pA.z+pB.z+pC.z)/3;
    const dp=depthProps(zAvg);
    const nRot=rotateVector(fc.nVec.x,fc.nVec.y,fc.nVec.z,rotY,tiltX);
    const facing=Math.abs(nRot.z);
    let chapSc=1.0;
    if(hasChap&&fc.chA!==activeChapterId&&fc.chB!==activeChapterId&&fc.chC!==activeChapterId)chapSc=0.20;
    let focSc=1.0-focusMix*0.62;
    if(hasFocus&&(fc.idxA===focusIdx||fc.idxB===focusIdx||fc.idxC===focusIdx))focSc=1.18;
    const baseFill=pal.isDark?(0.025+0.047*(1-facing)):(0.036+0.052*(1-facing));
    const facetCol=fogRgb(roleMeshRgb(pal,fc.role),dp.fogMix);
    ctx.fillStyle=rgba(facetCol,clamp(baseFill*dp.alphaScale*chapSc*focSc,0.005,pal.isDark?0.088:0.105));
    ctx.beginPath();
    ctx.moveTo(pA.sx,pA.sy);
    ctx.lineTo(pB.sx,pB.sy);
    ctx.lineTo(pC.sx,pC.sy);
    ctx.closePath();
    ctx.fill();
  }

  // Upgrade (D): Tapered 10-segment synaptic comet trails & target arrival ripple capture
  const arrivalRipples=new Map();
  for(const rel of (scene.streamRelations||[])){
    const inc=hasFocus&&(rel.f===focusIdx||rel.t===focusIdx);
    const inChap=!hasChap||rel.chA===activeChapterId||rel.chB===activeChapterId;
    let baseA=pal.isDark?0.17:0.22;
    let baseLw=pal.isDark?0.62:0.82;
    if(inc){
      baseA=lerp(baseA,0.90,Math.max(0.35,focusMix));
      baseLw=lerp(baseLw,1.55,Math.max(0.35,focusMix));
    }else if(hasFocus){
      baseA=lerp(baseA,0.04,focusMix);
      baseLw=0.45;
    }else if(hasChap&&!inChap){
      baseA=0.045;
      baseLw=0.45;
    }

    const pts=rel.pts;
    if(pts.length>=2){
      const midPt=pts[Math.floor(pts.length*0.5)];
      const dp=depthProps(proj(midPt.x,midPt.y,midPt.z,midPt.s).z);
      const cRel=fogRgb(roleRgb(pal,rel.role,inc),inc?dp.fogMix*0.25:dp.fogMix);
      ctx.strokeStyle=rgba(cRel,baseA*(inc?Math.max(0.55,dp.alphaScale):dp.alphaScale));
      ctx.lineWidth=baseLw*dp.widthScale;
      ctx.beginPath();
      pts.forEach((pt,idx)=>{
        const pr=proj(pt.x,pt.y,pt.z,pt.s);
        if(idx===0)ctx.moveTo(pr.sx,pr.sy);
        else ctx.lineTo(pr.sx,pr.sy);
      });
      ctx.stroke();

      // Tapered 10-segment synaptic comet pulse
      if((inc||(!hasFocus&&inChap))&&pts.length>2){
        const prog=(rel.pulsePhase+tSec*(inc?0.42:0.22))%1;
        const sampleAt=pNorm=>{
          const pos=clamp(pNorm,0,1)*(pts.length-1);
          const i0=Math.floor(pos),i1=Math.min(pts.length-1,i0+1),tf=pos-i0;
          const sx=lerp(pts[i0].x,pts[i1].x,tf);
          const sy=lerp(pts[i0].y,pts[i1].y,tf);
          const sz=lerp(pts[i0].z,pts[i1].z,tf);
          return proj(sx,sy,sz,lerp(pts[i0].s,pts[i1].s,tf));
        };
        const TAIL_SEGS=10;
        const TAIL_SPAN=0.16;
        const cometBaseRgb=(!pal.isDark&&rel.role===1&&!inc)
          ?mixRgb(pal.inkMesh,pal.primaryMesh,0.48)
          :roleRgb(pal,rel.role,true);
        for(let k=TAIL_SEGS;k>=1;k--){
          const pA=prog-(k/TAIL_SEGS)*TAIL_SPAN;
          const pB=prog-((k-1)/TAIL_SEGS)*TAIL_SPAN;
          if(pB<=0)continue;
          const q0=sampleAt(Math.max(0,pA)),q1=sampleAt(pB);
          const tRatio=1-(k-1)/TAIL_SEGS;
          const dpSeg=depthProps((q0.z+q1.z)*0.5);
          const segCol=fogRgb(cometBaseRgb,dpSeg.fogMix*0.35);
          const maxTailAlpha=pal.isDark?(inc?0.92:0.58):(inc?0.94:0.68);
          ctx.strokeStyle=rgba(segCol,clamp(tRatio*maxTailAlpha*dpSeg.alphaScale,0.02,0.95));
          ctx.lineWidth=(pal.isDark?(inc?(0.48+1.42*tRatio):(0.34+0.88*tRatio)):(inc?(0.58+1.50*tRatio):(0.48+1.06*tRatio)))*dpSeg.widthScale;
          ctx.beginPath();
          ctx.moveTo(q0.sx,q0.sy);
          ctx.lineTo(q1.sx,q1.sy);
          ctx.stroke();
        }
        const head=sampleAt(prog);
        const dpH=depthProps(head.z);
        const cHead=fogRgb(cometBaseRgb,dpH.fogMix*0.25);
        ctx.fillStyle=rgba(cHead,(inc?0.98:(pal.isDark?0.78:0.84))*dpH.alphaScale);
        ctx.beginPath();
        ctx.arc(head.sx,head.sy,(inc?2.15:(pal.isDark?1.32:1.35))*(0.8+0.3*dpH.dT),0,Math.PI*2);
        ctx.fill();

        if(prog>=0&&prog<=0.18){
          const tNorm=prog/0.18;
          if(!arrivalRipples.has(rel.t))arrivalRipples.set(rel.t,[]);
          arrivalRipples.get(rel.t).push({tNorm,role:rel.role,inc});
        }
      }
    }
  }

  // Layer 3A-2: 380 ultra-fine in-stream micro-ions w/ shimmer wave + atmospheric depth
  for(const pt of (scene.particles||[])){
    const s=(pt.s0+tSec*pt.speed)%1;
    const fr=scene.evalFrame(s);
    const wOff=pt.u*fr.c.halfW;
    const nOff=pt.radialLift*fr.c.tp;
    const x=fr.c.x+fr.across.x*wOff+fr.radial.x*nOff;
    const y=fr.c.y+fr.across.y*wOff+fr.radial.y*nOff;
    const z=fr.c.z+fr.across.z*wOff+fr.radial.z*nOff;
    const pr=proj(x,y,z,s);
    const dp=depthProps(pr.z);
    const sh=shimmerAt(s);
    let alpha=(pal.isDark?0.36:0.27)*fr.c.tp*dp.alphaScale*(1+0.65*sh);
    if(hasChap&&pt.ch!==activeChapterId)alpha*=0.24;
    const col=fogRgb(roleRgb(pal,pt.role,true),dp.fogMix);
    ctx.fillStyle=rgba(col,clamp(alpha,pal.isDark?0.012:0.03,pal.isDark?0.66:0.48));
    ctx.beginPath();
    ctx.arc(pr.sx,pr.sy,pal.isDark?pt.size*(0.76+0.32*dp.dT):pt.size*1.14*(0.82+0.28*dp.dT),0,Math.PI*2);
    ctx.fill();
  }

  // Upgrade (C) Part 1: Spiral-tangential S-curved cubic Bezier feather canopies
  for(const fc of (scene.featherCurves||[])){
    const sc=locusGain(fc.idx);
    const p0=proj(fc.p0.x,fc.p0.y,fc.p0.z,fc.s);
    const c1=proj(fc.c1.x,fc.c1.y,fc.c1.z,fc.s);
    const c2=proj(fc.c2.x,fc.c2.y,fc.c2.z,fc.s);
    const p3=proj(fc.p3.x,fc.p3.y,fc.p3.z,fc.s);
    const dp=depthProps((p0.z+p3.z)*0.5);
    const baseA=fc.isPrimary?(pal.isDark?0.44:0.52):(pal.isDark?0.28:0.35);
    const col=fogRgb(roleMeshRgb(pal,fc.role),dp.fogMix);
    ctx.strokeStyle=rgba(col,clamp(baseA*sc*dp.alphaScale,pal.isDark?0.025:0.05,0.82));
    ctx.lineWidth=(fc.isPrimary?(pal.isDark?0.78:0.98):(pal.isDark?0.50:0.68))*dp.widthScale;
    ctx.beginPath();
    ctx.moveTo(p0.sx,p0.sy);
    if(hasBezier)ctx.bezierCurveTo(c1.sx,c1.sy,c2.sx,c2.sy,p3.sx,p3.sy);
    else ctx.lineTo(p3.sx,p3.sy);
    ctx.stroke();
  }

  // Layer 2B: Short-range local k-NN lattice mesh w/ zCam fog & width
  for(const edge of (scene.knnEdges||[])){
    const scA=locusGain(edge.idxA),scB=locusGain(edge.idxB);
    const sc=Math.max(scA,scB)*(hasFocus&&edge.idxA!==focusIdx&&edge.idxB!==focusIdx?0.78:1.0);
    const pa=proj(edge.ax,edge.ay,edge.az,edge.sMid);
    const pb=proj(edge.bx,edge.by,edge.bz,edge.sMid);
    const dp=depthProps((pa.z+pb.z)*0.5);
    const col=fogRgb(roleMeshRgb(pal,edge.role),dp.fogMix);
    const baseAlpha=pal.isDark?0.28:0.56;
    const edgeFactor=pal.isDark?edge.alphaFactor:Math.max(0.38,edge.alphaFactor);
    ctx.strokeStyle=rgba(col,clamp(baseAlpha*edgeFactor*sc*dp.alphaScale,pal.isDark?0.02:0.05,pal.isDark?0.78:0.86));
    ctx.lineWidth=(pal.isDark?0.52:0.84)*dp.widthScale;
    ctx.beginPath();
    ctx.moveTo(pa.sx,pa.sy);
    ctx.lineTo(pb.sx,pb.sy);
    ctx.stroke();
  }

  // Layer 1C: Wispy trailing pole tips
  for(const tw of (scene.tipWisps||[])){
    const pr=proj(tw.x,tw.y,tw.z,0.5);
    const dp=depthProps(pr.z);
    ctx.fillStyle=rgba(fogRgb(roleRgb(pal,tw.role,true),dp.fogMix),tw.alpha*dp.alphaScale);
    ctx.beginPath();
    ctx.arc(pr.sx,pr.sy,tw.r*(0.8+0.25*dp.dT),0,Math.PI*2);
    ctx.fill();
  }

  ctx.restore();

  // Upgrade (B) Tier 3: Delicate sub-feature star-dust + soft plume tips w/ aerial depth
  for(const sn of (scene.subNodes||[])){
    const sc=locusGain(sn.idx);
    const pr=proj(sn.x,sn.y,sn.z,sn.s);
    const dp=depthProps(pr.z);
    const col=fogRgb(roleRgb(pal,sn.role,true),dp.fogMix);
    const tipGain=sn.isFanTip?(sn.tipAlpha??0.50):1.0;
    const rad=pal.isDark
      ?(sn.isFanTip?clamp(sn.r*clamp(pr.p*0.90,0.72,1.10),0.50,0.88):clamp(sn.r*clamp(pr.p*0.90,0.72,1.15),0.68,1.18))
      :(sn.isFanTip?clamp(sn.r*clamp(pr.p*0.92,0.78,1.14),0.64,1.04):clamp(sn.r*clamp(pr.p*0.92,0.78,1.18),0.82,1.32));

    if(pal.isDark&&hasGrad){
      const auraR=rad*1.45;
      const g=ctx.createRadialGradient(pr.sx,pr.sy,0,pr.sx,pr.sy,auraR);
      g.addColorStop(0,rgba([255,255,255],clamp(0.84*sc*dp.alphaScale*tipGain,0.04,0.94)));
      g.addColorStop(0.55,rgba(col,clamp(0.56*sc*dp.alphaScale*tipGain,0.03,0.80)));
      g.addColorStop(1,rgba(col,0));
      ctx.fillStyle=g;
      ctx.beginPath();
      ctx.arc(pr.sx,pr.sy,auraR,0,Math.PI*2);
      ctx.fill();
      ctx.fillStyle=rgba([255,255,255],clamp(0.90*sc*dp.alphaScale*tipGain,0.06,1.0));
      ctx.beginPath();
      ctx.arc(pr.sx,pr.sy,rad*0.55,0,Math.PI*2);
      ctx.fill();
    }else if(pal.isDark){
      ctx.fillStyle=rgba([255,255,255],clamp(0.90*sc*dp.alphaScale*tipGain,0.06,1.0));
      ctx.beginPath();
      ctx.arc(pr.sx,pr.sy,rad*0.55,0,Math.PI*2);
      ctx.fill();
    }else{
      ctx.fillStyle=rgba(col,clamp((sn.isFanTip?0.74*tipGain:0.82)*sc*dp.alphaScale,0.12,0.95));
      ctx.beginPath();
      ctx.arc(pr.sx,pr.sy,rad,0,Math.PI*2);
      ctx.fill();
    }
  }

  // Upgrade (B) Tier 1 & Tier 2: 3-tier optical precision nodes + synaptic arrival ripples
  const projectedCrest=(scene.crestNodes||[]).map(cn=>{
    const pr=proj(cn.x,cn.y,cn.z,cn.s);
    const dp=depthProps(pr.z);
    const sc=locusGain(cn.idx);
    const isFocused=focusIdx===cn.idx;
    const baseR=cn.isHub
      ?clamp(3.3+(cn.row?.deg||0)*0.14,3.4,4.2)
      :clamp(2.05+cn.weight*0.06,2.1,3.05);
    const rad=baseR*clamp(pr.p*0.94,0.78,1.18)*(isFocused?1.24:1.0);
    return {cn,pr,dp,sc,rad,isFocused};
  }).sort((a,b)=>b.pr.z-a.pr.z);

  const hitList=[];
  for(const item of projectedCrest){
    const {cn,pr,dp,sc,rad,isFocused}=item;
    const ripples=arrivalRipples.get(cn.idx)||[];
    const bloomBoost=ripples.length>0?Math.min(0.18,Math.max(...ripples.map(rp=>1-rp.tNorm))*0.18):0;
    const isTier1=cn.isHub||cn.kernel;
    const baseRgb=roleRgb(pal,cn.role,isFocused||cn.isHub);
    const col=fogRgb(baseRgb,isFocused?dp.fogMix*0.15:dp.fogMix);
    const visAlpha=isFocused?Math.max(0.88,dp.alphaScale):dp.alphaScale;

    if(isTier1){
      if(hasGrad){
        const auraR=rad*(isFocused?3.1:2.6);
        const auraA=clamp((pal.isDark?0.42:0.22)*sc*visAlpha+bloomBoost*0.35,0,0.75);
        const g=ctx.createRadialGradient(pr.sx,pr.sy,0,pr.sx,pr.sy,auraR);
        if(pal.isDark)g.addColorStop(0,rgba([255,255,255],clamp(0.88*sc*visAlpha,0.10,0.96)));
        g.addColorStop(pal.isDark?0.34:0.0,rgba(col,auraA));
        g.addColorStop(1,rgba(col,0));
        ctx.fillStyle=g;
        ctx.beginPath();
        ctx.arc(pr.sx,pr.sy,auraR,0,Math.PI*2);
        ctx.fill();
      }

      ctx.fillStyle=pal.isDark
        ?rgba([255,255,255],clamp((0.88+bloomBoost)*sc*visAlpha,0.16,1))
        :rgba(col,clamp((0.92+bloomBoost)*sc*visAlpha,0.14,1));
      ctx.beginPath();
      ctx.arc(pr.sx,pr.sy,pal.isDark?rad*0.62:rad,0,Math.PI*2);
      ctx.fill();

      // Ultra-fine concentric precision caliper ring
      const breathR=rad+2.4+Math.sin(tSec*2.1+cn.idx*0.7)*0.35;
      ctx.strokeStyle=rgba(col,clamp((pal.isDark?0.56:0.62)*sc*visAlpha,0.08,0.85));
      ctx.lineWidth=pal.isDark?0.75:0.90;
      ctx.beginPath();
      ctx.arc(pr.sx,pr.sy,breathR,0,Math.PI*2);
      ctx.stroke();
    }else{
      if(hasGrad){
        const auraR=rad*(pal.isDark?2.15:1.85);
        const g=ctx.createRadialGradient(pr.sx,pr.sy,0,pr.sx,pr.sy,auraR);
        if(pal.isDark)g.addColorStop(0,rgba([255,255,255],clamp(0.86*sc*visAlpha,0.10,0.95)));
        g.addColorStop(pal.isDark?0.36:0.0,rgba(col,clamp((pal.isDark?0.38:0.19)*sc*visAlpha+bloomBoost*0.25,0,0.68)));
        g.addColorStop(1,rgba(col,0));
        ctx.fillStyle=g;
        ctx.beginPath();
        ctx.arc(pr.sx,pr.sy,auraR,0,Math.PI*2);
        ctx.fill();
      }

      ctx.fillStyle=pal.isDark
        ?rgba([255,255,255],clamp((0.86+bloomBoost)*sc*visAlpha,0.15,1))
        :rgba(col,clamp((0.92+bloomBoost)*sc*visAlpha,0.12,1));
      ctx.beginPath();
      ctx.arc(pr.sx,pr.sy,pal.isDark?rad*0.56:rad*(0.94+0.08*dp.dT),0,Math.PI*2);
      ctx.fill();
    }

    for(const rp of ripples){
      const ringR=rad+2.0+rp.tNorm*7.0;
      const ringA=0.52*(1-rp.tNorm)*(1-rp.tNorm)*sc*visAlpha;
      if(ringA>0.02){
        ctx.strokeStyle=rgba(fogRgb(roleRgb(pal,rp.role,true),dp.fogMix*0.2),ringA);
        ctx.lineWidth=rp.inc?1.15:0.80;
        ctx.beginPath();
        ctx.arc(pr.sx,pr.sy,ringR,0,Math.PI*2);
        ctx.stroke();
      }
    }

    if(isFocused){
      ctx.strokeStyle=rgba(pal.primary,clamp(0.96*Math.max(0.35,focusMix),0.25,1));
      ctx.lineWidth=1.6;
      ctx.beginPath();
      ctx.arc(pr.sx,pr.sy,rad+(isTier1?4.4:3.6),0,Math.PI*2);
      ctx.stroke();
    }

    hitList.push({idx:cn.idx,sx:pr.sx,sy:pr.sy,r:Math.max(8,rad+5)});
  }
  ctx.restore();
  return hitList;
}

// =========================================================================
// 8 CURATED VIEW STYLES (4 LIGHT + 4 DARK) & SHARED WEBGL RIBBON ENGINE
// =========================================================================
export const VIEW_STYLE_PROFILES=Object.freeze({
  'cyan-amber':Object.freeze({
    id:'cyan-amber',isDark:1.0,styleMode:0.0,bgMode:0.0,
    bgCenter:[0.024,0.036,0.068],bgMid:[0.015,0.022,0.042],bgEdge:[0.008,0.012,0.022],
    backGlowA:[0.04,0.34,0.68],backPosA:[0.30,0.66],
    backGlowB:[0.76,0.24,0.04],backPosB:[0.74,0.30],
    grainStrength:0.024,shadowStrength:0.0,
    bodyColor:[0.05,0.14,0.26],shadeColor:[0.015,0.03,0.06],
    rimColor:[0.08,0.78,1.00],specColor:[0.94,0.99,1.00],iriColor:[1.00,0.45,0.12],
    iriStrength:0.85,streamCount:7.0,streamColor:[0.24,0.84,1.00],streamGlint:[1.00,0.88,0.66],
    streamAlpha:0.62,bodyOpacity:0.34,backFade:0.19,causticBoost:0.24,bloomGain:0.88,
    partPrimary:[0.52,0.90,1.00],partWarm:[1.00,0.56,0.18],partAlpha:0.90,extraParticles:false,
    edgeQualRest:[1.00,0.56,0.20],edgeNormRest:[0.16,0.72,1.00],edgeRestAlpha:0.22,
    edgeQualFocus:[1.00,0.54,0.14],edgeSuppFocus:[0.12,0.84,1.00],edgeCompFocus:[0.38,0.88,1.00],
    nodeCore:[1.00,0.99,0.96],nodeGem:[0.22,0.80,1.00],nodeHubGem:[0.48,0.92,1.00],
    nodeFocusGem:[1.00,0.54,0.14],nodeNeighGem:[0.34,0.88,1.00],nodeHalo:[1.00,0.76,0.42],
    cometCool:[0.24,0.90,1.00],cometWarm:[1.00,0.58,0.18],reticleMode:0.35,
    reticleInk:[0.56,0.78,0.92],cardinalFill:'rgba(168, 212, 238, 0.56)'
  }),
  'violet-rose':Object.freeze({
    id:'violet-rose',isDark:1.0,styleMode:1.0,bgMode:0.0,
    bgCenter:[0.055,0.036,0.115],bgMid:[0.028,0.020,0.062],bgEdge:[0.014,0.010,0.028],
    backGlowA:[0.36,0.23,1.00],backPosA:[0.36,0.62],
    backGlowB:[0.95,0.33,0.53],backPosB:[0.68,0.36],
    grainStrength:0.034,shadowStrength:0.0,
    bodyColor:[0.16,0.10,0.30],shadeColor:[0.04,0.025,0.09],
    rimColor:[0.72,0.58,1.00],specColor:[1.00,0.95,0.99],iriColor:[0.95,0.34,0.53],
    iriStrength:0.76,streamCount:7.0,streamColor:[0.72,0.56,1.00],streamGlint:[1.00,0.72,0.82],
    streamAlpha:0.54,bodyOpacity:0.38,backFade:0.20,causticBoost:0.25,bloomGain:0.74,
    partPrimary:[0.76,0.64,1.00],partWarm:[0.98,0.46,0.64],partAlpha:0.88,extraParticles:false,
    edgeQualRest:[0.96,0.46,0.64],edgeNormRest:[0.60,0.48,0.98],edgeRestAlpha:0.23,
    edgeQualFocus:[1.00,0.48,0.62],edgeSuppFocus:[0.74,0.64,1.00],edgeCompFocus:[0.86,0.56,0.98],
    nodeCore:[1.00,0.97,0.99],nodeGem:[0.64,0.52,1.00],nodeHubGem:[0.82,0.68,1.00],
    nodeFocusGem:[0.98,0.44,0.60],nodeNeighGem:[0.78,0.64,1.00],nodeHalo:[1.00,0.68,0.80],
    cometCool:[0.78,0.66,1.00],cometWarm:[1.00,0.44,0.64],reticleMode:0.28,
    reticleInk:[0.76,0.66,0.96],cardinalFill:'rgba(204, 184, 246, 0.56)'
  }),
  'spectral-fiber':Object.freeze({
    id:'spectral-fiber',isDark:1.0,styleMode:2.0,bgMode:0.0,
    bgCenter:[0.022,0.038,0.095],bgMid:[0.012,0.020,0.052],bgEdge:[0.006,0.010,0.026],
    backGlowA:[0.03,0.46,0.78],backPosA:[0.68,0.68],
    backGlowB:[0.62,0.16,0.34],backPosB:[0.28,0.28],
    grainStrength:0.026,shadowStrength:0.0,
    bodyColor:[0.07,0.16,0.34],shadeColor:[0.015,0.03,0.08],
    rimColor:[0.03,0.68,0.92],specColor:[0.94,0.98,1.00],iriColor:[0.91,0.30,0.31],
    iriStrength:0.90,streamCount:9.0,streamColor:[0.42,0.78,1.00],streamGlint:[1.00,0.88,0.94],
    streamAlpha:0.66,bodyOpacity:0.38,backFade:0.19,causticBoost:0.34,bloomGain:0.84,
    partPrimary:[0.58,0.82,1.00],partWarm:[0.96,0.46,0.48],partAlpha:0.94,extraParticles:true,
    edgeQualRest:[0.94,0.42,0.46],edgeNormRest:[0.34,0.68,1.00],edgeRestAlpha:0.22,
    edgeQualFocus:[0.98,0.44,0.44],edgeSuppFocus:[0.18,0.82,1.00],edgeCompFocus:[0.62,0.56,1.00],
    nodeCore:[1.00,1.00,1.00],nodeGem:[0.42,0.74,1.00],nodeHubGem:[0.64,0.86,1.00],
    nodeFocusGem:[0.96,0.40,0.44],nodeNeighGem:[0.32,0.82,1.00],nodeHalo:[0.72,0.88,1.00],
    cometCool:[0.22,0.84,1.00],cometWarm:[0.96,0.44,0.60],reticleMode:0.32,
    reticleInk:[0.60,0.75,1.00],cardinalFill:'rgba(168, 196, 252, 0.58)'
  }),
  'aurora-laser':Object.freeze({
    id:'aurora-laser',isDark:1.0,styleMode:3.0,bgMode:0.0,
    bgCenter:[0.042,0.088,0.155],bgMid:[0.022,0.044,0.084],bgEdge:[0.012,0.022,0.042],
    backGlowA:[0.06,0.42,0.58],backPosA:[0.46,0.56],
    backGlowB:[0.22,0.34,0.62],backPosB:[0.64,0.36],
    grainStrength:0.024,shadowStrength:0.0,
    bodyColor:[0.06,0.22,0.36],shadeColor:[0.018,0.065,0.13],
    rimColor:[0.54,0.92,1.00],specColor:[0.95,0.99,1.00],iriColor:[0.72,0.86,1.00],
    iriStrength:0.34,streamCount:9.0,streamColor:[0.64,0.95,1.00],streamGlint:[1.00,0.92,0.80],
    streamAlpha:0.86,bodyOpacity:0.22,backFade:0.17,causticBoost:0.72,bloomGain:0.78,
    partPrimary:[0.68,0.94,1.00],partWarm:[1.00,0.72,0.38],partAlpha:0.92,extraParticles:true,
    edgeQualRest:[1.00,0.72,0.40],edgeNormRest:[0.46,0.82,1.00],edgeRestAlpha:0.23,
    edgeQualFocus:[1.00,0.74,0.36],edgeSuppFocus:[0.58,0.96,1.00],edgeCompFocus:[0.52,0.84,1.00],
    nodeCore:[1.00,1.00,1.00],nodeGem:[0.52,0.90,1.00],nodeHubGem:[0.72,0.96,1.00],
    nodeFocusGem:[1.00,0.72,0.36],nodeNeighGem:[0.64,0.95,1.00],nodeHalo:[1.00,0.78,0.44],
    cometCool:[0.56,0.96,1.00],cometWarm:[1.00,0.74,0.36],reticleMode:1.0,
    reticleInk:[0.58,0.86,0.96],cardinalFill:'rgba(166, 224, 242, 0.58)'
  }),
  'silk-glass':Object.freeze({
    id:'silk-glass',isDark:0.0,styleMode:4.0,bgMode:0.0,
    bgCenter:[1.000,1.000,1.000],bgMid:[0.994,0.996,0.999],bgEdge:[0.976,0.980,0.988],
    backGlowA:[0.85,0.90,1.00],backPosA:[0.32,0.64],
    backGlowB:[1.00,0.93,0.87],backPosB:[0.70,0.34],
    grainStrength:0.004,shadowStrength:0.030,
    bodyColor:[0.980,0.987,0.998],shadeColor:[0.73,0.79,0.91],
    rimColor:[0.000,0.184,0.655],specColor:[1.00,1.00,1.00],iriColor:[0.918,0.345,0.047],
    iriStrength:0.90,streamCount:7.0,streamColor:[0.114,0.306,0.847],streamGlint:[1.00,1.00,1.00],
    streamAlpha:0.38,bodyOpacity:0.44,backFade:0.52,causticBoost:0.28,bloomGain:0.14,
    partPrimary:[0.08,0.28,0.84],partWarm:[0.918,0.345,0.047],partAlpha:0.88,extraParticles:true,
    edgeQualRest:[0.88,0.44,0.22],edgeNormRest:[0.18,0.34,0.72],edgeRestAlpha:0.21,
    edgeQualFocus:[0.918,0.345,0.047],edgeSuppFocus:[0.000,0.184,0.655],edgeCompFocus:[0.114,0.306,0.847],
    nodeCore:[1.00,1.00,1.00],nodeGem:[0.090,0.098,0.110],nodeHubGem:[0.000,0.184,0.655],
    nodeFocusGem:[0.918,0.345,0.047],nodeNeighGem:[0.114,0.306,0.847],nodeHalo:[0.976,0.451,0.086],
    cometCool:[0.055,0.275,0.840],cometWarm:[0.930,0.365,0.065],reticleMode:0.48,
    reticleInk:[0.090,0.098,0.110],cardinalFill:'rgba(23, 25, 28, 0.52)'
  }),
  'optical-crystal':Object.freeze({
    id:'optical-crystal',isDark:0.0,styleMode:5.0,bgMode:1.0,
    bgCenter:[1.000,1.000,1.000],bgMid:[0.997,0.998,1.000],bgEdge:[0.992,0.994,0.998],
    backGlowA:[0.72,0.85,1.00],backPosA:[0.40,0.58],
    backGlowB:[1.00,0.85,0.72],backPosB:[0.60,0.42],
    grainStrength:0.005,shadowStrength:0.040,
    bodyColor:[0.985,0.992,1.000],shadeColor:[0.72,0.82,0.96],
    rimColor:[0.08,0.31,0.84],specColor:[1.00,1.00,1.00],iriColor:[0.93,0.37,0.06],
    iriStrength:0.96,streamCount:7.0,streamColor:[0.14,0.39,0.92],streamGlint:[1.00,0.99,0.95],
    streamAlpha:0.46,bodyOpacity:0.44,backFade:0.38,causticBoost:0.44,bloomGain:0.24,
    partPrimary:[0.10,0.38,0.92],partWarm:[0.94,0.38,0.07],partAlpha:0.90,extraParticles:true,
    edgeQualRest:[0.88,0.46,0.22],edgeNormRest:[0.20,0.42,0.86],edgeRestAlpha:0.21,
    edgeQualFocus:[0.918,0.345,0.047],edgeSuppFocus:[0.000,0.184,0.655],edgeCompFocus:[0.145,0.388,0.922],
    nodeCore:[1.00,1.00,1.00],nodeGem:[0.090,0.13,0.24],nodeHubGem:[0.114,0.306,0.847],
    nodeFocusGem:[0.918,0.345,0.047],nodeNeighGem:[0.145,0.388,0.922],nodeHalo:[0.976,0.451,0.086],
    cometCool:[0.090,0.355,0.920],cometWarm:[0.950,0.400,0.080],reticleMode:0.42,
    reticleInk:[0.090,0.098,0.110],cardinalFill:'rgba(23, 25, 28, 0.52)'
  }),
  'silk-ink':Object.freeze({
    id:'silk-ink',isDark:0.0,styleMode:6.0,bgMode:2.0,
    bgCenter:[1.000,1.000,1.000],bgMid:[0.996,0.997,0.999],bgEdge:[0.986,0.988,0.992],
    backGlowA:[0.94,0.96,1.00],backPosA:[0.34,0.62],
    backGlowB:[1.00,0.97,0.95],backPosB:[0.68,0.36],
    grainStrength:0.005,shadowStrength:0.025,
    bodyColor:[0.973,0.980,0.988],shadeColor:[0.067,0.078,0.102],
    rimColor:[0.067,0.078,0.102],specColor:[1.00,1.00,1.00],iriColor:[0.18,0.28,0.56],
    iriStrength:0.22,streamCount:5.0,streamColor:[0.16,0.19,0.24],streamGlint:[0.98,0.99,1.00],
    streamAlpha:0.30,bodyOpacity:0.38,backFade:0.32,causticBoost:0.0,bloomGain:0.0,
    partPrimary:[0.24,0.30,0.42],partWarm:[0.918,0.345,0.047],partAlpha:0.84,extraParticles:false,
    edgeQualRest:[0.68,0.38,0.24],edgeNormRest:[0.24,0.34,0.56],edgeRestAlpha:0.19,
    edgeQualFocus:[0.918,0.345,0.047],edgeSuppFocus:[0.000,0.184,0.655],edgeCompFocus:[0.114,0.306,0.847],
    nodeCore:[1.00,1.00,1.00],nodeGem:[0.067,0.078,0.102],nodeHubGem:[0.000,0.184,0.655],
    nodeFocusGem:[0.918,0.345,0.047],nodeNeighGem:[0.114,0.306,0.847],nodeHalo:[0.918,0.345,0.047],
    cometCool:[0.035,0.245,0.785],cometWarm:[0.918,0.345,0.047],reticleMode:0.36,
    reticleInk:[0.090,0.098,0.110],cardinalFill:'rgba(23, 25, 28, 0.52)'
  }),
  'warm-paper':Object.freeze({
    id:'warm-paper',isDark:0.0,styleMode:7.0,bgMode:3.0,
    bgCenter:[0.974,0.963,0.938],bgMid:[0.965,0.953,0.925],bgEdge:[0.938,0.924,0.892],
    backGlowA:[0.84,0.89,0.96],backPosA:[0.36,0.60],
    backGlowB:[1.00,0.92,0.82],backPosB:[0.64,0.38],
    grainStrength:0.009,shadowStrength:0.040,
    bodyColor:[0.995,0.990,0.976],shadeColor:[0.78,0.81,0.87],
    rimColor:[0.000,0.184,0.655],specColor:[1.00,1.00,1.00],iriColor:[0.918,0.345,0.047],
    iriStrength:0.90,streamCount:7.0,streamColor:[0.14,0.32,0.74],streamGlint:[1.00,0.98,0.92],
    streamAlpha:0.42,bodyOpacity:0.46,backFade:0.42,causticBoost:0.34,bloomGain:0.20,
    partPrimary:[0.08,0.28,0.78],partWarm:[0.92,0.38,0.07],partAlpha:0.86,extraParticles:true,
    edgeQualRest:[0.84,0.44,0.20],edgeNormRest:[0.18,0.34,0.68],edgeRestAlpha:0.20,
    edgeQualFocus:[0.918,0.345,0.047],edgeSuppFocus:[0.000,0.184,0.655],edgeCompFocus:[0.145,0.388,0.880],
    nodeCore:[1.00,1.00,1.00],nodeGem:[0.090,0.098,0.110],nodeHubGem:[0.000,0.184,0.655],
    nodeFocusGem:[0.918,0.345,0.047],nodeNeighGem:[0.114,0.306,0.847],nodeHalo:[0.95,0.44,0.10],
    cometCool:[0.055,0.265,0.780],cometWarm:[0.918,0.360,0.065],reticleMode:0.40,
    reticleInk:[0.16,0.14,0.115],cardinalFill:'rgba(40, 35, 30, 0.50)'
  })
});

function resolveActiveViewStyle(theme){
  const wantDark=theme==='dark';
  const raw=typeof document!=='undefined'?document.documentElement?.dataset?.viewStyle:'';
  if(raw&&Object.hasOwn(VIEW_STYLE_PROFILES,raw)&&(VIEW_STYLE_PROFILES[raw].isDark>0.5)===wantDark){
    return raw;
  }
  const resolved=resolveViewStyle(theme);
  if(Object.hasOwn(VIEW_STYLE_PROFILES,resolved)&&(VIEW_STYLE_PROFILES[resolved].isDark>0.5)===wantDark){
    return resolved;
  }
  return wantDark?'cyan-amber':'silk-glass';
}

function arrSub(a,b){return [a[0]-b[0],a[1]-b[1],a[2]-b[2]];}
function arrAdd(a,b){return [a[0]+b[0],a[1]+b[1],a[2]+b[2]];}
function arrScale(a,s){return [a[0]*s,a[1]*s,a[2]*s];}
function arrCross(a,b){
  return [
    a[1]*b[2]-a[2]*b[1],
    a[2]*b[0]-a[0]*b[2],
    a[0]*b[1]-a[1]*b[0]
  ];
}
function arrNorm(a){
  const l=Math.hypot(a[0],a[1],a[2])||1;
  return [a[0]/l,a[1]/l,a[2]/l];
}
function makeRibbonPrng(seedText){
  const cleaned=String(seedText||'').trim();
  let s=/^[0-9a-f]{8}/i.test(cleaned)?(parseInt(cleaned.slice(0,8),16)>>>0):fnv1a32(cleaned||'e344944a');
  return ()=>{
    s=(Math.imul(1664525,s)+1013904223)>>>0;
    return s/4294967296;
  };
}
function evalRibbonCurve(pts,tVal){
  const n=pts.length-1;
  if(n<=0)return pts[0]||[0,0,0];
  const f=clamp(tVal,0,1)*n;
  const i=Math.min(n-1,Math.floor(f));
  const u=f-i;
  const a=pts[i],b=pts[i+1];
  return [lerp(a[0],b[0],u),lerp(a[1],b[1],u),lerp(a[2],b[2],u)];
}

export function buildRibbonModel(model){
  const rows=Array.isArray(model?.rows)?model.rows:[];
  const count=rows.length;
  if(count===0){
    return {
      count:0,nodes:[],edges:[],degrees:[],adjEdges:[],adjNeighbors:[],
      sites:[],nodeAnchors:[],sections:[],U_STEPS:0,V_STEPS:0,vCols:0,
      ribbonVerts:new Float32Array(0),stripCenters:new Float32Array(0),
      orderedParticles:[],bokehParticles:[],ambientComets:[],initialYaw:3.82,
      surface:()=>({pos:[0,0,0],normal:[0,0,1],radial:[1,0,0],across:[0,1,0],taper:0,radius:0,curvature:0})
    };
  }

  const rawEdges=[];
  if(Array.isArray(model.relations)&&model.relations.length>0){
    for(const r of model.relations){
      const u=(r.fromIdx||0)-1,v=(r.toIdx||0)-1;
      if(u<0||u>=count||v<0||v>=count||u===v)continue;
      const kind=r.kind==='qualify'||r.kind==='support'||r.kind==='complement'||r.kind==='conflict'?r.kind:'complement';
      rawEdges.push({endpoints:[u,v],kind,qualifies:kind==='qualify'||kind==='conflict'});
    }
  }else if(Array.isArray(model.parentLinks)&&model.parentLinks.length>0){
    for(const p of model.parentLinks){
      const u=(p.fromIdx||0)-1,v=(p.toIdx||0)-1;
      if(u<0||u>=count||v<0||v>=count||u===v)continue;
      rawEdges.push({endpoints:[u,v],kind:'support',qualifies:false});
    }
  }

  const adjEdges=Array.from({length:count},()=>[]);
  const adjNeighbors=Array.from({length:count},()=>new Set());
  rawEdges.forEach((e,idx)=>{
    e.index=idx;
    e.span=Math.abs(e.endpoints[1]-e.endpoints[0]);
    adjEdges[e.endpoints[0]].push(idx);
    adjEdges[e.endpoints[1]].push(idx);
    adjNeighbors[e.endpoints[0]].add(e.endpoints[1]);
    adjNeighbors[e.endpoints[1]].add(e.endpoints[0]);
  });

  const nodes=rows.map((r,i)=>({
    index:i,
    idx:r.idx||i+1,
    ch:r.ch||1,
    degree:Math.max(r.deg||0,adjEdges[i].length)
  }));
  const degrees=nodes.map(n=>n.degree);
  const maxDegree=Math.max(1,...degrees);

  const lanePattern=[0.67,-0.62,0.21,-0.84,0.86,-0.24];
  const sites=nodes.map((n,i)=>({
    index:i,
    idx:n.idx,
    ch:n.ch,
    s:count===1?0.5:0.065+0.87*(i/Math.max(1,count-1)),
    lane:lanePattern[i%lanePattern.length],
    degree:n.degree,
    isHub:n.degree>=3,
    isMajorHub:n.degree>=5
  }));

  const TURNS=count<=1?1:Math.min(2.25,1.0+0.76*Math.log(count)/Math.log(45));
  const TWIST=TURNS*Math.PI*2;
  const U_STEPS=224;
  const V_STEPS=14;

  function taper(s){
    return Math.pow(Math.max(0.0005,Math.sin(Math.PI*Math.min(0.999,Math.max(0.001,s)))),0.60);
  }
  const densitySigma=Math.max(0.086,0.85/Math.max(1,count));
  function density(s){
    let weights=0,total=0;
    for(let i=0;i<count;i++){
      const distance=(s-sites[i].s)/densitySigma;
      const weight=Math.exp(-0.5*distance*distance);
      weights+=weight;
      total+=weight*Math.sqrt(degrees[i]/maxDegree);
    }
    return weights>1e-12?total/weights:0;
  }
  function spineAt(s){
    const phase=s*TWIST-0.36*Math.PI;
    const env=taper(s);
    const dens=density(s);
    const spread=0.71*env*(0.86+dens*0.23);
    return {
      center:[Math.cos(phase)*spread,-0.88+1.76*s,Math.sin(phase)*spread],
      phase,taper:env,density:dens,spread
    };
  }

  const sections=[];
  const pLo=Math.pow(0.06,0.34);
  const pHi=Math.pow(1.06,0.34);
  for(let i=0;i<=U_STEPS;i++){
    const s=i/U_STEPS;
    const sp=spineAt(s);
    const ahead=spineAt(Math.min(1,s+0.003)).center;
    const behind=spineAt(Math.max(0,s-0.003)).center;
    const tangent=arrNorm(arrSub(ahead,behind));
    const radial=[Math.cos(sp.phase),0,Math.sin(sp.phase)];
    const binormal=arrNorm(arrCross(tangent,radial));
    const bank=0.44*Math.sin(sp.phase*0.50+0.6);
    const across=arrAdd(arrScale(binormal,Math.cos(bank)),arrScale(radial,Math.sin(bank)));
    const normal=arrNorm(arrCross(tangent,across));
    const aPinch=sp.phase*0.5+0.42;
    const s2=Math.sin(aPinch)*Math.sin(aPinch);
    const smoothSin=(Math.pow(s2+0.06,0.34)-pLo)/(pHi-pLo);
    const pinch=0.37+0.63*smoothSin;
    const radius=(0.17+0.15*sp.density)*pinch*Math.pow(sp.taper,0.58);
    const c2=Math.cos(sp.phase*0.5);
    sections.push({
      s,center:sp.center,tangent,radial,across,normal,radius,
      taper:sp.taper,phase:sp.phase,curvature:Math.sqrt(c2*c2+0.04)
    });
  }

  function sampleSection(s){
    const pos=Math.min(1,Math.max(0,s))*U_STEPS;
    const idx=Math.min(U_STEPS-1,Math.floor(pos));
    const mix=pos-idx;
    const a=sections[idx],b=sections[idx+1];
    return {
      a,b,mix,
      center:[lerp(a.center[0],b.center[0],mix),lerp(a.center[1],b.center[1],mix),lerp(a.center[2],b.center[2],mix)],
      across:arrNorm([lerp(a.across[0],b.across[0],mix),lerp(a.across[1],b.across[1],mix),lerp(a.across[2],b.across[2],mix)]),
      normal:arrNorm([lerp(a.normal[0],b.normal[0],mix),lerp(a.normal[1],b.normal[1],mix),lerp(a.normal[2],b.normal[2],mix)]),
      radial:arrNorm([lerp(a.radial[0],b.radial[0],mix),0,lerp(a.radial[2],b.radial[2],mix)]),
      radius:lerp(a.radius,b.radius,mix),
      taper:lerp(a.taper,b.taper,mix),
      curvature:lerp(a.curvature,b.curvature,mix)
    };
  }
  function framePoint(frame,lane,lift){
    return arrAdd(
      arrAdd(frame.center,arrScale(frame.across,lane*frame.radius)),
      arrScale(frame.normal,0.032*(1-lane*lane)+lift)
    );
  }
  function surface(s,lane,lift=0){
    const sec=sampleSection(s);
    const pa=framePoint(sec.a,lane,lift);
    const pb=framePoint(sec.b,lane,lift);
    const pos=arrAdd(arrScale(pa,1-sec.mix),arrScale(pb,sec.mix));
    const slope=(0.064*lane)/Math.max(0.028,sec.radius);
    const surfN=arrNorm(arrAdd(sec.normal,arrScale(sec.across,clamp(slope,-1.2,1.2)*0.72)));
    return {
      pos,normal:surfN,radial:sec.radial,across:sec.across,
      taper:sec.taper,radius:sec.radius,curvature:sec.curvature
    };
  }

  const vCols=V_STEPS+1;
  const vertCount=(U_STEPS+1)*vCols;
  const ribbonVerts=new Float32Array(vertCount*10);
  const stripCenters=new Float32Array(U_STEPS*3);

  let off=0;
  for(let ui=0;ui<=U_STEPS;ui++){
    const s=ui/U_STEPS;
    for(let vi=0;vi<=V_STEPS;vi++){
      const lane=-1+(2*vi)/V_STEPS;
      const sf=surface(s,lane,0);
      ribbonVerts[off++]=sf.pos[0];
      ribbonVerts[off++]=sf.pos[1];
      ribbonVerts[off++]=sf.pos[2];
      ribbonVerts[off++]=sf.normal[0];
      ribbonVerts[off++]=sf.normal[1];
      ribbonVerts[off++]=sf.normal[2];
      ribbonVerts[off++]=s;
      ribbonVerts[off++]=lane;
      ribbonVerts[off++]=sf.taper;
      ribbonVerts[off++]=sf.curvature;
    }
  }
  for(let ui=0;ui<U_STEPS;ui++){
    const c=sections[ui].center,cNext=sections[ui+1].center;
    stripCenters[ui*3+0]=(c[0]+cNext[0])*0.5;
    stripCenters[ui*3+1]=(c[1]+cNext[1])*0.5;
    stripCenters[ui*3+2]=(c[2]+cNext[2])*0.5;
  }

  const considered=[0.16,0.26,0.36,0.47,0.58,0.69,0.80,0.88].map(u=>{
    const idx112=Math.floor(u*112);
    return spineAt(idx112/112).center;
  });
  let bestYaw=3.82,bestScore=-Infinity;
  for(let k=0;k<48;k++){
    const yaw=(k*Math.PI)/24;
    const cy=Math.cos(yaw),sy=Math.sin(yaw);
    let span=0,centralDepth=0,sumX=0;
    for(let j=0;j<considered.length;j++){
      const c=considered[j];
      const fx=c[0]*cy+c[2]*sy;
      const fz=-c[0]*sy+c[2]*cy;
      span+=fx*fx;
      sumX+=fx;
      if(j>=2&&j<=5)centralDepth+=fz;
    }
    const meanX=sumX/considered.length;
    const balancePenalty=count<=5?(1.8*meanX*meanX):0;
    const sc=span-0.48*Math.max(-0.35,centralDepth)-balancePenalty;
    if(sc>bestScore){bestScore=sc;bestYaw=yaw;}
  }

  const nodeAnchors=sites.map(site=>{
    const sf=surface(site.s,site.lane,0.0);
    return {...site,pos:sf.pos,normal:sf.normal,radial:sf.radial,across:sf.across,taper:sf.taper};
  });

  const CIRCUIT_LANES=[-0.74,-0.50,-0.25,0.0,0.25,0.50,0.74];
  const edgeCurves=rawEdges.map((e,idx)=>{
    const u=e.endpoints[0],v=e.endpoints[1];
    const sa=sites[u],sb=sites[v];
    const du=Math.abs(sb.s-sa.s);
    const steps=Math.max(28,Math.ceil(du*160));
    const midLane=(sa.lane+sb.lane)*0.5;
    const laneSlot=(idx*3+(u+v))%CIRCUIT_LANES.length;
    const targetLane=clamp(CIRCUIT_LANES[laneSlot]*0.82+midLane*0.18,-0.80,0.80);
    const pts=[];
    for(let step=0;step<=steps;step++){
      const tVal=step/steps;
      const uPos=lerp(sa.s,sb.s,tVal);
      const env=Math.pow(Math.sin(Math.PI*tVal),0.75);
      const linearLane=lerp(sa.lane,sb.lane,tVal);
      const vPos=clamp(linearLane*(1-0.78*env)+targetLane*(0.78*env),-0.86,0.86);
      pts.push(surface(uPos,vPos,0.0).pos);
    }
    return {...e,pts,chA:sa.ch,chB:sb.ch};
  });

  const seedSource=/^[0-9a-f]{8}/i.test(model.shortSha||'')?model.shortSha:`${model.assetIdLabel||'ASSET'}:${count}`;
  const rand=makeRibbonPrng(seedSource);
  const orderedParticles=[];
  const ORBIT_TRACKS=[
    {lane: 1.16,lift: 0.045,radialOut:0.045,count:78,speed:0.0085,tier:0},
    {lane:-1.16,lift:-0.040,radialOut:0.045,count:78,speed:0.0078,tier:0},
    {lane: 1.38,lift: 0.095,radialOut:0.095,count:64,speed:0.0062,tier:1},
    {lane:-1.38,lift:-0.090,radialOut:0.095,count:64,speed:0.0056,tier:1},
    {lane: 0.86,lift: 0.115,radialOut:0.060,count:52,speed:0.0102,tier:2},
    {lane:-0.86,lift:-0.110,radialOut:0.060,count:52,speed:0.0094,tier:2}
  ];
  for(let trIdx=0;trIdx<ORBIT_TRACKS.length;trIdx++){
    const tr=ORBIT_TRACKS[trIdx];
    for(let k=0;k<tr.count;k++){
      orderedParticles.push({
        baseS:(k+trIdx*0.37)/tr.count,
        lane:tr.lane,lift:tr.lift,radialOut:tr.radialOut,speed:tr.speed,
        size:tr.tier===0?1.55:(tr.tier===1?1.15:1.05),
        warm:(k+trIdx)%7===0,
        tier:tr.tier,
        phase:(k/tr.count)*Math.PI*6+trIdx*1.4
      });
    }
  }

  const bokehParticles=[];
  for(let i=0;i<180;i++){
    const tight=rand()<0.65;
    bokehParticles.push({
      baseS:rand(),
      lane:(rand()-0.5)*(tight?2.6:4.2),
      lift:(rand()-0.5)*(tight?0.24:0.52),
      radialOut:(rand()-0.35)*(tight?0.20:0.44),
      speed:0.004+rand()*0.010,
      size:1.0+rand()*2.1,
      warm:i%6===0,
      phase:rand()*Math.PI*2,
      extra:i>=110
    });
  }

  const ambientComets=[
    {baseS:0.24,lane:-0.52,dir: 1,speed:0.052,tailLen:0.078,role:0,width:1.55,headScale:1.15},
    {baseS:0.44,lane: 0.46,dir:-1,speed:0.046,tailLen:0.086,role:1,width:1.65,headScale:1.24},
    {baseS:0.62,lane:-0.18,dir: 1,speed:0.060,tailLen:0.070,role:0,width:1.48,headScale:1.08},
    {baseS:0.78,lane: 0.60,dir:-1,speed:0.048,tailLen:0.074,role:1,width:1.52,headScale:1.12},
    {baseS:0.15,lane: 0.24,dir: 1,speed:0.055,tailLen:0.064,role:1,width:1.42,headScale:1.02},
    {baseS:0.87,lane:-0.56,dir:-1,speed:0.044,tailLen:0.076,role:0,width:1.46,headScale:1.06}
  ];

  return {
    count,turns:TURNS,nodes,edges:edgeCurves,degrees,adjEdges,adjNeighbors,
    sites,nodeAnchors,sections,surface,sampleSection,
    U_STEPS,V_STEPS,vCols,ribbonVerts,stripCenters,
    orderedParticles,bokehParticles,ambientComets,initialYaw:bestYaw
  };
}

function makeRibbonCamera(yaw,pitch,zoom,w,h,target=null){
  const cy=Math.cos(yaw),sy=Math.sin(yaw);
  const roll=-0.21;
  const cr=Math.cos(roll),sr=Math.sin(roll);
  const tp=0.17+pitch;
  const cp=Math.cos(tp),sp=Math.sin(tp);

  const m00=cy*cr,m01=-sr,m02=sy*cr;
  const m10=cy*sr*cp+sy*sp,m11=cr*cp,m12=sy*sr*cp-cy*sp;
  const m20=-sy*cp+cy*sr*sp,m21=cr*sp,m22=cy*cp+sy*sr*sp;

  const scale=Math.min(w*0.59,h*0.50)*zoom;
  const cx=w*0.5,cyCenter=h*0.5,fovDist=3.65;
  const tx=target?target[0]||0:0;
  const ty=target?target[1]||0:0;
  const tz=target?target[2]||0:0;
  const targetVec=new Float32Array([tx,ty,tz]);

  function project(p){
    const dx=p[0]-tx,dy=p[1]-ty,dz=p[2]-tz;
    const x=m00*dx+m01*dy+m02*dz;
    const y=m10*dx+m11*dy+m12*dz;
    const z=m20*dx+m21*dy+m22*dz;
    const persp=fovDist/Math.max(0.35,fovDist+z);
    const near=clamp((0.72-z)/1.44,0,1);
    return {x:cx+x*scale*persp,y:cyCenter+y*scale*persp,cx:x,cy:y,depth:z,persp,near};
  }

  return {
    rotMat3:new Float32Array([m00,m10,m20,m01,m11,m21,m02,m12,m22]),
    target:targetVec,
    scale,cx,cyCenter,fovDist,w,h,yaw,pitch:tp,zoom,project
  };
}

function computeRibbonFraming(w,h){
  const reticleR=Math.min(w*0.375,h*0.412);
  const baseScale=Math.min(w*0.59,h*0.50);
  const zoomFactor=clamp((reticleR*1.055)/Math.max(1,baseScale),0.72,0.86);
  return {reticleR,zoomFactor};
}

const SOFTWARE_WEBGL_RENDERER_RE=/SwiftShader|llvmpipe|softpipe|Software|Basic Render Driver/i;
const ACTIVE_FRAME_INTERVAL_MS=1000/60;
const IDLE_AFTER_MS=6000;
const IDLE_FRAME_INTERVAL_MS=1000/18;
const PREWARM_IDLE_RELEASE_MS=15000;

export function isSoftwareWebGLRenderer(renderer){
  return typeof renderer==='string'&&SOFTWARE_WEBGL_RENDERER_RE.test(renderer);
}

let sharedGlEngine=undefined;
let glContextLossCount=0;
let glDisabledForSession=false;

function createWebGLHelixEngine(){
  if(glDisabledForSession)return null;
  if(typeof document==='undefined'||typeof document.createElement!=='function')return null;
  let glCanvas,gl;
  try{
    glCanvas=document.createElement('canvas');
    if(!glCanvas||typeof glCanvas.getContext!=='function')return null;
    gl=glCanvas.getContext('webgl',{
      alpha:false,antialias:true,depth:false,stencil:false,
      premultipliedAlpha:false,preserveDrawingBuffer:false,powerPreference:'default',
      failIfMajorPerformanceCaveat:true
    });
  }catch{
    return null;
  }
  if(!gl)return null;

  try{
    const dbgInfo=gl.getExtension?.('WEBGL_debug_renderer_info');
    const unmasked=dbgInfo&&typeof dbgInfo.UNMASKED_RENDERER_WEBGL==='number'
      ?gl.getParameter?.(dbgInfo.UNMASKED_RENDERER_WEBGL)
      :null;
    const rawRenderer=typeof gl.RENDERER==='number'?gl.getParameter?.(gl.RENDERER):null;
    if(isSoftwareWebGLRenderer(unmasked)||isSoftwareWebGLRenderer(rawRenderer)){
      glDisabledForSession=true;
      try{gl.getExtension?.('WEBGL_lose_context')?.loseContext?.();}catch{}
      if(glCanvas){glCanvas.width=0;glCanvas.height=0;}
      return null;
    }
  }catch{}

  let contextLost=false;
  let disposedByApp=false;
  let engineHandle=null;

  glCanvas.addEventListener?.('webglcontextlost',ev=>{
    if(disposedByApp)return;
    contextLost=true;
    glContextLossCount++;
    if(glContextLossCount<=1){
      ev.preventDefault?.();
    }else{
      glDisabledForSession=true;
      if(sharedGlEngine===engineHandle)sharedGlEngine=null;
      try{if(glCanvas){glCanvas.width=0;glCanvas.height=0;}}catch{}
    }
  });
  glCanvas.addEventListener?.('webglcontextrestored',()=>{
    if(disposedByApp||glDisabledForSession||glContextLossCount>1){
      glDisabledForSession=true;
      if(sharedGlEngine===engineHandle)sharedGlEngine=null;
      return;
    }
    const rebuilt=createWebGLHelixEngine();
    if(rebuilt){
      sharedGlEngine=rebuilt;
    }else{
      glDisabledForSession=true;
      sharedGlEngine=null;
    }
  });

  function compileShader(type,src){
    const sh=gl.createShader(type);
    if(!sh)return null;
    gl.shaderSource(sh,src);
    gl.compileShader(sh);
    if(!gl.getShaderParameter(sh,gl.COMPILE_STATUS)){
      gl.deleteShader(sh);
      return null;
    }
    return sh;
  }
  function createProgram(vsSrc,fsSrc){
    const vs=compileShader(gl.VERTEX_SHADER,vsSrc);
    const fs=compileShader(gl.FRAGMENT_SHADER,fsSrc);
    if(!vs||!fs){
      if(vs)gl.deleteShader(vs);
      if(fs)gl.deleteShader(fs);
      return null;
    }
    const prog=gl.createProgram();
    gl.attachShader(prog,vs);
    gl.attachShader(prog,fs);
    gl.linkProgram(prog);
    gl.deleteShader(vs);
    gl.deleteShader(fs);
    if(!gl.getProgramParameter(prog,gl.LINK_STATUS)){
      gl.deleteProgram(prog);
      return null;
    }
    return prog;
  }

  const backdropProg=createProgram(
    `
    attribute vec2 aPos;
    varying vec2 vUv;
    void main(){
      vUv=aPos*0.5+0.5;
      gl_Position=vec4(aPos,0.0,1.0);
    }
    `,
    `
    precision highp float;
    varying vec2 vUv;
    uniform vec3 uBgCenter;
    uniform vec3 uBgMid;
    uniform vec3 uBgEdge;
    uniform float uIsDark;
    uniform float uBgMode;
    uniform vec3 uBackGlowA;
    uniform vec2 uBackPosA;
    uniform vec3 uBackGlowB;
    uniform vec2 uBackPosB;
    uniform float uGrainStrength;
    uniform float uShadowStrength;
    uniform vec2 uShadowCenter;
    uniform vec2 uShadowRadius;
    uniform vec2 uStageRes;
    uniform vec2 uSubRes;
    uniform vec2 uSubOffset;
    uniform vec2 uHelixCenterDom;
    uniform float uCausticR;
    uniform float uReticleR;
    uniform float uDpr;
    uniform vec3 uReticleInk;

    float hash12(vec2 p){
      vec3 p3=fract(vec3(p.xyx)*0.1031);
      p3+=dot(p3,p3.yzx+33.33);
      return fract((p3.x+p3.y)*p3.z);
    }

    void main(){
      vec2 localDom=vec2(vUv.x*uSubRes.x,(1.0-vUv.y)*uSubRes.y);
      vec2 stageDom=uSubOffset+localDom;
      vec2 stageUv=vec2(stageDom.x/max(1.0,uStageRes.x),1.0-stageDom.y/max(1.0,uStageRes.y));
      float stageAspect=uStageRes.x/max(1.0,uStageRes.y);
      vec2 helixUv=vec2(uHelixCenterDom.x/max(1.0,uStageRes.x),1.0-uHelixCenterDom.y/max(1.0,uStageRes.y));

      vec2 p=stageUv-(helixUv+vec2(-0.01,0.01));
      p.x*=stageAspect;
      float dist=length(p);
      vec3 col=mix(uBgCenter,uBgMid,smoothstep(0.0,0.54,dist));
      col=mix(col,uBgEdge,smoothstep(0.45,1.18,dist));

      vec2 stageFrag=floor(vec2(stageDom.x,uStageRes.y-stageDom.y)*uDpr)+0.5;
      float grain=hash12(stageFrag)-0.5;

      vec2 posA=helixUv+(uBackPosA-vec2(0.50,0.50))*vec2(0.78,1.0);
      vec2 posB=helixUv+(uBackPosB-vec2(0.50,0.50))*vec2(0.78,1.0);

      if(uIsDark>0.5){
        vec2 dA=(stageUv-posA)*vec2(stageAspect,1.0);
        vec2 dB=(stageUv-posB)*vec2(stageAspect,1.0);
        float gA=exp(-dot(dA,dA)*3.1)*0.42+exp(-dot(dA,dA)*9.5)*0.24;
        float gB=exp(-dot(dB,dB)*3.4)*0.40+exp(-dot(dB,dB)*10.5)*0.22;
        vec2 dC=(stageUv-helixUv)*vec2(stageAspect*1.1,0.85);
        float gC=exp(-dot(dC,dC)*4.2)*0.16;
        col+=uBackGlowA*(gA+gC*0.55)+uBackGlowB*(gB+gC*0.45);
        float plumeBoost=1.0+(gA+gB)*1.8;
        col+=vec3(grain*uGrainStrength*plumeBoost);
        col=max(col,vec3(0.0));

        vec2 g28=abs(fract(stageDom/28.0+0.5)-0.5)*28.0;
        float gridLine=1.0-smoothstep(0.32,0.92,min(g28.x,g28.y));
        vec2 g84=abs(fract(stageDom/84.0+0.5)-0.5)*84.0;
        float gridDot=1.0-smoothstep(0.65,1.35,length(g84));
        col+=uReticleInk*(gridLine*0.040+gridDot*0.145);

        if(uReticleR>1.0){
          vec2 dc=vec2(stageDom.x-uHelixCenterDom.x,uHelixCenterDom.y-stageDom.y);
          float distC=length(dc);
          float ang=atan(dc.y,dc.x);

          float outerRing=1.0-smoothstep(0.35,1.05,abs(distC-uReticleR));
          float innerR=uReticleR*0.72;
          float innerRing=1.0-smoothstep(0.35,1.05,abs(distC-innerR));
          float arcLen=(ang+3.14159265)*innerR;
          float dashInner=step(mod(arcLen,6.5),2.5);

          float crossLim=uReticleR*0.16;
          float crossH=(1.0-smoothstep(0.35,1.0,abs(dc.y)))*step(abs(dc.x),crossLim)*step(mod(abs(dc.x),6.5),2.5);
          float crossV=(1.0-smoothstep(0.35,1.0,abs(dc.x)))*step(abs(dc.y),crossLim)*step(mod(abs(dc.y),6.5),2.5);

          float degStep=6.283185307/72.0;
          float tickIdx=floor(ang/degStep+0.5);
          float tickAng=tickIdx*degStep;
          float perpDist=abs(ang-tickAng)*distC;
          float majRem=mod(tickIdx+72.0+0.25,9.0);
          float isMajor=step(majRem,0.5);
          float rIn=uReticleR-mix(2.5,5.5,isMajor);
          float rOut=uReticleR+mix(1.0,4.0,isMajor);
          float inRad=smoothstep(rIn-0.6,rIn+0.3,distC)*(1.0-smoothstep(rOut-0.3,rOut+0.6,distC));
          float tickMask=(1.0-smoothstep(0.32,0.95,perpDist))*inRad;

          float retAlpha=outerRing*0.165+innerRing*dashInner*0.120+max(crossH,crossV)*0.130+tickMask*mix(0.16,0.42,isMajor);
          col+=uReticleInk*retAlpha;
        }
      }else{
        vec2 dA=(stageUv-posA)*vec2(stageAspect,1.0);
        vec2 dB=(stageUv-posB)*vec2(stageAspect,1.0);
        float gA=exp(-dot(dA,dA)*2.55)*0.56+exp(-dot(dA,dA)*7.8)*0.26;
        float gB=exp(-dot(dB,dB)*2.75)*0.54+exp(-dot(dB,dB)*8.2)*0.24;
        vec2 dSun=(stageUv-(helixUv+vec2(0.0,0.02)))*vec2(stageAspect*1.15,0.88);
        float gSun=exp(-dot(dSun,dSun)*3.4);

        if(uBgMode<0.5){
          col=mix(col,uBackGlowA,clamp(gA*0.16,0.0,0.14));
          col=mix(col,uBackGlowB,clamp(gB*0.14,0.0,0.12));
        }else if(uBgMode<1.5){
          vec2 posALoc=helixUv+(uBackPosA-vec2(0.50,0.50));
          vec2 posBLoc=helixUv+(uBackPosB-vec2(0.50,0.50));
          vec2 dAL=(stageUv-posALoc)*vec2(stageAspect,1.0);
          vec2 dBL=(stageUv-posBLoc)*vec2(stageAspect,1.0);
          float radPx=length(stageDom-uHelixCenterDom);
          float localMask=uCausticR>1.0?smoothstep(uCausticR*1.15,uCausticR*0.38,radPx):1.0;
          float gALoc=exp(-dot(dAL,dAL)*5.2)*0.76+exp(-dot(dAL,dAL)*14.0)*0.34;
          float gBLoc=exp(-dot(dBL,dBL)*5.4)*0.72+exp(-dot(dBL,dBL)*14.5)*0.32;
          col=mix(col,uBackGlowA,clamp(gALoc*localMask*0.46,0.0,0.40));
          col=mix(col,uBackGlowB,clamp(gBLoc*localMask*0.44,0.0,0.38));
          col=mix(col,vec3(1.0,1.0,1.0),gSun*localMask*0.26);
        }else if(uBgMode<2.5){
          col=mix(col,uBackGlowA,clamp(gA*0.08,0.0,0.07));
          col=mix(col,uBackGlowB,clamp(gB*0.06,0.0,0.06));
        }else{
          col=mix(col,uBackGlowA,clamp(gA*0.20,0.0,0.18));
          col=mix(col,uBackGlowB,clamp(gB*0.24,0.0,0.22));
          col=mix(col,vec3(0.995,0.988,0.972),gSun*0.18);
          float fiberH=(hash12(vec2(floor(stageFrag.y*0.7),floor(stageFrag.x*0.12)))-0.5);
          float fiberV=(hash12(vec2(floor(stageFrag.x*0.7),floor(stageFrag.y*0.12)))-0.5);
          col+=vec3((fiberH+fiberV)*0.006);
        }

        vec2 g28=abs(fract(stageDom/28.0+0.5)-0.5)*28.0;
        float gridLine=1.0-smoothstep(0.32,0.92,min(g28.x,g28.y));
        vec2 g84=abs(fract(stageDom/84.0+0.5)-0.5)*84.0;
        float gridDot=1.0-smoothstep(0.65,1.35,length(g84));
        float gridOp=uBgMode>2.5?0.024:0.027;
        float dotOp=uBgMode>2.5?0.105:0.125;
        col=mix(col,uReticleInk,gridLine*gridOp+gridDot*dotOp);

        if(uShadowStrength>0.005&&uReticleR>1.0){
          vec2 sd=(vUv-uShadowCenter)/uShadowRadius;
          float sDist=dot(sd,sd);
          float sh=(exp(-sDist*2.1)+exp(-sDist*0.62)*0.40)*uShadowStrength;
          col=mix(col,uReticleInk,clamp(sh,0.0,0.065));
        }

        if(uReticleR>1.0){
          vec2 dc=vec2(stageDom.x-uHelixCenterDom.x,uHelixCenterDom.y-stageDom.y);
          float distC=length(dc);
          float ang=atan(dc.y,dc.x);

          float outerRing=1.0-smoothstep(0.35,1.05,abs(distC-uReticleR));
          col=mix(col,uReticleInk,outerRing*0.14);

          float innerR=uReticleR*0.72;
          float innerRing=1.0-smoothstep(0.35,1.05,abs(distC-innerR));
          float arcLen=(ang+3.14159265)*innerR;
          float dashInner=step(mod(arcLen,6.5),2.5);
          col=mix(col,uReticleInk,innerRing*dashInner*0.115);

          float crossLim=uReticleR*0.16;
          float crossH=(1.0-smoothstep(0.35,1.0,abs(dc.y)))*step(abs(dc.x),crossLim)*step(mod(abs(dc.x),6.5),2.5);
          float crossV=(1.0-smoothstep(0.35,1.0,abs(dc.x)))*step(abs(dc.y),crossLim)*step(mod(abs(dc.y),6.5),2.5);
          col=mix(col,uReticleInk,max(crossH,crossV)*0.125);

          float degStep=6.283185307/72.0;
          float tickIdx=floor(ang/degStep+0.5);
          float tickAng=tickIdx*degStep;
          float perpDist=abs(ang-tickAng)*distC;
          float majRem=mod(tickIdx+72.0+0.25,9.0);
          float isMajor=step(majRem,0.5);
          float rIn=uReticleR-mix(2.5,5.5,isMajor);
          float rOut=uReticleR+mix(1.0,4.0,isMajor);
          float inRad=smoothstep(rIn-0.6,rIn+0.3,distC)*(1.0-smoothstep(rOut-0.3,rOut+0.6,distC));
          float tickMask=(1.0-smoothstep(0.32,0.95,perpDist))*inRad;
          col=mix(col,uReticleInk,tickMask*mix(0.14,0.36,isMajor));
        }

        col+=vec3(grain*uGrainStrength);
      }

      gl_FragColor=vec4(clamp(col,0.0,1.0),1.0);
    }
    `
  );

  const ribbonProg=createProgram(
    `
    precision highp float;
    attribute vec3 aPos;
    attribute vec3 aNormal;
    attribute vec2 aUv;
    attribute float aTaper;
    attribute float aCurv;

    uniform mat3 uRot;
    uniform vec3 uTarget;
    uniform float uScale;
    uniform vec2 uRes;
    uniform vec2 uCenter;
    uniform float uFov;

    varying vec3 vNormal;
    varying vec3 vViewPos;
    varying vec2 vUv;
    varying float vTaper;
    varying float vDepthNorm;
    varying float vCurv;

    void main(){
      vec3 cPos=uRot*(aPos-uTarget);
      vec3 cNorm=normalize(uRot*aNormal);
      float persp=uFov/max(0.35,uFov+cPos.z);
      float sx=uCenter.x+cPos.x*uScale*persp;
      float sy=uCenter.y+cPos.y*uScale*persp;
      vec2 ndc=vec2((sx/uRes.x)*2.0-1.0,1.0-(sy/uRes.y)*2.0);
      gl_Position=vec4(ndc,0.0,1.0);

      vNormal=cNorm;
      vViewPos=cPos;
      vUv=aUv;
      vTaper=aTaper;
      vDepthNorm=clamp((0.72-cPos.z)/1.44,0.0,1.0);
      vCurv=aCurv;
    }
    `,
    `
    precision highp float;
    varying vec3 vNormal;
    varying vec3 vViewPos;
    varying vec2 vUv;
    varying float vTaper;
    varying float vDepthNorm;
    varying float vCurv;

    uniform float uFov;
    uniform float uTime;
    uniform float uIsDark;
    uniform float uStyleMode;
    uniform float uBloomPass;
    uniform vec3 uBodyColor;
    uniform vec3 uShadeColor;
    uniform vec3 uRimColor;
    uniform vec3 uSpecColor;
    uniform vec3 uIriColor;
    uniform float uIriStrength;
    uniform float uStreamCount;
    uniform vec3 uStreamColor;
    uniform vec3 uStreamGlint;
    uniform float uStreamAlpha;
    uniform float uBodyOpacity;
    uniform float uBackFade;
    uniform float uCausticBoost;
    uniform float uFocusDim;

    float hash12(vec2 p){
      vec3 p3=fract(vec3(p.xyx)*0.1031);
      p3+=dot(p3,p3.yzx+33.33);
      return fract((p3.x+p3.y)*p3.z);
    }

    void main(){
      vec3 N=normalize(vNormal);
      vec3 V=normalize(vec3(0.0,0.0,-uFov)-vViewPos);
      float frontSign=dot(N,V);
      if(frontSign<0.0)N=-N;

      float ndv=clamp(dot(N,V),0.0,1.0);
      float fresnel=pow(1.0-ndv,2.35);
      float edgeAbs=abs(vUv.y);

      vec3 L1=normalize(vec3(-0.48,-0.58,-0.66));
      vec3 L2=normalize(vec3(0.66,0.34,-0.67));
      vec3 H1=normalize(L1+V);
      vec3 H2=normalize(L2+V);

      float diff1=clamp(dot(N,L1)*0.55+0.45,0.0,1.0);
      float diff2=clamp(dot(N,L2)*0.5+0.5,0.0,1.0);
      float specSharp=pow(clamp(dot(N,H1),0.0,1.0),68.0);
      float specSheen=pow(clamp(dot(N,H1),0.0,1.0),14.0);
      float specRim=pow(clamp(dot(N,H2),0.0,1.0),34.0);

      float depthVis=mix(uBackFade,1.0,pow(vDepthNorm,1.55));
      float tipMask=smoothstep(0.0,0.055,vUv.x)*smoothstep(1.0,0.945,vUv.x);
      float edgeSoft=smoothstep(1.0,0.968,edgeAbs);

      float outerRail=exp(-pow((edgeAbs-0.948)/0.030,2.0));
      float innerBevel=exp(-pow((edgeAbs-0.875)/0.046,2.0));
      float rimBand=smoothstep(0.70,0.985,edgeAbs);

      float streamSum=0.0;
      float glintSum=0.0;
      for(int i=0;i<9;i++){
        float fi=float(i);
        if(fi>=uStreamCount)break;
        float lanePos=mix(-0.78,0.78,(fi+0.5)/uStreamCount);
        float d=abs(vUv.y-lanePos);
        float lineW=mix(0.0085,0.0135,1.0-vTaper*0.35);
        float lineVal=exp(-pow(d/lineW,2.0));
        float wave=pow(0.5+0.5*sin(vUv.x*16.0-uTime*1.45+fi*1.73),6.0);
        streamSum+=lineVal*(0.58+0.42*sin(fi*1.2+0.8));
        glintSum+=lineVal*wave;
      }

      float caustic=pow(1.0-edgeAbs*edgeAbs,1.2)*pow(vCurv,1.8)*uCausticBoost*depthVis;

      if(uIsDark>0.5){
        vec3 rimTint=uRimColor;
        float fluteMod=1.0;

        if(uStyleMode<0.5){
          float sideMix=smoothstep(-0.55,0.55,vUv.y+sin(vUv.x*6.283-uTime*0.25)*0.25);
          rimTint=mix(uIriColor,uRimColor,sideMix);
        }else if(uStyleMode<1.5){
          float uvMix=0.5+0.5*sin(vUv.x*7.5-vUv.y*1.6-uTime*0.22);
          rimTint=mix(uRimColor,uIriColor,uvMix*0.85);
          fluteMod=0.94+0.12*(hash12(gl_FragCoord.xy)-0.5);
        }else if(uStyleMode<2.5){
          float flute=0.72+0.28*sin(vUv.y*92.0+vUv.x*24.0);
          fluteMod=flute;
          float spPhase=clamp(vUv.x*1.15+0.12*sin(vUv.y*2.0-uTime*0.2),0.0,1.0);
          vec3 cCyan=vec3(0.031,0.682,0.918);
          vec3 cViolet=vec3(0.482,0.247,0.894);
          vec3 cCoral=vec3(0.910,0.302,0.306);
          rimTint=spPhase<0.52
            ?mix(cCyan,cViolet,smoothstep(0.08,0.52,spPhase))
            :mix(cViolet,cCoral,smoothstep(0.52,0.92,spPhase));
        }else{
          float iriPhase=0.5+0.5*sin(vUv.x*9.5+vUv.y*2.2-uTime*0.35);
          rimTint=mix(uRimColor,uIriColor,iriPhase*uIriStrength);
        }

        if(uBloomPass>0.5){
          float lum=(outerRail*0.58+fresnel*0.42+specSharp*0.24+glintSum*0.44+caustic*0.22)*depthVis*tipMask*edgeSoft*(1.0-uFocusDim*0.94);
          vec3 emCol=mix(rimTint,uSpecColor,clamp(specSharp*0.42+glintSum*0.36,0.0,1.0));
          gl_FragColor=vec4(emCol*lum,1.0);
          return;
        }

        vec3 baseGlass=mix(uShadeColor,uBodyColor,0.32+0.68*diff1)*fluteMod;
        vec3 col=baseGlass*(0.72+0.42*diff2);
        col+=rimTint*(fresnel*0.86+rimBand*0.36)*fluteMod;
        col+=rimTint*outerRail*0.98;
        col+=uSpecColor*(specSharp*0.36+specSheen*0.18+innerBevel*0.22*diff1);
        col+=mix(rimTint,uIriColor,0.5)*specRim*0.34;
        col+=mix(uStreamColor,rimTint,0.55)*streamSum*uStreamAlpha;
        col+=uStreamGlint*glintSum*0.68;
        col+=mix(rimTint,uSpecColor,0.38)*caustic*0.28;
        col=col/(1.0+col*0.28);

        float coreAlpha=uBodyOpacity*(0.46+0.54*(1.0-ndv));
        float alpha=(coreAlpha+fresnel*0.46+outerRail*0.56+streamSum*0.28+caustic*0.14)*depthVis*tipMask*edgeSoft;
        if(uFocusDim>0.001){
          float crossRib=exp(-pow((abs(fract(vUv.x*40.0)-0.5))/0.036,2.0));
          float wireMask=clamp(outerRail*0.90+streamSum*0.52+crossRib*0.32,0.0,1.0);
          vec3 wireCol=mix(vec3(0.16,0.28,0.48),vec3(0.42,0.62,0.96),wireMask);
          float wireAlpha=(0.032+wireMask*0.22)*depthVis*tipMask*edgeSoft;
          col=mix(col,wireCol,uFocusDim*0.92);
          alpha=mix(alpha,wireAlpha,uFocusDim*0.92);
        }
        gl_FragColor=vec4(col,clamp(alpha,0.0,0.96));
        return;
      }

      if(uStyleMode<4.5){
        float sideMix=smoothstep(-0.58,0.58,vUv.y+sin(vUv.x*6.283-uTime*0.22)*0.24);
        float cobW=smoothstep(0.30,0.94,sideMix);
        float orgW=smoothstep(0.30,0.94,1.0-sideMix);
        vec3 cCobLight=vec3(0.18,0.42,0.92);
        vec3 cCobDeep=vec3(0.000,0.184,0.655);
        vec3 cOrgLight=vec3(0.976,0.48,0.14);
        vec3 cOrgDeep=vec3(0.918,0.345,0.047);

        if(uBloomPass>0.5){
          float lum=(specSharp*0.85+innerBevel*0.40+glintSum*0.44+caustic*0.36)*depthVis*tipMask*edgeSoft*0.28;
          gl_FragColor=vec4(uSpecColor*lum,1.0);
          return;
        }

        float backCool=frontSign<0.0?0.74:1.0;
        vec3 pearlBody=mix(uShadeColor,uBodyColor,clamp((0.40+0.60*diff1)*backCool,0.0,1.0));
        pearlBody=mix(pearlBody,vec3(0.84,0.90,1.00),cobW*(0.32+0.26*(1.0-diff1)));
        pearlBody=mix(pearlBody,vec3(1.00,0.91,0.84),orgW*(0.30+0.24*(1.0-diff1)));
        vec3 col=mix(pearlBody,uSpecColor,clamp(specSheen*0.72+caustic*0.34,0.0,0.88));

        vec3 edgeTint=vec3(0.22,0.26,0.35);
        edgeTint=mix(edgeTint,mix(cCobLight,cCobDeep,fresnel*0.68+0.30),cobW*0.86);
        edgeTint=mix(edgeTint,mix(cOrgLight,cOrgDeep,fresnel*0.68+0.30),orgW*0.86);
        col=mix(col,edgeTint,clamp(fresnel*0.68+rimBand*0.34,0.0,0.86));
        vec3 railCol=mix(vec3(0.11,0.13,0.16),cCobDeep,cobW*0.82);
        railCol=mix(railCol,cOrgDeep,orgW*0.82);
        col=mix(col,railCol,outerRail*0.88*(0.55+0.45*depthVis));

        col=mix(col,uSpecColor,clamp(innerBevel*0.92*(0.45+0.55*diff1)+specSharp*1.00+specRim*0.44,0.0,0.99));
        float fFade=smoothstep(0.06,0.30,ndv);
        vec3 sCol=mix(vec3(0.28,0.36,0.54),cCobLight,cobW*0.75);
        sCol=mix(sCol,cOrgLight,orgW*0.75);
        col=mix(col,sCol,clamp(streamSum*uStreamAlpha*fFade*(0.45+0.55*depthVis),0.0,0.46));
        col=mix(col,uSpecColor,clamp(glintSum*0.82*fFade*depthVis,0.0,0.95));

        float coreAlpha=uBodyOpacity*(0.46+0.54*(1.0-ndv));
        float alpha=(coreAlpha+fresnel*0.42+outerRail*0.52+innerBevel*0.24+streamSum*0.18*fFade+specSharp*0.40)*depthVis*tipMask*edgeSoft;
        gl_FragColor=vec4(col,clamp(alpha,0.0,0.94));
      }else if(uStyleMode<5.5){
        float sideMix=smoothstep(-0.56,0.56,vUv.y+sin(vUv.x*6.283-uTime*0.25)*0.24);
        float cobW=smoothstep(0.26,0.92,sideMix);
        float orgW=smoothstep(0.26,0.92,1.0-sideMix);
        vec3 cCobLight=vec3(0.32,0.62,0.99);
        vec3 cCobDeep=vec3(0.02,0.23,0.76);
        vec3 cOrgLight=vec3(0.99,0.60,0.26);
        vec3 cOrgDeep=vec3(0.918,0.345,0.047);

        vec3 dichroTint=vec3(0.975,0.985,1.000);
        dichroTint=mix(dichroTint,mix(cCobLight,cCobDeep,fresnel*0.64+(1.0-diff1)*0.34),cobW);
        dichroTint=mix(dichroTint,mix(cOrgLight,cOrgDeep,fresnel*0.64+(1.0-diff1)*0.34),orgW);

        if(uBloomPass>0.5){
          float lum=(specSharp*0.94+innerBevel*0.52+glintSum*0.54+caustic*0.68)*depthVis*tipMask*edgeSoft*0.40;
          vec3 emCol=mix(dichroTint,uSpecColor,0.64);
          gl_FragColor=vec4(emCol*lum,1.0);
          return;
        }

        vec3 softBody=vec3(0.975,0.988,1.000);
        softBody=mix(softBody,vec3(0.76,0.87,1.00),cobW*(0.48+0.36*(1.0-diff1)));
        softBody=mix(softBody,vec3(1.00,0.86,0.74),orgW*(0.48+0.36*(1.0-diff1)));
        if(frontSign<0.0){
          softBody=mix(softBody,dichroTint,0.30);
        }
        vec3 col=mix(softBody,uSpecColor,clamp(specSheen*0.62+caustic*0.40,0.0,0.86));
        col=mix(col,dichroTint,clamp(fresnel*0.84+rimBand*0.48,0.0,0.94));
        vec3 edgeDeep=mix(vec3(0.22,0.34,0.56),cCobDeep,cobW);
        edgeDeep=mix(edgeDeep,cOrgDeep,orgW);
        col=mix(col,edgeDeep,outerRail*0.84*depthVis);
        col=mix(col,uSpecColor,clamp(innerBevel*0.95*(0.44+0.56*diff1)+specSharp*1.00+specRim*0.52,0.0,0.99));
        float fFade=smoothstep(0.06,0.28,ndv);
        vec3 threadCol=mix(vec3(0.28,0.42,0.68),cCobDeep,cobW);
        threadCol=mix(threadCol,cOrgDeep,orgW);
        col=mix(col,threadCol,clamp(streamSum*uStreamAlpha*fFade*depthVis,0.0,0.54));
        col=mix(col,uSpecColor,clamp(glintSum*0.92*fFade*depthVis,0.0,0.99));

        float coreAlpha=uBodyOpacity*(0.48+0.52*(1.0-ndv));
        float alpha=(coreAlpha+fresnel*0.48+outerRail*0.58+innerBevel*0.26+streamSum*0.22*fFade+specSharp*0.44)*depthVis*tipMask*edgeSoft;
        gl_FragColor=vec4(col,clamp(alpha,0.0,0.95));
      }else if(uStyleMode<6.5){
        if(uBloomPass>0.5){gl_FragColor=vec4(0.0,0.0,0.0,1.0);return;}

        float sideMix=smoothstep(-0.62,0.62,vUv.y+sin(vUv.x*6.283-uTime*0.22)*0.24);
        float cobW=smoothstep(0.36,0.96,sideMix);
        float orgW=smoothstep(0.36,0.96,1.0-sideMix);
        float isBackFace=frontSign<0.0?1.0:0.0;
        float backTone=mix(1.0,0.74,isBackFace);
        vec3 blueprintFold=vec3(0.62,0.69,0.79);
        vec3 sunlitCrest=vec3(0.973,0.980,0.988);
        vec3 glassBody=mix(blueprintFold,sunlitCrest,clamp((0.36+0.64*diff1)*backTone,0.0,1.0));
        glassBody=mix(glassBody,vec3(0.76,0.84,0.96),cobW*(0.20+0.16*(1.0-diff1)));
        glassBody=mix(glassBody,vec3(0.96,0.87,0.80),orgW*(0.15+0.13*(1.0-diff1)));
        glassBody=mix(glassBody,vec3(0.45,0.52,0.64),clamp(fresnel*0.34+rimBand*0.18,0.0,0.46));
        glassBody=mix(glassBody,uSpecColor,clamp(specSheen*0.72+innerBevel*0.72*(0.45+0.55*diff1)+specSharp*0.98,0.0,0.97));

        float interiorContours=0.0;
        for(int i=0;i<5;i++){
          float fi=float(i);
          float lanePos=mix(-0.68,0.68,fi/4.0);
          float d=abs(vUv.y-lanePos);
          float w=mix(0.010,0.015,1.0-vTaper*0.45);
          float line=exp(-pow(d/w,2.0));
          float wt=(i==2)?0.86:0.66;
          interiorContours+=line*wt;
        }
        float foreshortenFade=smoothstep(0.08,0.36,ndv)*smoothstep(0.16,0.52,vTaper);
        float shadeCurve=clamp((1.0-diff1*0.84)*0.58+fresnel*0.48+isBackFace*0.14,0.0,1.0);
        float threadAlpha=clamp(interiorContours,0.0,1.0)*foreshortenFade*mix(0.14,0.34,shadeCurve);

        float railHalf=mix(0.016,0.023,1.0-vTaper*0.40);
        float dRail=abs(edgeAbs-0.960);
        float crispEdge=1.0-smoothstep(railHalf*0.52,railHalf*1.18,dRail);
        float backRailAtten=mix(1.0,0.50,clamp(isBackFace*0.85+(1.0-vDepthNorm)*0.65,0.0,1.0));
        float railAlpha=crispEdge*mix(0.84,0.96,fresnel*0.45+(1.0-diff1)*0.35)*backRailAtten;
        float l3EdgeSoft=smoothstep(1.0,0.986,edgeAbs);

        vec3 pitchInk=vec3(0.067,0.078,0.102);
        vec3 backSlate=vec3(0.294,0.333,0.388);
        vec3 railInk=mix(pitchInk,backSlate,clamp(isBackFace*0.82+(1.0-vDepthNorm)*0.55,0.0,1.0));
        vec3 silkInk=mix(vec3(0.26,0.33,0.45),pitchInk,0.46);

        float bodyAlpha=mix(0.44,0.68,shadeCurve*0.42+fresnel*0.38);
        vec3 col=mix(glassBody,silkInk,clamp(threadAlpha*1.12,0.0,0.56));
        col=mix(col,railInk,clamp(railAlpha,0.0,0.98));

        float outAlpha=max(bodyAlpha,max(threadAlpha,railAlpha))*depthVis*tipMask*l3EdgeSoft;
        gl_FragColor=vec4(col,clamp(outAlpha,0.0,0.96));
      }else{
        float sideMix=smoothstep(-0.58,0.58,vUv.y+sin(vUv.x*6.283-uTime*0.22)*0.24);
        float cobW=smoothstep(0.28,0.92,sideMix);
        float orgW=smoothstep(0.28,0.92,1.0-sideMix);
        vec3 cCobLight=vec3(0.14,0.40,0.88);
        vec3 cCobDeep=vec3(0.000,0.184,0.655);
        vec3 cOrgLight=vec3(0.98,0.50,0.14);
        vec3 cOrgDeep=vec3(0.918,0.345,0.047);

        if(uBloomPass>0.5){
          float lum=(specSharp*0.92+innerBevel*0.50+glintSum*0.52+caustic*0.44)*depthVis*tipMask*edgeSoft*0.34;
          gl_FragColor=vec4(mix(vec3(1.00,0.98,0.93),uSpecColor,0.78)*lum,1.0);
          return;
        }

        float backDepth=frontSign<0.0?0.76:1.0;
        vec3 porcelain=mix(uShadeColor,uBodyColor,clamp((0.40+0.60*diff1)*backDepth,0.0,1.0));
        porcelain=mix(porcelain,vec3(0.85,0.90,0.98),cobW*(0.32+0.24*(1.0-diff1)));
        porcelain=mix(porcelain,vec3(1.00,0.90,0.81),orgW*(0.32+0.24*(1.0-diff1)));
        vec3 col=mix(porcelain,uSpecColor,clamp(specSheen*0.84+caustic*0.38,0.0,0.92));

        vec3 rimTint=vec3(0.32,0.37,0.46);
        rimTint=mix(rimTint,mix(cCobLight,cCobDeep,fresnel*0.68+0.28),cobW);
        rimTint=mix(rimTint,mix(cOrgLight,cOrgDeep,fresnel*0.68+0.28),orgW);
        col=mix(col,rimTint,clamp(fresnel*0.74+rimBand*0.40,0.0,0.90));
        vec3 railCol=mix(vec3(0.18,0.21,0.26),cCobDeep,cobW);
        railCol=mix(railCol,cOrgDeep,orgW);
        col=mix(col,railCol,outerRail*0.86*(0.55+0.45*depthVis));

        col=mix(col,uSpecColor,clamp(innerBevel*0.98*(0.50+0.50*diff1)+specSharp*1.00+specRim*0.52,0.0,0.99));
        float fFade=smoothstep(0.06,0.30,ndv);
        vec3 sCol=mix(uStreamColor,cCobLight,cobW*0.70);
        sCol=mix(sCol,cOrgLight,orgW*0.70);
        col=mix(col,sCol,clamp(streamSum*uStreamAlpha*fFade*(0.48+0.52*depthVis),0.0,0.52));
        col=mix(col,uStreamGlint,clamp(glintSum*0.90*fFade*depthVis,0.0,0.98));

        float coreAlpha=uBodyOpacity*(0.48+0.52*(1.0-ndv));
        float alpha=(coreAlpha+fresnel*0.46+outerRail*0.56+innerBevel*0.28+streamSum*0.18*fFade+specSharp*0.44)*depthVis*tipMask*edgeSoft;
        gl_FragColor=vec4(col,clamp(alpha,0.0,0.95));
      }
    }
    `
  );

  const arcProg=createProgram(
    `
    precision highp float;
    attribute vec2 aScreen;
    attribute float aSide;
    attribute float aAlong;
    attribute vec4 aColor;
    attribute float aSharp;
    uniform vec2 uRes;
    varying float vSide;
    varying float vAlong;
    varying vec4 vColor;
    varying float vSharp;
    void main(){
      vec2 ndc=vec2((aScreen.x/uRes.x)*2.0-1.0,1.0-(aScreen.y/uRes.y)*2.0);
      gl_Position=vec4(ndc,0.0,1.0);
      vSide=aSide;vAlong=aAlong;vColor=aColor;vSharp=aSharp;
    }
    `,
    `
    precision highp float;
    varying float vSide;
    varying float vAlong;
    varying vec4 vColor;
    varying float vSharp;
    void main(){
      float r=abs(vSide);
      float core=exp(-r*r*mix(3.2,7.6,vSharp));
      float sheath=exp(-r*r*1.8)*mix(0.40,0.28,vSharp);
      float endFade=smoothstep(0.0,0.035,vAlong)*smoothstep(1.0,0.965,vAlong);
      float profile=(core+sheath)*endFade;
      vec3 col=vColor.rgb+vec3(0.24)*core*vSharp;
      gl_FragColor=vec4(col,vColor.a*profile);
    }
    `
  );

  const partProg=createProgram(
    `
    precision highp float;
    attribute vec2 aScreen;
    attribute float aSize;
    attribute vec4 aColor;
    attribute float aBokeh;
    uniform vec2 uRes;
    uniform float uDpr;
    varying vec4 vColor;
    varying float vBokeh;
    void main(){
      vec2 ndc=vec2((aScreen.x/uRes.x)*2.0-1.0,1.0-(aScreen.y/uRes.y)*2.0);
      gl_Position=vec4(ndc,0.0,1.0);
      gl_PointSize=clamp(aSize*uDpr,1.5,48.0*uDpr);
      vColor=aColor;vBokeh=aBokeh;
    }
    `,
    `
    precision highp float;
    varying vec4 vColor;
    varying float vBokeh;
    uniform float uIsDark;
    void main(){
      vec2 p=gl_PointCoord*2.0-1.0;
      float r2=dot(p,p);
      if(r2>1.0)discard;
      float r=sqrt(r2);
      if(uIsDark>0.5){
        float sharpDisc=smoothstep(0.58,0.14,r)+exp(-r2*5.0)*0.35;
        float softBokeh=smoothstep(1.0,0.15,r)*0.65+exp(-r2*2.5)*0.25;
        float mask=mix(sharpDisc,softBokeh,vBokeh);
        gl_FragColor=vec4(vColor.rgb,clamp(vColor.a*mask,0.0,1.0));
      }else{
        float coreGlow=smoothstep(0.46,0.04,r)*0.76;
        float softHalo=exp(-r2*4.4)*0.44;
        vec2 sp=p-vec2(-0.10,-0.10);
        float specPin=exp(-dot(sp,sp)*18.0);
        float nearMask=clamp(coreGlow+softHalo,0.0,1.0);
        vec3 nearCol=mix(vColor.rgb,vec3(1.0),clamp(specPin*0.72+exp(-r2*9.0)*0.22,0.0,0.88));
        float farMask=exp(-r2*2.5)*0.34+smoothstep(0.92,0.22,r)*0.16;
        vec3 farCol=mix(vColor.rgb,vec3(0.97,0.985,1.00),0.44);
        vec3 col=mix(nearCol,farCol,vBokeh);
        float mask=mix(nearMask,farMask,vBokeh);
        gl_FragColor=vec4(col,clamp(vColor.a*mask,0.0,1.0));
      }
    }
    `
  );

  const nodeProg=createProgram(
    `
    precision highp float;
    attribute vec2 aScreen;
    attribute float aSize;
    attribute vec3 aGemColor;
    attribute vec3 aHaloColor;
    attribute vec4 aMeta;
    uniform vec2 uRes;
    uniform float uDpr;
    varying vec3 vGem;
    varying vec3 vHalo;
    varying vec4 vMeta;
    void main(){
      vec2 ndc=vec2((aScreen.x/uRes.x)*2.0-1.0,1.0-(aScreen.y/uRes.y)*2.0);
      gl_Position=vec4(ndc,0.0,1.0);
      gl_PointSize=clamp(aSize*uDpr,4.0,88.0*uDpr);
      vGem=aGemColor;vHalo=aHaloColor;vMeta=aMeta;
    }
    `,
    `
    precision highp float;
    varying vec3 vGem;
    varying vec3 vHalo;
    varying vec4 vMeta;
    uniform vec3 uCoreColor;
    uniform float uIsDark;
    uniform float uTime;
    uniform float uBloomPass;

    void main(){
      vec2 p=gl_PointCoord*2.0-1.0;
      float r=length(p);
      if(r>1.0)discard;

      float alpha=vMeta.x;
      float ringStr=vMeta.y;
      float isFocus=vMeta.z;
      float retStr=vMeta.w;

      float aura=exp(-r*r*(isFocus>0.5?5.6:9.2));
      float softBloom=exp(-r*3.8)*(isFocus>0.5?0.30:0.16);

      if(uBloomPass>0.5){
        float b=(aura*0.54+softBloom)*alpha*(isFocus>0.5?0.56:0.26);
        if(uIsDark<0.5)b*=0.28;
        gl_FragColor=vec4(mix(vGem,vHalo,isFocus)*b,1.0);
        return;
      }

      float gemR=isFocus>0.5?0.21:0.30;
      float gemBody=smoothstep(gemR+0.05,gemR-0.035,r);
      float specD=length(p-vec2(-gemR*0.24,-gemR*0.24));
      float pinpoint=exp(-pow(specD/(gemR*0.45),2.0));
      float gemRim=exp(-pow((r-gemR*0.80)/0.042,2.0))*0.45;

      float ringR=isFocus>0.5?0.52:0.60;
      float ringW=isFocus>0.5?0.019:0.026;
      float haloRing=exp(-pow((r-ringR)/ringW,2.0))*ringStr;

      float angle=atan(p.y,p.x)+uTime*(isFocus>0.5?0.48:0.16);
      float arcDash=smoothstep(0.15,0.45,abs(sin(angle*2.0)));
      float outerOrb=exp(-pow((r-0.76)/0.016,2.0))*retStr*arcDash*(isFocus>0.5?0.82:0.48);

      float star=0.0;
      if(isFocus>0.5&&uIsDark>0.5){
        float sx=exp(-abs(p.y)*32.0)*exp(-abs(p.x)*4.6);
        float sy=exp(-abs(p.x)*32.0)*exp(-abs(p.y)*4.6);
        star=(sx+sy)*0.36;
      }

      vec3 col=mix(vHalo,vGem,clamp(gemBody+aura*0.4,0.0,1.0));
      col=mix(col,uCoreColor,clamp(pinpoint*(uIsDark>0.5?0.90:0.58)+gemRim*0.36+star*0.70,0.0,1.0));
      if(haloRing+outerOrb>0.02){
        col=mix(col,vHalo,clamp((haloRing+outerOrb)*0.9,0.0,1.0));
      }

      float totalA=max(gemBody,max(haloRing*0.80,max(outerOrb*0.74,aura*(isFocus>0.5?0.30:0.16)+star*0.45)));
      gl_FragColor=vec4(col,clamp(totalA*alpha,0.0,1.0));
    }
    `
  );

  const blurProg=createProgram(
    `attribute vec2 aPos; varying vec2 vUv; void main(){ vUv=aPos*0.5+0.5; gl_Position=vec4(aPos,0.0,1.0); }`,
    `
    precision highp float;
    varying vec2 vUv;
    uniform sampler2D uTex;
    uniform vec2 uDir;
    void main(){
      vec4 sum=texture2D(uTex,vUv)*0.227027;
      sum+=texture2D(uTex,vUv+uDir*1.384615)*0.316216;
      sum+=texture2D(uTex,vUv-uDir*1.384615)*0.316216;
      sum+=texture2D(uTex,vUv+uDir*3.230769)*0.070270;
      sum+=texture2D(uTex,vUv-uDir*3.230769)*0.070270;
      gl_FragColor=sum;
    }
    `
  );

  const compProg=createProgram(
    `attribute vec2 aPos; varying vec2 vUv; void main(){ vUv=aPos*0.5+0.5; gl_Position=vec4(aPos,0.0,1.0); }`,
    `
    precision highp float;
    varying vec2 vUv;
    uniform sampler2D uTex;
    uniform float uGain;
    void main(){ gl_FragColor=vec4(texture2D(uTex,vUv).rgb*uGain,1.0); }
    `
  );

  if(!backdropProg||!ribbonProg||!arcProg||!partProg||!nodeProg||!blurProg||!compProg){
    disposedByApp=true;
    for(const prog of [backdropProg,ribbonProg,arcProg,partProg,nodeProg,blurProg,compProg]){
      if(prog)gl.deleteProgram?.(prog);
    }
    try{gl.getExtension?.('WEBGL_lose_context')?.loseContext?.();}catch{}
    if(glCanvas){glCanvas.width=0;glCanvas.height=0;}
    return null;
  }

  const quadBuf=gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER,quadBuf);
  gl.bufferData(gl.ARRAY_BUFFER,new Float32Array([-1,-1,1,-1,-1,1,1,1]),gl.STATIC_DRAW);

  const ribbonVbo=gl.createBuffer();
  const ribbonIbo=gl.createBuffer();
  const arcVbo=gl.createBuffer();
  const partVbo=gl.createBuffer();
  const nodeVbo=gl.createBuffer();

  let uploadedModel=null,sortedIndices=null,stripOrder=null;
  function ensureRibbonBuffers(ribbonModel){
    if(uploadedModel===ribbonModel)return;
    uploadedModel=ribbonModel;
    gl.bindBuffer(gl.ARRAY_BUFFER,ribbonVbo);
    gl.bufferData(gl.ARRAY_BUFFER,ribbonModel.ribbonVerts,gl.STATIC_DRAW);
    const needIdx=ribbonModel.U_STEPS*ribbonModel.V_STEPS*6;
    if(!sortedIndices||sortedIndices.length!==needIdx){
      sortedIndices=new Uint16Array(needIdx);
    }
    if(!stripOrder||stripOrder.length!==ribbonModel.U_STEPS){
      stripOrder=Array.from({length:ribbonModel.U_STEPS},(_,i)=>({ui:i,depth:0}));
    }
  }

  let bloomW=0,bloomH=0,fboA=null,texA=null,fboB=null,texB=null,bloomSupported=true;
  function createFbo(w,h){
    const tex=gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D,tex);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MAG_FILTER,gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE);
    gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,w,h,0,gl.RGBA,gl.UNSIGNED_BYTE,null);
    const fbo=gl.createFramebuffer();
    gl.bindFramebuffer(gl.FRAMEBUFFER,fbo);
    gl.framebufferTexture2D(gl.FRAMEBUFFER,gl.COLOR_ATTACHMENT0,gl.TEXTURE_2D,tex,0);
    const fboStatus=typeof gl.checkFramebufferStatus==='function'
      ?gl.checkFramebufferStatus(gl.FRAMEBUFFER)
      :gl.FRAMEBUFFER_COMPLETE;
    gl.bindFramebuffer(gl.FRAMEBUFFER,null);
    if(fboStatus!==gl.FRAMEBUFFER_COMPLETE){
      if(fbo)gl.deleteFramebuffer?.(fbo);
      if(tex)gl.deleteTexture?.(tex);
      return null;
    }
    return {fbo,tex};
  }
  function ensureCanvasSize(pw,ph){
    if(glCanvas.width!==pw||glCanvas.height!==ph){
      glCanvas.width=pw;
      glCanvas.height=ph;
    }
  }
  function ensureBloomSize(pw,ph){
    if(!bloomSupported)return;
    const bw=Math.max(64,Math.round(pw*0.45));
    const bh=Math.max(64,Math.round(ph*0.45));
    if(bw!==bloomW||bh!==bloomH){
      if(fboA){gl.deleteFramebuffer(fboA);gl.deleteTexture(texA);fboA=null;texA=null;}
      if(fboB){gl.deleteFramebuffer(fboB);gl.deleteTexture(texB);fboB=null;texB=null;}
      const a=createFbo(bw,bh);
      const b=a?createFbo(bw,bh):null;
      if(!a||!b){
        if(a){gl.deleteFramebuffer?.(a.fbo);gl.deleteTexture?.(a.tex);}
        if(b){gl.deleteFramebuffer?.(b.fbo);gl.deleteTexture?.(b.tex);}
        bloomSupported=false;
        bloomW=0;bloomH=0;
        return;
      }
      fboA=a.fbo;texA=a.tex;fboB=b.fbo;texB=b.tex;
      bloomW=bw;bloomH=bh;
    }
  }

  const loc={
    bg:{
      aPos:gl.getAttribLocation(backdropProg,'aPos'),
      uBgCenter:gl.getUniformLocation(backdropProg,'uBgCenter'),
      uBgMid:gl.getUniformLocation(backdropProg,'uBgMid'),
      uBgEdge:gl.getUniformLocation(backdropProg,'uBgEdge'),
      uIsDark:gl.getUniformLocation(backdropProg,'uIsDark'),
      uBgMode:gl.getUniformLocation(backdropProg,'uBgMode'),
      uBackGlowA:gl.getUniformLocation(backdropProg,'uBackGlowA'),
      uBackPosA:gl.getUniformLocation(backdropProg,'uBackPosA'),
      uBackGlowB:gl.getUniformLocation(backdropProg,'uBackGlowB'),
      uBackPosB:gl.getUniformLocation(backdropProg,'uBackPosB'),
      uGrainStrength:gl.getUniformLocation(backdropProg,'uGrainStrength'),
      uShadowStrength:gl.getUniformLocation(backdropProg,'uShadowStrength'),
      uShadowCenter:gl.getUniformLocation(backdropProg,'uShadowCenter'),
      uShadowRadius:gl.getUniformLocation(backdropProg,'uShadowRadius'),
      uStageRes:gl.getUniformLocation(backdropProg,'uStageRes'),
      uSubRes:gl.getUniformLocation(backdropProg,'uSubRes'),
      uSubOffset:gl.getUniformLocation(backdropProg,'uSubOffset'),
      uHelixCenterDom:gl.getUniformLocation(backdropProg,'uHelixCenterDom'),
      uCausticR:gl.getUniformLocation(backdropProg,'uCausticR'),
      uReticleR:gl.getUniformLocation(backdropProg,'uReticleR'),
      uDpr:gl.getUniformLocation(backdropProg,'uDpr'),
      uReticleInk:gl.getUniformLocation(backdropProg,'uReticleInk')
    },
    rib:{
      aPos:gl.getAttribLocation(ribbonProg,'aPos'),
      aNormal:gl.getAttribLocation(ribbonProg,'aNormal'),
      aUv:gl.getAttribLocation(ribbonProg,'aUv'),
      aTaper:gl.getAttribLocation(ribbonProg,'aTaper'),
      aCurv:gl.getAttribLocation(ribbonProg,'aCurv'),
      uRot:gl.getUniformLocation(ribbonProg,'uRot'),
      uScale:gl.getUniformLocation(ribbonProg,'uScale'),
      uRes:gl.getUniformLocation(ribbonProg,'uRes'),
      uCenter:gl.getUniformLocation(ribbonProg,'uCenter'),
      uFov:gl.getUniformLocation(ribbonProg,'uFov'),
      uTime:gl.getUniformLocation(ribbonProg,'uTime'),
      uIsDark:gl.getUniformLocation(ribbonProg,'uIsDark'),
      uStyleMode:gl.getUniformLocation(ribbonProg,'uStyleMode'),
      uBloomPass:gl.getUniformLocation(ribbonProg,'uBloomPass'),
      uBodyColor:gl.getUniformLocation(ribbonProg,'uBodyColor'),
      uTarget:gl.getUniformLocation(ribbonProg,'uTarget'),
      uShadeColor:gl.getUniformLocation(ribbonProg,'uShadeColor'),
      uRimColor:gl.getUniformLocation(ribbonProg,'uRimColor'),
      uSpecColor:gl.getUniformLocation(ribbonProg,'uSpecColor'),
      uIriColor:gl.getUniformLocation(ribbonProg,'uIriColor'),
      uIriStrength:gl.getUniformLocation(ribbonProg,'uIriStrength'),
      uStreamCount:gl.getUniformLocation(ribbonProg,'uStreamCount'),
      uStreamColor:gl.getUniformLocation(ribbonProg,'uStreamColor'),
      uStreamGlint:gl.getUniformLocation(ribbonProg,'uStreamGlint'),
      uStreamAlpha:gl.getUniformLocation(ribbonProg,'uStreamAlpha'),
      uBodyOpacity:gl.getUniformLocation(ribbonProg,'uBodyOpacity'),
      uBackFade:gl.getUniformLocation(ribbonProg,'uBackFade'),
      uCausticBoost:gl.getUniformLocation(ribbonProg,'uCausticBoost'),
      uFocusDim:gl.getUniformLocation(ribbonProg,'uFocusDim')
    },
    arc:{
      aScreen:gl.getAttribLocation(arcProg,'aScreen'),
      aSide:gl.getAttribLocation(arcProg,'aSide'),
      aAlong:gl.getAttribLocation(arcProg,'aAlong'),
      aColor:gl.getAttribLocation(arcProg,'aColor'),
      aSharp:gl.getAttribLocation(arcProg,'aSharp'),
      uRes:gl.getUniformLocation(arcProg,'uRes')
    },
    part:{
      aScreen:gl.getAttribLocation(partProg,'aScreen'),
      aSize:gl.getAttribLocation(partProg,'aSize'),
      aColor:gl.getAttribLocation(partProg,'aColor'),
      aBokeh:gl.getAttribLocation(partProg,'aBokeh'),
      uRes:gl.getUniformLocation(partProg,'uRes'),
      uDpr:gl.getUniformLocation(partProg,'uDpr'),
      uIsDark:gl.getUniformLocation(partProg,'uIsDark')
    },
    node:{
      aScreen:gl.getAttribLocation(nodeProg,'aScreen'),
      aSize:gl.getAttribLocation(nodeProg,'aSize'),
      aGemColor:gl.getAttribLocation(nodeProg,'aGemColor'),
      aHaloColor:gl.getAttribLocation(nodeProg,'aHaloColor'),
      aMeta:gl.getAttribLocation(nodeProg,'aMeta'),
      uRes:gl.getUniformLocation(nodeProg,'uRes'),
      uDpr:gl.getUniformLocation(nodeProg,'uDpr'),
      uCoreColor:gl.getUniformLocation(nodeProg,'uCoreColor'),
      uIsDark:gl.getUniformLocation(nodeProg,'uIsDark'),
      uTime:gl.getUniformLocation(nodeProg,'uTime'),
      uBloomPass:gl.getUniformLocation(nodeProg,'uBloomPass')
    },
    blur:{aPos:gl.getAttribLocation(blurProg,'aPos'),uTex:gl.getUniformLocation(blurProg,'uTex'),uDir:gl.getUniformLocation(blurProg,'uDir')},
    comp:{aPos:gl.getAttribLocation(compProg,'aPos'),uTex:gl.getUniformLocation(compProg,'uTex'),uGain:gl.getUniformLocation(compProg,'uGain')}
  };

  function drawFullscreenQuad(aPosLoc){
    gl.bindBuffer(gl.ARRAY_BUFFER,quadBuf);
    gl.enableVertexAttribArray(aPosLoc);
    gl.vertexAttribPointer(aPosLoc,2,gl.FLOAT,false,0,0);
    gl.drawArrays(gl.TRIANGLE_STRIP,0,4);
    gl.disableVertexAttribArray(aPosLoc);
  }

  function drawBackdropQuad(profile,stageMetrics,dpr,reticleR,cam){
    gl.useProgram(backdropProg);
    gl.uniform3fv(loc.bg.uBgCenter,profile.bgCenter);
    gl.uniform3fv(loc.bg.uBgMid,profile.bgMid);
    gl.uniform3fv(loc.bg.uBgEdge,profile.bgEdge);
    gl.uniform1f(loc.bg.uIsDark,profile.isDark);
    gl.uniform1f(loc.bg.uBgMode,profile.bgMode);
    gl.uniform3fv(loc.bg.uBackGlowA,profile.backGlowA);
    gl.uniform2fv(loc.bg.uBackPosA,profile.backPosA);
    gl.uniform3fv(loc.bg.uBackGlowB,profile.backGlowB);
    gl.uniform2fv(loc.bg.uBackPosB,profile.backPosB);
    gl.uniform1f(loc.bg.uGrainStrength,profile.grainStrength);
    gl.uniform1f(loc.bg.uShadowStrength,reticleR>1.0?profile.shadowStrength:0.0);
    const shX=cam?(0.50+Math.sin(cam.yaw)*0.014):0.50;
    const shY=cam?(0.085-cam.pitch*0.03):0.085;
    const shZoom=cam?cam.zoom:0.84;
    gl.uniform2f(loc.bg.uShadowCenter,shX,clamp(shY,0.04,0.16));
    gl.uniform2f(loc.bg.uShadowRadius,0.24*shZoom,0.044*shZoom);
    gl.uniform2f(loc.bg.uStageRes,stageMetrics.stageW,stageMetrics.stageH);
    gl.uniform2f(loc.bg.uSubRes,stageMetrics.subW,stageMetrics.subH);
    gl.uniform2f(loc.bg.uSubOffset,stageMetrics.offX,stageMetrics.offY);
    gl.uniform2f(loc.bg.uHelixCenterDom,stageMetrics.helixCx,stageMetrics.helixCy);
    gl.uniform1f(loc.bg.uCausticR,stageMetrics.causticR);
    gl.uniform1f(loc.bg.uReticleR,reticleR);
    gl.uniform1f(loc.bg.uDpr,dpr);
    gl.uniform3fv(loc.bg.uReticleInk,profile.reticleInk);
    drawFullscreenQuad(loc.bg.aPos);
  }

  function appendArcBandStrips(bands,projPts,halfWidthBase,col,alpha,sharp,depthScale){
    const n=projPts.length;
    for(let i=0;i<n-1;i++){
      const p0=projPts[i],p1=projPts[i+1];
      const t0=i/(n-1),t1=(i+1)/(n-1);
      const dx=p1.x-p0.x,dy=p1.y-p0.y;
      const len=Math.hypot(dx,dy)||1;
      const nx=-dy/len,ny=dx/len;
      const tap0=0.62+0.38*Math.sin(Math.PI*t0);
      const tap1=0.62+0.38*Math.sin(Math.PI*t1);
      const w0=halfWidthBase*tap0*(0.70+0.36*p0.near);
      const w1=halfWidthBase*tap1*(0.70+0.36*p1.near);
      const a0=alpha*(depthScale?(0.16+0.84*Math.pow(p0.near,1.5)):(0.34+0.66*Math.pow(p0.near,1.15)));
      const a1=alpha*(depthScale?(0.16+0.84*Math.pow(p1.near,1.5)):(0.34+0.66*Math.pow(p1.near,1.15)));
      const axL=p0.x-nx*w0,ayL=p0.y-ny*w0,axR=p0.x+nx*w0,ayR=p0.y+ny*w0;
      const bxL=p1.x-nx*w1,byL=p1.y-ny*w1,bxR=p1.x+nx*w1,byR=p1.y+ny*w1;
      const segDepth=(p0.depth+p1.depth)*0.5;
      const out=bands.length===1?bands[0]:(segDepth>0.14?bands[0]:(segDepth>-0.14?bands[1]:bands[2]));
      out.push(
        axL,ayL,-1,t0,col[0],col[1],col[2],a0,sharp,
        axR,ayR, 1,t0,col[0],col[1],col[2],a0,sharp,
        bxL,byL,-1,t1,col[0],col[1],col[2],a1,sharp,
        bxL,byL,-1,t1,col[0],col[1],col[2],a1,sharp,
        axR,ayR, 1,t0,col[0],col[1],col[2],a0,sharp,
        bxR,byR, 1,t1,col[0],col[1],col[2],a1,sharp
      );
    }
  }

  function appendCometTailStrips(bands,projPts,halfWidthBase,tailCol,headCol,alpha,sharp){
    const n=projPts.length;
    for(let i=0;i<n-1;i++){
      const p0=projPts[i],p1=projPts[i+1];
      const u0=i/(n-1),u1=(i+1)/(n-1);
      const dx=p1.x-p0.x,dy=p1.y-p0.y;
      const len=Math.hypot(dx,dy)||1;
      const nx=-dy/len,ny=dx/len;
      const w0=halfWidthBase*(0.06+0.94*Math.pow(u0,1.35))*(0.68+0.38*p0.near);
      const w1=halfWidthBase*(0.06+0.94*Math.pow(u1,1.35))*(0.68+0.38*p1.near);
      const a0=alpha*Math.pow(u0,2.15)*(0.18+0.82*Math.pow(p0.near,1.35));
      const a1=alpha*Math.pow(u1,2.15)*(0.18+0.82*Math.pow(p1.near,1.35));
      const h0=Math.pow(u0,3.0),h1=Math.pow(u1,3.0);
      const r0=lerp(tailCol[0],headCol[0],h0),g0=lerp(tailCol[1],headCol[1],h0),b0=lerp(tailCol[2],headCol[2],h0);
      const r1=lerp(tailCol[0],headCol[0],h1),g1=lerp(tailCol[1],headCol[1],h1),b1=lerp(tailCol[2],headCol[2],h1);
      const al0=0.05+u0*0.88,al1=0.05+u1*0.88;
      const axL=p0.x-nx*w0,ayL=p0.y-ny*w0,axR=p0.x+nx*w0,ayR=p0.y+ny*w0;
      const bxL=p1.x-nx*w1,byL=p1.y-ny*w1,bxR=p1.x+nx*w1,byR=p1.y+ny*w1;
      const segDepth=(p0.depth+p1.depth)*0.5;
      const out=bands.length===1?bands[0]:(segDepth>0.14?bands[0]:(segDepth>-0.14?bands[1]:bands[2]));
      out.push(
        axL,ayL,-1,al0,r0,g0,b0,a0,sharp,
        axR,ayR, 1,al0,r0,g0,b0,a0,sharp,
        bxL,byL,-1,al1,r1,g1,b1,a1,sharp,
        bxL,byL,-1,al1,r1,g1,b1,a1,sharp,
        axR,ayR, 1,al0,r0,g0,b0,a0,sharp,
        bxR,byR, 1,al1,r1,g1,b1,a1,sharp
      );
    }
  }

  let curW=1,curH=1;

  function drawArcArray(dataArr,additive){
    if(!dataArr.length)return;
    gl.useProgram(arcProg);
    gl.uniform2f(loc.arc.uRes,curW,curH);
    gl.bindBuffer(gl.ARRAY_BUFFER,arcVbo);
    gl.bufferData(gl.ARRAY_BUFFER,new Float32Array(dataArr),gl.DYNAMIC_DRAW);
    const stride=9*4;
    gl.enableVertexAttribArray(loc.arc.aScreen);gl.vertexAttribPointer(loc.arc.aScreen,2,gl.FLOAT,false,stride,0);
    gl.enableVertexAttribArray(loc.arc.aSide);gl.vertexAttribPointer(loc.arc.aSide,1,gl.FLOAT,false,stride,2*4);
    gl.enableVertexAttribArray(loc.arc.aAlong);gl.vertexAttribPointer(loc.arc.aAlong,1,gl.FLOAT,false,stride,3*4);
    gl.enableVertexAttribArray(loc.arc.aColor);gl.vertexAttribPointer(loc.arc.aColor,4,gl.FLOAT,false,stride,4*4);
    gl.enableVertexAttribArray(loc.arc.aSharp);gl.vertexAttribPointer(loc.arc.aSharp,1,gl.FLOAT,false,stride,8*4);
    gl.blendFunc(gl.SRC_ALPHA,additive?gl.ONE:gl.ONE_MINUS_SRC_ALPHA);
    gl.drawArrays(gl.TRIANGLES,0,dataArr.length/9);
    gl.disableVertexAttribArray(loc.arc.aScreen);gl.disableVertexAttribArray(loc.arc.aSide);
    gl.disableVertexAttribArray(loc.arc.aAlong);gl.disableVertexAttribArray(loc.arc.aColor);
    gl.disableVertexAttribArray(loc.arc.aSharp);
  }

  function drawParticleArray(dataArr,dpr,additive,isDarkVal=1.0){
    if(!dataArr.length)return;
    gl.useProgram(partProg);
    gl.uniform2f(loc.part.uRes,curW,curH);
    gl.uniform1f(loc.part.uDpr,dpr);
    gl.uniform1f(loc.part.uIsDark,isDarkVal);
    gl.bindBuffer(gl.ARRAY_BUFFER,partVbo);
    gl.bufferData(gl.ARRAY_BUFFER,new Float32Array(dataArr),gl.DYNAMIC_DRAW);
    const stride=8*4;
    gl.enableVertexAttribArray(loc.part.aScreen);gl.vertexAttribPointer(loc.part.aScreen,2,gl.FLOAT,false,stride,0);
    gl.enableVertexAttribArray(loc.part.aSize);gl.vertexAttribPointer(loc.part.aSize,1,gl.FLOAT,false,stride,2*4);
    gl.enableVertexAttribArray(loc.part.aColor);gl.vertexAttribPointer(loc.part.aColor,4,gl.FLOAT,false,stride,3*4);
    gl.enableVertexAttribArray(loc.part.aBokeh);gl.vertexAttribPointer(loc.part.aBokeh,1,gl.FLOAT,false,stride,7*4);
    gl.blendFunc(gl.SRC_ALPHA,additive?gl.ONE:gl.ONE_MINUS_SRC_ALPHA);
    gl.drawArrays(gl.POINTS,0,dataArr.length/8);
    gl.disableVertexAttribArray(loc.part.aScreen);gl.disableVertexAttribArray(loc.part.aSize);
    gl.disableVertexAttribArray(loc.part.aColor);gl.disableVertexAttribArray(loc.part.aBokeh);
  }

  function drawNodeArray(dataArr,profile,time,dpr,bloomPass){
    if(!dataArr.length)return;
    gl.useProgram(nodeProg);
    gl.uniform2f(loc.node.uRes,curW,curH);
    gl.uniform1f(loc.node.uDpr,dpr);
    gl.uniform3fv(loc.node.uCoreColor,profile.nodeCore);
    gl.uniform1f(loc.node.uIsDark,profile.isDark);
    gl.uniform1f(loc.node.uTime,time);
    gl.uniform1f(loc.node.uBloomPass,bloomPass?1.0:0.0);
    gl.bindBuffer(gl.ARRAY_BUFFER,nodeVbo);
    gl.bufferData(gl.ARRAY_BUFFER,new Float32Array(dataArr),gl.DYNAMIC_DRAW);
    const stride=13*4;
    gl.enableVertexAttribArray(loc.node.aScreen);gl.vertexAttribPointer(loc.node.aScreen,2,gl.FLOAT,false,stride,0);
    gl.enableVertexAttribArray(loc.node.aSize);gl.vertexAttribPointer(loc.node.aSize,1,gl.FLOAT,false,stride,2*4);
    gl.enableVertexAttribArray(loc.node.aGemColor);gl.vertexAttribPointer(loc.node.aGemColor,3,gl.FLOAT,false,stride,3*4);
    gl.enableVertexAttribArray(loc.node.aHaloColor);gl.vertexAttribPointer(loc.node.aHaloColor,3,gl.FLOAT,false,stride,6*4);
    gl.enableVertexAttribArray(loc.node.aMeta);gl.vertexAttribPointer(loc.node.aMeta,4,gl.FLOAT,false,stride,9*4);
    if(bloomPass)gl.blendFunc(gl.ONE,gl.ONE);
    else gl.blendFunc(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA);
    gl.drawArrays(gl.POINTS,0,dataArr.length/13);
    gl.disableVertexAttribArray(loc.node.aScreen);gl.disableVertexAttribArray(loc.node.aSize);
    gl.disableVertexAttribArray(loc.node.aGemColor);gl.disableVertexAttribArray(loc.node.aHaloColor);
    gl.disableVertexAttribArray(loc.node.aMeta);
  }

  function drawRibbonMesh(cam,profile,time,bloomPass,indexOffset,indexCount,focusDim=0.0){
    if(indexCount<=0)return;
    gl.useProgram(ribbonProg);
    gl.uniformMatrix3fv(loc.rib.uRot,false,cam.rotMat3);
    if(loc.rib.uTarget)gl.uniform3fv(loc.rib.uTarget,cam.target||new Float32Array([0,0,0]));
    gl.uniform1f(loc.rib.uScale,cam.scale);
    gl.uniform2f(loc.rib.uRes,cam.w,cam.h);
    gl.uniform2f(loc.rib.uCenter,cam.cx,cam.cyCenter);
    gl.uniform1f(loc.rib.uFov,cam.fovDist);
    gl.uniform1f(loc.rib.uTime,time);
    gl.uniform1f(loc.rib.uIsDark,profile.isDark);
    gl.uniform1f(loc.rib.uStyleMode,profile.styleMode);
    gl.uniform1f(loc.rib.uBloomPass,bloomPass?1.0:0.0);
    if(loc.rib.uFocusDim)gl.uniform1f(loc.rib.uFocusDim,focusDim);
    gl.uniform3fv(loc.rib.uBodyColor,profile.bodyColor);
    gl.uniform3fv(loc.rib.uShadeColor,profile.shadeColor);
    gl.uniform3fv(loc.rib.uRimColor,profile.rimColor);
    gl.uniform3fv(loc.rib.uSpecColor,profile.specColor);
    gl.uniform3fv(loc.rib.uIriColor,profile.iriColor);
    gl.uniform1f(loc.rib.uIriStrength,profile.iriStrength);
    gl.uniform1f(loc.rib.uStreamCount,profile.streamCount);
    gl.uniform3fv(loc.rib.uStreamColor,profile.streamColor);
    gl.uniform3fv(loc.rib.uStreamGlint,profile.streamGlint);
    gl.uniform1f(loc.rib.uStreamAlpha,profile.streamAlpha);
    gl.uniform1f(loc.rib.uBodyOpacity,profile.bodyOpacity);
    gl.uniform1f(loc.rib.uBackFade,profile.backFade);
    gl.uniform1f(loc.rib.uCausticBoost,profile.causticBoost);

    gl.bindBuffer(gl.ARRAY_BUFFER,ribbonVbo);
    const stride=10*4;
    gl.enableVertexAttribArray(loc.rib.aPos);gl.vertexAttribPointer(loc.rib.aPos,3,gl.FLOAT,false,stride,0);
    gl.enableVertexAttribArray(loc.rib.aNormal);gl.vertexAttribPointer(loc.rib.aNormal,3,gl.FLOAT,false,stride,3*4);
    gl.enableVertexAttribArray(loc.rib.aUv);gl.vertexAttribPointer(loc.rib.aUv,2,gl.FLOAT,false,stride,6*4);
    gl.enableVertexAttribArray(loc.rib.aTaper);gl.vertexAttribPointer(loc.rib.aTaper,1,gl.FLOAT,false,stride,8*4);
    gl.enableVertexAttribArray(loc.rib.aCurv);gl.vertexAttribPointer(loc.rib.aCurv,1,gl.FLOAT,false,stride,9*4);

    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,ribbonIbo);
    if(bloomPass)gl.blendFunc(gl.ONE,gl.ONE);
    else gl.blendFunc(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA);
    gl.drawElements(gl.TRIANGLES,indexCount,gl.UNSIGNED_SHORT,indexOffset*2);

    gl.disableVertexAttribArray(loc.rib.aPos);gl.disableVertexAttribArray(loc.rib.aNormal);
    gl.disableVertexAttribArray(loc.rib.aUv);gl.disableVertexAttribArray(loc.rib.aTaper);
    gl.disableVertexAttribArray(loc.rib.aCurv);
  }

  function renderBackdrop(targetCtx,styleId,stageMetrics,dpr){
    if(contextLost||!targetCtx)return false;
    const profile=VIEW_STYLE_PROFILES[styleId]||VIEW_STYLE_PROFILES['silk-glass'];
    const pw=Math.max(2,Math.round(stageMetrics.stageW*dpr));
    const ph=Math.max(2,Math.round(stageMetrics.stageH*dpr));
    ensureCanvasSize(pw,ph);
    gl.bindFramebuffer(gl.FRAMEBUFFER,null);
    gl.viewport(0,0,pw,ph);
    gl.disable(gl.BLEND);
    drawBackdropQuad(profile,{
      stageW:stageMetrics.stageW,
      stageH:stageMetrics.stageH,
      subW:stageMetrics.stageW,
      subH:stageMetrics.stageH,
      offX:0,
      offY:0,
      helixCx:stageMetrics.helixCx,
      helixCy:stageMetrics.helixCy,
      causticR:stageMetrics.causticR
    },dpr,0.0,null);
    targetCtx.setTransform(1,0,0,1,0,0);
    targetCtx.drawImage(glCanvas,0,0,pw,ph,0,0,targetCtx.canvas.width,targetCtx.canvas.height);
    return true;
  }

  function renderScene(targetCtx,styleId,ribbonModel,cam,stageMetrics,dpr,time,focusZero,hoverZero,activeChapterId,arrival=1.0,lockDim=0.0){
    if(contextLost||!targetCtx)return null;
    const sweepRatio=arrival<1.0?1.0-Math.pow(1.0-clamp(arrival,0.0,1.0),3):1.0;
    const lockAnneal=clamp(lockDim,0.0,1.0);
    const profile=VIEW_STYLE_PROFILES[styleId]||VIEW_STYLE_PROFILES['silk-glass'];
    const pw=Math.round(cam.w*dpr);
    const ph=Math.round(cam.h*dpr);
    if(pw<2||ph<2)return [];
    curW=cam.w;curH=cam.h;
    ensureCanvasSize(pw,ph);

    if(!ribbonModel||ribbonModel.count===0){
      gl.bindFramebuffer(gl.FRAMEBUFFER,null);
      gl.viewport(0,0,pw,ph);
      gl.disable(gl.BLEND);
      drawBackdropQuad(profile,stageMetrics,dpr,stageMetrics.causticR,cam);
      targetCtx.setTransform(1,0,0,1,0,0);
      targetCtx.drawImage(glCanvas,0,0,pw,ph,0,0,targetCtx.canvas.width,targetCtx.canvas.height);
      return [];
    }

    ensureBloomSize(pw,ph);
    ensureRibbonBuffers(ribbonModel);

    const hasFocus=focusZero>=0&&focusZero<ribbonModel.count;
    const focusEdges=hasFocus?new Set(ribbonModel.adjEdges[focusZero]):null;
    const focusNeighbors=hasFocus?ribbonModel.adjNeighbors[focusZero]:null;

    const m20=cam.rotMat3[2],m21=cam.rotMat3[5],m22=cam.rotMat3[8];
    const tx=cam.target?cam.target[0]:0,ty=cam.target?cam.target[1]:0,tz=cam.target?cam.target[2]:0;
    const sc=ribbonModel.stripCenters;
    for(let ui=0;ui<ribbonModel.U_STEPS;ui++){
      const b=ui*3;
      stripOrder[ui].ui=ui;
      stripOrder[ui].depth=m20*(sc[b]-tx)+m21*(sc[b+1]-ty)+m22*(sc[b+2]-tz);
    }
    stripOrder.sort((a,b)=>b.depth-a.depth);

    const vCols=ribbonModel.vCols;
    const maxVisibleStrip=sweepRatio<1.0?Math.max(1,Math.round(ribbonModel.U_STEPS*sweepRatio)):ribbonModel.U_STEPS;
    let farCount=0,midCount=0,nearCount=0,idxOff=0;
    for(let s=0;s<ribbonModel.U_STEPS;s++){
      const ui=stripOrder[s].ui;
      if(ui>=maxVisibleStrip)continue;
      const d=stripOrder[s].depth;
      const r0=ui*vCols,r1=(ui+1)*vCols;
      const before=idxOff;
      for(let vi=0;vi<ribbonModel.V_STEPS;vi++){
        const a=r0+vi,b=r1+vi,c=r1+vi+1,dVert=r0+vi+1;
        sortedIndices[idxOff++]=a;sortedIndices[idxOff++]=b;sortedIndices[idxOff++]=c;
        sortedIndices[idxOff++]=a;sortedIndices[idxOff++]=c;sortedIndices[idxOff++]=dVert;
      }
      const added=idxOff-before;
      if(d>0.14)farCount+=added;
      else if(d>-0.14)midCount+=added;
      else nearCount+=added;
    }
    const totalIndices=idxOff;
    const ribBands=[
      {start:0,count:farCount},
      {start:farCount,count:midCount},
      {start:farCount+midCount,count:nearCount}
    ];
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,ribbonIbo);
    gl.bufferData(gl.ELEMENT_ARRAY_BUFFER,idxOff===sortedIndices.length?sortedIndices:sortedIndices.subarray(0,idxOff),gl.DYNAMIC_DRAW);

    const projectedNodes=ribbonModel.nodeAnchors.map(a=>cam.project(a.pos));
    const nodeItems=[];
    for(let i=0;i<projectedNodes.length;i++){
      const pr=projectedNodes[i];
      const deg=ribbonModel.degrees[i];
      const nodeCh=ribbonModel.nodes[i].ch;
      const isFocus=hasFocus&&i===focusZero;
      const isNeigh=hasFocus&&focusNeighbors.has(i);
      const isHover=i===hoverZero;
      const isHub=deg>=3;
      const nodeSweep=sweepRatio<1.0
        ?clamp(((sweepRatio*Math.max(1,ribbonModel.count)-i*0.85)/Math.max(1,ribbonModel.count*0.18))+0.18,0.0,1.0)
        :1.0;
      const nearPow=Math.pow(pr.near,1.55);
      const depthVis=(0.24+0.76*nearPow)*nodeSweep;
      const chMul=(activeChapterId>0&&nodeCh!==activeChapterId)?0.24:1.0;
      const dim=(hasFocus&&!isFocus&&!isNeigh&&!isHover?0.56:1.0)*((isFocus||isNeigh||isHover)?1.0:chMul);

      let size,gem,halo,alpha,ringStr,retStr;
      if(isFocus){
        size=(28.0+Math.sin(time*2.5)*1.6)*(0.75+0.25*nodeSweep);
        gem=profile.nodeFocusGem;halo=profile.nodeHalo;
        alpha=(0.80+0.20*pr.near)*nodeSweep;ringStr=0.92;retStr=0.88;
      }else if(isNeigh){
        size=(18.5+Math.min(2,Math.max(0,deg-1))*1.5)*(0.75+0.25*nodeSweep);
        gem=profile.nodeNeighGem;halo=profile.nodeHalo;
        alpha=(0.76+0.24*pr.near)*nodeSweep;ringStr=0.84;retStr=profile.reticleMode*0.65;
      }else if(isHover){
        size=20.5*(0.75+0.25*nodeSweep);
        gem=profile.nodeHubGem;halo=profile.nodeHalo;
        alpha=0.96*nodeSweep;ringStr=0.84;retStr=0.65;
      }else{
        const baseDot=Math.abs(profile.styleMode-6.0)<0.5?10.2:11.4;
        size=(baseDot+Math.min(3,Math.max(0,deg-1))*2.8)*(0.64+0.42*pr.near)*(0.6+0.4*nodeSweep);
        gem=isHub?profile.nodeHubGem:profile.nodeGem;
        halo=isHub?profile.nodeHalo:profile.nodeGem;
        alpha=(isHub?0.96:0.88)*depthVis*dim;
        ringStr=isHub?(profile.isDark>0.5?0.65:0.86)*depthVis:0.18*depthVis;
        retStr=isHub?profile.reticleMode*0.82*depthVis:0.0;
      }
      nodeItems.push({hero:isFocus||isNeigh||isHover,depth:pr.depth,pr,size,gem,halo,alpha,ringStr,isFocus:isFocus?1.0:0.0,retStr});
    }
    nodeItems.sort((a,b)=>b.depth-a.depth);

    const nodeBands=[[],[],[]],allNonHeroNodes=[],heroNodeArr=[];
    for(let i=0;i<nodeItems.length;i++){
      const n=nodeItems[i];
      const packed=[n.pr.x,n.pr.y,n.size,n.gem[0],n.gem[1],n.gem[2],n.halo[0],n.halo[1],n.halo[2],n.alpha,n.ringStr,n.isFocus,n.retStr];
      if(n.hero)heroNodeArr.push(...packed);
      else{
        allNonHeroNodes.push(...packed);
        const bi=n.depth>0.14?0:(n.depth>-0.14?1:2);
        nodeBands[bi].push(...packed);
      }
    }

    const partBands=[[],[],[]],bloomPartArr=[];
    const isDark=profile.isDark>0.5;
    const isL3Silk=!isDark&&Math.abs(profile.styleMode-6.0)<0.5;
    const lightPartScale=isL3Silk?1.36:1.62;
    const lightBokehScale=isL3Silk?0.64:0.84;
    const lightPartAlphaScale=isL3Silk?0.84:0.92;

    for(let i=0;i<ribbonModel.orderedParticles.length;i++){
      const op=ribbonModel.orderedParticles[i];
      if(op.tier===2&&!profile.extraParticles)continue;
      const s=(op.baseS+time*op.speed)%1;
      const sf=ribbonModel.surface(s,op.lane,op.lift);
      const pos=arrAdd(sf.pos,arrScale(sf.radial,op.radialOut*sf.taper));
      const pr=cam.project(pos);
      const env=Math.sin(Math.PI*s);
      const nearPow=Math.pow(pr.near,1.45);
      const shimmer=0.76+0.24*Math.sin(time*1.8+op.phase);
      const col=op.warm?profile.partWarm:((isL3Silk&&i%9===0)?profile.cometCool:profile.partPrimary);
      const nearSparkBoost=(!isDark&&pr.near>0.72)?1.24:1.0;
      const alpha=clamp(profile.partAlpha*(0.14+0.86*nearPow)*env*shimmer*(isDark?1.0:lightPartAlphaScale)*nearSparkBoost,0,0.96);
      if(alpha<0.025)continue;
      const sz=op.size*(0.65+1.50*nearPow)*(0.65+0.35*sf.taper)*(isDark?2.15:lightPartScale);
      const bokeh=clamp(1.0-pr.near*1.15,0.0,0.85)*((!isDark&&pr.near>0.72)?0.50:1.0);
      const bi=pr.depth>0.14?0:(pr.depth>-0.14?1:2);
      partBands[bi].push(pr.x,pr.y,sz,col[0],col[1],col[2],alpha,bokeh);
      if(isDark&&pr.near>0.56&&op.warm){
        bloomPartArr.push(pr.x,pr.y,sz*1.75,col[0],col[1],col[2],alpha*0.62,0.72);
      }
    }

    for(let i=0;i<ribbonModel.bokehParticles.length;i++){
      const bp=ribbonModel.bokehParticles[i];
      if(bp.extra&&!profile.extraParticles)continue;
      const s=(bp.baseS+time*bp.speed)%1;
      const sf=ribbonModel.surface(s,bp.lane,bp.lift);
      const pos=arrAdd(sf.pos,arrScale(sf.radial,bp.radialOut));
      const pr=cam.project(pos);
      const env=Math.sin(Math.PI*s);
      const twinkle=0.55+0.45*Math.sin(time*1.55+bp.phase);
      const col=bp.warm?profile.partWarm:((isL3Silk&&i%8===0)?profile.cometCool:profile.partPrimary);
      const isFar=pr.near<0.38;
      const nearSparkBoost=(!isDark&&pr.near>0.72)?1.22:1.0;
      const alpha=clamp((isFar?0.30:0.68)*(0.20+0.80*pr.near)*env*twinkle*(profile.extraParticles?1.05:0.86)*(isDark?1.0:lightPartAlphaScale)*nearSparkBoost,0,0.94);
      if(alpha<0.02)continue;
      const sz=bp.size*(isFar?2.4:(1.1+1.15*pr.near))*(isDark?1.05:lightBokehScale);
      const bokeh=(isFar?0.90:clamp(0.42-pr.near*0.35,0.05,0.52))*((!isDark&&pr.near>0.72)?0.55:1.0);
      const bi=pr.depth>0.14?0:(pr.depth>-0.14?1:2);
      partBands[bi].push(pr.x,pr.y,sz,col[0],col[1],col[2],alpha,bokeh);
      if(isDark&&pr.near>0.50){
        bloomPartArr.push(pr.x,pr.y,sz*1.8,col[0],col[1],col[2],alpha*0.44,0.85);
      }
    }

    const restArcBands=[[],[],[]],focusArcBands=[[],[],[]],pulseBands=[[],[],[]];
    const bloomArcs=[],bloomPulses=[];

    let focusOrder=0;
    for(let ei=0;ei<ribbonModel.edges.length;ei++){
      const edge=ribbonModel.edges[ei];
      const projPts=edge.pts.map(cam.project);
      const isFocused=hasFocus&&focusEdges.has(ei);

      if(!isFocused){
        const restCol=edge.qualifies?profile.edgeQualRest:profile.edgeNormRest;
        const chEdgeDim=(activeChapterId>0&&edge.chA!==activeChapterId&&edge.chB!==activeChapterId)?0.28:1.0;
        const restAlpha=profile.edgeRestAlpha*(hasFocus?0.16:1.0)*chEdgeDim;
        appendArcBandStrips(restArcBands,projPts,1.32,restCol,restAlpha,0.60,true);
      }else{
        const conflictCol=isDark?[0.98,0.44,0.20]:[0.91,0.36,0.15];
        const fCol=edge.kind==='conflict'?conflictCol
          :edge.kind==='qualify'?profile.edgeQualFocus
          :edge.kind==='support'?profile.edgeSuppFocus
          :profile.edgeCompFocus;
        appendArcBandStrips(focusArcBands,projPts,isDark?3.8:3.2,fCol,isDark?0.32:0.22,0.0,false);
        appendArcBandStrips(focusArcBands,projPts,1.62,fCol,0.96,1.0,false);
        if(profile.bloomGain>0.1){
          appendArcBandStrips([bloomArcs],projPts,4.0,fCol,isDark?0.44:0.20,0.2,false);
        }

        const dirForward=edge.endpoints[0]===focusZero;
        for(let pkt=0;pkt<2;pkt++){
          const rawT=(time*0.28+focusOrder*0.31+pkt*0.5)%1;
          for(let tr=7;tr>=0;tr--){
            const pT=rawT-tr*0.012;
            if(pT<0||pT>1)continue;
            const evalT=dirForward?pT:1-pT;
            const pr=cam.project(evalRibbonCurve(edge.pts,evalT));
            const energy=Math.pow(1-tr/8,1.25)*(0.35+0.65*pr.near);
            const rad=(tr===0?6.0:(4.2-tr*0.35))*(0.76+0.32*pr.near);
            const pCol=(tr<=1&&isDark)?profile.nodeCore:fCol;
            const bi=pr.depth>0.14?0:(pr.depth>-0.14?1:2);
            pulseBands[bi].push(pr.x,pr.y,rad,pCol[0],pCol[1],pCol[2],energy*0.96,tr===0?0.05:0.35);
            if(tr<=3&&pr.near>0.30&&profile.bloomGain>0.1){
              bloomPulses.push(pr.x,pr.y,rad*1.65,fCol[0],fCol[1],fCol[2],energy*(isDark?0.48:0.20),0.75);
            }
          }
        }
        focusOrder++;
      }
    }

    const cometVis=clamp(1.0-lockAnneal*1.4,0.0,1.0);
    const cometSteps=18;
    for(let ci=0;ci<ribbonModel.ambientComets.length;ci++){
      const cm=ribbonModel.ambientComets[ci];
      let sHead=(cm.baseS+time*cm.speed*cm.dir)%1;
      if(sHead<0)sHead+=1;
      const tipFade=clamp((sHead-0.025)/0.08,0,1)*clamp((0.975-sHead)/0.08,0,1);
      const cAlpha=tipFade*cometVis;
      if(cAlpha<0.02)continue;

      const tailPts=[];
      for(let k=0;k<=cometSteps;k++){
        const frac=k/cometSteps;
        const sk=clamp(sHead-cm.dir*cm.tailLen*(1-frac),0.008,0.992);
        tailPts.push(cam.project(ribbonModel.surface(sk,cm.lane,0.0).pos));
      }
      const cCol=cm.role===1?profile.cometWarm:profile.cometCool;
      const headCol=isDark?profile.nodeCore:[
        lerp(cCol[0],1.0,0.42),lerp(cCol[1],1.0,0.42),lerp(cCol[2],1.0,0.42)
      ];

      appendCometTailStrips(focusArcBands,tailPts,cm.width*(isDark?2.55:2.45),cCol,cCol,cAlpha*(isDark?0.36:0.30),0.0);
      appendCometTailStrips(focusArcBands,tailPts,cm.width*(isDark?1.15:1.20),cCol,headCol,cAlpha*(isDark?0.92:0.94),0.95);
      if(profile.bloomGain>0.08){
        appendCometTailStrips([bloomArcs],tailPts,cm.width*(isDark?3.2:2.4),cCol,headCol,cAlpha*(isDark?0.56:0.18),0.25);
      }

      const pH=tailPts[cometSteps];
      const nearScale=0.22+0.78*Math.pow(pH.near,1.35);
      const hAlpha=cAlpha*nearScale;
      const bi=pH.depth>0.14?0:(pH.depth>-0.14?1:2);
      const haloSz=(isDark?14.5:13.0)*cm.headScale*(0.68+0.42*pH.near);
      const coreSz=(isDark?6.4:6.0)*cm.headScale*(0.72+0.38*pH.near);
      pulseBands[bi].push(pH.x,pH.y,haloSz,cCol[0],cCol[1],cCol[2],hAlpha*(isDark?0.56:0.44),0.82);
      pulseBands[bi].push(pH.x,pH.y,coreSz,headCol[0],headCol[1],headCol[2],hAlpha*(isDark?0.98:0.96),0.04);
      if(profile.bloomGain>0.08&&pH.near>0.22){
        bloomPulses.push(pH.x,pH.y,haloSz*1.45,cCol[0],cCol[1],cCol[2],hAlpha*(isDark?0.72:0.18),0.76);
        if(isDark){
          bloomPulses.push(pH.x,pH.y,coreSz*1.35,1.0,1.0,1.0,hAlpha*0.66,0.18);
        }
      }
    }

    const canBloom=bloomSupported&&Boolean(fboA&&fboB&&texA&&texB)&&profile.bloomGain>0.05;
    if(canBloom){
      gl.bindFramebuffer(gl.FRAMEBUFFER,fboA);
      gl.viewport(0,0,bloomW,bloomH);
      gl.clearColor(0,0,0,1);
      gl.clear(gl.COLOR_BUFFER_BIT);
      gl.enable(gl.BLEND);

      const focusDim=lockAnneal>0.005?clamp(lockAnneal*(0.90+Math.max(0,(cam.zoom-0.85)*0.08)),0.0,0.98):0.0;
      drawRibbonMesh(cam,profile,time,true,0,totalIndices,focusDim);
      drawArcArray(bloomArcs,true);
      if(lockAnneal<0.35)drawParticleArray(bloomPartArr,dpr*0.5,true,profile.isDark);
      drawParticleArray(bloomPulses,dpr*0.5,true,profile.isDark);
      if(lockAnneal<0.35)drawNodeArray(allNonHeroNodes,profile,time,dpr*0.5,true);
      drawNodeArray(heroNodeArr,profile,time,dpr*0.5,true);

      gl.disable(gl.BLEND);
      gl.useProgram(blurProg);
      gl.activeTexture(gl.TEXTURE0);
      gl.uniform1i(loc.blur.uTex,0);
      for(const stride of [1.25,2.75]){
        gl.bindFramebuffer(gl.FRAMEBUFFER,fboB);
        gl.bindTexture(gl.TEXTURE_2D,texA);
        gl.uniform2f(loc.blur.uDir,stride/bloomW,0);
        drawFullscreenQuad(loc.blur.aPos);
        gl.bindFramebuffer(gl.FRAMEBUFFER,fboA);
        gl.bindTexture(gl.TEXTURE_2D,texB);
        gl.uniform2f(loc.blur.uDir,0,stride/bloomH);
        drawFullscreenQuad(loc.blur.aPos);
      }
    }

    gl.bindFramebuffer(gl.FRAMEBUFFER,null);
    gl.viewport(0,0,pw,ph);
    gl.disable(gl.BLEND);
    drawBackdropQuad(profile,stageMetrics,dpr,stageMetrics.causticR,cam);

    gl.enable(gl.BLEND);
    const mainFocusDim=lockAnneal>0.005?clamp(lockAnneal*(0.90+Math.max(0,(cam.zoom-0.85)*0.08)),0.0,0.98):0.0;
    for(let band=0;band<3;band++){
      if(band<2&&lockAnneal<0.35)drawParticleArray(partBands[band],dpr,isDark,profile.isDark);
      drawRibbonMesh(cam,profile,time,false,ribBands[band].start,ribBands[band].count,mainFocusDim);
      drawArcArray(restArcBands[band],isDark);
      drawArcArray(focusArcBands[band],isDark);
      drawParticleArray(pulseBands[band],dpr,isDark,profile.isDark);
      drawNodeArray(nodeBands[band],profile,time,dpr,false);
      if(band===2&&lockAnneal<0.35)drawParticleArray(partBands[band],dpr,isDark,profile.isDark);
    }
    drawNodeArray(heroNodeArr,profile,time,dpr,false);

    if(canBloom){
      gl.useProgram(compProg);
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D,texA);
      gl.uniform1i(loc.comp.uTex,0);
      gl.uniform1f(loc.comp.uGain,profile.bloomGain);
      gl.blendFunc(gl.ONE,isDark?gl.ONE:gl.ONE_MINUS_SRC_COLOR);
      drawFullscreenQuad(loc.comp.aPos);
    }

    targetCtx.setTransform(1,0,0,1,0,0);
    targetCtx.drawImage(glCanvas,0,0,pw,ph,0,0,targetCtx.canvas.width,targetCtx.canvas.height);

    const reticleR=stageMetrics.causticR;
    if(reticleR>1.0&&typeof targetCtx.fillText==='function'){
      targetCtx.save();
      targetCtx.setTransform(dpr,0,0,dpr,0,0);
      targetCtx.font='500 9.5px "SFMono-Regular", ui-monospace, Menlo, monospace';
      targetCtx.fillStyle=profile.cardinalFill;
      targetCtx.textAlign='center';
      targetCtx.textBaseline='alphabetic';
      targetCtx.fillText('0° N',cam.cx,cam.cyCenter-reticleR-7);
      targetCtx.fillText('180° S',cam.cx,cam.cyCenter+reticleR+13);
      targetCtx.textAlign='left';
      targetCtx.fillText('90°',cam.cx+reticleR+7,cam.cyCenter+3);
      targetCtx.textAlign='right';
      targetCtx.fillText('270°',cam.cx-reticleR-7,cam.cyCenter+3);
      targetCtx.restore();
    }

    return projectedNodes.map((pr,i)=>({
      idx:i+1,
      sx:pr.x,
      sy:pr.y,
      r:16,
      near:pr.near
    }));
  }

  function disposeEngine(){
    if(disposedByApp||!gl)return;
    disposedByApp=true;
    contextLost=true;
    try{
      if(fboA){gl.deleteFramebuffer(fboA);fboA=null;}
      if(texA){gl.deleteTexture(texA);texA=null;}
      if(fboB){gl.deleteFramebuffer(fboB);fboB=null;}
      if(texB){gl.deleteTexture(texB);texB=null;}
      for(const buf of [quadBuf,ribbonVbo,ribbonIbo,arcVbo,partVbo,nodeVbo]){
        if(buf)gl.deleteBuffer(buf);
      }
      for(const prog of [backdropProg,ribbonProg,arcProg,partProg,nodeProg,blurProg,compProg]){
        if(prog)gl.deleteProgram(prog);
      }
      gl.getExtension?.('WEBGL_lose_context')?.loseContext?.();
    }catch{}
    if(glCanvas){glCanvas.width=0;glCanvas.height=0;}
    uploadedModel=null;sortedIndices=null;stripOrder=null;
  }

  engineHandle={
    renderBackdrop,
    renderScene,
    dispose:disposeEngine,
    isLost:()=>contextLost,
    isReady:()=>!contextLost&&!disposedByApp,
    get bloomSupported(){return bloomSupported;}
  };
  return engineHandle;
}

let sharedGlMounts=0;
let sharedGlIdleTimer=0;

function getSharedWebGLHelixEngine(){
  if(sharedGlIdleTimer){
    clearTimeout(sharedGlIdleTimer);
    sharedGlIdleTimer=0;
  }
  if(glDisabledForSession)return null;
  if(sharedGlEngine===undefined){
    sharedGlEngine=createWebGLHelixEngine();
  }
  if(!sharedGlEngine||sharedGlEngine.isLost?.())return null;
  return sharedGlEngine;
}

export function prewarmSpecimenWebGL(){
  const engine=getSharedWebGLHelixEngine();
  if(engine&&sharedGlMounts===0&&typeof setTimeout==='function'){
    if(sharedGlIdleTimer)clearTimeout(sharedGlIdleTimer);
    sharedGlIdleTimer=setTimeout(()=>{
      sharedGlIdleTimer=0;
      if(sharedGlMounts===0)releaseSpecimenResources();
    },PREWARM_IDLE_RELEASE_MS);
    sharedGlIdleTimer.unref?.();
  }
  return Boolean(engine);
}

export function releaseSpecimenResources({resetSession=false}={}){
  if(sharedGlIdleTimer){
    clearTimeout(sharedGlIdleTimer);
    sharedGlIdleTimer=0;
  }
  if(sharedGlEngine&&typeof sharedGlEngine.dispose==='function'){
    sharedGlEngine.dispose();
  }
  sharedGlEngine=undefined;
  if(resetSession){
    glContextLossCount=0;
    glDisabledForSession=false;
  }
}

function smoothstep(e0,e1,x){
  const t=clamp((x-e0)/Math.max(1e-5,e1-e0),0,1);
  return t*t*(3-2*t);
}

function drawRoundedPath(ctx,x,y,w,h,r){
  const rad=Math.min(r,w*0.5,h*0.5);
  ctx.beginPath();
  ctx.moveTo(x+rad,y);
  ctx.arcTo(x+w,y,x+w,y+h,rad);
  ctx.arcTo(x+w,y+h,x,y+h,rad);
  ctx.arcTo(x,y+h,x,y,rad);
  ctx.arcTo(x,y,x+w,y,rad);
  ctx.closePath();
}

function wrapCanvasText(ctx,text,maxWidth,maxLines){
  const src=String(text||'').replace(/\s+/g,' ').trim();
  if(!src)return [];
  const lines=[];
  let cur='';
  const tokens=src.match(/[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]|[^\s\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]+\s*|\s+/g)||[src];
  for(const tok of tokens){
    const next=cur+tok;
    if(ctx.measureText(next.trimEnd()).width>maxWidth&&cur.trim()){
      lines.push(cur.trim());
      if(lines.length>=maxLines){
        lines[lines.length-1]=lines[lines.length-1].replace(/.$/,'…');
        return lines;
      }
      cur=tok.trimStart();
    }else{
      cur=next;
    }
  }
  if(cur.trim()&&lines.length<maxLines)lines.push(cur.trim());
  return lines;
}

function drawSemanticLodOverlay(ctx,w,h,dpr,theme,model,ribbonModel,cam,focusZero,zoomMult,nowSec,lockAlpha=1.0,cardPos=null){
  if(!ctx||!model||!ribbonModel||focusZero<0||focusZero>=ribbonModel.count||lockAlpha<0.04)return;
  const row=model.rows[focusZero];
  const anchor=ribbonModel.nodeAnchors[focusZero];
  if(!row||!anchor)return;

  const isDark=theme==='dark';
  // Dimensional-reduction focus appears cleanly when an issue is click-locked (never noisy during hover),
  // Meso closure neighbor tags appear immediately on lock,
  // Micro optical astrolabe unfolds smoothly as user zooms in (2.2x-3.2x).
  const selAlpha=clamp(lockAlpha,0,1);
  const lod1=selAlpha*(0.76+0.24*smoothstep(1.10,1.55,zoomMult));
  const lod2=selAlpha*smoothstep(1.35,1.95,zoomMult);

  const projCenter=cam.project(anchor.pos);
  const fx=projCenter.x;
  const fy=projCenter.y;

  const colBlue=isDark?'#6EA8FF':'#0F38C4';
  const colCyan=isDark?'#7DD3FC':'#0284C7';
  const colBrake=isDark?'#FF7A45':'#E85D26';
  const colSilver=isDark?'rgba(226,232,240,0.68)':'rgba(30,41,59,0.58)';
  const colHair=isDark?'rgba(148,163,184,0.28)':'rgba(15,23,42,0.18)';
  const ink=isDark?'rgba(244,246,251,0.94)':'rgba(15,23,42,0.92)';
  const muted=isDark?'rgba(176,190,210,0.72)':'rgba(71,85,105,0.76)';

  const relColor=kind=>kind==='conflict'?colBrake:(kind==='qualify'?colCyan:colBlue);

  ctx.save();
  ctx.setTransform(dpr,0,0,dpr,0,0);

  // ── STAGE 1: SELECTED LOCUS LUMINOUS RETICLE (Zero boxes — pure hairline viewfinder) ──
  const coreR=14+lod1*6;
  ctx.save();
  ctx.globalAlpha=Math.max(selAlpha,lod1)*(1-lod2*0.65);
  ctx.strokeStyle=colBlue;
  ctx.lineWidth=1.0;
  ctx.beginPath();
  ctx.arc(fx,fy,coreR,0,Math.PI*2);
  ctx.stroke();

  // Four tiny precision crosshair ticks around selected locus
  for(let k=0;k<4;k++){
    const a=k*Math.PI*0.5;
    ctx.beginPath();
    ctx.moveTo(fx+Math.cos(a)*(coreR+3),fy+Math.sin(a)*(coreR+3));
    ctx.lineTo(fx+Math.cos(a)*(coreR+9),fy+Math.sin(a)*(coreR+9));
    ctx.stroke();
  }
  ctx.restore();

  // ── STAGE 2 (LOD 1 · MESO CLOSURE): FRAMELESS STAR-CHART NEIGHBOR WHISPERS ──
  const adjIdxList=ribbonModel.adjEdges[focusZero]||[];
  const conflicts=[];
  const placed=[];
  // Reserve space around focus center so neighbor text never collides with locus
  placed.push({x:fx-46,y:fy-28,w:92,h:56});

  for(const eIdx of adjIdxList){
    const edge=ribbonModel.edges[eIdx];
    if(!edge)continue;
    const otherZero=edge.endpoints[0]===focusZero?edge.endpoints[1]:edge.endpoints[0];
    const otherAnchor=ribbonModel.nodeAnchors[otherZero];
    const otherRow=model.rows[otherZero];
    if(!otherAnchor||!otherRow)continue;
    if(edge.kind==='conflict')conflicts.push({otherRow,otherAnchor});

    const op=cam.project(otherAnchor.pos);
    const rc=relColor(edge.kind);
    const inView=op.x>28&&op.x<w-28&&op.y>28&&op.y<h-42;
    if(!inView){
      // Distant neighbor outside viewport: place a clean perimeter portal tick on the optical reticle rim
      const rimR=Math.min(w,h)*0.415;
      const ang=Math.atan2(op.y-cam.cyCenter,op.x-cam.cx);
      const px=cam.cx+Math.cos(ang)*rimR;
      const py=cam.cyCenter+Math.sin(ang)*rimR;
      const ox=cam.cx+Math.cos(ang)*(rimR+9);
      const oy=cam.cyCenter+Math.sin(ang)*(rimR+9);
      ctx.save();
      ctx.globalAlpha=selAlpha*0.82;
      ctx.strokeStyle=rc;
      ctx.fillStyle=rc;
      ctx.lineWidth=1.4;
      ctx.beginPath();
      ctx.moveTo(px,py);
      ctx.lineTo(ox,oy);
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(px,py,2.4,0,Math.PI*2);
      ctx.fill();
      const tag=edge.kind==='conflict'?`${pad2(otherRow.idx)} ||`:`${pad2(otherRow.idx)}`;
      ctx.font='600 9.5px "SF Mono", Menlo, ui-monospace, monospace';
      ctx.textAlign=Math.cos(ang)>=0?'left':'right';
      ctx.textBaseline='middle';
      ctx.fillText(tag,cam.cx+Math.cos(ang)*(rimR+14),cam.cyCenter+Math.sin(ang)*(rimR+14));
      ctx.restore();
      continue;
    }

    const neighborAlpha=lod1*(1-lod2*0.45);
    if(neighborAlpha<0.04)continue;

    ctx.save();
    ctx.globalAlpha=neighborAlpha;

    // Delicate luminous halo ring on connected neighbor (no solid box!)
    if(edge.kind==='conflict'){
      const pulse=1+0.12*Math.sin(nowSec*3.2);
      ctx.strokeStyle=colBrake;
      ctx.lineWidth=1.4;
      ctx.beginPath();
      ctx.arc(op.x,op.y,11*pulse,0,Math.PI*2);
      ctx.stroke();
      // Signature perpendicular double-bar brake tick (||) on conflict neighbor
      const ang=Math.atan2(op.y-fy,op.x-fx);
      const bx=op.x-Math.cos(ang)*16,by=op.y-Math.sin(ang)*16;
      const px=-Math.sin(ang),py=Math.cos(ang);
      ctx.lineWidth=1.5;
      for(const off of [-2.2,2.2]){
        const cx=bx+Math.cos(ang)*off,cy=by+Math.sin(ang)*off;
        ctx.beginPath();
        ctx.moveTo(cx-px*5,cy-py*5);
        ctx.lineTo(cx+px*5,cy+py*5);
        ctx.stroke();
      }
    }else{
      ctx.strokeStyle=rc;
      ctx.lineWidth=0.9;
      ctx.beginPath();
      ctx.arc(op.x,op.y,8.5,0,Math.PI*2);
      ctx.stroke();
    }

    // Frameless star-chart label with thin 18px angled hairline stem
    const side=(op.x>=fx)?1:-1;
    const labelText=edge.kind==='conflict'
      ?`${pad2(otherRow.idx)}  ${localizeRelShort('conflict').toUpperCase()}  ||`
      :`${pad2(otherRow.idx)}  ${localizeRelShort(edge.kind)}`;
    ctx.font='500 10.5px "SF Mono", Menlo, ui-monospace, monospace';
    const tw=ctx.measureText(labelText).width;
    let lx=side>0?op.x+20:op.x-20-tw;
    let ly=op.y-6;
    lx=clamp(lx,18,Math.max(18,w-tw-18));
    ly=clamp(ly,26,Math.max(26,h-74));
    for(const box of placed){
      if(lx<box.x+box.w+8&&lx+tw>box.x-8&&Math.abs(ly-box.y)<18){
        ly=clamp(box.y+20,26,Math.max(26,h-74));
      }
    }
    placed.push({x:lx,y:ly,w:tw,h:16});

    // Hairline stem + subtle underline (zero rectangle box!)
    ctx.strokeStyle=rc;
    ctx.globalAlpha=neighborAlpha*0.55;
    ctx.lineWidth=0.8;
    ctx.beginPath();
    ctx.moveTo(op.x+side*9,op.y);
    ctx.lineTo(side>0?lx-4:lx+tw+4,ly+4);
    ctx.stroke();

    ctx.globalAlpha=neighborAlpha*0.95;
    ctx.fillStyle=edge.kind==='conflict'?colBrake:ink;
    ctx.textBaseline='middle';
    ctx.fillText(labelText,lx,ly+4);
    ctx.restore();
  }

  // ── STAGE 3 (LOD 2 · MICRO ANATOMY): PURE LUMINOUS OPTICAL ASTROLABE (ZERO BOXES!) ──
  const hasConflict=conflicts.length>0||(row.relByKind?.conflict||0)>0;
  if(lod2>0.03){
    const R_INNER=Math.min(72,Math.min(w,h)*0.145);
    const R_SHIELD=Math.min(108,Math.min(w,h)*0.22);
    const R_ORBIT=Math.min(138,Math.min(w,h)*0.285);

    ctx.save();
    ctx.globalAlpha=lod2;

    // 1. Hairline concentric guide circles (whisper-thin astronomical rings)
    ctx.strokeStyle=colHair;
    ctx.lineWidth=0.75;
    ctx.beginPath();ctx.arc(fx,fy,R_INNER,0,Math.PI*2);ctx.stroke();
    ctx.save();
    ctx.setLineDash([2,5]);
    ctx.beginPath();ctx.arc(fx,fy,R_ORBIT,0,Math.PI*2);ctx.stroke();
    ctx.restore();

    // 2. Inner Dial: Reasoning & Component Fine Radial Filaments (exact real counts)
    const rTicks=Math.min(12,Math.max(0,row.reasonCount||0));
    const cTicks=Math.min(8,Math.max(0,row.compCount||0));
    const totalTicks=rTicks+cTicks;
    if(totalTicks>0){
      for(let i=0;i<totalTicks;i++){
        const ang=-Math.PI*0.5+(i/totalTicks)*Math.PI*2;
        const isReason=i<rTicks;
        const r0=R_INNER-(isReason?11:6);
        const r1=R_INNER+(isReason?6:3);
        ctx.strokeStyle=isReason?colBlue:colSilver;
        ctx.lineWidth=isReason?1.5:0.9;
        ctx.beginPath();
        ctx.moveTo(fx+Math.cos(ang)*r0,fy+Math.sin(ang)*r0);
        ctx.lineTo(fx+Math.cos(ang)*r1,fy+Math.sin(ang)*r1);
        ctx.stroke();
      }
    }

    // 3. Middle Ring: Luminous Boundary Shield Arcs (exact boundCount segments)
    const bCount=Math.max(0,row.boundCount||0);
    if(bCount>0){
      const segs=Math.min(8,bCount);
      const gap=0.22;
      const span=(Math.PI*2-segs*gap)/segs;
      for(let i=0;i<segs;i++){
        const a0=-Math.PI*0.42+i*(span+gap);
        const a1=a0+span;
        const isBrakeArc=hasConflict&&i===0;
        // Soft outer luminous halo
        ctx.save();
        ctx.strokeStyle=isBrakeArc?'rgba(255,122,69,0.28)':'rgba(110,168,255,0.24)';
        ctx.lineWidth=5.0;
        ctx.lineCap='round';
        ctx.beginPath();
        ctx.arc(fx,fy,R_SHIELD,a0,a1);
        ctx.stroke();
        ctx.restore();

        // Crisp 1.6px optical filament
        ctx.strokeStyle=isBrakeArc?colBrake:colBlue;
        ctx.lineWidth=1.6;
        ctx.lineCap='round';
        ctx.beginPath();
        ctx.arc(fx,fy,R_SHIELD,a0,a1);
        ctx.stroke();
      }
    }

    // 4. Conditional Exception Aperture (delicate diamond ◇ on shield ring)
    if(row.exceptionProvided){
      const ga=-Math.PI*0.20;
      const gx=fx+Math.cos(ga)*R_SHIELD;
      const gy=fy+Math.sin(ga)*R_SHIELD;
      ctx.save();
      ctx.translate(gx,gy);
      ctx.rotate(Math.PI*0.25);
      ctx.fillStyle=isDark?'#0B0F17':'#FAF9F6';
      ctx.strokeStyle=colCyan;
      ctx.lineWidth=1.4;
      ctx.beginPath();
      ctx.rect(-4,-4,8,8);
      ctx.fill();
      ctx.stroke();
      ctx.restore();

      ctx.strokeStyle=colCyan;
      ctx.globalAlpha=lod2*0.55;
      ctx.lineWidth=0.75;
      ctx.beginPath();
      ctx.moveTo(gx+7,gy-4);
      ctx.lineTo(gx+26,gy-14);
      ctx.lineTo(gx+86,gy-14);
      ctx.stroke();
      ctx.globalAlpha=lod2*0.92;
      ctx.font='500 9.5px "SF Mono", Menlo, ui-monospace, monospace';
      ctx.fillStyle=colCyan;
      ctx.textBaseline='bottom';
      ctx.fillText(t('例外闸门'),gx+28,gy-17);
    }

    // 5. Outer Orbit: Misuse / Counterexample Satellites (exact misuseCount glowing sparks)
    const mCount=Math.min(10,Math.max(0,row.misuseCount||0));
    if(mCount>0){
      for(let i=0;i<mCount;i++){
        const ma=Math.PI*0.66+(i/Math.max(1,mCount))*Math.PI*0.64;
        const mx=fx+Math.cos(ma)*R_ORBIT;
        const my=fy+Math.sin(ma)*R_ORBIT;
        // Soft spark halo
        ctx.fillStyle='rgba(255,122,69,0.22)';
        ctx.beginPath();ctx.arc(mx,my,6.5,0,Math.PI*2);ctx.fill();
        ctx.fillStyle=colBrake;
        ctx.beginPath();ctx.arc(mx,my,2.5,0,Math.PI*2);ctx.fill();
        // Delicate radial tether to shield ring
        ctx.strokeStyle='rgba(255,122,69,0.32)';
        ctx.lineWidth=0.7;
        ctx.beginPath();
        ctx.moveTo(fx+Math.cos(ma)*R_SHIELD,fy+Math.sin(ma)*R_SHIELD);
        ctx.lineTo(mx,my);
        ctx.stroke();
      }
      // Single quiet label for misuse orbit at bottom-left tangent
      const la=Math.PI*0.78;
      const lx=fx+Math.cos(la)*(R_ORBIT+12);
      const ly=fy+Math.sin(la)*(R_ORBIT+12);
      ctx.font='500 9.5px "SF Mono", Menlo, ui-monospace, monospace';
      ctx.fillStyle=colBrake;
      ctx.textAlign='right';
      ctx.textBaseline='middle';
      ctx.fillText(`${t('误用锚点')} ×${mCount}`,lx,ly);
      ctx.textAlign='left';
    }

    // 6. Conflict Brake Tension Vector (when real conflict edges exist)
    if(hasConflict){
      const cTargets=conflicts.slice(0,2).map(c=>`#${pad2(c.otherRow.idx)}`).join(' · ');
      const ca=-Math.PI*0.76;
      const sx=fx+Math.cos(ca)*R_SHIELD;
      const sy=fy+Math.sin(ca)*R_SHIELD;
      const ex=sx-22,ey=sy-14;
      ctx.strokeStyle=colBrake;
      ctx.lineWidth=1.0;
      ctx.beginPath();
      ctx.moveTo(sx,sy);
      ctx.lineTo(ex,ey);
      ctx.lineTo(ex-92,ey);
      ctx.stroke();
      ctx.font='600 9.5px "SF Mono", Menlo, ui-monospace, monospace';
      ctx.fillStyle=colBrake;
      ctx.textAlign='right';
      ctx.textBaseline='bottom';
      ctx.fillText(cTargets?`CONFLICT BRAKE || ${cTargets}`:`CONFLICT BRAKE ×${row.relByKind?.conflict||1}`,ex-2,ey-4);
      ctx.textAlign='left';
    }

    // 7. Crisp cardinal legend whisper for Reasoning & Boundary rings (top-right / right)
    if(rTicks>0){
      const ra=Math.PI*0.18;
      const rx=fx+Math.cos(ra)*(R_SHIELD+14);
      const ry=fy+Math.sin(ra)*(R_SHIELD+14);
      ctx.font='500 9.5px "SF Mono", Menlo, ui-monospace, monospace';
      ctx.fillStyle=colSilver;
      ctx.textBaseline='middle';
      ctx.fillText(`${t('理由')} ${rTicks} · ${t('边界')} ${bCount}`,rx,ry);
    }

    ctx.restore();
  }

  // ── SMART-QUADRANT OPTICAL CALLOUT CARD (Auto-avoids active arcs & labels, glides smoothly) ──
  if(selAlpha>0.06&&w>=360&&h>=260){
    const cardW=Math.min(246,Math.round(w*0.34));
    ctx.save();
    ctx.font='600 12px -apple-system, BlinkMacSystemFont, "PingFang SC", "Helvetica Neue", sans-serif';
    const qLines=wrapCanvasText(ctx,row.question||row.id,cardW-24,2);
    const cardH=32+Math.max(1,qLines.length)*17;

    // 4 quiet candidate corners inside canvas bounds
    const padX=16,padY=14;
    const candidates=[
      {x:padX,y:h-cardH-padY,bias:0.0},              // Bottom-Left (preferred)
      {x:w-cardW-padX,y:padY,bias:0.15},             // Upper-Right (2nd)
      {x:w-cardW-padX,y:h-cardH-padY,bias:0.35},     // Bottom-Right
      {x:padX,y:padY+12,bias:0.45},                  // Upper-Left
    ];

    // Collect active obstacle points (neighbor nodes, labels, misuse orbit, center)
    const obstacles=[{x:fx,y:fy,r:46+lod2*56}];
    for(const eIdx of adjIdxList){
      const edge=ribbonModel.edges[eIdx];
      if(!edge)continue;
      const otherZero=edge.endpoints[0]===focusZero?edge.endpoints[1]:edge.endpoints[0];
      const otherAnchor=ribbonModel.nodeAnchors[otherZero];
      if(!otherAnchor)continue;
      const op=cam.project(otherAnchor.pos);
      obstacles.push({x:op.x,y:op.y,r:38});
      // Midpoint of arc toward neighbor
      const midPt=cam.project(evalRibbonCurve(edge.pts,0.5));
      obstacles.push({x:midPt.x,y:midPt.y,r:26});
    }
    for(const b of placed){
      obstacles.push({x:b.x+b.w*0.5,y:b.y+b.h*0.5,r:24});
    }

    let bestCand=candidates[0],bestScore=Infinity;
    for(const c of candidates){
      let score=c.bias;
      const cx0=c.x-8,cy0=c.y-8,cx1=c.x+cardW+8,cy1=c.y+cardH+8;
      for(const ob of obstacles){
        const nx=clamp(ob.x,cx0,cx1),ny=clamp(ob.y,cy0,cy1);
        const d=Math.hypot(ob.x-nx,ob.y-ny);
        if(d<ob.r)score+=(ob.r-d)*2.2;
      }
      if(score<bestScore){bestScore=score;bestCand=c;}
    }

    let cx=bestCand.x,cy=bestCand.y;
    if(cardPos){
      if(!cardPos.init){
        cardPos.x=cx;cardPos.y=cy;cardPos.init=true;
      }else{
        cardPos.x+=(cx-cardPos.x)*0.12;
        cardPos.y+=(cy-cardPos.y)*0.12;
      }
      cx=cardPos.x;cy=cardPos.y;
    }

    const accentCol=hasConflict?colBrake:colBlue;
    const anchorX=fx<(cx+cardW*0.5)?cx:(cx+cardW);
    const anchorY=fy<(cy+cardH*0.5)?(cy+14):(cy+cardH-14);
    const dirAng=Math.atan2(anchorY-fy,anchorX-fx);
    const startR=lod2>0.25?(Math.min(w,h)*0.138+6):(coreR+5);
    const sx=fx+Math.cos(dirAng)*startR;
    const sy=fy+Math.sin(dirAng)*startR;
    const elbowX=anchorX+(anchorX===cx?-16:16);
    const elbowY=anchorY;

    // Delicate 45-degree optical leader hairline to central locus
    ctx.globalAlpha=selAlpha*0.52;
    ctx.strokeStyle=accentCol;
    ctx.lineWidth=0.9;
    ctx.beginPath();
    ctx.moveTo(sx,sy);
    ctx.lineTo(elbowX,elbowY);
    ctx.lineTo(anchorX,anchorY);
    ctx.stroke();
    ctx.fillStyle=accentCol;
    ctx.beginPath();
    ctx.arc(sx,sy,2.0,0,Math.PI*2);
    ctx.fill();

    // Frosted minimal glass card
    ctx.globalAlpha=selAlpha*0.96;
    drawRoundedPath(ctx,cx,cy,cardW,cardH,6);
    ctx.fillStyle=isDark?'rgba(10, 16, 28, 0.74)':'rgba(250, 249, 246, 0.86)';
    ctx.fill();
    ctx.strokeStyle=isDark
      ?(hasConflict?'rgba(255, 122, 69, 0.42)':'rgba(110, 168, 255, 0.34)')
      :(hasConflict?'rgba(232, 93, 38, 0.38)':'rgba(15, 56, 196, 0.28)');
    ctx.lineWidth=1.0;
    ctx.stroke();

    // Crisp 2px left accent bar
    ctx.fillStyle=accentCol;
    ctx.fillRect(cx+1,cy+8,2,cardH-16);

    // Kicker row: #17 · 关联 5 (or conflict badge)
    ctx.font='600 9.5px "SF Mono", Menlo, ui-monospace, monospace';
    ctx.fillStyle=accentCol;
    ctx.textAlign='left';
    ctx.textBaseline='top';
    const kicker=hasConflict
      ?`#${pad2(row.idx)}  ·  ${t('关联')} ${row.deg}  ·  ${t('分歧')} ×${conflicts.length||(row.relByKind?.conflict||1)}`
      :`#${pad2(row.idx)}  ·  ${t('关联')} ${row.deg}  ·  ${t('理由')} ${row.reasonCount}`;
    ctx.fillText(kicker,cx+12,cy+9);

    // Issue question (1-2 crisp lines)
    ctx.font='600 12px -apple-system, BlinkMacSystemFont, "PingFang SC", "Helvetica Neue", sans-serif';
    ctx.fillStyle=ink;
    for(let li=0;li<qLines.length;li++){
      ctx.fillText(qLines[li],cx+12,cy+25+li*17);
    }
    ctx.restore();
  }

  // Full issue details already sit at top-left in the left panel; keep the 3D stage ultra-clean.
  ctx.restore();
}

export function mountSpecimenView(root,initialData,{onInspectJudgment,onOpenJudgment}={}){
  const stage=root?.querySelector?.('[data-specimen-stage]');
  if(!stage)return {updateSnapshot(){},updateTheme(){},setFullscreen(){},hydrationQueue:()=>[],dispose(){}};

  let disposed=false,rafId=0;
  sharedGlMounts++;
  let {asset,snap,whole,cachedJudgments}=initialData;
  let model=buildSpecimenModel(asset,snap,whole,cachedJudgments);
  let scene=buildTopologyScene(model);
  let ribbonModel=buildRibbonModel(model);
  let arrivalScene=scene;
  let overviewPending=!!initialData.deferOverview&&overviewNeedsDetails(model,whole);
  let pendingOverview=null,revealAt=null;
  let currentAssetId=asset?.id||'';
  let activeChapterId=0;
  let lockedIdx=null;
  let hoverBarIdx=null;
  let isFullscreen=false;
  let lastBackdropKey='';

  const backdropCanvas=stage.querySelector('#specimenBackdropCanvas');
  const helixCanvas=stage.querySelector('#specimenHelixCanvas');
  const chromCanvas=stage.querySelector('#specimenChromCanvas');
  const hoverReadout=stage.querySelector('#specimenHoverReadout');
  const ac=new AbortController();
  const {signal}=ac;
  const isWebGLActive=()=>!glDisabledForSession&&Boolean(getSharedWebGLHelixEngine()?.isReady?.());

  const reducedMotionQuery=typeof matchMedia==='function'?matchMedia('(prefers-reduced-motion: reduce)'):null;
  let reducedMotion=Boolean(reducedMotionQuery?.matches);
  const animateArrival=initialData.animateArrival!==false&&!reducedMotion&&typeof requestAnimationFrame==='function'&&!!helixCanvas?.isConnected;
  const nowMs=()=>typeof performance!=='undefined'?performance.now():Date.now();
  const getIdleVelY=()=>isWebGLActive()?0.0018:0.0032;
  let lastInteractionMs=nowMs();
  let lastPaintMs=0;
  const anim={
    rotY:isWebGLActive()?ribbonModel.initialYaw:(scene.initialRotY??0.68),
    tiltX:0.04,
    velY:getIdleVelY(),
    targetRotY:null,
    targetTiltX:0.04,
    focusMix:0,
    lockDim:0,
    focusWeights:new Float32Array(Math.max(128,model.n+4)).fill(1.0),
    zoomMult:1.0,
    targetZoomMult:1.0,
    focusTarget:[0,0,0],
    cardPos:{x:16,y:16,init:false},
    dragging:false,
    lastX:0,
    lastY:0,
    dragMoved:0,
    hoverIdx:null,
    lastHits:[],
    startMs:nowMs()
  };
  const idleHint=()=>t('拖拽旋转 · 捏合/滚轮缩放 · 滑过左侧条纹预览，点击锁定');
  const activeLocusIdx=()=>hoverBarIdx??lockedIdx;
  const dprVal=()=>Math.min(typeof window!=='undefined'?window.devicePixelRatio||1:1,2);

  function setFullscreen(next,{restoreFocus=false}={}){
    if(disposed)return;
    const want=Boolean(next);
    if(want===isFullscreen)return;
    isFullscreen=want;
    stage.classList?.toggle?.('is-fullscreen',isFullscreen);
    if(typeof document!=='undefined'&&document.documentElement?.dataset){
      if(isFullscreen)document.documentElement.dataset.specimenFs='true';
      else delete document.documentElement.dataset.specimenFs;
    }
    const dragZone=stage.querySelector('[data-specimen-topbar-drag]');
    if(dragZone){
      if(isFullscreen)dragZone.setAttribute?.('data-tauri-drag-region','');
      else dragZone.removeAttribute?.('data-tauri-drag-region');
    }
    const fsBtn=stage.querySelector('[data-specimen-fullscreen]');
    if(fsBtn){
      const label=isFullscreen?t('退出全屏'):t('全屏');
      const tip=isFullscreen?t('退出全屏视图'):t('全屏查看视图');
      fsBtn.setAttribute?.('aria-pressed',String(isFullscreen));
      fsBtn.setAttribute?.('aria-label',tip);
      fsBtn.title=tip;
      fsBtn.innerHTML=`${isFullscreen?FS_EXIT_SVG:FS_EXPAND_SVG}<span data-specimen-fs-label>${E(label)}</span>`;
      if(restoreFocus)fsBtn.focus?.();
    }
    const repaint=()=>{if(!disposed){paintChromatogram();paintHelix({forceBackdrop:true});}};
    if(typeof requestAnimationFrame==='function')requestAnimationFrame(repaint);
    else repaint();
  }

  function openJudgmentFromStage(id){
    if(!id||typeof onOpenJudgment!=='function')return;
    if(isFullscreen)setFullscreen(false);
    onOpenJudgment(id);
  }

  function targetWeightFor(idx){
    const row=model.rows[idx-1];
    const fIdx=activeLocusIdx();
    let sc=1.0;
    if(activeChapterId>0&&row&&row.ch!==activeChapterId)sc*=0.16;
    if(fIdx!==null&&idx!==fIdx)sc*=0.34;
    return clamp(sc,0.08,1.32);
  }
  function ensureFocusWeightsSize(){
    const need=Math.max(128,(model?.n||0)+4);
    if(!anim.focusWeights||anim.focusWeights.length<need){
      const prev=anim.focusWeights;
      const next=new Float32Array(need).fill(1.0);
      if(prev)next.set(prev.subarray(0,Math.min(prev.length,need)));
      anim.focusWeights=next;
    }
  }
  function snapSpotlightWeights(){
    ensureFocusWeightsSize();
    anim.focusMix=activeLocusIdx()!==null?1:0;
    for(let idx=1;idx<=model.n;idx++){
      anim.focusWeights[idx]=targetWeightFor(idx);
    }
  }

  function rotateToLocus(idx){
    if(isWebGLActive()){
      const anchor=ribbonModel.nodeAnchors[idx-1];
      if(!anchor)return;
      const pos=anchor.pos;
      if(Math.hypot(pos[0],pos[2])>1e-4){
        anim.targetRotY=Math.atan2(pos[2],pos[0])+Math.PI*0.5;
      }
      anim.targetTiltX=clamp(-pos[1]*0.14,-0.35,0.35);
      return;
    }
    const cn=scene.crestNodes[idx-1];
    if(!cn)return;
    const theta=Math.atan2(cn.z,cn.x);
    anim.targetRotY=theta+0.52;
    anim.targetTiltX=clamp(0.04-cn.y*0.075,-0.35,0.45);
  }

  function updateReadoutText(){
    if(!hoverReadout)return;
    const locus=activeLocusIdx();
    if(locus&&model.rows[locus-1]){
      const tag=`#${pad2(locus)}`;
      hoverReadout.textContent=(lockedIdx!==null&&locus===lockedIdx)
        ?t('已锁定 {tag} · 捏合/滚轮缩放微距 · Esc 或点空白返回全局',{tag})
        :t('预览 {tag} · 点击锁定焦点 · 捏合/滚轮可缩放',{tag});
    }else{
      hoverReadout.textContent=idleHint();
    }
  }

  function readStageMetrics(helixRect,w,h,reticleR){
    const bgRect=backdropCanvas?.getBoundingClientRect?.()||stage.getBoundingClientRect?.();
    if(bgRect&&bgRect.width>1&&bgRect.height>1){
      const stageW=Math.max(w,Math.round(bgRect.width));
      const stageH=Math.max(h,Math.round(bgRect.height));
      const offX=(helixRect.left||0)-(bgRect.left||0);
      const offY=(helixRect.top||0)-(bgRect.top||0);
      return {
        stageW,stageH,subW:w,subH:h,offX,offY,
        helixCx:offX+w*0.5,helixCy:offY+h*0.5,causticR:reticleR
      };
    }
    return {
      stageW:w,stageH:h,subW:w,subH:h,offX:0,offY:0,
      helixCx:w*0.5,helixCy:h*0.5,causticR:reticleR
    };
  }

  function paintBackdrop(engine,styleId,stageMetrics,dpr,{force=false}={}){
    if(!backdropCanvas?.isConnected||!engine)return;
    const pw=Math.max(2,Math.round(stageMetrics.stageW*dpr));
    const ph=Math.max(2,Math.round(stageMetrics.stageH*dpr));
    const key=`${styleId}|${pw}x${ph}|${stageMetrics.helixCx.toFixed(1)},${stageMetrics.helixCy.toFixed(1)}|${stageMetrics.causticR.toFixed(1)}|${dpr}`;
    if(!force&&key===lastBackdropKey)return;
    if(backdropCanvas.width!==pw||backdropCanvas.height!==ph){
      backdropCanvas.width=pw;backdropCanvas.height=ph;
    }
    const bCtx=backdropCanvas.getContext?.('2d');
    if(!bCtx)return;
    const ok=engine.renderBackdrop(bCtx,styleId,stageMetrics,dpr);
    if(ok){
      lastBackdropKey=key;
      stage.classList?.toggle?.('has-webgl-backdrop',true);
    }
  }

  function paintHelix({forceBackdrop=false}={}){
    if(disposed)return;
    const now=nowMs(),elapsed=Math.max(0,now-anim.startMs);
    if(revealAt===null&&(!animateArrival||elapsed>=HELIX_SKETCH_MS)&&(!overviewPending||pendingOverview)){
      revealAt=now;
      if(pendingOverview){
        const snapshot=pendingOverview;
        pendingOverview=null;
        overviewPending=false;
        updateSnapshot(snapshot,{paint:false});
      }
    }
    if(!helixCanvas?.isConnected)return;
    const rect=helixCanvas.getBoundingClientRect?.()||{width:520,height:448,left:0,top:0};
    const w=Math.max(120,Math.round(rect.width||520));
    const h=Math.max(120,Math.round(rect.height||448));
    const dpr=dprVal();
    const pw=Math.round(w*dpr),ph=Math.round(h*dpr);
    if(helixCanvas.width!==pw||helixCanvas.height!==ph){
      helixCanvas.width=pw;helixCanvas.height=ph;
    }
    const ctx=helixCanvas.getContext?.('2d');
    if(!ctx)return;
    const theme=(typeof document!=='undefined'&&document.documentElement?.dataset?.theme==='dark')?'dark':'light';
    const nowSec=reducedMotion?0:elapsed*0.001;

    const arrivalRatio=animateArrival
      ?(revealAt===null?0.78*clamp(elapsed/Math.max(1,HELIX_SKETCH_MS),0,1):0.78+0.22*clamp((now-revealAt)/Math.max(1,HELIX_REVEAL_MS),0,1))
      :1.0;

    const activeEngine=getSharedWebGLHelixEngine();
    if(activeEngine){
      const styleId=resolveActiveViewStyle(theme);
      const {reticleR,zoomFactor}=computeRibbonFraming(w,h);
      const stageMetrics=readStageMetrics(rect,w,h,reticleR);
      paintBackdrop(activeEngine,styleId,stageMetrics,dpr,{force:forceBackdrop});
      const focusOne=activeLocusIdx();
      const focusZero=focusOne?focusOne-1:-1;
      const lockedZero=lockedIdx!==null?lockedIdx-1:-1;
      const effectiveLockDim=reducedMotion?(lockedIdx!==null?1.0:0.0):anim.lockDim;
      const hoverZero=(!anim.dragging&&anim.hoverIdx)?anim.hoverIdx-1:-1;
      const idleBreathe=(!reducedMotion&&!anim.dragging&&focusZero<0&&activeChapterId===0&&anim.zoomMult<=1.06)?Math.sin(nowSec*0.62)*0.020:0;
      const cam=makeRibbonCamera(anim.rotY,anim.tiltX+idleBreathe,zoomFactor*anim.zoomMult,w,h,anim.focusTarget);
      const hits=activeEngine.renderScene(ctx,styleId,ribbonModel,cam,stageMetrics,dpr,nowSec,focusZero,hoverZero,activeChapterId,reducedMotion?1.0:arrivalRatio,effectiveLockDim);
      if(hits!==null){
        if(focusZero>=0&&effectiveLockDim>0.04){
          drawSemanticLodOverlay(ctx,w,h,dpr,theme,model,ribbonModel,cam,focusZero,anim.zoomMult,nowSec,effectiveLockDim,anim.cardPos);
        }else{
          anim.cardPos.init=false;
        }
        anim.lastHits=hits;
        if(arrivalRatio>=1.0)arrivalScene=null;
        return;
      }
    }

    stage.classList?.toggle?.('has-webgl-backdrop',false);
    ctx.setTransform(dpr,0,0,dpr,0,0);
    const arrival=revealAt===null
      ? .65*(animateArrival?clamp(elapsed/HELIX_SKETCH_MS,0,1):1)
      : animateArrival ? .66+.34*clamp((now-revealAt)/HELIX_REVEAL_MS,0,1) : 1;
    if(reducedMotion)snapSpotlightWeights();
    anim.lastHits=renderTopologicalHelix(ctx,w,h,scene,{
      theme,
      rotY:anim.rotY,
      tiltX:anim.tiltX,
      activeChapterId,
      focusIdx:activeLocusIdx(),
      focusMix:anim.focusMix,
      focusWeights:anim.focusWeights,
      arrival,
      arrivalScene
    },nowSec);
    if(arrival===1)arrivalScene=null;
  }

  function paintChromatogram({revealRatio=1}={}){
    if(disposed||!chromCanvas||!chromCanvas.isConnected||!model.n)return;
    const rect=chromCanvas.getBoundingClientRect();
    const w=Math.max(160,Math.round(rect.width||300));
    const h=Math.max(64,Math.round(rect.height||78));
    const dpr=dprVal();
    if(chromCanvas.width!==w*dpr||chromCanvas.height!==h*dpr){
      chromCanvas.width=w*dpr;chromCanvas.height=h*dpr;
    }
    const ctx=chromCanvas.getContext?.('2d');
    if(!ctx)return;
    ctx.save();
    ctx.setTransform(dpr,0,0,dpr,0,0);
    ctx.clearRect(0,0,w,h);
    if(revealRatio<1){
      ctx.beginPath();
      ctx.rect(0,0,Math.max(8,w*clamp(revealRatio,0,1)),h);
      ctx.clip();
    }

    const pal=readPalette();
    const padX=8,padY=9,uw=w-padX*2,uh=h-padY*2;
    const xAt=i=>model.n<=1?w*0.5:padX+(i/(model.n-1))*uw;

    // Subtle section dividers and active chapter highlight band.
    if(model.n>1){
      for(let i=0;i<model.chapters.length-1;i++){
        const ch=model.chapters[i];
        const xDiv=(xAt(ch.end-1)+xAt(Math.min(model.n-1,ch.end)))*0.5;
        ctx.strokeStyle=pal.ring;
        ctx.lineWidth=1;
        ctx.beginPath();ctx.moveTo(xDiv,2);ctx.lineTo(xDiv,h-2);ctx.stroke();
      }
      if(activeChapterId>0){
        const activeCh=model.chapters.find(c=>c.id===activeChapterId);
        if(activeCh){
          const x0=xAt(Math.max(0,activeCh.start-1))-4;
          const x1=xAt(Math.min(model.n-1,activeCh.end-1))+4;
          ctx.fillStyle=pal.accentDim;
          ctx.fillRect(x0,0,Math.max(6,x1-x0),h);
        }
      }
    }

    const focusIdx=activeLocusIdx();
    if(focusIdx&&focusIdx>=1&&focusIdx<=model.n){
      const fx=xAt(focusIdx-1);
      ctx.fillStyle=pal.accentDim;ctx.fillRect(fx-6,0,12,h);
      ctx.strokeStyle=pal.accent;ctx.lineWidth=1;
      ctx.beginPath();ctx.moveTo(fx,0);ctx.lineTo(fx,h);ctx.stroke();
    }

    const yGrounds=r=>h-padY-(r.reasoningDepth/model.maxReasoning)*uh*0.86;
    const yGuards=r=>h-padY-(r.coupling/model.maxCoupling)*uh*0.86;

    if(model.n>1){
      // Soft fill beneath Klein-blue reasoning curve.
      ctx.fillStyle=pal.accentSoftFill;
      ctx.beginPath();
      ctx.moveTo(xAt(0),h-padY);
      model.rows.forEach((r,i)=>ctx.lineTo(xAt(i),yGrounds(r)));
      ctx.lineTo(xAt(model.n-1),h-padY);
      ctx.closePath();ctx.fill();

      // Guardrail & relation trace (Ink/Slate).
      ctx.strokeStyle=pal.ink;ctx.lineWidth=1.35;ctx.beginPath();
      model.rows.forEach((r,i)=>{const x=xAt(i),y=yGuards(r);if(i===0)ctx.moveTo(x,y);else ctx.lineTo(x,y);});
      ctx.stroke();

      // Reasoning thickness trace (Klein Blue).
      ctx.strokeStyle=pal.accent;ctx.lineWidth=1.75;ctx.beginPath();
      model.rows.forEach((r,i)=>{const x=xAt(i),y=yGrounds(r);if(i===0)ctx.moveTo(x,y);else ctx.lineTo(x,y);});
      ctx.stroke();
    }else if(model.n===1){
      const r=model.rows[0],cx=xAt(0);
      ctx.fillStyle=pal.ink;ctx.beginPath();ctx.arc(cx,yGuards(r),3,0,Math.PI*2);ctx.fill();
      ctx.fillStyle=pal.accent;ctx.beginPath();ctx.arc(cx,yGrounds(r),3.5,0,Math.PI*2);ctx.fill();
    }

    if(focusIdx&&model.rows[focusIdx-1]){
      const r=model.rows[focusIdx-1],fx=xAt(focusIdx-1);
      ctx.fillStyle=pal.ink;ctx.beginPath();ctx.arc(fx,yGuards(r),2.8,0,Math.PI*2);ctx.fill();
      ctx.fillStyle=pal.orange;ctx.beginPath();ctx.arc(fx,yGrounds(r),3.5,0,Math.PI*2);ctx.fill();
    }
    ctx.restore();
  }

  let lastPlateHtml='';
  let lastSpecStructureKey='';
  let lastFocusedCellIdx=null;
  function applySelectionDOM({paint=true}={}){
    if(disposed)return;
    const focusIdx=activeLocusIdx();
    const focusRow=focusIdx?model.rows[focusIdx-1]:null;
    const isLockedFocus=Boolean(focusIdx&&lockedIdx!==null&&focusIdx===lockedIdx);
    if(stage.dataset)stage.dataset.specimenArchetype=model.archetype;
    stage.classList?.toggle?.('has-focus-locus',Boolean(focusIdx));

    const specWrap=stage.querySelector('[data-specimen-spectrum]');
    const specStructureKey=`${model.assetIdLabel}:${model.n}:${activeChapterId}:${overviewPending}:${model.decodedCount}`;
    if(specWrap){
      specWrap.setAttribute?.('aria-busy',String(overviewPending));
      if(lastSpecStructureKey!==specStructureKey||!specWrap.querySelector?.('.specimen-bands-rack')){
        lastSpecStructureKey=specStructureKey;
        specWrap.innerHTML=spectrumInnerHTML(model,{activeChapterId,focusedIdx:focusIdx,pending:overviewPending});
        lastFocusedCellIdx=focusIdx;
      }else{
        specWrap.querySelector('.specimen-bands-rack')?.classList?.toggle?.('has-focus',Boolean(focusIdx));
        if(lastFocusedCellIdx&&lastFocusedCellIdx!==focusIdx){
          for(const el of specWrap.querySelectorAll(`.specimen-band-cell[data-row-idx="${lastFocusedCellIdx}"]`)){
            el.classList.remove('is-focused');
          }
        }
        if(focusIdx&&lastFocusedCellIdx!==focusIdx){
          for(const el of specWrap.querySelectorAll(`.specimen-band-cell[data-row-idx="${focusIdx}"]`)){
            el.classList.add('is-focused');
          }
        }
        lastFocusedCellIdx=focusIdx;
        const probe=specWrap.querySelector('[data-specimen-band-probe]');
        if(probe){
          if(focusIdx&&model.n>0){
            probe.style.top=(((focusIdx-0.5)/model.n)*100).toFixed(3)+'%';
            probe.hidden=false;
          }else{
            probe.hidden=true;
          }
        }
        const callouts=buildTraitCallouts(model,{activeChapterId,focusedIdx:focusIdx});
        callouts.forEach((c,i)=>{
          const rowEl=specWrap.querySelector(`[data-specimen-callout="${i}"]`);
          if(!rowEl)return;
          rowEl.classList.toggle('is-focus-row',Boolean(c.isFocus));
          const head=rowEl.querySelector('.specimen-trait-head');
          if(head){
            head.innerHTML=`<span class="specimen-mono specimen-trait-kicker">${E(c.kicker)}</span>`
              +(c.isFocus
                ?`<span class="specimen-trait-badge"><i class="specimen-trait-dot ${c.focusTone}" aria-hidden="true"></i>${E(c.focusTag)}</span>`
                :`<i class="specimen-trait-dot ${overviewPending?'is-pending':c.domTone}" aria-hidden="true"></i>`);
          }
          const mainEl=rowEl.querySelector('.specimen-trait-main');
          if(mainEl)mainEl.textContent=overviewPending?'—':c.main;
          const subEl=rowEl.querySelector('.specimen-trait-sub');
          if(subEl)subEl.textContent=overviewPending?'—':c.sub;
        });
      }
    }
    const overviewStatus=stage.querySelector('[data-specimen-overview-status]');
    if(overviewStatus){
      overviewStatus.textContent=spectrumStatusText(model,{activeChapterId,focusedIdx:focusIdx,pending:overviewPending});
      overviewStatus.classList?.toggle?.('is-focus-badge',Boolean(focusIdx&&!overviewPending));
    }

    const waveLegend=stage.querySelector('[data-specimen-wave-legend]');
    if(waveLegend)waveLegend.innerHTML=waveLegendHTML(model,focusIdx);

    for(const bar of stage.querySelectorAll('.specimen-vbar')){
      const idx=Number(bar.dataset.specimenIdx);
      bar.classList.toggle('is-active',idx===focusIdx);
      const r=model.rows[idx-1];
      if(r){
        const stats=locusTelemetryText(r,model.n);
        bar.title=stats;
        bar.setAttribute?.('aria-label',stats);
      }
    }

    for(const btn of stage.querySelectorAll('[data-specimen-chapter-jump]')){
      const cid=Number(btn.dataset.specimenChapterJump);
      btn.classList.toggle('is-active',cid===activeChapterId);
      btn.classList.toggle('is-locus-chapter',Boolean(focusRow&&activeChapterId===0&&cid===focusRow.ch));
    }

    const lowerPanel=stage.querySelector('[data-specimen-lower-panel]');
    if(lowerPanel){
      lowerPanel.innerHTML=lowerPanelInnerHTML(model,{activeChapterId,focusedIdx:focusIdx,locked:isLockedFocus});
    }

    const kicker=stage.querySelector('[data-specimen-part-kicker]');
    if(kicker)kicker.textContent=headerKickerText(model,activeChapterId);
    const partTitle=stage.querySelector('[data-specimen-part-title]');
    if(partTitle)partTitle.textContent=headerTitleText(model,activeChapterId);
    const counter=stage.querySelector('[data-specimen-chapter-counter]');
    if(counter){
      counter.textContent=activeChapterId===0
        ?`${t('全局')} / ${pad2(model.chapters.length)}`
        :`${pad2(activeChapterId)} / ${pad2(model.chapters.length)}`;
    }
    const topbarStats=stage.querySelector('[data-specimen-topbar-stats]');
    if(topbarStats)topbarStats.textContent=topbarStatsText(model);
    const plateStack=stage.querySelector('#specimenPlateStack');
    if(plateStack){
      const nextPlateHtml=plateStackInnerHTML(model);
      if(nextPlateHtml!==lastPlateHtml){
        lastPlateHtml=nextPlateHtml;
        plateStack.innerHTML=nextPlateHtml;
      }
    }

    updateReadoutText();
    paintChromatogram();
    if(paint)paintHelix();
  }

  function focusLocus(idx,{lock=false,forceSelect=false}={}){
    if(!lock){
      applyHoverFocus(idx);
      return;
    }
    noteUserInteraction();
    const row=idx?model.rows[idx-1]:null;
    if(lock){
      const togglingOff=!forceSelect&&lockedIdx===idx&&idx!=null;
      lockedIdx=togglingOff?null:(row?.idx||null);
      if(togglingOff)hoverBarIdx=null;
    }else{
      hoverBarIdx=row?.idx||null;
    }
    const effectiveIdx=activeLocusIdx();
    if(effectiveIdx){
      rotateToLocus(effectiveIdx);
    }else if(activeChapterId===0){
      anim.targetRotY=null;
      anim.targetTiltX=0.04;
    }
    const activeRow=effectiveIdx?model.rows[effectiveIdx-1]:null;
    if(activeRow&&(!activeRow.decoded||!activeRow.statementLead))onInspectJudgment?.(activeRow.id);
    applySelectionDOM();
  }
  function applyHoverFocus(idx){
    const row=idx?model.rows[idx-1]:null;
    const nextHover=row?.idx||null;
    if(hoverBarIdx===nextHover)return;
    noteUserInteraction();
    hoverBarIdx=nextHover;
    const effectiveIdx=activeLocusIdx();
    if(effectiveIdx){
      rotateToLocus(effectiveIdx);
    }else if(activeChapterId===0){
      anim.targetRotY=null;
      anim.targetTiltX=0.04;
    }
    const activeRow=effectiveIdx?model.rows[effectiveIdx-1]:null;
    if(activeRow&&(!activeRow.decoded||!activeRow.statementLead))onInspectJudgment?.(activeRow.id);
    applySelectionDOM();
  }

  function clearLockedLocus(){
    if(lockedIdx===null&&hoverBarIdx===null)return;
    noteUserInteraction();
    lockedIdx=null;
    hoverBarIdx=null;
    if(activeChapterId===0){
      anim.targetRotY=null;
      anim.targetTiltX=0.04;
    }
    anim.targetZoomMult=1.0;
    applySelectionDOM();
  }

  function setChapter(nextId){
    noteUserInteraction();
    const validIds=new Set([0,...model.chapters.map(c=>c.id)]);
    activeChapterId=validIds.has(nextId)?nextId:0;
    hoverBarIdx=null;
    if(activeChapterId===0){
      lockedIdx=null;
      anim.targetRotY=null;
      anim.targetTiltX=0.04;
    }else{
      lockedIdx=null;
      const ch=model.chapters.find(c=>c.id===activeChapterId);
      const midIdx=ch?Math.round((ch.start+ch.end)*0.5):1;
      rotateToLocus(midIdx);
    }
    applySelectionDOM();
  }

  let lastBarPointerMs=0;
  stage.addEventListener('click',event=>{
    const fsBtn=event.target.closest?.('button[data-specimen-fullscreen]');
    if(fsBtn){
      setFullscreen(!isFullscreen);
      return;
    }
    const unlockBtn=event.target.closest?.('[data-specimen-unlock]');
    if(unlockBtn){
      clearLockedLocus();
      return;
    }
    const focusJumpBtn=event.target.closest?.('[data-specimen-focus-jump]');
    if(focusJumpBtn){
      const idx=Number(focusJumpBtn.dataset.specimenFocusJump);
      if(idx)focusLocus(idx,{lock:true,forceSelect:true});
      return;
    }
    const openBtn=event.target.closest?.('[data-specimen-open-judgment]');
    if(openBtn){
      const id=openBtn.dataset.specimenOpenJudgment;
      if(id)openJudgmentFromStage(id);
      return;
    }
    const jumpBtn=event.target.closest?.('[data-specimen-chapter-jump]');
    if(jumpBtn){
      setChapter(Number(jumpBtn.dataset.specimenChapterJump)||0);
      return;
    }
    const stepBtn=event.target.closest?.('[data-specimen-chapter]');
    if(stepBtn&&model.chapters.length){
      const delta=Number(stepBtn.dataset.specimenChapter)||1;
      const cycle=[0,...model.chapters.map(c=>c.id)];
      const curPos=Math.max(0,cycle.indexOf(activeChapterId));
      const nextId=cycle[(curPos+delta+cycle.length)%cycle.length];
      setChapter(nextId);
      return;
    }
    const selBar=event.target.closest?.('[data-specimen-select]');
    if(selBar){
      if(nowMs()-lastBarPointerMs<350)return;
      const idx=Number(selBar.dataset.specimenIdx);
      if(idx)focusLocus(idx,{lock:true});
    }
  },{signal});

  stage.addEventListener('dblclick',event=>{
    const selBar=event.target.closest?.('[data-specimen-select]');
    if(selBar?.dataset?.specimenSelect){
      openJudgmentFromStage(selBar.dataset.specimenSelect);
    }
  },{signal});

  if(typeof window!=='undefined'&&typeof window.addEventListener==='function'){
    window.addEventListener('keydown',event=>{
      if(disposed||event.key!=='Escape')return;
      if(isFullscreen){
        event.preventDefault();
        setFullscreen(false,{restoreFocus:true});
      }else if(lockedIdx!==null){
        event.preventDefault();
        clearLockedLocus();
      }
    },{signal});
  }

  const barcodeEl=stage.querySelector('.specimen-barcode');
  const barIdxFromPointer=event=>{
    if(!model.n)return null;
    const direct=event.target?.closest?.('[data-specimen-idx]');
    if(direct){
      const idx=Number(direct.dataset?.specimenIdx);
      if(idx)return idx;
    }
    const elAt=typeof document!=='undefined'&&typeof document.elementFromPoint==='function'
      ?document.elementFromPoint(event.clientX,event.clientY)?.closest?.('[data-specimen-idx]')
      :null;
    if(elAt){
      const idx=Number(elAt.dataset?.specimenIdx);
      if(idx)return idx;
    }
    if(barcodeEl){
      const rect=barcodeEl.getBoundingClientRect?.();
      if(rect&&rect.height>0){
        const ratio=clamp((event.clientY-(rect.top||0))/Math.max(1,rect.height),0,1);
        return model.n<=1?1:clamp(Math.round(ratio*(model.n-1))+1,1,model.n);
      }
    }
    return null;
  };
  if(barcodeEl){
    let barScrubbing=false;
    let barStartIdx=null;
    let barWasLocked=false;
    let barDragged=false;
    let suppressedHoverIdx=null;
    barcodeEl.addEventListener('pointerdown',event=>{
      noteUserInteraction();
      if(!model.n||(event.button!==undefined&&event.button!==0))return;
      const idx=barIdxFromPointer(event);
      if(!idx)return;
      barScrubbing=true;
      barStartIdx=idx;
      barWasLocked=lockedIdx===idx;
      barDragged=false;
      suppressedHoverIdx=null;
      lastBarPointerMs=nowMs();
      barcodeEl.setPointerCapture?.(event.pointerId);
      if(!barWasLocked)focusLocus(idx,{lock:true,forceSelect:true});
    },{signal});
    barcodeEl.addEventListener('pointermove',event=>{
      noteUserInteraction();
      if(!model.n)return;
      const idx=barIdxFromPointer(event);
      if(!idx)return;
      if(barScrubbing){
        if(idx!==lockedIdx){
          barDragged=true;
          focusLocus(idx,{lock:true,forceSelect:true});
        }
      }else{
        if(idx===suppressedHoverIdx)return;
        suppressedHoverIdx=null;
        if(idx!==hoverBarIdx)focusLocus(idx,{lock:false});
      }
    },{signal});
    const endBarScrub=event=>{
      if(!barScrubbing)return;
      barScrubbing=false;
      barcodeEl.releasePointerCapture?.(event?.pointerId);
      if(!barDragged&&barWasLocked&&barStartIdx===lockedIdx){
        suppressedHoverIdx=barStartIdx;
        clearLockedLocus();
      }
    };
    barcodeEl.addEventListener('pointerup',endBarScrub,{signal});
    barcodeEl.addEventListener('pointercancel',()=>{barScrubbing=false;},{signal});
    barcodeEl.addEventListener('pointerleave',()=>{
      suppressedHoverIdx=null;
      if(!barScrubbing&&hoverBarIdx!==null)focusLocus(null,{lock:false});
    },{signal});
    barcodeEl.addEventListener('click',event=>{
      if(nowMs()-lastBarPointerMs<350)return;
      if(event.target?.closest?.('[data-specimen-select]'))return;
      const idx=barIdxFromPointer(event);
      if(idx)focusLocus(idx,{lock:true});
    },{signal});
  }

  if(helixCanvas){
    const hitTestHelix=(clientX,clientY)=>{
      const rect=helixCanvas.getBoundingClientRect?.()||{left:0,top:0};
      const mx=clientX-(rect.left||0),my=clientY-(rect.top||0);
      let best=null,bestScore=Infinity;
      for(const h of anim.lastHits){
        const d=Math.hypot(mx-h.sx,my-h.sy);
        if(d<=h.r){
          const score=d+(1-(h.near??0.5))*6.5;
          if(score<bestScore){bestScore=score;best=h.idx;}
        }
      }
      return best;
    };
    helixCanvas.addEventListener('pointerdown',event=>{
      noteUserInteraction();
      anim.dragging=true;anim.targetRotY=null;anim.lastX=event.clientX;anim.lastY=event.clientY;anim.dragMoved=0;
      helixCanvas.setPointerCapture?.(event.pointerId);
    },{signal});
    helixCanvas.addEventListener('pointermove',event=>{
      noteUserInteraction();
      if(anim.dragging){
        const dx=event.clientX-anim.lastX,dy=event.clientY-anim.lastY;
        anim.rotY+=dx*0.0085;
        anim.tiltX=clamp(anim.tiltX+dy*0.0055,-0.45,0.55);
        anim.targetTiltX=anim.tiltX;
        anim.velY=clamp(dx*0.0028,-0.045,0.045);
        anim.dragMoved+=Math.hypot(dx,dy);
        anim.lastX=event.clientX;anim.lastY=event.clientY;
        paintHelix();
      }else{
        const best=hitTestHelix(event.clientX,event.clientY);
        if(best!==anim.hoverIdx){
          anim.hoverIdx=best;
          helixCanvas.style.cursor=best?'pointer':'grab';
          paintHelix();
        }
      }
    },{signal});
    helixCanvas.addEventListener('dblclick',()=>{
      const locus=anim.hoverIdx||lockedIdx;
      const row=locus?model.rows[locus-1]:null;
      if(row?.id)openJudgmentFromStage(row.id);
    },{signal});
    const applyZoomDelta=(nextRaw,zoomingOut)=>{
      const maxZ=lockedIdx!==null?2.15:1.85;
      const clamped=clamp(nextRaw,1.0,maxZ);
      anim.targetZoomMult=(zoomingOut&&clamped<1.02)?1.0:clamped;
      syncAnimationLoop();
      paintHelix();
    };
    helixCanvas.addEventListener('wheel',event=>{
      noteUserInteraction();
      if(!isWebGLActive()||!model.n)return;
      event.preventDefault();
      const dy=Number(event.deltaY)||0;
      if(dy===0)return;
      // Trackpad pinch emits ctrlKey=true with small deltaY; normal trackpad scroll also uses small deltaY.
      const gain=event.ctrlKey?0.014:0.0042;
      const factor=Math.exp(-clamp(dy,-160,160)*gain);
      applyZoomDelta(anim.targetZoomMult*factor,dy>0);
    },{passive:false,signal});
    let gestureBaseZoom=1.0;
    helixCanvas.addEventListener('gesturestart',event=>{
      noteUserInteraction();
      if(!isWebGLActive()||!model.n)return;
      event.preventDefault();
      gestureBaseZoom=anim.targetZoomMult;
    },{passive:false,signal});
    helixCanvas.addEventListener('gesturechange',event=>{
      noteUserInteraction();
      if(!isWebGLActive()||!model.n)return;
      event.preventDefault();
      const sc=Number(event.scale);
      if(!Number.isFinite(sc)||sc<=0)return;
      applyZoomDelta(gestureBaseZoom*sc,sc<1.0);
    },{passive:false,signal});
    helixCanvas.addEventListener('gestureend',event=>{
      noteUserInteraction();
      if(!isWebGLActive()||!model.n)return;
      event.preventDefault();
    },{passive:false,signal});
    const endDrag=event=>{
      const wasClick=anim.dragging&&anim.dragMoved<5;
      anim.dragging=false;
      const hitIdx=wasClick&&event&&Number.isFinite(event.clientX)&&Number.isFinite(event.clientY)
        ?hitTestHelix(event.clientX,event.clientY)
        :anim.hoverIdx;
      anim.hoverIdx=hitIdx;
      helixCanvas.style.cursor=hitIdx?'pointer':'grab';
      if(wasClick){
        if(hitIdx){
          focusLocus(hitIdx,{lock:true});
        }else if(lockedIdx!==null){
          clearLockedLocus();
        }
      }
    };
    helixCanvas.addEventListener('pointerup',endDrag,{signal});
    helixCanvas.addEventListener('pointercancel',()=>{anim.dragging=false;},{signal});
    helixCanvas.addEventListener('pointerleave',()=>{
      anim.dragging=false;
      if(anim.hoverIdx!=null){
        anim.hoverIdx=null;
        helixCanvas.style.cursor='grab';
        paintHelix();
      }
    },{signal});
  }

  if(chromCanvas){
    const locusFromChromX=clientX=>{
      const rect=chromCanvas.getBoundingClientRect?.()||{left:0,width:300};
      const ratio=clamp((clientX-(rect.left||0)-8)/Math.max(1,(rect.width||300)-16),0,1);
      return model.n<=1?1:clamp(Math.round(ratio*(model.n-1))+1,1,model.n);
    };
    let chromScrubbing=false;
    let chromStartIdx=null;
    let chromWasLocked=false;
    let chromDragged=false;
    let suppressedChromHoverIdx=null;
    let hoverFromChrom=false;
    let lastChromPointerMs=0;
    chromCanvas.addEventListener('pointerdown',event=>{
      noteUserInteraction();
      if(!model.n||(event.button!==undefined&&event.button!==0))return;
      const idx=locusFromChromX(event.clientX);
      chromScrubbing=true;
      chromStartIdx=idx;
      chromWasLocked=lockedIdx===idx;
      chromDragged=false;
      suppressedChromHoverIdx=null;
      hoverFromChrom=true;
      lastChromPointerMs=nowMs();
      chromCanvas.setPointerCapture?.(event.pointerId);
      if(!chromWasLocked)focusLocus(idx,{lock:true,forceSelect:true});
    },{signal});
    chromCanvas.addEventListener('pointermove',event=>{
      noteUserInteraction();
      if(!model.n)return;
      const idx=locusFromChromX(event.clientX);
      if(chromScrubbing){
        if(lockedIdx!==idx){
          chromDragged=true;
          focusLocus(idx,{lock:true,forceSelect:true});
        }
      }else{
        if(idx===suppressedChromHoverIdx)return;
        suppressedChromHoverIdx=null;
        hoverFromChrom=true;
        if(idx!==hoverBarIdx)focusLocus(idx,{lock:false});
      }
    },{signal});
    const endChromScrub=event=>{
      if(!chromScrubbing)return;
      chromScrubbing=false;
      chromCanvas.releasePointerCapture?.(event?.pointerId);
      if(!chromDragged&&chromWasLocked&&chromStartIdx===lockedIdx){
        suppressedChromHoverIdx=chromStartIdx;
        hoverFromChrom=false;
        clearLockedLocus();
      }
    };
    chromCanvas.addEventListener('pointerup',endChromScrub,{signal});
    chromCanvas.addEventListener('pointercancel',()=>{chromScrubbing=false;},{signal});
    chromCanvas.addEventListener('pointerleave',()=>{
      suppressedChromHoverIdx=null;
      if(!chromScrubbing&&hoverFromChrom&&hoverBarIdx!==null){
        hoverFromChrom=false;
        focusLocus(null,{lock:false});
      }
    },{signal});
    chromCanvas.addEventListener('click',event=>{
      if(!model.n)return;
      if(nowMs()-lastChromPointerMs<350)return;
      focusLocus(locusFromChromX(event.clientX),{lock:true,forceSelect:true});
    },{signal});
  }

  const spectrumEl=stage.querySelector('[data-specimen-spectrum]');
  if(spectrumEl){
    const getBandsRect=()=>{
      const colsEl=spectrumEl.querySelector?.('.specimen-bands-cols');
      const rect=colsEl?.getBoundingClientRect?.();
      return (rect&&rect.height>0&&rect.width>0)?rect:null;
    };
    const isInsideBands=(event,rect)=>
      event.clientX>=rect.left-5&&event.clientX<=rect.right+5
      &&event.clientY>=rect.top-3&&event.clientY<=rect.bottom+3;
    const bandIdxFromY=(clientY,rect)=>{
      const ratio=clamp((clientY-rect.top)/Math.max(1,rect.height),0,1);
      return model.n<=1?1:clamp(Math.floor(ratio*model.n)+1,1,model.n);
    };
    let bandScrubbing=false;
    let bandStartIdx=null;
    let bandWasLocked=false;
    let bandDragged=false;
    let suppressedBandHoverIdx=null;
    let hoverFromBands=false;
    spectrumEl.addEventListener('pointerdown',event=>{
      noteUserInteraction();
      if(!model.n||(event.button!==undefined&&event.button!==0))return;
      const rect=getBandsRect();
      if(!rect||!isInsideBands(event,rect))return;
      const idx=bandIdxFromY(event.clientY,rect);
      bandScrubbing=true;
      bandStartIdx=idx;
      bandWasLocked=lockedIdx===idx;
      bandDragged=false;
      suppressedBandHoverIdx=null;
      hoverFromBands=true;
      spectrumEl.setPointerCapture?.(event.pointerId);
      if(!bandWasLocked)focusLocus(idx,{lock:true,forceSelect:true});
    },{signal});
    spectrumEl.addEventListener('pointermove',event=>{
      noteUserInteraction();
      if(!model.n)return;
      const rect=getBandsRect();
      if(!rect)return;
      if(bandScrubbing){
        const idx=bandIdxFromY(event.clientY,rect);
        if(lockedIdx!==idx){
          bandDragged=true;
          focusLocus(idx,{lock:true,forceSelect:true});
        }
        return;
      }
      if(!isInsideBands(event,rect)){
        suppressedBandHoverIdx=null;
        if(hoverFromBands&&hoverBarIdx!==null){
          hoverFromBands=false;
          focusLocus(null,{lock:false});
        }
        return;
      }
      const idx=bandIdxFromY(event.clientY,rect);
      if(idx===suppressedBandHoverIdx)return;
      suppressedBandHoverIdx=null;
      hoverFromBands=true;
      if(idx!==hoverBarIdx)focusLocus(idx,{lock:false});
    },{signal});
    const endBandScrub=event=>{
      if(!bandScrubbing)return;
      bandScrubbing=false;
      spectrumEl.releasePointerCapture?.(event?.pointerId);
      if(!bandDragged&&bandWasLocked&&bandStartIdx===lockedIdx){
        suppressedBandHoverIdx=bandStartIdx;
        hoverFromBands=false;
        clearLockedLocus();
      }
    };
    spectrumEl.addEventListener('pointerup',endBandScrub,{signal});
    spectrumEl.addEventListener('pointercancel',()=>{bandScrubbing=false;},{signal});
    spectrumEl.addEventListener('pointerleave',()=>{
      suppressedBandHoverIdx=null;
      if(!bandScrubbing&&hoverFromBands&&hoverBarIdx!==null){
        hoverFromBands=false;
        focusLocus(null,{lock:false});
      }
    },{signal});
  }

  let ro=null,mo=null,dialogMo=null,chromRevealedOnce=!animateArrival;
  if(typeof ResizeObserver==='function'){
    ro=new ResizeObserver(()=>{if(!disposed){paintHelix({forceBackdrop:true});paintChromatogram();}});
    ro.observe(stage);
  }
  if(typeof MutationObserver==='function'&&typeof document!=='undefined'&&document.documentElement){
    mo=new MutationObserver(()=>{if(!disposed){paintChromatogram();paintHelix({forceBackdrop:true});}});
    mo.observe(document.documentElement,{attributes:true,attributeFilter:['data-theme','data-view-style']});
  }
  const unsubSettings=typeof onSettingsChange==='function'
    ?onSettingsChange(()=>{if(!disposed){paintChromatogram();paintHelix({forceBackdrop:true});}})
    :null;

  function noteUserInteraction(){
    lastInteractionMs=nowMs();
    if(typeof syncAnimationLoop==='function')syncAnimationLoop();
  }

  function canRunAnimationLoop(){
    if(disposed||reducedMotion||!helixCanvas?.isConnected)return false;
    if(typeof document!=='undefined'){
      if(document.hidden)return false;
      if(typeof document.hasFocus==='function'&&!document.hasFocus())return false;
      if(document.querySelector?.('dialog[open]'))return false;
    }
    return true;
  }

  function syncAnimationLoop(){
    if(canRunAnimationLoop()){
      if(!rafId&&typeof requestAnimationFrame==='function'){
        rafId=requestAnimationFrame(tick);
      }
      return;
    }
    if(rafId&&typeof cancelAnimationFrame==='function'){
      cancelAnimationFrame(rafId);
    }
    rafId=0;
  }

  function tick(){
    rafId=0;
    if(!canRunAnimationLoop())return;
    const now=nowMs();
    const isActive=anim.dragging||(now-lastInteractionMs)<IDLE_AFTER_MS||(animateArrival&&revealAt===null);
    const minInterval=isActive?ACTIVE_FRAME_INTERVAL_MS:IDLE_FRAME_INTERVAL_MS;
    if(lastPaintMs>0&&(now-lastPaintMs)<minInterval-0.5){
      if(canRunAnimationLoop()&&typeof requestAnimationFrame==='function'){
        rafId=requestAnimationFrame(tick);
      }
      return;
    }
    const dtScale=lastPaintMs>0?clamp((now-lastPaintMs)/ACTIVE_FRAME_INTERVAL_MS,0.5,4.0):1.0;
    lastPaintMs=now;
    ensureFocusWeightsSize();
    const fIdx=activeLocusIdx();
    const targetMix=fIdx!==null?1:0;
    anim.focusMix+=(targetMix-anim.focusMix)*0.16;
    if(Math.abs(targetMix-anim.focusMix)<0.002)anim.focusMix=targetMix;
    const targetLockDim=lockedIdx!==null?1:0;
    anim.lockDim+=(targetLockDim-anim.lockDim)*0.14;
    if(Math.abs(targetLockDim-anim.lockDim)<0.002)anim.lockDim=targetLockDim;
    anim.zoomMult+=(anim.targetZoomMult-anim.zoomMult)*0.16;
    if(Math.abs(anim.targetZoomMult-anim.zoomMult)<0.002)anim.zoomMult=anim.targetZoomMult;
    const zBlend=clamp((anim.zoomMult-1.0)/1.15,0,1);
    const fAnchor=(fIdx!==null&&ribbonModel.nodeAnchors[fIdx-1])?ribbonModel.nodeAnchors[fIdx-1].pos:null;
    const ttx=fAnchor?fAnchor[0]*zBlend:0;
    const tty=fAnchor?fAnchor[1]*zBlend:0;
    const ttz=fAnchor?fAnchor[2]*zBlend:0;
    anim.focusTarget[0]+=(ttx-anim.focusTarget[0])*0.18;
    anim.focusTarget[1]+=(tty-anim.focusTarget[1])*0.18;
    anim.focusTarget[2]+=(ttz-anim.focusTarget[2])*0.18;
    for(let idx=1;idx<=model.n;idx++){
      const tgt=targetWeightFor(idx);
      anim.focusWeights[idx]+=(tgt-anim.focusWeights[idx])*0.16;
    }
    if(!anim.dragging){
      const curIdleVelY=getIdleVelY();
      if(anim.targetRotY!==null){
        const diff=Math.atan2(Math.sin(anim.targetRotY-anim.rotY),Math.cos(anim.targetRotY-anim.rotY));
        anim.rotY+=diff*0.16;
        anim.tiltX+=(anim.targetTiltX-anim.tiltX)*0.14;
        if(Math.abs(diff)<0.002&&fIdx===null&&activeChapterId===0){
          anim.targetRotY=null;
        }
      }else if(fIdx===null&&activeChapterId===0){
        anim.rotY+=anim.velY*dtScale;
        anim.velY=anim.velY*0.94+curIdleVelY*0.06;
        anim.tiltX+=(0.04-anim.tiltX)*0.05;
      }
    }
    const elapsed=Math.max(0,now-anim.startMs);
    if(animateArrival&&!chromRevealedOnce){
      const sweep=clamp(elapsed/Math.max(1,HELIX_SKETCH_MS),0,1);
      paintChromatogram({revealRatio:sweep<1?1-Math.pow(1-sweep,3):1});
      if(sweep>=1)chromRevealedOnce=true;
    }
    paintHelix();
    if(canRunAnimationLoop()&&typeof requestAnimationFrame==='function'){
      rafId=requestAnimationFrame(tick);
    }
  }

  if(typeof document!=='undefined'&&typeof document.addEventListener==='function'){
    document.addEventListener('visibilitychange',syncAnimationLoop,{signal});
  }
  if(typeof window!=='undefined'&&typeof window.addEventListener==='function'){
    window.addEventListener('blur',syncAnimationLoop,{signal});
    window.addEventListener('focus',()=>{
      noteUserInteraction();
      if(!disposed){paintChromatogram();paintHelix();}
      syncAnimationLoop();
    },{signal});
  }
  if(typeof MutationObserver==='function'&&typeof document!=='undefined'&&document.body){
    dialogMo=new MutationObserver(syncAnimationLoop);
    dialogMo.observe(document.body,{subtree:true,attributes:true,attributeFilter:['open'],childList:true});
  }
  if(reducedMotionQuery&&typeof reducedMotionQuery.addEventListener==='function'){
    reducedMotionQuery.addEventListener('change',()=>{
      reducedMotion=Boolean(reducedMotionQuery.matches);
      if(reducedMotion){
        snapSpotlightWeights();
        paintChromatogram();
        paintHelix({forceBackdrop:true});
      }
      syncAnimationLoop();
    },{signal});
  }

  paintChromatogram({revealRatio:animateArrival?0.12:1});
  paintHelix({forceBackdrop:true});
  syncAnimationLoop();

  function updateSnapshot(next,{paint=true}={}){
    if(disposed)return;
    if(overviewPending){
      if(pendingOverview)pendingOverview={...pendingOverview,...next};
      return;
    }
    const nextAssetId=next?.asset?.id;
    const isNewAsset=Boolean(nextAssetId&&nextAssetId!==currentAssetId);
    if(next?.asset)asset=next.asset;
    if(next?.snap)snap=next.snap;
    if(next?.whole)whole=next.whole;
    if(next?.cachedJudgments)cachedJudgments=next.cachedJudgments;
    model=buildSpecimenModel(asset,snap,whole,cachedJudgments);
    scene=buildTopologyScene(model);
    ribbonModel=buildRibbonModel(model);
    if(isNewAsset){
      currentAssetId=nextAssetId;
      anim.rotY=isWebGLActive()?ribbonModel.initialYaw:(scene.initialRotY??0.68);
      anim.targetRotY=null;
      anim.tiltX=0.04;
      anim.targetTiltX=0.04;
      anim.zoomMult=1.0;
      anim.targetZoomMult=1.0;
      anim.focusTarget=[0,0,0];
    }
    ensureFocusWeightsSize();
    if(reducedMotion)snapSpotlightWeights();
    const effectiveIdx=activeLocusIdx();
    if(effectiveIdx)rotateToLocus(effectiveIdx);
    applySelectionDOM({paint});
  }

  return {
    get overviewPending(){return overviewPending;},
    finishOverview(next){
      if(disposed||!overviewPending)return;
      pendingOverview=next;
      if(!animateArrival)paintHelix();
    },
    hydrationQueue(){
      const seen=new Set();
      const queue=[];
      const push=r=>{if(r&&!r.decoded&&!seen.has(r.id)){seen.add(r.id);queue.push(r.id);}};
      for(const r of model.rows)if(r.idx<=10)push(r);
      for(const r of [...model.rows].filter(r=>r.isHub||r.deg>0).sort((a,b)=>b.deg-a.deg||a.idx-b.idx))push(r);
      for(const r of model.rows)push(r);
      return queue;
    },
    updateSnapshot,
    setFullscreen,
    setZoom(mult,locusIdx=null){
      if(disposed)return;
      noteUserInteraction();
      const z=clamp(Number(mult)||1.0,1.0,2.15);
      if(locusIdx!=null)focusLocus(locusIdx,{lock:true,forceSelect:true});
      else if(z>1.18&&activeLocusIdx()===null)focusLocus(model.rows.find(r=>r.isHub)?.idx||1,{lock:true,forceSelect:true});
      anim.targetZoomMult=z;
      if(reducedMotion){
        anim.zoomMult=z;
        const fIdx=activeLocusIdx();
        const zBlend=clamp((z-1.0)/1.15,0,1);
        const fAnchor=(fIdx!==null&&ribbonModel.nodeAnchors[fIdx-1])?ribbonModel.nodeAnchors[fIdx-1].pos:null;
        anim.focusTarget=fAnchor?[fAnchor[0]*zBlend,fAnchor[1]*zBlend,fAnchor[2]*zBlend]:[0,0,0];
      }
      syncAnimationLoop();
      paintHelix();
    },
    getZoom(){return {zoomMult:anim.zoomMult,targetZoomMult:anim.targetZoomMult,focusedIdx:activeLocusIdx()};},
    updateTheme(){
      if(disposed)return;
      paintChromatogram();
      paintHelix({forceBackdrop:true});
    },
    dispose(){
      if(disposed)return;
      if(isFullscreen&&typeof document!=='undefined'&&document.documentElement?.dataset){
        delete document.documentElement.dataset.specimenFs;
      }
      isFullscreen=false;
      disposed=true;
      if(rafId&&typeof cancelAnimationFrame==='function')cancelAnimationFrame(rafId);
      rafId=0;
      ro?.disconnect();ro=null;
      mo?.disconnect();mo=null;
      dialogMo?.disconnect();dialogMo=null;
      unsubSettings?.();
      ac.abort();
      sharedGlMounts=Math.max(0,sharedGlMounts-1);
      if(sharedGlMounts===0&&typeof setTimeout==='function'){
        sharedGlIdleTimer=setTimeout(()=>{
          sharedGlIdleTimer=0;
          if(sharedGlMounts===0)releaseSpecimenResources();
        },PREWARM_IDLE_RELEASE_MS);
        sharedGlIdleTimer.unref?.();
      }
    }
  };
}
