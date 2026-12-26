#!/usr/bin/env node
/**
 * Deterministic sync & CSS auto-scoping tool for Work's embedded KDNA Reader core.
 *
 * Syncs pure-ESM modules and pure reading-stage stylesheets from a local Reader
 * source checkout passed via `--source-dir <path>` (zero hardcoded local paths
 * or private repository references), applies Work's registered minimal patches,
 * auto-scopes upstream reading CSS under `.kdna-reader-surface` (with F-21
 * typography tier normalization), and updates `upstream-sync.json` digests.
 *
 * Usage:
 *   node scripts/sync_reader_core.mjs --source-dir <path-to-reader-checkout> --release 0.4.0
 */

import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const GUI_ROOT = path.join(REPO_ROOT, "kdna-work", "surfaces", "gui");
const CORE_DIR = path.join(GUI_ROOT, "src", "kdna-reader-core");
const EMBEDDED_DIR = path.join(GUI_ROOT, "src", "components", "KdnaEmbeddedReader");
const MANIFEST_PATH = path.join(CORE_DIR, "upstream-sync.json");
const UPSTREAM_CSS_OUT = path.join(EMBEDDED_DIR, "kdnaReaderUpstream.css");

const GENERATION_LABEL_RE = /\bV[0-9]+\b|-v[0-9]+\b/;

function sha256Of(bytes) {
  return crypto.createHash("sha256").update(bytes).digest("hex");
}

function parseArgs(argv) {
  let sourceDir = null;
  let release = "0.4.0";
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === "--source-dir") {
      if (!argv[i + 1]) throw new Error("--source-dir requires a path argument");
      sourceDir = path.resolve(argv[i + 1]);
      i += 1;
    } else if (argv[i] === "--release") {
      if (!argv[i + 1]) throw new Error("--release requires a version string");
      release = argv[i + 1];
      i += 1;
    } else {
      throw new Error(`Unknown argument: ${argv[i]}`);
    }
  }
  if (!sourceDir) {
    throw new Error("Usage: node scripts/sync_reader_core.mjs --source-dir <path> [--release 0.4.0]");
  }
  return { sourceDir, release };
}

function mustReplace(text, from, to, label) {
  if (!text.includes(from)) {
    throw new Error(`Expected patch anchor not found for ${label}`);
  }
  return text.replace(from, to);
}

