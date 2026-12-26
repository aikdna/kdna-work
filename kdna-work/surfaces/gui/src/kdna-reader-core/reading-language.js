import {labels} from './labels.mjs';
import {label,roleLabel,ASCII_METHOD_ROLES} from './labels-i18n.mjs';
import {t,getLanguage,uiCount} from './i18n.mjs';
export const E=(value='')=>String(value).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'",'&#039;');
export function externalUrl(value){try{const url=new URL(value);return ['https:','http:'].includes(url.protocol)&&!url.username&&!url.password?url.href:null;}catch{return null;}}
export const sentence=value=>{const text=String(value??'').trim();if(!text)return '';return /[.!?。！？]$/.test(text)?text:text+(getLanguage()==='en'?'.':'。');};
export function formatCreatorLabel(asset,{language='zh',t:tr=v=>v}={}){
  const creator=asset?.creator;
  if(!creator)return tr('当前读取未提供创建者');
  if(creator.label==='当前读取未提供创建者')return tr('当前读取未提供创建者');
  const ids=Array.isArray(creator.actorIds)?creator.actorIds:[];
  const actors=Array.isArray(asset?.actors)?asset.actors:[];
  if(ids.length&&actors.length){
    const names=ids.map(id=>actors.find(a=>a.id===id)?.name??id).filter(Boolean);
    if(names.length)return names.join(language==='en'?', ':'、');
  }
  const label=String(creator.label||'');
  if(language==='en'&&label.includes('、')&&actors.length){
    const byName=actors.map(a=>a?.name).filter(Boolean);
    if(byName.length&&label.split('、').every(part=>byName.includes(part)))return label.split('、').join(', ');
  }
  return label||tr('当前读取未提供创建者');
}
const ROLE_NAMES=new Set(['个人感受','体验说明','偏好变化','经验要点','参考经历','适用情形','例外情况','观察依据','判定口径','观察限制','识别特征','类别定义','匹配办法','易混淆情况','判断标准','对照办法','归结办法','底线要求','候选方案','比较因素','取舍原则','不可兼得之处','优先变化','判断前提','推导关系','关键假设','候选范围','排除条件','保留办法','特殊情况处理','待解释现象','原因关系','候选原因','区分依据','反向情况','输入与含义','计算关系','计算假设','取值边界','误差说明','起点条件','变化假设','演变关系','情景分叉','转折信号','所用材料','材料与判断的联系','反向材料','材料取舍','解读对象','解释关系','相关语境','理解线索','替代解读','调整目标','反馈信号','调整办法','停止条件','冲突处理','参照对象','对应关系','借用办法','关键差异','不可迁移之处','方法说明','判断依据','作用关系','补充说明','适用限制']);
const ASCII_ROLE_SET=new Set(Object.keys(ASCII_METHOD_ROLES));
const ROLE_FIELD_LABELS=new Set(['声明作用','理由作用']);
const SENTINEL_TEXTS=new Set(['当前读取未提供','当前读取未提供此声明','当前读取未提供创建者','已声明为空','本次读取未提供','未声明','未提供','没有内联正文','未提供结果','未设上界','当前 Read 未披露资源字节','已提供组件正文','已提供原文；未声明解释方式','本次文件读取许可','判断规则保持静态展示，未运行','仅阅读声明，未运行判断或外部评价','仅阅读文件声明，未运行判断或外部评价','未读取外部判断；这里只保留作者采用的固定版本引用','对应预期结果尚未读取','条件正文尚未读取','替代限制正文尚未读取','当前尚未评价；不能据此认定例外已经生效','这里只读取了资源声明，附件内容尚未读取','适用范围尚未读取','限制正文尚未完整读取','已读取的限制仅适用于指定判断','正文与适用范围尚未完整读取','没有全局条目','本次读取未完整提供此集合']);
const AUTHORED_ROW_LABELS=new Set(['明确声明','范围说明','说明','理由','来源身份','词名','别名','概念辨析','示例名称','情境与假设','应用说明','对照的预期','部分结果说明','判断','外部判断正文','statement','purpose','identity','name','title','question','summary','description','keywords']);
const PROTOCOL_TEXT_LABELS=new Set([...ROLE_NAMES,...Object.values(labels),...SENTINEL_TEXTS,'结论','指导','解释','解读','计算','构造示例','预期结果','观察结果','观测结果','实际观察','处置','处置说明','部分结果','示例材料','判断基础材料','定义材料','背景材料','共同认识','取舍优先序','角色责任','整份资产','仅指定判断','常驻限制','仅在具名例外成立时适用；当前尚未评价','豁免目标限制；其他限制继续适用','以指定限制替代目标；其他限制继续适用','必要上下文','按需上下文','支持理由','校准理由','完整','部分','一般风险','较高风险','可能产生重大后果','尚不明确','支持关系','补充关系','限定关系','分歧关系','已提供方法声明','外部评价器条件（未执行）','结构化条件（未执行）','解释型条件（未评价）','结构化条件（未评价）','可执行条件（未评价）','结果合同','条目结果合同','完整结果合同','结果合同正文尚未读取','投影闭合','共同管理','共同目的','权利相容性','数值较高者优先','数值较低者优先']);
export const roleText=value=>typeof value==='string'&&(ROLE_NAMES.has(value)||ASCII_ROLE_SET.has(value))?roleLabel(value):value;
function nodeText(node,{authored=false,authoredRow=false,roleRow=false}={}){
  const v=node?.text;if(typeof v!=='string'||authored)return v;
  if(SENTINEL_TEXTS.has(v))return t(v);
  if(roleRow&&(ROLE_NAMES.has(v)||ASCII_ROLE_SET.has(v)))return roleLabel(v);
  if(!authoredRow&&PROTOCOL_TEXT_LABELS.has(v))return t(v);
  if(!authoredRow&&ASCII_ROLE_SET.has(v)&&!Object.hasOwn(labels,v))return roleLabel(v);
  return v;
}
export function tree(node,{authored=false,authoredRow=false,roleRow=false}={}){
  const rawAuthored=authored||node?.source==='public.semantic-value';
  if(!node)return `<p class="reading-note">${t('未声明')}</p>`;
  if(node.kind==='component-body')return expansionBody(node.body,{componentId:node.componentId,roles:node.roles});
  if(node.kind==='text'||node.kind==='state')return `<p class="reading-value">${E(node.kind==='state'&&!rawAuthored?t(node.text):nodeText(node,{authored:rawAuthored,authoredRow,roleRow}))}</p>`;
  if(node.kind==='list')return node.items.length?`<ul class="reading-bullets">${node.items.map(item=>`<li>${tree(item,{authored:rawAuthored,authoredRow,roleRow})}</li>`).join('')}</ul>`:`<p>${E(rawAuthored?node.empty:t(node.empty))}</p>`;
  return `<dl class="reading-facts semantic-fields">${node.rows.map(row=>`<div><dt>${E(rawAuthored?row.label:t(row.label))}</dt><dd>${tree(row.value,{authored:rawAuthored,authoredRow:AUTHORED_ROW_LABELS.has(row.label),roleRow:ROLE_FIELD_LABELS.has(row.label)})}</dd></div>`).join('')}</dl>`;
}
// Keep authored prose in the reading flow; the complete source declaration remains
// reachable in a disclosure without repeating its technical fields by default.
export function currentTree(node,{authored=false,authoredRow=false,roleRow=false}={}){
  const rawAuthored=authored||node?.source==='public.semantic-value';
  if(!node||node.kind==='text'||node.kind==='state')return tree(node,{authored:rawAuthored,authoredRow,roleRow});
  if(node.kind==='list')return node.items.length?`<ul class="reading-bullets">${node.items.map(item=>`<li>${currentTree(item,{authored:rawAuthored,authoredRow,roleRow})}</li>`).join('')}</ul>`:`<p>${E(rawAuthored?node.empty:t(node.empty))}</p>`;
  if(node.kind!=='record')return tree(node,{authored:rawAuthored,authoredRow,roleRow});
  const ordinary=node.rows.filter(row=>!(/^(完整|已读取的示例材料$|已读取的来源身份$)/.test(row.label)));
  return ordinary.length?`<dl class="reading-facts semantic-fields">${ordinary.map(row=>`<div><dt>${E(rawAuthored?row.label:t(row.label))}</dt><dd>${currentTree(row.value,{authored:rawAuthored,authoredRow:AUTHORED_ROW_LABELS.has(row.label),roleRow:ROLE_FIELD_LABELS.has(row.label)})}</dd></div>`).join('')}</dl>`:'';
}
// A lone 「范围说明」 row is the scope statement itself: the introducing heading
// already names the scope, so repeating the label would print it twice and squeeze
// the prose into a value column. Multi-row records keep every authored dimension.
export const scopeStatementView=content=>content?.kind==='record'&&content.rows.length===1&&content.rows[0].label==='范围说明'?content.rows[0].value:content;
export const para=value=>value?`<p>${E(value)}</p>`:'';
// The item effect is a heading under the label that introduces it; the level follows that label so a
// judgment-level declaration does not jump back above it.
export function declarationView(d,{effectLevel=5}={}){const content=d.items?.length?d.items.map(item=>`<article>${item.effect?`<h${effectLevel}>${E(label(item.effect))}</h${effectLevel}>`:''}${para(item.statement)}</article>`).join(''):d.statements?.length?d.statements.map(para).join(''):'';return `<div data-declaration-state="${E(d.state)}"><p class="reading-note">${E(t(d.label))}</p>${content}${d.state==='absent'?'':`<details class="reading-declaration-details"><summary>${t('查看完整声明')}</summary>${tree(d.content)}</details>`}</div>`;}
export function formationView(formation,{statementShown=false,technicalDetails=true}={}){
  const statement=statementShown?'':para(formation.statement);
  if(formation.policy)return statement+staticPolicyReadingView(formation.policy);
  const conditions=formation.conditions.map((condition,index)=>`<article class="branch-condition" data-condition-index="${index}"><h4 class="branch-condition-prefix">${formation.kind==='qualifications'?`${t('条件')} ${index+1}`:condition.kind==='interpreted'?t('如果'):t('条件')}</h4>${condition.kind==='interpreted'?para(condition.statement):`<div class="condition-declaration">${tree(condition.reading||condition.details)}</div>`}</article>`).join('');
  const details=technicalDetails&&formation.conditions.length?`<details class="branch-technical reading-disclosure"><summary>${t('查看条件详情')}</summary><div class="branch-technical-body">${formation.conditions.map((condition,index)=>`<section><h4>${t('条件')} ${index+1} · ${E(t(condition.level))}</h4>${tree(condition.details)}</section>`).join('')}</div></details>`:'';
  return `${statement}${conditions}${details}`;
}
function staticPolicyCandidate(candidate){return `<small>${t('候选结果 · 未执行')}</small><strong>${E(candidate.title)}</strong>${para(candidate.meaning)}<div class="branch-continuation"><small>${t('声明值')} · ${E(t(candidate.resultType.label))}</small>${tree(candidate.value)}</div>`;}
export function staticPolicyReadingView(policy){
  const rows=policy.entries.map(entry=>`<li class="branch-flow-row" data-static-policy-entry="${E(entry.key)}"><div class="branch-condition"><span class="branch-condition-level">${t('优先级')} ${E(entry.priority)} · ${t('如果')}</span>${para(entry.condition)}</div><div class="branch-path" aria-hidden="true"><i></i><small>→</small></div><div class="branch-target"><small>${t('那么')}</small>${staticPolicyCandidate(entry.candidate)}</div></li>`).join('');
  const fallback=policy.fallback.kind==='candidate'?staticPolicyCandidate(policy.fallback.candidate):`<strong>${t('不选择候选结果')}</strong>${para(policy.fallback.statement)}`;
  return `<header class="branch-panel-header"><p class="branch-policy"><span>${t('策略')}</span><strong>${t('按优先级取首个符合项')}</strong></p><p class="branch-policy-explanation">${E(sentence(t(policy.strategy.label)))}${getLanguage()==='en'?' ':''}${E(sentence(t('前面的条件须明确不成立，后面的符合项才可采用；前面未知或未评价时，不跳过。这里只展示声明，尚未评价或选择结果')))}</p></header><ol class="branch-flow-list" data-hit-policy="priority" data-priority-direction="${E(policy.strategy.direction)}">${rows}</ol><div class="branch-fallback" data-static-policy-fallback="${E(policy.fallback.kind)}"><div class="branch-fallback-condition"><span>${t('如果所有条件均明确不成立')}</span><small>${E(sentence(t('未知或未评价，不进入此后备规则')))}</small></div><div class="branch-path" aria-hidden="true"><i></i><small>→</small></div><div class="branch-target">${fallback}</div></div>`;
}
export function branchReadingHelp(runtime){return `<details class="judgment-info is-start" data-judgment-info><summary aria-label="${t('条件与结果的阅读说明')}"><span class="judgment-info-icon" aria-hidden="true">i</span></summary><div class="judgment-info-popover" role="note"><p>${E(sentence(t('这里展示文件声明的条件和结果，不表示条件已经成立。只有文件明确提供的对应关系，才能按“如果……那么……”阅读')))}</p><p>${E(sentence(t(runtime.label)))}</p></div></details>`;}

