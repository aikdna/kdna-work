import {E,para,tree,currentTree,scopeStatementView,declarationView,expansionBody,expansionReadView,relationCardView,sentence,formatCreatorLabel} from './reading-language.js';
import {label,stateLabel} from './labels-i18n.mjs';
import {t,uiCount,getLanguage} from './i18n.mjs';
const section=(id,title,content,cls='')=>`<section class="reading-section ${cls}" id="reading-${id}"><h3>${E(title)}</h3>${content}</section>`;
const empty=text=>`<div class="reading-empty"><p>${E(text)}</p></div>`;
const listJoin=items=>items.join(getLanguage()==='en'?', ':'、');
const semiJoin=items=>items.join(getLanguage()==='en'?'; ':'；');
const isInternalIdTitle=v=>typeof v==='string'&&(/^(shared_declaration|material|revision|source|source_use|resource|judgment|misuse|boundary|exception|actor|relationship|dependency):/.test(v)||/^[a-z_]+:[a-z0-9_.:-]+$/i.test(v));
function formatTimestampHtml(value){
  if(typeof value!=='string'||!value)return '';
  const m=value.match(/^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})(?::(\d{2}))?(?:\.\d+)?Z$/);
  if(!m)return E(value);
  const secs=m[3]&&m[3]!=='00'?`:${m[3]}`:'';
  return `<time datetime="${E(value)}">${E(`${m[1]} ${m[2]}${secs} UTC`)}</time>`;
}
function formatBytes(bytes){
  if(!Number.isFinite(bytes)||bytes<0)return bytes==null?'':String(bytes);
  const exact=bytes.toLocaleString('en-US')+(getLanguage()==='en'?' bytes':' 字节');
  if(bytes<1024)return exact;
  if(bytes<1048576)return `${(bytes/1024).toFixed(1)} KB (${exact})`;
  return `${(bytes/1048576).toFixed(2)} MB (${exact})`;
}
// Heading levels state the layer: an asset-level label stays h4, a judgment title is h5, and every label
// under a judgment title is h6. Each rendered block also carries its attribution layer.
const issueGroup=(j,content)=>`<article class="reading-judgment-group" data-attribution-layer="judgment" data-exact-judgment="${E(j.id)}"><h5><a href="#${new URLSearchParams({page:'overview',question:j.id})}" data-question-link="${E(j.id)}">${E(j.question)}</a></h5>${content}</article>`;
const materialView=m=>`<article class="reading-definition" data-public-material="${E(m.id)}">${para(m.statement)}${m.resourceRef?para(t('已声明资源引用 ')+m.resourceRef+t('；当前 Read 未披露资源正文，未自动加载。')):''}<details class="reading-disclosure"><summary>${t('材料声明与引用')}</summary>${tree(m.content)}</details></article>`;
function materials(js,kinds){return js.map(j=>{const rows=(j.materials||[]).filter(m=>kinds.includes(m.kind));return rows.length?issueGroup(j,rows.map(materialView).join('')):'';}).join('');}
// Attribution de-duplication. The projection already filtered each judgment's own sources, source uses and
// relationships: a node exactly one judgment claims renders inside that judgment's group, a node several
// judgments claim renders once for the page in an explicitly attributed shared block, and a node no judgment
// claims is asset-level and renders once for the page in its asset-level block.
function claimMap(js,rows){const claims=new Map();for(const j of js)for(const row of rows(j)||[]){const claim=claims.get(row.id)||{row,owners:[]};if(!claim.owners.includes(j))claim.owners.push(j);claims.set(row.id,claim);}return claims;}
const claimedRows=(claims,test)=>[...claims.values()].filter(test);
const sharedAttribution=owners=>owners.length>1?`<p class="reading-attribution">${t('归属议题')}${t('：')}${semiJoin(owners.map(o=>E(o.question)))}</p>`:'';
function attributedGroups(js,claims,render){return js.map(j=>{const body=claimedRows(claims,claim=>claim.owners.length===1&&claim.owners[0]===j).map(claim=>render(claim.row,claim.owners)).join('');return body?issueGroup(j,body):'';}).join('');}
function sharedBlock(title,claims,render){const shared=claimedRows(claims,claim=>claim.owners.length>1);return shared.length?`<div class="reading-layer" data-attribution-layer="shared"><h4>${E(title)}</h4>${shared.map(claim=>render(claim.row,claim.owners)).join('')}</div>`:'';}
const assetLevel=(title,body)=>body?`<div class="reading-layer" data-attribution-layer="asset"><h4>${E(title)}</h4>${body}</div>`:'';
export function sourceView(s,level=6){const heading=`h${level}`,cleanId=typeof s.id==='string'?s.id.replace(/^source:/,''):s.id;return `<article class="reading-source" data-public-source="${E(s.id)}"><${heading}>${s.publicReadTarget?t('可展开依赖'):t('来源')} ${E(cleanId)}</${heading}>${tree(s.identity)}${s.version?para(t('版本：')+s.version):''}${s.digest?para(t('声明摘要：')+s.digest):''}${s.body?expansionBody(s.body):s.expansionId?`<button class="reading-link" type="button" data-expand="${E(s.expansionId)}">${s.publicReadTarget?t('展开依赖材料'):t('展开来源材料')}</button><div data-expansion-content="${E(s.expansionId)}"></div>`:empty(s.publicRead?t('来源身份已声明；当前 Read 未披露来源正文。'):t('来源内容不可用'))}</article>`;}
const sourceUseEntry=(row,owners)=>`<div class="reading-source-use" data-source-use="${E(row.id)}">${tree(row)}</div>${sharedAttribution(owners)}`;