function patchCurrentViewModel(src) {
  let out = src;
  // 1. work-flat-import
  out = mustReplace(
    out,
    "import {label, stateLabel} from '../view-model/labels.mjs';",
    "import {label, stateLabel} from './labels.mjs';",
    "current-view-model.mjs:work-flat-import",
  );
  // 2. work-judgment-exception-when
  const exceptionHelpers = [
    "function judgmentExceptionCondition(item,judgmentId,ctx) {",
    "  const when = item?.when;",
    "  const whenId = typeof when === 'string' ? when : when?.id;",
    "  if(!whenId) return null;",
    "  if(when && typeof when === 'object') {",
    "    if(when.kind && when.kind !== 'condition') return null;",
    "    if(!localTarget(when,ctx)) return null;",
    "  }",
    "  const matches = byRole(ctx.nodes,'condition').filter(node =>",
    "    (targetKey(node.target) === targetKey({kind:'condition',id:whenId}) || node.value?.id === whenId)",
    "    && (",
    "      (item.id && node.value?.owner_ref?.kind === 'exception' && node.value.owner_ref.id === item.id)",
    "      || (node.value?.owner_ref?.kind === 'judgment' && node.value.owner_ref.id === judgmentId)",
    "    )",
    "  );",
    "  if(matches.length !== 1 || !matches[0].value?.expression) return null;",
    "  return conditionView(matches[0]);",
    "}",
    "function judgmentBoundaryLookup(boundaryId,boundaryItems,ctx) {",
    "  if(typeof boundaryId !== 'string' || !boundaryId) return null;",
    "  const boundaryNode = nodeFor(ctx,{kind:'boundary',id:boundaryId},'boundary');",
    "  if(boundaryNode) return boundaryView(boundaryNode,ctx,{withExceptions:false});",
    "  const local = boundaryItems.find(row => row?.id === boundaryId);",
    "  if(local) {",
    "    return {",
    "      ...copy(local),",
    "      scope:scopeView(local.applies_to,ctx),",
    "      content:record([['限制说明',text(local.statement)],['完整限制声明',valueTree(local)]]),",
    "      data:copy(local),",
    "    };",
    "  }",
    "  const assetBoundary = rows(ctx.asset?.declarations?.boundaries?.items).find(row => row?.id === boundaryId);",
    "  return assetBoundary ? copy(assetBoundary) : null;",
    "}",
    "function judgmentReplacementLookup(effect,ctx) {",
    "  if(effect?.kind !== 'replace_limit') return null;",
    "  const raw = effect.replacement;",
    "  if(!raw || typeof raw !== 'object') return null;",
    "  if(typeof raw.id === 'string' && raw.id) {",
    "    const replacementNode = nodeFor(ctx,{kind:'boundary',id:raw.id},'boundary');",
    "    if(replacementNode) return boundaryView(replacementNode,ctx,{withExceptions:false});",
    "  }",
    "  if(typeof raw.statement === 'string' && /\\S/.test(raw.statement)) {",
    "    return {",
    "      ...copy(raw),",
    "      scope:scopeView(raw.applies_to,ctx),",
    "      content:record([['限制说明',text(raw.statement)],['完整限制声明',valueTree(raw)]]),",
    "      data:copy(raw),",
    "    };",
    "  }",
    "  return null;",
    "}",
    "function judgmentExceptionView(item,value,ctx,boundaryItems) {",
    "  const scope = scopeView(item.applies_to,ctx);",
    "  const targetBoundary = judgmentBoundaryLookup(item.boundary_ref,boundaryItems,ctx);",
    "  const condition = judgmentExceptionCondition(item,value.id,ctx);",
    "  const effectKind = typeof item.effect === 'string' ? item.effect : item.effect?.kind;",
    "  const replacement = effectKind === 'replace_limit' ? judgmentReplacementLookup(item.effect,ctx) : null;",
    "  const unlinkedReasons = [];",
    "  if(!condition) unlinkedReasons.push('condition');",
    "  if(!targetBoundary) unlinkedReasons.push('boundary');",
    "  if(effectKind === 'replace_limit' && !replacement) unlinkedReasons.push('replacement');",
    "  const unlinked = unlinkedReasons.length > 0;",
    "  return {",
    "    ...copy(item),",
    "    scope,",
    "    targetBoundary,",
    "    condition,",
    "    replacement,",
    "    evaluation:'not-evaluated',",
    "    unlinked,",
    "    unlinkedReasons,",
    "    content:record([",
    "      ['例外说明',text(item.statement)],",
    "      ['改变哪条限制',text(targetBoundary?.statement ?? item.boundary_ref)],",
    "      ['适用范围',scope.content],",
    "      ['何时可以适用',condition?.reading ?? text('条件正文尚未读取')],",
    "      ['作用',text(effectKind === 'waive' ? '豁免目标限制；其他限制继续适用' : effectKind === 'replace_limit' ? '以指定限制替代目标；其他限制继续适用' : '当前读取未提供')],",
    "      ...(effectKind === 'replace_limit' ? [['替代限制',replacement?.content ?? text('替代限制正文尚未读取')]] : []),",
    "      ['条件评价',text('当前尚未评价；不能据此认定例外已经生效')],",
    "      ['完整例外声明',valueTree(item)],",
    "    ]),",
    "    data:copy(item),",
    "  };",
    "}",
  ].join("\n");
  out = mustReplace(
    out,
    "function projectJudgment(node,ctx,{includeNodes=true,searchOnly=false}={}) {",
    `${exceptionHelpers}\nfunction projectJudgment(node,ctx,{includeNodes=true,searchOnly=false}={}) {`,
    "current-view-model.mjs:work-judgment-exception-when(helpers)",
  );
  out = mustReplace(
    out,
    "  if(dependencies.length) additional.push({label:'明确依赖',content:list(dependencies.map(dependency => dependency.content))});\n  const {statement,statementSource} = coreExpressionText(value);",
    [
      "  if(dependencies.length) additional.push({label:'明确依赖',content:list(dependencies.map(dependency => dependency.content))});",
      "  const boundaries = declaration(value.boundaries);",
      "  const rawExceptions = declaration(value.exceptions);",
      "  const exceptionItems = rawExceptions.items.map(item => judgmentExceptionView(item,value,ctx,boundaries.items));",
      "  const exceptions = rawExceptions.state === 'provided'",
      "    ? {",
      "        ...rawExceptions,",
      "        items:exceptionItems,",
      "        unlinked:exceptionItems.some(item => item.unlinked),",
      "        unlinkedItems:exceptionItems.filter(item => item.unlinked).map(item => item.id ?? null),",
      "        content:exceptionItems.length ? list(exceptionItems.map(item => item.content)) : rawExceptions.content,",
      "      }",
      "    : {...rawExceptions,unlinked:false,unlinkedItems:[]};",
      "  const {statement,statementSource} = coreExpressionText(value);",
    ].join("\n"),
    "current-view-model.mjs:work-judgment-exception-when(exceptions-binding)",
  );
  out = mustReplace(
    out,
    "    scope:{asset:ctx.asset.declarations.scope,refinement:supplied(value.scope,scopeTree),refinementIsAssetScope:assetScope !== undefined && JSON.stringify(value.scope) === JSON.stringify(assetScope)},\n    boundaries:declaration(value.boundaries),exceptions:declaration(value.exceptions),misuse:declaration(value.misuse),reasons,",
    "    scope:{asset:ctx.asset?.declarations?.scope,refinement:supplied(value.scope,scopeTree),refinementIsAssetScope:assetScope !== undefined && JSON.stringify(value.scope) === JSON.stringify(assetScope)},\n    boundaries,exceptions,misuse:declaration(value.misuse),reasons,",
    "current-view-model.mjs:work-judgment-exception-when(return-fields)",
  );
  return out;
}

