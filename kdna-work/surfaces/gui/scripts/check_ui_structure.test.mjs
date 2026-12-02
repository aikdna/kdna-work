import {test} from "node:test";
import assert from "node:assert/strict";
import {
  checkColumnWidthBlocks,
  checkMainColumnStructure,
  checkResponseDockCaps,
  checkSingleRowMenu,
  checkSource,
  checkWorklistAcceptances,
  ROW_MENU_OWNER,
} from "./check_ui_structure.mjs";
import {readFileSync, readdirSync} from "node:fs";
import path from "node:path";
import {fileURLToPath} from "node:url";
import {
  checkFontTiers,
  checkSharedTextTiers,
  FONT_TIERS,
  resolveTierPx,
  SHARED_TEXT_TIERS,
  SUB_CAPTION_FONT_CENSUS,
} from "./font_scale_census.mjs";

test("shared components and unrelated content are allowed", () => {
  assert.deepEqual(checkSource('<PageShell><PageTitle>Tasks</PageTitle><div className="panel"/></PageShell>', 'components/NewPage.tsx'), []);
});

test("F-28 checks the shared activity's idle gate after the detached plan row was removed", () => {
  const guiRoot = fileURLToPath(new URL("../", import.meta.url));
  const read = rel => readFileSync(`${guiRoot}${rel}`, "utf8");
  assert.deepEqual(checkWorklistAcceptances(guiRoot, read), []);
  const failed = checkWorklistAcceptances(guiRoot, rel => rel === "src/components/AssistantActivity.tsx"
    ? read(rel).replace('if(!running&&!pending)return null;', '') : read(rel));
  assert.ok(failed.some(issue => issue.includes("F-28空闲不显示本轮进度")));
});
test("only exact canonical owner may implement the chrome", () => {
  const code = '<h1 className="page-title"/>';
  assert.deepEqual(checkSource(code, 'components/PageShell.tsx'), []);
  assert.equal(checkSource(code, 'components/alternate/PageShell.tsx').length, 1);
});
test("copied toolbar and back-row classes are refused", () => {
  assert.equal(checkSource('<div className="page-drag-strip extra"><button className={"page-back"}/></div>', 'NewPage.tsx').length, 2);
});
test("conditional and template literal copies are refused", () => {
  assert.equal(checkSource('<h1 className={active ? "page-title" : "muted"}/><div className={`page-actions ${extra}`}/>', 'NewPage.tsx').length, 2);
});
test("comments and similarly named classes are not false positives", () => {
  assert.deepEqual(checkSource('// page-title\nconst x = <div className="page-title-description"/>;', 'NewPage.tsx'), []);
});
test("the original body return class cannot bypass the new component rule", () => {
  for (const className of ["kdna-space-home", "kdna-detail-back"]) {
    assert.match(checkSource(`<button className="${className}">Back</button>`, 'OldPage.tsx')[0], /UI_RETIRED_BODY_BACK/);
  }
});

test("F-01 validates the record column with static or conditional class names", () => {
  const content = '<div className="main-scroll">records</div>';
  assert.equal(checkMainColumnStructure(`<div className="main-chat-body"><div className="main-column">${content}</div><EmployeePanel/></div>`), true);
  assert.equal(checkMainColumnStructure(`<div className={"main-chat-body" + (employee ? " employee-work-body" : "")}><div className={"main-column" + (employee ? " employee-work-column" : "")}>${content}</div><EmployeePanel/></div>`), true);
});

test("F-01 rejects removed columns, sibling records and comment-only class names", () => {
  assert.equal(checkMainColumnStructure('<div className="main-chat-body"><div className="main-scroll">records</div><EmployeePanel/></div>'), false);
  assert.equal(checkMainColumnStructure('<div className="main-chat-body"><div className="main-column"/><div className="main-scroll">records</div></div>'), false);
  assert.equal(checkMainColumnStructure('// className="main-column"\nconst x = <div className="main-chat-body"/>;'), false);
  assert.equal(checkMainColumnStructure('<div className="main-chat-body"><div className={employee ? "main-column" : "wrong"}><div className="main-scroll">records</div></div></div>'), false);
});

