import {label,stateLabel,methodLabel} from './labels.mjs';
const text=value=>({kind:'text',text:String(value??'')});
const list=items=>({kind:'list',items,empty:'已声明为空'});
const record=rows=>({kind:'record',rows:rows.map(([label,value])=>({label,value}))});
const nodes=envelope=>[...envelope.content.declarations,...envelope.content.closure].filter((n,i,a)=>a.findIndex(x=>x.id===n.id)===i);
const role=(rows,name)=>rows.filter(n=>n.role===name);
const one=(rows,name)=>role(rows,name)[0]?.value;
const term=value=>value?{term:value.term,label:label(value.term)}:{term:null,label:'未声明'};
// Display names do not certify interpretation or rewrite the declared identity.
const methodTerm=value=>({term:value?.term??null,label:methodLabel(value)});
// Only the official SemanticValue algebra is interpreted, not arbitrary payload keys.
export function semanticValue(value) {
  if(!value)return text('未提供');
  let view;
  switch(value.kind){case 'text':case 'number':case 'boolean':case 'null':view=text(value.value===null?'null':value.value);break;case 'list':view=list(value.items.map(semanticValue));break;case 'record':view=record(value.fields.map(f=>[f.name,semanticValue(f.value)]));break;default:return text('尚未支持的语义值');}
  // Author-controlled field names may coincide with technical row labels. Keep
  // their provenance in the display projection instead of guessing from a name.
  return {...view,source:'public.semantic-value'};
}
const scopeView=value=>value?record([['说明',text(value.statement)],...(value.dimensions||[]).map(d=>[d.name,semanticValue(d.value)])]):text('当前读取未提供');
function declaration(value,project=v=>typeof v==='string'?text(v):list(v.map(x=>text(typeof x==='string'?x:x.statement)))) {
  const state=value?.state||'absent',supplied=state==='provided',items=supplied&&Array.isArray(value.value)?value.value.filter(v=>typeof v==='object'):[];
  return {state,label:state==='absent'?'当前读取未提供此声明':stateLabel(state),items,statements:supplied?(typeof value.value==='string'?[value.value]:Array.isArray(value.value)&&value.value.every(v=>typeof v==='string')?value.value:[]):[],content:supplied?project(value.value):text(state==='absent'?'当前读取未提供此声明':stateLabel(state))};
}
const supplied=(value,project)=>value===undefined?declaration():declaration({state:'provided',value},project);
const extensionView=extensions=>list((extensions||[]).map(e=>record([['扩展标识',text(e.id)],['定义声明',text(e.definition)],['关键性',text(e.critical)],['扩展声明值',semanticValue(e.value)]])));
const coordinates=e=>({contract:e.contract,assetId:e.asset.asset_id,assetVersion:e.asset.asset_version,snapshotId:e.snapshot_id,A:e.digests.A.observed,C:e.digests.C.observed,receiptId:e.receipt.receipt_id});
const materialView=n=>({id:n.value.id,kind:n.value.kind,statement:n.value.statement||'',resourceRef:n.value.resource_ref||null,sourceRefs:n.value.source_refs,content:record([['材料类别',text(label(n.value.kind))],['明确声明',text(n.value.statement||'没有内联正文')],['资源引用',text(n.value.resource_ref||'未声明')],['来源引用',list(n.value.source_refs.map(text))]])});
// The concept-term declaration is the ONLY source of a definition's 词名. It is read from the asset-level
// extension position (Payload.extensions, projected as the asset_declaration node's extensions) and is never
// inferred from prose. A declaration that is missing, duplicated or shaped differently is reported as unusable so
// the reading state can say so instead of silently guessing.
export const CONCEPT_TERM_DECLARATION_ID='kdna.concept-term-declaration/1';
const declaredField=(value,name)=>{if(!value||value.kind!=='record'||!Array.isArray(value.fields))return null;const field=value.fields.find(f=>f.name===name);return field?field.value:null;};
const declaredText=(value,name)=>{const field=declaredField(value,name);return field&&field.kind==='text'&&typeof field.value==='string'?field.value:null;};
export function conceptTermDeclaration(extensions){
  const candidates=(extensions||[]).filter(extension=>extension&&extension.id===CONCEPT_TERM_DECLARATION_ID);
  if(!candidates.length)return {state:'absent',id:CONCEPT_TERM_DECLARATION_ID,occurrences:0,reason:'资产未在 Payload.extensions 声明词名约定'};
  if(candidates.length>1)return {state:'unusable',id:CONCEPT_TERM_DECLARATION_ID,occurrences:candidates.length,reason:`同一标识在 Payload.extensions 中出现 ${candidates.length} 次`};
  const candidate=candidates[0];
  if(candidate.critical!==false)return {state:'unusable',id:CONCEPT_TERM_DECLARATION_ID,occurrences:1,reason:'声明的 critical 不是 false'};
  const appliesTo=declaredText(candidate.value,'appliesTo'),version=declaredText(candidate.value,'declarationVersion'),termLineField=declaredField(candidate.value,'termLine'),separator=declaredText(candidate.value,'separator');
  if(appliesTo!=='Material.kind=definition')return {state:'unusable',id:CONCEPT_TERM_DECLARATION_ID,occurrences:1,reason:'声明的 appliesTo 未指明 Material.kind=definition'};
  if(version!=='1')return {state:'unusable',id:CONCEPT_TERM_DECLARATION_ID,occurrences:1,reason:'声明的 declarationVersion 不是 1'};
  if(!termLineField||termLineField.kind!=='number'||termLineField.value!==1)return {state:'unusable',id:CONCEPT_TERM_DECLARATION_ID,occurrences:1,reason:'声明的 termLine 不是数字 1'};
  if(separator!=='\n')return {state:'unusable',id:CONCEPT_TERM_DECLARATION_ID,occurrences:1,reason:'声明的 separator 不是换行符'};
  return {state:'declared',id:CONCEPT_TERM_DECLARATION_ID,occurrences:1,reason:null,termLine:termLineField.value,separator};
}
export function assetView(e,file,expiresAt) {
  const rows=nodes(e),asset=one(rows,'asset_declaration')||{},d=one(rows,'declaration')||{},scope=one(rows,'scope'),attributions=one(rows,'attribution'),cohesion=one(rows,'cohesion');
  const attribution=(name)=>attributions?.state==='provided'?supplied(attributions.value.filter(a=>a.role===name),v=>list(v.map(a=>record([['主体',list(a.actor_ids.map(text))],['声明',text(a.statement)]])))):declaration(attributions);
  return {publicRead:true,scope:'asset',coordinates:coordinates(e),id:e.asset.asset_id,version:e.asset.asset_version,title:asset.title||e.asset.asset_id,titleOrigin:asset.title?'public.asset_declaration.title':'asset_id',summary:asset.summary||asset.description||'',creator:{state:asset.creator?'provided':'absent',label:asset.creator?.name||'未声明'},catalog:e.content.catalog.map(c=>({id:c.judgment_id,question:c.label,states:e.states})),file:{...file},actors:role(rows,'actor').map(n=>n.value),
    declarations:{scope:supplied(scope,scopeView),rightsHolders:attribution('rights_holder'),representationClaims:attribution('representative'),cohesion:supplied(cohesion,v=>record([['共同目的',text(v.purpose)],['共同管理',text(v.governance)],['主体关系',text(v.subject_relationship)],['投影闭合',text(v.projection_closure)],['权利相容性',text(v.rights_compatibility)]])),highestQuestion:declaration(d.highest_question),worldview:declaration(d.worldview),valueOrder:declaration(d.value_order),role:declaration(d.role,v=>record([['承担角色',declaration(v.acts_as).content],['不承担角色',declaration(v.does_not_act_as).content],['责任',declaration(v.responsibility).content]])),boundaries:declaration(d.boundaries)},
    license:asset.license?record([['许可标识',text(asset.license.identifier)],['许可地址（声明文本，未自动访问）',text(asset.license.uri||'未声明')]]):null,
    publicDetails:record([['说明',text(asset.description||'当前读取未提供')],['语言',text(asset.language||'当前读取未提供')],['访问方式声明（非当前授权）',text(asset.access||'当前读取未提供')],['风险声明',text(asset.content_risk||'当前读取未提供')],['扩展声明',extensionView(asset.extensions)],['来源确认状态',text(e.content.provenance.confirmation)],['来源声明',list(e.content.provenance.declarations.map(n=>n.role==='provenance'?record([['声明者',text(n.value.declarer_id)],['声明',text(n.value.statement)],['证据引用',text(n.value.evidence_ref||'未提供')]]):text('主体归属声明保留在权利人与代表关系栏目')))] ]),
    provenance:{state:e.content.provenance.confirmation,claims:role(e.content.provenance.declarations,'provenance').map(n=>n.value.statement)},readPermission:{state:e.states.read_permission,expiresAt:new Date(expiresAt).toISOString()},actionPermission:{state:'not_evaluated'},runtime:{state:'not-run',label:'仅阅读声明，未运行判断或外部评价'},budget:e.budget,missing:e.content.missing,
  };
}
function shapeView(s){if(s.kind==='scalar')return text(label(s.scalar_type));if(s.kind==='list')return record([['条目',shapeView(s.item_shape)],['最少',text(s.minimum)],['最多',text(s.maximum??'未设上界')]]);return record(s.fields.map(f=>[f.name,record([['必须',text(f.required)],['形态',shapeView(f.shape)]])]));}
function conditionView(c){if(c.kind==='interpreted')return {kind:c.kind,level:'解释型条件',statement:c.statement,details:text(c.statement)};const d=c.kind==='external_evaluator'?c.declaration:c;const operands=d.operands.map(o=>o.kind==='literal'?semanticValue(o.value):text('依赖引用：'+o.dependency_ref));return {kind:c.kind,level:c.kind==='external_evaluator'?'外部评价器条件（未执行）':'结构化条件（未执行）',statement:label(d.operator),operator:d.operator,operands,reading:record([['操作',text(label(d.operator))],['条件值',list(operands)]]),details:record([['操作',text(d.operator)],['条件值',list(operands)],...(c.evaluator?[['评价器',text(c.evaluator.term)]]:[])])};}
// Only the owned public Typed IR interpretation is projected. No carrier is decoded here.
export function staticPolicyView(interpretation){
  if(!interpretation)return null;
  if(interpretation.status!=='supported'||interpretation.contract_id!=='kdna.static-policy/1'||interpretation.contract_version!=='1.0.0')throw Error('public-static-policy-interpretation-unsupported');
  const rule=interpretation.rule,directions={'higher-first':'数值较高者优先','lower-first':'数值较低者优先'};
  if(rule.strategy.kind!=='priority'||!Object.hasOwn(directions,rule.strategy.direction))throw Error('public-static-policy-strategy-unsupported');
  const candidates=rule.candidates.map(c=>({key:c.key,title:c.title,meaning:c.meaning,resultType:term(c.result_type),value:semanticValue(c.value)})),byKey=new Map(candidates.map(c=>[c.key,c]));
  const candidate=key=>{const value=byKey.get(key);if(!value)throw Error('public-static-policy-candidate-unavailable');return value;};
  const entries=rule.entries.map(e=>{if(e.condition.kind!=='interpreted')throw Error('public-static-policy-condition-unsupported');return {key:e.key,priority:e.priority,condition:e.condition.statement,candidate:candidate(e.candidate_key)};});
  const fallback=rule.fallback.kind==='candidate'?{kind:'candidate',candidate:candidate(rule.fallback.candidate_key)}:rule.fallback.kind==='no_match'?{kind:'no_match',statement:rule.fallback.statement}:null;
  if(!fallback)throw Error('public-static-policy-fallback-unsupported');
  return {source:'public.static_policy',judgmentRef:interpretation.judgment_ref,definitionDigest:interpretation.definition_digest,ruleDigest:interpretation.rule_digest,outputContractRef:rule.output_contract_ref,strategy:{kind:'priority',direction:rule.strategy.direction,label:directions[rule.strategy.direction]},entries,candidates,fallback};
}
// Project only Core/Read's typed interpretation. Never decode component carriers here.
export function componentView(component,method,interpretation) {
  if(!interpretation)throw Error('public-component-interpretation-unavailable');
  if(!['supported','undeclared'].includes(interpretation.status))throw Error('public-component-interpretation-unsupported');
  const supported=interpretation.status==='supported',roles=method.bindings.filter(b=>b.component_ref===component.id).map(b=>b.role);
  const declaredBody={kind:'public-method',statement:component.statement,method:methodTerm(component.method),extension:component.method.extension?extensionView([component.method.extension]):null};
  const identity=record([['组件标识',text(component.id)],['方法标识',text(component.method.term)],['声明作用',list(roles.map(text))],['解释状态',text(stateLabel(interpretation.status))],['解释规范',text(interpretation.profile_id||'未声明')],['定义摘要',text(interpretation.definition_digest)],['正文摘要',text(interpretation.content_digest||'未声明')],['组件声明摘要',text(interpretation.component_declaration_digest||'未声明')],['绑定摘要',text(interpretation.bindings_digest||'未声明')],['采用提案摘要',text(interpretation.adoption_proposal_digest||'未声明')]]);
  return {id:component.id,title:supported?label(interpretation.component_type):methodTerm(component.method).label,
    statement:interpretation.statement_origin==='mechanical_content_representation'?'':component.statement,
    roles,interpretation:interpretation.status,state:'supplied',stateLabel:supported?(interpretation.body.items.length?'已提供组件正文':'已声明为空'):'已提供原文；未声明解释方式',
    contentDigest:interpretation.content_digest,profile:interpretation.profile_id,
    body:supported?{kind:'public-component',interpreted:structuredClone(interpretation.body),statement:component.statement,statementOrigin:interpretation.statement_origin,identity}:declaredBody,
    diagnostics:[],expansionId:null};
}
export function judgmentView(e,asset) {
  const rows=nodes(e),j=role(rows,'judgment').find(n=>n.value.id===e.content.selected.judgment_id)?.value;
  if(!j)throw Error('public-selection-body-unavailable');
  const methodRead=role(rows,'method').find(n=>n.owner_judgment_id===j.id)?.value;
  if(j.method&&!methodRead)throw Error('public-method-body-unavailable');
  const method=methodRead?.declaration;
  const components=(method?.components||[]).map(c=>componentView(c,method,methodRead.component_interpretations.find(i=>i.component_ref===c.id&&i.judgment_ref===j.id)));
  // Declared attribution only, never inferred from text: a SourceRef belongs to this judgment when a
  // SourceUse targets it, or targets one of this judgment's reasons, materials or method components.
  // Sources without such a use are asset-level and are rendered once for the page.
  const ownedReasonIds=new Set(role(rows,'reason').filter(n=>n.value.judgment_ref===j.id).map(n=>n.value.id)),ownedMaterialIds=new Set(j.material_refs||[]),ownedComponentIds=new Set((method?.components||[]).map(c=>c.id));
  const useTargetsThisJudgment=use=>use.target_kind==='judgment'?use.target_ref===j.id:use.target_kind==='reason'?ownedReasonIds.has(use.target_ref):use.target_kind==='material'?ownedMaterialIds.has(use.target_ref):use.target_kind==='method_component'?ownedComponentIds.has(use.target_ref):false;
  const sourceRow=n=>({publicRead:true,id:n.value.id,identity:text(n.value.identity),version:n.value.version,digest:n.value.digest,state:'supplied',body:null,expansionId:null});
  const useRow=n=>({...record([['来源',text(n.value.source_ref)],['用途',text(n.value.role)],['目标',text(n.value.target_ref)]]),id:n.value.id});
  const allSourceUses=role(rows,'source_use'),ownedSourceUses=allSourceUses.filter(n=>useTargetsThisJudgment(n.value)),ownedSourceIds=new Set(ownedSourceUses.map(n=>n.value.source_ref));
  const sources=role(rows,'source').filter(n=>ownedSourceIds.has(n.value.id)).map(sourceRow),sourcesUnattributed=role(rows,'source').filter(n=>!ownedSourceIds.has(n.value.id)).map(sourceRow);
  const sourceUses=ownedSourceUses.map(useRow),sourceUsesUnattributed=allSourceUses.filter(n=>!useTargetsThisJudgment(n.value)).map(useRow);
  const policy=staticPolicyView(role(rows,'static_policy').find(n=>n.owner_judgment_id===j.id)?.value);
  // Materials follow the same declared-ownership discipline as sources: owned through material_refs, and the
  // remainder is "this envelope carries a material this judgment does not own", so wholeView can yield the
  // asset-level complement (materials no judgment of this read references).
  const materials=role(rows,'material').filter(n=>(j.material_refs||[]).includes(n.value.id)).map(materialView),materialsUnattributed=role(rows,'material').filter(n=>!(j.material_refs||[]).includes(n.value.id)).map(materialView),formation=j.formation_rule?{statement:j.formation_rule.statement,conditions:j.formation_rule.conditions.map(conditionView),details:list(j.formation_rule.conditions.map(c=>conditionView(c).details)),...(policy?{policy}:{})}:null;
  const additional=[];
  if(j.extensions?.length)additional.push({label:'扩展声明原文',content:extensionView(j.extensions)});
  const termExtensions=[j.mode,j.nature,j.method?.method,j.result?.result_type,j.result_contract.form,...j.result_contract.allowed_result_types].flatMap(t=>t?.extension?[t.extension]:[]);if(termExtensions.length)additional.push({label:'类型与方法扩展（未解释）',content:extensionView(termExtensions)});
  // Every extension location this read exposes to the Reader, so a concept-term declaration that also appears
  // outside the asset-level position can be reported as unusable instead of silently winning.
  const extensionIds=[...(j.extensions||[]),...termExtensions].map(extension=>extension.id);
  const supplemental=rows.filter(n=>['dependency','resource','provenance','diagnostic'].includes(n.role));
  if(supplemental.length)additional.push({label:'依赖与读取闭包声明',content:list(supplemental.map(node=>nodeDetails(node)))});
  const related=role(rows,'judgment').filter(n=>n.value.id!==j.id);
  if(related.length)additional.push({label:'闭包内关联议题（不是当前议题）',content:list(related.map(n=>{const v=n.value;return record([['议题',text(v.id)],['问题',text(v.focus)],['主体',text(v.subject.statement)],['范围',scopeView(v.scope)],['结果',v.result?semanticValue(v.result.value):text('未提供结果')],['关联边界',declaration(v.boundaries).content],['关联例外',declaration(v.exceptions).content],['关联误用提醒',declaration(v.misuse).content],['关联理由',list(role(rows,'reason').filter(n=>n.value.judgment_ref===v.id).map(n=>text(n.value.statement)))],['形成规则',text(v.formation_rule?.statement||'未提供')],['条件',list((v.formation_rule?.conditions||[]).map(c=>conditionView(c).details))],['方法声明',list((v.method?.components||[]).map(c=>record([['方法',text(c.method.term)],['说明',text(c.statement)]])))],['明确关联材料',list(role(rows,'material').filter(m=>(v.material_refs||[]).includes(m.value.id)).map(m=>materialView(m).content))]]);} ))});
  if(method?.bindings.length)additional.push({label:'机制绑定',content:list(method.bindings.map(b=>record([['组成',text(b.component_ref)],['作用',text(b.role)],['目标',text(b.target_ref)]])))});
  for(const h of e.content.expansion_handles)sources.push({publicReadTarget:true,id:h.target,identity:text('可按本次许可展开的材料：'+h.target),expansionId:h.handle_id,state:'not-fetched'});
  if(e.content.references.length)additional.push({label:'官方读取引用',content:list(e.content.references.map(r=>record([['来源节点',text(r.source_node)],['目标节点',text(r.target_node)],['关联作用',text(r.role)],['必须',text(r.mandatory)]])))});
  // A relationship belongs to the judgments its participants name; relationships naming no judgment of this
  // read are asset-level. The participants remain the explicit attribution of every rendered relationship.
  const relationRow=r=>({id:r.id,owners:r.participants.map(p=>p.judgment_ref),roles:r.participants.map(p=>p.role.term),content:record([['关系',text(r.kind.term)],['说明',text(r.statement||'未声明')],['方向',text(r.direction)],['操作',text(r.operator.term)],['作用',text(r.effect.term)],['参与议题',list(r.participants.map(p=>text(p.judgment_ref+' · '+p.role.term)))]]),});
  // A relationship belongs to this judgment only when one of its participants is this judgment itself: matching
  // any participant of the read would make every judgment claim the whole asset's relationships again. The
  // remainder is exactly "this envelope carries a relationship this judgment does not own", so a relationship
  // carried only by a non-participant's envelope is owned by nobody and must survive at the asset level.
  // wholeView yields that complement by excluding every id some judgment owns and carries.
  const relations=e.content.relationships.filter(r=>r.participants.some(p=>p.judgment_ref===j.id)).map(relationRow),relationsUnattributed=e.content.relationships.filter(r=>!r.participants.some(p=>p.judgment_ref===j.id)).map(relationRow);
  // A refinement byte-identical to the asset-level scope narrows nothing; it is stated once for the page.
  const assetScopeValues=role(rows,'scope').filter(n=>!n.owner_judgment_id).map(n=>JSON.stringify(n.value));
  const refinementIsAssetScope=j.scope!==undefined&&assetScopeValues.includes(JSON.stringify(j.scope));
  // 归位, not deletion: this issue's own 判断理由 belong to this issue's view. They are appended to `additional`,
  // which the overview already renders inside its existing 「其他已声明内容」 disclosure, so no section, reading
  // order or default page length changes. Definitions and relationships stay asset-wide on the kernel page.
  if(role(rows,'reason').filter(n=>n.value.judgment_ref===j.id).length)additional.push({label:'本议题判断理由',content:list(role(rows,'reason').filter(n=>n.value.judgment_ref===j.id).map(n=>record([['类型',text(label(n.value.role))],['理由',text(n.value.statement)]])))});
  const resultContract=record([['回答形态',text(j.result_contract.form.term)],['内容形状',shapeView(j.result_contract.shape)],['最少',text(j.result_contract.minimum)],['最多',text(j.result_contract.maximum??'未设上界')],['允许回答类型',list(j.result_contract.allowed_result_types.map(t=>text(t.term)))]]);
  return {publicRead:true,id:j.id,question:j.focus,coordinates:coordinates(e),statement:j.result?.value.kind==='text'?j.result.value.value:formation?.statement||'',statementSource:j.result?.value.kind==='text'?'public.result.value':'public.formation_rule.statement',form:term(j.mode),answer:term(j.result?.result_type||j.result_contract.form),method:{...methodTerm(method?.method),state:method?'provided':'absent',declarationPresence:methodRead?structuredClone(methodRead.declaration_presence):null,componentCount:components.length,bindingCount:method?.bindings.length||0,interpretation:e.states.interpretation},nature:supplied(j.nature,v=>text(v.term)),components,bindings:method?.bindings||[],result:j.result?semanticValue(j.result.value):null,formation,additional,subject:{declaration:supplied(j.subject,v=>record([['主体说明',text(v.statement)],['主体引用',list(v.actor_ids.map(text))]])),actors:role(rows,'actor').filter(n=>j.subject.actor_ids.includes(n.value.id)).map(n=>n.value),overridden:false},scope:{asset:asset.declarations.scope,refinement:supplied(j.scope,scopeView),refinementIsAssetScope},boundaries:declaration(j.boundaries),exceptions:declaration(j.exceptions),misuse:declaration(j.misuse),reasons:role(rows,'reason').filter(n=>n.value.judgment_ref===j.id).map(n=>({id:n.value.id,label:label(n.value.role),statement:n.value.statement,content:record([['理由',text(n.value.statement)],['引用的组成',list(n.value.component_refs.map(text))]])})),relations,relationsUnattributed,sources,sourcesUnattributed,sourceUses,sourceUsesUnattributed,materialsUnattributed,extensionIds,materials,resultContract,criticalUnknown:list(e.content.missing.map(m=>text('当前供给缺失：'+m.field))),states:{basicReadability:e.states.core,interpretation:e.states.interpretation,disclosure:e.states.read_permission},omissions:e.omissions.map(o=>({targetId:o.target,reason:o.reason,criticality:'明确省略',field:o.field,expandable:o.expandable})),runtime:asset.runtime,budget:e.budget};
}
function nodeDetails(n){const v=n.value;
  if(n.role==='dependency')return record([['依赖',text(v.id)],['用途',text(v.purpose)],['消费议题',text(v.consumer_judgment_ref)],['生产方',text(v.producer.kind==='source'?v.producer.source_ref:v.producer.judgment_ref)],['输入作用',text(v.input_role)],['数据类型',text(v.data_type.term)],['必需',text(v.required)]]);
  if(n.role==='resource')return record([['资源引用',text(v.id)],['容器成员',text(v.entry)],['媒体类型',text(v.media_type)],['声明摘要',text(v.digest)],['正文状态',text('当前 Read 未披露资源字节')]]);
  if(n.role==='provenance')return record([['声明者',text(v.declarer_id)],['声明',text(v.statement)],['证据引用',text(v.evidence_ref||'未提供')]]);
  if(n.role==='diagnostic')return record([['诊断代码',text(v.code)],['阶段',text(v.stage)],['严重程度',text(v.severity)]]);
  if(n.role==='material')return materialView(n).content;
  if(n.role==='source')return record([['来源',text(v.id)],['身份声明',text(v.identity)],['版本',text(v.version||'未提供')],['摘要',text(v.digest||'未提供')]]);
  if(n.role==='reason')return record([['理由',text(v.statement)],['归属议题',text(v.judgment_ref)]]);
  if(n.role==='method'){
    const method=v.declaration,presence=v.declaration_presence;
    const components=method.components.map(c=>{
      const view=componentView(c,method,v.component_interpretations.find(i=>i.component_ref===c.id&&i.judgment_ref===n.owner_judgment_id));
      return record([['组件',text(view.title)],['正文',{kind:'component-body',componentId:view.id,roles:view.roles,body:view.body}]]);
    });
    return record([['归属议题',text(n.owner_judgment_id)],['方法标识',text(method.method.term)],['机制组成声明',text(presence.components_state==='declared'?(components.length?'已声明':'已声明为空'):'未声明')],['机制组成',list(components)],['机制绑定声明',text(presence.bindings_state==='declared'?(method.bindings.length?'已声明':'已声明为空'):'未声明')],['机制绑定',list(method.bindings.map(b=>record([['组成',text(b.component_ref)],['作用',text(b.role)],['目标',text(b.target_ref)]])))],...(method.method.extension?[['方法扩展声明',extensionView([method.method.extension])]]:[])]);
  }
  if(n.role==='result')return semanticValue(v.value);
  if(n.role==='formation_rule')return record([['规则声明',text(v.statement)],['条件',list(v.conditions.map(c=>conditionView(c).details))]]);
  return text('当前展开返回的其他声明保留在所属议题读取中。');
}
// Asset-level nodes belong to the page once. They are hoisted out of the per-judgment envelopes instead of
// being repeated inside every judgment; expandable dependency handles describe the read, not a judgment.
export function wholeView(e,judgments){
  // A node is asset-level only when no judgment claims it: every per-judgment remainder is filtered against
  // the ids the judgments do attribute.
  const hoist=(rows,excluded)=>{const seen=new Set();return rows.filter(row=>{if(excluded.has(row.id)||seen.has(row.id))return false;seen.add(row.id);return true;});};
  const attributedIds=field=>new Set(judgments.flatMap(j=>j[field].map(row=>row.id)));
  const attributedSourceIds=new Set(judgments.flatMap(j=>j.sources.filter(row=>row.publicReadTarget!==true).map(row=>row.id)));
  const assetSourceRows=hoist(judgments.flatMap(j=>j.sourcesUnattributed),attributedSourceIds);
  const assetSourceUses=hoist(judgments.flatMap(j=>j.sourceUsesUnattributed),attributedIds('sourceUses')),assetRelations=hoist(judgments.flatMap(j=>j.relationsUnattributed),attributedIds('relations'));
  const assetMaterials=hoist(judgments.flatMap(j=>j.materialsUnattributed),attributedIds('materials'));
  const perJudgment=judgments.map(j=>{const{sourcesUnattributed,sourceUsesUnattributed,relationsUnattributed,materialsUnattributed,extensionIds,...rest}=j;return {...rest,sources:j.sources.filter(row=>row.publicReadTarget!==true)};});
  // A dependency handle whose id already renders as an attributed or asset-level source must not add a second
  // rendering of that same node id.
  const renderedSourceIds=new Set([...attributedSourceIds,...assetSourceRows.map(row=>row.id)]);
  const handles=hoist(judgments.flatMap(j=>j.sources.filter(row=>row.publicReadTarget===true)),renderedSourceIds);
  // The kernel page owns asset-wide content per item, decoupled from the issue count: issues appear there only as
  // attribution. `definitions` and `relations` are the deduped, asset-wide item lists taken from every judgment
  // envelope (plus the asset-level remainders, so nothing carried by the read can be dropped), and each material
  // row carries the judgments that reference it so the page can render 用于：N 个议题 without parsing anything.
  const ownersOf=new Map();
  for(const j of judgments)for(const m of j.materials){const owners=ownersOf.get(m.id)||[];if(!owners.some(o=>o.id===j.id))owners.push({id:j.id,question:j.question});ownersOf.set(m.id,owners);}
  const withOwners=m=>({...m,ownerJudgmentIds:(ownersOf.get(m.id)||[]).map(o=>o.id),ownerQuestions:(ownersOf.get(m.id)||[]).map(o=>o.question)});
  const allMaterials=[...new Map([...assetMaterials,...judgments.flatMap(j=>j.materials)].map(m=>[m.id,m])).values()].map(withOwners);
  const allRelations=[...new Map([...assetRelations,...judgments.flatMap(j=>j.relations)].map(r=>[r.id,r])).values()];
  // Concept-term declaration: read from the asset-level extension position only; duplicates anywhere else the
  // Reader reads extensions make it unusable, and the reading state says so instead of guessing a term.
  const assetDeclaration=(e?.content?.declarations||[]).find(node=>node.role==='asset_declaration');
  const declared=conceptTermDeclaration(assetDeclaration?.value?.extensions);
  const otherLocations=judgments.flatMap(j=>j.extensionIds||[]).filter(id=>id===CONCEPT_TERM_DECLARATION_ID).length;
  const conceptTerm=declared.state==='declared'&&otherLocations?{...declared,state:'unusable',reason:`同一标识还在 Judgment.extensions / TermRef.extension 中出现 ${otherLocations} 次`}:otherLocations&&declared.state==='absent'?{...declared,state:'unusable',reason:`标识只出现在 Judgment.extensions / TermRef.extension（${otherLocations} 次），未在 Payload.extensions 声明`}:declared;
  return {publicRead:true,judgments:perJudgment,assetSources:[...assetSourceRows,...handles],assetSourceUses,assetRelations,assetMaterials:assetMaterials.map(withOwners),definitions:allMaterials.filter(m=>m.kind==='definition'),relations:allRelations,conceptTerm,materials:judgments.flatMap(j=>j.materials).filter((m,i,a)=>a.findIndex(x=>x.id===m.id)===i),examples:{state:'provided',label:'当前读取中没有明确示例材料。'},missing:e.content.missing};
}
export function expansionView(e,asset){
  const rows=nodes(e),j=judgmentView(e,asset);
  return {kind:'public-material',content:record([
    ['本次展开所属议题',text(j.question)],['核心声明',text(j.statement)],
    ['主体',j.subject.declaration.content],['范围',j.scope.refinement.content],
    ['边界',j.boundaries.content],['例外',j.exceptions.content],['误用提醒',j.misuse.content],
    ['结果契约',j.resultContract],['结果',j.result||text('未提供结果')],
    ['形成规则',text(j.formation?.statement||'未提供')],['条件',j.formation?.details||text('未提供')],
    ['扩展闭包的明确内容',list(rows.filter(n=>['dependency','resource','provenance','diagnostic','material','source','reason','method','result','formation_rule'].includes(n.role)).map(nodeDetails))],
    ...j.additional.map(item=>[item.label,item.content]),
  ])};
}
