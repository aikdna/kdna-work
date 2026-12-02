// Whole-Asset Structural Atlas Stage (资产 -> 视图).
// Strictly factual structural projections derived dynamically from the opened .kdna asset:
// zero invented quality scores, zero bio-jargon, and zero individual issue questions/summaries.
import {getLanguage,t} from './i18n.mjs';
import {label as termLabel} from './labels-i18n.mjs';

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
  }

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
      form,answer,method,decoded,
      compCount,boundCount,misuseCount,exceptionProvided,reasonCount,hasGuard,
      deg:degree,dominantRel,parentIdx:parentOfIdx[idx],
      coupling,reasoningDepth,weight,
      isHub:false,ch:1
    };
  });

  const maxDeg=rows.reduce((m,r)=>Math.max(m,r.deg),0);
  const hubMin=maxDeg>=3?(maxDeg>=6?maxDeg-1:maxDeg):Infinity;
  for(const row of rows)row.isHub=row.deg>=hubMin;
  const maxCoupling=Math.max(1,...rows.map(r=>r.coupling));
  const maxReasoning=Math.max(1,...rows.map(r=>r.reasoningDepth));
  const maxWeight=Math.max(1,...rows.map(r=>r.weight));

  const chapters=[];
  if(nonNullParents>0){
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
  const coreState=asset?.states?.core||asset?.readStates?.rows?.find?.(r=>r.label==='core')?.value?.text||'valid';
  const shortSha=String(asset?.file?.sha256||'').slice(0,8).toUpperCase()||'--------';

  return {
    n,rows,relations,parentLinks,chapters,archetype,hasSharedKernel,
    maxCoupling,maxReasoning,maxWeight,maxDeg,nonNullParents,
    sharedCount:sharedDecls.length,foundationCount:foundations.length,defCount:definitions.length,kernelTotal,
    decodedCount,supportedCount,guardedCount,
    totalComponents,totalReasons,totalLimits,totalMisuses,totalGuards,
    connectedCount,isolatedCount,exampleCount,
    formTally,answerTally,methodTally,relTally,
    assetIdLabel,coreState,shortSha
  };
}

