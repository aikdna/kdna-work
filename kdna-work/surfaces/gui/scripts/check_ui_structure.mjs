// A narrow ownership gate, not an automatic design score or a route coverage claim.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";
// **F-21（第 39 回合）**：字号档位＋"低于 caption 标尺"的冻结账（纯函数 + 冻结数据，可注入自测）。
import { checkFontTiers, checkSharedTextTiers } from "./font_scale_census.mjs";

const ownedClasses = new Set(["page-drag-strip", "page-title-slot", "page-back-slot", "page-title", "page-back", "page-action", "page-actions"]);

/** **必须随列宽的受限块**（2026-09-27 第 24 回合升级为机器闸门；第 27 回合扩到第三个）。
 *
 *  三个成员（同一形状，已复发三次）：`.turn-progress`（第 24 回合）、`.assistant-connection`（同回合）、
 *  `.bubble-user`（第 27 回合，F-08：外面那层 `max-w-[78%] self-end` 是 fit-content，里面这层默认
 *  `items-end` 不 stretch ⇒ 退化成内容宽，机器 JSON 每行一键 ⇒ 本体 256 而外层允许 599）。
 *
 *  形状（同一形状已复发两次）：块里写了 `max-width: …; margin: 0 auto;`，而它所在的父层是**列方向** flex
 *  （`.main-chat`＝`styles.css:415`、`.main-column`＝`styles.css:3176` 都是 `flex-direction: column`）
 *  ⇒ `align-self: stretch` 被**行内 auto 外边距**吃掉 ⇒ 块退化成**内容宽**：
 *  实测 `.turn-progress` `x670 w123 h21`（一条 123px 薄片）、`.assistant-connection` ~245px 贴左缘、字断在词中。
 *  所以这两个块**必须有宽度基准**（`width: 100%`／`inline-size`）。允许写在**任何一条**命中它们的规则里
 *  （后来只改 padding/margin 的覆盖规则不算没有基准）。
 */
export const COLUMN_WIDTH_BLOCKS = [".turn-progress", ".assistant-connection", ".bubble-user"];

/** 选择器表里出现过某个块的规则体（`.a, .b {}` 也算）。 */
function bodiesFor(cssText, block) {
  const bodies = [];
  for (const match of cssText.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const selectors = match[1].split(",").map((part) => part.trim().split(/\s+/).pop());
    if (selectors.includes(block)) bodies.push(match[2]);
  }
  return bodies;
}

/** **930（2026-09-30，Owner 原生窗口反向例）· 回应区只有一个高度上限**。
 *
 *  反向例：外框 `.conversation-response-dock{max-height:min(38dvh,320px)}` 与里面的
 *  `.approval-prev{max-height:42vh}` **内层上限大于外层** ⇒ 任何 >5 行的预览一展开，卡片就比
 *  回应区高，回应区开始滚动，把**卡片自己的标题与上边框滚出可视范围**（看起来像被撕开）。
 *
 *  判据＝源码里必须**同时**有这三件可核事实（缺一件就红，负向＝把任一件换回旧写法）：
 *    ① 回应区把上限**发布成变量**（`--response-dock-max`）并用它当自己的 `max-height`；
 *    ② 回应区里的卡片**按这个变量定高**（`max-height:calc(var(--response-dock-max) …)`）；
 *    ③ 回应区里的预览**不再自带视口上限**（`max-height:none`）——它的高度随卡片走。
 *    ④ **930 续（记录卡同形残余）**：员工工作记录经 portal 挂进 `.conversation-record-responses`
 *      的卡**也必须按同一个变量定高**——它以前没有上限，卡头会被同一个回应区滚出去。
 *
 *  纯函数（吃一段 CSS 文本）⇒ 可用旧样式做注入式**负向对照**（见 `.test.mjs`）。
 */