// **第 24 回合（2026-09-27）的机器闸门 ＋ 注入式自测**：列方向 flex 里的居中块
// （`.turn-progress`／`.assistant-connection`）**必须带宽度基准**——只有 `max-width` ＋ `margin:auto`
// 时它会退化成内容宽（实测 123px 薄片／245px 贴左缘、字断在词中）。
test("a centered block without a width basis is refused (injected fixture ⇒ must go red)", () => {
  const bad = ".turn-progress { max-width: 48rem; margin: 0 auto 4px; padding: 0 24px; }\n"
    + ".assistant-connection { width: 100%; max-width: 720px; margin: 0 auto 18px; }\n"
    + ".bubble-user { padding: 0; }";
  const errors = checkColumnWidthBlocks(bad, "fixture.css");
  // **两份**缺基准（`.turn-progress` 与 `.bubble-user`）⇒ 都必红；`.assistant-connection` 那份带了基准 ⇒ 绿。
  assert.equal(errors.length, 2);
  assert.match(errors.join("\n"), /UI_CENTERED_BLOCK_WIDTH: \.turn-progress/);
  assert.match(errors.join("\n"), /UI_CENTERED_BLOCK_WIDTH: \.bubble-user/);
  // 同一条规则**带上**宽度基准 ⇒ 绿（这正是本单落下的那处改动）。
  assert.deepEqual(
    checkColumnWidthBlocks(".turn-progress { width: 100%; max-width: 48rem; margin: 0 auto 4px; }\n"
      + ".assistant-connection { width: 100%; max-width: 720px; margin: 0 auto 18px; }\n"
      + ".bubble-user { width: 100%; }", "fixture.css"),
    [],
  );
});

test("the gate reads the whole stylesheet, not one rule (later overrides may only change padding)", () => {
  const css = ".turn-progress { max-width: 48rem; margin: 0 auto 4px; }\n"
    + ".assistant-activity .turn-progress { padding: 10px 0 0; margin: 0; }\n"
    + ".assistant-connection { width: 100%; max-width: 720px; margin: 0 auto 18px; }\n"
    + ".bubble-user { width: 100%; }";
  assert.deepEqual(checkColumnWidthBlocks(css, "fixture.css").filter((e) => e.includes(".turn-progress")),
    ["fixture.css UI_CENTERED_BLOCK_WIDTH: .turn-progress 是列方向 flex 里的居中块，必须带宽度基准（width: 100%）——否则退化成内容宽"]);
});

// ── **930（2026-09-30）· 回应区只有一个高度上限**的注入式自测 ──────────────────────────────
// 反向例：外框上限（320）与预览上限（42vh）一大一小 ⇒ 展开后卡片比回应区高，回应区滚动把
// **卡片自己的标题与上边框**滚出去。下面把"旧写法必红／现写法必绿"两侧都钉住。
test("930: a preview cap taller than the response area is refused (injected fixture ⇒ 必红)", () => {
  const old = ".conversation-response-dock { flex:0 1 auto; min-height:0; max-height:min(38dvh,320px); overflow-y:auto; }\n"
    + ".conversation-response-dock .approval-prev { max-height: 42vh; overflow-y: auto; }";
  const errors = checkResponseDockCaps(old, "fixture.css");
  assert.equal(errors.length, 4, errors.join("\n"));
  assert.match(errors.join("\n"), /UI_RESPONSE_DOCK_CAP/);
  assert.match(errors.join("\n"), /UI_RESPONSE_CARD_CAP/);
  assert.match(errors.join("\n"), /UI_RESPONSE_PREVIEW_CAP/);
  assert.match(errors.join("\n"), /UI_RESPONSE_RECORD_CARD_CAP/);
  // 现写法（同一上限发布成变量 → 两种卡都按它定高 → 预览不再自带上限）⇒ 绿。
  const now = ".conversation-response-dock { --response-dock-max: min(38dvh, 320px); max-height:var(--response-dock-max); overflow-y:auto; }\n"
    + ".conversation-response-dock .conversation-current-responses > * { max-height:calc(var(--response-dock-max) - 10px); overflow-y:auto; }\n"
    + ".conversation-response-dock .conversation-record-response > .inbox-item-card { max-height:calc(var(--response-dock-max) - 10px); overflow-y:auto; }\n"
    + ".conversation-response-dock .approval-prev { max-height:none; }";
  assert.deepEqual(checkResponseDockCaps(now, "fixture.css"), []);
  // 只把预览那条换回 42vh ⇒ 只有预览那条红（另两条仍绿）——这才是本单原来真正缺的那一件。
  const almost = now.replace(".approval-prev { max-height:none; }", ".approval-prev { max-height:42vh; }");
  assert.deepEqual(checkResponseDockCaps(almost, "fixture.css"),
    ["fixture.css UI_RESPONSE_PREVIEW_CAP: 回应区里的 .approval-prev 不许再自带视口上限（它必须随卡片定高，而不是 42vh）"]);
  // **930 续**：记录卡那条被拿掉（回到"记录卡没有上限"的旧写法）⇒ 只有它红。
  const withoutRecordCap = now.split("\n").filter((line) => !line.includes(".conversation-record-response > .inbox-item-card")).join("\n");
  assert.deepEqual(checkResponseDockCaps(withoutRecordCap, "fixture.css"),
    ["fixture.css UI_RESPONSE_RECORD_CARD_CAP: 员工工作记录那张卡也必须按 --response-dock-max 定高——否则它会长出回应区，把卡头滚出去"]);
});