function exampleKindOf(row){
  const raw=row?.kind||row?.body?.assetEntry?.kind||row?.data?.kind;
  if(raw==='observed'||raw==='观察结果'||raw==='实际观察')return 'observed';
  if(raw==='illustrative'||raw==='构造示例')return 'illustrative';
  return typeof raw==='string'&&raw?raw:'';
}
function cleanStateKey(kind,id){
  const raw=String(id||'');
  if(raw.startsWith(kind+':'))return `asset:${raw}`;
  if(kind==='shared_declaration'&&raw.startsWith('shared:'))return `asset:${raw}`;
  return `asset:${kind}:${raw}`;
}
// Current Read documents are projected from the admitted asset and its exact selection/expansion
// envelopes. These sections never use a fixture, sidecar, or inferred material ownership.
function currentExpansion(row,kind){
  const title=row.title&&!isInternalIdTitle(row.title)?row.title:row.id;
  const exKind=kind==='example'?exampleKindOf(row):'';
  const badge=exKind==='observed'||exKind==='illustrative'?`<span class="reading-example-badge" data-example-badge="${E(exKind)}">${E(t(exKind==='observed'?'真实观察':'说明性情境'))}</span>`:'';
  return `<article class="reading-current-entry" data-current-target="${E(row.target?.kind||kind)}:${E(row.id)}"${exKind?` data-example-kind="${E(exKind)}"`:''}>${badge}<h4>${E(title)}</h4>${row.content&&!row.body?currentTree(row.content):''}${row.body?expansionReadView(row.body,kind==='example'?t('读取完整示例'):t('展开关联内容'),{titleShown:title}):row.expansionId?`<button class="reading-link" type="button" data-expand="${E(row.expansionId)}">${kind==='example'?t('读取完整示例'):t('展开关联内容')}</button><div data-expansion-content="${E(row.expansionId)}"></div>`:row.content?'':empty(t('本次读取未提供正文。'))}</article>`;
}
// The compact example list and detail reuse the same admitted rows and renderer.
// Opening this view does not read or manufacture an expansion body.
export function mobileExamples(asset,whole,selectedId=null){
  if(!asset.currentRead)return `<h2 id="mobilePageTitle" tabindex="-1">${t('经验')}</h2>`+renderPage('experience',asset,whole).replace('role="tabpanel"','role="region"').replace('aria-labelledby="page-experience"','aria-labelledby="mobilePageTitle"');
  const rows=whole?.examples||[];
  if(selectedId){
    const row=rows.find(item=>item.id===selectedId);
    const body=row?currentExpansion(row,'example'):empty(t('本次读取未提供此项正文。'));
    return `<section class="reading-page experience-view mobile-example-detail" aria-labelledby="mobilePageTitle"><h2 id="mobilePageTitle" tabindex="-1">${E(row?.title||row?.id||t('示例'))}</h2>${body}</section>`;
  }
  return `<section class="reading-page experience-view" aria-labelledby="mobilePageTitle"><h2 id="mobilePageTitle" tabindex="-1">${t('具体示例')}</h2><ol class="mobile-choice-list mobile-example-list">${rows.map((row,index)=>`<li><a class="mobile-directory-row" href="#${new URLSearchParams({page:'experience',asset:asset.id,screen:'example',entry:row.id})}" data-mobile-example="${E(row.id)}"><span class="mobile-choice-number">${String(index+1).padStart(2,'0')}</span><span><strong>${E(row.title||row.id)}</strong><small>${row.body?t('已读取'):t('尚未读取正文')}</small></span><span aria-hidden="true">›</span></a></li>`).join('')}</ol>${rows.length?'':empty(t('本次读取没有提供示例。'))}</section>`;
}
const loadedEntry=row=>row.body?.assetEntry||row;
const entryScope=row=>loadedEntry(row).appliesTo||loadedEntry(row).data?.applies_to;
function humanEntryTitle(row,kind,index,total=1){
  const entry=loadedEntry(row),pad=index!==undefined?String(index+1).padStart(2,'0'):'';
  if(kind==='revision'){
    const ver=entry.version||(typeof row.id==='string'&&row.id.match(/(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)$/)?.[1]);
    if(ver)return t('修订 {version}',{version:ver});
    const raw=entry.title||row.title;
    if(raw&&!isInternalIdTitle(raw))return raw;
    return pad?t('修订 {version}',{version:pad}):t('修订记录');
  }
  if(kind==='source_use'){
    const rawRole=entry.data?.role||(typeof row.title==='string'&&!isInternalIdTitle(row.title)?row.title:'');
    const roleName=rawRole?label(rawRole):'';
    if(pad&&roleName&&roleName!==rawRole)return t('引用用途 {num} · {role}',{num:pad,role:roleName});
    return pad?`${t('引用用途')} ${pad}`:t('引用用途');
  }
  if(kind==='shared_declaration'){
    const typed={worldview:t('共同认识'),value_order:t('取舍优先序'),role:t('角色与责任')}[entry.kind];
    if(typed)return typed;
    const raw=entry.title||row.title;
    if(raw&&!isInternalIdTitle(raw))return raw;
    return pad?t('共享声明 {num}',{num:pad}):t('共享声明');
  }
  if(kind==='material'){
    if(entry.term)return entry.term;
    if(entry.kind==='foundation')return total>1&&pad?t('基础 {num}',{num:pad}):t('基础');
    if(entry.kind==='premise')return total>1&&pad?t('前提 {num}',{num:pad}):t('前提');
    const matTyped={example:t('示例材料'),attachment:t('附件材料'),definition:t('概念定义')}[entry.kind];
    if(matTyped)return matTyped;
    const raw=entry.title||row.title;
    if(raw&&!isInternalIdTitle(raw))return raw;
    return pad?t('材料 {num}',{num:pad}):t('关联材料');
  }
  if(kind==='resource'){
    const raw=entry.title||row.title;
    if(raw&&!isInternalIdTitle(raw))return raw;
    return pad?`${t('资源')} ${pad}`:t('资源');
  }
  const raw=entry.term||entry.title||row.title;
  if(raw&&!isInternalIdTitle(raw))return raw;
  return index!==undefined?`${t('条目 ')}${index+1}`:(row.id||'');
}
function entryDirectoryMeta(entry,kind,sourceLabels){
  const rows=entry?.content?.kind==='record'?entry.content.rows:[];
  if(!rows.length)return '';
  const skip=kind==='material'
    ?new Set(['材料类别','词名','明确声明','别名','概念辨析','资源引用（附件尚未读取）','完整材料声明'])
    :new Set(['声明类别','共同认识','取舍优先序','角色责任','承担的角色','不承担的角色','责任说明','完整共享声明']);
  const kept=[];
  for(const row of rows){
    if(skip.has(row.label))continue;
    if(row.label==='来源引用'){
      const items=row.value?.kind==='list'?row.value.items:[];
      if(!items.length)continue;
      const mapped=items.map(item=>{
        if(item?.kind!=='text')return item;
        const ref=item.text;
        if(sourceLabels?.has(ref))return {kind:'text',text:sourceLabels.get(ref)};
        return {kind:'text',text:typeof ref==='string'?ref.replace(/^source:/,''):ref};
      });
      kept.push({label:row.label,value:{kind:'list',items:mapped,empty:row.value.empty}});
      continue;
    }
    kept.push(row);
  }
  return kept.length?`<div class="reading-entry-meta">${currentTree({kind:'record',rows:kept})}</div>`:'';
}
function assetEntryBody(row,{headingLevel=5,inDirectory=false,sourceLabels=null}={}){
  const entry=loadedEntry(row),title=entry.term||entry.title||row.title||row.id;
  const kind=row.target?.kind;
  if(entry.data&&kind==='material'){
    const body=para(entry.statement)+(entry.aliases?.length?`<p><strong>${t('别名')}${t('：')}</strong>${E(listJoin(entry.aliases))}</p>`:'')+(entry.distinctions?.length?`<h5>${t('容易混淆的区别')}</h5><ul class="reading-bullets">${entry.distinctions.map(text=>`<li>${E(text)}</li>`).join('')}</ul>`:'')+(entry.resourceRef?para(t('附件引用：')+entry.resourceRef+t('。附件内容尚未读取。')):'');
    return inDirectory?body+entryDirectoryMeta(entry,'material',sourceLabels):body;
  }
  if(entry.data&&kind==='shared_declaration'){
    const reading=entry.kind==='value_order'?`<ol class="reading-bullets reading-priority-list">${entry.statements.map(text=>`<li>${E(text)}</li>`).join('')}</ol>`:entry.kind==='role'?`<div class="reading-role-grid">${Object.entries({actsAs:t('承担的角色'),doesNotActAs:t('不承担的角色'),responsibility:t('责任说明')}).map(([key,lbl])=>`<div class="reading-role-card" data-role-part="${E(key)}"><h${headingLevel}>${lbl}</h${headingLevel}>${globalReading(entry.role[key])}</div>`).join('')}</div>`:entry.statements.map(para).join('');
    return inDirectory?reading+entryDirectoryMeta(entry,'shared_declaration',sourceLabels):reading;
  }
  if(row.body)return expansionReadView(row.body,t('读取内容'),{titleShown:title});
  if(entry.content)return currentTree(entry.content);
  if(row.expansionId)return `<button class="reading-link" type="button" data-expand="${E(row.expansionId)}">${t('读取内容')}</button><div data-expansion-content="${E(row.expansionId)}"></div>`;
  return `<p class="reading-note">${E(sentence(t('本次读取未提供此项正文')))}</p>`;
}
function assetEntry(row,kind,{collapsed=false,index,total=1,hideTitle=false,sourceLabels=null}={}){
  const title=humanEntryTitle(row,kind,index,total);
  const key=cleanStateKey(kind,row.id);
  const content=`<article class="reading-current-entry" data-current-target="${E(row.target?.kind||kind)}:${E(row.id)}">${collapsed||hideTitle?'':`<h4>${E(title)}</h4>`}${assetEntryBody(row,{headingLevel:hideTitle?4:5,inDirectory:collapsed,sourceLabels})}</article>`;
  return collapsed?`<details class="reading-disclosure" data-state-key="${E(key)}"><summary>${E(title)}</summary>${content}</details>`:content;
}
function entryDirectory(id,title,entries,kind,{sourceLabels=null}={}){
  const rows=uniqueCurrentRows(entries||[]);
  return rows.length?`<details class="reading-disclosure" data-state-key="asset-directory:${E(id)}"><summary>${E(title)} · ${uiCount(rows.length)}</summary>${rows.map((row,index)=>assetEntry(row,kind,{collapsed:true,index,total:rows.length,sourceLabels})).join('')}</details>`:'';
}
function declarationNote(declaration,title){
  if(!declaration)return '';
  const states={none:t('作者未另设{title}。',{title}),unknown:t('{title}尚未明确。',{title}),not_applicable:t('作者声明{title}不适用。',{title}),absent:t('当前读取未提供{title}声明。',{title}),deferred:t('{title}正文尚未读取。',{title}),empty:''};
  return states[declaration.state]??(declaration.state==='provided'?'':sentence(`${title}${t('：')}${t(declaration.label)||stateLabel(declaration.state)}`));
}
function fileFacts(rows){return `<dl class="reading-facts">${rows.filter(([,value])=>value!==undefined&&value!==null&&value!=='').map(([name,value,rawHtml])=>`<div><dt>${E(name)}</dt><dd>${rawHtml?value:E(Array.isArray(value)?listJoin(value):value)}</dd></div>`).join('')}</dl>`;}
function licenseReading(license){
  if(!license)return para(t('资产未声明使用许可。'));
  if(license.kind==='record'&&Array.isArray(license.rows)){
    const mapLabel=k=>k==='identifier'?t('许可标识'):k==='uri'||k==='url'?t('许可条款链接'):t(k);
    return `<dl class="reading-facts">${license.rows.map(row=>`<div><dt>${E(mapLabel(row.label))}</dt><dd>${row.value?.kind==='text'&&(row.label==='uri'||row.label==='url')?`<code class="reading-url">${E(row.value.text)}</code>`:currentTree(row.value)}</dd></div>`).join('')}</dl>`;
  }
  return currentTree(license);
}
function lineageReading(lineage){
  if(!lineage)return '';
  const relLabel=raw=>({revised_from:t('修订自'),derived_from:t('派生自'),forked_from:t('分叉自')})[raw]||label(raw)||raw;
  const fieldLabel=k=>({source_asset_id:t('来源资产'),source_version:t('来源版本'),relationship:t('沿革关系')})[k]||t(k);
  const renderEntry=item=>{
    if(item?.kind!=='record'||!Array.isArray(item.rows))return currentTree(item);
    const rows=item.rows.map(row=>{
      let valHtml;
      if(row.label==='relationship'&&row.value?.kind==='record'){
        const termRow=row.value.rows?.find(r=>r.label==='term');
        valHtml=termRow?.value?.kind==='text'?`<p class="reading-value">${E(relLabel(termRow.value.text))}</p>`:currentTree(row.value);
      }else if(row.label==='relationship'&&row.value?.kind==='text'){
        valHtml=`<p class="reading-value">${E(relLabel(row.value.text))}</p>`;
      }else{
        valHtml=currentTree(row.value);
      }
      return `<div><dt>${E(fieldLabel(row.label))}</dt><dd>${valHtml}</dd></div>`;
    }).join('');
    return `<dl class="reading-facts">${rows}</dl>`;
  };
  if(lineage.kind==='list'&&Array.isArray(lineage.items)){
    return `<ul class="reading-bullets">${lineage.items.map(item=>`<li>${renderEntry(item)}</li>`).join('')}</ul>`;
  }
  return renderEntry(lineage);
}
function attributionReading(decl){
  if(!decl||decl.state!=='provided')return `<div data-declaration-state="${E(decl?.state||'absent')}"><p class="reading-note">${E(t(decl?.label||'当前读取未提供此声明'))}</p></div>`;
  return `<div data-declaration-state="provided">${currentTree(decl.content)}</div>`;
}
function readStatesView(readStates){
  if(!readStates||readStates.kind!=='record')return currentTree(readStates);
  const keyMap={core:'文件完整性校验',interpretation:'内容解析状态',writer:'作者写入校验',confirmation:'声明确认',read_permission:'当前读取权限',action_authorization:'行动权限'};
  return `<dl class="reading-facts">${readStates.rows.map(row=>{
    const dt=Object.hasOwn(keyMap,row.label)?t(keyMap[row.label]):t(row.label);
    const valHtml=typeof row.value==='string'
      ?E(row.value)
      :row.value?.kind==='text'
        ?E(row.value.text==='claimed_unverified'?t('作者文件内声明'):stateLabel(row.value.text))
        :currentTree(row.value);
    return `<div><dt>${E(dt)}</dt><dd>${valHtml}</dd></div>`;
  }).join('')}</dl>`;
}
function globalRestriction(row,kind){
  let reading=para(row.statement);
  if(kind==='exceptions')reading+=`<h5>${t('对应限制')}</h5>${para(row.targetBoundary?.statement||row.boundary_ref)}<h5>${t('生效条件')}</h5>${row.condition?.kind==='interpreted'?para(row.condition.statement):currentTree(row.condition?.reading)}<h5>${t('条件成立时')}</h5>${para(row.effect?.kind==='waive'?t('在声明的适用范围内豁免对应限制，其他限制继续适用。'):t('使用以下限制替代对应限制，其他限制继续适用。'))}${para(row.replacement?.statement)}<p class="reading-note">${E(sentence(t('当前尚未评价；不能据此认定例外已经生效')))}</p>`;
  const localExceptions=(row.authorizedExceptions||[]).filter(exception=>exception.scope?.kind!=='asset');
  if(localExceptions.length)reading+=`<details class="reading-disclosure" data-state-key="asset:boundary-exceptions:${E(row.id)}"><summary>${t('这条限制允许的局部例外')}</summary>${localExceptions.map(exception=>currentTree(exception.content)).join('')}</details>`;
  const summaryLabel=kind==='exceptions'?t('查看例外声明与适用范围'):kind==='misuse'?t('查看提醒声明与适用范围'):t('查看限制声明与适用范围');
  return `<article class="reading-current-entry reading-guard-card" data-guard-kind="${E(kind)}">${reading}<details class="reading-disclosure" data-state-key="asset:restriction:${E(row.id)}"><summary>${E(summaryLabel)}</summary>${currentTree(row.content)}</details></article>`;
}
const uniqueCurrentRows=rows=>[...new Map(rows.filter(row=>typeof row?.id==='string').map(row=>[row.id,row])).values()];
function globalReading(declaration){
  if(!declaration)return '';
  if(declaration.state!=='provided')return `<p class="reading-note">${E(t(declaration.label))}</p>`;
  // Keep all scope dimensions when supplied; a single scope statement reads as
  // itself instead of a second identical copy under its own label.
  if(declaration.content?.kind==='record')return currentTree(scopeStatementView(declaration.content));
  if(declaration.statements?.length)return declaration.statements.map(para).join('');
  return currentTree(declaration.content);
}
// A display tree for an already-supplied global declaration, never a decoder or
// a source of inferred asset scope. Arrays retain the author's stated order.
function globalDeclarationTree(value){
  if(Array.isArray(value))return {kind:'list',items:value.map(globalDeclarationTree),empty:t('已声明为空')};
  if(value!==null&&typeof value==='object')return {kind:'record',rows:Object.entries(value).map(([key,item])=>({label:key,value:globalDeclarationTree(item)}))};
  return {kind:'text',text:value===undefined?t('本次读取未提供'):value===null?'null':String(value)};
}
function currentDependency(row,asset){
  const declaration=row.data||{},catalog=asset.catalog||[];
  const judgment=id=>{const item=catalog.find(item=>item.id===id);return item?`<a href="#${new URLSearchParams({page:'overview',question:item.id})}" data-question-link="${E(item.id)}">${E(item.question)}</a>`:E(id||t('本次读取未提供议题名称'));};
  const producer=declaration.producer?.judgment_ref?judgment(declaration.producer.judgment_ref):E(declaration.producer?.source_ref||t('来源依赖'));
  return `<article class="reading-current-entry" data-current-target="dependency:${E(row.id)}"><p>${producer} <span aria-hidden="true">→</span> ${judgment(declaration.consumer_judgment_ref)}</p>${para(declaration.purpose)}</article>`;
}
function loadedSourceSnippet(source){
  const raw=typeof source?.identity?.text==='string'?source.identity.text
    :typeof source?.body?.content?.text==='string'?source.body.content.text
    :source?.body?.data?.nodes?.find?.(n=>n?.role==='source')?.value?.identity;
  if(typeof raw!=='string'||!raw.trim())return '';
  const line=raw.trim().split(/[\r\n]+/)[0].trim();
  return line.length>46?line.slice(0,46).trimEnd()+'…':line;
}
function currentSource(source,index){
  const pad=String(index+1).padStart(2,'0'),snippet=loadedSourceSnippet(source);
  const name=snippet?t('来源 {num} · {title}',{num:pad,title:snippet}):t('来源 {num}',{num:pad});
  const content=source.body?expansionReadView(source.body,t('读取来源身份')):source.identity?currentTree(source.identity)+(source.version?para(t('版本：')+source.version):'')+(source.digest?para(t('声明摘要：')+source.digest):''):
    source.expansionId?`<button class="reading-link" type="button" data-expand="${E(source.expansionId)}">${t('读取来源身份')}</button><div data-expansion-content="${E(source.expansionId)}"></div>`:`<p class="reading-note">${E(sentence(t('来源身份尚未读取')))}</p>`;
  return `<details class="reading-disclosure" data-state-key="${E(cleanStateKey('source',source.id))}" data-asset-source="${E(source.id)}"><summary>${E(name)}</summary><article class="reading-source" data-public-source="${E(source.id)}" data-current-target="source:${E(source.id)}">${content}</article></details>`;
}
const COORDINATE_LABELS=Object.freeze({
  contract:'契约版本',
  assetId:'资产标识',
  assetVersion:'资产版本',
  snapshotId:'读取快照',
  receiptId:'读取凭据',
  originalSha256:'原文件校验（SHA-256）',
  A:'容器摘要 A',
  C:'核心摘要 C',
  E:'信封摘要 E',
});
function technicalCoordinatesView(coordinates,fileSha256,leaseHtml){
  const all={...coordinates,originalSha256:fileSha256};
  const identityKeys=['contract','assetId','assetVersion','snapshotId','receiptId'];
  const digestKeys=['originalSha256','A','C','E'];
  const seen=new Set();
  const renderRow=(k,v)=>{
    if(v===undefined||v===null||v==='')return '';
    seen.add(k);
    const dt=Object.hasOwn(COORDINATE_LABELS,k)?t(COORDINATE_LABELS[k]):k;
    return `<div><dt>${E(dt)}</dt><dd><code>${E(v)}</code></dd></div>`;
  };
  const idRows=identityKeys.map(k=>renderRow(k,all[k])).filter(Boolean).join('');
  const extraRows=Object.entries(all).filter(([k])=>!identityKeys.includes(k)&&!digestKeys.includes(k)).map(([k,v])=>renderRow(k,v)).filter(Boolean).join('');
  const digestRows=digestKeys.map(k=>renderRow(k,all[k])).filter(Boolean).join('');
  return `${leaseHtml||idRows||extraRows?`<dl class="reading-facts">${leaseHtml}${idRows}${extraRows}</dl>`:''}${digestRows?`<h4>${E(t('校验摘要与精确坐标'))}</h4><dl class="reading-facts reading-digest-facts">${digestRows}</dl>`:''}`;
}
function currentPage(page,asset,whole){
  const d=asset.declarations;
  if(!whole)return `<div class="asset-view-panel reading-page" id="assetViewPanel" role="tabpanel" aria-labelledby="page-${E(page)}"><div class="reading-document">${empty(t('本页材料尚未读取成功。请重新打开文件后再试。'))}</div></div>`;
  let html='';
  let secNum=0;
  const editorialSection=(id,title,content,{cls='',count=null}={})=>{
    secNum+=1;
    const numStr=String(secNum).padStart(2,'0');
    return `<section class="reading-section reading-editorial-section ${cls}" id="reading-${id}"><header class="reading-section-rail"><span class="reading-section-num" aria-hidden="true">${numStr}</span><h3>${E(title)}</h3>${count!=null?`<span class="reading-section-count">${E(String(count))}</span>`:''}</header><div class="reading-section-body">${content}</div></section>`;
  };
  const fileSection=(id,title,body)=>editorialSection(id,title,`<div class="file-section-content">${body}</div>`,{cls:'file-dossier-section'});
  if(page==='kernel'){
    const purpose=asset.data?.assetDeclaration?.kernel?.purpose;
    const purposeText=purpose?.kind==='authored'?purpose.statement:null;
    const heroBody=`<div class="reading-hero-question">${globalReading(d.highestQuestion)}</div>`+(typeof purposeText==='string'&&purposeText!==asset.summary?`<div class="reading-hero-purpose"><h4>${t('共同用途')}</h4>${para(purposeText)}</div>`:'');
    html+=editorialSection('foundations',t('共同的问题'),heroBody,{cls:'reading-section-hero'});
    const shared=uniqueCurrentRows(whole.sharedDeclarations||[]),globalShared=shared.filter(row=>entryScope(row)?.kind==='asset'&&loadedEntry(row).kind!=='role');
    if(globalShared.length)html+=editorialSection('shared',t('共同认识与取舍'),`<div class="reading-card-grid">${globalShared.map((row,index)=>assetEntry(row,'shared_declaration',{index,total:globalShared.length})).join('')}</div>`,{count:globalShared.length});
    const unreadShared=shared.filter(row=>!loadedEntry(row).data);
    if(unreadShared.length)html+=editorialSection('shared-index',t('共享声明'),para(t('展开后可查看声明正文、主体及适用范围。'))+unreadShared.map((row,index)=>assetEntry(row,'shared_declaration',{collapsed:true,index,total:unreadShared.length})).join(''),{count:unreadShared.length});
    if(d.cohesion&&d.cohesion.state!=='absent')html+=editorialSection('cohesion',t('组合说明'),globalReading(d.cohesion));
    // Unclaimed or multiply-used materials are not automatically global.
    const materialRows=uniqueCurrentRows([...(whole.materialEntries||[]),...(whole.materials||[]),...(whole.assetMaterials||[]),...(whole.definitions||[])]);
    const globalMaterials=materialRows.filter(row=>entryScope(row)?.kind==='asset');
    const foundations=globalMaterials.filter(row=>['foundation','premise'].includes(loadedEntry(row).kind));
    if(foundations.length)html+=editorialSection('basis',t('共同基础'),`<div class="reading-card-grid">${foundations.map((row,index)=>assetEntry(row,'material',{index,total:foundations.length})).join('')}</div>`,{count:foundations.length});
    const definitions=globalMaterials.filter(row=>loadedEntry(row).kind==='definition');
    if(definitions.length)html+=editorialSection('concepts',t('关键概念'),`<div class="reading-card-grid">${definitions.map((row,index)=>assetEntry(row,'material',{index,total:definitions.length})).join('')}</div>`,{count:definitions.length});
    const known=new Set(globalMaterials.map(row=>JSON.stringify(row.target||{kind:'material',id:row.id})));
    const foundationEntries=(whole.foundationEntries||[]).filter(row=>!known.has(JSON.stringify(row.target)));
    if(foundationEntries.length)html+=editorialSection('basis-index',t('内核引用的基础'),`<div class="reading-card-grid">${foundationEntries.map((row,index)=>assetEntry(row,'material',{index,total:foundationEntries.length})).join('')}</div>`,{count:foundationEntries.length});
    if(materialRows.some(row=>!loadedEntry(row).data))html+=getLanguage()==='en'?`<p class="reading-note reading-editorial-note">Further unexpanded materials and their scopes can be viewed in the <a href="#page=file" data-page="file">${t('文件的材料目录')}</a>.</p>`:`<p class="reading-note reading-editorial-note">${t('另有尚未展开的材料，其定义及适用范围可在')}<a href="#page=file" data-page="file">${t('文件的材料目录')}</a>${t('中查看')}。</p>`;
    const dependencies=uniqueCurrentRows(whole.dependencies||[]),relations=uniqueCurrentRows(whole.relations||[]);
    if(dependencies.length){
      const groups=[['required',t('必要依赖'),dependencies.filter(row=>row.data?.required===true)],['optional',t('按需依赖'),dependencies.filter(row=>row.data?.required===false)],['unspecified',t('本次读取未提供依赖性质'),dependencies.filter(row=>typeof row.data?.required!=='boolean')]];
      html+=editorialSection('dependencies',t('议题之间的依赖'),`<details class="reading-disclosure" data-state-key="asset:dependencies" data-asset-dependencies><summary>${t('查看全部')} ${uiCount(dependencies.length)}</summary>${groups.filter(([, ,rows])=>rows.length).map(([kind,title,rows])=>`<section class="reading-dependency-group" data-dependency-kind="${kind}"><h4>${title} · ${uiCount(rows.length)}</h4>${rows.map(row=>currentDependency(row,asset)).join('')}</section>`).join('')}</details>`,{count:dependencies.length});
    }
    if(relations.length)html+=editorialSection('relations',t('议题关系'),`<details class="reading-disclosure" data-state-key="asset:relations"><summary>${t('议题关系')} · ${uiCount(relations.length)}</summary><div class="reading-relations-grid">${relations.map(row=>relationCardView(row,asset)).join('')}</div></details>`,{count:relations.length});
  }else if(page==='boundary'){
    const restrictions=whole.restrictions||d;
    const notes=[],limits=[['boundaries',t('全局限制')],['exceptions',t('全局例外')],['misuse',t('全局误用提醒')]].map(([key,title])=>{
      const declaration=restrictions[key];if(!declaration)return '';
      if(declaration.items?.length)return `<div class="reading-guard-group" data-guard-kind="${E(key)}"><h4>${title}</h4><div class="reading-guard-list">${declaration.items.map(row=>globalRestriction(row,key)).join('')}</div></div>`;
      if(declaration.state==='provided'&&declaration.content)return `<div class="reading-guard-group" data-guard-kind="${E(key)}"><h4>${title}</h4><div class="reading-guard-card" data-guard-kind="${E(key)}">${globalReading(declaration)}</div></div>`;
      const note=declarationNote(declaration,title);if(note)notes.push(note);return '';
    }).join('');
    html+=editorialSection('scope',t('整份文件的适用范围'),`<div class="reading-scope-panel">${globalReading(d.scope)}</div>`+(notes.length?`<p class="reading-note">${E(notes.join(getLanguage()==='en'?' ':''))}</p>`:'')+`<p class="reading-note">${E(sentence(t('使用具体判断时，请查看它自身的条件与边界')))}</p>`);
    if(limits)html+=editorialSection('responsibilities',t('整份文件的限制'),limits);
    const roles=(whole.sharedDeclarations||[]).filter(row=>entryScope(row)?.kind==='asset'&&loadedEntry(row).kind==='role');
    if(roles.length)html+=editorialSection('roles',t('角色与责任'),roles.map((row,index)=>assetEntry(row,'shared_declaration',{index,total:roles.length,hideTitle:roles.length===1})).join(''));
    const unreadRoles=(whole.sharedDeclarations||[]).filter(row=>{
      const entry=loadedEntry(row);
      if(entry.data)return false;
      const declaredKind=entry.kind||row.kind||row.indexData?.kind;
      return !declaredKind||declaredKind==='role';
    });
    if(unreadRoles.length)html+=editorialSection('role-index',t('共享声明中的角色与适用范围'),unreadRoles.map((row,index)=>assetEntry(row,'shared_declaration',{collapsed:true,index,total:unreadRoles.length})).join(''),{count:unreadRoles.length});
    if(asset.contentRisk?.state==='provided')html+=editorialSection('risk',t('作者声明的内容风险'),`<div class="reading-guard-card" data-guard-kind="misuse">${para(t(asset.contentRisk.label))}</div>`);
  }else if(page==='experience'){
    const examples=whole.examples||[];
    const observedCount=examples.filter(row=>exampleKindOf(row)==='observed').length;
    const illustrativeCount=examples.filter(row=>exampleKindOf(row)==='illustrative').length;
    const filterBar=observedCount>0&&illustrativeCount>0?`<div class="reading-example-filters" role="group" aria-label="${E(t('筛选示例类别'))}" data-example-filters><button type="button" class="reading-filter-pill is-active" data-example-filter="all" aria-pressed="true">${E(t('全部'))} <span class="reading-filter-count">${examples.length}</span></button><button type="button" class="reading-filter-pill" data-example-filter="observed" aria-pressed="false">${E(t('真实观察'))} <span class="reading-filter-count">${observedCount}</span></button><button type="button" class="reading-filter-pill" data-example-filter="illustrative" aria-pressed="false">${E(t('说明性情境'))} <span class="reading-filter-count">${illustrativeCount}</span></button></div><p class="reading-note" data-example-filter-empty hidden>${E(t('当前筛选下没有示例。'))}</p>`:'';
    const cardsHtml=examples.length?`<div class="reading-card-grid reading-example-grid">${examples.map(row=>currentExpansion(row,'example')).join('')}</div>`:empty(t('本次读取没有提供示例。'));
    html+=editorialSection('cases',t('具体示例'),`${filterBar}${cardsHtml}`,{cls:'reading-cases',count:examples.length});
  }else if(page==='file'){
    const sources=uniqueCurrentRows([...(whole.sources||[]),...(whole.assetSources||[])]),uses=uniqueCurrentRows([...(whole.sourceUses||[]),...(whole.assetSourceUses||[])]);
    const sourceLabels=new Map(sources.map((src,idx)=>{
      const pad=String(idx+1).padStart(2,'0'),snippet=loadedSourceSnippet(src);
      return [src.id,snippet?t('来源 {num} · {title}',{num:pad,title:snippet}):t('来源 {num}',{num:pad})];
    }));
    const sourceList=sources.map(currentSource).join(''),sourceCount=whole.indexSummary?.sources??sources.length,useCount=whole.indexSummary?.sourceUses??uses.length;
    const metadata=asset.metadata||asset.data?.assetDeclaration||{};
    const creatorLabel=formatCreatorLabel(asset,{language:getLanguage(),t});
    const createdAtRaw=metadata.createdAt??metadata.created_at,updatedAtRaw=metadata.updatedAt??metadata.updated_at;
    const confirmationText=asset.provenance?.state==='claimed_unverified'?t('作者文件内声明'):stateLabel(asset.provenance?.state);
    html+=fileSection('identity',t('创建与修订'),fileFacts([[t('创建者'),creatorLabel],[t('当前版本'),asset.version],[t('判断版本'),metadata.judgmentVersion??metadata.judgment_version],[t('声明创建时间'),createdAtRaw?formatTimestampHtml(createdAtRaw):'',true],[t('声明修订时间'),updatedAtRaw?formatTimestampHtml(updatedAtRaw):'',true],[t('内容语言'),metadata.languages],[t('声明确认'),confirmationText]])+`<h4>${t('修订历史')}</h4>${currentTree(asset.history)}${entryDirectory('revisions',t('查看修订记录'),whole.revisions,'revision')}${asset.lineage?`<details class="reading-disclosure" data-state-key="asset:lineage"><summary>${t('版本沿革声明')}</summary>${lineageReading(asset.lineage)}</details>`:''}`);
    html+=fileSection('sources',t('引用的来源'),`<p class="reading-note">${t('索引列出 {sources}、{references}。',{sources:uiCount(sourceCount,'source'),references:uiCount(useCount,'citation')})}</p>${sources.length?`<details class="reading-disclosure" data-state-key="asset:sources" data-asset-sources><summary>${t('查看')} ${uiCount(sourceCount,'source')}</summary>${sourceList}</details>`:empty(t('本次索引未提供来源条目。'))}${entryDirectory('source-uses',t('来源的引用用途'),whole.sourceUseEntries||uses,'source_use')}`);
    const directories=entryDirectory('materials',t('材料目录'),whole.materialEntries||whole.materials,'material',{sourceLabels})+entryDirectory('shared',t('共享声明目录'),whole.sharedDeclarations,'shared_declaration',{sourceLabels})+entryDirectory('resources',t('附件与资源'),whole.resources,'resource',{sourceLabels});
    if(directories)html+=fileSection('materials',t('材料与声明'),directories);
    const rights=asset.data?.assetDeclaration||{},accessDeclarations=[['access',t('访问声明')],['encryption',t('加密声明')],['entitlement',t('授权声明')]].filter(([key])=>rights[key]!==undefined).map(([key,title])=>`<h4>${title}</h4>${currentTree(globalDeclarationTree(rights[key]))}`).join('');
    html+=fileSection('usage',t('使用许可'),`${licenseReading(asset.license)}<h4>${t('权利人')}</h4>${attributionReading(d.rightsHolders)}<h4>${t('代表关系')}</h4>${attributionReading(d.representationClaims)}${accessDeclarations}`);
    const accessModeLabel=asset.protected?t('密码保护（已本机解锁）'):t('本地文件');
    const detailRows=[[t('文件名'),E(asset.file.name)],[t('文件大小'),E(formatBytes(asset.file.bytes))],[t('访问方式'),E(accessModeLabel)],[t('读取状态'),E(stateLabel(asset.readPermission.state))],[t('呈现方式'),E(t(asset.runtime.label))]];
    const leaseHtml=asset.readPermission?.expiresAt?`<div><dt>${E(t('会话读取许可有效期'))}</dt><dd>${formatTimestampHtml(asset.readPermission.expiresAt)}</dd></div>`:'';
    const provenanceHtml=asset.provenance?.claims?.length?`<h4>${t('来源声明')}</h4>${asset.provenance.claims.map(para).join('')}`:'';
    html+=fileSection('details',t('原文件与读取状态'),`<dl class="reading-facts">${detailRows.map(([k,v])=>`<div><dt>${E(k)}</dt><dd>${v}</dd></div>`).join('')}</dl><button class="reading-link" type="button" data-save-original>${t('保存原文件')}</button><details class="reading-disclosure"><summary>${t('文件校验与技术信息')}</summary>${readStatesView(asset.readStates)}${asset.assessment?currentTree(asset.assessment):''}${technicalCoordinatesView(asset.coordinates,asset.file.sha256,leaseHtml)}${provenanceHtml}</details>`);
  }
  return `<div class="asset-view-panel reading-page current-reading ${E(page)}-view" id="assetViewPanel" role="tabpanel" aria-labelledby="page-${E(page)}"><div class="reading-document">${html}</div></div>`;
}