export function checkResponseDockCaps(cssText, filename = "styles.css") {
  // 注释先剥掉：这一族判据钉的是**整条选择器**，而块注释会黏在选择器前面。
  const rules = [...cssText.replace(/\/\*[\s\S]*?\*\//g, "").matchAll(/([^{}]+)\{([^{}]*)\}/g)].map((match) => ({
    selectors: match[1].split(",").map((part) => part.trim().replace(/\s+/g, " ")),
    body: match[2],
  }));
  const problems = [];
  const dock = rules.find((rule) => rule.selectors.includes(".conversation-response-dock"));
  if (!dock
    || !/--response-dock-max\s*:/.test(dock.body)
    || !/(^|;)\s*max-height\s*:\s*var\(--response-dock-max\)\s*(;|$)/.test(dock.body)) {
    problems.push(`${filename} UI_RESPONSE_DOCK_CAP: .conversation-response-dock 必须把上限发布成 --response-dock-max，并用它当自己的 max-height`);
  }
  const card = rules.some((rule) => rule.selectors.includes(".conversation-response-dock .conversation-current-responses > *")
    && /(^|;)\s*max-height\s*:\s*calc\(var\(--response-dock-max\)/.test(rule.body));
  if (!card) {
    problems.push(`${filename} UI_RESPONSE_CARD_CAP: 回应区里的卡片必须按 --response-dock-max 定高——内层上限不许大于外层`);
  }
  // ④ 记录卡（portal 进 `.conversation-record-responses` 的那张）用的是**同一条**上限，不是第二套。
  const recordCard = rules.some((rule) => rule.selectors.some((selector) =>
    /^\.conversation-response-dock \.conversation-record-response > \.inbox-item-card$/.test(selector))
    && /(^|;)\s*max-height\s*:\s*calc\(var\(--response-dock-max\)/.test(rule.body));
  if (!recordCard) {
    problems.push(`${filename} UI_RESPONSE_RECORD_CARD_CAP: 员工工作记录那张卡也必须按 --response-dock-max 定高——否则它会长出回应区，把卡头滚出去`);
  }
  // 选择器只要**落在回应区里的 `.approval-prev`** 上就算（写 `.conversation-response-dock .approval-prev`
  // 还是 `.conversation-response-dock … .approval-prev` 都行——判据是"这一条把它的自带上限关掉"）。
  const preview = rules.some((rule) => rule.selectors.some((selector) => /^\.conversation-response-dock\b.*\.approval-prev$/.test(selector))
    && /(^|;)\s*max-height\s*:\s*none\s*(;|$)/.test(rule.body));
  if (!preview) {
    problems.push(`${filename} UI_RESPONSE_PREVIEW_CAP: 回应区里的 .approval-prev 不许再自带视口上限（它必须随卡片定高，而不是 42vh）`);
  }
  return problems;
}

/** 纯函数：喂一段 CSS 文本 ⇒ 返回错误表（**可注入**，见 `check_ui_structure.test.mjs` 的自测）。 */
export function checkColumnWidthBlocks(cssText, filename = "styles.css") {
  const errors = [];
  for (const block of COLUMN_WIDTH_BLOCKS) {
    const bodies = bodiesFor(cssText, block);
    if (!bodies.length) { errors.push(`${filename} UI_CENTERED_BLOCK_MISSING: ${block} 在样式表里找不到`); continue; }
    const ok = bodies.some((body) => /(^|;)\s*(width|inline-size)\s*:\s*(100%|stretch|fit-content)/.test(body));
    if (!ok) errors.push(`${filename} UI_CENTERED_BLOCK_WIDTH: ${block} 是列方向 flex 里的居中块，必须带宽度基准（width: 100%）——否则退化成内容宽`);
  }
  return errors;
}

// F-01 describes a nesting invariant, not one spelling of className. Resolve
// bounded literal/conditional class expressions and inspect the actual JSX tree.
export function checkMainColumnStructure(text) {
  const source = ts.createSourceFile("App.tsx", text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  function variants(node) {
    if (!node) return [];
    if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) return [node.text];
    if (ts.isJsxExpression(node) || ts.isParenthesizedExpression(node)) return variants(node.expression);
    if (ts.isConditionalExpression(node)) return [...variants(node.whenTrue), ...variants(node.whenFalse)];
    if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.PlusToken) {
      const left = variants(node.left), right = variants(node.right);
      if (left.length * right.length > 32) return [];
      return left.flatMap(a => right.map(b => a + b));
    }
    return [];
  }
  function hasClass(node, token) {
    if (!ts.isJsxElement(node)) return false;
    const attribute = node.openingElement.attributes.properties.find(item => ts.isJsxAttribute(item) && item.name.getText(source) === "className");
    const values = variants(attribute?.initializer);
    return values.length > 0 && values.every(value => value.split(/\s+/).includes(token));
  }
  const bodies = [];
  function visit(node) {
    if (hasClass(node, "main-chat-body")) bodies.push(node);
    ts.forEachChild(node, visit);
  }
  visit(source);
  if (bodies.length !== 1) return false;
  const body = bodies[0];
  const columns = body.children.filter(child => hasClass(child, "main-column"));
  return columns.length === 1
    && columns[0].children.some(child => hasClass(child, "main-scroll"))
    && !body.children.some(child => hasClass(child, "main-scroll"));
}
/** **W15 · 验收断言化**（顾问清单 §五 W15，2026-09-27）：把 W1–W14 **已达成的验收条目**逐条改写成
 *  **机器可判断言**，就落在本闸门族里（只**读**源码／样式／词条，**不动任何界面文件**）。
 *
 *  每条＝「哪一条验收（W/F 编号）＋这一条在源码里的可核事实」。返回问题清单（空 ⇒ 绿）。
 *  **负向**：把面板项目级卡标题 `进度` 改成 `进展`（`locales/zh.ts` 的 `rail.progress`）⇒ 第 11 条必红。
 */