// ── **F-21 · 字号档位闸门（2026-09-27 第 39 回合）的注入式自测** ──────────────────────────────
// 口径：正文级最小＝caption（12px）；唯一更小的一档＝micro（11px）。低于 caption 的**档位外**裸 px
// 只许出现在冻结账里，且**账只许变短**。下面四组 fixture 把"必红／必绿"两侧都钉住。
// 注：注入的 fixture 只喂**一个文件**，所以"整份冻结账都陈旧"那一路必然一起报——下面只挑
// `UI_FONT_OFF_TIER`（档位外裸 px）那一类来断言"该红/该绿"，冻结账的另一路由第三条测试单独钉。
const offTier = (files) => checkFontTiers(files).filter((e) => e.includes("UI_FONT_OFF_TIER"));

test("F-21: a bare off-tier font size is refused (injected fixture ⇒ must go red)", () => {
  const errors = checkFontTiers([{path: "src/styles.css",
    text: ".brand-new { font-size: 10px; }\n.fresh { font-size: 11.5px; }\n"}]);
  assert.equal(offTier([{path: "src/styles.css",
    text: ".brand-new { font-size: 10px; }\n.fresh { font-size: 11.5px; }\n"}]).length, 2, errors.join("\n"));
  assert.match(errors.join("\n"), /UI_FONT_OFF_TIER: src\/styles\.css :: \.brand-new :: 10/);
  assert.match(errors.join("\n"), /UI_FONT_OFF_TIER: src\/styles\.css :: \.fresh :: 11\.5/);
  // 同一处改成**档位**（micro／caption）⇒ 绿；11px 本身就是 micro 档，不是漏网。
  assert.deepEqual(offTier([{path: "src/styles.css",
    text: ".brand-new { font-size: var(--text-micro); }\n.fresh { font-size: var(--text-caption); }\n"}]), []);
  assert.equal(FONT_TIERS.micro, 11);
  assert.deepEqual(offTier([{path: "src/styles.css", text: ".ok { font-size: 11px; }\n"}]), []);
});

test("F-21: the demo mock and glyph allowances stay green, a new Tailwind px stays red", () => {
  assert.deepEqual(offTier([
    {path: "src/styles.css", text: ".hiw-slsearch { font-size: 8px; }\n"},
    {path: "src/components/connectors/SlackHowItWorks.tsx", text: '<span className="text-[9px]">▼</span>\n'},
  ]), []);
  const errors = checkFontTiers([{path: "src/components/BrandNewCard.tsx",
    text: '<span className="text-[10.5px]">x</span>\n'}]);
  assert.equal(offTier([{path: "src/components/BrandNewCard.tsx",
    text: '<span className="text-[10.5px]">x</span>\n'}]).length, 1, errors.join("\n"));
  assert.match(errors.join("\n"), /UI_FONT_OFF_TIER: src\/components\/BrandNewCard\.tsx :: text-\[10\.5px\]/);
});