const judgmentLabelHelp={
  form:{title:'判断形态',attribute:'judgment-form',explanation:'说明这里直接给出答案，还是给出得到答案的办法。',terms:{
    conclusion:'作者已经直接给出对这个问题的答案。',
    rule:'作者给出得到答案的办法，包括标准、条件、方法或流程。',
  }},
  answer:{title:'回答类型',attribute:'answer-type',explanation:'说明这份判断回答哪一类问题；按答案的含义区分。',terms:{
    determination:'对事实、性质或结论是否成立作出明确判定。',
    classification:'说明对象属于哪一类别，以及归类的界限。',
    evaluation:'按明确尺度衡量对象的优劣、程度或质量。',
    status:'说明对象当前处于什么状态或阶段。',
    diagnosis:'识别问题症结、成因或失衡所在。',
    estimate:'在信息有限时给出有依据的量级或范围估计。',
    prediction:'根据已知条件推断未来可能出现的走向或结果。',
    applicability:'判断某项做法、规则或结论在特定情境下是否适用。',
    ranking:'按明确维度排出多个对象的先后或优劣次序。',
    selection:'在备选方案或对象中作出取舍与选定。',
    adjustment:'说明应当如何修正、校准或改变既有做法与参数。',
    interpretation:'回答对象是什么意思、应当怎样理解。',
    stance:'表达作者在价值、原则或方向上的明确取向与主张。',
    preference:'表达作者在可选项之间的个人倾向与审美取舍。',
    guidance:'说明为实现目标或作出判断，应当怎样做、按什么步骤处理。',
    composite:'由多类子回答共同组合而成的综合回答。',
    other:'文件声明的其他回答类别；具体含义见下方判断正文。',
  }},
  method:{title:'形成方式',attribute:'formation-method',explanation:'说明作者通过什么方式作出这份判断。下方机制呈现其中实际声明的依据与关系。',terms:{
    observation:'依据直接观察到的现象、事实或记录形成判断。',
    recognition:'依据关键特征辨识对象或情境的归属。',
    criteria_comparison:'按明确标准逐项对照衡量后得出判断。',
    tradeoff:'在相互制约的目标、代价与收益之间权衡取舍。',
    inference:'从明确前提出发，经由逻辑或情理推导得出判断。',
    elimination:'通过逐一排除不成立或不合适的选项来收敛答案。',
    causal_analysis:'梳理现象背后的因果链条、作用机制与区分依据。',
    calculation:'通过输入变量、模型或计算关系形成结果。展示这一方法，不表示阅读器已经执行计算。',
    simulation:'通过设定起点与演变假设推演不同情景的走向。展示这一方法，不表示阅读器已经执行推演。',
    evidence_analysis:'汇集、核对并权衡正反材料与证据以形成判断。',
    interpretation:'结合对象及其语境，说明它是什么意思，并给出可核对的解释依据。',
    feedback:'依据实施后的反馈信号持续校准和调整做法。',
    analogy:'借助结构相近的参照对象映射关系，并标明关键差异与边界。',
    feeling:'基于作者直接的个人感受、直觉与审美体验形成表达。',
    experience:'基于作者在过往实践与经历中积累的体会形成判断。',
    composite:'综合运用多种形成方式共同支撑这一判断。',
    other:'文件声明的其他形成方式；具体机制见下方组成说明。',
  }},
};
export function judgmentSummaryView(j){
  return `<dl class="judgment-summary" aria-label="${t('判断形态、回答类型与形成方式')}">${Object.entries(judgmentLabelHelp).map(([key,help],index)=>{
    const value=j[key],title=t(help.title),native=key==='method'?!j.data?.judgment?.method?.method?.extension:key==='form'?!j.data?.judgment?.form?.extension:!j.data?.judgment?.answer_kind?.extension;
    const explanation=native&&help.terms[value.term]?t(help.terms[value.term]):null;
    const explainLabel=t('解释{title}',{title});
    return `<div data-${help.attribute}><dt><span>${E(title)}</span><details class="judgment-info judgment-label-info ${index===2?'is-end':'is-start'}" data-judgment-info><summary aria-label="${E(explainLabel)}" title="${E(explainLabel)}"><span class="judgment-info-icon" aria-hidden="true">i</span></summary><div class="judgment-info-popover" role="note"><p>${E(t(help.explanation))}</p><p><strong>${E(t(value.label))}</strong>${t('：')}${E(explanation||t('这是文件声明的类别；当前没有可用的标准释义。'))}</p></div></details></dt><dd><strong>${E(t(value.label))}</strong></dd></div>`;
  }).join('')}</dl>`;
}