function buildTraitCallouts(model){
  const {n,decodedCount,formTally,answerTally,methodTally,relTally,relations,nonNullParents,connectedCount}=model;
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
  if(relations.length===0){
    if(nonNullParents>0){
      const pct=n?Math.round((nonNullParents/n)*100):0;
      relMain=t('层级派生 {pct}%',{pct});
      relSub=t('共 {count} 条父子关系',{count:nonNullParents});
    }else{
      relMain=t('独立结构');
      relSub=t('0 条跨判断关系');
    }
  }else{
    const pcts=roundPercentages(relTally.ranked,relations.length);
    relMain=pcts.slice(0,2).map(x=>`${localizeRelShort(x.key)} ${x.pct}%`).join(' · ');
    const tail=pcts.slice(2).map(x=>`${localizeRelShort(x.key)} ${x.pct}%`).join(' · ');
    relSub=tail
      ?`${tail}${t('（共 {count} 条关系）',{count:relations.length})}`
      :t('共 {count} 条关系 · {connected}/{total} 连通',{count:relations.length,connected:connectedCount,total:n});
  }

  return [
    {num:'01',kicker:t('01 表达形式'),main:formMain,sub:formSub},
    {num:'02',kicker:t('02 回答类型'),main:ansMain,sub:ansSub},
    {num:'03',kicker:t('03 判断依据'),main:mtdMain,sub:mtdSub},
    {num:'04',kicker:t('04 议题关联'),main:relMain,sub:relSub}
  ];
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
  const callouts=buildTraitCallouts(model);
  const activeCh=activeChapterId>0?model.chapters.find(c=>c.id===activeChapterId):null;

  const calloutsHtml=`<div class="specimen-trait-list">${callouts.map(c=>
    `<div class="specimen-trait-row">`
    +`<span class="specimen-mono specimen-trait-kicker">${E(c.kicker)}</span>`
    +`<strong class="specimen-trait-main">${pending?'—':E(c.main)}</strong>`
    +`<span class="specimen-trait-sub">${pending?'—':E(c.sub)}</span>`
    +`</div>`
  ).join('')}</div>`;

  const cols=[
    {num:'01',label:t('形态'),tip:spectrumColumnTooltip(1,model),clsFor:r=>{
      if(!r.decoded)return 'is-pending';
      return r.form==='rule'?'is-tone-2':'is-tone-1';
    }},
    {num:'02',label:t('回答'),tip:spectrumColumnTooltip(2,model),clsFor:r=>{
      if(!r.decoded)return 'is-pending';
      const rank=model.answerTally.rankMap.get(r.answer);
      return bandToneClass(rank??4);
    }},
    {num:'03',label:t('依据'),tip:spectrumColumnTooltip(3,model),clsFor:r=>{
      if(!r.decoded)return 'is-pending';
      const rank=model.methodTally.rankMap.get(r.method);
      const swapped=rank===0?1:rank===1?0:(rank??4);
      return bandToneClass(swapped);
    }},
    {num:'04',label:t('关系'),tip:spectrumColumnTooltip(4,model),clsFor:r=>{
      if(r.deg===0&&r.parentIdx===0)return 'is-isolated';
      if(r.isHub)return 'is-tone-2';
      if(r.dominantRel==='qualify'||r.dominantRel==='support')return 'is-tone-0';
      if(r.deg>0||r.parentIdx>0)return 'is-tone-1';
      return 'is-isolated';
    }}
  ];

  const bandsHtml=`<div class="specimen-bands-rack">${cols.map(col=>{
    const description=pending?t('正在整理结构…'):col.tip;
    const cells=model.rows.map(r=>{
      const dim=activeCh&&(r.idx<activeCh.start||r.idx>activeCh.end)?' is-dim':'';
      const foc=focusedIdx===r.idx?' is-focused':'';
      return `<i class="specimen-band-cell ${pending?'is-pending':col.clsFor(r)}${dim}${foc}"></i>`;
    }).join('');
    return `<div class="specimen-band-wrap" title="${E(description)}">`
      +`<span class="specimen-mono specimen-band-num">${col.num}</span>`
      +`<div class="specimen-band-col" role="img" aria-label="${E(description)}">${cells}</div>`
      +`<span class="specimen-mono specimen-band-lbl">${E(col.label)}</span>`
      +`</div>`;
  }).join('')}</div>`;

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

function plateStackInnerHTML(model){
  const sig=synthesizeAssetSignature(model);
  return `<div class="specimen-mono specimen-signature-kicker">`
    +`<span>${E(t('作品结构摘要'))}</span>`
    +`<span>SHA ${E(model.shortSha)}</span>`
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
  if(activeChapterId===0)return `${t('整份作品结构')} // ${t('全局总览')}`;
  return `${t('整份作品结构')} // ${t('段落 {num} / {total}',{num:pad2(activeChapterId),total:pad2(model.chapters.length)})}`;
}

function headerTitleText(model,activeChapterId){
  if(activeChapterId===0)return globalTopologyTitle(model);
  return model.chapters.find(c=>c.id===activeChapterId)?.title||globalTopologyTitle(model);
}

function telemetryMetrics(model){
  const n=model.n||1;
  const scaleRich=model.n
    ?clamp(Math.round(((Math.min(model.n,model.exampleCount)+Math.min(13,model.kernelTotal))/(model.n+13))*100),14,100)
    :0;
  const supportPct=model.n?Math.round((model.supportedCount/n)*100):0;
  const guardPct=model.n?Math.round((model.guardedCount/n)*100):0;
  return {
    decodedBadge:t('{decoded}/{total} 已读取',{decoded:model.decodedCount,total:model.n}),
    scaleSummary:t('{n} 判断 · {kernelTotal} 共同内核 · {examples} 示例',{
      n:model.n,kernelTotal:model.kernelTotal,examples:model.exampleCount
    }),
    reasoningSummary:t('{reasons} 条理由 · {components} 项组件',{
      reasons:model.totalReasons,components:model.totalComponents
    }),
    guardSummary:t('{relations} 关联 · {limits} 限制 · {misuses} 误用提醒',{
      relations:model.relations.length,limits:model.totalLimits,misuses:model.totalMisuses
    }),
    scalePct:scaleRich,
    supportPct,
    guardPct
  };
}

export function renderSpecimenPage(asset,whole,{snap=null,cachedJudgments=null,activeChapterId=0,focusedIdx=null,deferOverview=false}={}){
  const model=buildSpecimenModel(asset,snap,whole,cachedJudgments);
  const overviewPending=deferOverview&&overviewNeedsDetails(model,whole);
  const {n,rows,chapters}=model;
  const corePill=model.coreState==='valid'
    ?t('文件完整可读')
    :t('文件校验：{state}',{state:String(model.coreState).toUpperCase()});
  const modeHint=modeHintText(model);
  const tel=telemetryMetrics(model);

  const chapterButtonsHtml=
    `<button type="button" class="specimen-chap-btn${activeChapterId===0?' is-active':''}" data-specimen-chapter-jump="0" title="${E(t('全局视图（全部 {total} 项判断）',{total:n}))}" aria-label="${E(t('全局视图（全部 {total} 项判断）',{total:n}))}">${E(t('全局'))}</button>`
    +chapters.map(ch=>`<button type="button" class="specimen-chap-btn${activeChapterId===ch.id?' is-active':''}" data-specimen-chapter-jump="${ch.id}" title="${E(`${pad2(ch.id)} ${ch.title}`)}" aria-label="${E(`${pad2(ch.id)} ${ch.title}`)}">${pad2(ch.id)}</button>`).join('');

  const counterText=activeChapterId===0
    ?`${t('全局')} / ${pad2(chapters.length)}`
    :`${pad2(activeChapterId)} / ${pad2(chapters.length)}`;

  const bodyHtml=n===0
    ?`<div class="specimen-topbar specimen-mono"><strong>${E(t('作品'))} // ${E(model.assetIdLabel)}</strong><span>0</span></div>`
    :`<div class="specimen-topbar">
        <div class="specimen-mono specimen-topbar-id">
          <strong>${E(t('作品'))} // ${E(model.assetIdLabel)}</strong>
          <span>N=${n} · E=${model.relations.length}</span>
          <span class="specimen-verify-pill">${E(corePill)}</span>
        </div>
        <span class="specimen-mono specimen-topbar-sha">SHA ${E(model.shortSha)}</span>
      </div>
      <div class="specimen-grid-body">
        <div class="specimen-left">
          <div class="specimen-module">
            <div class="specimen-mono specimen-section-head">
              <strong>${E(t('结构概览'))}</strong>
              <span data-specimen-overview-status>${E(t(overviewPending?'正在整理结构…':'内容分布'))}</span>
            </div>
            <div class="specimen-spectrum-wrap" data-specimen-spectrum aria-busy="${overviewPending}">
              ${spectrumInnerHTML(model,{activeChapterId,focusedIdx,pending:overviewPending})}
            </div>
          </div>

          <div class="specimen-module">
            <div class="specimen-mono specimen-section-head">
              <strong>${E(t('依据与边界分布'))}</strong>
              <span class="specimen-wave-legend"><i class="specimen-dot-blue"></i>${E(t('蓝=依据'))} · <i class="specimen-dot-ink"></i>${E(t('灰=边界'))}</span>
            </div>
            <div class="specimen-chrom-box">
              <canvas class="specimen-chrom-canvas" id="specimenChromCanvas"></canvas>
            </div>
            <div class="specimen-chapter-strip" role="group" aria-label="${E(t('整份作品结构'))}">
              ${chapterButtonsHtml}
            </div>
          </div>

          <div class="specimen-module specimen-telemetry">
            <div class="specimen-mono specimen-section-head">
              <strong>${E(t('规模与边界概览'))}</strong>
              <span data-specimen-decoded-badge>${E(tel.decodedBadge)}</span>
            </div>
            <div class="specimen-tel-row">
              <div class="specimen-tel-meta">
                <span class="specimen-tel-label">${E(t('核心与规模'))}</span>
                <strong class="specimen-mono specimen-tel-val" data-specimen-scale-summary>${E(tel.scaleSummary)}</strong>
              </div>
              <div class="specimen-bar-track"><div class="specimen-bar-fill" data-specimen-scale-bar style="width:${tel.scalePct}%"></div></div>
            </div>
            <div class="specimen-tel-row">
              <div class="specimen-tel-meta">
                <span class="specimen-tel-label">${E(t('依据与理由'))}</span>
                <strong class="specimen-mono specimen-tel-val is-accent" data-specimen-reasoning-summary>${E(tel.reasoningSummary)}</strong>
              </div>
              <div class="specimen-bar-track"><div class="specimen-bar-fill is-accent" data-specimen-reasoning-bar style="width:${tel.supportPct}%"></div></div>
            </div>
            <div class="specimen-tel-row">
              <div class="specimen-tel-meta">
                <span class="specimen-tel-label">${E(t('关联与边界'))}</span>
                <strong class="specimen-mono specimen-tel-val is-orange" data-specimen-guard-summary>${E(tel.guardSummary)}</strong>
              </div>
              <div class="specimen-bar-track"><div class="specimen-bar-fill is-orange" data-specimen-guard-bar style="width:${tel.guardPct}%"></div></div>
            </div>
          </div>
        </div>

        <div class="specimen-right">
          <div class="specimen-right-top">
            <div style="min-width:0;">
              <div class="specimen-mono specimen-part-kicker" data-specimen-part-kicker>${E(headerKickerText(model,activeChapterId))}</div>
              <h2 class="specimen-part-title" data-specimen-part-title>${E(headerTitleText(model,activeChapterId))}</h2>
            </div>
            <div class="specimen-right-controls">
              <button type="button" class="specimen-all-btn${activeChapterId===0?' is-active':''}" data-specimen-chapter-jump="0" aria-label="${E(t('切换全局结构总览'))}">${E(t('全局'))}</button>
              <div class="specimen-stepper" role="group" aria-label="${E(modeHint)}">
                <button type="button" data-specimen-chapter="-1" aria-label="${E(t('上一结构段'))}">◀</button>
                <span class="specimen-mono specimen-stepper-label" data-specimen-chapter-counter>${E(counterText)}</span>
                <button type="button" data-specimen-chapter="1" aria-label="${E(t('下一结构段'))}">▶</button>
              </div>
            </div>
          </div>
          <div class="specimen-canvas-row">
            <div class="specimen-canvas-col">
              <div class="specimen-canvas-box" id="specimenStageBox">
                <canvas class="specimen-helix-canvas" id="specimenHelixCanvas"></canvas>
              </div>
              <div class="specimen-mono specimen-hover-readout" id="specimenHoverReadout">${E(modeHint)} · ${E(t('拖拽旋转 · 点击左侧密度波形或滑动右侧条纹旋转定位'))}</div>
            </div>
            <div class="specimen-barcode" role="listbox" aria-label="${E(t('条目位置索引'))}">
              ${rows.map(row=>{
                const wPct=Math.round(28+(row.weight/model.maxWeight)*72);
                const cls='specimen-vbar'+(row.idx===focusedIdx?' is-active':'')+(row.isHub?' is-hub':'');
                const stats=locusTelemetryText(row,n);
                return `<button type="button" class="${cls}" style="width:${wPct}%" data-specimen-select="${E(row.id)}" data-specimen-idx="${row.idx}" title="${E(stats)}" aria-label="${E(stats)}"></button>`;
              }).join('')}
            </div>
          </div>
          <div class="specimen-plate-stack" id="specimenPlateStack">${plateStackInnerHTML(model)}</div>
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
  const turns=n===1?1.0:Number((0.291+0.386*Math.log(Math.max(2,n))+0.38*bimodalBoost).toFixed(2));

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

export function mountSpecimenView(root,initialData,{onInspectJudgment}={}){
  const stage=root?.querySelector?.('[data-specimen-stage]');
  if(!stage)return {updateSnapshot(){},updateTheme(){},hydrationQueue:()=>[],dispose(){}};

  let disposed=false,rafId=0;
  let {asset,snap,whole,cachedJudgments}=initialData;
  let model=buildSpecimenModel(asset,snap,whole,cachedJudgments);
  let scene=buildTopologyScene(model);
  let arrivalScene=scene;
  let overviewPending=!!initialData.deferOverview&&overviewNeedsDetails(model,whole);
  let pendingOverview=null,revealAt=null;
  let currentAssetId=asset?.id||'';
  let activeChapterId=0;
  let lockedIdx=null;
  let hoverBarIdx=null;

  const helixCanvas=stage.querySelector('#specimenHelixCanvas');
  const chromCanvas=stage.querySelector('#specimenChromCanvas');
  const hoverReadout=stage.querySelector('#specimenHoverReadout');
  const ac=new AbortController();
  const {signal}=ac;

  const reducedMotion=typeof matchMedia==='function'&&matchMedia('(prefers-reduced-motion: reduce)').matches;
  const animateArrival=initialData.animateArrival!==false&&!reducedMotion&&typeof requestAnimationFrame==='function'&&!!helixCanvas?.isConnected;
  const nowMs=()=>typeof performance!=='undefined'?performance.now():Date.now();
  const anim={
    rotY:scene.initialRotY??0.68,
    tiltX:0.04,
    velY:0.0032,
    targetRotY:null,
    targetTiltX:0.04,
    focusMix:0,
    focusWeights:new Float32Array(Math.max(128,model.n+4)).fill(1.0),
    dragging:false,
    lastX:0,
    lastY:0,
    dragMoved:0,
    hoverIdx:null,
    lastHits:[],
    startMs:nowMs()
  };
  const idleHint=()=>`${modeHintText(model)} · ${t('拖拽旋转 · 点击左侧密度波形或滑动右侧条纹旋转定位')}`;
  const activeLocusIdx=()=>anim.hoverIdx||hoverBarIdx||lockedIdx;
  const dprVal=()=>Math.min(typeof window!=='undefined'?window.devicePixelRatio||1:1,2);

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
      hoverReadout.textContent=locusTelemetryText(model.rows[locus-1],model.n);
    }else{
      hoverReadout.textContent=idleHint();
    }
  }

  function paintHelix(){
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
    const rect=helixCanvas.getBoundingClientRect?.()||{width:520,height:448};
    const w=Math.max(120,Math.round(rect.width||520));
    const h=Math.max(120,Math.round(rect.height||448));
    const dpr=dprVal();
    if(helixCanvas.width!==w*dpr||helixCanvas.height!==h*dpr){
      helixCanvas.width=w*dpr;helixCanvas.height=h*dpr;
    }
    const ctx=helixCanvas.getContext?.('2d');
    if(!ctx)return;
    ctx.setTransform(dpr,0,0,dpr,0,0);
    const theme=(typeof document!=='undefined'&&document.documentElement?.dataset?.theme==='dark')?'dark':'light';
    const nowSec=elapsed*.001;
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

  function paintChromatogram(){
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
    ctx.setTransform(dpr,0,0,dpr,0,0);
    ctx.clearRect(0,0,w,h);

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
  }

  function applySelectionDOM({paint=true}={}){
    if(disposed)return;
    const focusIdx=activeLocusIdx();
    if(stage.dataset)stage.dataset.specimenArchetype=model.archetype;

    const specWrap=stage.querySelector('[data-specimen-spectrum]');
    if(specWrap){
      specWrap.setAttribute?.('aria-busy',String(overviewPending));
      specWrap.innerHTML=spectrumInnerHTML(model,{activeChapterId,focusedIdx:focusIdx,pending:overviewPending});
    }
    const overviewStatus=stage.querySelector('[data-specimen-overview-status]');
    if(overviewStatus)overviewStatus.textContent=t(overviewPending?'正在整理结构…':'内容分布');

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
    }

    const tel=telemetryMetrics(model);
    const decodedBadge=stage.querySelector('[data-specimen-decoded-badge]');
    if(decodedBadge)decodedBadge.textContent=tel.decodedBadge;
    const scaleSummary=stage.querySelector('[data-specimen-scale-summary]');
    if(scaleSummary)scaleSummary.textContent=tel.scaleSummary;
    const scaleBar=stage.querySelector('[data-specimen-scale-bar]');
    if(scaleBar?.style)scaleBar.style.width=`${tel.scalePct}%`;
    const rsnSummary=stage.querySelector('[data-specimen-reasoning-summary]');
    if(rsnSummary)rsnSummary.textContent=tel.reasoningSummary;
    const rsnBar=stage.querySelector('[data-specimen-reasoning-bar]');
    if(rsnBar?.style)rsnBar.style.width=`${tel.supportPct}%`;
    const guardSummary=stage.querySelector('[data-specimen-guard-summary]');
    if(guardSummary)guardSummary.textContent=tel.guardSummary;
    const guardBar=stage.querySelector('[data-specimen-guard-bar]');
    if(guardBar?.style)guardBar.style.width=`${tel.guardPct}%`;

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
    const plateStack=stage.querySelector('#specimenPlateStack');
    if(plateStack)plateStack.innerHTML=plateStackInnerHTML(model);

    updateReadoutText();
    paintChromatogram();
    if(paint)paintHelix();
  }

  function focusLocus(idx,{lock=false,forceSelect=false}={}){
    const row=idx?model.rows[idx-1]:null;
    if(lock){
      lockedIdx=(!forceSelect&&lockedIdx===idx&&idx!=null)?null:(row?.idx||null);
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
    if(lock&&activeRow&&!activeRow.decoded)onInspectJudgment?.(activeRow.id);
    applySelectionDOM();
  }

  function setChapter(nextId){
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

  stage.addEventListener('click',event=>{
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
      const idx=Number(selBar.dataset.specimenIdx);
      if(idx)focusLocus(idx,{lock:true});
    }
  },{signal});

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
    barcodeEl.addEventListener('pointerover',event=>{
      const idx=barIdxFromPointer(event);
      if(idx&&idx!==hoverBarIdx)focusLocus(idx,{lock:false});
    },{signal});
    barcodeEl.addEventListener('pointermove',event=>{
      const idx=barIdxFromPointer(event);
      if(idx&&idx!==hoverBarIdx)focusLocus(idx,{lock:false});
    },{signal});
    barcodeEl.addEventListener('pointerleave',()=>{
      if(hoverBarIdx!=null){
        hoverBarIdx=null;
        const effectiveIdx=activeLocusIdx();
        if(effectiveIdx)rotateToLocus(effectiveIdx);
        else if(activeChapterId===0){anim.targetRotY=null;anim.targetTiltX=0.04;}
        applySelectionDOM();
      }
    },{signal});
    barcodeEl.addEventListener('click',event=>{
      if(event.target?.closest?.('[data-specimen-select]'))return;
      const idx=barIdxFromPointer(event);
      if(idx)focusLocus(idx,{lock:true});
    },{signal});
  }else{
    stage.addEventListener('pointerover',event=>{
      const selBar=event.target?.closest?.('.specimen-vbar[data-specimen-idx]');
      if(!selBar)return;
      const idx=Number(selBar.dataset.specimenIdx);
      if(idx&&idx!==hoverBarIdx)focusLocus(idx,{lock:false});
    },{signal});
  }

  if(helixCanvas){
    helixCanvas.addEventListener('pointerdown',event=>{
      anim.dragging=true;anim.targetRotY=null;anim.lastX=event.clientX;anim.lastY=event.clientY;anim.dragMoved=0;
      helixCanvas.setPointerCapture?.(event.pointerId);
    },{signal});
    helixCanvas.addEventListener('pointermove',event=>{
      const rect=helixCanvas.getBoundingClientRect?.()||{left:0,top:0};
      const mx=event.clientX-(rect.left||0),my=event.clientY-(rect.top||0);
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
        let best=null,bestD=999;
        for(const h of anim.lastHits){
          const d=Math.hypot(mx-h.sx,my-h.sy);
          if(d<=h.r&&d<bestD){bestD=d;best=h.idx;}
        }
        if(best!==anim.hoverIdx){
          anim.hoverIdx=best;
          helixCanvas.style.cursor=best?'pointer':'grab';
          updateReadoutText();
          paintChromatogram();
          paintHelix();
        }
      }
    },{signal});
    const endDrag=()=>{
      const wasClick=anim.dragging&&anim.dragMoved<5;
      anim.dragging=false;
      helixCanvas.style.cursor=anim.hoverIdx?'pointer':'grab';
      if(wasClick){
        if(anim.hoverIdx){
          focusLocus(anim.hoverIdx,{lock:true});
        }else if(lockedIdx!==null){
          lockedIdx=null;
          if(activeChapterId===0){anim.targetRotY=null;anim.targetTiltX=0.04;}
          applySelectionDOM();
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
        updateReadoutText();
        paintChromatogram();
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
    let lastChromPointerMs=0;
    const nowMs=()=>typeof performance!=='undefined'?performance.now():Date.now();
    chromCanvas.addEventListener('pointerdown',event=>{
      if(!model.n)return;
      chromScrubbing=true;
      lastChromPointerMs=nowMs();
      chromCanvas.setPointerCapture?.(event.pointerId);
      focusLocus(locusFromChromX(event.clientX),{lock:true,forceSelect:true});
    },{signal});
    chromCanvas.addEventListener('pointermove',event=>{
      if(!chromScrubbing||!model.n)return;
      const idx=locusFromChromX(event.clientX);
      if(lockedIdx!==idx)focusLocus(idx,{lock:true,forceSelect:true});
    },{signal});
    const endChromScrub=event=>{
      if(!chromScrubbing)return;
      chromScrubbing=false;
      chromCanvas.releasePointerCapture?.(event?.pointerId);
    };
    chromCanvas.addEventListener('pointerup',endChromScrub,{signal});
    chromCanvas.addEventListener('pointercancel',()=>{chromScrubbing=false;},{signal});
    chromCanvas.addEventListener('click',event=>{
      if(!model.n)return;
      if(nowMs()-lastChromPointerMs<350)return;
      focusLocus(locusFromChromX(event.clientX),{lock:true,forceSelect:true});
    },{signal});
  }

  let ro=null,mo=null;
  if(typeof ResizeObserver==='function'){
    ro=new ResizeObserver(()=>{if(!disposed){paintHelix();paintChromatogram();}});
    ro.observe(stage);
  }
  if(typeof MutationObserver==='function'&&typeof document!=='undefined'&&document.documentElement){
    mo=new MutationObserver(()=>{if(!disposed){paintChromatogram();paintHelix();}});
    mo.observe(document.documentElement,{attributes:true,attributeFilter:['data-theme']});
  }

  function tick(){
    if(disposed)return;
    ensureFocusWeightsSize();
    const fIdx=activeLocusIdx();
    const targetMix=fIdx!==null?1:0;
    anim.focusMix+=(targetMix-anim.focusMix)*0.16;
    if(Math.abs(targetMix-anim.focusMix)<0.002)anim.focusMix=targetMix;
    for(let idx=1;idx<=model.n;idx++){
      const tgt=targetWeightFor(idx);
      anim.focusWeights[idx]+=(tgt-anim.focusWeights[idx])*0.16;
    }
    if(!anim.dragging){
      if(anim.targetRotY!==null){
        const diff=Math.atan2(Math.sin(anim.targetRotY-anim.rotY),Math.cos(anim.targetRotY-anim.rotY));
        anim.rotY+=diff*0.16;
        anim.tiltX+=(anim.targetTiltX-anim.tiltX)*0.14;
        if(Math.abs(diff)<0.002&&fIdx===null&&activeChapterId===0){
          anim.targetRotY=null;
        }
      }else if(fIdx===null&&activeChapterId===0){
        anim.rotY+=anim.velY;
        anim.velY=anim.velY*0.94+0.0032*0.06;
        anim.tiltX+=(0.04-anim.tiltX)*0.05;
      }
    }
    paintHelix();
    if(typeof requestAnimationFrame==='function'&&helixCanvas?.isConnected){
      rafId=requestAnimationFrame(tick);
    }
  }

  paintChromatogram();
  paintHelix();
  if(!reducedMotion&&typeof requestAnimationFrame==='function'&&helixCanvas?.isConnected){
    rafId=requestAnimationFrame(tick);
  }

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
    if(isNewAsset){
      currentAssetId=nextAssetId;
      anim.rotY=scene.initialRotY??0.68;
      anim.targetRotY=null;
      anim.tiltX=0.04;
      anim.targetTiltX=0.04;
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
    updateTheme(){
      if(disposed)return;
      paintChromatogram();
      paintHelix();
    },
    dispose(){
      if(disposed)return;
      disposed=true;
      if(rafId&&typeof cancelAnimationFrame==='function')cancelAnimationFrame(rafId);
      rafId=0;
      ro?.disconnect();ro=null;
      mo?.disconnect();mo=null;
      ac.abort();
    }
  };
}