test("F-21: the census only shrinks — a fixed entry must be pruned (injected fixture ⇒ 红)", () => {
  const keys = Object.keys(SUB_CAPTION_FONT_CENSUS);
  // 现码里一条都没有 ⇒ 每一条冻结项都成了"陈旧账"：整份账报红。
  const stale = checkFontTiers([{path: "src/styles.css", text: ".nothing-here { color: red; }\n"}]);
  const staleLines = stale.filter((e) => e.includes("UI_FONT_CENSUS_STALE"));
  assert.equal(staleLines.length, keys.length, stale.join("\n"));
  if (keys.length) {
    // 断言用**账里现成的第一条**（不写死某一条，免得账一剪这条自测就烂掉）。
    const firstKey = keys[0];
    assert.ok(stale.some((e) => e.includes(`UI_FONT_CENSUS_STALE: ${firstKey}`)), stale.join("\n"));
    // 账里的**真条目**按冻结条数喂回去 ⇒ 那一条不再报（账与现码对齐）。
    const [key, count] = Object.entries(SUB_CAPTION_FONT_CENSUS)[0];
    const [file, selector, value] = key.split(" :: ");
    const css = `${selector} { font-size: ${value}px; }\n`.repeat(count);
    assert.deepEqual(checkFontTiers([{path: file, text: css}]).filter((e) => e.startsWith("UI_FONT_OFF_TIER")), []);
    assert.deepEqual(checkFontTiers([{path: file, text: css}]).filter((e) => e.includes(`CENSUS_STALE: ${key}`)), []);
  } else {
    // **账空之后的终点状态**（第 41 回合批 3 落完）：不再有任何"陈旧账"；
    // 此时"新增档位外的裸 px"仍由上面那条测试（OFF_TIER）挡住——两道闸门不许一起松。
    assert.deepEqual(checkFontTiers([{path: "src/styles.css", text: ".x { font-size: 12px; }\n"}]), []);
    assert.match(
      offTier([{path: "src/styles.css", text: ".y { font-size: 11.5px; }\n"}]).join("\n"),
     /UI_FONT_OFF_TIER: src\/styles\.css :: \.y :: 11\.5/,
   );
  }
});

// ── **F-21 · 同句同档**（2026-09-27 第 43 回合）：同一句话在两处必须同一档 ─────────────────────
// V run98 复量到的那一处（同一句「仅在本机执行」：审批卡走 caption、收件箱卡走写死的 11px）就是这么漏的：
// 上一道闸门只管"档位合法"，11px 是合法档 ⇒ 过闸。
test("F-21 同句同档：同一句话的每一处都必须同一档（注入 fixture ⇒ 必红）", () => {
  // 一份**完整**的最小夹具：注册表里那两组的全部渲染点都在（否则"绿"那一半会因缺文件而假红）。
  const fixture = (inboxClass, scopeRule = "font-size: var(--text-caption);") => [
    {path: "src/styles.css",
     text: `.approval-scope { ${scopeRule} }\n.msg-when { font-size: var(--text-micro); }\n`
       + `.turn-history-ts { font-size: var(--text-micro); }\n`},
    {path: "src/components/InboxItemCard.tsx",
     text: `<span className={"${inboxClass} whitespace-nowrap pt-0.5 " + (s.external ? "a" : "b")}>\n`},
    {path: "src/components/ConnectorMessageCard.tsx",
     text: '<time className="ml-auto text-[11px] text-faint">\n'},
  ];
  // ① 把收件箱卡那处**改回 11**（旧实现）⇒ 与审批卡的 12 不一致 ⇒ 必红。
  const drifted = checkSharedTextTiers(fixture("text-[11px]"));
  assert.ok(
    drifted.some((e) => e.startsWith("UI_SHARED_TEXT_TIER: src/components/InboxItemCard.tsx") && e.includes("是 11px")),
    drifted.join("\n"),
  );
  // ② 两处都取 caption ⇒ 绿。
  assert.deepEqual(checkSharedTextTiers(fixture("text-caption")), []);
  // ③ 结构被改到"读不出档位" ⇒ 也要红（`UI_SHARED_TEXT_DRIFT`），免得悄悄失去检查。
  const driftedStructure = checkSharedTextTiers(fixture("text-caption", "color: red;"));
  assert.match(driftedStructure.join("\n"), /UI_SHARED_TEXT_DRIFT: src\/styles\.css :: \.approval-scope/);
});

test("F-21 同句同档：现码里这两组（5 处渲染点）逐处对齐（真仓读数）", () => {
  const guiRoot = fileURLToPath(new URL("../", import.meta.url));
  const files = [...new Set(SHARED_TEXT_TIERS.flatMap((g) => g.sites.map((s) => s.file)))].map((rel) => ({
    path: rel,
    text: readFileSync(`${guiRoot}${rel}`, "utf8"),
  }));
  assert.deepEqual(checkSharedTextTiers(files), []);
  // 解析器本身也要对：三种写法认得、垃圾写法不认。
  assert.equal(resolveTierPx("var(--text-micro)"), 11);
  assert.equal(resolveTierPx("text-caption"), 12);
  assert.equal(resolveTierPx("text-[11px]"), 11);
  assert.ok(Number.isNaN(resolveTierPx("font-size: 1rem")));
});