function patchReadSource(src) {
  let out = src;
  // 1. work-kdna-read-model-view-import: @aikdna/kdna-read@0.14.0 exposes projectModelView from package root
  out = mustReplace(
    out,
    "export {projectModelView,MODEL_VIEW_CONTRACT} from '@aikdna/kdna-read/model-view';",
    "export {projectModelView,MODEL_VIEW_CONTRACT} from '@aikdna/kdna-read';",
    "read-source.mjs:work-kdna-read-model-view-import",
  );
  // 2. work-vite-protected-sdk: statically import protectedBrowserSdk for Vite single-chunk worker bundling
  out = mustReplace(
    out,
    "import {assetView,judgmentView,searchJudgmentViews,wholeView,expansionView} from './current-view-model.mjs';",
    "import {assetView,judgmentView,searchJudgmentViews,wholeView,expansionView} from './current-view-model.mjs';\nimport {protectedBrowserSdk} from './public-read-protected.mjs';",
    "read-source.mjs:work-vite-protected-sdk(import)",
  );
  out = mustReplace(
    out,
    "let defaultProtectedSdkPromise=null;\nconst loadDefaultProtectedSdk=()=>defaultProtectedSdkPromise??=import(/* @vite-ignore */ new URL('./public-read-protected.mjs',import.meta.url).href).then(module=>{module.bindProtectedShared?.();return module.protectedBrowserSdk;});",
    "const loadDefaultProtectedSdk=async()=>protectedBrowserSdk;",
    "read-source.mjs:work-vite-protected-sdk(loader)",
  );
  return out;
}

function patchReadWorkerClient(src) {
  return mustReplace(
    src,
    "export async function startPublicReadWorker(url){\n  const worker=new Worker(url,{type:'module',name:'KDNA Public Read'});",
    [
      "export async function startPublicReadWorker(urlOrWorker){",
      "  const worker=typeof urlOrWorker==='function'",
      "    ?urlOrWorker()",
      "    :(typeof Worker!=='undefined'&&urlOrWorker instanceof Worker)",
      "      ?urlOrWorker",
      "      :new Worker(urlOrWorker,{type:'module',name:'KDNA Public Read'});",
    ].join("\n"),
    "read-worker-client.mjs:work-worker-factory-support",
  );
}

function patchUnlockAdapter(src) {
  const re = /\/\/ \(e\.g\. iOS UP-01\), import `[^`]+\/public-unlock-host-only`\./;
  if (!re.test(src)) {
    throw new Error("Expected patch anchor not found for unlock-adapter.mjs:work-strip-private-pkg-comment");
  }
  return src.replace(re, "// (e.g. iOS UP-01), use a host-only unlock adapter.");
}

function patchSpecimenView(src) {
  let out = src;
  // 1. work-view-style-bridge: import view-style helpers from pure view-styles.mjs
  out = mustReplace(
    out,
    "import {onSettingsChange,resolveViewStyle} from './settings.mjs';",
    "import {onViewStyleChange as onSettingsChange,resolveViewStyle} from './view-styles.mjs';",
    "specimen-view.js:work-view-style-bridge",
  );
  // 2. work-css-fullscreen-icons: replace inline <svg> fullscreen icons with pure CSS geometric spans
  out = mustReplace(
    out,
    `const FS_EXPAND_SVG='<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2.5 6V2.5H6M10 2.5h3.5V6M13.5 10v3.5H10M6 13.5H2.5V10"/></svg>';`,
    `const FS_EXPAND_SVG='<span class="specimen-fs-icon is-expand" aria-hidden="true"><i></i><i></i></span>';`,
    "specimen-view.js:work-css-fullscreen-icons(expand)",
  );
  out = mustReplace(
    out,
    `const FS_EXIT_SVG='<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M6 2.5V6H2.5M13.5 6H10V2.5M10 13.5V10h3.5M2.5 10H6v3.5"/></svg>';`,
    `const FS_EXIT_SVG='<span class="specimen-fs-icon is-exit" aria-hidden="true"><i></i><i></i></span>';`,
    "specimen-view.js:work-css-fullscreen-icons(exit)",
  );
  // 3. work-naming-gate-comment: remove generation token from comment line
  const legacyFlowComment = `// Upgrade (C): ${"V"}${"2"} tangential-flow S-curved cubic Bezier feather canopies`;
  out = mustReplace(
    out,
    legacyFlowComment,
    "// Upgrade (C): tangential-flow S-curved cubic Bezier feather canopies",
    "specimen-view.js:work-naming-gate-comment",
  );
  return out;
}