export function supplyStatusView(j,stateLabel,{headingLevel=4}={}){
  const stateRows=[[t('文件校验状态'),j.states?.basicReadability],[t('内容解析状态'),j.states?.interpretation],[t('内容可读状态'),j.states?.disclosure]];
  if(j.method?.declarationPresence){const presence=j.method.declarationPresence;const describe=(state,count)=>state==='declared'?(count?t('已声明（{count}项）',{count}):t('已声明为空')):state==='undeclared'?t('未声明'):t('当前读取未提供状态');stateRows.push([t('机制组成声明'),describe(presence.components_state,j.method.componentCount)],[t('机制绑定声明'),describe(presence.bindings_state,j.method.bindingCount)]);}
  const paren=text=>getLanguage()==='en'?` (${text})`:`（${text}）`;
  const omissions=j.omissions.length?`<h4>${t('尚未展开的内容')}</h4><ul>${j.omissions.map(o=>`<li>${E(roleText(j.components.find(c=>c.id===o.targetId)?.title||o.targetId))}${t('：')}${E(stateLabel(o.reason))}${o.criticality?paren(E(stateLabel(o.criticality))):''}${o.field?` · ${t('字段')}${t('：')}${E(o.field)} · ${o.expandable?t('可按本次许可展开'):t('此次不可展开')}`:''}</li>`).join('')}</ul>`:`<p>${E(sentence(t('全部内容均已载入')))}</p>`;
  const diagnostics=j.components.filter(c=>c.diagnostics?.length).map(c=>`<h4>${E(roleText(c.title))} · ${t('组件提示')}</h4><ul>${c.diagnostics.map(code=>`<li><code>${E(code)}</code></li>`).join('')}</ul>`).join('');
  const level=Number.isInteger(headingLevel)&&headingLevel>=2&&headingLevel<=6?headingLevel:4;
  const details=(omissions+diagnostics).replaceAll('<h4>',`<h${level}>`).replaceAll('</h4>',`</h${level}>`);
  return `<details class="reading-disclosure" data-supply-status><summary>${t('读取状态与技术详情')}</summary><dl class="reading-facts">${stateRows.map(([k,v])=>`<div><dt>${E(k)}</dt><dd>${E(stateLabel(v))}</dd></div>`).join('')}</dl>${details}${diagnostics?'':`<p>${E(sentence(t('组件状态正常')))}</p>`}<p>${E(sentence(t('已展开的内容会在本次阅读中保留')))}</p></details>`;
}
function componentItemName(items,key){const item=items.find(row=>row.key===key);if(!item)return E(key);return E(item.title)+(items.filter(row=>row.title===item.title).length>1?` · <code>${E(key)}</code>`:'');}
function componentItemKeys(items){return items.length?`<details class="mechanism-technical"><summary>${t('查看条目标识')}</summary><ul>${items.map(item=>`<li>${E(item.title)} · <code>${E(item.key)}</code></li>`).join('')}</ul></details>`:'';}

