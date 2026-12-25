import {label, stateLabel} from './labels.mjs';
import {semanticValue, componentView} from './read-view-model.mjs';

// This is a display projection of the current public Read envelope. It neither
// decodes an asset nor obtains bodies from authoring files or saved examples.
const rows = value => Array.isArray(value) ? value : [];
const copy = value => value === undefined ? undefined : structuredClone(value);
const text = value => ({kind:'text', text:String(value ?? '')});
const list = items => ({kind:'list', items, empty:'已声明为空'});
const record = entries => ({kind:'record', rows:entries.map(([name,value]) => ({label:name,value}))});
const unique = values => [...new Set(values)];
const targetKey = target => target && typeof target.kind === 'string' && typeof target.id === 'string' ? JSON.stringify([target.kind,target.id]) : null;
const refId = ref => typeof ref === 'string' ? ref : ref?.id;
const declaredTerms = Object.freeze({conclusion:'结论', guidance:'指导', interpretation:'解释', calculation:'计算', illustrative:'构造示例', expected:'预期结果', observed:'观察结果',disposition:'处置说明',partial:'部分结果',ordinary:'一般风险',elevated:'较高风险',high_consequence:'可能产生重大后果',unknown:'尚不明确'});
const displayTerm = value => typeof value === 'string' && Object.hasOwn(declaredTerms,value) ? declaredTerms[value] : label(value);
const term = value => {
  const name = typeof value === 'string' ? value : value?.term;
  return {term:name ?? null,label:name ? (value && typeof value === 'object' && Object.hasOwn(value,'extension') ? name : displayTerm(name)) : '当前读取未提供'};
};
// The same wire word names an answer meaning and a method in different dimensions.
// Only the native formation method is 解读; an extended identity keeps its own term.
const formationTerm = value => {
  const view = term(value),extended = value && typeof value === 'object' && Object.hasOwn(value,'extension');
  return view.term === 'interpretation' && !extended ? {...view,label:'解读'} : view;
};