function patchReadingLanguage(src) {
  let out = src;
  // 1. work-flat-import
  out = mustReplace(
    out,
    "import {labels} from '../view-model/labels.mjs';",
    "import {labels} from './labels.mjs';",
    "reading-language.js:work-flat-import",
  );
  // 2. work-judgment-exception-when: bind pre-resolved item.condition, item.targetBoundary, and item.unlinked
  out = mustReplace(
    out,
    "const statement=item.effect?.replacement?.statement||item.replacement?.statement;",
    "const statement=item.replacement?.statement||item.effect?.replacement?.statement;",
    "reading-language.js:work-judgment-exception-when(replacement)",
  );
  out = mustReplace(
    out,
    "const when=conditionByRef(item.when),boundary=j.boundaries?.items?.find(b=>b.id===item.boundary_ref)||asset.declarations?.boundaries?.items?.find(b=>b.id===item.boundary_ref);\n      const effect=typeof item.effect==='string'?item.effect:item.effect?.kind;\n      return `<article class=\"judgment-exception\">",
    "const when=Object.hasOwn(item,'condition')?item.condition:conditionByRef(item.when),boundary=Object.hasOwn(item,'targetBoundary')?item.targetBoundary:(j.boundaries?.items?.find(b=>b.id===item.boundary_ref)??asset.declarations?.boundaries?.items?.find(b=>b.id===item.boundary_ref));\n      const effect=typeof item.effect==='string'?item.effect:item.effect?.kind;\n      const unlinkedAttr=item.unlinked?' data-exception-unlinked=\"true\"':'';\n      return `<article class=\"judgment-exception\"${unlinkedAttr}>",
    "reading-language.js:work-judgment-exception-when(exception-item)",
  );
  return out;
}

function patchI18n(src) {
  const from = [
    "import {getSettings,onSettingsChange} from './settings.mjs';",
    "",
    "let language=getSettings().language;",
    "onSettingsChange(next=>{language=next.language;});",
    "export const getLanguage=()=>language;",
  ].join("\n");
  const to = [
    "function resolveDefaultLanguage(nav=(typeof window!=='undefined'&&typeof document!=='undefined'?globalThis.navigator:null)){",
    "  const primary=typeof nav?.language==='string'&&nav.language?nav.language:Array.isArray(nav?.languages)&&typeof nav.languages[0]==='string'?nav.languages[0]:'';",
    "  return /^en(?:-|$)/i.test(primary.trim())?'en':'zh';",
    "}",
    "let language=resolveDefaultLanguage();",
    "const languageListeners=new Set();",
    "export const getLanguage=()=>language;",
    "export function setLanguage(next){",
    "  const normalized=typeof next==='string'&&/^en(?:-|$)/i.test(next.trim())?'en':'zh';",
    "  if(normalized===language)return language;",
    "  language=normalized;",
    "  for(const listener of languageListeners)listener(language);",
    "  return language;",
    "}",
    "export function onLanguageChange(listener){",
    "  languageListeners.add(listener);",
    "  return()=>{languageListeners.delete(listener);};",
    "}",
  ].join("\n");
  const out = mustReplace(src, from, to, "i18n.mjs:work-language-bridge");
  if (/(?<!AI)KDNA ID/.test(out)) {
    throw new Error("Retired KDNA ID branding found in upstream i18n.mjs");
  }
  if (/\b8\s*MiB\b/.test(out)) {
    throw new Error("Stale 8 MiB file-ceiling copy found in upstream i18n.mjs");
  }
  return out;
}

function patchPublicReadWorker(src) {
  let out = mustReplace(
    src,
    "import {createPublicReadSource} from './public-read.mjs';",
    "import {createPublicReadSource,PUBLIC_READ_POLICY} from './read-source.mjs';",
    "public-read-worker.mjs:work-worker-source-import",
  );
  if (out.includes("const source=createPublicReadSource({policy:{fileBytes:16*1024*1024}});")) {
    out = out.replace(
      "const source=createPublicReadSource({policy:{fileBytes:16*1024*1024}});",
      "const source=createPublicReadSource({policy:{fileBytes:PUBLIC_READ_POLICY.fileBytes}});",
    );
  } else if (out.includes("const source=createPublicReadSource({policy:{fileBytes:8*1024*1024}});")) {
    out = out.replace(
      "const source=createPublicReadSource({policy:{fileBytes:8*1024*1024}});",
      "const source=createPublicReadSource({policy:{fileBytes:PUBLIC_READ_POLICY.fileBytes}});",
    );
  } else if (!out.includes("fileBytes:PUBLIC_READ_POLICY.fileBytes")) {
    throw new Error("Expected patch anchor not found for public-read-worker.mjs:work-16mib-file-ceiling");
  }
  return out;
}

/**
 * Split a CSS selector list by top-level commas (respecting parentheses and strings).
 */
function splitSelectors(selectorText) {
  const out = [];
  let cur = "";
  let depth = 0;
  let quote = null;
  for (let i = 0; i < selectorText.length; i += 1) {
    const ch = selectorText[i];
    if (quote) {
      cur += ch;
      if (ch === "\\" && i + 1 < selectorText.length) {
        i += 1;
        cur += selectorText[i];
      } else if (ch === quote) {
        quote = null;
      }
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      cur += ch;
    } else if (ch === "(" || ch === "[") {
      depth += 1;
      cur += ch;
    } else if (ch === ")" || ch === "]") {
      depth = Math.max(0, depth - 1);
      cur += ch;
    } else if (ch === "," && depth === 0) {
      if (cur.trim()) out.push(cur.trim());
      cur = "";
    } else {
      cur += ch;
    }
  }
  if (cur.trim()) out.push(cur.trim());
  return out;
}

