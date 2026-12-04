// Pure judgment reading overview renderer and drawer toolbar synchronizer
// extracted from KDNA Reader 0.3.7 (Apache-2.0).
// Renders the folio header (01 / 45 + section title), hero core statement,
// declared result, classification pills, expand/collapse all toolbar, and
// modular progressive-disclosure cards without shell DOM coupling.

import {
  E,
  branchReadingHelp,
  declarationView,
  declaredResultView,
  expansionBody,
  formationView,
  judgmentContextView,
  judgmentMechanismView,
  judgmentSummaryView,
  para,
  statementView,
  supplyStatusView,
  tree,
} from './reading-language.js';
import { stateLabel } from './labels-i18n.mjs';
import { getLanguage, t } from './i18n.mjs';
import { resolveSectionHeaders } from './section-headers.mjs';

export function sectionTitleForIssue(asset, issuePos, { judgment = null, whole = null } = {}) {
  const cat = Array.isArray(asset?.catalog) ? asset.catalog : [];
  if (issuePos < 0 || cat.length < 2) return '';
  const headers = resolveSectionHeaders(asset, { judgment, whole });
  if (headers && headers.size) {
    let activeTitle = '';
    for (const [startIdx, header] of headers.entries()) {
      if (startIdx <= issuePos && header?.title) {
        activeTitle = header.title;
      }
    }
    if (activeTitle) return activeTitle;
  }
  const item = cat[issuePos];
  const inline = item && (item.section || item.group || item.sectionTitle);
  return typeof inline === 'string' ? inline.trim() : '';
}

function declarationInfo(j) {
  if (j.currentRead) {
    return `<details class="reading-disclosure" data-state-key="${E(j.id)}:declarations"><summary>${t('判断主体、适用范围与声明详情')}</summary><h4>${t('判断主体')}</h4>${j.subject.actors.map((a) => para(a.name)).join('')}${declarationView(j.subject.declaration)}<h4>${t('适用范围')}</h4>${declarationView(j.scope.refinement)}<h4>${t('边界')}</h4>${declarationView(j.boundaries)}<h4>${t('例外')}</h4>${declarationView(j.exceptions)}<h4>${t('误用提醒')}</h4>${declarationView(j.misuse)}<h4>${t('结果声明要求')}</h4>${tree(j.resultContract)}</details>`;
  }
  return `<details class="reading-disclosure" data-state-key="${E(j.id)}:declarations"><summary>${t('判断主体、适用范围与声明详情')}</summary><h4>${j.subject.overridden ? t('本议题覆盖主体') : t('本议题有效主体')}</h4>${j.subject.actors.map((a) => para(a.name)).join('')}${declarationView(j.subject.declaration)}<h4>${t('本议题范围')}</h4>${declarationView(j.scope.refinement)}<h4>${t('边界')}</h4>${declarationView(j.boundaries)}<h4>${t('例外')}</h4>${declarationView(j.exceptions)}<h4>${t('误用提醒')}</h4>${declarationView(j.misuse)}<h4>${t('判断性质')}</h4>${declarationView(j.nature)}<h4>${t('结果声明要求')}</h4>${tree(j.resultContract)}<h4>${t('当前未知项')}</h4>${tree(j.criticalUnknown)}</details>`;
}

function renderComponents(j) {
  if (j.currentRead) return judgmentMechanismView(j);
  if (!j.components?.length) return '';
  return `<section class="mechanism-relations mechanism-components"><div class="mechanism-grid mechanism-component-list">${j.components.map((c) => `<details class="mechanism-zone mechanism-component has-content" data-method-component="${E(c.id)}" data-state-key="${E(`${j.id}:${c.id}`)}"><summary class="mechanism-component-summary"><span class="relation-heading relation-heading-text"><span class="relation-copy"><span class="relation-title" role="heading" aria-level="3">${E(c.title)}</span>${c.statement ? `<span class="relation-description mechanism-statement-preview">${E(c.statement)}</span>` : `<span class="component-state-label">${E(c.stateLabel)}</span>`}</span></span><span class="mechanism-disclosure" aria-hidden="true"></span></summary><div class="mechanism-component-body"><div class="relation-content mechanism-component-content">${c.body ? expansionBody(c.body, { roles: c.roles, componentId: c.id }) : c.expansionId ? `<button class="reading-link" data-expand="${E(c.expansionId)}" type="button">${t('加载组件内容')}</button><div data-expansion-content="${E(c.expansionId)}"></div>` : `<p class="mechanism-state-copy">${E(c.stateLabel)}${getLanguage() === 'en' ? '. ' : '。'}${t('此状态不等于组件不存在。')}</p>`}</div></div></details>`).join('')}</div></section>`;
}