// **W25 前置（2026-09-27 第 68 回合）· 行菜单只许一处实现**——注入式负向对照。
test("W25 行菜单：塞进第二份实现 ⇒ 必红；真仓今天只有一处", () => {
  const kebab = '<button aria-haspopup="menu" role="menu" />';
  const popover = '<div className="fixed z-50 w-40 rounded-xl border border-line bg-panel shadow-xl py-1" />';
  const shared = { path: ROW_MENU_OWNER, text: kebab + popover };
  // 一处实现（就是共用的那份）⇒ 绿。
  assert.deepEqual(checkSingleRowMenu([shared]), []);
  // **负向**：别处再内联一份 ⇒ 必红（两处实现）。
  const second = { path: "src/components/Elsewhere.tsx", text: kebab + popover };
  assert.match(checkSingleRowMenu([shared, second]).join("\n"), /UI_ROW_MENU_SINGLE/);
  // **负向**：把独有的那份删掉 ⇒ 也要红（免得闸门悄悄失去检查对象）。
  assert.match(checkSingleRowMenu([second]).join("\n"), /UI_ROW_MENU_SINGLE/);
  // 真仓：扫 `src/` 下的 .tsx（排除测试）⇒ 恰好一处，且就是 `RowMenu.tsx`。
  const guiRoot = fileURLToPath(new URL("../", import.meta.url));
  const sources = [];
  (function walk(dir) {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const full = `${dir}${dir.endsWith("/") ? "" : "/"}${entry.name}`;
      if (entry.isDirectory()) walk(full);
      else if (entry.name.endsWith(".tsx") && !/\.(test|spec)\.tsx$/.test(entry.name)) {
        sources.push({ path: path.relative(guiRoot, full).split(path.sep).join("/"),
                       text: readFileSync(full, "utf8") });
      }
    }
  })(`${guiRoot}src/`);
  assert.deepEqual(checkSingleRowMenu(sources), []);
});

// **第 82 回合（V2 复验揪出的候选缺陷）· 行菜单的键盘／触屏可达**：注入式负向——
// 把两条"可达档"各删一次，**同一条 W15 验收断言必须红并点名**（证明它不是摆设）。
test("F-25 行菜单可达：把键盘档／触屏档删掉 ⇒ 必红并点名", () => {
  const guiRoot = fileURLToPath(new URL("../", import.meta.url));
  const readAll = (rel) => readFileSync(`${guiRoot}${rel}`, "utf8");
  // 真仓今天绿（两条可达档 + 行容器带 group 都在）。
  assert.deepEqual(checkWorklistAcceptances(guiRoot, readAll), []);
  for (const [token, label] of [
    // 注入点选在**那一行 class 表达式**上（不是注释里的词）——注释里出现同样的词不算数。
    ['"hidden group-hover:flex group-focus-within:flex no-hover:flex"',
     "F-25行菜单键盘档"],
    ['"hidden group-hover:flex group-focus-within:flex no-hover:flex"',
     "F-25行菜单触屏档"],
  ]) {
    const problems = checkWorklistAcceptances(guiRoot, (rel) =>
      rel === "src/components/RowMenu.tsx"
        ? readAll(rel).replace(token, '"hidden group-hover:flex"')
        : readAll(rel));
    assert.ok(
      problems.some((p) => p.includes(label)),
      `删掉 ${token} 之后必须点名 ${label}：${problems.join("\n")}`,
    );
  }
  // 项目带那两行的 `group` 也是这条可达性的前提 ⇒ 删掉同样必红。
  const noGroup = checkWorklistAcceptances(guiRoot, (rel) =>
    rel === "src/components/ProjectsRail.tsx"
      ? readAll(rel).replace('className="group flex items-center gap-2 pl-6', 'className="flex items-center gap-2 pl-6')
      : readAll(rel));
  assert.ok(noGroup.some((p) => p.includes("F-25成员行带group")), noGroup.join("\n"));
});

// Owner 2026-10-03 explicitly replaces the former mandatory account explanation.
test("F-22 retains account access while refusing the retired signed-out explanation", () => {
  const guiRoot = fileURLToPath(new URL("../", import.meta.url));
  const read = rel => readFileSync(`${guiRoot}${rel}`, "utf8");
  assert.deepEqual(checkWorklistAcceptances(guiRoot, read), []);
  const withoutAccount = checkWorklistAcceptances(guiRoot, rel => rel === "src/components/Sidebar.tsx"
    ? read(rel).replace('data-testid="account-row"', '') : read(rel));
  assert.ok(withoutAccount.some(issue => issue.includes("F-22账号身份入口保留")));
  const withNote = checkWorklistAcceptances(guiRoot, rel => rel === "src/components/Sidebar.tsx"
    ? read(rel) + '<p data-testid="account-pending-note">说明</p>' : read(rel));
  assert.ok(withNote.some(issue => issue.includes("F-22未登录无额外说明")));
});