function scopeSingleSelector(sel, scopeRoot = ".kdna-reader-surface") {
  const s = sel.trim();
  if (!s) return s;
  if (s.startsWith("::view-transition")) return s;
  if (s.startsWith(scopeRoot)) return s;
  // [data-theme="dark"] .foo -> html[data-theme="dark"] .kdna-reader-surface .foo
  if (/^\[data-theme="dark"\]\s+/.test(s)) {
    return s.replace(/^\[data-theme="dark"\]\s+/, `html[data-theme="dark"] ${scopeRoot} `);
  }
  // [data-view-style="..."] .foo -> html[data-view-style="..."] .kdna-reader-surface .foo
  if (/^\[data-view-style="[^"]+"\]\s+/.test(s)) {
    return s.replace(/^(\[data-view-style="[^"]+"\])\s+/, `html$1 ${scopeRoot} `);
  }
  // html[data-specimen-fs="true"] .foo -> html[data-specimen-fs="true"] .kdna-reader-surface .foo
  if (/^html\[data-specimen-fs="true"\]\s+/.test(s)) {
    return s.replace(/^html\[data-specimen-fs="true"\]\s+/, `html[data-specimen-fs="true"] ${scopeRoot} `);
  }
  // :root.native-shell... .foo -> html.native-shell... .kdna-reader-surface .foo
  if (/^:root([^\s]*)\s+/.test(s)) {
    return s.replace(/^:root([^\s]*)\s+/, `html$1 ${scopeRoot} `);
  }
  // [data-reader-intro="..."], [data-reader-mode-transition...], or [data-reader-presentation="true"] .foo
  if (/^\[data-reader-(?:intro|mode-transition|presentation)[^\]]*\]\s+/.test(s)) {
    return s.replace(
      /^(\[data-reader-(?:intro|mode-transition|presentation)[^\]]*\])\s+/,
      `${scopeRoot}$1 `,
    ) + ", " + s.replace(
      /^(\[data-reader-(?:intro|mode-transition|presentation)[^\]]*\])\s+/,
      `${scopeRoot} $1 `,
    );
  }
  return `${scopeRoot} ${s}`;
}

/**
 * Normalize sub-caption off-tier px font sizes to Work's F-21 typography tiers:
 * - values >= 12px and exact 11px are preserved unchanged
 * - values in (11, 12) normalize to 12px (caption)
 * - values < 11 normalize to 11px (micro)
 */
function normalizeFontTiers(cssBody) {
  return cssBody.replace(/font-size\s*:\s*([0-9.]+)px/g, (full, raw) => {
    const val = Number.parseFloat(raw);
    if (!Number.isFinite(val) || val >= 12 || val === 11) return full;
    return val > 11 ? "font-size: 12px" : "font-size: 11px";
  });
}

/**
 * Scope a CSS document cleanly under `scopeRoot` while preserving `@media`,
 * `@supports`, `@keyframes`, and `::view-transition-*` blocks.
 */
function scopeCss(cssText, scopeRoot = ".kdna-reader-surface") {
  let out = "";
  let i = 0;
  const n = cssText.length;

  function skipWsAndComments() {
    while (i < n) {
      if (/\s/.test(cssText[i])) {
        out += cssText[i];
        i += 1;
      } else if (cssText[i] === "/" && cssText[i + 1] === "*") {
        const end = cssText.indexOf("*/", i + 2);
        const sliceEnd = end < 0 ? n : end + 2;
        const comment = cssText.slice(i, sliceEnd);
        if (!GENERATION_LABEL_RE.test(comment)) {
          out += comment;
        }
        i = sliceEnd;
      } else {
        break;
      }
    }
  }

  function readBlockRaw() {
    // Assumes cssText[i] === "{"
    let depth = 0;
    let quote = null;
    const start = i;
    while (i < n) {
      const ch = cssText[i];
      if (quote) {
        if (ch === "\\" && i + 1 < n) i += 2;
        else {
          if (ch === quote) quote = null;
          i += 1;
        }
        continue;
      }
      if (ch === "/" && cssText[i + 1] === "*") {
        const end = cssText.indexOf("*/", i + 2);
        i = end < 0 ? n : end + 2;
        continue;
      }
      if (ch === '"' || ch === "'") {
        quote = ch;
        i += 1;
      } else if (ch === "{") {
        depth += 1;
        i += 1;
      } else if (ch === "}") {
        depth -= 1;
        i += 1;
        if (depth === 0) break;
      } else {
        i += 1;
      }
    }
    return cssText.slice(start, i);
  }

  function parseBlock(endBrace) {
    while (i < n) {
      skipWsAndComments();
      if (i >= n) break;
      if (endBrace && cssText[i] === "}") {
        out += "}";
        i += 1;
        return;
      }
      // Read prelude up to `{` or `;`
      let prelude = "";
      let quote = null;
      while (i < n) {
        const ch = cssText[i];
        if (quote) {
          prelude += ch;
          if (ch === "\\" && i + 1 < n) {
            i += 1;
            prelude += cssText[i];
          } else if (ch === quote) {
            quote = null;
          }
          i += 1;
          continue;
        }
        if (ch === "/" && cssText[i + 1] === "*") {
          const end = cssText.indexOf("*/", i + 2);
          i = end < 0 ? n : end + 2;
          continue;
        }
        if (ch === '"' || ch === "'") {
          quote = ch;
          prelude += ch;
          i += 1;
        } else if (ch === "{" || ch === ";" || (endBrace && ch === "}")) {
          break;
        } else {
          prelude += ch;
          i += 1;
        }
      }

      const trimmed = prelude.trim();
      if (i >= n) {
        if (trimmed) out += trimmed;
        break;
      }
      if (cssText[i] === ";") {
        out += `${trimmed};`;
        i += 1;
        continue;
      }
      if (cssText[i] === "}") {
        out += "}";
        i += 1;
        return;
      }

      // cssText[i] === "{"
      if (trimmed.startsWith("@")) {
        const lower = trimmed.toLowerCase();
        if (lower.startsWith("@media") || lower.startsWith("@supports") || lower.startsWith("@container")) {
          out += `${trimmed} {`;
          i += 1;
          parseBlock(true);
        } else {
          // @keyframes, @font-face, @property, etc. — preserve verbatim (with font tier check)
          const rawBlock = readBlockRaw();
          out += `${trimmed} ${normalizeFontTiers(rawBlock)}`;
        }
      } else {
        const selectors = splitSelectors(trimmed).map((sel) => scopeSingleSelector(sel, scopeRoot));
        const rawBlock = readBlockRaw();
        out += `${selectors.join(", ")} ${normalizeFontTiers(rawBlock)}`;
      }
    }
  }

  parseBlock(false);
  return out;
}