// A judgment is read through its expression, actual mechanism, and qualifications.
// These helpers consume the official projection; they do not invent a reasoning chain
// from component order, or interpret a declared condition as an evaluated one.
const issueSection=(title,body,attribute='',extraClass='')=>body?`<section class="judgment-context-section${extraClass?' '+extraClass:''}" ${attribute}><h3>${E(title)}</h3>${body}</section>`:'';
const unavailable=message=>`<p class="reading-note judgment-incomplete" data-judgment-incomplete>${E(message)}</p>`;
const meaningful=value=>value!==undefined&&value!==null&&value!==''&&(!Array.isArray(value)||value.length>0);
const proseWeight=value=>[...String(value||'')].reduce((sum,ch)=>sum+(/[\u4e00-\u9fff]/.test(ch)?1.85:1),0);
function firstClauseTeaser(value){
  const clean=String(value||'').replace(/\s+/g,' ').trim();
  if(!clean)return '';
  const clause=/^(.{8,72}?[，；。！？：]|.{14,110}?[,;.!?])(?=\s*\S)/u.exec(clean);
  if(clause)return clause[1].replace(/[，；。！？：,;.:!?]$/u,'')+'…';
  return clean.length>64?clean.slice(0,64).trimEnd()+'…':clean;
}
function declaredReading(declaration,{preserveEmpty=false}={}){
  const state=declaration?.state??'absent';
  if(state!=='provided'){
    if(state==='none'||state==='not_applicable'){
      if(!preserveEmpty)return '';
      const labelText=state==='not_applicable'?t('不适用'):t('未设额外使用限制');
      return `<p class="reading-note" data-declaration-state="${E(state)}">${E(labelText)}</p>`;
    }
    const states={
      unknown:['未知','文件将此类条目标为未知，不能据此认定没有。'],
      absent:['当前读取未提供','当前读取未提供此类声明，不能据此判断是否存在相关条目。'],
    };
    const description=states[state];
    return description?`<details class="reading-disclosure" data-declaration-state="${E(state)}"><summary>${E(t(description[0]))}</summary><p class="reading-note">${E(t(description[1]))}</p></details>`:`<p class="reading-note" data-declaration-state="${E(state)}">${E(t(declaration?.label||state))}</p>`;
  }
  if(declaration.items?.length)return declaration.items.map(item=>`<article class="judgment-limit" data-judgment-limit="${E(item.id||'')}">${item.effect&&item.effect!=='limit'?`<span class="judgment-detail-label">${E(label(item.effect))}</span>`:''}${para(item.statement)}</article>`).join('');
  return declaration.statements?.length?declaration.statements.map(para).join(''):currentTree(declaration.content);
}
export function declaredResultView(j){
  if(!j?.result||j.resultRepeatsStatement)return '';
  return `<section class="judgment-declared-result" data-judgment-result><h3>${E(t('声明结果'))}</h3>${currentTree(j.result)}</section>`;
}
function plainDeclaredValue(value){
  if(value===null||value===undefined)return `<p class="reading-note">${t('当前读取未提供')}</p>`;
  if(typeof value!=='object')return para(String(value));
  if(Array.isArray(value))return `<ul class="reading-bullets">${value.map(item=>`<li>${plainDeclaredValue(item)}</li>`).join('')}</ul>`;
  return `<dl class="reading-facts">${Object.entries(value).map(([key,item])=>`<div><dt>${E(key)}</dt><dd>${plainDeclaredValue(item)}</dd></div>`).join('')}</dl>`;
}
export function judgmentMechanismView(j){
  const components=j.components||[];
  const body=components.length?components.map(c=>{
    // A public-method body is the authored component itself; showing it once avoids
    // a clipped summary followed by a second copy. Long authored components default-collapse
    // with a scannable Role + first-clause teaser and expand to the verbatim prose in one click.
    const authored=c.body?.kind==='public-method'&&typeof c.body.statement==='string';
    const content=authored?para(c.body.statement):c.body?expansionBody(c.body,{roles:c.roles,componentId:c.id}):`${para(c.statement)}${c.expansionId?`<button class="reading-link" data-expand="${E(c.expansionId)}" type="button">${t('读取组件内容')}</button><div data-expansion-content="${E(c.expansionId)}"></div>`:unavailable(t('本次读取未提供此组件的完整内容。'))}`;
    const supplement=authored&&c.body.extension?`<details class="reading-disclosure"><summary>${t('组件的补充声明')}</summary>${tree(c.body.extension)}</details>`:'';
    const heading=roleText(c.title);
    if(authored&&proseWeight(c.body.statement)>=300){
      return `<details class="judgment-mechanism-component judgment-mechanism-disclosure" data-method-component="${E(c.id)}" data-state-key="${E(j.id+':component:'+c.id)}"><summary class="judgment-mechanism-summary"><h3>${E(heading)}</h3><span class="judgment-mechanism-teaser">${E(firstClauseTeaser(c.body.statement))}</span></summary><div class="judgment-mechanism-body">${content}${supplement}</div></details>`;
    }
    return `<article class="judgment-mechanism-component" data-method-component="${E(c.id)}"><h3>${E(heading)}</h3>${content}${supplement}</article>`;
  }).join(''):unavailable(t('本次读取未提供判断机制的组成。'));
  const represented=new Set([j.statement,...components.map(c=>c.statement)].filter(Boolean));
  const reasons=(j.reasons||[]).filter(r=>r.statement&&!represented.has(r.statement));
  const rationale=reasons.length?issueSection(t('判断依据'),reasons.map((r,idx)=>{
    const reasonLabel=r.label?t(r.label):'';
    if(proseWeight(r.statement)>=300){
      return `<details class="judgment-reason judgment-reason-disclosure" data-state-key="${E(j.id+':reason:'+(r.id||idx))}"><summary class="judgment-reason-summary">${reasonLabel?`<span class="judgment-detail-label">${E(reasonLabel)}</span>`:''}<span class="judgment-mechanism-teaser">${E(firstClauseTeaser(r.statement))}</span></summary><div class="judgment-mechanism-body">${para(r.statement)}</div></details>`;
    }
    return `<article class="judgment-reason">${reasonLabel?`<span class="judgment-detail-label">${E(reasonLabel)}</span>`:''}${para(r.statement)}</article>`;
  }).join(''),'data-judgment-reasons'):'';
  const raw=j.data?.judgment||{},method=raw.method||{};
  const pending=meaningful(method.units)||meaningful(method.plan)||meaningful(method.other)||meaningful(j.bindings)||(method.components||[]).some(c=>meaningful(c.content_ref));
  const roleNames=components.map(c=>roleText(c.title)).filter(Boolean);
  const previewParts=roleNames.slice(0,3);
  if(roleNames.length>3)previewParts.push(`+${roleNames.length-3}`);
  if(reasons.length)previewParts.push(t('{count} 条理由',{count:reasons.length}));
  const previewText=previewParts.length?previewParts.join(' · '):t('查看推理过程');
  const autoOpen=true;
  return `<details class="judgment-mechanism judgment-drawer" data-judgment-drawer="mechanism" data-state-key="${E(j.id)}:drawer:mechanism"${autoOpen?' open':''}><summary class="judgment-drawer-summary" aria-labelledby="judgmentMechanismTitle"><div class="judgment-drawer-head"><div class="judgment-drawer-title-row"><h2 id="judgmentMechanismTitle" class="judgment-drawer-title">${t('判断机制')}</h2><span class="judgment-drawer-meta-pill">${E(previewText)}</span></div><p class="judgment-drawer-desc">${E(t('说明这项判断是如何形成的，包括核心组成与支撑理由'))}</p></div><span class="judgment-drawer-toggle" aria-hidden="true"></span></summary><div class="judgment-drawer-body">${body}${rationale}${pending?unavailable(t('本题还包含当前界面尚未完整呈现的机制内容。')):''}</div></details>`;
}
// Content use is an explicit authored relation, not an inferred qualification or
// trust decision. Resolve only the already-supplied projection and its own handles.
const contentUseRoles={adopt:'作者声明采用',discuss:'作者声明讨论',oppose:'作者声明反对'};
const contentUseKinds={material:'关联材料',shared_declaration:'关联共有声明'};
const contentTargetKey=target=>JSON.stringify([target?.kind,target?.id,target?.asset??null]);
function localContentTarget(target,asset){
  return !Object.hasOwn(target,'asset')||['asset_id','asset_version','judgment_version'].every(key=>
    typeof target.asset?.[key]==='string'&&target.asset[key]===asset.data?.asset?.[key]);
}
function contentTargetRow(j,asset,target){
  const inline=target.kind==='material'?[...(j.materials||[]),...(j.materialsUnattributed||[])]:j.sharedDeclarations||[];
  const row=inline.find(row=>row.id===target.id&&(!row.target||row.target.kind===target.kind&&localContentTarget(row.target,asset)));
  if(row?.content)return row;
  return (j.expansions||[]).find(row=>row.target?.kind===target.kind&&row.target.id===target.id&&localContentTarget(row.target,asset))||row;
}
function contentTargetReference(target){
  if(!target||typeof target!=='object'||Array.isArray(target))return '';
  const rows=[[t('目标类型'),target.kind],[t('目标标识'),target.id],
    ...(Object.hasOwn(target,'asset')?[[t('资产标识'),target.asset?.asset_id],[t('资产版本'),target.asset?.asset_version],[t('判断版本'),target.asset?.judgment_version]]:[])];
  return `<details class="reading-disclosure"><summary>${t('查看引用信息')}</summary><dl class="reading-facts">${rows.map(([label,value])=>`<div><dt>${E(label)}</dt><dd>${typeof value==='string'?E(value):t('当前读取未提供')}</dd></div>`).join('')}</dl></details>`;
}
function contentTargetView(j,asset,target,index){
  const known=target&&typeof target==='object'&&!Array.isArray(target)&&Object.hasOwn(contentUseKinds,target.kind)&&typeof target.id==='string'&&target.id.length>0;
  if(!known)return unavailable(t('这条内容采用声明的目标尚未完整呈现。'))+contentTargetReference(target);
  if(!localContentTarget(target,asset))return unavailable(t('这条声明引用另一资产或版本的内容，本次读取未提供其正文。'))+contentTargetReference(target);
  const row=contentTargetRow(j,asset,target),body=row?.body;
  const matchingBody=body?.kind==='public-current-expansion'&&body.target?.kind===target.kind&&body.target.id===target.id&&localContentTarget(body.target,asset);
  const content=matchingBody?body.content:row?.content;
  const title=row?.term||row?.body?.assetEntry?.term||row?.title;
  const summary=t(contentUseKinds[target.kind])+(title?' · '+E(title):' '+(index+1));
  let reading;
  if(content)reading=currentTree(content);
  else if(!body&&typeof row?.expansionId==='string'&&row.expansionId){
    // The existing app handler replaces this whole region after a successful read.
    // A failed/late read leaves the warning and its retry control intact.
    reading=`<button class="reading-link" type="button" data-expand="${E(row.expansionId)}">${t('读取关联内容')}</button><div data-expansion-content="${E(row.expansionId)}">${unavailable(t('关联内容正文尚未读取，当前呈现不完整。'))}</div>`;
  }else reading=unavailable(t('本次读取未提供此关联内容的完整正文。'));
  return `<details class="reading-disclosure" data-content-use-target="${E(target.kind+':'+target.id)}" data-state-key="${E(j.id+':content-use:'+contentTargetKey(target))}"><summary>${summary}</summary>${reading}${contentTargetReference(target)}</details>`;
}
export function contentUsesView(j,asset){
  const uses=j.data?.judgment?.content_uses;
  if(!meaningful(uses))return '';
  if(!Array.isArray(uses))return unavailable(t('本题的内容采用声明尚未完整呈现。'));
  // Several roles can refer to the same target. Keep every authored statement,
  // with one target control so an expansion never races a duplicate DOM receiver.
  const groups=new Map();
  uses.forEach((use,index)=>{
    const target=use?.target,key=target&&typeof target==='object'?(localContentTarget(target,asset)?contentTargetKey({kind:target.kind,id:target.id}):contentTargetKey(target)):'unresolved:'+index;
    if(!groups.has(key))groups.set(key,{target:use?.target,uses:[]});
    groups.get(key).uses.push(use);
  });
  const rows=[...groups.values()].map((group,index)=>`<li>${group.uses.map(use=>{
    const known=typeof use?.role==='string'&&Object.hasOwn(contentUseRoles,use.role),statement=typeof use?.statement==='string'&&use.statement.length>0;
    return `<div data-content-use-role="${E(typeof use?.role==='string'?use.role:'unknown')}"><span class="judgment-detail-label">${known?t(contentUseRoles[use.role]):t('未识别的采用角色')+(typeof use?.role==='string'?' · '+E(use.role):'')}</span>${statement?para(use.statement):unavailable(t('本次读取未提供这条内容采用声明的完整原文。'))}${known?'':unavailable(t('这条内容采用声明的角色尚未完整呈现。'))}</div>`;
  }).join('')}${contentTargetView(j,asset,group.target,index)}</li>`).join('');
  return `<details class="judgment-evidence reading-disclosure judgment-drawer is-secondary" data-judgment-drawer="content-uses" data-judgment-content-uses data-state-key="${E(j.id)}:content-uses"><summary class="judgment-drawer-summary"><div class="judgment-drawer-head"><div class="judgment-drawer-title-row"><h2 class="judgment-drawer-title">${E(t('本题的内容采用声明'))}</h2><span class="judgment-drawer-meta-pill">${E(uiCount(uses.length,'item'))}</span></div><p class="judgment-drawer-desc">${E(t('列出本条判断明确声明采用、讨论或反对的关联内容'))}</p></div><span class="judgment-drawer-toggle" aria-hidden="true"></span></summary><div class="judgment-drawer-body"><ul class="reading-bullets">${rows}</ul></div></details>`;
}
const RELATION_KIND_ORDER=Object.freeze({qualify:0,support:1,complement:2,conflict:3});
function judgmentRelationsFor(j,asset){
  if(!j?.id)return [];
  const byId=new Map();
  for(const row of j.relations||[]){
    const raw=row?.data||row;
    if(raw?.id)byId.set(raw.id,raw);
  }
  for(const node of asset?.data?.nodes||[]){
    if(node?.role==='relationship'&&node.value?.id&&!byId.has(node.value.id))byId.set(node.value.id,node.value);
  }
  for(const row of asset?.relations||[]){
    const raw=row?.data||row;
    if(raw?.id&&!byId.has(raw.id))byId.set(raw.id,raw);
  }
  return [...byId.values()]
    .filter(rel=>Array.isArray(rel.participants)&&rel.participants.some(p=>p?.judgment_ref===j.id))
    .sort((a,b)=>{
      const ka=typeof a.kind==='string'?a.kind:a.kind?.term,kb=typeof b.kind==='string'?b.kind:b.kind?.term;
      return (RELATION_KIND_ORDER[ka]??9)-(RELATION_KIND_ORDER[kb]??9);
    });
}
function relationDirectionMeta(kindTerm,selfRole){
  if(selfRole==='qualifier')return {flow:'outgoing',arrow:'→',cue:t('限定对象')};
  if(selfRole==='qualified')return {flow:'incoming',arrow:'←',cue:t('受此限定')};
  if(selfRole==='supplement')return {flow:'outgoing',arrow:'→',cue:t('补充对象')};
  if(selfRole==='base')return {flow:'incoming',arrow:'←',cue:t('获此补充')};
  if(selfRole==='supporter')return {flow:'outgoing',arrow:'→',cue:t('支持对象')};
  if(selfRole==='claim')return {flow:'incoming',arrow:'←',cue:t('获此支持')};
  if(selfRole==='side_a'||selfRole==='side_b'||kindTerm==='conflict')return {flow:'undirected',arrow:'↔',cue:t('分歧对照')};
  return {flow:'related',arrow:'→',cue:selfRole?label(selfRole):t('关联判断')};
}
export function judgmentBrakeRibbonView(j,asset){
  const relations=judgmentRelationsFor(j,asset);
  const brakes=relations.filter(rel=>{
    const kind=typeof rel.kind==='string'?rel.kind:(rel.kind?.term||'');
    return kind==='conflict'||kind==='qualify';
  });
  if(!brakes.length)return '';
  const catalog=asset?.catalog||[];
  const chips=[];
  const seen=new Set();
  for(const rel of brakes){
    const kind=typeof rel.kind==='string'?rel.kind:(rel.kind?.term||'');
    const participants=Array.isArray(rel.participants)?rel.participants:[];
    for(const other of participants){
      if(!other?.judgment_ref||other.judgment_ref===j.id)continue;
      const dedup=`${kind}:${other.judgment_ref}`;
      if(seen.has(dedup))continue;
      seen.add(dedup);
      const idx=catalog.findIndex(row=>row.id===other.judgment_ref);
      const target=idx>=0?catalog[idx]:null;
      if(!target)continue;
      const num=`#${String(idx+1).padStart(2,'0')}`;
      const shortTitle=target.question.length>26?target.question.slice(0,26).trimEnd()+'…':target.question;
      const badge=kind==='conflict'?t('分歧'):t('限定');
      chips.push(`<a class="brake-ribbon-chip is-${E(kind)}" href="#${new URLSearchParams({page:'overview',question:target.id})}" data-question-link="${E(target.id)}" title="${E(rel.statement||target.question)}"><span class="brake-ribbon-kind">${E(badge)}</span><b>${E(num)}</b><span class="brake-ribbon-text">${E(shortTitle)}</span></a>`);
    }
  }
  if(!chips.length)return '';
  return `<div class="judgment-brake-ribbon" data-safety-brake-ribbon role="note" aria-label="${E(t('安全刹车提醒'))}"><span class="brake-ribbon-label"><span aria-hidden="true">⚠</span><span>${E(t('安全刹车提醒'))}</span></span><div class="brake-ribbon-chips">${chips.join('')}</div></div>`;
}
function judgmentRelationsSection(j,asset,dependencies){
  const relations=judgmentRelationsFor(j,asset);
  if(!relations.length&&!dependencies.length)return '';
  const catalog=asset?.catalog||[];
  const kindMap={support:'支持关系',qualify:'限定关系',complement:'补充关系',conflict:'分歧关系'};
  const shortKindMap={support:'支持',qualify:'限定',complement:'补充',conflict:'分歧'};
  const miniChips=[];
  const relationHtml=relations.map(rel=>{
    const kindTerm=typeof rel.kind==='string'?rel.kind:(rel.kind?.term||'other');
    const kindBadge=kindMap[kindTerm]?t(kindMap[kindTerm]):label(kindTerm);
    const shortBadge=shortKindMap[kindTerm]?t(shortKindMap[kindTerm]):kindBadge;
    const participants=Array.isArray(rel.participants)?rel.participants:[];
    const selfPart=participants.find(p=>p?.judgment_ref===j.id);
    const selfRole=typeof selfPart?.role==='string'?selfPart.role:selfPart?.role?.term;
    const {flow,arrow,cue}=relationDirectionMeta(kindTerm,selfRole);
    const others=participants.filter(p=>p?.judgment_ref&&p.judgment_ref!==j.id);
    const targets=others.map(other=>{
      const idx=catalog.findIndex(row=>row.id===other.judgment_ref);
      const target=idx>=0?catalog[idx]:null;
      const num=idx>=0?`#${String(idx+1).padStart(2,'0')}`:'';
      if(target){
        miniChips.push({id:target.id,num:num||'#',kindTerm,shortBadge,question:target.question});
      }
      return target
        ?`<a class="judgment-relation-link" href="#${new URLSearchParams({page:'overview',question:target.id})}" data-question-link="${E(target.id)}">${num?`<span class="relation-question-num">${E(num)}</span>`:''}${E(target.question)}</a>`
        :unavailable(t('关联上下文尚未完整呈现。'));
    }).join('');
    return `<article class="judgment-relation-item" data-judgment-relation="${E(rel.id)}" data-relation-kind="${E(kindTerm)}" data-relation-flow="${E(flow)}"><div class="judgment-relation-meta"><span class="judgment-relation-badge" data-relation-badge="${E(kindTerm)}">${E(kindBadge)}</span><span class="judgment-relation-cue">${E(cue)} <span aria-hidden="true">${arrow}</span></span></div><div class="judgment-relation-targets">${targets}</div>${para(rel.statement)}</article>`;
  }).join('');
  const depHtml=dependencies.map(d=>{
    const idx=catalog.findIndex(row=>row.id===d.producerJudgmentId);
    const target=idx>=0?catalog[idx]:null;
    if(target){
      miniChips.push({id:target.id,num:`#${String(idx+1).padStart(2,'0')}`,kindTerm:'dependency',shortBadge:d.required===true?t('必要上下文'):t('按需上下文'),question:target.question});
    }
    return `<article class="judgment-dependency" data-judgment-dependency="${E(d.id)}"><span class="judgment-detail-label">${d.required===true?t('必要上下文'):d.required===false?t('按需上下文'):t('关联上下文')}</span>${target?`<a href="#${new URLSearchParams({page:'overview',question:target.id})}" data-question-link="${E(target.id)}">${E(target.question)}</a>`:unavailable(t('关联上下文尚未完整呈现。'))}${para(d.statement)}</article>`;
  }).join('');
  const totalCount=relations.length+dependencies.length;
  const shownChips=miniChips.slice(0,3);
  const extraChips=Math.max(0,miniChips.length-shownChips.length);
  const miniChipsHtml=shownChips.length
    ?shownChips.map(c=>`<a class="judgment-rel-mini-chip" data-relation-badge="${E(c.kindTerm)}" href="#${new URLSearchParams({page:'overview',question:c.id})}" data-question-link="${E(c.id)}" title="${E(`${c.num} ${c.question}`)}"><span>${E(c.shortBadge)}</span><b>${E(c.num)}</b></a>`).join('')+(extraChips>0?`<span class="judgment-rel-mini-more">+${extraChips}</span>`:'')
    :`<span class="judgment-drawer-meta-pill">${E(uiCount(totalCount,'relation'))}</span>`;
  return `<details class="judgment-drawer judgment-relations-drawer" data-judgment-drawer="relations" data-judgment-relations data-state-key="${E(j.id)}:drawer:relations"><summary class="judgment-drawer-summary"><div class="judgment-drawer-head"><div class="judgment-drawer-title-row"><h2 class="judgment-drawer-title">${E(t('关联议题'))}</h2><span class="judgment-rel-preview-chips">${miniChipsHtml}</span></div><p class="judgment-drawer-desc">${E(t('展示本条判断与其他议题之间的补充、限定、支持或分歧关系'))}</p></div><span class="judgment-drawer-toggle" aria-hidden="true"></span></summary><div class="judgment-drawer-body"><div class="judgment-relations-list">${relationHtml}${depHtml}</div></div></details>`;
}
function exceptionAppliesToView(appliesTo,currentJudgment,asset){
  if(!appliesTo)return '';
  if(appliesTo.kind==='asset')return para(t('整份作品'));
  if(appliesTo.kind==='judgments'&&Array.isArray(appliesTo.judgment_refs)){
    if(appliesTo.judgment_refs.length===1&&appliesTo.judgment_refs[0]===currentJudgment?.id)return para(t('仅当前判断'));
    if(appliesTo.judgment_refs.length){
      return `<ul class="reading-bullets">${appliesTo.judgment_refs.map(ref=>`<li>${E(asset?.catalog?.find(row=>row.id===ref)?.question||ref)}</li>`).join('')}</ul>`;
    }
  }
  return plainDeclaredValue(appliesTo);
}
function exceptionReplacementView(item){
  const statement=item.replacement?.statement||item.effect?.replacement?.statement;
  return typeof statement==='string'&&statement?para(statement):plainDeclaredValue(item.effect?.replacement);
}
export function judgmentContextView(j,asset,{resultShown=false}={}){
  const sections=[],conditions=j.formation?.conditions||[],raw=j.data?.judgment||{};
  if(!resultShown&&j.result&&!j.resultRepeatsStatement)sections.push(issueSection(t('声明结果'),currentTree(j.result),'data-judgment-result'));
  if(j.formation)sections.push(issueSection(j.formation.policy?t('条件分支'):t('适用条件'),formationView(j.formation,{technicalDetails:false,statementShown:j.statementSource==='public.formation_rule.statement'}),'data-judgment-conditions'));
  sections.push(issueSection(t('使用限制'),declaredReading(j.boundaries,{preserveEmpty:true}),'data-judgment-boundaries'));
  if(!j.scope?.refinementIsAssetScope&&j.scope?.refinement?.state==='provided')sections.push(issueSection(t('本题适用范围'),currentTree(scopeStatementView(j.scope.refinement.content))));
  const exceptions=j.exceptions?.state==='provided'?j.exceptions.items||[]:[];
  if(exceptions.length){
    const conditionByRef=ref=>conditions.find(c=>c.id===(typeof ref==='string'?ref:ref?.id));
    sections.push(issueSection(t('例外'),`<p class="reading-note">${E(sentence(t('仅在所列条件成立时适用；当前尚未评价')))}</p>${exceptions.map(item=>{
      const when=Object.hasOwn(item,'condition')?item.condition:conditionByRef(item.when),boundary=Object.hasOwn(item,'targetBoundary')?item.targetBoundary:(j.boundaries?.items?.find(b=>b.id===item.boundary_ref)??asset.declarations?.boundaries?.items?.find(b=>b.id===item.boundary_ref));
      const effect=typeof item.effect==='string'?item.effect:item.effect?.kind;
      const unlinkedAttr=item.unlinked?' data-exception-unlinked="true"':'';
      return `<article class="judgment-exception"${unlinkedAttr}>${para(item.statement)}${item.applies_to?`<h4>${t('例外适用范围')}</h4>${exceptionAppliesToView(item.applies_to,j,asset)}`:''}${item.boundary_ref?`<h4>${t('对应限制')}</h4>${boundary?para(boundary.statement):unavailable(t('本次读取未提供该例外对应的限制。'))}`:''}${item.when?`<h4>${t('生效条件')}</h4>${when?(when.kind==='interpreted'?para(when.statement):currentTree(when.reading)):unavailable(t('本次读取未提供该例外的生效条件。'))}`:''}${effect?`<h4>${t('条件成立时')}</h4>${effect==='waive'?para(t('在上述适用范围内豁免该限制。')):effect==='replace_limit'?`${para(t('在上述适用范围内，以以下限制替换原限制。'))}${exceptionReplacementView(item)}`:plainDeclaredValue(item.effect)}`:''}</article>`;
    }).join('')}`,'data-judgment-exceptions'));
  }else{
    sections.push(issueSection(t('例外'),declaredReading(j.exceptions),'data-judgment-exceptions'));
  }
  sections.push(issueSection(t('误用提醒'),declaredReading(j.misuse),'data-judgment-misuse'));
  const represented=new Set([j.statement,...(j.components||[]).map(c=>c.statement),...(j.reasons||[]).map(r=>r.statement)].filter(Boolean));
  const qualified=[],missing=[],qualifiedShared=new Set();
  for(const ref of j.qualificationRefs||[]){
    if(ref.asset&&!['asset_id','asset_version','judgment_version'].every(key=>ref.asset[key]!==undefined&&ref.asset[key]===asset.data?.asset?.[key])){missing.push(ref);continue;}
    if(ref.kind==='condition'){if(!conditions.some(c=>c.id===ref.id))missing.push(ref);continue;}
    if(ref.kind==='boundary'){
      if(j.boundaries?.items?.some(b=>b.id===ref.id))continue;
      const boundary=asset.declarations?.boundaries?.items?.find(b=>b.id===ref.id);
      if(boundary)qualified.push(para(boundary.statement));else missing.push(ref);
      continue;
    }
    if(ref.kind==='material'){
      const material=[...(j.materials||[]),...(j.materialsUnattributed||[])].find(m=>m.id===ref.id);
      if(material?.statement){if(!represented.has(material.statement))qualified.push(para(material.statement));represented.add(material.statement);}
      else missing.push(ref);
      continue;
    }
    if(ref.kind==='shared_declaration'){
      const shared=j.sharedDeclarations?.find(row=>row.id===ref.id);
      if(shared){qualified.push(currentTree(shared.content));qualifiedShared.add(shared.id);}else missing.push(ref);
      continue;
    }
    // Unmapped necessary targets remain visibly incomplete.
    missing.push(ref);
  }
  if(qualified.length)sections.push(issueSection(t('必要前提'),qualified.join('')));
  const trailingDrawers=[];
  let hasCriticalWarning=false;
  if(missing.length){hasCriticalWarning=true;sections.push(unavailable(t('本题有必要限定尚未完整呈现，不能只凭上方概述使用这个判断。')));}
  if(raw.formation_rule&&!j.formation?.policy){hasCriticalWarning=true;sections.push(unavailable(t('本题还声明了当前界面尚未完整呈现的形成规则。')));}
  if(meaningful(raw.answer_parts)||meaningful(raw.answer_other)){hasCriticalWarning=true;sections.push(unavailable(t('本题还有当前界面尚未完整呈现的回答声明。')));}
  const contentUsesHtml=contentUsesView(j,asset);
  if(contentUsesHtml)trailingDrawers.push(contentUsesHtml);
  const secondaryCard=(drawerKey,title,desc,content,{badge='',attrs=''}={})=>`<details class="judgment-evidence reading-disclosure judgment-drawer is-secondary" data-judgment-drawer="${E(drawerKey)}"${attrs}><summary class="judgment-drawer-summary"><div class="judgment-drawer-head"><div class="judgment-drawer-title-row"><h2 class="judgment-drawer-title">${E(title)}</h2>${badge?`<span class="judgment-drawer-meta-pill">${E(badge)}</span>`:''}</div><p class="judgment-drawer-desc">${E(desc)}</p></div><span class="judgment-drawer-toggle" aria-hidden="true"></span></summary><div class="judgment-drawer-body">${content}</div></details>`;
  const shared=(j.sharedDeclarations||[]).filter(row=>!qualifiedShared.has(row.id));
  if(shared.length)trailingDrawers.push(secondaryCard('shared',t('本题适用的共有声明'),t('整份作品中同时约束或适用于本条判断的共有原则与声明'),shared.map(row=>currentTree(row.content)).join(''),{badge:uiCount(shared.length,'item'),attrs:` data-state-key="${E(j.id)}:shared"`}));
  if(j.data?.nodes?.some(node=>node.role==='shared_declaration'&&(node.value?.applies_to?.kind==='asset'||node.value?.applies_to?.judgment_refs?.includes(j.id))&&!j.sharedDeclarations?.some(row=>row.id===node.value.id))){hasCriticalWarning=true;sections.push(unavailable(t('本题有适用的共同声明，当前界面尚未完整呈现其内容与适用范围。')));}
  if(j.missing?.length||j.omissions?.some(o=>o.criticality==='critical')||j.components?.some(c=>c.diagnostics?.length)){hasCriticalWarning=true;sections.push(unavailable(t('本次读取有缺失内容或组件解释问题，请核对后再使用此判断。')));}
  // The whole read supplies dependency and relationship declarations before deferred judgment bodies.
  // Read their explicit participants, direction, producer, consumer and requirement.
  const declaredDependencies=(asset.data?.nodes||[]).filter(n=>n.role==='dependency').map(n=>({id:n.value.id,consumerJudgmentId:n.value.consumer_judgment_ref,producerJudgmentId:n.value.producer?.judgment_ref,statement:n.value.purpose,required:n.value.required}));
  const dependencies=[...new Map([...declaredDependencies,...(j.dependencies||[])].map(d=>[d.id,d])).values()].filter(d=>d.consumerJudgmentId===j.id);
  const relationsDrawer=judgmentRelationsSection(j,asset,dependencies);
  const materials=(j.materials||[]).filter(m=>m.statement&&!represented.has(m.statement));
  const sources=j.sources||[];
  const subject=raw.subject?.statement||j.subject?.actors?.length?`<h3>${t('判断主体')}</h3>${j.subject?.actors?.map(actor=>para(actor.name)).join('')||''}${para(raw.subject?.statement)}`:'';
  const defsHtml=materials.length?`<h3>${t('概念定义')}</h3>${materials.map(m=>para(m.statement)).join('')}`:'';
  if(materials.length||sources.length||subject){
    const evidenceCount=sources.length+materials.length+(subject?1:0);
    trailingDrawers.push(secondaryCard('sources',t('依据与来源'),t('记录支撑本条判断所引用的原始材料、出处与参考依据'),`${subject}${defsHtml}${sources.length?`<h3>${t('引用来源')}</h3>`:''}${sources.map(s=>`<article class="judgment-source">${currentTree(s.identity)}</article>`).join('')}`,{badge:uiCount(sources.length||evidenceCount,'item'),attrs:` data-state-key="${E(j.id)}:drawer:sources"`}));
  }
  const examples=j.examples||[];
  if(examples.length){
    const exampleItems=examples.map(ex=>{
      const title=ex.title||ex.id;
      const inline=ex.content&&!ex.body?currentTree(ex.content):'';
      const action=ex.body?expansionReadView(ex.body,t('读取具体示例'),{titleShown:title}):ex.expansionId?`<button class="reading-link" type="button" data-expand="${E(ex.expansionId)}">${t('读取具体示例')}</button><div data-expansion-content="${E(ex.expansionId)}"></div>`:ex.content?'':`<p class="reading-note">${t('本次读取未提供正文。')}</p>`;
      return `<article class="reading-current-entry judgment-example-entry" data-current-target="example:${E(ex.id)}"><h4>${E(title)}</h4>${inline}${action}</article>`;
    }).join('');
    trailingDrawers.push(secondaryCard('examples',t('具体示例'),t('通过具体场景与对照示例展示本条判断的实际用法'),exampleItems,{badge:uiCount(examples.length,'item'),attrs:` data-judgment-examples data-state-key="${E(j.id)}:examples"`}));
  }
  const extensions=j.additional?.find(row=>row.label==='扩展声明原文');
  if(extensions)trailingDrawers.push(secondaryCard('extensions',t('本题的补充声明'),t('保留本条判断附带的扩展结构与补充声明内容'),tree(extensions.content),{attrs:` data-state-key="${E(j.id)}:drawer:extensions"`}));
  const body=sections.filter(Boolean).join('');
  const boundItems=j.boundaries?.state==='provided'?(j.boundaries.items||[]):[];
  const misuseItems=j.misuse?.state==='provided'?(j.misuse.items||[]):[];
  const countParts=[];
  if(conditions.length)countParts.push(t('{count} 条件',{count:conditions.length}));
  if(boundItems.length)countParts.push(t('{count} 限制',{count:boundItems.length}));
  if(exceptions.length)countParts.push(t('{count} 例外',{count:exceptions.length}));
  if(misuseItems.length)countParts.push(t('{count} 提醒',{count:misuseItems.length}));
  const firstGuardStatement=boundItems[0]?.statement||j.boundaries?.statements?.[0]||misuseItems[0]?.statement||j.misuse?.statements?.[0]||'';
  const guardTeaser=firstClauseTeaser(firstGuardStatement);
  const boundaryCountHtml=countParts.length
    ?`<span class="judgment-drawer-counts">${E(countParts.join(' · '))}</span>`
    :`<span class="judgment-drawer-meta-pill">${E(t('查看边界说明'))}</span>`;
  const boundaryDrawer=body
    ?`<details class="stage-column judgment-context judgment-drawer is-guardrail" data-state-key="${E(j.id)}:drawer:boundary" data-judgment-drawer="boundary" open><summary class="judgment-drawer-summary" aria-labelledby="judgmentContextTitle"><div class="judgment-drawer-head"><div class="judgment-drawer-title-row"><h2 id="judgmentContextTitle" class="judgment-drawer-title">${t('条件与适用边界')}</h2>${boundaryCountHtml}</div><p class="judgment-drawer-desc">${E(t('界定这项判断的成立前提、使用限制、例外情形与误用提醒'))}</p>${guardTeaser?`<p class="judgment-drawer-teaser">${E(guardTeaser)}</p>`:''}</div><span class="judgment-drawer-toggle" aria-hidden="true"></span></summary><div class="judgment-drawer-body">${body}</div></details>`
    :'';
  const primaryTail=[boundaryDrawer,relationsDrawer].filter(Boolean).join('');
  const secondaryTail=trailingDrawers.length?`<div class="judgment-drawer-group-label">${E(t('延伸参考'))}</div>${trailingDrawers.join('')}`:'';
  const allTail=primaryTail+secondaryTail;
  return allTail?`<div class="judgment-drawers-tail">${allTail}</div>`:'';
}
export function relationCardView(row,asset){
  const data=row?.data||{};
  const kindTerm=typeof data.kind==='string'?data.kind:data.kind?.term;
  const kindMap={support:'支持关系',qualify:'限定关系',complement:'补充关系',conflict:'分歧关系'};
  const kindLabel=kindTerm?(kindMap[kindTerm]?t(kindMap[kindTerm]):label(kindTerm)):t('关系');
  const effectTerm=typeof data.effect==='string'?data.effect:data.effect?.term;
  const effectLabel=effectTerm?label(effectTerm):'';
  const catalog=asset?.catalog||[];
  const participants=(Array.isArray(data.participants)?data.participants:[]).map(p=>{
    const ref=p?.judgment_ref;
    const roleTerm=typeof p?.role==='string'?p.role:p?.role?.term;
    const roleLabel=roleTerm?label(roleTerm):'';
    const idx=catalog.findIndex(item=>item.id===ref);
    const target=idx>=0?catalog[idx]:null;
    const num=idx>=0?`#${String(idx+1).padStart(2,'0')} `:'';
    const link=target?`<a href="#${new URLSearchParams({page:'overview',question:target.id})}" data-question-link="${E(target.id)}"><span class="relation-question-num">${E(num)}</span>${E(target.question)}</a>`:`<span>${E(ref||t('本次读取未提供议题名称'))}</span>`;
    return `<li>${roleLabel?`<span class="judgment-detail-label">${E(roleLabel)}</span>`:''}${link}</li>`;
  }).join('');
  return `<article class="reading-current-entry judgment-relation-card" data-current-target="relationship:${E(row.id)}"><header class="judgment-relation-header"><span class="judgment-detail-label">${E(kindLabel)}</span>${effectLabel?`<small class="judgment-relation-effect">${E(effectLabel)}</small>`:''}</header>${para(data.statement)}${participants?`<ul class="reading-bullets judgment-relation-participants">${participants}</ul>`:''}</article>`;
}
const exampleField=(node,name)=>node?.kind==='record'?node.rows.find(row=>row.label===name)?.value:null;
const exampleSection=(name,content)=>content?`<section class="reading-example-section"><h4>${E(t(name))}</h4>${content}</section>`:'';
function exampleResultReading(node){
  if(node?.kind!=='record')return `<p class="reading-note">${t('此结果的完整声明保留在下方精确记录中。')}</p>`;
  // These are the official example-result wrapper fields, not names inside an
  // authored result value. A user's own structured value remains intact.
  const prose=new Set(['类别','内容','对照的预期','处置说明','结果性质','部分结果说明']);
  const enumProse=new Set(['类别','结果性质']);
  const reading=node.rows.map(row=>{
    if(prose.has(row.label))return `<div class="reading-example-result-field"><h5>${E(t(row.label))}</h5>${enumProse.has(row.label)&&row.value?.kind==='text'?para(t(row.value.text)):currentTree(row.value)}</div>`;
    if(row.label==='此声明已给出的条目'&&row.value?.kind==='list')return `<div class="reading-example-result-field"><h5>${t('此声明已给出的条目')}</h5><ul class="reading-bullets">${row.value.items.map(item=>`<li>${currentTree(exampleField(item,'内容'))}</li>`).join('')}</ul></div>`;
    if(row.label==='尚待确定的条目'&&row.value?.kind==='list')return `<p class="reading-note">${t('尚待确定的条目')} · ${row.value.items.length}</p>`;
    return '';
  }).join('');
  return `<article class="reading-example-result">${reading||`<p class="reading-note">${t('此结果的完整声明保留在下方精确记录中。')}</p>`}</article>`;
}
function exampleReadingView(content){
  const declared=exampleField(content,'完整示例声明'),adoptions=exampleField(declared,'adopted_judgments');
  const referenceIds=new Set((adoptions?.kind==='list'?adoptions.items:[]).map(item=>exampleField(item,'judgment_id')?.text).filter(value=>typeof value==='string'));
  const inputIds=new Set(['input_refs','material_refs'].flatMap(name=>{
    const refs=exampleField(declared,name);
    return (refs?.kind==='list'?refs.items:[]).flatMap(item=>{const id=exampleField(item,'id')?.text,kind=exampleField(item,'kind')?.text;return typeof id==='string'?[id,...typeof kind==='string'?[kind+':'+id]:[]]:[];});
  }));
  const inputs=exampleField(content,'示例输入'),materials=exampleField(content,'已读取的示例材料');
  const inputValues=inputs?.kind==='list'?inputs.items.filter(item=>!(item.kind==='text'&&inputIds.has(item.text))):inputs?[inputs]:[];
  const materialFields=new Set(['材料类别','词名','明确声明','适用范围','别名','概念辨析']);
  const materialReading=(materials?.kind==='list'?materials.items:[]).map(item=>item?.kind==='record'?currentTree({...item,rows:item.rows.filter(row=>materialFields.has(row.label)).map(row=>row.label==='材料类别'&&row.value?.kind==='text'?{...row,value:{kind:'text',text:t(row.value.text)}}:row)}):currentTree(item)).join('');
  const inputReading=(inputValues.length?`<ul class="reading-bullets">${inputValues.map(item=>`<li>${currentTree(item)}</li>`).join('')}</ul>`:'')+materialReading;
  const narrative=new Set(['示例名称','示例类别','情境与假设','应用说明']);
  const reading=content.rows.map(row=>{
    if(narrative.has(row.label))return exampleSection(row.label,row.label==='示例类别'&&row.value?.kind==='text'?para(t(row.value.text)):currentTree(row.value));
    if(row.label==='示例输入')return exampleSection(row.label,inputReading);
    if(row.label==='已读取的示例材料'&&!inputs)return exampleSection('示例输入',materialReading);
    if(row.label==='关联判断'&&row.value?.kind==='list'){
      const items=row.value.items.map(item=>{
        const question=exampleField(item,'判断'),external=exampleField(item,'外部判断正文');
        // A supplied question can be read as prose. A fallback identifier stays
        // in the exact record, including external fixed-version references.
        const questionText=question?.kind==='text'&&!referenceIds.has(question.text)?currentTree(question):'';
        return `<li>${questionText}${external?currentTree(external):questionText?'':`<p class="reading-note">${t('关联判断的问题正文尚未读取；精确引用保留在下方记录中。')}</p>`}</li>`;
      }).join('');
      return items?exampleSection(row.label,`<ul class="reading-bullets">${items}</ul>`):'';
    }
    if(row.label==='结果声明'&&row.value?.kind==='list')return exampleSection(row.label,row.value.items.map(exampleResultReading).join(''));
    return '';
  }).join('');
  // Preserve every supplied field and relationship, including future fields,
  // contracts, material/source references and raw declarations. This disclosure
  // changes presentation only and never creates an expansion request.
  return reading+`<details class="reading-disclosure" data-example-records><summary>${t('查看引用与精确记录')}</summary>${tree(content)}</details>`;
}
// A completed on-demand read keeps its bytes in the session; afterwards the control
// is a display toggle over the loaded body, never a second read. The read button's own
// words become the view/collapse labels so every call site stays in step.
export function expansionReadView(body,label,options={}){
  const view=label.replace(/^(读取|展开|加载)/,'查看').replace(/^(Read|Expand|Load)\b/,'View');
  const collapse=view.replace(/^查看/,'收起').replace(/^View\b/,'Collapse');
  return `<details class="reading-disclosure" data-expansion-read open><summary><span class="reading-label-closed">${E(t(view))}</span><span class="reading-label-open">${E(t(collapse))}</span></summary>${expansionBody(body,options)}</details>`;
}
export function expansionBody(body,{roles=[],componentId,titleShown}={}){if(!body)return '';if(body.kind==='public-current-expansion'){const content=titleShown&&body.target?.kind==='example'&&body.content?.kind==='record'?{...body.content,rows:body.content.rows.filter(row=>!(row.label==='示例名称'&&row.value?.kind==='text'&&row.value.text===titleShown))}:body.content;return body.target?.kind==='example'&&content?.kind==='record'?exampleReadingView(content):currentTree(content);}if(body.kind==='public-component')return `<div class="mechanism-basic-reading">${body.statementOrigin==='authored'?`<p class="mechanism-statement">${E(body.statement)}</p>`:''}<div class="mechanism-interpreted-content">${expansionBody(body.interpreted)}${body.interpreted.items.length?'':`<p class="reading-note">${t('该组件已明确声明为空。')}</p>`}</div><details class="mechanism-technical"><summary>${t('查看组件声明与读取依据')}</summary>${tree(body.identity)}${body.statementOrigin==='mechanical_content_representation'?`<h4>${t('原始组件声明')}</h4><p class="mechanism-original-statement">${E(body.statement)}</p>`:''}<p class="reading-note">${t('这里只呈现已声明内容；未替你选择候选，也未执行判断。')}</p></details></div>`;if(body.kind==='public-method'&&typeof body.statement==='string')return `<div class="mechanism-basic-reading"><p class="mechanism-statement">${E(body.statement)}</p><details class="mechanism-technical"><summary>${t('查看方法与声明作用')}</summary><dl class="mechanism-technical-fields">${componentId?`<div><dt>${t('组件标识')}</dt><dd><code>${E(componentId)}</code></dd></div>`:''}<div><dt>${t('方法标识')}</dt><dd><code>${E(body.method.term)}</code></dd></div>${roles.length?`<div><dt>${t('声明作用')}</dt><dd><ul>${roles.map(role=>`<li>${E(roleText(role))}</li>`).join('')}</ul></dd></div>`:''}</dl>${body.extension?`<h4>${t('文件提供的扩展声明')}</h4>${tree(body.extension)}`:''}<p class="reading-note">${t('此处保留文件的原文声明；没有对方法或扩展作额外解释，也没有运行判断。')}</p></details></div>`;if(['source','uninterpreted','public-method','public-material'].includes(body.kind))return tree(body.content);const items=body.items||[];if(body.kind==='discriminator-set')return `<details class="mechanism-technical"><summary>${t('查看对应候选项')}</summary><p class="reading-note">${t('对应候选组件：')}${E(body.candidateSetRef)}</p>${body.candidateIndex.length?`<ul>${body.candidateIndex.map(candidate=>`<li>${E(candidate.title)} · <code>${E(candidate.key)}</code></li>`).join('')}</ul>`:`<p>${t('候选项已明确声明为空。')}</p>`}</details>${items.map(item=>`<article class="reading-definition" data-item-key="${E(item.key)}"><h4>${componentItemName(items,item.key)}</h4>${para(item.prompt)}<dl class="reading-facts">${item.contrasts.map(c=>`<div><dt>${componentItemName(body.candidateIndex,c.candidateKey)}</dt><dd>${E(c.criterion)}</dd></div>`).join('')}</dl></article>`).join('')}${componentItemKeys(items)}`;return items.map(item=>`<article class="reading-definition" data-item-key="${E(item.key)}"><h4>${componentItemName(items,item.key)}</h4>${para(item.meaning)}</article>`).join('')+(body.kind==='taxonomy'&&body.broader.length?`<div class="reading-explanation"><h4>${t('分类包含关系')}</h4><ul>${body.broader.map(edge=>`<li>${componentItemName(items,edge.narrowerKey)} → ${componentItemName(items,edge.broaderKey)}</li>`).join('')}</ul></div>`:'')+componentItemKeys(items);}