export function renderPage(page,asset,whole){
  if(asset.currentRead)return currentPage(page,asset,whole);
  const js=whole?.judgments||[],publicRead=asset.publicRead===true,d=asset.declarations;let html='';
  if(page==='kernel'){
    // The kernel page is owned by asset-wide content, shown one entry per item: its default length is bounded by
    // the number of concepts and relationships, never by the issue count. Issues appear only as attribution
    // labels (「用于：N 个议题」) and inside the collapsed participant lists — never as grouping headings.
    const assetMaterials=whole?.assetMaterials||[],definitions=whole?.definitions||[],assetRelationRows=whole?.relations||[];
    const assetMaterialRows=kinds=>assetMaterials.filter(m=>kinds.includes(m.kind)).map(materialView).join('');
    const assetFoundations=publicRead?assetMaterialRows(['foundation','premise']):'';
    // 词名 comes only from the asset's declared convention (whole.conceptTerm). No newline/colon/punctuation/id/
    // length heuristic is used anywhere: without a usable declaration the definition is shown as declared and the
    // entry says 词名未声明, visibly.
    const explicitTerms=whole?.line==='grammar.2';
    const conceptTerm=whole?.conceptTerm||{state:'absent',reason:t('本次读取没有读到词名声明')};
    const splitByDeclaration=statement=>{const text=statement||'';
      if(conceptTerm.state!=='declared')return {term:'',definition:text,state:conceptTerm.state};
      const parts=text.split(conceptTerm.separator);
      if(parts.length<2)return {term:'',definition:text,state:'unusable',reason:'separator-missing'};
      const index=Math.max(0,conceptTerm.termLine-1),term=(parts[index]??'').trim();
      if(!term)return {term:'',definition:text,state:'unusable',reason:'line-empty'};
      const body=parts.filter((part,position)=>position!==index).join(conceptTerm.separator);
      return {term,definition:body,state:body.trim()?'declared':'body-empty'};};
    const conceptTermState={declared:'declared',absent:'absent',unusable:'unusable'}[conceptTerm.state]||'absent';
    // The note never claims the asset certifies its own terms: 一致性与防漂移由创作期门禁（A1/A3）与按材料标识的
    // 连接核对，不由本资产自证，也不由本页核对。
    const conceptTermNote=()=>explicitTerms?t('词名按文件声明显示，定义正文保持原文。'):conceptTerm.state==='declared'
      ?`${t('概念词名按文件约定取自每条定义第')} ${conceptTerm.termLine} ${t('行，其余段落为概念释义。')}`
      :conceptTerm.state==='unusable'?t('本文件的词名抽取约定暂不可用（原因：{reason}）；以下条目只显示定义原文并标明「词名未声明」。',{reason:conceptTerm.reason})
      :t('本文件未设置词名抽取约定；以下条目只显示定义原文并标明「词名未声明」。');
    const conceptTermBoundary=()=>t('仅依据本页已读取范围内的声明抽取词名，不从正文猜测或改写。');
    const conceptEntryNote=(state,reason)=>state==='unusable'&&reason==='separator-missing'?t('声明不可用于该材料：声明要求的分隔符不在此材料的声明文本里；按约定不解析词名，也不产生空词名。')
      :state==='unusable'&&reason==='line-empty'?t('声明不可用于该材料：声明指定的那一行在该材料的声明文本里是空的；按约定不产生空词名。')
      :state==='body-empty'?t('该材料的声明文本只有词名行，定义正文为空。'):'';
    const oneLine=text=>{const flat=text.replace(/\s+/g,' ').trim();return flat.length>120?flat.slice(0,120)+'…':flat;};
    const declaredReferences=m=>{const rows=(m.content?.rows||[]).filter(row=>row.label!=='明确声明');return rows.length?tree({...m.content,rows}):'';};
    const conceptUsage=m=>{const ids=m.ownerJudgmentIds||[],questions=m.ownerQuestions||[];return ids.length?`<details class="reading-disclosure" data-concept-usage><summary>${t('用于')}${t('：')}${ids.length} ${t('个议题')}</summary><ul class="reading-bullets">${ids.map((id,index)=>`<li><a href="#${new URLSearchParams({page:'overview',question:id})}" data-question-link="${E(id)}">${E(questions[index])}</a></li>`).join('')}</ul></details>`:`<p class="reading-attribution">${t('用于：未按议题归属声明')}</p>`;};
    const conceptEntry=m=>{const{term,definition,state,reason}=explicitTerms?{term:m.term||'',definition:m.statement||'',state:m.term?'declared':'absent'}:splitByDeclaration(m.statement);const note=conceptEntryNote(state,reason);return `<article class="reading-definition" data-public-material="${E(m.id)}" data-concept-entry data-filter-entry data-concept-term="${E(term)}" data-concept-term-state="${E(state)}"${reason?` data-concept-term-reason="${E(reason)}"`:''}>${term?`<h4>${E(term)}</h4>`:`<h4 class="reading-concept-term-missing" data-concept-term-missing="${t('词名未声明')}">${t('词名未声明')}</h4>`}${note?`<p class="reading-note" data-concept-term-note="${E(state)}">${E(note)}</p>`:''}<p class="reading-concept-preview">${E(oneLine(definition))}</p><details class="reading-disclosure"><summary>${t('查看完整定义')}</summary><p class="reading-concept-full">${E(definition)}</p>${declaredReferences(m)}</details>${conceptUsage(m)}</article>`;};
    const relationKind=row=>(row.content?.rows||[]).find(r=>r.label==='关系')?.value.text||'关系';
    const issueIds=new Set(js.map(j=>j.id)),participantCount=row=>(row.owners||[]).filter(id=>issueIds.has(id)).length;
    // Every collapsed summary must be distinguishable among its siblings without naming an issue: index/total plus
    // the relation kind's product wording plus the participant count. Issue questions and ids stay inside the entry.
    // The relationship kind/operator/effect/role labels are protocol vocabulary: the asset is not expected to define
    // them, they are never surfaced as missing concepts, and the visible note says where they come from.
    const protocolVocabularyNote=()=>`<p class="reading-attribution" data-term-source="protocol">${t('关系类别与作用说明由 KDNA 格式统一提供，无需文件另行定义。')}</p>`;
    const relationEntryView=(row,index,total)=>`<details class="reading-disclosure" data-relationship-entry data-filter-entry data-relationship="${E(row.id)}" data-term-source="protocol"><summary>${t('关系')} ${index+1}/${total} · ${E(label(relationKind(row)))} · ${t('参与议题')} ${participantCount(row)}</summary>${tree(row.content)}${protocolVocabularyNote()}</details>`;
    const relationOverview=rows=>{const issues=new Set(rows.flatMap(row=>row.owners||[]));return `<p class="reading-attribution" data-relation-overview>${E(sentence(`${t('本资产声明')} ${rows.length} ${t('条关系；覆盖议题')} ${issues.size} ${t('个；其中多议题关系')} ${rows.filter(row=>(row.owners||[]).length>1).length} ${t('条。展开条目可查看关系条目与参与议题')}`))}</p>`;};
    const conceptSearch=`<div class="reading-concept-search"><input type="search" data-concept-search aria-controls="conceptList relationList" aria-label="${t('查找概念与关系')}" placeholder="${t('查找概念与关系')}" autocomplete="off" spellcheck="false"><button type="button" data-clear-concept-search aria-label="${t('清除查找')}" hidden>×</button></div><span class="sr-only" data-concept-search-status role="status"></span>`;
    const foundations=publicRead?`<h4>${t('最高问题')}</h4>${declarationView(d.highestQuestion)}<h4>${t('世界观声明')}</h4>${declarationView(d.worldview)}<h4>${t('价值顺序')}</h4>${declarationView(d.valueOrder)}<h4>${t('资产级基础与前提材料')}</h4>${assetFoundations?`<div class="reading-layer" data-attribution-layer="asset">${assetFoundations}</div>`:empty(t('本资产未声明资产级的基础或前提材料；各议题的判断理由与依据在该议题自己的视图中。'))}`:empty(t('这份资产未提供独立的共享判断基础。'));
    const conceptTermDeclarationNote=explicitTerms?`<p class="reading-attribution" data-concept-term-source="public-material-term">${E(conceptTermNote())}</p>`:`<p class="reading-attribution" data-concept-term-declaration="${E(conceptTermState)}" data-concept-term-declaration-id="${E(conceptTerm.id||'')}" data-concept-term-coverage="not-global" data-concept-term-scan="payload.extensions|judgment.extensions|termref.extension(reader-read)"${conceptTerm.state==='unusable'?` data-concept-term-reason="${E(conceptTerm.reason)}"`:''}>${E(conceptTermNote())}<span data-concept-term-boundary="not-global">${E(conceptTermBoundary())}</span></p>`;
    // The declaration state is part of the reading state even when the section has nothing to list: an asset with no
    // definition materials still has to make "no declaration ⇒ no term was derived" observable.
    const concepts=publicRead?(definitions.length?`${conceptSearch}${conceptTermDeclarationNote}<div class="reading-concept-list" id="conceptList" data-concept-list>${definitions.map(conceptEntry).join('')}</div>`:`${conceptTermDeclarationNote}${empty(t('本资产未声明概念（定义材料）。'))}`):empty(t('这份资产未提供独立的概念目录；机制中已声明的分类与区分标准可在概述中展开。'));
    const relations=publicRead?(assetRelationRows.length?`${definitions.length?'':conceptSearch}${relationOverview(assetRelationRows)}<div class="reading-relation-list" id="relationList" data-relation-list>${assetRelationRows.map((row,index)=>relationEntryView(row,index,assetRelationRows.length)).join('')}</div>`:empty(t('本资产未声明议题关系。'))):empty(t('这份资产未声明议题之间的关系。'));
    html+=section('foundations',t('判断基础'),foundations,'reading-foundations');
    html+=section('concepts',t('关键概念'),concepts,'reading-concepts');
    html+=section('relations',t('议题关系'),relations,'reading-relations');
  }else if(page==='boundary'){
    html+=section('scope',t('适用范围'),`<h4>${t('资产范围')}</h4>${declarationView(d.scope)}${js.map(j=>issueGroup(j,`<h6>${t('本议题范围收窄')}</h6>${j.scope.refinementIsAssetScope?`<p class="reading-scope-refinement" data-scope-refinement="not-narrowed">${t('本议题声明的范围收窄与资产级范围逐字相同：有值，但未收窄。完整范围见上方「资产范围」。')}</p>`:declarationView(j.scope.refinement,{effectLevel:6})}<h6>${t('边界')}</h6>${declarationView(j.boundaries,{effectLevel:6})}<h6>${t('例外')}</h6>${declarationView(j.exceptions,{effectLevel:6})}`)).join('')}`);
    html+=section('constraints',t('责任与限制'),`<div class="reading-responsibilities"><div class="reading-role"><h4>${t('责任声明')}</h4>${publicRead?declarationView(d.role):empty(t('当前官方读取投影未提供独立的资产责任声明。'))}</div><div class="reading-obligations"><h4>${t('限制声明')}</h4>${publicRead?declarationView(d.boundaries):empty(t('当前官方读取投影未提供独立的资产限制条款；已提供的范围、边界与例外保留在上方。'))}</div></div>`);
    html+=section('risks',t('风险提示'),js.map(j=>issueGroup(j,declarationView(j.misuse)+tree(j.criticalUnknown))).join(''));
  }else if(page==='experience'){
    html+=section('cases',t('具体示例'),publicRead?(materials(js,['example'])||empty(t('本次读取没有提供可显示的示例材料。'))):empty(whole?.examples.label||t('尚未取得全资产读取结果。')),'reading-cases');
    html+=section('distinctions',t('误解辨析'),empty(publicRead?t('本次读取没有提供可显示的误解辨析材料；误用提醒见「边界」页的风险提示，不作为示例。'):t('这份资产未提供独立的误解辨析材料；误用提醒见「边界」页的风险提示，不作为示例。')));
  }else if(page==='file'){
    const rowsOf=j=>[...j.sources.map(row=>({id:row.id,kind:'source',row})),...j.sourceUses.map(row=>({id:row.id,kind:'use',row}))];
    const sourceClaims=claimMap(js,rowsOf),sourceRow=(row,owners)=>row.kind==='source'?sourceView(row.row)+sharedAttribution(owners):sourceUseEntry(row.row,owners);
    const sources=attributedGroups(js,sourceClaims,sourceRow),sharedSources=sharedBlock(t('多议题共用的来源'),sourceClaims,sourceRow);
    const assetSources=assetLevel(t('资产级来源'),[...(whole?.assetSources||[]).map(row=>({kind:'source',row})),...(whole?.assetSourceUses||[]).map(row=>({kind:'use',row}))].map(row=>row.kind==='source'?sourceView(row.row,5):sourceUseEntry(row.row,[])).join(''));
    html+=section('identity',t('来源与修订'),`<div class="file-section-content"><dl class="reading-facts"><div><dt>${t('创建者')}</dt><dd>${E(formatCreatorLabel(asset,{language:getLanguage(),t}))}</dd></div></dl><p class="file-note">${E(sentence(t('修订历史未由当前读取投影提供')))}</p>${sources}${sharedSources}${assetSources}${publicRead?materials(js,['attachment']):''}</div>`,'file-dossier-section');
    html+=section('usage',t('使用许可'),`<div class="file-section-content">${publicRead?(asset.license?tree(asset.license):`<p>${E(sentence(t('当前读取未提供资产使用许可声明')))}</p>`):`<p>${E(sentence(t('当前资产声明投影没有提供使用许可条款')))}</p>`}<h4>${t('权利人声明')}</h4>${declarationView(d.rightsHolders)}<h4>${t('代表关系声明')}</h4>${declarationView(d.representationClaims)}</div>`,'file-dossier-section');
    html+=section('file-details',t('文件详情'),`<div class="file-section-content"><dl class="reading-facts file-basic-facts">${[[t('文件名'),asset.file.name],[t('文件字节'),asset.file.bytes],[t('版本'),asset.version],[t('读取状态'),t('已获本次读取许可')],[t('呈现方式'),t(asset.runtime.label)],[t('身份真实性'),t('未经外部认证')],[t('许可到期'),asset.readPermission.expiresAt]].map(([k,v])=>`<div><dt>${E(k)}</dt><dd>${E(v)}</dd></div>`).join('')}</dl><button class="reading-link" type="button" data-save-original>${t('保存原文件')}</button><details class="reading-disclosure"><summary>${t('文件校验与技术信息')}</summary><p>${E(sentence(t('以下坐标只用于精确核对，不是可恢复的许可')))}</p><dl class="reading-facts">${Object.entries({...asset.coordinates,originalSha256:asset.file.sha256}).map(([k,v])=>`<div><dt>${E(k)}</dt><dd><code>${E(v)}</code></dd></div>`).join('')}</dl><h4>${t('资产共同性声明')}</h4>${declarationView(d.cohesion)}${publicRead?tree(asset.publicDetails):''}</details></div>`,'file-dossier-section');
  }
  return `<div class="asset-view-panel reading-page ${page}-view" id="assetViewPanel" role="tabpanel" aria-labelledby="page-${page}"><div class="reading-document">${html}</div></div>`;
}