function extractLineRangeByPrefix(text, startPrefix, endBeforePrefix, label) {
  const lines = text.split("\n");
  const startIdx = lines.findIndex((line) => line.startsWith(startPrefix));
  if (startIdx < 0) {
    throw new Error(`CSS start anchor "${startPrefix}" not found for ${label}`);
  }
  const endIdx = lines.findIndex((line, idx) => idx > startIdx && line.startsWith(endBeforePrefix));
  if (endIdx < 0) {
    throw new Error(`CSS end anchor "${endBeforePrefix}" not found for ${label}`);
  }
  return lines.slice(startIdx, endIdx).join("\n");
}

function buildUpstreamCss(sourceDir, release) {
  const rendererDir = path.join(sourceDir, "src", "renderer");
  const stylesRaw = fs.readFileSync(path.join(rendererDir, "styles.css"), "utf8");
  const overviewRaw = fs.readFileSync(path.join(rendererDir, "overview.css"), "utf8");
  const readingPagesRaw = fs.readFileSync(path.join(rendererDir, "reading-pages.css"), "utf8");

  // Pure reading-stage base rules from styles.css (.asset-intro through .branch-fallback, excluding shell chrome & library welcome)
  const readingBaseRaw = extractLineRangeByPrefix(
    stylesRaw,
    ".asset-intro {",
    ".library-frame {",
    "styles.css:reading-base",
  );
  // View style swatch card rules scoped for both Settings (.kdna-view-style-settings) & Reader (.kdna-reader-surface)
  const viewStyleRaw = extractLineRangeByPrefix(
    stylesRaw,
    ".view-style-group {",
    ".settings-field {",
    "styles.css:view-style",
  );

  const banner = [
    `/* Auto-generated from KDNA Reader ${release} pure reading stylesheets (Apache-2.0).`,
    ` * Regenerate via: node scripts/sync_reader_core.mjs --source-dir <reader-dir> --release ${release}`,
    ` * Every rule is deterministically scoped under .kdna-reader-surface (and .kdna-view-style-settings`,
    ` * for the standalone view-style swatch selector) with F-21 font-tier normalization (11px micro / 12px+ caption).`,
    ` */`,
    "",
  ].join("\n");

  const parts = [
    banner,
    "/* === Reader Base Reading Rules (styles.css) === */\n",
    scopeCss(readingBaseRaw, ".kdna-reader-surface"),
    "\n\n/* === Reader Overview & Modular Judgment Cards (overview.css) === */\n",
    scopeCss(overviewRaw, ".kdna-reader-surface"),
    "\n\n/* === Reader Specimen Atlas & Asset Subpages (reading-pages.css) === */\n",
    scopeCss(readingPagesRaw, ".kdna-reader-surface"),
    "\n\n/* === Reader View Style Swatch Selector (styles.css) === */\n",
    scopeCss(viewStyleRaw, ".kdna-view-style-settings"),
    "\n",
  ];

  const output = parts.join("");
  if (GENERATION_LABEL_RE.test(output)) {
    throw new Error("Naming gate violation detected in generated kdnaReaderUpstream.css");
  }
  return output;
}