export const WORKLIST_ACCEPTANCES = [
  ["定稿⑨面归一", "src/App.tsx", /rawSurface === "employee" \? "session"/],
  ["F-01内容列一列", "src/App.tsx", { test: checkMainColumnStructure }],
  ["F-01一列样式", "src/styles.css", /\.main-column\s*\{[^}]*flex-direction:\s*column/s],
  ["F-08气泡宽度基准", "src/styles.css", /\.bubble-user\s*\{[^}]*width:\s*100%/s],
  ["F-29分隔符唯一来源", "src/projectView.ts", /export function memberRoleSuffixOf/],
  ["F-29显示串唯一来源", "src/projectView.ts", /export function memberDisplayTextOf/],
  ["F-29四落点复用①", "src/components/EmployeePanel.tsx", /memberRoleSuffixOf\(/],
  ["F-29四落点复用②", "src/components/ProjectNavigation.tsx", /memberRoleSuffixOf\(/],
  ["V-run95卡与看板同主题", "src/railCards.ts", /export function panelCardsOf/],
  ["F-09派单消息人话化", "src/components/Transcript.tsx", /dispatchPromptOf/],
  ["F-09原始载荷折叠", "src/components/Transcript.tsx", /data-testid="dispatch-raw"/],
  ["F-13等待句", "src/locales/zh.ts", /waitingOn: "等待〈\{\{task\}\}〉完成"/],
  ["F-05对勾只在完成时", "src/locales/zh.ts", /planDone: "计划 \{\{done\}\}/],
  ["F-05未完成不带勾", "src/locales/zh.ts", /plan: "计划 \{\{done\}\}/],
  ["F-10②项目级卡标题", "src/locales/zh.ts", /progress: "进度"/],
  // Employee work now uses the shared activity block. Check its actual idle gate,
  // not the removed App-local variable from the old detached plan row.
  ["F-28空闲不显示本轮进度", "src/components/AssistantActivity.tsx", /if\s*\(\s*!running\s*&&\s*!pending\s*\)\s*return null/],
  ["F-11中断原因入口", "src/components/EmployeePanel.tsx", /task-reason-/],
  ["F-12状态同一处推导", "src/projectBoard.ts", /export function taskStateOf/],
  ["Q2甲依赖唯一点", "src/projectBoard.ts", /export function chainKeyOf/],
  ["F-19会话标题取那件活", "../../coworker/server/manager.py", /def _session_title_of/],
  /* ── P2 小批（2026-09-27 第 37 回合：F-20／F-22／F-23）────────────────────────────────────
     **负向**：① 把 `itemsFromMessages.ts` 里那句改回内联英文兜底 `"unknown"` ⇒ 「F-20错误行人话」必红；
     ② 把 `Transcript.tsx` 的 `notice-original` 折叠摘掉 ⇒ 「F-20机器原文只进折叠」必红；
     ③④ F-22 已由 2026-10-03 Owner 明确更正：账号保留身份入口，移除未登录解释小字。
     ⑤ 把 `service.py` 的判名字函数去掉调用 ⇒ 「F-23同项目不许重名」必红。 */
  ["F-20错误行人话", "src/itemsFromMessages.ts", /tr\("notice\.unknownError", "unknown error"\)/],
  ["F-20机器原文只进折叠", "src/components/Transcript.tsx", /data-testid="notice-original"/],
  ["F-22账号身份入口保留", "src/components/Sidebar.tsx", /data-testid="account-row"/],
  ["F-22未登录无额外说明", "src/components/Sidebar.tsx", {test: source => !/data-testid="account-pending-note"|t\("shell\.accountPending"\)/.test(source)}],
  ["F-23同项目不许重名", "../../coworker/projects/service.py", /_reject_duplicate_member_name\(\n\s*project, agent\.name/],
  // **W25 前置（第 68 回合）**：行菜单**一处实现、两处复用**（会话行／员工行都从 `./RowMenu` 取）。
  ["W25行菜单两处复用①", "src/components/Sidebar.tsx", /from "\.\/RowMenu"/],
  ["W25行菜单两处复用②", "src/components/EmployeePanel.tsx", /from "\.\/RowMenu"/],
  // **第 82 回合 · 行菜单的"键盘／触屏可达"**（V2 复验揪出的候选缺陷）：那颗 `⋮` 原来只有
  // `hidden group-hover:flex` —— **键盘到不了（`display:none` 不进 Tab 序）**、**触屏到不了（没有 hover）**。
  // 三条源码可核事实：① 键盘档（`group-focus-within:flex`）；② 触屏档（`no-hover:flex`）；③ 项目带那两行**带 `group`**
  // （缺 `group` 时前两条是**死类**——第 82 件的读数就是这么发现的）。
  // ⚠️ 判据钉在**那一行 class 表达式**上（不是裸词）：注释里出现同样的词不算数——本件第一版就是
  // 这么被自己的注入负向抓出来的（删词删在注释上，闸门照样绿）。
  ["F-25行菜单键盘档", "src/components/RowMenu.tsx",
   /\(open \? "flex" : "hidden group-hover:flex group-focus-within:flex no-hover:flex"\)/],
  ["F-25行菜单触屏档", "src/components/RowMenu.tsx",
   /\(open \? "flex" : "hidden group-hover:flex group-focus-within:flex no-hover:flex"\)/],
  ["F-25触屏变体已定义", "tailwind.config.js", /addVariant\("no-hover",\s*"@media \(hover: none\)"\)/],
  ["F-25项目行带group", "src/components/ProjectsRail.tsx", /\+\s*"group"\}/],
  ["F-25成员行带group", "src/components/ProjectsRail.tsx", /className="group flex items-center gap-2 pl-6/],
  // 负向对照（人工可复核）：把任一处换回内联的 ⋮ ＋ 面板 ⇒ 上面两条必红，且
  // `checkSingleRowMenu` 的实现处数会变成 2 ⇒ `UI_ROW_MENU_SINGLE` 也红。
];

/** **W25 前置（2026-09-27 第 68 回合）· 行菜单只许有一处实现**。
 *
 *  第 26 件立的行规范（**1 个常显动作 ＋ hover 的 `⋮` ＋ 右键同一个菜单 ＋ 不可逆动作二次确认**）
 *  原来在 `Sidebar.tsx`（会话行）与 `EmployeePanel.tsx`（员工行）里**各写了一遍**——两份实现
 *  就是下一次漂移的起点（一份加了 Escape 关闭、另一份没加，就是这么分叉的）。本闸门把
 *  「**那颗 `⋮` ＋ 那个固定定位的菜单面板**」钉成**一处**：判据＝源码里**同时**出现
 *  `aria-haspopup="menu"` 与 `fixed inset-0 z-40` 的文件**只能有一个**（＝`components/RowMenu.tsx`）。
 *
 *  纯函数（吃 `{path,text}[]`）⇒ 可以注入夹具做**负向对照**（塞第二份实现 ⇒ 必红）。
 */
export const ROW_MENU_OWNER = "src/components/RowMenu.tsx";
// 两颗"指纹"必须**同时**出现才算一处行菜单实现：那颗 `⋮`（`aria-haspopup="menu"`）与
// **行菜单那个固定定位面板**（`w-40` 那一串 —— 组过滤器那份是 `w-56`／`absolute`，不算行菜单）。
const ROW_MENU_KEBAB = /aria-haspopup="menu"/;
const ROW_MENU_POPOVER = /fixed z-50 w-40 rounded-xl border border-line bg-panel shadow-xl py-1/;
export function checkSingleRowMenu(files) {
  const owners = files
    .filter(({ path: file, text }) => ROW_MENU_KEBAB.test(text) && ROW_MENU_POPOVER.test(text))
    // `desktop` 侧的 mock 不算：闸门只认产品面（`src/`）下的源码。
    .map(({ path: file }) => file.replaceAll("\\", "/"));
  const problems = [];
  if (owners.length !== 1 || owners[0] !== ROW_MENU_OWNER) {
    problems.push(
      "UI_ROW_MENU_SINGLE: 行菜单（⋮ ＋ 固定定位面板）必须只有一处实现 "
      + `${ROW_MENU_OWNER}，今天读到：${owners.length ? owners.join(", ") : "（一处都没有）"}`,
    );
  }
  return problems;
}

/** 逐条读源码做**内容断言**（读得到、不匹配 ⇒ 报红）。`readFile` 可注入（自测用）。 */
export function checkWorklistAcceptances(baseDir, readFile) {
  const problems = [];
  for (const [label, file, pattern] of WORKLIST_ACCEPTANCES) {
    let text = "";
    try { text = readFile(file); }
    catch { problems.push(`UI_RETROSPECTIVE: ${label} —— 读不到 ${file}`); continue; }
    if (!pattern.test(text)) problems.push(`UI_RETROSPECTIVE: ${label} —— ${file} 里不再满足这个可核事实`);
  }
  return problems;
}
export function checkSource(text, filename) {
  if (filename.replaceAll("\\", "/") === "components/PageShell.tsx") return [];
  const source = ts.createSourceFile(filename, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const errors = [];
  function visit(node) {
    if (ts.isJsxAttribute(node) && node.name.getText(source) === "className" && node.initializer) {
      function literals(child) {
        if (ts.isStringLiteral(child) || ts.isNoSubstitutionTemplateLiteral(child) || ts.isTemplateHead(child) || ts.isTemplateMiddle(child) || ts.isTemplateTail(child)) {
          for (const token of child.text.split(/\s+/)) {
            if (["kdna-space-home", "kdna-detail-back"].includes(token)) {
              const {line} = source.getLineAndCharacterOfPosition(node.getStart(source));
              errors.push(`${filename}:${line + 1} UI_RETIRED_BODY_BACK: use PageBack instead of the retired body return`);
            }
            if (ownedClasses.has(token)) {
              const {line} = source.getLineAndCharacterOfPosition(node.getStart(source));
              errors.push(`${filename}:${line + 1} UI_CHROME_OWNER: ${token} belongs to PageShell; use its exported components`);
            }
          }
        }
        ts.forEachChild(child, literals);
      }
      literals(node.initializer);
    }
    ts.forEachChild(node, visit);
  }
  visit(source);
  return errors;
}
function scan(dir, base = dir) {
  return fs.readdirSync(dir, {withFileTypes: true}).flatMap(entry => {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) return scan(full, base);
    if (!entry.name.endsWith(".tsx") || /\.(test|spec)\.tsx$/.test(entry.name)) return [];
    return checkSource(fs.readFileSync(full, "utf8"), path.relative(base, full));
  });
}
if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const errors = scan(fileURLToPath(new URL("../src/", import.meta.url)));
  // **CSS 闸门**（第 24 回合）：列方向 flex 里的两个居中块必须带宽度基准——扫 src 下每一份 .css。
  const cssDir = fileURLToPath(new URL("../src/", import.meta.url));
  const cssFiles = [];
  (function walk(dir) {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) walk(full);
      else if (entry.name.endsWith(".css")) cssFiles.push(full);
    }
  })(cssDir);
  const cssText = cssFiles.map((file) => fs.readFileSync(file, "utf8")).join("\n");
  errors.push(...checkColumnWidthBlocks(cssText, "src/**/*.css"));
  // **930**：回应区／卡片／预览的高度上限只能有一个来源（见 checkResponseDockCaps）。
  const dockProblems = checkResponseDockCaps(cssText, "src/**/*.css");
  errors.push(...dockProblems);
  console.log(`930 回应区上限: 外框／卡片／预览同一来源 · 红的 ${dockProblems.length}`);
  // **F-21 · 字号档位闸门**（第 39 回合）：低于 caption（12px）的字号只许是 micro（11px）或
  // 在冻结账里；档位外的裸 px（新增）⇒ 红，账里修好却没剪 ⇒ 也红。扫 CSS 的 `font-size` 与
  // TSX 的 `text-[Npx]`（演示 mock `.hiw-*` 与图标字形在放行名单里）。
  const tierFiles = [];
  const guiRoot = fileURLToPath(new URL("../", import.meta.url));
  (function walkTiers(dir) {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) { walkTiers(full); continue; }
      if (!/\.(css|tsx|ts)$/.test(entry.name) || /\.(test|spec)\./.test(entry.name)) continue;
      // 键里的路径要跟冻结账一致（`src/...`，相对 gui 根），否则整账对不上。
      tierFiles.push({ path: path.relative(guiRoot, full).split(path.sep).join("/"),
                       text: fs.readFileSync(full, "utf8") });
    }
  })(cssDir);
  const tierProblems = checkFontTiers(tierFiles);
  errors.push(...tierProblems);
  console.log(`F-21 font tiers: 扫 ${tierFiles.length} 个源文件（CSS font-size ＋ TSX text-[Npx]）· 红的 ${tierProblems.length}`);
  // **W25 前置 · 行菜单只许一处实现**（第 68 回合）：会话行与员工行共用 `components/RowMenu.tsx`。
  const rowMenuProblems = checkSingleRowMenu(
    tierFiles.filter(({ path: file }) => file.endsWith(".tsx")),
  );
  errors.push(...rowMenuProblems);
  console.log(`W25 行菜单: 实现处数 ${rowMenuProblems.length ? "≠1（红）" : "1"} · ${ROW_MENU_OWNER}`);
  // **同句同档**（第 43 回合）：上面那条只管"档位**合法**"，拦不住"该 12 的地方写了 11"——
  // 这一条盯的是"**同一句话在所有渲染点必须同一档**"（V run98 的 `InboxItemCard.tsx:374` 就是那么漏的）。
  const sharedProblems = checkSharedTextTiers(tierFiles);
  errors.push(...sharedProblems);
  console.log(`F-21 同句同档: 2 组 / 5 处渲染点 · 红的 ${sharedProblems.length}`);
  console.log("F-21 闸门口径：只管『档位合法』；『该用哪一档』靠 ①同句同档 ②逐处归属表（doc §四/§五）");
  // **W15**：W1–W14 已达成验收的机器化断言（只读源码/样式/词条；断言数只增不减）。
  const w15 = checkWorklistAcceptances(guiRoot, (rel) => fs.readFileSync(path.join(guiRoot, rel), "utf8"));
  errors.push(...w15);
  console.log(`W15 acceptance assertions: ${WORKLIST_ACCEPTANCES.length}（红的 ${w15.length}）`);
  if (errors.length) { console.error(errors.join("\n")); process.exitCode = 1; }
  else console.log("UI structure: shared chrome ownership + column-width blocks passed (literal JSX classes; runtime routes checked separately)");
}