// Unknown official fields remain inspectable under their declared names. This
// function does not derive prose, evaluate conditions, or treat a URL as a fetch.
function valueTree(value) {
  if(value === undefined) return text('当前读取未提供');
  if(value === null) return text('null');
  if(Array.isArray(value)) return list(value.map(valueTree));
  if(typeof value === 'object') return record(Object.entries(value).map(([key,item]) => [key,valueTree(item)]));
  return text(value);
}
function historyTree(history) {
  if(!history || typeof history !== 'object' || Array.isArray(history)) return valueTree(history);
  return record(Object.entries(history).map(([key,value]) => key === 'coverage'
    ? ['作者声明的历史覆盖',typeof value === 'string' ? text(stateLabel(value)) : valueTree(value)]
    : [key === 'statement' ? '说明' : key,valueTree(value)]));
}
function declaration(value, project=valueTree) {
  const state = value?.state ?? 'absent', supplied = state === 'provided', raw = value?.value;
  return {
    state, label:state === 'absent' ? '当前读取未提供此声明' : stateLabel(state),
    items:supplied && Array.isArray(raw) ? raw.filter(item => item && typeof item === 'object') : [],
    statements:supplied ? (typeof raw === 'string' ? [raw] : typeof raw?.statement === 'string' ? [raw.statement] : Array.isArray(raw) && raw.every(item => typeof item === 'string') ? raw : []) : [],
    content:supplied ? project(raw) : text(state === 'absent' ? '当前读取未提供此声明' : stateLabel(state)),
  };
}
const supplied = (value,project=valueTree) => value === undefined ? declaration() : declaration({state:'provided',value},project);
const scopeTree = scope => record([
  ['范围说明',valueTree(scope?.statement)],
  ...rows(scope?.dimensions).map(d => [d.name,semanticValue(d.value)]),
]);
function allNodes(envelope) {
  const found = new Map();
  for(const node of [...rows(envelope.content?.declarations),...rows(envelope.content?.closure)]) if(!found.has(node.id)) found.set(node.id,node);
  return [...found.values()];
}
const byRole = (nodes,role) => nodes.filter(node => node.role === role);
const assetDeclaration = nodes => byRole(nodes,'asset_declaration')[0]?.value;
function coordinates(envelope) {
  const scalar = value => typeof value === 'object' && value !== null ? JSON.stringify(value) : value;
  return Object.fromEntries(Object.entries({
    contract:scalar(envelope.contract), assetId:envelope.asset?.asset_id, assetVersion:envelope.asset?.asset_version,
    snapshotId:envelope.snapshot_id, A:envelope.digests?.A?.observed, C:envelope.digests?.C?.observed,
    E:envelope.digests?.E?.observed, receiptId:envelope.receipt?.receipt_id,
  }).filter(([,value]) => value !== undefined));
}
function readData(envelope,nodes) {
  return {nodes:copy(nodes),states:copy(envelope.states),assessment:copy(envelope.assessment),verification:copy(envelope.verification),
    selection:copy(envelope.content?.selected),asset:copy(envelope.asset),snapshotId:envelope.snapshot_id,
    receipt:copy(envelope.receipt),digests:copy(envelope.digests),tuple:copy(envelope.tuple),
    assetIndex:copy(rows(envelope.content?.asset_index)),assetCapability:copy(envelope.content?.asset_capability)};
}
function attributionView(attributions,role,actors) {
  if(attributions?.state !== 'provided') return declaration(attributions);
  const claims = rows(attributions.value).filter(claim => claim.role === role);
  if(!claims.length) return declaration();
  return supplied(claims,value => list(value.map(claim => record([
    ['主体',list(rows(claim.actor_ids).map(id => text(actors.find(actor => actor.id === id)?.name ?? id)))],
    ['声明',valueTree(claim.statement)],['完整归属声明',valueTree(claim)],
  ]))));
}
export function assetView(envelope,file={},expiresAt) {
  const nodes = allNodes(envelope), asset = assetDeclaration(nodes);
  if(!asset) throw Error('current-asset-declaration-unavailable');
  const actors = byRole(nodes,'actor').map(node => copy(node.value)), d = asset.declarations ?? {};
  const creators = asset.attributions?.state === 'provided' ? rows(asset.attributions.value).filter(claim => claim.role === 'creator') : [];
  const creatorIds = unique(creators.flatMap(claim => rows(claim.actor_ids)));
  const creatorNames = creatorIds.map(id => actors.find(actor => actor.id === id)?.name ?? id);
  const expires = typeof expiresAt === 'number' && Number.isFinite(expiresAt) ? new Date(expiresAt).toISOString() : null;
  const originalFile = {...file};
  if(ArrayBuffer.isView(originalFile.bytes)) originalFile.bytes = originalFile.bytes.byteLength;
  if(originalFile.bytes instanceof ArrayBuffer) originalFile.bytes = originalFile.bytes.byteLength;
  const data = {...readData(envelope,nodes),assetDeclaration:copy(asset),history:copy(asset.history),lineage:copy(asset.lineage),attributions:copy(asset.attributions)};
  const restrictions = assetRestrictions(context(envelope));
  return {
    publicRead:true,currentRead:true,line:'current',scope:'asset',id:envelope.asset?.asset_id ?? asset.asset_id,
    version:envelope.asset?.asset_version ?? asset.version,title:asset.title ?? asset.asset_id,
    titleOrigin:asset.title === undefined ? 'asset_id' : 'public.asset_declaration.title',summary:asset.summary ?? '',
    catalog:rows(envelope.content?.catalog).map(item => ({id:item.judgment_id,question:item.focus,states:copy(envelope.states),parentRef:item.parent_ref})),
    file:originalFile,actors,creator:{state:creators.length ? 'provided' : asset.attributions?.state === 'provided' ? 'absent' : asset.attributions?.state ?? 'absent',label:creatorNames.length ? creatorNames.join('、') : '当前读取未提供创建者',actorIds:creatorIds,claims:copy(creators)},
    declarations:{scope:supplied(asset.scope,scopeTree),highestQuestion:declaration(d.highest_question),worldview:declaration(),valueOrder:declaration(),
      role:declaration(),boundaries:restrictions.boundaries,exceptions:restrictions.exceptions,misuse:restrictions.misuse,cohesion:supplied(asset.cohesion),
      rightsHolders:attributionView(asset.attributions,'rights_holder',actors),representationClaims:attributionView(asset.attributions,'representative',actors)},
    metadata:{assetId:asset.asset_id,assetUid:asset.asset_uid,assetType:asset.asset_type,version:asset.version,judgmentVersion:asset.judgment_version,
      createdAt:asset.created_at,updatedAt:asset.updated_at,languages:copy(asset.languages),description:asset.description,keywords:copy(asset.keywords)},
    contentRisk:asset.content_risk === undefined ? {state:'absent',value:null,label:'未声明内容风险'} : {state:'provided',value:asset.content_risk,label:displayTerm(asset.content_risk)},
    license:asset.license === undefined ? null : valueTree(asset.license),history:historyTree(asset.history),lineage:valueTree(asset.lineage),
    assessment:valueTree(envelope.assessment),verification:valueTree(envelope.verification),states:copy(envelope.states),readStates:valueTree(envelope.states),coordinates:coordinates(envelope),
    provenance:{state:envelope.states?.confirmation,claims:byRole(nodes,'provenance').map(node => node.value.statement)},
    readPermission:{state:envelope.states?.read_permission,expiresAt:expires},actionPermission:{state:envelope.states?.action_authorization},
    runtime:{state:'not-run',label:'仅阅读文件声明，未运行判断或外部评价'},budget:copy(envelope.budget),missing:copy(rows(envelope.content?.missing)),
    publicDetails:record([['资产声明',valueTree(asset)],['读取状态',valueTree(envelope.states)],['来源声明',valueTree(envelope.content?.provenance)],['摘要与比较状态',valueTree(envelope.digests)]]),
    data,
  };
}
function context(envelope,asset) {
  const nodes = allNodes(envelope);
  const catalog = new Map([...rows(asset?.catalog).map(item => [item.id,item.question]),...rows(envelope.content?.catalog).map(item => [item.judgment_id,item.focus])]);
  const handles = rows(envelope.content?.expansion_handles), index = [...rows(envelope.content?.asset_index),...rows(asset?.data?.assetIndex)];
  return {envelope,asset,nodes,catalog,handles,index};
}
const handleFor = (ctx,target) => ctx.handles.find(handle => targetKey(handle.target) === targetKey(target));
const titleFor = (ctx,target) => ctx.index.find(item => targetKey(item.target) === targetKey(target))?.display_name ?? target.id;
function expansionRow(handle,ctx) {
  return {id:handle.target.id,target:copy(handle.target),title:titleFor(ctx,handle.target),expansionId:handle.handle_id,body:null,
    state:'not-fetched',anchor:copy(handle.anchor),origin:copy(handle.origin)};
}
function scopeView(appliesTo,ctx) {
  const kind = appliesTo?.kind ?? 'unprovided',judgmentIds = rows(appliesTo?.judgment_refs);
  const judgments = judgmentIds.map(id => ({id,question:ctx?.catalog?.get(id) ?? id}));
  const label = kind === 'asset' ? '整份资产' : kind === 'judgments' ? '仅指定判断' : '适用范围尚未读取';
  return {kind,label,judgments,data:copy(appliesTo),content:kind === 'judgments' ? list(judgments.map(row => text(row.question))) : text(label)};
}
function subjectView(subject,ctx) {
  const actorIds = rows(subject?.actor_ids),actors = byRole(ctx.nodes,'actor').filter(node => actorIds.includes(node.value.id)).map(node => copy(node.value));
  return {actorIds:copy(actorIds),actors,statement:subject?.statement ?? '',declaration:supplied(subject),
    content:record([['主体说明',valueTree(subject?.statement)],['具名主体',list(actorIds.map(id => text(actors.find(actor => actor.id === id)?.name ?? id)))]]),data:copy(subject)};
}
function localTarget(target,ctx) {
  return !target?.asset || ['asset_id','asset_version','judgment_version'].every(key =>
    typeof target.asset[key] === 'string' && target.asset[key] === ctx.envelope.asset?.[key]);
}
const nodeFor = (ctx,target,role) => localTarget(target,ctx) ? ctx.nodes.find(node => targetKey(node.target) === targetKey(target) && (!role || node.role === role)) : null;
function referenceView(target,ctx) {
  const node = nodeFor(ctx,target),handle = localTarget(target,ctx) ? handleFor(ctx,target) : null;
  return {id:target.id,target:copy(target),title:localTarget(target,ctx) ? titleFor(ctx,target) : target.id,
    state:node ? 'supplied' : handle ? 'not-fetched' : localTarget(target,ctx) ? 'unavailable' : 'external-not-read',expansionId:handle?.handle_id ?? null};
}
function materialView(node,ctx) {
  const value = node.value;
  return {id:value.id,kind:value.kind,statement:value.statement ?? '',term:value.term ?? null,resourceRef:value.resource_ref ?? null,
    aliases:copy(rows(value.aliases)),distinctions:copy(rows(value.distinctions)),appliesTo:copy(value.applies_to),scope:scopeView(value.applies_to,ctx),
    sourceRefs:copy(rows(value.source_refs)),ownerJudgmentIds:copy(rows(value.applies_to?.judgment_refs)),data:copy(value),
    content:record([['材料类别',text(displayTerm(value.kind))],...(value.term === undefined ? [] : [['词名',text(value.term)]]),
      ...(value.statement === undefined ? [] : [['明确声明',text(value.statement)]]),['适用范围',scopeView(value.applies_to,ctx).content],
      ...(rows(value.aliases).length ? [['别名',list(value.aliases.map(text))]] : []),...(rows(value.distinctions).length ? [['概念辨析',list(value.distinctions.map(text))]] : []),
      ...(value.resource_ref === undefined ? [] : [['资源引用（附件尚未读取）',text(value.resource_ref)]]),['来源引用',valueTree(value.source_refs)],['完整材料声明',valueTree(value)]])};
}
function sourceView(node) {
  const value = node.value;
  return {publicRead:true,id:value.id,identity:valueTree(value.identity),version:value.version,digest:value.digest,state:'supplied',body:null,expansionId:null,data:copy(value)};
}
function sourceUseView(node,ctx) {
  const value = node.value,target = {kind:value.target_kind === 'method_component' ? 'component' : value.target_kind,id:value.target_ref};
  const source = ctx ? nodeFor(ctx,{kind:'source',id:value.source_ref},'source') : null;
  const targetTitle = ctx ? titleFor(ctx,target) : value.target_ref,targetNode = ctx ? nodeFor(ctx,target) : null;
  const targetStatement = typeof targetNode?.value?.statement === 'string' ? targetNode.value.statement : null;
  const content = record([['来源',source ? valueTree(source.value.identity) : text(value.source_ref)],['用途',text(displayTerm(value.role))],['使用处',text(targetStatement ?? targetTitle)],['完整引用声明',valueTree(value)]]);
  return {...content,id:value.id,sourceRef:value.source_ref,source:source ? sourceView(source) : null,targetKind:value.target_kind,targetRef:value.target_ref,
    usedBy:{target,title:targetTitle,statement:targetStatement},role:value.role,content,data:copy(value)};
}
function conditionView(node) {
  const value = node.value, expression = value.expression;
  if(!expression) throw Error('current-condition-expression-unavailable');
  const details = record([['条件声明',valueTree(expression)],['归属',valueTree(value.owner_ref)],['条件标识',text(value.id)]]);
  return {id:value.id,kind:expression.kind,statement:typeof expression.statement === 'string' ? expression.statement : '',
    level:expression.kind === 'interpreted' ? '解释型条件（未评价）' : `${displayTerm(expression.kind)}（未评价）`,
    details,reading:valueTree(expression),data:copy(value)};
}
function sharedDeclarationView(node,ctx) {
  const value = node.value,subject = subjectView(value.subject,ctx),scope = scopeView(value.applies_to,ctx);
  const statements = value.kind === 'role' ? [] : copy(rows(value.value));
  const role = value.kind === 'role' ? {actsAs:declaration(value.value?.acts_as),doesNotActAs:declaration(value.value?.does_not_act_as),responsibility:declaration(value.value?.responsibility)} : null;
  const meaning = value.kind === 'worldview' ? '共同认识' : value.kind === 'value_order' ? '取舍优先序' : value.kind === 'role' ? '角色责任' : value.kind;
  return {id:value.id,kind:value.kind,subject,appliesTo:copy(value.applies_to),scope,statements,role,data:copy(value),
    content:record([['声明类别',text(meaning)],['声明主体',subject.content],['适用范围',scope.content],
      ...(role ? [['承担的角色',role.actsAs.content],['不承担的角色',role.doesNotActAs.content],['责任说明',role.responsibility.content]] : [[meaning,list(statements.map(text))]]),
      ['完整共享声明',valueTree(value)]])};
}
function boundaryView(node,ctx,{withExceptions=true}={}) {
  const value = node.value,scope = scopeView(value.applies_to,ctx),actor = nodeFor(ctx,{kind:'actor',id:value.declared_by},'actor');
  const authorizedExceptions = withExceptions ? rows(value.exception_refs).map(id => nodeFor(ctx,{kind:'exception',id},'exception')).filter(Boolean).map(item => exceptionView(item,ctx)) : [];
  return {...copy(value),target:copy(node.target),owner:copy(node.owner),appliesTo:copy(value.applies_to),scope,activation:copy(node.activation),
    declaredBy:{id:value.declared_by,name:actor?.value.name ?? value.declared_by},exceptionRefs:copy(rows(value.exception_refs)),authorizedExceptions,
    content:record([['限制说明',text(value.statement)],['作用',text(displayTerm(value.effect))],['适用范围',scope.content],['声明人',text(actor?.value.name ?? value.declared_by)],
      ['生效方式',text(node.activation?.kind === 'always' ? '常驻限制' : node.activation?.kind === 'exception' ? '仅在具名例外成立时适用；当前尚未评价' : '当前读取未提供')],
      ['具名例外',valueTree(value.exception_refs)],['完整限制声明',valueTree(value)]]),data:copy(value)};
}
function exceptionView(node,ctx) {
  const value = node.value,scope = scopeView(value.applies_to,ctx),target = nodeFor(ctx,{kind:'boundary',id:value.boundary_ref},'boundary');
  const conditionNode = nodeFor(ctx,value.when,'condition'),condition = conditionNode ? conditionView(conditionNode) : null;
  const replacementNode = value.effect?.kind === 'replace_limit' ? nodeFor(ctx,{kind:'boundary',id:value.effect.replacement.id},'boundary') : null;
  const replacement = replacementNode ? boundaryView(replacementNode,ctx,{withExceptions:false}) : null;
  const targetBoundary = target ? boundaryView(target,ctx,{withExceptions:false}) : null;
  return {...copy(value),target:copy(node.target),owner:copy(node.owner),appliesTo:copy(value.applies_to),scope,targetBoundary,condition,replacement,evaluation:'not-evaluated',
    content:record([['例外说明',text(value.statement)],['改变哪条限制',text(targetBoundary?.statement ?? value.boundary_ref)],
      ['适用范围',scope.content],['何时可以适用',condition?.reading ?? text('条件正文尚未读取')],
      ['作用',text(value.effect?.kind === 'waive' ? '豁免目标限制；其他限制继续适用' : value.effect?.kind === 'replace_limit' ? '以指定限制替代目标；其他限制继续适用' : '当前读取未提供')],
      ...(value.effect?.kind === 'replace_limit' ? [['替代限制',replacement?.content ?? text('替代限制正文尚未读取')]] : []),
      ['条件评价',text('当前尚未评价；不能据此认定例外已经生效')],['完整例外声明',valueTree(value)]]),data:copy(value)};
}
function misuseView(node) {
  return {...copy(node.value),target:copy(node.target),owner:copy(node.owner),content:record([['误用提醒',text(node.value.statement)],['完整误用声明',valueTree(node.value)]]),data:copy(node.value)};
}
function assetRestrictions(ctx) {
  const assetNode = byRole(ctx.nodes,'asset_declaration')[0],sameOwner = owner => targetKey(owner) === targetKey(assetNode?.target);
  const index = deduplicate(rows(ctx.envelope.content?.asset_index),row => targetKey(row.target)),completeIndex = ctx.envelope.mode === 'whole_asset';
  const descriptors = kind => index.filter(row => row.target.kind === kind && sameOwner(row.owner));
  const available = kind => byRole(ctx.nodes,kind).filter(node => sameOwner(node.owner));
  const boundaryNodes = available('boundary'),boundaryRows = boundaryNodes.filter(node => node.value.applies_to?.kind === 'asset' && node.activation?.kind !== 'exception').map(node => boundaryView(node,ctx));
  const boundaryState = declaration(assetNode?.value.declarations?.boundaries),deferredBoundaries = descriptors('boundary').filter(row => !nodeFor(ctx,row.target,'boundary')).length;
  const boundaries = {...boundaryState,representation:'declaration',items:boundaryRows,deferredCount:deferredBoundaries,
    bodyState:boundaryState.state !== 'provided' ? 'not-applicable' : deferredBoundaries || !boundaryNodes.length ? 'not-fetched' : 'supplied',
    content:boundaryState.state !== 'provided' ? boundaryState.content : boundaryRows.length ? list(boundaryRows.map(row => row.content)) : text(deferredBoundaries || !boundaryNodes.length ? '限制正文尚未完整读取' : '已读取的限制仅适用于指定判断')};
  function collection(kind,project,globalOnly) {
    const nodes = available(kind),items = nodes.filter(node => !globalOnly || node.value.applies_to?.kind === 'asset').map(node => project(node,ctx));
    const deferredCount = descriptors(kind).filter(row => !nodeFor(ctx,row.target,kind)).length;
    const state = items.length ? 'provided' : deferredCount ? 'deferred' : completeIndex ? 'empty' : 'unavailable';
    const label = state === 'provided' ? '已提供' : state === 'deferred' ? '正文与适用范围尚未完整读取' : state === 'empty' ? '没有全局条目' : '本次读取未完整提供此集合';
    return {state,label,representation:'collection',items,deferredCount,bodyState:deferredCount ? 'not-fetched' : completeIndex ? 'supplied' : 'unavailable',content:items.length ? list(items.map(row => row.content)) : text(label)};
  }
  const exceptions = collection('exception',exceptionView,true),misuse = collection('misuse',misuseView,false);
  const conditions = deduplicate([...exceptions.items,...boundaryRows.flatMap(row => row.authorizedExceptions)].map(row => row.condition).filter(Boolean));
  return {boundaries,exceptions,misuse,conditions};
}
function revisionView(node,ctx) {
  const value = node.value,actors = rows(value.actor_refs).map(id => nodeFor(ctx,{kind:'actor',id},'actor')?.value ?? {id});
  const affected = rows(value.affected_refs).map(target => referenceView(target,ctx));
  return {id:value.id,version:value.version,judgmentVersion:value.judgment_version,at:value.at,summary:value.summary,affected,previous:copy(value.previous),actors:copy(actors),data:copy(value),
    content:record([['版本',text(value.version)],['判断版本',text(value.judgment_version)],['声明时间',text(value.at)],['修订说明',text(value.summary)],
      ['涉及内容',list(affected.map(row => text(row.title)))],['修订主体',list(actors.map(actor => text(actor.name ?? actor.id)))],
      ...(value.previous ? [['上一条修订',valueTree(value.previous)]] : []),['完整修订声明',valueTree(value)]])};
}
function resourceView(node) {
  const value = node.value;
  return {id:value.id,entry:value.entry,digest:value.digest,mediaType:value.media_type,attachmentState:'not-read',data:copy(value),
    content:record([['文件条目',text(value.entry)],['媒体类型',text(value.media_type)],['声明摘要',text(value.digest)],['附件内容',text('这里只读取了资源声明，附件内容尚未读取')],['完整资源声明',valueTree(value)]])};
}
function componentsOf(node) {
  const method = node.value.method;
  if(!method) return [];
  return rows(method.components).map(component => {
    const interpreted = rows(node.method_interpretation?.component_interpretations).find(row => row.component_ref === component.id && row.judgment_ref === node.value.id);
    const declaredRoles = unique([component.role,...rows(method.bindings).filter(binding => binding.component_ref === component.id).map(binding => binding.role)].filter(value => typeof value === 'string'));
    let view;
    if(interpreted && ['supported','undeclared'].includes(interpreted.status)) {
      view = componentView(component,{...method,bindings:rows(method.bindings)},interpreted);
      if(view.body?.kind === 'public-method') view = {...view,body:{...view.body,method:formationTerm(component.method)}};
    }
    else view = {id:component.id,statement:component.statement ?? '',state:'supplied',stateLabel:'已提供方法声明',interpretation:interpreted?.status ?? null,
      body:{kind:'public-method',statement:component.statement ?? '',method:formationTerm(component.method),extension:component.method?.extension ? valueTree(component.method.extension) : null},diagnostics:[],expansionId:null};
    return {...view,title:component.role ?? formationTerm(component.method).label,roles:declaredRoles,data:copy(component)};
  });
}
function dependencyView(node,ctx) {
  const value = node.value,target = {kind:'dependency',id:value.id},handle = handleFor(ctx,target);
  const producerId = value.producer?.judgment_ref,consumerId = value.consumer_judgment_ref;
  const producer = producerId ? ctx.catalog.get(producerId) ?? producerId : value.producer?.source_ref;
  const consumer = ctx.catalog.get(consumerId) ?? consumerId;
  const content = record([['用途',valueTree(value.purpose)],['提供方',valueTree(producer)],['使用问题',valueTree(consumer)],
    ['读取要求',text(value.required === true ? '必要上下文' : value.required === false ? '按需上下文' : '当前读取未提供')],['完整依赖声明',valueTree(value)]]);
  return {id:value.id,target,title:producer && consumer ? `${producer} → ${consumer}` : value.id,statement:value.purpose,
    required:value.required,producerJudgmentId:producerId,consumerJudgmentId:consumerId,ownerJudgmentIds:[producerId,consumerId].filter(Boolean),
    content,body:null,expansionId:handle?.handle_id ?? null,state:handle ? 'not-fetched' : 'declared',data:copy(value)};
}
function resultContractView(target,ctx) {
  const node = nodeFor(ctx,target,'result_contract');
  if(!node)return {...referenceView(target,ctx),state:localTarget(target,ctx) ? 'not-fetched' : 'external-not-read',content:text('结果合同正文尚未读取')};
  const value = node.value;
  return {id:value.id,target:copy(target),state:'supplied',data:copy(value),
    content:record([['结果形态',valueTree(value.form)],['结构',valueTree(value.shape)],['最少数量',valueTree(value.minimum)],['最多数量',valueTree(value.maximum)],['允许的结果类型',valueTree(value.allowed_result_types)],['完整结果合同',valueTree(value)]])};
}
function exampleResultView(value,ctx,allResults) {
  const base = {id:value.id,kind:value.kind,label:displayTerm(value.kind),target:{kind:'example_result',id:value.id},data:copy(value)};
  if(value.kind === 'expected' || value.kind === 'observed') {
    const contract = resultContractView(value.contract_ref,ctx),comparison = value.comparison_ref && localTarget(value.comparison_ref,ctx)
      ? allResults.find(row => row.id === value.comparison_ref.id && row.kind === 'expected') ?? nodeFor(ctx,value.comparison_ref,'example_result')?.value : null;
    return {...base,value:semanticValue(value.value),contract,comparisonRef:copy(value.comparison_ref),comparison:comparison ? copy(comparison) : null,
      content:record([['类别',text(base.label)],['内容',semanticValue(value.value)],
        ...(value.comparison_ref ? [['对照的预期',comparison?.kind === 'expected' ? semanticValue(comparison.value) : text('对应预期结果尚未读取')]] : []),
        ['结果合同',contract.content],['完整结果声明',valueTree(value)]])};
  }
  if(value.kind === 'disposition')return {...base,statement:value.statement,content:record([['类别',text(base.label)],['处置说明',text(value.statement)],['完整结果声明',valueTree(value)]])};
  if(value.kind === 'partial') {
    const outcome = value.outcome,itemContract = resultContractView(outcome.item_contract_ref,ctx);
    const confirmed = rows(outcome.confirmed).map(item => ({producer:copy(item.producer),entryRefs:copy(item.entry_refs),value:semanticValue(item.value),data:copy(item)}));
    const pending = rows(outcome.pending).map(target => referenceView(target,ctx));
    return {...base,observationKind:value.observation_kind,statement:outcome.statement,policyRef:copy(outcome.policy_ref),confirmed,pending,itemContract,
      content:record([['类别',text('部分结果')],['结果性质',text(displayTerm(value.observation_kind))],['部分结果说明',text(outcome.statement)],
        ['此声明已给出的条目',list(confirmed.map(item => record([['产生者',valueTree(item.producer)],['条目',valueTree(item.entryRefs)],['内容',item.value]])))],
        ['尚待确定的条目',list(pending.map(item => text(item.title)))],['采用的规则',valueTree(outcome.policy_ref)],['条目结果合同',itemContract.content],['完整结果声明',valueTree(value)]])};
  }
  return {...base,content:valueTree(value)};
}
function exampleView(node,ctx) {
  const value = node.value,target = {kind:'example',id:value.id};
  const resultNodes = byRole(ctx.nodes,'example_result').filter(result => result.owner?.kind === 'example' && result.owner.id === value.id);
  const results = [...new Map([...rows(value.results),...resultNodes.map(result => result.value)].map(result => [result.id,result])).values()];
  const materialIds = new Set(rows(value.material_refs).filter(ref => localTarget(ref,ctx)).map(refId)),sourceIds = new Set(rows(value.source_refs).filter(ref => localTarget(ref,ctx)).map(refId));
  const materials = byRole(ctx.nodes,'material').filter(item => materialIds.has(item.value.id)).map(item => materialView(item,ctx));
  const sources = byRole(ctx.nodes,'source').filter(item => sourceIds.has(item.value.id)).map(sourceView);
  const inputs = rows(value.input_refs).map(target => referenceView(target,ctx)),resultEntries = results.map(result => exampleResultView(result,ctx,results));
  const adoptions = rows(value.adopted_judgments).map(ref => ({judgmentId:ref.judgment_id,local:ref.kind === 'local',asset:copy(ref.kind === 'local' ? ctx.envelope.asset : ref.asset),
    question:ref.kind === 'local' ? ctx.catalog.get(ref.judgment_id) ?? ref.judgment_id : ref.judgment_id,data:copy(ref)}));
  const adoptedJudgments = list(adoptions.map(row => record([['判断',text(row.question)],['资产身份',valueTree(row.asset)],...(row.local ? [] : [['外部判断正文',text('未读取外部判断；这里只保留作者采用的固定版本引用')]])])));
  const content = record([['示例名称',valueTree(value.title)],['示例类别',text(displayTerm(value.kind))],['情境与假设',valueTree(value.context)],
    ['示例输入',list(inputs.map(input => text(input.title)))],['应用说明',valueTree(value.application)],['关联判断',adoptedJudgments],
    ['结果声明',list(resultEntries.map(result => result.content))],
    ['已读取的示例材料',list(materials.map(material => material.content))],['已读取的来源身份',list(sources.map(source => source.identity))],['完整示例声明',valueTree(value)]]);
  const body = {kind:'public-current-expansion',target,content};
  return {id:value.id,target,title:value.title ?? value.id,kind:value.kind,context:value.context,application:value.application,results:copy(results),
    inputRefs:copy(rows(value.input_refs)),inputs,adoptedJudgments:copy(rows(value.adopted_judgments)),adoptions,resultEntries,
    materials,sources,content,body,expansionId:null,state:'supplied',data:copy(value)};
}
function exampleRows(ctx) {
  const loaded = byRole(ctx.nodes,'example').map(node => exampleView(node,ctx)),known = new Set(loaded.map(item => targetKey(item.target)));
  return [...loaded,...ctx.handles.filter(handle => handle.target.kind === 'example' && !known.has(targetKey(handle.target))).map(handle => expansionRow(handle,ctx))];
}
function relationRows(ctx) {
  return rows(ctx.envelope.content?.relationships).map(value => {
    const participants = rows(value.participants), owners = unique(participants.map(participant => participant.judgment_ref).filter(Boolean));
    return {id:value.id,owners,roles:participants.map(participant => typeof participant.role === 'string' ? participant.role : participant.role?.term).filter(Boolean),
      content:record([['关系',valueTree(value.kind)],['说明',valueTree(value.statement)],['参与议题',valueTree(value.participants)],['完整关系声明',valueTree(value)]]),data:copy(value)};
  });
}
function coreExpressionText(value) {
  const expression = value.core_expression;
  if(expression?.kind === 'authored' && typeof expression.statement === 'string' && /\S/.test(expression.statement)) {
    return {statement:expression.statement,statementSource:'public.core_expression.statement'};
  }
  if(expression?.kind === 'result_text' && value.form === 'conclusion' && value.result?.value?.kind === 'text' && typeof value.result.value.value === 'string') {
    return {statement:value.result.value.value,statementSource:'public.result.value.value'};
  }
  // A missing body is a failed projection, never permission to summarize other
  // fields or to turn the first sentence of a result into a second headline.
  throw Error('current-core-expression-body-unavailable');
}
function judgmentExceptionCondition(item,judgmentId,ctx) {
  const when = item?.when;
  const whenId = typeof when === 'string' ? when : when?.id;
  if(!whenId) return null;
  if(when && typeof when === 'object') {
    if(when.kind && when.kind !== 'condition') return null;
    if(!localTarget(when,ctx)) return null;
  }
  const matches = byRole(ctx.nodes,'condition').filter(node =>
    (targetKey(node.target) === targetKey({kind:'condition',id:whenId}) || node.value?.id === whenId)
    && (
      (item.id && node.value?.owner_ref?.kind === 'exception' && node.value.owner_ref.id === item.id)
      || (node.value?.owner_ref?.kind === 'judgment' && node.value.owner_ref.id === judgmentId)
    )
  );
  if(matches.length !== 1 || !matches[0].value?.expression) return null;
  return conditionView(matches[0]);
}
function judgmentBoundaryLookup(boundaryId,boundaryItems,ctx) {
  if(typeof boundaryId !== 'string' || !boundaryId) return null;
  const boundaryNode = nodeFor(ctx,{kind:'boundary',id:boundaryId},'boundary');
  if(boundaryNode) return boundaryView(boundaryNode,ctx,{withExceptions:false});
  const local = boundaryItems.find(row => row?.id === boundaryId);
  if(local) {
    return {
      ...copy(local),
      scope:scopeView(local.applies_to,ctx),
      content:record([['限制说明',text(local.statement)],['完整限制声明',valueTree(local)]]),
      data:copy(local),
    };
  }
  const assetBoundary = rows(ctx.asset?.declarations?.boundaries?.items).find(row => row?.id === boundaryId);
  return assetBoundary ? copy(assetBoundary) : null;
}
function judgmentReplacementLookup(effect,ctx) {
  if(effect?.kind !== 'replace_limit') return null;
  const raw = effect.replacement;
  if(!raw || typeof raw !== 'object') return null;
  if(typeof raw.id === 'string' && raw.id) {
    const replacementNode = nodeFor(ctx,{kind:'boundary',id:raw.id},'boundary');
    if(replacementNode) return boundaryView(replacementNode,ctx,{withExceptions:false});
  }
  if(typeof raw.statement === 'string' && /\S/.test(raw.statement)) {
    return {
      ...copy(raw),
      scope:scopeView(raw.applies_to,ctx),
      content:record([['限制说明',text(raw.statement)],['完整限制声明',valueTree(raw)]]),
      data:copy(raw),
    };
  }
  return null;
}
function judgmentExceptionView(item,value,ctx,boundaryItems) {
  const scope = scopeView(item.applies_to,ctx);
  const targetBoundary = judgmentBoundaryLookup(item.boundary_ref,boundaryItems,ctx);
  const condition = judgmentExceptionCondition(item,value.id,ctx);
  const effectKind = typeof item.effect === 'string' ? item.effect : item.effect?.kind;
  const replacement = effectKind === 'replace_limit' ? judgmentReplacementLookup(item.effect,ctx) : null;
  const unlinkedReasons = [];
  if(!condition) unlinkedReasons.push('condition');
  if(!targetBoundary) unlinkedReasons.push('boundary');
  if(effectKind === 'replace_limit' && !replacement) unlinkedReasons.push('replacement');
  const unlinked = unlinkedReasons.length > 0;
  return {
    ...copy(item),
    scope,
    targetBoundary,
    condition,
    replacement,
    evaluation:'not-evaluated',
    unlinked,
    unlinkedReasons,
    content:record([
      ['例外说明',text(item.statement)],
      ['改变哪条限制',text(targetBoundary?.statement ?? item.boundary_ref)],
      ['适用范围',scope.content],
      ['何时可以适用',condition?.reading ?? text('条件正文尚未读取')],
      ['作用',text(effectKind === 'waive' ? '豁免目标限制；其他限制继续适用' : effectKind === 'replace_limit' ? '以指定限制替代目标；其他限制继续适用' : '当前读取未提供')],
      ...(effectKind === 'replace_limit' ? [['替代限制',replacement?.content ?? text('替代限制正文尚未读取')]] : []),
      ['条件评价',text('当前尚未评价；不能据此认定例外已经生效')],
      ['完整例外声明',valueTree(item)],
    ]),
    data:copy(item),
  };
}
function projectJudgment(node,ctx,{includeNodes=true,searchOnly=false}={}) {
  const value = node.value,nodes = ctx.nodes,method = value.method,components = componentsOf(node);
  const qualifications = rows(value.core_expression?.qualification_refs),conditionIds = new Set(qualifications.filter(ref => ref.kind === 'condition').map(ref => ref.id));
  const conditionNodes = byRole(nodes,'condition').filter(item => conditionIds.has(item.value.id) || (item.value.owner_ref?.kind === 'judgment' && item.value.owner_ref.id === value.id));
  for(const id of conditionIds) if(!conditionNodes.some(item => item.value.id === id)) throw Error('current-condition-body-unavailable');
  const conditions = conditionNodes.map(conditionView);
  const reasonIds = new Set(rows(value.reason_refs).map(refId)),materialIds = new Set(rows(value.material_refs).map(refId)),componentIds = new Set(components.map(component => component.id));
  const reasonNodes = byRole(nodes,'reason').filter(item => reasonIds.has(item.value.id) || item.value.judgment_ref === value.id);
  if(searchOnly) {
    const {statement} = coreExpressionText(value);
    return {id:value.id,question:value.focus,statement,conditions,
      reasons:reasonNodes.map(item => ({statement:item.value.statement})),
      scope:{refinement:supplied(value.scope,scopeTree)},boundaries:declaration(value.boundaries),
      exceptions:declaration(value.exceptions),misuse:declaration(value.misuse),components,
      result:value.result ? semanticValue(value.result.value) : null,
      resultRepeatsStatement:value.result?.value?.kind === 'text' && value.result.value.value === statement};
  }
  for(const reason of reasonNodes) reasonIds.add(reason.value.id);
  const materialNodes = byRole(nodes,'material').filter(item => materialIds.has(item.value.id) || rows(item.value.applies_to?.judgment_refs).includes(value.id));
  for(const material of materialNodes) materialIds.add(material.value.id);
  const ownsUse = use => use.target_kind === 'judgment' ? use.target_ref === value.id : use.target_kind === 'reason' ? reasonIds.has(use.target_ref) : use.target_kind === 'material' ? materialIds.has(use.target_ref) : use.target_kind === 'method_component' ? componentIds.has(use.target_ref) : false;
  const uses = byRole(nodes,'source_use'),ownedUses = uses.filter(item => ownsUse(item.value)),sourceIds = new Set(ownedUses.map(item => item.value.source_ref));
  const sources = byRole(nodes,'source'),relations = relationRows(ctx),assetScope = ctx.asset?.data?.assetDeclaration?.scope;
  const reasons = reasonNodes.map(item => ({id:item.value.id,label:displayTerm(item.value.role),statement:item.value.statement,
    content:record([['理由',valueTree(item.value.statement)],['理由作用',valueTree(item.value.role)],['完整理由声明',valueTree(item.value)]]),data:copy(item.value)}));
  const dependencies = byRole(nodes,'dependency').filter(item => item.value.consumer_judgment_ref === value.id || item.value.producer?.judgment_ref === value.id).map(item => dependencyView(item,ctx));
  const examples = exampleRows(ctx).filter(example => example.data
    ? rows(example.data.adopted_judgments).some(ref => ref.kind === 'local' && ref.judgment_id === value.id)
    : rows(ctx.envelope.content?.selected?.judgment_ids).includes(value.id));
  const additional = [];
  if(reasons.length) additional.push({label:'本议题判断理由',content:list(reasons.map(reason => reason.content))});
  if(rows(value.extensions).length) additional.push({label:'扩展声明原文',content:valueTree(value.extensions)});
  if(qualifications.length) additional.push({label:'核心表达的限定引用',content:valueTree(qualifications)});
  if(dependencies.length) additional.push({label:'明确依赖',content:list(dependencies.map(dependency => dependency.content))});
  const boundaries = declaration(value.boundaries);
  const rawExceptions = declaration(value.exceptions);
  const exceptionItems = rawExceptions.items.map(item => judgmentExceptionView(item,value,ctx,boundaries.items));
  const exceptions = rawExceptions.state === 'provided'
    ? {
        ...rawExceptions,
        items:exceptionItems,
        unlinked:exceptionItems.some(item => item.unlinked),
        unlinkedItems:exceptionItems.filter(item => item.unlinked).map(item => item.id ?? null),
        content:exceptionItems.length ? list(exceptionItems.map(item => item.content)) : rawExceptions.content,
      }
    : {...rawExceptions,unlinked:false,unlinkedItems:[]};
  const {statement,statementSource} = coreExpressionText(value);
  return {
    publicRead:true,currentRead:true,line:'current',id:value.id,question:value.focus,focus:value.focus,parentRef:value.parent_ref,
    statement,statementSource,coreExpression:valueTree(value.core_expression),qualificationRefs:copy(qualifications),
    form:term(value.form),declaredForm:{state:value.form === undefined ? 'absent' : 'provided',...term(value.form)},answer:term(value.answer_kind),
    method:{...formationTerm(method?.method),state:method ? 'provided' : 'absent',declarationPresence:copy(node.method_interpretation?.declaration_presence) ?? null,
      componentCount:components.length,bindingCount:rows(method?.bindings).length,interpretation:ctx.envelope.states?.interpretation},
    components,bindings:copy(rows(method?.bindings)),conditions,
    formation:conditions.length ? {kind:'qualifications',statement:'',conditions,details:list(conditions.map(condition => condition.details))} : null,
    result:value.result ? semanticValue(value.result.value) : null,resultRepeatsStatement:value.result?.value?.kind === 'text' && value.result.value.value === statement,
    resultContract:valueTree(value.result_contract),nature:supplied(value.nature),additional,
    subject:{declaration:supplied(value.subject),actors:byRole(nodes,'actor').filter(item => rows(value.subject?.actor_ids).includes(item.value.id)).map(item => copy(item.value)),overridden:false},
    scope:{asset:ctx.asset?.declarations?.scope,refinement:supplied(value.scope,scopeTree),refinementIsAssetScope:assetScope !== undefined && JSON.stringify(value.scope) === JSON.stringify(assetScope)},
    boundaries,exceptions,misuse:declaration(value.misuse),reasons,
    sharedDeclarations:byRole(nodes,'shared_declaration').filter(item => item.value.applies_to?.kind === 'asset' ||
      item.value.applies_to?.kind === 'judgments' && rows(item.value.applies_to.judgment_refs).includes(value.id)).map(item => assetEntryView(item,ctx)),
    materials:materialNodes.map(item => materialView(item,ctx)),materialsUnattributed:byRole(nodes,'material').filter(item => !materialIds.has(item.value.id)).map(item => materialView(item,ctx)),
    sources:sources.filter(item => sourceIds.has(item.value.id)).map(sourceView),sourcesUnattributed:sources.filter(item => !sourceIds.has(item.value.id)).map(sourceView),
    sourceUses:ownedUses.map(item => sourceUseView(item,ctx)),sourceUsesUnattributed:uses.filter(item => !ownsUse(item.value)).map(item => sourceUseView(item,ctx)),
    relations:relations.filter(relation => relation.owners.includes(value.id)),relationsUnattributed:relations.filter(relation => !relation.owners.includes(value.id)),
    dependencies,examples,expansions:ctx.handles.map(handle => expansionRow(handle,ctx)),
    states:{...copy(ctx.envelope.states),basicReadability:ctx.envelope.states?.core,disclosure:ctx.envelope.states?.read_permission},
    criticalUnknown:list(rows(ctx.envelope.content?.missing).map(valueTree)),missing:copy(rows(ctx.envelope.content?.missing)),
    omissions:rows(ctx.envelope.omissions).map(item => ({target:copy(item.target),targetId:refId(item.target),targetKind:item.target?.kind,
      state:item.state,reason:item.reason,...(Object.hasOwn(item,'criticality') ? {criticality:item.criticality} : {}),field:item.field,expandable:item.expandable,expansionId:item.handle_id})),
    runtime:ctx.asset.runtime,budget:copy(ctx.envelope.budget),coordinates:coordinates(ctx.envelope),
    data:{judgment:copy(value),methodInterpretation:copy(node.method_interpretation),...(includeNodes ? {nodes:copy(nodes)} : {}),states:copy(ctx.envelope.states)},
  };
}
export function searchJudgmentViews(envelope,asset) {
  const ctx = context(envelope,asset);
  return rows(envelope.content?.selected?.judgment_ids).flatMap(id => {
    const node = byRole(ctx.nodes,'judgment').find(item => item.value.id === id);
    return node ? [projectJudgment(node,ctx,{searchOnly:true})] : [];
  });
}
export function judgmentView(envelope,asset) {
  const ctx = context(envelope,asset),selected = rows(envelope.content?.selected?.judgment_ids);
  if(!selected.length) throw Error('current-selection-unavailable');
  const node = byRole(ctx.nodes,'judgment').find(item => item.value.id === selected[0]);
  if(!node) throw Error('current-selection-body-unavailable');
  const view = projectJudgment(node,ctx);
  return {...view,selectedJudgmentIds:copy(selected),relatedJudgments:byRole(ctx.nodes,'judgment').filter(item => item.value.id !== view.id).map(item => projectJudgment(item,ctx,{includeNodes:false}))};
}
function deduplicate(items,key=item => item.id) {
  const found = new Map();
  for(const item of items) {
    const id = key(item),previous = found.get(id);
    if(!previous) found.set(id,item);
    else {
      const preferred = item.body && !previous.body ? item : previous;
      found.set(id,{...preferred,ownerJudgmentIds:unique([...rows(previous.ownerJudgmentIds),...rows(item.ownerJudgmentIds)])});
    }
  }
  return [...found.values()];
}
function assetEntryView(node,ctx) {
  let view;
  if(node.role === 'material')view = materialView(node,ctx);
  else if(node.role === 'shared_declaration')view = sharedDeclarationView(node,ctx);
  else if(node.role === 'source_use')view = sourceUseView(node,ctx);
  else if(node.role === 'revision')view = revisionView(node,ctx);
  else if(node.role === 'resource')view = resourceView(node);
  else if(node.role === 'boundary')view = boundaryView(node,ctx);
  else if(node.role === 'exception')view = exceptionView(node,ctx);
  else if(node.role === 'misuse')view = misuseView(node);
  else if(node.role === 'example')view = exampleView(node,ctx);
  else if(node.role === 'result_contract')view = {...resultContractView(node.target,ctx),id:node.value.id};
  else if(node.role === 'example_result')view = exampleResultView(node.value,ctx,byRole(ctx.nodes,'example_result').map(item => item.value));
  else if(node.role === 'source')view = {...sourceView(node),content:record([['来源身份',valueTree(node.value.identity)],
    ...(node.value.version === undefined ? [] : [['版本',valueTree(node.value.version)]]),
    ...(node.value.digest === undefined ? [] : [['声明摘要',valueTree(node.value.digest)]]),['完整来源声明',valueTree(node.value)]])};
  else view = {id:node.target.id,content:valueTree(node.value),data:copy(node.value)};
  return {...view,id:node.target.id,target:copy(node.target),owner:copy(node.owner),title:view.title ?? titleFor(ctx,node.target),state:'supplied',bodyDelivery:'inline',expansionId:null,
    body:{kind:'public-current-expansion',target:copy(node.target),content:view.content},data:copy(node.value)};
}
function indexedEntries(ctx,kind) {
  const descriptors = deduplicate(rows(ctx.envelope.content?.asset_index).filter(row => row.target.kind === kind),row => targetKey(row.target));
  const entries = descriptors.map(descriptor => {
    const node = nodeFor(ctx,descriptor.target);
    if(node)return {...assetEntryView(node,ctx),indexData:copy(descriptor)};
    const handle = ctx.handles.find(row => row.handle_id === descriptor.handle_id && targetKey(row.target) === targetKey(descriptor.target));
    return {id:descriptor.target.id,target:copy(descriptor.target),owner:copy(descriptor.owner),title:descriptor.display_name,
      state:handle ? 'not-fetched' : 'unavailable',bodyDelivery:descriptor.body_delivery,expansionId:handle?.handle_id ?? null,body:null,
      ...(handle ? {anchor:copy(handle.anchor),origin:copy(handle.origin)} : {}),indexData:copy(descriptor)};
  });
  const known = new Set(entries.map(row => targetKey(row.target)));
  for(const node of ctx.nodes)if(node.target?.kind === kind && !known.has(targetKey(node.target)))entries.push(assetEntryView(node,ctx));
  return entries;
}
export function wholeView(envelope) {
  const nodes = allNodes(envelope),asset = assetView(envelope,{}),ctx = context(envelope,asset);
  // An index describes available targets, not their body or semantic scope.
  // In particular owner=asset must never stand in for value.applies_to=asset.
  const index = deduplicate(rows(envelope.content?.asset_index),row => targetKey(row.target));
  const indexed = kind => index.filter(row => row.target.kind === kind);
  const indexedExpansion = descriptor => {
    const handle = ctx.handles.find(item => item.handle_id === descriptor.handle_id && targetKey(item.target) === targetKey(descriptor.target));
    return handle ? {...expansionRow(handle,ctx),bodyDelivery:descriptor.body_delivery} : null;
  };
  const loadedSources = byRole(nodes,'source').map(sourceView),sourceIds = new Set(loadedSources.map(row => row.id));
  const sources = deduplicate([...loadedSources,...indexed('source').filter(row => !sourceIds.has(row.target.id)).map(descriptor => ({
    publicRead:true,currentRead:true,id:descriptor.target.id,target:copy(descriptor.target),identity:null,state:'not-fetched',body:null,
    expansionId:null,bodyDelivery:descriptor.body_delivery,...indexedExpansion(descriptor),
  }))]);
  const sourceUses = deduplicate(byRole(nodes,'source_use').map(node => sourceUseView(node,ctx)));
  const materials = deduplicate(byRole(nodes,'material').map(node => materialView(node,ctx)));
  const relations = deduplicate(relationRows(ctx));
  const examples = deduplicate(exampleRows(ctx),row => targetKey(row.target));
  const dependencies = deduplicate(byRole(nodes,'dependency').map(node => dependencyView(node,ctx)),row => targetKey(row.target));
  const assetMaterials = materials.filter(material => material.data?.applies_to?.kind === 'asset');
  const materialEntries = indexedEntries(ctx,'material'),sharedDeclarations = indexedEntries(ctx,'shared_declaration'),sourceUseEntries = indexedEntries(ctx,'source_use');
  const foundationRefs = copy(rows(asset.data.assetDeclaration.kernel?.foundation_refs));
  const foundationEntries = foundationRefs.map(target => localTarget(target,ctx) ? materialEntries.find(row => targetKey(row.target) === targetKey(target)) ?? referenceView(target,ctx) : referenceView(target,ctx));
  return {publicRead:true,currentRead:true,line:'current',judgments:[],sources,sourceUses,materials,examples,dependencies,
    assetSources:[],assetSourceUses:[],assetMaterials,definitions:assetMaterials.filter(material => material.kind === 'definition'),
    materialEntries,sharedDeclarations,sourceUseEntries,revisions:indexedEntries(ctx,'revision'),resources:indexedEntries(ctx,'resource'),
    foundationRefs,foundationEntries,restrictions:assetRestrictions(ctx),
    relations,assetRelations:relations,
    indexSummary:{sources:indexed('source').length,sourceUses:indexed('source_use').length,
      deferredMaterials:indexed('material').filter(row => row.body_delivery === 'deferred').length,
      deferredSharedDeclarations:indexed('shared_declaration').filter(row => row.body_delivery === 'deferred').length},
    expansions:ctx.handles.map(handle => expansionRow(handle,ctx)),
    states:copy(envelope.states),missing:copy(rows(envelope.content?.missing)),data:{...readData(envelope,nodes),assetDeclaration:copy(assetDeclaration(nodes))}};
}
function judgmentContent(view) {
  return record([['问题',text(view.question)],['核心判断',text(view.statement)],['判断形态',text(view.form.label)],['回答类型',text(view.answer.label)],
    ['判断主体',view.subject.declaration.content],['范围',view.scope.refinement.content],['条件',list(view.conditions.map(condition => condition.details))],
    ['边界',view.boundaries.content],['例外',view.exceptions.content],['误用提醒',view.misuse.content],
    ['形成方法',text(view.method.label)],['方法组成',list(view.components.map(component => record([['声明作用',valueTree(component.roles)],['原文',text(component.statement)],['完整组件声明',valueTree(component.data)]])))],
    ['判断理由',list(view.reasons.map(reason => reason.content))],['判断材料',list(view.materials.map(material => material.content))],
    ['来源身份',list(view.sources.map(source => record([['来源',text(source.id)],['身份声明',source.identity],['摘要',valueTree(source.digest)]])))],
    ['来源用途',list(view.sourceUses.map(use => use.content))],['结果声明',view.result ?? text('当前读取未提供')],['结果契约',view.resultContract]]);
}
export function expansionView(envelope,asset,optionalTarget) {
  const ctx = context(envelope,asset),target = optionalTarget?.target ?? optionalTarget ?? null;
  const node = targetKey(target) ? ctx.nodes.find(item => targetKey(item.target) === targetKey(target)) : null;
  const examples = exampleRows(ctx),dependencies = byRole(ctx.nodes,'dependency').map(item => dependencyView(item,ctx));
  const assetEntry = node ? assetEntryView(node,ctx) : null;
  let content;
  if(node?.role === 'example') content = assetEntry.content;
  else if(node?.role === 'dependency') {
    const dependency = dependencyView(node,ctx),producerId = node.value.producer?.judgment_ref;
    const producer = producerId ? byRole(ctx.nodes,'judgment').find(item => item.value.id === producerId) : null;
    content = record([['依赖声明',dependency.content],...(producer ? [['已读取的提供方判断',judgmentContent(projectJudgment(producer,ctx,{includeNodes:false}))]] : [])]);
  } else if(node?.role === 'judgment') content = judgmentContent(projectJudgment(node,ctx,{includeNodes:false}));
  else if(node) content = assetEntry.content;
  else throw Error('current-expansion-target-body-unavailable');
  // `content` contains this target and its declared context, never an unrelated
  // selected judgment's entire closure. The issuing handle remains a Host concern.
  return {kind:'public-current-expansion',target:copy(target),content,entries:[content],assetEntry,examples,dependencies,
    states:copy(envelope.states),coordinates:coordinates(envelope),data:readData(envelope,ctx.nodes)};
}