function main() {
  const { sourceDir, release } = parseArgs(process.argv.slice(2));
  const manifest = JSON.parse(fs.readFileSync(MANIFEST_PATH, "utf8"));
  const guiPkg = JSON.parse(fs.readFileSync(path.join(GUI_ROOT, "package.json"), "utf8"));

  const pinnedPackages = {
    "@aikdna/kdna-core": guiPkg.dependencies["@aikdna/kdna-core"],
    "@aikdna/kdna-read": guiPkg.dependencies["@aikdna/kdna-read"],
    "@noble/hashes": guiPkg.dependencies["@noble/hashes"],
    "@noble/ciphers": guiPkg.dependencies["@noble/ciphers"],
  };

  // Update release & pinned package versions
  manifest.upstream = {
    source: `KDNA Reader ${release} (Apache-2.0)`,
    license: "Apache-2.0",
    release,
    pinnedPackages,
  };
  manifest.pinnedPackages = pinnedPackages;

  // Register Work's minimal deterministic patches
  manifest.patchRegistry = {
    ...manifest.patchRegistry,
    "work-view-style-bridge": {
      summary: "Import resolveViewStyle and onViewStyleChange from Work's pure view-styles.mjs instead of Reader's standalone settings.mjs.",
      upstreamFeedback: true,
    },
    "work-css-fullscreen-icons": {
      summary: "Replace inline SVG fullscreen icons in specimen-view.js with pure CSS geometric span icons so sanitizeReaderHtml keeps svg tags completely banned.",
      upstreamFeedback: true,
    },
    "work-kdna-read-model-view-import": {
      summary: "Import projectModelView and MODEL_VIEW_CONTRACT from '@aikdna/kdna-read' root entry matching @aikdna/kdna-read@0.14.0 package exports.",
      upstreamFeedback: false,
    },
    "work-strip-private-pkg-comment": {
      summary: "Strip private package specifier reference from one comment line in unlock-adapter.mjs (zero behavioral change) to uphold public-surface hygiene.",
      upstreamFeedback: true,
    },
    "extracted-view-styles": {
      summary: "Extract pure L1-L4 Light and D1-D4 Dark view-style constants, swatch metadata, normalizers, and document attribute bridge from Reader settings.mjs and index.html.",
      upstreamFeedback: true,
    },
    "extracted-judgment-overview": {
      summary: "Extract pure Judgment reading overview renderer (folio header, hero statement, drawer toggle-all toolbar, modular cards) and drawer sync helpers from Reader app.js.",
      upstreamFeedback: true,
    },
    "extracted-mode-transition": {
      summary: "Extract pure FLIP/WAAPI dual-mode transition helper supporting scoped embedded containers and prefers-reduced-motion from Reader app.js.",
      upstreamFeedback: true,
    },
  };
  manifest.patchRegistry["extracted-app-js-710-784-reading-sections"].summary =
    `Extract pure reading-section header and issue-depth helpers (kdna.reading-sections/1 extension, explicit sections, group labels, whitepaper fallback) from the KDNA Reader ${release} reading-section resolver without shell DOM coupling.`;

  // Ensure pure sibling modules introduced upstream (unlock-envelope-core.mjs) are tracked cleanly
  const ensureVerbatimFiles = [
    {
      localPath: "unlock-envelope-core.mjs",
      upstreamPath: "src/protection/unlock-envelope-core.mjs",
      afterLocalPath: "kdna-envelope-aead.mjs",
    },
  ];
  for (const spec of ensureVerbatimFiles) {
    if (!manifest.files.some((f) => f.localPath === spec.localPath)) {
      const insertAfter = manifest.files.findIndex((f) => f.localPath === spec.afterLocalPath);
      const record = {
        localPath: spec.localPath,
        upstreamPath: spec.upstreamPath,
        mode: "verbatim",
        upstreamSha256: "",
        localSha256: "",
        bytes: 0,
        patches: [],
      };
      if (insertAfter >= 0) manifest.files.splice(insertAfter + 1, 0, record);
      else manifest.files.push(record);
    }
  }

  // Files whose previous Work patches (e.g. 16 MiB ceiling) are now upstream verbatim
  const upstreamedToVerbatim = new Set(["read-host.mjs", "protected-read-host.mjs"]);

  const patchers = new Map([
    ["current-view-model.mjs", { fn: patchCurrentViewModel, patches: ["work-flat-import", "work-judgment-exception-when"] }],
    ["unlock-adapter.mjs", { fn: patchUnlockAdapter, patches: ["work-strip-private-pkg-comment"] }],
    ["read-source.mjs", { fn: patchReadSource, patches: ["work-kdna-read-model-view-import", "work-vite-protected-sdk"] }],
    ["public-read-worker.mjs", { fn: patchPublicReadWorker, patches: ["work-worker-source-import", "work-16mib-file-ceiling"] }],
    ["read-worker-client.mjs", { fn: patchReadWorkerClient, patches: ["work-worker-factory-support"] }],
    ["specimen-view.js", { fn: patchSpecimenView, patches: ["work-view-style-bridge", "work-css-fullscreen-icons", "work-naming-gate-comment"] }],
    ["reading-language.js", { fn: patchReadingLanguage, patches: ["work-flat-import", "work-judgment-exception-when"] }],
    ["i18n.mjs", { fn: patchI18n, patches: ["work-language-bridge"] }],
  ]);

  const frozenPath = manifest.frozenEnvelopeModule?.path;
  const frozenSha = manifest.frozenEnvelopeModule?.sha256;

  // Sync every tracked file
  for (const entry of manifest.files) {
    const upFull = path.join(sourceDir, entry.upstreamPath);
    if (!fs.existsSync(upFull)) {
      throw new Error(`Missing upstream file: ${upFull}`);
    }
    const upBytes = fs.readFileSync(upFull);
    const upSha = sha256Of(upBytes);
    const localFull = path.join(CORE_DIR, entry.localPath);

    if (entry.localPath === frozenPath && frozenSha && upSha !== frozenSha) {
      throw new Error(`Frozen RFC-0018 module ${frozenPath} drifted upstream (got ${upSha}, expected ${frozenSha})`);
    }

    if (entry.mode === "extracted") {
      const localBytes = fs.readFileSync(localFull);
      entry.upstreamSha256 = upSha;
      entry.localSha256 = sha256Of(localBytes);
      entry.bytes = localBytes.length;
      continue;
    }

    if (upstreamedToVerbatim.has(entry.localPath)) {
      entry.mode = "verbatim";
      entry.patches = [];
    }

    if (patchers.has(entry.localPath)) {
      const { fn, patches } = patchers.get(entry.localPath);
      const patched = fn(upBytes.toString("utf8"));
      if (GENERATION_LABEL_RE.test(patched)) {
        throw new Error(`Naming gate violation detected in patched ${entry.localPath}`);
      }
      const outBytes = Buffer.from(patched, "utf8");
      fs.writeFileSync(localFull, outBytes);
      entry.mode = "patched";
      entry.upstreamSha256 = upSha;
      entry.localSha256 = sha256Of(outBytes);
      entry.bytes = outBytes.length;
      entry.patches = patches;
    } else if (entry.mode === "verbatim") {
      if (GENERATION_LABEL_RE.test(upBytes.toString("utf8"))) {
        throw new Error(`Naming gate violation detected in verbatim ${entry.localPath}`);
      }
      fs.writeFileSync(localFull, upBytes);
      entry.upstreamSha256 = upSha;
      entry.localSha256 = upSha;
      entry.bytes = upBytes.length;
      entry.patches = [];
    } else {
      // Unchanged patched files (read-view-model.mjs, read-session.mjs, labels-i18n.mjs, problem-navigation.js)
      const localBytes = fs.readFileSync(localFull);
      entry.upstreamSha256 = upSha;
      entry.localSha256 = sha256Of(localBytes);
      entry.bytes = localBytes.length;
    }
  }

  // Ensure the 3 newly extracted modules are tracked in manifest.files
  const extraExtracted = [
    {
      localPath: "view-styles.mjs",
      upstreamPath: "src/renderer/settings.mjs",
      patches: ["extracted-view-styles"],
    },
    {
      localPath: "judgment-overview.mjs",
      upstreamPath: "src/renderer/app.js",
      patches: ["extracted-judgment-overview"],
    },
    {
      localPath: "mode-transition.mjs",
      upstreamPath: "src/renderer/app.js",
      patches: ["extracted-mode-transition"],
    },
  ];
  for (const spec of extraExtracted) {
    const upSha = sha256Of(fs.readFileSync(path.join(sourceDir, spec.upstreamPath)));
    const localBytes = fs.readFileSync(path.join(CORE_DIR, spec.localPath));
    const record = {
      localPath: spec.localPath,
      upstreamPath: spec.upstreamPath,
      mode: "extracted",
      upstreamSha256: upSha,
      localSha256: sha256Of(localBytes),
      bytes: localBytes.length,
      patches: spec.patches,
    };
    const idx = manifest.files.findIndex((f) => f.localPath === spec.localPath);
    if (idx >= 0) manifest.files[idx] = record;
    else manifest.files.push(record);
  }

  // Write auto-scoped upstream CSS
  const upstreamCss = buildUpstreamCss(sourceDir, release);
  fs.writeFileSync(UPSTREAM_CSS_OUT, upstreamCss, "utf8");
  const upstreamCssBytes = Buffer.from(upstreamCss, "utf8");
  manifest.upstreamStylesheet = {
    path: "src/components/KdnaEmbeddedReader/kdnaReaderUpstream.css",
    sha256: sha256Of(upstreamCssBytes),
    bytes: upstreamCssBytes.length,
    sources: [
      "src/renderer/styles.css",
      "src/renderer/overview.css",
      "src/renderer/reading-pages.css",
    ],
  };

  // Save manifest
  fs.writeFileSync(MANIFEST_PATH, `${JSON.stringify(manifest, null, 2)}\n`, "utf8");

  console.log(
    JSON.stringify({
      ok: true,
      release,
      trackedFiles: manifest.files.length,
      upstreamCssBytes: upstreamCssBytes.length,
      upstreamCssSha256: manifest.upstreamStylesheet.sha256,
    }),
  );
}

main();