// The official core expression is the one authored overview, not a preview.
// Show it once in full; length and viewport size never manufacture an excerpt.
export function statementView(value, source, escape) {
  return `<div class="judgment-overview" data-judgment-overview>${statementBody(value,source,escape)}</div>`;
}

function splitLeadSentence(text){
  if(typeof text!=='string'||!text)return null;
  const cjk=/^([^\r\n]{8,}?[。！？][”’」』）)]*)(?=\s*\S)/u.exec(text);
  if(cjk&&text.slice(cjk[1].length).trim())return [cjk[1],text.slice(cjk[1].length)];
  const en=/^([^\r\n]{15,}?[.!?]["'”’)\]]*)(?=\s+[A-Z"'“‘(\[0-9\u4e00-\u9fff])/u.exec(text);
  if(en&&text.slice(en[1].length).trim())return [en[1],text.slice(en[1].length)];
  const intro=/^([^\r\n]{8,}?[：:][”’」』）)"'\]]*\r?\n)(?=\s*\S)/u.exec(text);
  if(intro&&text.slice(intro[1].length).trim())return [intro[1],text.slice(intro[1].length)];
  return null;
}

function statementBody(value, source, escape) {
  const ordinary = () => {
    if (typeof value === 'string' && !value.includes('\0')) {
      const paragraphs = value.split(/(\r?\n[ \t]*\r?\n(?:[ \t]*\r?\n)*)/);
      // Whitespace is used only to count content paragraphs; keep every output character.
      if (paragraphs.filter((part, index) => index % 2 === 0 && part.trim()).length >= 2) {
        const literal = part => escape(part).replaceAll('\r', '&#13;');
        let firstPara = true;
        const body = paragraphs.map((part, index) => {
          if (index % 2 || !part.trim()) return literal(part);
          const cls = firstPara ? 'statement-lead' : 'statement-paragraph';
          firstPara = false;
          return `<p class="${cls}">${literal(part)}</p>`;
        }).join('');
        return `<div class="statement-reading" data-judgment-statement data-statement-source="${escape(source)}">${body}</div>`;
      }
      const leadSplit = splitLeadSentence(value);
      if (leadSplit) {
        return `<p class="statement-has-lead" data-judgment-statement data-statement-source="${escape(source)}"><span class="statement-lead-sentence">${escape(leadSplit[0])}</span><span class="statement-body-rest">${escape(leadSplit[1])}</span></p>`;
      }
    }
    return value
      ? `<p data-judgment-statement data-statement-source="${escape(source)}">${escape(value)}</p>`
      : `<p class="reading-note" data-judgment-overview-unavailable>${E(sentence(t('当前读取未提供判断概述')))}</p>`;
  };
  if (typeof value !== 'string' || !value || value.includes('```') || value.includes('~~~') || value.includes('\0')) return ordinary();

  // Retain separators and every unmatched character. This is a finite display rule, not a Markdown parser.
  const parts = value.split(/(\r?\n[ \t]*\r?\n(?:[ \t]*\r?\n)*)/);
  const exact = text => escape(text).replaceAll('\r', '&#13;');
  let formatted = false;
  let lead = true;
  const rendered = parts.map((part, index) => {
    if (index % 2) return exact(part);
    if (!part) return '';
    const paragraphClass = lead ? 'statement-lead' : 'statement-paragraph';
    if (!part.includes('`')) {
      if (part.startsWith('### ') && !/[\r\n]/.test(part) && part.slice(4).trim()) {
        formatted = true;
        return `<h3 class="statement-section-title">${exact(part.slice(4))}</h3>`;
      }
      if (part.startsWith('**')) {
        const close = part.indexOf('**', 2);
        const label = close > 2 ? part.slice(2, close) : '';
        // Space at a delimiter, a nested star, an escaped delimiter or a cross-line pair remains literal.
        if (label && label === label.trim() && !/[*\\\r\n]/.test(label) && part[close + 2] !== '*') {
          formatted = true;
          lead = false;
          return `<p class="${paragraphClass}"><strong class="statement-paragraph-label">${exact(label)}</strong>${exact(part.slice(close + 2))}</p>`;
        }
      }
    }
    lead = false;
    return `<p class="${paragraphClass}">${exact(part)}</p>`;
  }).join('');
  if (!formatted) return ordinary();
  return `<div class="statement-reading" data-judgment-statement data-statement-source="${escape(source)}">${rendered}</div>`;
}