export function renderJudgmentOverview(asset, j, { whole = null, sectionTitle } = {}) {
  const catalog = Array.isArray(asset?.catalog) ? asset.catalog : [];
  const issuePos = Math.max(0, catalog.findIndex((x) => x.id === j?.id));
  const issueNum = String(issuePos + 1).padStart(2, '0');
  const issueTotal = String(catalog.length).padStart(2, '0');
  const secTitle = typeof sectionTitle === 'string'
    ? sectionTitle
    : sectionTitleForIssue(asset, issuePos, { judgment: j, whole });
  const formTerm = j?.form?.term || '';
  const answerTerm = j?.answer?.term || '';
  const methodTerm = j?.method?.term || '';
  const questionLabel = j?.question || catalog[issuePos]?.question || t('当前问题');

  if (!j) {
    return `<div class="issue-reading" id="issueReadingContent" role="tabpanel" aria-label="${E(questionLabel)}"><p role="status">${t('当前问题内容不可用，请重新选择问题。')}</p></div>`;
  }

  const statementAndResult = `${statementView(j.statement, j.statementSource, E)}${j.currentRead ? declaredResultView(j) : ''}`;
  const heroBody = j.currentRead
    ? `<div data-testid="kdna-real-result">${statementAndResult}</div>`
    : statementAndResult;

  const mechanismSection = `<section class="stage-column mechanism-column" aria-labelledby="mechanismTitle"><div class="stage-panel mechanism-panel" id="mechanismContent"><div class="mechanism-board"><div class="mechanism-judgment"><header class="judgment-declaration"><div class="judgment-declaration-heading"><h2 id="mechanismTitle" class="sr-only">${t('判断概述')}</h2><div class="judgment-folio-header"><div class="judgment-folio-index"><span class="judgment-folio-num">${E(issueNum)}</span><span class="judgment-folio-total">/ ${E(issueTotal)}</span></div>${secTitle ? `<span class="judgment-folio-section">${E(secTitle)}</span>` : ''}</div></div>${heroBody}</header>${judgmentSummaryView(j)}</div>${j.currentRead ? `<div class="judgment-drawer-toolbar"><button type="button" class="judgment-drawer-toggle-all" data-toggle-all-drawers aria-expanded="false">${t('全部展开')}</button></div>` : ''}${renderComponents(j)}</div></div></section>`;

  const tailSection = j.currentRead
    ? judgmentContextView(j, asset, { resultShown: true })
    : `<section class="stage-column branch-column"><header class="branch-heading"><h2 class="stage-title">${asset?.currentRead ? t('适用条件') : t('条件与结果')}</h2>${branchReadingHelp(j.runtime)}</header><div class="stage-panel branch-panel">${j.formation ? formationView(j.formation, { statementShown: j.statementSource === 'public.formation_rule.statement' }) : `<p class="branch-reading-context">${t('本议题未声明条件形成规则。')}</p>`}${j.resultRepeatsStatement ? '' : j.result ? `<details class="reading-disclosure"><summary>${asset?.currentRead ? t('结果声明原文（未执行）') : t('已声明的结果')}</summary>${tree(j.result)}</details>` : j.formation && !j.formation.policy && !j.formation.conditions.length ? `<p class="branch-reading-context">${t('形成规则的完整陈述见上方；文件未单列条件或已形成的结果。')}</p>` : `<p class="branch-reading-context">${t('文件未提供已形成的结果。')}</p>`}${j.additional?.length ? `<details><summary>${t('其他已声明内容')}</summary>${j.additional.map((a) => `<h3>${E(a.label)}</h3>${tree(a.content)}`).join('')}</details>` : ''}${declarationInfo(j)}${supplyStatusView(j, stateLabel)}</div></section>`;

  return `<div class="issue-reading ${j.currentRead ? 'issue-reading-current' : ''}" id="issueReadingContent" role="tabpanel" aria-label="${E(questionLabel)}" data-reading-issue="${E(j.id)}"${formTerm ? ` data-judgment-form="${E(formTerm)}"` : ''}${answerTerm ? ` data-judgment-answer="${E(answerTerm)}"` : ''}${methodTerm ? ` data-judgment-method="${E(methodTerm)}"` : ''}>${mechanismSection}${tailSection}</div>`;
}

const DRAWER_SELECTOR = 'details.judgment-drawer, details.judgment-evidence';

export function syncDrawerToggleButton(root) {
  if (!root?.querySelector) return false;
  const btn = root.querySelector('[data-toggle-all-drawers]');
  if (!btn) return false;
  const drawers = [...root.querySelectorAll(DRAWER_SELECTOR)];
  if (!drawers.length) return false;
  const allOpen = drawers.every((el) => el.open);
  btn.setAttribute('aria-expanded', String(allOpen));
  btn.textContent = t(allOpen ? '全部收起' : '全部展开');
  return allOpen;
}

export function toggleAllJudgmentDrawers(root) {
  if (!root?.querySelectorAll) return false;
  const drawers = [...root.querySelectorAll(DRAWER_SELECTOR)];
  if (!drawers.length) return false;
  const openNext = drawers.some((el) => !el.open);
  for (const el of drawers) {
    el.open = openNext;
  }
  const btn = root.querySelector('[data-toggle-all-drawers]');
  if (btn) {
    btn.setAttribute('aria-expanded', String(openNext));
    btn.textContent = t(openNext ? '全部收起' : '全部展开');
  }
  return openNext;
}

export function bindJudgmentDrawers(root, { signal } = {}) {
  if (!root?.addEventListener) return () => {};
  const onToggle = (event) => {
    const target = event.target;
    if (!target || typeof target.matches !== 'function') return;
    if (!target.matches(DRAWER_SELECTOR)) return;
    syncDrawerToggleButton(root);
  };
  root.addEventListener('toggle', onToggle, { capture: true, signal });
  syncDrawerToggleButton(root);
  return () => {
    root.removeEventListener('toggle', onToggle, { capture: true });
  };
}
