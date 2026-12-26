#!/usr/bin/env node
// GUI visual regression harness for the KDNA surfaces (kdna work fork).
//
// What it does, in both light and dark themes (zh locale):
//   1. Asserts the FIRST SCREEN (owner direction 2026-09-16, decisions D1–D4):
//        · D1 — the Cowork first screen has no folder gate: the input box is usable, no
//          `.gate-overlay` anywhere, and the sidebar nav is clickable;
//        · D2 (rev) — the 任务 | KDNA segmented control sits above the box and reports the
//          active face (aria-selected). 开发/代码 is NOT a segment any more: a space that is a
//          git repository is what makes a session code-shaped (D11 — asserted in
//          App.entry.test.tsx and probed against the real server in the step-2 evidence);
//        · D3 — the placeholder invites a task and shows the two prefix hints
//          (@ 引用材料 / / 调用工具);
//        · D4 — 空间：… ∨ and 权限：… ∨ are two quiet pickers BELOW the box; each opens a
//          POPOVER (never a modal), and the permission menu offers the plain-language
//          labels (每步先问我, not 审批后执行).
//        · D9 — a start with NO stored preference paints DARK (light stays an option);
//        · D10 — the first screen wears the boot splash's brand mark, not a glyph.
//        · D13 (step 4, 2026-09-16) — the first screen is THREE layers: the title, ONE row of
//          three plain-text starter chips, and the composer. The lede sentence is gone, the five
//          task cards are gone, a chip only fills the input box, the @ / hints ride inside the
//          placeholder (the footer keeps exactly the two pickers), and the title sits right above
//          the box instead of floating at the top of an empty column.
//      The backend inputs this screen depends on are pinned (empty session list, no recent
//      folders) so the empty state under test never depends on whatever sessions the runner
//      happens to have left behind.
//   2. Asserts the SIDE PANEL is a closed-by-default tab workspace (D6 rev): closed on the
//      first paint; the topbar toggle opens it on 成果; the `+` menu lists every view; 文件
//      shows the space scope and a real file tree; 终端 says it is not wired while 浏览器 shows the
//      live state of the browser the product actually runs (step 17 / D31 — it used to be a
//      placeholder too); 成果
//      wears the produced-file count the topbar used to carry (D13); and the retired permanent
//      sections (空间/权限) are gone from the default view.
//   3. Asserts the LEFT RAIL TOP (including owner 2026-09-24): the mode capsule owns identity;
//      notifications and phone/channels are global tools; account-menu search opens the focused
//      search overlay; 新任务 remains a quiet NAV ROW in WORK; connectors opens the existing
//      connectors/MCP panel; and the conversation group and its empty guidance match the UI.
//   4. Opens the KDNA workspace through its mode switch, visits creation intent, and verifies
//      the return icon restores the workspace home.
//   5. Asserts layout health: no horizontal overflow, no clipped/tiny buttons,
//      no zero-size visible text, no raw i18n key literals, no mojibake.
//   6. Captures screenshots to the output directory. 7. Reports page JS errors.
//
// Prerequisites:
//   - Backend:  kdna-work-server running (any port) with its sidecar token
//               file present under ~/.config/coworker/sidecar-<port>.token
//   - Frontend: vite dev server on :1420 started with
//               VITE_COWORKER_HTTP / VITE_COWORKER_WS / VITE_COWORKER_API_TOKEN
//               pointing at that backend (token lets the app past launch auth).
//
// Usage:
//   node scripts/gui_visual_check.cjs [out-dir]
//
// Run from the repo root; playwright-core is resolved from the GUI package.

const path = require("path");
const fs = require("fs");
const os = require("os");

const GUI = path.join(__dirname, "..", "kdna-work", "surfaces", "gui");
const { chromium } = require(path.join(GUI, "node_modules", "playwright-core"));

const BASE = process.env.GUI_URL || "http://localhost:1420";
const OUT = process.argv[2] || path.join(__dirname, "..", ".visual-check");

// Where failure evidence has to end up so it is not lost (C6 补四, 2026-09-21).
//
// `.visual-check/` inside the checkout is not durable: the next job's checkout runs
// `git clean -ffdx` (the CI log shows it deleting `.visual-check/` before the run even
// starts), and this account's artifact storage is full — the upload step reports
// `Failed to CreateArtifact: Artifact storage quota has been hit` while
// `include-hidden-files` had already been added to work around a DIFFERENT miss
// ("No files were found with the provided path: .visual-check/", runs 35294937180 /
// 35303312417: dot-prefixed paths and `if-no-files-found`). So the harness itself now
// writes its evidence to a directory OUTSIDE the repository — `$RUNNER_TEMP` on CI,
// the system temp dir locally — and prints that absolute path. `.visual-check/` is
// still written (the CI step copies it out and it is the path people already know),
// but the durable copy no longer depends on any later step or on the quota.
const EXT_OUT =
  process.env.GUI_VISUAL_OUT_EXT ||
  path.join(process.env.RUNNER_TEMP || os.tmpdir(), "kdna-visual-fail", process.env.GITHUB_RUN_ID || "local");

const KEY_RE = /\b(welcome|panel|mcp|lineage|create|common|settings)\.[a-zA-Z]+/;
let failures = 0;

// Fault injection for this gate's NEGATIVE CONTROLS (work order 2026-09-19, P1.4). The KDNA
// create form used to be reached through `clickIfVisible`, which returns false on a miss and was
// never read — so the form could be unreachable and the run stayed green. The create step is now
// a hard assertion; these hooks let a test prove the gate goes red when the form is gone
// (`GUI_VISUAL_FAULT=form`) or when the page throws (`GUI_VISUAL_FAULT=pageerror`). Unset (every
// real run) this is inert. Used by kdna-work/tests/test_gui_gate_negative_controls.py.
const FAULT = process.env.GUI_VISUAL_FAULT || "";
async function injectFaults(page) {
  if (!FAULT) return;
  if (FAULT === "pageerror") {
    await page.evaluate(() => { setTimeout(() => { throw new Error("injected page error (negative control)"); }, 0); });
    await page.waitForTimeout(200);
  } else if (FAULT === "form") {
    await page.evaluate(() => {
      const rail = document.querySelector('[data-testid="rail-mode-kdna"]');
      if (rail) rail.remove();
    });
  } else {
    throw new Error(`unknown GUI_VISUAL_FAULT: ${FAULT}`);
  }
}

// First-screen expectations (zh locale — the harness pins openwork-language=zh). Kept next to
// the assertions they feed so a copy change is a one-line edit, not a hunt.
const FIRST_SCREEN = {
  // Step 10 (D20): the 任务 | KDNA capsule left this screen for the rail (KDNA | WORK) — see the
  // RAIL block and `checkRailModeSwitch`, which is where the control is asserted now. These two
  // selectors are the STOP-LIST: the capsule must not be here any more.
  segments: '[data-testid="first-screen-segments"]',
  segmentCowork: '[data-testid="persona-segment-cowork"]',
  segmentKdna: '[data-testid="persona-segment-kdna"]',
  // 开发/代码 must NOT be a face of this control any more (D2 rev).
  retiredSegment: '[data-testid="persona-segment-code"]',
  footer: '[data-testid="first-screen-footer"]',
  spaceMenu: '[data-testid="space-menu"]',
  spacePopover: '[data-testid="space-popover"]',
  spaceChoose: '[data-testid="space-choose-folder"]',
  permissionMenu: '[data-testid="permission-menu"]',
  modeMenu: '[data-testid="mode-menu"]',
  // Step 5 (D16): the box's own row is two groups (＋ / 空间 / 权限 | 更多 / 模型 / 发送) and the
  // only line under the box is the AI notice. The old footer — the two pickers, then an orphan
  // 空间 line — is gone, so BOTH of its testids are on the stop-list.
  composerRow: '[data-testid="composer-row"]',
  // Step 8 (D18): on the first screen 空间/权限 ride this light strip under the box.
  composerStrip: '[data-testid="composer-strip"]',
  composerMore: '[data-testid="composer-more"]',
  retiredAiNotice: '[data-testid="composer-ai-notice"]',
  retiredFooter: '[data-testid="first-screen-footer"]',
  retiredSpaceLine: '[data-testid="space-footer"]',
  retiredUsageChip: '[data-testid="usage-chip"]',
  // Current task welcome: one decorative line drawing, then one heading.
  illustration: ".intro-task-illustration",
  placeholder: "描述你想完成的任务",
  // D3 hints — since step 4 (D13) they live INSIDE the placeholder, not on a footer line.
  hintMention: "@ 引用材料",
  hintSlash: "/ 调用工具",
  askBeforeEachStep: "每步先问我",
  // D13 (step 4): one row of three plain-text starter chips, and the stop-list of everything the
  // dedensified first screen must NOT render any more.
  chipRow: '[data-testid="intro-chips"]',
  chip: '[data-testid="intro-chips"] button.intro-chip',
  chipFolder: '[data-testid="intro-task-folder"]',
  chipDraft: '[data-testid="intro-task-draft"]',
  chipPlan: '[data-testid="intro-task-plan"]',
  chipCount: 3,
  folderPrompt: "请帮我整理这些资料，提取重点，并按清晰的结构汇总。",
  draftPrompt: "请帮我起草一篇文稿。先和我确认主题、读者和用途，再整理结构与初稿。",
  planPrompt: "请帮我制定一份可执行的计划。先明确目标、时间安排和现有条件，再拆分步骤。",
  retiredLede: ".intro-lede",
  retiredLedeText: "选一个任务开始",
  retiredTaskCard: ".task-card",
  retiredTaskCardSub: ".task-card-sub",
  retiredGhSlackChip: '[data-testid="intro-task-github-slack"]',
  retiredHints: '[data-testid="first-screen-hints"]',
  retiredTopbarArtifacts: ".topbar-artifacts-btn",
  retiredConfigure: "去配置",
  addFolderInput: 'input[placeholder="选择或粘贴文件夹路径…"]',
};

// The side panel as a tab workspace (D6 rev). The stop-list matters as much as the wish-list:
// the retired rail was a permanent vertical stack, so "it is still there" is a regression even
// when the new structure also renders.
const PANEL = {
  rail: ".right-rail",
  tabbar: '[data-testid="rail-tabbar"]',
  // Step 5 (D14): the panel opens on content, so the FIRST thing to assert is that it is not
  // empty; the blank "还没有打开任何视图" panel is on the stop-list.
  //
  // 阶段 17n (owner direction 2026-09-21, "侧边栏里就应该更纯净，移除这些重复的内容"): the panel is
  // the WORK SURFACE. It opens on a FACE (产物 / 文件), states no status of its own (that is the
  // HUD's job — see checkHud), and with nothing open it shows a set of doors. The selectors below
  // are that shape; `retiredDock` is the keep-alive for the panel's own state rows, which must
  // never come back however they are named.
  viewArtifacts: '[data-testid="rail-view-artifacts"]',
  doors: '[data-testid="rail-doors"]',
  doorFiles: '[data-testid="rail-door-files"]',
  retiredDock: '[data-testid^="rail-dock"], .rail-dock',
  retiredNoTabs: '[data-testid="rail-no-tabs"]',
  // Step 12 (D23, 2026-09-17): the two-stop width switch is RETIRED (owner: "宽度是用户自由
  // 决策"); the strip's one button is the maximize and the width is dragged at the panel's edge.
  retiredWidthToggle: '[data-testid="rail-width-toggle"]',
  maximizeToggle: '[data-testid="rail-maximize-toggle"]',
  resizeHandle: '[data-testid="rail-resize-handle"]',
  closePanel: '[data-testid="rail-close-panel"]',
  viewList: '[data-testid="rail-view-list"]',
  tabAddView: '[data-testid="rail-add-view"]',
  tabArtifacts: '[data-testid="rail-tab-artifacts"]',
  tabFiles: '[data-testid="rail-tab-files"]',
  viewArtifacts: '[data-testid="rail-view-artifacts"]',
  viewFiles: '[data-testid="rail-view-files"]',
  tree: '[data-testid="file-tree"]',
  spaceSection: '[data-testid="space-section"]',
  turnProgress: '[data-testid="turn-progress"]',
  // Step 12 (D22): the panel toggle LEFT the top strip for the conversation header's action
  // group, and an empty conversation has no header — so the door this harness uses from ANY
  // state is the keyboard shortcut, and the old topbar pair becomes a stop-list entry.
  headToggle: '[data-testid="session-action-panel"]',
  retiredTopbarToggle: '[aria-label="Show side panel"], [aria-label="Hide side panel"]',
  // D13: 成果 wears the count the topbar used to carry.
  tabArtifactsCount: '[data-testid="rail-tab-artifacts-count"]',
  artifactRow: '[data-testid="artifact-row"]',
  // The pinned list the count is checked against (see PINNED_ARTIFACTS below).
  pinnedArtifacts: 3,
};

// 阶段 17m — the top-right overview HUD. Every selector here is a FACT ROW or a DOOR: the card
// states what is running / where it is / what waits on the person / what is connected, and it
// carries no editing control at all. Healthy delegated activity belongs to the current turn
// (C2); the five remaining facts must be readable WITHOUT opening a fold or a tab.
const HUD = {
  toggle: '[data-testid="hud-toggle"]',
  panel: '[data-testid="hud-panel"]',
  close: '[data-testid="hud-close"]',
  factIds: ["background", "automation", "workspace", "changes", "pending"],
  retiredSubagents: '[data-testid="hud-fact-subagents"]',
  fact: (id) => `[data-testid="hud-fact-${id}"]`,
  proc: '[data-testid="hud-proc-list"]',
};

// A pinned artifacts list for the panel step: the count on the 成果 tab is only meaningful when
// there is something to count, and a real conversation would need a model turn to produce files.
// Three rows of three different kinds also exercise the rows themselves.
const PINNED_ARTIFACTS = [
  { name: "报告.md", path: "报告.md", kind: "markdown", size: 120, modified_at: 0 },
  { name: "数据.csv", path: "数据.csv", kind: "csv", size: 42, modified_at: 0 },
  { name: "图.png", path: "图.png", kind: "image", size: 99, modified_at: 0 },
];

// Step 17 (D31): the 浏览器 tab renders the state `/v1/browser/state` reports. Pinned to an OPEN
// session with a 1×1 PNG so the section measures the RENDERING (status / url / screenshot frame),
// not whether the machine running the harness happened to have a browser session up.
const BROWSER_OPEN_FIXTURE = {
  open: true,
  url: "https://example.com/pricing",
  title: "Example — Pricing",
  status: "open",
  last_action: "browser_open_url",
  last_result: "ok",
  last_error: "",
  screenshot_data_url:
    "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==",
  updated_at: "2026-09-18T00:00:00Z",
  controls: [{ role: "link", name: "Docs" }],
};

// The rail TOP (owner direction 2026-09-16, third step). The stop-list matters as much as the
// wish-list here: the retired layout put the primary action in a solid accent block and hid Search
// as a tiny icon inside the 「最近」 header — both must be gone, not merely supplemented.
const RAIL = {
  retiredBrand: '[data-testid="rail-brand"]',
  tools: '[data-testid="rail-top-tools"]',
  retiredTopSearch: '[data-testid="rail-top-search"]',
  phone: '[data-testid="rail-top-phone"]',
  notify: '[data-testid="rail-top-notify"]',
  accountRow: '[data-testid="account-row"]',
  accountMenu: '[data-testid="account-menu"]',
  newTask: '[data-testid="rail-new-task"]',
  newTaskPersonas: '[data-testid="rail-new-task-personas"]',
  // Step 10 (D20): the 「KDNA 资产」 nav row is retired — the mode switch is the one door.
  retiredKdnaRow: '[data-testid="nav-kdna"]',
  modeSwitch: '[data-testid="rail-mode-switch"]',
  modeKdna: '[data-testid="rail-mode-kdna"]',
  modeWork: '[data-testid="rail-mode-work"]',
  kdnaPanel: '[data-testid="kdna-panel"]',
  connectorsRow: '[data-testid="nav-connectors"]',
  // 阶段 1 ②: the employee roster is an app-level nav row too, and WORK mode is its only mode.
  employeesRow: '[data-testid="nav-employees"]',
  // Owner 2026-09-24: phone/channels is a global utility; the desktop dispatch row is retired.
  retiredTasksRow: '[data-testid="nav-tasks"]',
  emptyHint: '[data-testid="rail-empty-hint"]',
  labelNewTask: "新任务",
  labelConnectors: "连接器",
  labelEmployees: "员工",
  labelPhone: "手机与渠道",
  // Step 9: the empty-state sentence got shorter so it fits ONE line in the 264px rail, so the
  // second move is now spelled "说明需求" instead of "右侧描述". The assertion is the same one:
  // the hint has to name BOTH moves that are actually on screen (the 新任务 row and the composer).
  hintDescribe: "说明需求",
  retiredAccentButton: ".newsplit-primary",
  retiredHeaderSearch: '[data-testid="recent-search"]',
  searchInput: 'input[placeholder="搜索会话"]',
};

// 会话头部 (step 5 / D15, 2026-09-16). The title moved out of the top strip's centre and into
// the content column; the stop-list entry is the old centred element, because "it is still there
// somewhere" is a regression even when the new header also renders.
const SESSION_HEAD = {
  head: '[data-testid="session-head"]',
  title: '[data-testid="session-title"]',
  subtitle: '[data-testid="session-subtitle"]',
  actions: '[data-testid="session-actions"]',
  actionSearch: '[data-testid="session-action-search"]',
  // B2 (R15, 2026-09-21): the overview door and the standing facts moved OUT of this group and
  // into the band's own right cluster, because this group only exists once a conversation has
  // history — and the state that needed the door most was the empty first screen.
  residentHead: '[data-testid="resident-head"]',
  hudToggle: '[data-testid="hud-toggle"]',
  // Step 12 (D22, 2026-09-17): WorkBuddy keeps four buttons at a conversation's top right
  // (search / share / history / panel). The owner asked for the same row minus share, so the
  // share button is asserted ABSENT rather than merely not-built.
  actionHistory: '[data-testid="session-action-history"]',
  actionPanel: '[data-testid="session-action-panel"]',
  retiredShare: '[data-testid="session-action-share"], [aria-label*="分享"], [aria-label*="Share"]',
  retiredCenteredTitle: ".main-title",
  // Step 13 (D24, 2026-09-17): the retired session-header 判断 chip — the app's own sentence
  // 「本次判断：… 调整」that used to stand at the top strip's right end. The owner asked for the top
  // strip to stop showing the judgment asset, and it is NOT re-homed to a second standing chip, so
  // this selector is a stop-list entry: a chip in ANY state is a failure.
  retiredJudgmentChip: '[data-testid="judgment-chip"], .judgment-chip',
  // Step 13 (D24) also retired the facts SUBTITLE under the title (the model, plus the folder for
  // project-scoped sessions). WorkBuddy's head is one line of session name, and both facts keep a
  // standing home: the model in the composer's picker, the folder in the composer's 空间 chip (the
  // same `baseName(workspace)` string) and in the rail's 概览. Stop-list, not a todo.
  retiredSubtitle: '[data-testid="session-subtitle"], .session-sub',
};

// Step 12 (D22/D23). The conversation header's turn index and the panel's own width/maximize.
const HISTORY = {
  menu: '[data-testid="turn-history"]',
  row: ".turn-history-row",
  scrim: '[data-testid="turn-history-scrim"]',
  anchor: '[data-testid="turn-anchor"]',
  flashed: ".turn-anchor-flash",
};

const RAIL_RESIZE = {
  handle: '[data-testid="rail-resize-handle"]',
  // The owner's floor, and the ceiling as a share of the room the panel sits in (App's numbers,
  // published to the panel as props so there is one authority).
  min: 280,
  maxRatio: 0.8,
  default: 332,
};

// ── D25 / D26 (step 14, 2026-09-17) ────────────────────────────────────────────────────────────
// Two things the owner reported against a live window, and the constants they are measured with.
//
// D25 — "左侧 红绿灯右侧的图标太小了，大小应该和右侧我们刚才确定的图标大小一致". Row 1 of the rail
// (pin / search / notifications) carried 16px and 15px glyphs while the conversation header's
// three, settled one step earlier, are 18px. `iconPx` is that shared size, and it is asserted
// against the RAIL and the HEADER on one screen rather than against a constant alone — "the same
// size" is a relation between the two, so a number that drifts in both places must still fail.
const ICON_PARITY = { px: 18, tolerance: 1, minHit: 28 };
//
// D26 — "当用户拉拽侧边栏后，底部的输入框文字被挤压", plus the owner's read that "workbuudy 是只能拉
// 拽一部分，而 codex 可以拉拽更多… 更喜欢 codex 的幅度". So the drag's ceiling is bounded by the
// CONVERSATION COLUMN's floor (`MIN_CHAT_W` in App.tsx) as well as by the ratio, and the box's own
// row has a three-step degradation (`[data-cw]` on `.composer-wrap`) — full / label / icon. The
// gate below walks the panel from its default out to its ceiling and asserts, at every stop, that
// nothing in that row overlaps, nothing is squeezed into a vertical stack, every control is still
// hit-testable, and the column never drops under the floor.
const COMPOSER_ROW = {
  // Owner §8.7 (DESIGN-JUDGMENTS.md:345), implemented by 23778080a: the shared shell
  // keeps a 320px readable column with real control reflow, so the viewer retains drag range.
  // This is an independent hard floor; overlap/hit/stack/overflow and boot clamp still apply.
  minChat: 320,
  // The degradation steps published by Composer.tsx. The gate does not need the exact breakpoints
  // — it asserts the LADDER (max is the glyph step, the default is the full step, and every step
  // in between is one of the three) rather than a pixel where a step flips.
  steps: ["full", "label", "icon"],
  // A text box is "vertical" when its height outruns its own line box: one line of a 12.5px pill
  // is at most ~1.6 line-heights, so 2.4 is a wide margin that still catches "one CJK character
  // per line" (which produced 4–5 line boxes in the owner's screenshot).
  verticalLineFactor: 2.4,
};

// Two enabled personas, so the rail's primary row always shows BOTH of its affordances (the row
// itself and the persona menu behind ▾). Like the pinned sessions/recents below, this keeps the
// assertions from depending on how many personas the machine running the harness happens to have.
const PERSONAS_FIXTURE = {
  personas: [
    {
      id: "cowork",
      name: "kdna work",
      icon: "cowork",
      tagline: "Produce a deliverable",
      family: "knowledge",
      enabled: true,
      surfaced: true,
      default: true,
    },
    {
      id: "chat",
      name: "Chat",
      icon: "chat",
      tagline: "Quick questions",
      family: "knowledge",
      enabled: true,
      surfaced: true,
      default: false,
    },
  ],
};

/**
 * Wait until the app has painted its real shell instead of the boot splash.
 *
 * `#app-root` only exists once `booting`/`uiReady` have settled AND the boot finale has finished —
 * during boot the app renders the splash INSTEAD of the tree (App.tsx's early return), so if this
 * selector is attached the app is genuinely up. This replaces a fixed 1500/1800ms sleep that used
 * to measure whatever frame happened to be on screen: a boot that takes ~4s (cold vite module
 * graph, first WS connect) made the "first screen" section read the splash and report a dozen
 * phantom "missing X" findings. The assertions are unchanged — this only makes them read a
 * settled page instead of a random one. Same fix step 9 applied to the e2e (`e2e/session-intro.spec.ts`).
 */
// Navigation uses `domcontentloaded` and readiness is decided HERE, never by `networkidle`.
// `networkidle` is a proxy for "the app is up" and a bad one: this app holds a WebSocket and keeps
// polling, so on a loaded machine the connection table can stay busy past the budget — run
// 35499442256's visual job died on its very first `goto` that way (30s, zero assertions, no
// screenshot). The shell that HOLDS for three polls below is the real target state; a page whose
// app never boots still fails here, loudly (`waitForSelector ... Timeout`).
async function waitForAppReadyOnce(page, timeout) {
  await page.waitForSelector('[data-testid="app-root"]', { state: "attached", timeout });
  // …but "a root node exists" is NOT "the app is up". Sampled every 100ms on a cold module graph
  // (2026-09-17, fresh vite, ?overlay=1, empty session list): splash 321ms → the real tree paints
  // for roughly ONE FRAME at ~1.9s → splash again (the boot latch) → the settled shell at 3.9s.
  // A selector wait lands in that ~100ms window often enough to measure the splash, which is how
  // this harness produced a phantom "the rail-top pin button is missing (D21)" once in the dark
  // theme and passed the identical section in the light theme. So require the shell to HOLD for
  // three polls (~0.4-0.6s, several times the false window) before any section measures anything.
  // This only ever waits longer; every assertion below reads a settled page.
  await page.waitForFunction(
    () => {
      const shellUp =
        document.querySelector('[data-testid="app-root"]') &&
        document.querySelector(".sidebar") &&
        !document.querySelector(".boot-splash");
      window.__appReadyStreak = shellUp ? (window.__appReadyStreak || 0) + 1 : 0;
      return window.__appReadyStreak >= 3;
    },
    { polling: 200, timeout },
  );
  // One short settle for the first paint after the splash (fonts, the finale's fade).
  await page.waitForTimeout(400);
}

// A page that did not boot is not a product verdict. The dev server can be slow on a loaded
// machine, and the budget above is a boot budget, not an assertion: runs 35497950367 (at
// `checkIconParityAndNarrowComposer`) and 35510413183 (at `checkDispatchedTasks`) each died with
// `app-root` never attaching in 30s on a fresh context, right after the SAME build had booted the
// same page several times in the same run.
//
// The retry for that used to be a single `reload` inside this function. It now lives in the
// bounded navigation loop (`scripts/gui_nav.cjs`, called from `openPage`/`reopen`), which retries
// with a fresh navigation — the same budget, a stronger reset — and cannot mask a build that does
// not boot, because all of its attempts fail together. What stays HERE is the other half: a bare
// "Timeout 30000ms exceeded" answers nothing about WHY, so every boot failure prints the facts a
// person needs — what page this is (url + readyState + whether the root/splash/sidebar are in the
// DOM + the first line of body text), whether the backend behind it answers (when BACKEND_URL is
// provided), and the tail of the runner's vite/backend logs. Those are the facts CI run
// 35510413183's failure did not carry — it took a re-read of the workflow to even learn which
// server the harness had been pointed at.
function tailOf(file, lines = 10) {
  try {
    const text = fs.readFileSync(file, "utf8").trimEnd().split("\n");
    return text.slice(-lines).map((line) => line.slice(0, 200));
  } catch {
    return null;
  }
}

async function bootFacts(page) {
  const facts = [`url=${page.url()}`];
  try {
    const dom = await page.evaluate(() => ({
      readyState: document.readyState,
      title: document.title,
      appRoot: !!document.querySelector('[data-testid="app-root"]'),
      splash: !!document.querySelector(".boot-splash"),
      sidebar: !!document.querySelector(".sidebar"),
      body: (document.body && document.body.innerText ? document.body.innerText : "")
        .trim()
        .replace(/\s+/g, " ")
        .slice(0, 120),
    }));
    facts.push(
      `readyState=${dom.readyState}`,
      `appRoot=${dom.appRoot}`,
      `splash=${dom.splash}`,
      `sidebar=${dom.sidebar}`,
      `title=${JSON.stringify(dom.title)}`,
      `body=${JSON.stringify(dom.body)}`,
    );
  } catch (e) {
    facts.push(`dom=(unavailable: ${String(e).split("\n")[0].slice(0, 60)})`);
  }
  const backend = (process.env.BACKEND_URL || "").replace(/\/$/, "");
  if (backend) {
    const token = process.env.BACKEND_TOKEN || process.env.COWORKER_API_TOKEN || "";
    const health = await fetch(`${backend}/v1/health`, {
      headers: token ? { "X-Kdna-Work-Token": token } : {},
    })
      .then((r) => `${backend} → HTTP ${r.status}`)
      .catch((e) => `${backend} → ${String(e).split("\n")[0].slice(0, 60)}`);
    facts.push(`backend=${health}`);
  }
  // CI supplies only logs owned by its foreground visual scope. Local/manual
  // callers retain the historical diagnostic fallback; assertions are unchanged.
  for (const file of [
    process.env.GUI_VISUAL_VITE_LOG || "/tmp/vite.log",
    process.env.GUI_VISUAL_BACKEND_LOG || "/tmp/backend.log",
  ]) {
    const tail = tailOf(file);
    if (tail) facts.push(`${file} tail: ${tail.join(" | ")}`);
  }
  return facts;
}

async function appReady(page, timeout = 30000) {
  try {
    await waitForAppReadyOnce(page, timeout);
  } catch (err) {
    for (const fact of await bootFacts(page)) console.log(`    · ${fact}`);
    throw err;
  }
}

// ── Bounded navigation (C6 补三 / 补四, 2026-09-21) ──────────────────────────────────────────
//
// The gate's OTHER half died the same way for two runs in a row: `HARNESS FAIL page.goto: Timeout
// 30000ms exceeded.` while the failure block said `0 failing assertion(s)` — not one visual
// assertion was red. Run 35572056849 (head fe5ea1e) died inside `pinnedContext`; run 35575658077
// (head 98ef129) died inside `checkIconParityAndNarrowComposer`. Different sections, same shape.
// The bounded retry, the named `NavFailure` and the reasoning live in `scripts/gui_nav.cjs` (which
// `scripts/gui_nav_retry_probe.cjs` exercises directly against a deliberately delayed route).
//
// Here the two halves are composed: `openPage`/`reopen` navigate within their bounds and then wait
// for the app's own target state, so "loaded but never came up" is retried by the same loop as a
// dead socket — while every visual assertion that ran before or after is left exactly as it was.
const { openPage: navigateAndWait, reopen: reloadAndWait } = require("./gui_nav.cjs");
// C6 补七: the same treatment the navigation got, for the harness's own CLICKS — one bounded, named
// click loop shared with its probe (`scripts/gui_update_centre_row_probe.cjs`), see its header.
const { clickBounded } = require("./gui_bounded.cjs");

const openPage = (page, url, { label, timeout = 30000 } = {}) =>
  navigateAndWait(page, url, { label, readyMs: timeout, ready: appReady });

const reopen = (page, { label, timeout = 30000 } = {}) =>
  reloadAndWait(page, { label, readyMs: timeout, ready: appReady });

// ── Reading a surface that fetches its own data ──────────────────────────────────────────────
// Two sections below (员工 roster, 派活 D36) click a rail door and then read a view that loads its
// own JSON. The click is synchronous and the fetch is not: run 35451375413 read the LOADING paint
// as a defect in both themes ("the task surface drew no list" / "the live task is not on the
// surface" / "the roster has no ops-desk row" / "an empty roster does not render the honest empty
// state") while the identical build was green in the local rehearsal. So every data-dependent
// read says WHICH element it is waiting for and waits for it, bounded — never "whatever is on
// screen right now" and never a sleep. A surface that keeps loading, or that really lost its
// list, still fails: the budget is what makes the difference between "not yet" and "not there".
const SURFACE_VISIBLE_MS = Number(process.env.GUI_VISUAL_WAIT_MS || 15000);

async function waitVisible(page, selector, timeout = SURFACE_VISIBLE_MS) {
  return page
    .locator(selector)
    .first()
    .waitFor({ state: "visible", timeout })
    .then(() => true)
    .catch(() => false);
}

// Print-only diagnostics (never a verdict): which state a surface is in when an assertion about
// its contents fails. Answers "loading, empty, error or wrong data?" from the CI log itself,
// which is the question this gate could not answer from run 35451375413's log.
async function surfaceState(page, testIds) {
  const seen = [];
  for (const id of testIds) {
    if (await page.locator(`[data-testid="${id}"]`).count()) seen.push(id);
  }
  return seen.length ? seen.join(", ") : "none of " + testIds.join("/");
}

// A first screen puts status rows ABOVE the input box while its own async entry is unresolved
// (`permission-mode-status` is the one a fresh first screen has: it renders once the session
// connection is up and stays until the mode is confirmed over the socket). Measuring the
// chips → box rhythm while such a row is up reads a settled-looking but taller group: run
// 35494859505 measured 63px on the runner where this machine measures 20px — 43px of transient
// chrome between the chips and the box, identical in both themes, on a build that measured the
// same geometry in other runs. So the rhythm is only measured once the wrap has nothing above
// the box, bounded; if it never settles, the gate NAMES the rows that were still up (a number
// nobody can act on is worse than the state that produced it).
async function waitForNoPreBoxRows(page, timeout = SURFACE_VISIBLE_MS) {
  const settled = await page
    .waitForFunction(
      () => {
        const wrap = document.querySelector(".composer-wrap");
        const card = wrap && wrap.querySelector(":scope > .composer");
        // …and it has to HOLD (three 100ms polls ≈ 0.3s): a single frame with no row between two
        // renders — React re-renders the wrap often enough to produce one — is not a settled
        // first screen.
        const clear = !!wrap && !!card && wrap.firstElementChild === card;
        window.__noPreBoxStreak = clear ? (window.__noPreBoxStreak || 0) + 1 : 0;
        return window.__noPreBoxStreak >= 3;
      },
      null,
      { polling: 100, timeout },
    )
    .then(() => true)
    .catch(() => false);
  if (settled) return [];
  return page.evaluate(() => {
    const wrap = document.querySelector(".composer-wrap");
    const card = wrap && wrap.querySelector(":scope > .composer");
    if (!wrap || !card) return ["(no .composer-wrap / .composer to measure)"];
    const out = [];
    for (const child of wrap.children) {
      if (child === card) break;
      const r = child.getBoundingClientRect();
      out.push(
        `${child.getAttribute("data-testid") || child.className || child.tagName} ` +
          `h=${Math.round(r.height)} "${(child.textContent || "").trim().slice(0, 40)}"`,
      );
    }
    return out.length
      ? out
      : ["(the box is not the wrap's first child, but nothing measurable sits above it)"];
  });
}

// ── What is this section actually driving? ───────────────────────────────────────────────────
// Two of this gate's reds were "it measured something else". Run 35294937180 had Playwright
// walking the OWNER's `tauri dev`: the job's own vite could not bind port 1420, the readiness
// curl was answered by the dev server that already owned [::1]:1420, and the resulting
// `waitForAppSelector('[data-testid="app-root"]')` 30s timeout read as an app bug for a day.
// A URL on its own does not settle it either — the dev instance runs the same working tree, so
// "the right selectors are there" is not the same as "this is the build this job made".
//
// So every section now says out loud what it measured, and a mismatch FAILS the section instead
// of producing more phantom geometry from the wrong window:
//   · the page's origin must be the harness target (GUI_URL) — not a server that happens to
//     answer there;
//   · when CI stamps a build marker (`CI_EXPECTED_SHA`, written by the workflow), the served
//     `/ci-build.json` must carry that exact commit — this is what separates "our checkout"
//     from "the owner's dev instance", which serves an identical-looking tree;
//   · a selector this checkout introduced must really be in the DOM, so an older build cannot
//     pass by looking similar.
// Locally the marker checks are informational (no CI_EXPECTED_SHA, no marker file).
const EXPECTED_SHA = process.env.CI_EXPECTED_SHA || "";
const BUILD_MARKER = "/ci-build.json";
const TARGET_WITNESS = '[data-testid="rail-new-task-shortcut"]';
const WITNESS_SINCE = "step 16 (the ⌘N hint on the rail's 新任务 row)";

async function targetProblems(page, label) {
  const problems = [];
  const served = new URL(page.url());
  const want = new URL(BASE);
  if (served.origin !== want.origin) {
    problems.push(
      `${label}: the page is served from ${served.origin}, but the harness target is ` +
        `${want.origin} — this section would have measured a foreign server`,
    );
  }
  let sha = null;
  try {
    const response = await page.request.get(`${BASE}${BUILD_MARKER}`);
    if (response.ok()) sha = (await response.json()).sha || null;
  } catch {
    /* no marker on disk: only a failure when CI asked for one */
  }
  if (EXPECTED_SHA && sha !== EXPECTED_SHA) {
    problems.push(
      `${label}: the served build marker is ${sha ? sha.slice(0, 12) : "absent"}, and CI asked for ` +
        `${EXPECTED_SHA.slice(0, 12)} — the page under test is not the checkout this job made`,
    );
  }
  const witness = await page.locator(TARGET_WITNESS).count();
  if (!witness) {
    problems.push(
      `${label}: ${TARGET_WITNESS} is missing — the page under test predates ${WITNESS_SINCE}`,
    );
  }
  console.log(
    `  [target] ${label}: ${page.url()} · build ${sha ? sha.slice(0, 12) : "(no marker)"} · ` +
      `witness ${witness ? "present" : "MISSING"}`,
  );
  return problems;
}

// ── Failure evidence that does not need an artifact quota ────────────────────────────────────
// GitHub's artifact storage for this account is full ("Failed to CreateArtifact: Artifact
// storage quota has been hit"), so a red visual gate has to leave its evidence somewhere else.
// Every failure line, plus the raw geometry the sections measured, goes into ONE bounded
// `::group::` block in the job log, and the smallest failure screenshot rides along as base64
// when it fits under a hard cap. The CI step also copies the screenshot directories out of the
// checkout (`$RUNNER_TEMP/kdna-visual-fail/<run-id>`) because the next checkout's
// `git clean -ffdx` deletes anything left inside it.
// `harness` is the third bucket, and it exists because of what the two C6 补 runs reported: the
// failure block read `KDNA visual failure evidence — 0 failing assertion(s)` and the only thing
// that actually went wrong (the page never came back) was a bare `HARNESS FAIL page.goto: Timeout
// 30000ms exceeded.` above it. A harness-level failure now lands in the SAME block, named.
const DIAG = { lines: [], notes: [], harness: [], maxLines: 40, maxNoteChars: 3000, maxPngBytes: 64 * 1024 };
function diagNote(label, value) {
  DIAG.notes.push(`${label}: ${typeof value === "string" ? value : JSON.stringify(value)}`);
}
function diagFail(lines) {
  for (const line of lines) DIAG.lines.push(line);
}
// Every section already prints its failures as "  ✖ …"; capture exactly those, so adding evidence
// stays one hook instead of twenty edits.
const rawLog = console.log.bind(console);
console.log = (...args) => {
  if (typeof args[0] === "string" && args[0].startsWith("  ✖ ")) DIAG.lines.push(args[0].slice(4));
  rawLog(...args);
};
async function printDiag(outDir) {
  console.log(
    `::group::KDNA visual failure evidence — ${DIAG.lines.length} failing assertion(s), ` +
      `${DIAG.harness.length} harness failure(s)`,
  );
  for (const line of DIAG.harness) console.log(`  ! ${line.slice(0, 500)}`);
  DIAG.lines.slice(0, DIAG.maxLines).forEach((line) => console.log(`  ✖ ${line}`));
  if (DIAG.lines.length > DIAG.maxLines) {
    console.log(`  … ${DIAG.lines.length - DIAG.maxLines} more (bounded: ${DIAG.maxLines})`);
  }
  let budget = DIAG.maxNoteChars;
  for (const note of DIAG.notes) {
    if (budget <= 0) { console.log("  … geometry notes truncated"); break; }
    console.log(`  · ${note.slice(0, 500)}`);
    budget -= 500;
  }
  let files = [];
  try {
    files = fs.readdirSync(outDir)
      .filter((f) => f.endsWith(".png"))
      .map((f) => ({ f, size: fs.statSync(path.join(outDir, f)).size }));
  } catch { /* the run may have died before writing anything */ }
  const smallest = files.filter((e) => e.size <= DIAG.maxPngBytes).sort((a, b) => a.size - b.size)[0];
  if (smallest) {
    console.log(`  · smallest screenshot ${smallest.f} (${smallest.size}B) as base64, cap ${DIAG.maxPngBytes}B:`);
    console.log(fs.readFileSync(path.join(outDir, smallest.f)).toString("base64"));
  } else {
    console.log(`  · no screenshot under the ${DIAG.maxPngBytes}B cap (${files.length} files in ${outDir})`);
  }
  try {
    fs.writeFileSync(path.join(outDir, "failures.txt"),
      DIAG.harness.map((l) => `harness: ${l}`).join("\n")
        + "\n" + DIAG.lines.join("\n") + "\n\n" + DIAG.notes.join("\n") + "\n");
  } catch { /* best effort */ }
  // The durable copy, outside the checkout (see EXT_OUT). Both the screenshots and the text go
  // there; the absolute path is printed so it can be quoted without re-reading a workflow file.
  let kept = null;
  try {
    fs.mkdirSync(EXT_OUT, { recursive: true });
    fs.writeFileSync(path.join(EXT_OUT, "failures.txt"),
      DIAG.harness.map((l) => `harness: ${l}`).join("\n")
        + "\n" + DIAG.lines.join("\n") + "\n\n" + DIAG.notes.join("\n") + "\n");
    for (const entry of files) {
      fs.copyFileSync(path.join(outDir, entry.f), path.join(EXT_OUT, entry.f));
    }
    kept = `${EXT_OUT} (${files.length + 1} file(s))`;
  } catch (e) {
    kept = `${EXT_OUT} (copy failed: ${String(e).split("\n")[0].slice(0, 80)})`;
  }
  console.log(`  · failure evidence kept OUTSIDE the checkout at ${kept}`);
  console.log("::endgroup::");
}

// ── Measure only a settled page ──────────────────────────────────────────────────────────────
// The D27/D28 hit tests moved between runs on identical code (12 findings across four sizes in
// run 35303312417, 3 findings at one size in run 35307482049, green four times locally) while the
// assertions never changed — the signature of reading geometry while the page is still moving.
// The judgments below are untouched; this only refuses to read until the fonts are in AND two
// consecutive samples of the same boxes are byte-identical, then flushes two animation frames.
async function settleWaits(page, selectors, timeout = 15000) {
  await page.evaluate(() =>
    document.fonts && document.fonts.ready ? document.fonts.ready.then(() => true) : true,
  );
  await page.waitForFunction(
    (sels) => {
      const sample = () =>
        sels
          .map((sel) => {
            const el = document.querySelector(sel);
            if (!el) return "missing";
            const r = el.getBoundingClientRect();
            const cs = getComputedStyle(el);
            return [r.left, r.top, r.right, r.bottom]
              .map((v) => Math.round(v * 100))
              .concat([cs.paddingLeft, cs.fontSize])
              .join(",");
          })
          .join("|");
      const now = sample();
      window.__settleStreak = now === window.__settleSeen ? (window.__settleStreak || 0) + 1 : 0;
      window.__settleSeen = now;
      return window.__settleStreak >= 2;
    },
    selectors,
    { polling: 100, timeout },
  );
  await page.evaluate(
    () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true)))),
  );
}

async function clickIfVisible(page, selector, name) {
  const loc = page.locator(selector).first();
  try {
    await loc.waitFor({ state: "visible", timeout: 3000 });
    await loc.click();
    await page.waitForTimeout(900);
    return true;
  } catch {
    console.log(`  (skip) ${name} not visible`);
    return false;
  }
}

// Dismiss an open menu/popover by clicking its own backdrop (the element a click anywhere
// outside actually lands on). Coordinates are inside the backdrop and clear of the panel.
async function clickBackdrop(page) {
  const backdrop = page.locator(".fixed.inset-0.z-30").first();
  if (await backdrop.isVisible().catch(() => false)) {
    await backdrop.click({ position: { x: 4, y: 4 } }).catch(() => {});
    await page.waitForTimeout(300);
  }
  // A full-screen dialog overlay (`fixed inset-0 z-50`) is the other "outside" a click can land
  // on. Closing it keeps one finding from cascading into every later step.
  const overlay = page.locator('[data-testid="create-kdna-modal"]').first();
  if (await overlay.isVisible().catch(() => false)) {
    await overlay.click({ position: { x: 4, y: 4 } }).catch(() => {});
    await page.waitForTimeout(300);
  }
}

// Click only if the control is really there: a missing first-screen control must be REPORTED
// as a finding, not crash the run (the report is the evidence).
async function clickIfPresent(page, selector) {
  const loc = page.locator(selector).first();
  if (!(await loc.isVisible().catch(() => false))) return false;
  await loc.click({ timeout: 5000 }).catch(() => {});
  await page.waitForTimeout(400);
  return true;
}

// Step 12 (D22): the panel's toggle moved into the conversation header, which an EMPTY
// conversation does not render — so the door that works from every state is the shortcut
// (⌘⇧B / Ctrl+Shift+B). Exercised here rather than assumed, because "the panel became
// unreachable before your first message" is exactly the regression this step could introduce.
async function toggleRailByKeyboard(page) {
  const mod = process.platform === "darwin" ? "Meta" : "Control";
  await page.keyboard.press(`${mod}+Shift+B`);
  await page.waitForTimeout(500);
}

// D1–D4: the first screen, asserted against a pinned empty state (see the header).
// Empty conversations retain the shared viewing-area toggle (Owner §8.7).
// Conversation-specific search/history still require history; the control must work.
async function checkEmptyConversationActions(page, theme, problems) {
  const push = (message) => problems.push(`${theme}: ${message}`);
  const visible = async (selector) => page.locator(selector).first().isVisible().catch(() => false);
  for (const [selector, name] of [[SESSION_HEAD.actionSearch, "search"], [SESSION_HEAD.actionHistory, "history"]]) {
    if (await visible(selector)) push(`empty conversation renders a conversation-specific ${name} control`);
  }
  const groups = page.locator(SESSION_HEAD.actions);
  if ((await groups.count()) !== 1 || !(await visible(SESSION_HEAD.actions))) {
    push("empty conversation has no unique visible shared viewing control group");
    return;
  }
  const buttons = groups.locator("button");
  if ((await buttons.count()) !== 1) push("empty conversation shared control group must contain only the viewing toggle");
  const toggles = page.locator(SESSION_HEAD.actionPanel);
  if ((await toggles.count()) !== 1 || (await groups.locator(SESSION_HEAD.actionPanel).count()) !== 1 || !(await visible(SESSION_HEAD.actionPanel))) {
    push("empty conversation has no unique visible viewing toggle");
    return;
  }
  const toggle = toggles.first();
  const hit = await toggle.evaluate((button) => {
    const r = button.getBoundingClientRect();
    const target = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    return Boolean(target && (target === button || button.contains(target)));
  });
  if (!hit) push("empty conversation viewing toggle is covered at its centre");
  if (!(await toggle.getAttribute("aria-label"))?.trim() || !(await toggle.getAttribute("title"))?.trim()) {
    push("empty conversation viewing toggle has no accessible name or tooltip");
  }
  if (!(await toggle.isEnabled())) {
    push("empty conversation viewing toggle is disabled");
    return;
  }
  if (await visible(PANEL.rail)) push("empty conversation viewing area starts open");
  if (!hit) return;
  await toggle.click({ timeout: 5000 });
  const opened = await page.locator(PANEL.rail).first().waitFor({ state: "visible", timeout: 5000 }).then(() => true).catch(() => false);
  if (!opened || (await toggle.getAttribute("aria-pressed")) !== "true") {
    push("empty conversation viewing toggle does not open the viewing area");
  }
  await toggle.click({ timeout: 5000 });
  const closed = await page.locator(PANEL.rail).first().waitFor({ state: "hidden", timeout: 5000 }).then(() => true).catch(() => false);
  if (!closed || (await toggle.getAttribute("aria-pressed")) !== "false") {
    push("empty conversation viewing toggle does not close the viewing area");
  }
}

async function checkFirstScreen(page, theme, problems) {
  const seen = async (sel) => page.locator(sel).first().isVisible().catch(() => false);
  const need = async (sel, label) => {
    if (!(await seen(sel))) problems.push(`${theme}: missing ${label} (${sel})`);
  };

  // The context pickers are the input card's bottom layer; no detached AI notice remains.
  await need(FIRST_SCREEN.composerRow, "the composer's own row");
  if (await seen(FIRST_SCREEN.retiredAiNotice)) problems.push(`${theme}: the retired AI notice is standing under the input again`);

  // D1: no configuration gate in front of the first screen.
  if (await seen(".gate-overlay")) problems.push(`${theme}: folder gate shown on the first screen (D1)`);

  // D2 rev → D20: the mode control is NOT on this screen any more. It moved into the rail (where
  // it is asserted by `checkRailModeSwitch`), so this is now a stop-list, not a wish-list: any
  // trace of the old capsule here is a second control writing the same state.
  for (const [sel, label] of [
    [FIRST_SCREEN.segments, "the 任务 | KDNA capsule"],
    [FIRST_SCREEN.segmentCowork, "the old 任务 segment"],
    [FIRST_SCREEN.segmentKdna, "the old KDNA segment"],
    [FIRST_SCREEN.retiredSegment, "the retired 开发 segment"],
  ]) {
    if (await seen(sel)) problems.push(`${theme}: ${label} is still on the first screen (D20)`);
  }

  await need(FIRST_SCREEN.illustration, "the task welcome line drawing");
  const intro = page.locator('[data-testid="session-intro"]');
  const heading = intro.getByRole("heading", { level: 1, name: "今天要做点什么？", exact: true });
  if (await heading.count() !== 1 || !(await heading.isVisible())) problems.push(`${theme}: the task welcome has no unique visible heading`);
  if (await intro.locator("button, .greeting-mark").count()) problems.push(`${theme}: the welcome above the input carries a retired action or brand mark`);
  if (await seen(FIRST_SCREEN.illustration) && await page.locator(FIRST_SCREEN.illustration).getAttribute("aria-hidden") !== "true") problems.push(`${theme}: the decorative welcome drawing is exposed as task content`);

  // D3 + D13: the general task prompt includes the two prefixes the input understands.
  const placeholder = await page.locator("textarea").first().getAttribute("placeholder").catch(() => null);
  if (placeholder !== FIRST_SCREEN.placeholder + `（${FIRST_SCREEN.hintMention} · ${FIRST_SCREEN.hintSlash}）`) {
    problems.push(`${theme}: expected the general task prompt and both prefix hints, received ${JSON.stringify(placeholder)}`);
  }
  // D4: the permission picker names the mode in plain language, not process jargon.
  const permissionText = (await page.locator(FIRST_SCREEN.permissionMenu).first().innerText().catch(() => "")) || "";
  if (!permissionText.includes(FIRST_SCREEN.askBeforeEachStep)) {
    problems.push(`${theme}: permission picker reads ${JSON.stringify(permissionText)}, expected 每步先问我`);
  }

  // D4a: 空间 opens a SMALL POPOVER — not a modal, and it never covers the app.
  if (await clickIfPresent(page, FIRST_SCREEN.spaceMenu)) {
    await need(FIRST_SCREEN.spacePopover, "space popover");
    await need(FIRST_SCREEN.spaceChoose, "选择文件夹… row");
    if (await seen(".gate-overlay")) problems.push(`${theme}: 空间 opened a modal, not a popover`);
    if (await seen(FIRST_SCREEN.spacePopover)) {
      await page.screenshot({ path: path.join(OUT, `${theme}-01b-space-popover.png`) });
    }
    // A click outside must close it — a popover that traps the screen is a modal.
    await clickBackdrop(page);
    if (await seen(FIRST_SCREEN.spacePopover)) problems.push(`${theme}: 空间 popover did not close on a click outside`);
  } else {
    problems.push(`${theme}: missing 空间 picker`);
  }

  // D4b: 权限 reuses the existing permission menu (same three modes, plain-language labels).
  if (await clickIfPresent(page, FIRST_SCREEN.permissionMenu)) {
    await need(FIRST_SCREEN.modeMenu, "permission menu");
    const menuText = (await page.locator(FIRST_SCREEN.modeMenu).first().innerText().catch(() => "")) || "";
    for (const expected of [FIRST_SCREEN.askBeforeEachStep, "仅讨论", "完全放权"]) {
      if (!menuText.includes(expected)) problems.push(`${theme}: permission menu is missing ${expected}`);
    }
    if (menuText.includes("审批后执行")) {
      problems.push(`${theme}: permission menu still shows the process jargon 审批后执行`);
    }
    await clickBackdrop(page);
    if (await seen(FIRST_SCREEN.modeMenu)) problems.push(`${theme}: permission menu did not close on a click outside`);
  } else {
    problems.push(`${theme}: missing 权限 picker on the first screen`);
  }

  // D6 rev: the conversation is the product — the side panel starts CLOSED.
  if (await seen(PANEL.rail)) problems.push(`${theme}: the side panel is open on the first paint (D6 rev)`);
  // Step 12 (D22, 2026-09-17) INVERTS what this line used to require. The owner's first sentence
  // was "在没有会话…右上角不显示": with no conversation there is no header, and the panel toggle
  // now lives in that header — so a toggle here would be the defect, not the feature. The panel
  // stays reachable through ⌘⇧B, which `checkPanelStructure` exercises from this very screen.
  if (await seen(PANEL.retiredTopbarToggle)) {
    problems.push(`${theme}: an empty conversation still offers the topbar panel toggle (D22)`);
  }
  // Progress lives in the conversation and only when it has data: the empty transcript shows none.
  if (await seen(PANEL.turnProgress)) {
    problems.push(`${theme}: the inline progress line renders with no plan/turn data (D6 rev)`);
  }

  // D7 ① (steps 6–7), moved here by step 8: the per-turn attribution and the asset's declared
  // scope belong to an ANSWER, so an empty conversation must carry neither — a chip that appears
  // before any turn has run can only be the activation ledger talking, which is exactly the claim
  // the per-turn design refuses to make. (This used to live in the session-head section, which
  // step 8 moved onto a conversation that HAS history.)
  const turnAttribution = await page.locator('[data-testid="message-kdna"]').count();
  if (turnAttribution) {
    problems.push(`${theme}: the empty conversation already wears a per-turn judgment chip (${turnAttribution})`);
  }
  const declaredScope = await page.locator('[data-testid="message-kdna-scope"]').count();
  if (declaredScope) {
    problems.push(`${theme}: a declared-scope panel is rendered outside any answer (${declaredScope})`);
  }
  // Step 8 (D18) removed the whole head from an EMPTY conversation: the title would repeat the hero
  // and its search would be the rail's second search. **B2 (Owner R15, 2026-09-21) brings the BAND
  // back on the first screen** — the standing head (one door + three facts) has to exist there, and
  // hiding the whole band was what hid the only door to the overview. D18's two actual complaints
  // stay asserted one level down: no title or history-specific controls; the shared viewing toggle remains.
  if (await seen(SESSION_HEAD.title)) {
    problems.push(`${theme}: the empty conversation renders a session title (D18)`);
  }
  await checkEmptyConversationActions(page, theme, problems);
}

// Step 4 (D13): 首屏降噪 — the first screen is THREE layers (title / one chip row / composer), and
// this is where that stops being an opinion. The wish-list and the stop-list are asserted
// together: the five task CARDS, their sub-lines, the lede sentence, the "Configure ›" detour and
// the footer hint line must all be GONE, not merely supplemented. It runs against the same pinned
// empty state as checkFirstScreen, so it never depends on the runner's own conversations.
async function checkFirstScreenDedensify(page, theme, problems) {
  const seen = async (sel) => page.locator(sel).first().isVisible().catch(() => false);
  const count = async (sel) => page.locator(sel).count();
  const textOf = async (sel) => (await page.locator(sel).first().innerText().catch(() => "")) || "";
  const need = async (sel, label) => {
    if (!(await seen(sel))) problems.push(`${theme}: missing ${label} (${sel})`);
  };

  // 1. The lede sentence under the title is gone — as text, in the copy, and in the locale file.
  if (await seen(FIRST_SCREEN.retiredLede)) {
    problems.push(`${theme}: the lede sentence still renders under the title (D13)`);
  }
  const body = (await page.locator("body").innerText().catch(() => "")) || "";
  if (body.includes(FIRST_SCREEN.retiredLedeText)) {
    problems.push(`${theme}: the lede copy is still reachable on the first screen (D13)`);
  }

  // 2. ONE row, three chips, plain text. Four cards used to be here (five with the onboarding
  //    guide); the two connector recipes, all sub-lines and all trailing actions are gone.
  const chips = page.locator(FIRST_SCREEN.chip);
  const chipCount = await chips.count();
  if (chipCount !== FIRST_SCREEN.chipCount) {
    problems.push(`${theme}: the starter row has ${chipCount} chips, expected ${FIRST_SCREEN.chipCount}`);
  }
  for (const [label, sel] of [["folder", FIRST_SCREEN.chipFolder], ["draft", FIRST_SCREEN.chipDraft], ["plan", FIRST_SCREEN.chipPlan]]) {
    if (!(await seen(sel))) problems.push(`${theme}: the ${label} starter chip is missing (D13)`);
  }
  if (await seen(FIRST_SCREEN.retiredGhSlackChip)) {
    problems.push(`${theme}: the retired GitHub+Slack task card is still rendered (D13)`);
  }
  if (await count(FIRST_SCREEN.retiredTaskCard)) {
    problems.push(`${theme}: the retired task CARDS still render (${await count(FIRST_SCREEN.retiredTaskCard)} found, D13)`);
  }
  if (await count(FIRST_SCREEN.retiredTaskCardSub)) {
    problems.push(`${theme}: starter rows still carry an outcome sub-line (D13)`);
  }
  if (body.includes(FIRST_SCREEN.retiredConfigure)) {
    problems.push(`${theme}: a starter row still offers the ${FIRST_SCREEN.retiredConfigure} detour (D13)`);
  }
  if (chipCount > 0) {
    const tops = await chips.evaluateAll((els) => els.map((el) => Math.round(el.getBoundingClientRect().top)));
    if (new Set(tops).size !== 1) {
      problems.push(`${theme}: the starter chips wrap onto ${new Set(tops).size} rows, expected one (D13)`);
    }
    await page.screenshot({ path: path.join(OUT, `${theme}-01g-chips.png`) });
  }

  // 3. A chip fills the input box and does nothing else: no settings drawer, no folder form.
  const box = page.locator("textarea").first();
  const prefill = async (sel, expected, label) => {
    await box.fill("");
    if (!(await clickIfPresent(page, sel))) {
      problems.push(`${theme}: the ${label} starter chip is not clickable (D13)`);
      return;
    }
    const value = await box.inputValue().catch(() => "");
    if (value !== expected) {
      problems.push(`${theme}: clicking the ${label} chip put ${JSON.stringify(value)} in the box, expected its prompt`);
    }
    if (await seen(FIRST_SCREEN.addFolderInput)) {
      problems.push(`${theme}: the ${label} chip opened an add-folder form (D13 — the 空间 picker owns that)`);
    }
  };
  await prefill(FIRST_SCREEN.chipFolder, FIRST_SCREEN.folderPrompt, "folder");
  await prefill(FIRST_SCREEN.chipDraft, FIRST_SCREEN.draftPrompt, "draft");
  await prefill(FIRST_SCREEN.chipPlan, FIRST_SCREEN.planPrompt, "plan");
  // Clicking a chip must not navigate anywhere either — the first screen is still the first screen.
  if (!(await seen(FIRST_SCREEN.chipRow))) {
    problems.push(`${theme}: a starter chip click left the first screen (D13)`);
  }
  await box.fill("");
  // Leave no modal/popover behind for the steps that follow (the panel entry must be reachable).
  await page.keyboard.press("Escape").catch(() => {});
  await clickBackdrop(page);

  // 4. Step 5 (D16): the two pickers live INSIDE the box's left group (one of each, same
  //    popovers), and the ONLY thing under the box is the AI notice. The old footer line and the
  //    orphan 空间 line that replaced it mid-session are both gone — that is what the owner's
  //    "框下面还有孤立的一行 空间" complaint was about.
  if (await seen(FIRST_SCREEN.retiredHints)) {
    problems.push(`${theme}: the footer hint line still renders (D13 — it moved into the placeholder)`);
  }
  for (const [sel, label] of [[FIRST_SCREEN.retiredFooter, "first-screen footer"], [FIRST_SCREEN.retiredSpaceLine, "orphan 空间 line"]]) {
    if (await seen(sel)) problems.push(`${theme}: ${label} still renders under the box (D16)`);
  }
  // Step 8 (D18) moved 空间/权限 OUT of the box's own row and into the light strip under the box
  // (WorkBuddy's first-screen shape), so the row carries only ＋ and the 更多 / 模型 / 发送 group.
  // What step 5 was really guarding — "exactly one of each, and never in two places at once" — is
  // unchanged, and so is the assertion; only the row it points at moved.
  const row = page.locator(FIRST_SCREEN.composerRow).first();
  const rowText = (await row.innerText().catch(() => "")) || "";
  const strip = page.locator(FIRST_SCREEN.composerStrip).first();
  if (!(await strip.isVisible().catch(() => false))) {
    problems.push(`${theme}: the first screen has no strip under the box for 空间/权限 (D18)`);
  }
  const stripText = (await strip.innerText().catch(() => "")) || "";
  for (const expected of ["空间", "权限"]) {
    if (!stripText.includes(expected)) problems.push(`${theme}: the strip under the box lost its ${expected} picker`);
    if (rowText.includes(expected)) {
      problems.push(`${theme}: the ${expected} picker is back inside the box's own row on the first screen (D18)`);
    }
  }
  for (const [sel, label] of [[FIRST_SCREEN.spaceMenu, "空间"], [FIRST_SCREEN.permissionMenu, "权限"]]) {
    const inStrip = await strip.locator(sel).count().catch(() => -1);
    const anywhere = await page.locator(sel).count().catch(() => -1);
    if (inStrip !== 1) problems.push(`${theme}: the strip carries ${inStrip} ${label} control(s), expected exactly 1 (D18)`);
    if (anywhere !== 1) problems.push(`${theme}: the screen carries ${anywhere} ${label} control(s) — one control, one place (D16/D18)`);
  }
  if (await seen(FIRST_SCREEN.retiredAiNotice)) problems.push(`${theme}: the retired AI notice is standing under the input again`);
  if (!(await page.locator('.composer > [data-testid="composer-strip"]').isVisible().catch(() => false))) {
    problems.push(`${theme}: first-screen context settings are detached from the shared input card`);
  }
  for (const gone of [FIRST_SCREEN.hintMention, FIRST_SCREEN.hintSlash]) {
    if (rowText.includes(gone)) problems.push(`${theme}: the row still carries the hint ${gone} (D13)`);
  }
  // D16: the two readouts that used to stand in the row are behind 更多 now. Standing = a
  // failure; one click away = the design.
  if (await seen(FIRST_SCREEN.retiredUsageChip)) {
    problems.push(`${theme}: the token counter is standing in the composer row again (D16)`);
  }
  if (await page.locator('[aria-label="开始语音输入"], [aria-label="在设置中配置语音输入"]').count()) {
    problems.push(`${theme}: the mic is standing in the composer row again (D16)`);
  }
  await need(FIRST_SCREEN.composerMore, "the 更多 button in the composer row");
  // The strip's own controls are nameable (owner ask): an icon nobody can name is a decoration.
  for (const sel of [FIRST_SCREEN.composerMore]) {
    const button = page.locator(sel).first();
    const aria = await button.getAttribute("aria-label").catch(() => null);
    const title = await button.getAttribute("title").catch(() => null);
    if (!aria) problems.push(`${theme}: ${sel} has no aria-label`);
    if (!title) problems.push(`${theme}: ${sel} has no title`);
  }

  // 5. The topbar carries the panel toggle and nothing else: no "产出 (N)" chip (it moved to the
  //    panel's 成果 tab, asserted in checkPanelStructure).
  if (await seen(FIRST_SCREEN.retiredTopbarArtifacts)) {
    problems.push(`${theme}: the topbar still carries the 产出 (N) chip (D13)`);
  }
  const actions = await textOf(".main-topbar-actions");
  if (actions.includes("产出")) problems.push(`${theme}: the topbar still reads 产出 (D13)`);

  // 6. Vertical rhythm: the title sits right above the input box. The old layout floated it at the
  //    top of the column with the cards in the middle (~620px of dead band at 1440×900); the
  //    bottom-aligned three-layer first screen keeps it under a third of that.
  const gap = await page.evaluate((sel) => {
    const greeting = document.querySelector(sel);
    const box = document.querySelector("textarea");
    if (!greeting || !box) return null;
    return Math.round(box.getBoundingClientRect().top - greeting.getBoundingClientRect().bottom);
  }, ".intro-lead");
  if (gap === null) {
    problems.push(`${theme}: could not measure the title → input box distance`);
  } else if (gap > 300) {
    problems.push(`${theme}: the title sits ${gap}px above the input box (D13 — the dead band is back)`);
  }
}

// The rail top (owner direction 2026-09-16, step 3). Runs on the pinned empty state, like the
// first screen, because half of it is ABOUT that empty state.
// 会话头部 (step 5 / D15, 2026-09-16): the title is left-aligned at the reading edge, not floating
// in the middle of the top strip — the layout the owner read as worse than WorkBuddy's. Since step
// 13 (D24) that head OCCUPIES the top strip's band instead of sitting in a row below it, the strip
// itself carries no controls, and the column's own action group only offers what exists.
//
// The message identity row and the answer's action bar need a transcript, so they are asserted in
// e2e/session-head.spec.ts against the fixture agent; what can be checked on the first paint is
// the head itself, and that is what this does.
async function checkSessionHead(page, theme, problems) {
  const seen = async (sel) => page.locator(sel).first().isVisible().catch(() => false);
  const need = async (sel, label) => {
    if (!(await seen(sel))) problems.push(`${theme}: missing ${label} (${sel})`);
  };

  await need(SESSION_HEAD.head, "the conversation header");
  await need(SESSION_HEAD.title, "the conversation title");
  await need(SESSION_HEAD.actions, "the conversation's action group");

  // The retired layout centred the title on the top strip. It must be gone, not merely hidden by
  // an empty session — `activeTitle` always has a value (`新任务` on a fresh conversation).
  if (await page.locator(SESSION_HEAD.retiredCenteredTitle).count()) {
    problems.push(`${theme}: the title is still a centred top-strip element (D15)`);
  }
  const titleText = ((await page.locator(SESSION_HEAD.title).first().innerText().catch(() => "")) || "").trim();
  if (!titleText) problems.push(`${theme}: the conversation title is empty (D15)`);

  // Left-aligned at the READING edge: the title's left edge and the composer card's left edge are
  // the same line (both are the centred 48rem column), and the title is nowhere near the middle
  // of the column.
  // ── D24 (step 13): the header spans the COLUMN, at the reference's proportions ──────────────
  // The owner's own reading of the side-by-side: "我们的顶部整块被塞进了 768px 阅读栏，而 WorkBuddy
  // 的头部跨整个内容列宽". So the header is measured as a proportion of the CONTENT COLUMN, not
  // against the reading column — the old "title left == input box left" rule is retired here and
  // in the spec (D15 revision), because keeping it is what pinned the title 171px in.
  // The reference values are measured off the owner's WorkBuddy screenshot (940x805, sidebar
  // collapsed; column = x 2…937, so W = 935): name ink at x=27 → 0.0267; last icon ink ends at
  // x=917 → 0.0214. See docs/.../UI_STEP13_20260917.md §2 for the extraction.
  const geom = await page.evaluate((sel) => {
    const title = document.querySelector(sel.title);
    const actions = document.querySelector(sel.actions);
    const chat = document.querySelector(".main-chat");
    if (!title || !actions || !chat) return null;
    const t = title.getBoundingClientRect();
    const col = chat.getBoundingClientRect();
    return {
      colLeft: col.left,
      colWidth: col.width,
      titleLeftInset: t.left - col.left,
      // The ICON's ink, like the reference number — NOT the button box. A `.session-action-btn` is a
      // 28px tap target with a 15px glyph, so its box ends 6.5px past the ink on each side; comparing
      // boxes to an ink measurement would call a correctly-placed group 6.5px wrong.
      actionsRightInset: (() => {
        const btns = Array.from(actions.querySelectorAll("button")).filter(
          (b) => b.getBoundingClientRect().width > 0,
        );
        const last = btns[btns.length - 1];
        const svg = last && last.querySelector("svg");
        const ink = svg ? svg.getBoundingClientRect() : last && last.getBoundingClientRect();
        return ink ? col.right - ink.right : NaN;
      })(),
    };
  }, SESSION_HEAD);
  if (!geom || !geom.colWidth) {
    problems.push(`${theme}: could not measure the conversation header`);
  } else {
    const titleRatio = geom.titleLeftInset / geom.colWidth;
    if (Math.abs(titleRatio - REFERENCE_HEAD.titleInsetRatio) > BAND.ratioTolerance) {
      problems.push(
        `${theme}: the title's left inset is ${(titleRatio * 100).toFixed(2)}% of the content column ` +
          `(${Math.round(geom.titleLeftInset)}px of ${Math.round(geom.colWidth)}px), reference ` +
          `${(REFERENCE_HEAD.titleInsetRatio * 100).toFixed(2)}% ±${BAND.ratioTolerance * 100}% — D24`,
      );
    }
    const iconRatio = geom.actionsRightInset / geom.colWidth;
    if (Math.abs(iconRatio - REFERENCE_HEAD.iconInsetRatio) > BAND.ratioTolerance) {
      problems.push(
        `${theme}: the action group's right inset is ${(iconRatio * 100).toFixed(2)}% of the content ` +
          `column (${Math.round(geom.actionsRightInset)}px of ${Math.round(geom.colWidth)}px), reference ` +
          `${(REFERENCE_HEAD.iconInsetRatio * 100).toFixed(2)}% ±${BAND.ratioTolerance * 100}% — D24`,
      );
    }
    if (geom.titleLeftInset >= geom.colWidth / 2) {
      problems.push(`${theme}: the title is not left-aligned in the content column (D24)`);
    }
  }

  // ── D24 (step 13, owner direction 2026-09-17): the head rides the top band, on the axis ──────
  // "目前 顶部这里有问题，我们不需要显示判断资产，标题和右上角的按钮目前太低了". Three facts, measured:
  //   · the head starts at the column's top — there is no 48px strip of nothing above it;
  //   · the title block (name + facts line) centres on the traffic-light line, ±2px;
  //   · the action group centres on the same line, ±2px;
  //   · the retired 判断 chip exists nowhere;
  //   · the transcript still starts below the band (the head is absolutely placed, so nothing may
  //     slide under it — the title would be overwritten by the first message otherwise).
  const band = await page.evaluate((sel) => {
    const q = (s) => document.querySelector(s);
    const rect = (el) => (el ? el.getBoundingClientRect() : null);
    const head = q(sel.head);
    const col = q(".main-chat");
    const title = q(sel.title);
    const actions = q(sel.actions);
    const scroll = q(".main-scroll");
    if (!head || !col || !title || !actions) return null;
    const h = rect(head);
    const t = rect(title);
    const a = rect(actions);
    const c = rect(col);
    const sc = rect(scroll);
    // The first thing inside the transcript, whatever it is — the header→conversation rhythm.
    const first = document.querySelector(".main-scroll .transcript > *");
    const f = rect(first);
    return {
      colTop: c.top,
      headTop: h.top,
      headBottom: h.bottom,
      titleCentre: t.top + t.height / 2,
      titleBottom: t.bottom,
      actionsCentre: a.top + a.height / 2,
      scrollTop: sc ? sc.top : null,
      firstItemTop: f ? f.top : null,
      dragRegion: head.hasAttribute("data-tauri-drag-region"),
      chips: document.querySelectorAll(sel.retiredJudgmentChip).length,
      subtitle: document.querySelectorAll(sel.retiredSubtitle).length,
      // Step 13 last round (owner: "标题字号看着是 700…我们小一档"):
      titleFontSize: getComputedStyle(title).fontSize,
      titleFontWeight: getComputedStyle(title).fontWeight,
      // The biggest glyph in the action group — the size the three icons are drawn at.
      iconSize: (() => {
        const btns = Array.from(actions.querySelectorAll("button")).filter(
          (b) => b.getBoundingClientRect().width > 0,
        );
        const last = btns[btns.length - 1];
        const svg = last && last.querySelector("svg");
        return svg ? Math.round(svg.getBoundingClientRect().width) : null;
      })(),
    };
  }, SESSION_HEAD);
  if (!band) {
    problems.push(`${theme}: could not measure the conversation header's band (D24)`);
  } else {
    if (band.headTop - band.colTop > BAND.deadBandTolerance) {
      problems.push(
        `${theme}: the conversation header starts ${Math.round(band.headTop - band.colTop)}px below the ` +
          `column's top — the empty top strip is back above it (D24)`,
      );
    }
    for (const [name, centre] of [
      ["the title line", band.titleCentre],
      ["the action group", band.actionsCentre],
    ]) {
      if (Math.abs(centre - TRAFFIC_LIGHT_RECORD.centreY) > BAND.axisTolerance) {
        problems.push(
          `${theme}: ${name} centres ${(centre - TRAFFIC_LIGHT_RECORD.centreY).toFixed(1)}px off the ` +
            `traffic lights' line (centre ${centre.toFixed(1)} vs ${TRAFFIC_LIGHT_RECORD.centreY}, ` +
            `allowed ±${BAND.axisTolerance}) — D24`,
        );
      }
    }
    // The head is ONE line — the title. WorkBuddy's head has no facts line under it, and the model
    // (composer chip + every answer's action row) and the folder (composer's 空间 chip + the rail's
    // 概览) both have standing homes, so nothing here is the only copy of anything.
    if (band.subtitle !== 0) {
      problems.push(
        `${theme}: the conversation header still carries a facts subtitle under the title ` +
          `(${band.subtitle} of them) — D24 made the head one line`,
      );
    }
    // The retired D15 rule ("the title's left edge IS the input box's left edge") used to be
    // asserted here. Step 13 deleted the rule and its assertion — but only half of the deletion
    // landed: the branch below survived for one more step, reading `BAND.leftEdgeTolerance`, a
    // field that no longer exists. `Math.abs(x) > undefined` is always FALSE, so it could never
    // fail: a dead assertion that would have silently re-imposed the retired rule the moment
    // anyone re-added that field to BAND. Found and removed in step 14 while auditing this file
    // for exactly this class of defect. The surviving rule is the D24 one above (the title's inset
    // is measured as a PROPORTION of the content column, not against the reading column).
    // The header → first message rhythm. The owner read the old gap as "留大空": the head sat in
    // the flow below a 48px strip AND the transcript opened with 24px of its own.
    if (band.firstItemTop === null) {
      problems.push(`${theme}: the transcript is empty, so the header→message gap could not be measured (D24)`);
    } else {
      const rhythm = band.firstItemTop - band.titleBottom;
      if (rhythm > BAND.headerToFirstMax) {
        problems.push(
          `${theme}: the first message starts ${Math.round(rhythm)}px under the title line ` +
            `(allowed ≤${BAND.headerToFirstMax}) — the dead band under the header is back (D24)`,
        );
      }
    }
    if (band.chips !== 0) {
      problems.push(
        `${theme}: the retired 判断 chip is back in the top strip (${band.chips} of them) — D24 removed it ` +
          `from the header and did not re-home it to a second standing chip`,
      );
    }
    if (band.scrollTop === null) {
      problems.push(`${theme}: could not measure where the transcript starts under the header band (D24)`);
    } else if (band.scrollTop < band.headBottom - 1) {
      problems.push(
        `${theme}: the transcript starts at ${Math.round(band.scrollTop)}px but the header band ends at ` +
          `${Math.round(band.headBottom)}px — the first message would paint over the title (D24)`,
      );
    }
    // Type + icon size (D24, last round). The host font may round `20px` to something else on a
    // different platform, so the number is asserted rather than assumed — and `font-weight: 700`
    // is the other half of the side-by-side finding (the reference's stems are heavier than ours
    // were at 600, and the title was not the only place that read true).
    if (band.titleFontSize !== `${REFERENCE_HEAD.titleFontPx}px`) {
      problems.push(
        `${theme}: the conversation title renders at ${band.titleFontSize}, expected ` +
          `${REFERENCE_HEAD.titleFontPx}px (D24 — the reference's title is a size above ours)`,
      );
    }
    if (band.titleFontWeight !== `${REFERENCE_HEAD.titleFontWeight}`) {
      problems.push(
        `${theme}: the conversation title renders at weight ${band.titleFontWeight}, expected ` +
          `${REFERENCE_HEAD.titleFontWeight} (D24 — the reference's title is bold)`,
      );
    }
    if (band.iconSize === null) {
      problems.push(`${theme}: could not measure the action group's icon size (D24)`);
    } else if (Math.abs(band.iconSize - REFERENCE_HEAD.iconPx) > 1) {
      problems.push(
        `${theme}: the action icons are ${band.iconSize}px, expected ${REFERENCE_HEAD.iconPx}px ` +
          `(D24 — the reference's row sits a size above ours)`,
      );
    }
    // The band is a WINDOW-drag surface now that it is covered by real content — the owner can
    // still move the window by its top edge (the strip's own clusters are only there when the nav
    // is collapsed, and an expanded sidebar's row 1 is far to the left of the content column).
    if (!band.dragRegion) {
      problems.push(`${theme}: the conversation header is not a window-drag region (D24)`);
    }
  }

  // Every control in the head is nameable, and the one action it offers is honest about what it
  // does (it opens the existing cross-conversation search; this build has no in-conversation
  // message search, and the title says so instead of implying one).
  const search = page.locator(SESSION_HEAD.actionSearch).first();
  const aria = await search.getAttribute("aria-label").catch(() => null);
  const title = await search.getAttribute("title").catch(() => null);
  if (!aria) problems.push(`${theme}: the head's search button has no aria-label`);
  if (!title) problems.push(`${theme}: the head's search button has no title`);
  if (title && !/会话|conversation|chat/i.test(title)) {
    problems.push(`${theme}: the head's search button does not say what it searches (${title})`);
  }

  // D15: the top strip no longer carries a title, so it must not carry the old facts subtitle
  // either — that fact moved under the title (one fact, one place).
  const topbarText = ((await page.locator(".main-topbar").first().innerText().catch(() => "")) || "").trim();
  if (topbarText.includes("新任务") || /DeepSeek|Claude|GPT/i.test(topbarText)) {
    problems.push(`${theme}: the top strip still states the session title/model (D15): ${JSON.stringify(topbarText.slice(0, 60))}`);
  }

  // …and when it does exist, the declaration is a HOVER panel, never something that pushes the
  // transcript: its stylesheet rule has to take it out of the flow. (A panel that reflows the
  // column on hover is a layout bug that no screenshot of the resting page would catch.)
  const scopePosition = await page.evaluate(() => {
    for (const sheet of Array.from(document.styleSheets)) {
      let rules;
      try {
        rules = Array.from(sheet.cssRules || []);
      } catch {
        continue; // cross-origin sheet — not ours
      }
      for (const rule of rules) {
        if (rule.selectorText && /(^|,)\s*\.msg-scope\s*$/.test(rule.selectorText)) {
          return rule.style.position || "";
        }
      }
    }
    return null;
  });
  if (scopePosition !== "absolute") {
    problems.push(
      `${theme}: the declared-scope panel is not taken out of the flow (position=${JSON.stringify(scopePosition)})`,
    );
  }
}

async function checkRailTop(page, theme, problems) {
  const seen = async (sel) => page.locator(sel).first().isVisible().catch(() => false);
  const need = async (sel, label) => {
    if (!(await seen(sel))) problems.push(`${theme}: missing ${label} (${sel})`);
  };
  const textOf = async (sel) => (await page.locator(sel).first().innerText().catch(() => "")) || "";

  // 1. Owner 2026-09-24: the mode capsule owns identity; bell then phone are the top tools.
  if (await page.locator(RAIL.retiredBrand).count()) problems.push(`${theme}: the duplicate rail brand row returned`);
  await need(RAIL.tools, "global tools in the rail top");
  await need(RAIL.phone, "phone/channels in the rail top");
  await need(RAIL.notify, "notifications in the rail top");
  if (await page.locator(RAIL.retiredTopSearch).count()) problems.push(`${theme}: the retired rail-top search returned`);
  if (await page.locator(RAIL.retiredTasksRow).count()) problems.push(`${theme}: the retired desktop dispatch row returned`);
  if (await seen(RAIL.phone)) {
    const label = await page.locator(RAIL.phone).first().getAttribute("aria-label").catch(() => "");
    const title = await page.locator(RAIL.phone).first().getAttribute("title").catch(() => "");
    if (label !== RAIL.labelPhone || title !== RAIL.labelPhone) problems.push(`${theme}: the phone utility does not name its destination (label=${JSON.stringify(label)}, title=${JSON.stringify(title)})`);
    const hasIcon = await page.locator(RAIL.phone).first().evaluate(el => !!el.querySelector("svg")).catch(() => false);
    if (!hasIcon) problems.push(`${theme}: the phone utility has no icon`);
  }
  if (await seen(RAIL.phone) && await seen(RAIL.notify)) {
    const order = await page.evaluate(([bell, phone]) => document.querySelector(bell).getBoundingClientRect().x - document.querySelector(phone).getBoundingClientRect().x, [RAIL.notify, RAIL.phone]);
    if (order >= 0) problems.push(`${theme}: the top tools are not bell then phone`);
  }
  if (await seen(RAIL.notify)) {
    const label = await page.locator(RAIL.notify).first().getAttribute("aria-label").catch(() => "");
    if (!(label || "").includes("通知")) {
      problems.push(`${theme}: the notifications tool is labelled ${JSON.stringify(label)}`);
    }
  }

  // 2. Search remains a real journey through the account menu, with no signed-in fixture seed.
  const searchOrigin = await page.locator('[data-testid="app-root"]').evaluate(el => ({surface:el.getAttribute("data-surface"), session:el.getAttribute("data-session")}));
  if (await clickIfPresent(page, RAIL.accountRow) && await waitVisible(page, RAIL.accountMenu)) {
    const searchDoor = page.locator(RAIL.accountMenu).getByRole("button", { name: "搜索", exact: true });
    await searchDoor.click();
    const input = page.locator(RAIL.searchInput).first();
    if (!(await waitVisible(page, RAIL.searchInput))) {
      problems.push(`${theme}: the account-menu search did not open the search overlay`);
    } else {
      const focused = await input
        .evaluate((el) => el === document.activeElement)
        .catch(() => false);
      if (!focused) problems.push(`${theme}: the account-menu search opened without focusing the input`);
      await page.screenshot({ path: path.join(OUT, `${theme}-01f-rail-search.png`) });
      await page.keyboard.press("Escape");
      await page.waitForTimeout(300);
      if (await page.locator(RAIL.searchInput).count()) problems.push(`${theme}: Escape did not remove the search overlay`);
      const returned = await page.locator('[data-testid="app-root"]').evaluate(el => ({surface:el.getAttribute("data-surface"), session:el.getAttribute("data-session")}));
      if (JSON.stringify(returned) !== JSON.stringify(searchOrigin)) problems.push(`${theme}: closing search did not preserve the original surface and session`);
    }
  } else {
    problems.push(`${theme}: the account-menu search is not reachable`);
  }
  // …and it no longer hides as a tiny icon inside the 「最近」 header.
  if (await seen(RAIL.retiredHeaderSearch)) {
    problems.push(`${theme}: search is still buried in the conversation-group header`);
  }

  // 3. 新任务 is a NAV ROW — and specifically NOT the solid accent block it replaced.
  await need(RAIL.newTask, "new-task row");
  if (await seen(RAIL.newTask)) {
    const label = await textOf(RAIL.newTask);
    if (!label.includes(RAIL.labelNewTask)) {
      problems.push(`${theme}: the primary row reads ${JSON.stringify(label)}, expected ${RAIL.labelNewTask}`);
    }
    const style = await page
      .locator(RAIL.newTask)
      .first()
      .evaluate((el) => {
        const probe = document.createElement("div");
        probe.style.backgroundColor = "var(--accent)";
        probe.style.display = "none";
        document.body.appendChild(probe);
        const accent = getComputedStyle(probe).backgroundColor;
        const own = getComputedStyle(el).backgroundColor;
        probe.remove();
        return { accent, own };
      })
      .catch(() => null);
    if (style && style.accent === style.own) {
      problems.push(`${theme}: the new-task row is still a solid accent block (${style.own})`);
    }
  }
  if (await seen(RAIL.retiredAccentButton)) {
    problems.push(`${theme}: the retired solid accent button (.newsplit-primary) is still rendered`);
  }
  // The persona menu behind the row is unchanged (offered whenever there is more than one persona).
  if (!(await seen(RAIL.newTaskPersonas))) {
    problems.push(`${theme}: the new-task row lost its persona menu affordance`);
  }

  // 4. Step 10 (D20) retired the 「KDNA 资产」 row in favour of the mode switch. Both halves are
  //    asserted: the switch is here, the row is gone.
  await need(RAIL.modeSwitch, "rail mode switch");
  await need(RAIL.modeKdna, "KDNA segment");
  await need(RAIL.modeWork, "WORK segment");
  if (await seen(RAIL.modeKdna)) {
    const kdnaSeg = (await textOf(RAIL.modeKdna)).trim();
    const workSeg = (await textOf(RAIL.modeWork)).trim();
    if (kdnaSeg !== "KDNA") problems.push(`${theme}: the first mode segment reads ${JSON.stringify(kdnaSeg)}`);
    if (workSeg !== "WORK") problems.push(`${theme}: the second mode segment reads ${JSON.stringify(workSeg)}`);
    // Owner's order: KDNA left, WORK right.
    const x = await page.evaluate(
      ([a, b]) => {
        const l = document.querySelector(a)?.getBoundingClientRect().x ?? 0;
        const r = document.querySelector(b)?.getBoundingClientRect().x ?? 0;
        return Math.round(l - r);
      },
      [RAIL.modeKdna, RAIL.modeWork],
    );
    if (x >= 0) problems.push(`${theme}: KDNA is not the left-hand mode segment (Δx ${x})`);
  }
  if (await seen(RAIL.retiredKdnaRow)) {
    problems.push(`${theme}: the retired 「KDNA 资产」 nav row is still rendered (D12 rev)`);
  }
  await need(RAIL.connectorsRow, "connectors row");
  if (await seen(RAIL.connectorsRow)) {
    const connectors = await textOf(RAIL.connectorsRow);
    if (!connectors.includes(RAIL.labelConnectors)) {
      problems.push(`${theme}: the connectors row reads ${JSON.stringify(connectors)}`);
    }
  }

  // 5. The empty state is actionable: it names the row above and the composer on the right.
  await need(RAIL.emptyHint, "actionable empty state");
  if (await seen(RAIL.emptyHint)) {
    const hint = await textOf(RAIL.emptyHint);
    if (!hint.includes(RAIL.labelNewTask) || !hint.includes(RAIL.hintDescribe)) {
      problems.push(`${theme}: the empty state is not actionable: ${JSON.stringify(hint)}`);
    }
    await page.screenshot({ path: path.join(OUT, `${theme}-01a-rail-top.png`) });
  }
  if (await seen('[data-testid="recent-header"]')) {
    const header = await textOf('[data-testid="recent-header"]');
    if (!header.includes("会话") || header.includes("最近")) problems.push(`${theme}: the conversation-group title is stale (${JSON.stringify(header)})`);
  }
}

// D9: the product's default appearance. A start with no stored preference must paint DARK; the
// preference must stay EMPTY (dark is the default, not a value the app silently writes in).
async function checkDefaultTheme(browser) {
  const problems = [];
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();
  await page.addInitScript(() => {
    try {
      localStorage.clear();
      localStorage.setItem("openwork-language", "zh");
    } catch {}
  });
  await openPage(page, BASE, { label: "default theme (D9)" });
  problems.push(...(await targetProblems(page, "default theme")));
  const state = await page.evaluate(() => ({
    pref: localStorage.getItem("openwork-theme"),
    theme: document.documentElement.dataset.theme,
    bg: getComputedStyle(document.body).backgroundColor,
  }));
  if (state.pref !== null) problems.push(`default theme: a preference was written (${state.pref})`);
  if (state.theme !== "dark") problems.push(`default theme is ${state.theme}, expected dark (D9)`);
  await page.screenshot({ path: path.join(OUT, "default-theme.png") });
  await ctx.close();
  return { problems, state };
}

// ── 真机形态 (step 8 / D18–D19, 2026-09-17) ──────────────────────────────────────────────
// Why this section exists at all: every other assertion in this file runs in a BROWSER, where the
// app root never carries `tauri-overlay` — the class the desktop build adds so the UI can clear
// the floating macOS traffic lights. Seven green gates in a row therefore never saw the one
// layout the owner actually looks at: on the desktop the rail's identity row had to clear 84px of
// lights AND carry a pin + wordmark + two buttons, which is wider than the rail — so the last
// button was pushed past the divider and cut in half. The owner caught it in a live screenshot;
// this harness could not have. `?overlay=1` is the app's own preview of that mode (dev-only,
// never active in the shipped build), so this section drives the REAL overlay layout in both
// themes and asserts the numbers the owner's screenshot was about.
//
// The hero metric is deliberately not "looks centred": the hero group (title block → segment →
// chips → box → strip) has one measurable centre, the column has another, and the WorkBuddy
// reference puts the group a little ABOVE the exact centre (title ≈18% down the column, box
// bottom ≈60%). The bands below are the tolerance around those numbers.
const OVERLAY = {
  sidebar: ".sidebar",
  brand: ".sidebar .brand",
  toolsRow: ".brand-tools-row",
  identity: ".brand-identity",
  pin: ".nav-pin-btn",
  reveal: ".nav-reveal-btn",
  phone: '[data-testid="rail-top-phone"]',
  notify: '[data-testid="rail-top-notify"]',
  intro: '[data-testid="session-intro"]',
  titleBlock: ".intro-lead",
  // Step 10 (D20): no mode control on this screen any more — the rail owns it. The retired
  // selector is kept so the stop-list can assert it really is gone.
  retiredSegments: '[data-testid="first-screen-segments"]',
  chips: '[data-testid="intro-chips"]',
  card: ".composer",
  strip: '[data-testid="composer-strip"]',
  sessionHead: '[data-testid="session-head"]',
  emptyHint: '[data-testid="rail-empty-hint"]',
  SESSION: {
    session_id: "pinned-with-history",
    title: "整理培训筹备说明",
    workspace: "/tmp/kdna-ci-ws",
    agent: "cowork",
    model: "deepseek:deepseek-v4-flash",
    mode: "interactive",
    updated_at: "2026-09-17T00:00:00Z",
    messages: 2,
  },
};

// D21 (2026-09-17): the REAL window's traffic-light geometry, recorded from a live screenshot of
// the running app (14px buttons, 22px between centres, centre 21.5px below the window's top edge —
// see docs/checkpoints/general-agent-closure/evidence/UI_STEP11_20260917.md). The preview's fake
// lights (.sim-traffic-lights) are a RECORDING of this, deliberately not derived from the UI's own
// `--overlay-top-axis` token: that is what lets the check below catch the UI drifting away from the
// lights. A browser check can never re-derive these numbers — they come from the machine — so they
// are pinned here and must be re-measured (evidence updated in the same commit) before changing.
const TRAFFIC_LIGHT_RECORD = { size: 14, gap: 8, centreY: 21.5, tolerance: 1 };

// Step 15 (D27/D28, 2026-09-17). Two numbers, both taken from the Owner's own screenshots.
//
// D27 — the collapsed nav's corner. The Owner reported "当左侧栏点击折叠后，左上角红绿灯、对话标题、
// 按钮全部重叠了". Collapsing takes the content column to x=0, so `.session-head` (D24) landed on
// the traffic lights AND on the `.main-topbar` tool cluster that the collapsed build draws there.
// The clearance is arithmetic on the cluster, not a hand-tuned number:
//     cluster right edge = its left inset (20px browser / 84px overlay) + 98px + the 14px gutter
// `clusterSpan` is 3 × 30px buttons + 2 × 4px gaps; the two left insets live in styles.css as
// `--topbar-cluster-left` / `--overlay-traffic-clearance`. If any of the three changes without the
// others, this gate fails — which is the point: the failure mode was a number drifting alone.
const COLLAPSED_HEAD = {
  clusterSpan: 98,
  gutter: 14,
  // The lights' own right edge (recorded centres 25.5 / 47.5 / 69.5 + a 14px button) — the header
  // must clear this too, and in the overlay build the cluster already sits past it, so the cluster
  // is the binding constraint. Asserted separately anyway: "clear of the lights" is the promise.
  lightsRight: 76.5,
};

// D28 — the composer's body. Measured off the owner's WorkBuddy reference
// (`截屏2026-09-17 16.20.27.png`: window 1200×800 CSS px, sidebar hidden; the card's border box is
// x 211–1010, y 646–779). Its height/width = 134/800 = 0.1675 is the ratio the owner was reading
// as "窄而长"; our card is capped at 48rem, so parity is `0.1675 × cardWidth` (128.6px at 768px).
// `radius` and `placeholderInset` are the other two numbers the派单 asked to match.
const COMPOSER_BODY = {
  refWidth: 800,
  refHeight: 134,
  ratio: 134 / 800,
  // ±1px on the parity figure (rounding), +20px of headroom before "the box has run away".
  slackLow: 1,
  slackHigh: 20,
  minRadius: 17,
  maxRadius: 19,
  // The reference's placeholder ink starts 18.5px in from the card's left edge; scaled to our
  // 768px card that is 17.8px, so 17 is the floor and the assertion is ≥ rather than ==.
  minPlaceholderInset: 17,
  // The toolbar row must sit AT the bottom of the card. This one measures the ROW BOX against the
  // card's bottom, so what it really promises is "the row is padded to the card's edge rather than
  // floated above it": on both the old and the new frontend that gap is the card's own 1px border,
  // and 2px is the slack allowed for a border/rounding difference. (The reference's toolbar INK
  // ends 21px above its card's bottom; that is its 28px control box sitting inside this same
  // padding, not a number this assertion reads.)
  maxRowGap: 2,
};

// Step 13 (D24, 2026-09-17). The conversation header IS the top strip's band: its title line and
// its action group (搜索 / 历史 / 展开折叠) each have to centre on the SAME line the rail's row 1, the
// collapsed cluster and the real window's traffic lights sit on (D21). The owner's words were
// "标题和右上角的按钮目前太低了": the head used to ride the flow BELOW a 48px strip, i.e. ~61px under
// this line, because an empty strip was holding the space above it.
// The head is ONE line (the title), so its centre is the line's own centre. `deadBandTolerance` is
// what keeps the fix real rather than cosmetic — moving the head up while leaving the empty strip in
// place would move the title onto the line and STILL leave 48px of nothing above the conversation.
// `headerToFirstMax` is the owner's second reading of the same screenshot ("标题下方…留大空"): the
// title line ends and the conversation follows at paragraph rhythm, not after a dead band.
const BAND = { axisTolerance: 2, deadBandTolerance: 2, ratioTolerance: 0.01, headerToFirstMax: 48 };

// D24 (step 13, 2026-09-17): the header's two insets, as PROPORTIONS of the content column,
// measured off the owner's WorkBuddy reference screenshot. Extraction, so the numbers can be
// re-derived rather than taken on trust (the image is 940x805, sidebar collapsed):
//   window left edge x=2 (a 2px light border at x=0..1), right edge x=937 → column W = 935
//   session-name ink starts x=27 → left inset 25 → 25/935 = 0.0267
//   last icon's ink ends x=917  → right inset 20 → 20/935 = 0.0214
// Both are INK measurements, and the gate measures ink on our side too (the last action button's
// `svg`, not its 28px box) — so the two numbers are like for like.
const REFERENCE_HEAD = {
  titleInsetRatio: 0.0267,
  iconInsetRatio: 0.0214,
  // The owner's sizes for the matched header (step 13, last round). Justification, and the honest
  // caveat, are in styles.css next to `.session-title`: at NATIVE scale the reference's title ink
  // spans 16px in a 935px column, which is an 18px-equivalent at our 1111px column, so 20px is one
  // notch above parity — chosen because the reference's stems are visibly heavier than ours were.
  titleFontPx: 20,
  titleFontWeight: 700,
  // Reference icon ink measures 14x14px native; ours was a 15px box at the time of the owner's note,
  // and our glyphs occupy ~0.68 of their box (a 24x24 grid), so 18px — the TOP of the owner's
  // stated 17–18px — puts our ink at ~12.2px. That is still short of the reference's 14px; closing
  // it exactly would need a ~21px box, which is outside what the owner asked for, so it is recorded
  // as an open lever rather than taken. The 28px hit area never moved.
  iconPx: 18,
};

const HERO_METRIC = {
  // |hero group centre − column centre| ≤ 12% of the column height (the派单's own example).
  centreTolerance: 0.12,
  // WorkBuddy's frame, with room: the title block starts ≤30% down; the box bottom lands 48–74%.
  introTopMax: 0.3,
  boxBottom: [0.48, 0.74],
  // Rhythm in px, measured between real boxes (WorkBuddy ≈19 / ≈68 / ≈21 — but WorkBuddy spends
  // that middle band on a mascot illustration we do not have, so step 9 pulled 60px down to 32px).
  // Current welcome rhythm is heading -> complete input card -> task suggestions.
  // Preserve the existing adjacent-layer spacing bands.
  gapTitleToBox: [8, 40],
  gapBoxToChips: [8, 40],
};

// Step 9: the centred hero block was only ever measured at 1375×924 and 1440×900. A short window
// is where an over-eager bottom inset (`padding-bottom: clamp(24px, 18vh, 160px)`) would push the
// title off the top or the input box past the bottom edge, and a narrow window is where the hero
// could grow into the rail's dividier. These two sizes are the floor the desktop shell ships on.
const NARROW_VIEWPORTS = [
  { width: 1100, height: 700, label: "short window 1100×700" },
  { width: 1280, height: 800, label: "narrow window 1280×800" },
];

// Synthetic visual histories must use one transcript on BOTH transports. The real ready
// snapshot is authoritative over an earlier HTTP read (App's recovery contract); inventing
// only an HTTP history for a SID absent from the live backend measures the empty welcome page.
// This fixture speaks the existing ready protocol and never connects these SIDs to a provider.
async function pinOrderedSessionSnapshots(page, sessions, messages) {
  const byId = new Map(sessions.map((session) => [session.session_id, session]));
  const connected = new Set();
  await page.routeWebSocket((url) => {
    const match = url.pathname.match(/^\/ws\/session\/([^/]+)$/);
    return Boolean(match && byId.has(decodeURIComponent(match[1])));
  }, (socket) => {
    const sid = decodeURIComponent(new URL(socket.url()).pathname.split("/").pop());
    const session = byId.get(sid);
    connected.add(sid);
    socket.onMessage((raw) => {
      const message = JSON.parse(String(raw));
      throw new Error(`read-only pinned visual fixture received outbound ${message.type} for ${sid}`);
    });
    socket.send(JSON.stringify({ type: "ready", event_seq: 1, data: {
      session_id: sid, agent: session.agent, model: session.model,
      mode: session.mode, workspace: session.workspace,
      accepted_client_message_ids: [], snapshot: { messages, running: false },
    } }));
  });
  return connected;
}

async function waitForPinnedHistory(page, sessions, messages, connected, label) {
  const latest = [...sessions].sort((a, b) => Date.parse(b.updated_at || "") - Date.parse(a.updated_at || ""))[0];
  const fragments = messages.filter((message) => ["user", "assistant"].includes(message.role)
    && typeof message.content === "string").map((message) => message.content);
  await page.waitForFunction(({ sid, fragments }) => {
    const root = document.querySelector('[data-testid="app-root"]');
    const transcript = document.querySelector(".main-chat .main-scroll");
    return root?.getAttribute("data-session") === sid && Boolean(transcript)
      && fragments.every((text) => transcript.innerText.includes(text));
  }, { sid: latest.session_id, fragments }, { timeout: SURFACE_VISIBLE_MS });
  if (!connected.has(latest.session_id)) {
    throw new Error(`${label}: pinned history rendered without its ordered ready snapshot`);
  }
  console.log(`PINNED HISTORY ${label}: sid=${latest.session_id}; messages=${messages.length}; ordered_snapshot=true`);
}

// A fresh context with the conversation list pinned. `sessions: []` is the empty-install first
// screen; one record is a conversation with history. `overlay` adds the app's own `?overlay=1`
// preview (the tauri-overlay desktop layout).
async function pinnedContext(browser, theme, { sessions, overlay = false, viewport, messages, d28ModelReady }) {
  const ctx = await browser.newContext({ viewport: viewport || { width: 1375, height: 924 } });
  const page = await ctx.newPage();
  await page.addInitScript((t) => {
    try {
      localStorage.clear();
      localStorage.setItem("openwork-theme", t);
      localStorage.setItem("openwork-language", "zh");
    } catch {}
  }, theme);
  // D28 alone measures the configured-model input body. The owned keyless backend correctly
  // reports model_ready=false, which adds a separate, legitimate missing-model hint to the card.
  // Pin only read-only settings metadata for this named visual fixture; no key or model is used.
  let d28SettingsReads = 0;
  let d28SettingsFailed = false;
  let d28SettingsDone;
  const d28SettingsResponse = new Promise((resolve) => { d28SettingsDone = resolve; });
  const d28ModelLabel = "D28 已配置模型（合成夹具）";
  if (typeof d28ModelReady === "boolean") {
    await page.route("**/v1/settings", async (route) => {
      try {
        if (route.request().method() !== "GET") throw new Error("D28 settings write refused");
        const response = await route.fetch();
        if (response.status() !== 200) throw new Error("D28 settings read required");
        const settings = await response.json();
        await route.fulfill({ response, json: {
          ...settings,
          // These are synthetic UI prerequisites, never proof of a stored key or model use.
          provider: "deepseek",
          model: OVERLAY.SESSION.model,
          models: d28ModelReady ? [OVERLAY.SESSION.model] : [],
          model_labels: { ...settings.model_labels, [OVERLAY.SESSION.model]: d28ModelLabel },
          has_key: d28ModelReady,
          model_ready: d28ModelReady,
        } });
        d28SettingsReads++;
        d28SettingsDone();
      } catch {
        d28SettingsFailed = true;
        await route.abort("failed").catch(() => {});
        d28SettingsDone();
      }
    });
  }
  // Order matters: playwright resolves handlers last-registered-first, so the two specific stubs
  // below win over the `sessions*` catch-all that would otherwise answer them.
  await page.route("**/v1/sessions*", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ sessions }) }),
  );
  // The caller may pin a longer transcript for a real scroll/jump. Keep the same messages
  // in the HTTP response and the ordered WebSocket snapshot; neither is a second data source.
  const transcript = messages || [
    { role: "user", content: "把这三份材料整理成一份可继续编辑的培训筹备说明。" },
    { role: "assistant", content: "已经整理好了。" },
  ];
  let snapshotConnections;
  if (sessions && sessions.length) {
    await page.route("**/v1/sessions/*/messages", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ messages: transcript }) }),
    );
    snapshotConnections = await pinOrderedSessionSnapshots(page, sessions, transcript);
  }
  await page.route("**/v1/workspaces/recent", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: '{"workspaces":[]}' }),
  );
  await openPage(page, overlay ? `${BASE}/?overlay=1` : BASE, {
    label: `${theme} pinned context (${overlay ? "overlay" : "plain"})`,
  });
  if (snapshotConnections) {
    await waitForPinnedHistory(page, sessions, transcript, snapshotConnections, `${theme} ${overlay ? "overlay" : "plain"}`);
  }
  if (typeof d28ModelReady === "boolean") {
    // Share one 5s witness budget: the first fixture response must finish, then the actual
    // Composer must consume it. Initial modelReady=true is not a readiness witness.
    const d28WitnessDeadline = Date.now() + 5000;
    const d28Remaining = () => {
      const remaining = d28WitnessDeadline - Date.now();
      if (remaining <= 0) throw new Error("D28 settings consumption witness exceeded 5s");
      return remaining;
    };
    let responseTimer;
    try {
      await Promise.race([d28SettingsResponse, new Promise((_, reject) => {
        responseTimer = setTimeout(() => reject(new Error("D28 settings response did not finish")), d28Remaining());
      })]);
    } finally {
      clearTimeout(responseTimer);
    }
    if (d28SettingsFailed || !d28SettingsReads) throw new Error("D28 settings fixture did not finish successfully");
    await page.waitForFunction((ready) => {
      const hint = document.querySelector('[data-testid="composer-model-hint"]');
      const modelMenu = document.querySelector('.composer fieldset .dd > button[aria-haspopup="menu"]');
      const visible = (el) => !!el && el.getBoundingClientRect().height > 0 && getComputedStyle(el).visibility !== "hidden";
      return ready ? !hint && visible(modelMenu) : visible(hint);
    }, d28ModelReady, { timeout: d28Remaining() });
    if (d28ModelReady) {
      // The named option can only appear after models/model_labels from this GET are consumed.
      // Open and dismiss the real menu without selecting a model or sending a request to run it.
      await page.locator('.composer fieldset .dd > button[aria-haspopup="menu"]').click({ timeout: d28Remaining() });
      await page.waitForFunction((label) => {
        const matches = [...document.querySelectorAll('.composer fieldset .dd-menu [role="menuitem"]')].filter((item) => {
          const rendered = item.querySelector(".dd-label");
          if (!rendered) return false;
          const pureLabel = rendered.cloneNode(true);
          pureLabel.querySelectorAll(".chk").forEach((check) => check.remove());
          return pureLabel.textContent.trim() === label;
        });
        if (matches.length !== 1) return false;
        const item = matches[0], checks = item.querySelectorAll(".dd-label .chk");
        const selected = item.classList.contains("sel");
        return item.getBoundingClientRect().height > 0 && getComputedStyle(item).visibility !== "hidden" &&
          (selected ? checks.length === 1 && checks[0].textContent === "✓" : checks.length === 0);
      }, d28ModelLabel, { timeout: d28Remaining() });
      await page.keyboard.press("Escape");
      await page.locator('.composer fieldset .dd-menu').waitFor({ state: "hidden", timeout: d28Remaining() });
    }
    await settleWaits(page, [".composer", ".composer textarea", '[data-testid="composer-row"]']);
    diagNote(`${theme} D28 settings fixture`, { configured: d28ModelReady, reads: d28SettingsReads, response_completed: true, consumed_by_composer: true, synthetic_model_and_key_metadata: true, model_execution: "NOT_RUN" });
  }
  return { ctx, page };
}

const overlayContext = (browser, theme, opts) => pinnedContext(browser, theme, { ...opts, overlay: true });

// Step 10 (D20): the mode switch lives in the rail HEADER, so no amount of 「最近」 can push it
// away. That promise is only testable against a list long enough to make the scroll area scroll,
// which is what this fixture is for (30 rows in a 264px rail at 924px tall overflows by a lot).
const RAIL_LONG_LIST = Array.from({ length: 30 }, (_, i) => ({
  session_id: `pinned-${String(i + 1).padStart(2, "0")}`,
  title: `会话 ${i + 1}`,
  workspace: "/tmp/kdna-ci-ws",
  agent: "cowork",
  model: "deepseek:deepseek-v4-flash",
  mode: "interactive",
  updated_at: `2026-09-17T${String(i % 24).padStart(2, "0")}:00:00Z`,
  messages: 2,
}));

// Step 12 (D22): the 历史 popover promises a JUMP, and a jump can only be observed in a
// transcript that actually scrolls. Eight turns overflow the reading column at 1440×900 by a
// wide margin, so "the column moved" is a real measurement rather than a rounding artefact.
const LONG_TRANSCRIPT = Array.from({ length: 8 }, (_, i) => [
  { role: "user", content: `第 ${i + 1} 件事：把材料整理成一份可继续编辑的说明。` },
  { role: "assistant", content: `第 ${i + 1} 轮已经整理好了，要点如下：结构、证据、读者利益。` },
]).flat();

// Step 10 (D20), owner direction 2026-09-17: the 任务 | KDNA capsule left the first screen and
// became the rail's KDNA | WORK mode switch, sitting between the wordmark and the navigation rows.
// Four things are asserted here, and each one is a promise the owner stated:
//   · placement — under `✦ kdna work`, above 新任务, and immovable while 「最近」 scrolls;
//   · the default — a cold start is WORK (never KDNA), and the content column is the app;
//   · what each mode shows — KDNA is the EXISTING KdnaPanel, and KDNA mode drops the two WORK-only
//     rows while keeping the app-level ones;
//   · what WORK returns to — the same conversation (id, transcript and unsent draft), not a new
//     one. The draft half is the one a naive "swap the content column" implementation loses.
async function checkRailModeSwitch(browser, theme) {
  const problems = [];
  const push = (m) => problems.push(`${theme} [mode]: ${m}`);

  // ── ①② The default and the placement ────────────────────────────────────────────────
  const { ctx, page } = await overlayContext(browser, theme, { sessions: [] });
  try {
    const mounted = await page
      .waitForSelector(RAIL.modeSwitch, { state: "visible", timeout: 20000 })
      .then(() => true)
      .catch(() => false);
    // A MISSING control is a finding, not a crash: the harness has to be able to run this section
    // against a build that does not have the switch yet (that is what the red-on-old run is), and
    // "the harness threw" is a worse report than "the rail has no mode switch".
    if (!mounted) {
      push("the rail has no KDNA | WORK mode switch (D20) — the mode control is still on the first screen");
      return problems;
    }
    const base = await page.evaluate(
      ([sw, brand, row, kdna, work, root]) => {
        const box = (q) => {
          const el = document.querySelector(q);
          if (!el) return null;
          const r = el.getBoundingClientRect();
          return { x: Math.round(r.x), y: Math.round(r.y), bottom: Math.round(r.bottom), right: Math.round(r.right), h: Math.round(r.height) };
        };
        const side = document.querySelector(".sidebar");
        const rootEl = document.querySelector(root);
        return {
          sw: box(sw),
          brand: box(brand),
          row: box(row),
          railRight: side ? Math.round(side.getBoundingClientRect().right) : null,
          surface: rootEl ? rootEl.getAttribute("data-surface") : null,
          session: rootEl ? rootEl.getAttribute("data-session") : null,
          kdnaChecked: document.querySelector(kdna)?.getAttribute("aria-checked") ?? null,
          workChecked: document.querySelector(work)?.getAttribute("aria-checked") ?? null,
          kdnaTabIndex: document.querySelector(kdna)?.getAttribute("tabindex") ?? null,
        };
      },
      [RAIL.modeSwitch, RAIL.tools, RAIL.newTask, RAIL.modeKdna, RAIL.modeWork, '[data-testid="app-root"]'],
    );
    if (!base.sw || !base.brand || !base.row) {
      push("the rail mode switch is not measurable between the global tools and 新任务");
    } else {
      if (!(base.brand.y < base.sw.y)) push(`the switch is not BELOW the global tools (tools y=${base.brand.y}, switch y=${base.sw.y})`);
      if (!(base.sw.y < base.row.y)) push(`the switch is not ABOVE 新任务 (switch y=${base.sw.y}, row y=${base.row.y})`);
      if (base.railRight !== null && base.sw.right > base.railRight + 0.5) {
        push(`the switch runs past the rail's divider (right ${base.sw.right} > ${base.railRight})`);
      }
    }
    // Cold start is WORK. The rail switch and the content column have to agree, because they are
    // two views of one state.
    if (base.surface !== "session") push(`a cold start did not land on the app: data-surface=${base.surface}`);
    if (base.workChecked !== "true") push(`WORK is not the active mode on a cold start (aria-checked=${base.workChecked})`);
    if (base.kdnaChecked !== "false") push(`KDNA reports itself active on a cold start (aria-checked=${base.kdnaChecked})`);
    if (base.kdnaTabIndex !== "-1") push(`the inactive segment is in the tab order (tabindex=${base.kdnaTabIndex})`);
    // The first screen must not carry a second copy of the control.
    if (await page.locator(OVERLAY.retiredSegments).count()) {
      push("the first screen still renders its own mode capsule (D20)");
    }
    await page.screenshot({ path: path.join(OUT, `${theme}-10a-mode-work.png`) });

    // ── ④ The draft survives the round trip ──────────────────────────────────────────────
    const DRAFT = "这段草稿必须在切回 WORK 之后原样还在。";
    await page.locator("textarea").first().fill(DRAFT);
    const readSwitch = ([kdna, work, root]) => ({
      session: document.querySelector(root)?.getAttribute("data-session") ?? null,
      messages: document.querySelectorAll(".transcript .msg, .transcript [data-role]").length,
      a: document.querySelector(kdna)?.getAttribute("aria-checked"),
      b: document.querySelector(work)?.getAttribute("aria-checked"),
    });
    const before = await page.evaluate(readSwitch, [RAIL.modeKdna, RAIL.modeWork, '[data-testid="app-root"]']);

    // ── ③ KDNA mode ──────────────────────────────────────────────────────────────────────
    await page.locator(RAIL.modeKdna).click();
    await page.waitForTimeout(1200);
    const kdna = await page.evaluate(
      ([kdnaSel, workSel, panel, root]) => {
        const main = document.querySelector(".main");
        return {
          surface: document.querySelector(root)?.getAttribute("data-surface") ?? null,
          kdnaChecked: document.querySelector(kdnaSel)?.getAttribute("aria-checked") ?? null,
          workChecked: document.querySelector(workSel)?.getAttribute("aria-checked") ?? null,
          panel: !!document.querySelector(panel) && document.querySelector(panel).getBoundingClientRect().width > 0,
          newTask: !!document.querySelector('[data-testid="rail-new-task"]'),
          recent: !!document.querySelector('[data-testid="recent-header"]'),
          connectors: !!document.querySelector('[data-testid="nav-connectors"]'),
          goals: !!document.querySelector('[data-testid="nav-goals"]'),
          moreTools: !!document.querySelector('[data-testid="nav-more-tools"]'),
          automations: !!document.querySelector('[data-testid="nav-automations"]'),
          phone: !!document.querySelector('[data-testid="rail-top-phone"]')?.getBoundingClientRect().width,
          notify: !!document.querySelector('[data-testid="rail-top-notify"]')?.getBoundingClientRect().width,
          account: !!document.querySelector('[data-testid="account-row"]')?.getBoundingClientRect().width,
          create: !!document.querySelector('[data-testid="nav-kdna-create"]')?.getBoundingClientRect().width,
          assistant: !!document.querySelector('[data-testid="nav-super-assistant"]')?.getBoundingClientRect().width,
          switchStillThere: !!document.querySelector('[data-testid="rail-mode-switch"]'),
          conversationHidden: !main || getComputedStyle(main).display === "none",
        };
      },
      [RAIL.modeKdna, RAIL.modeWork, RAIL.kdnaPanel, '[data-testid="app-root"]'],
    );
    if (kdna.surface !== "kdna") push(`clicking KDNA did not switch the content column (data-surface=${kdna.surface})`);
    if (kdna.kdnaChecked !== "true") push(`the KDNA segment is not marked active in KDNA mode (aria-checked=${kdna.kdnaChecked})`);
    if (kdna.workChecked !== "false") push(`the WORK segment still reports active in KDNA mode (aria-checked=${kdna.workChecked})`);
    if (!kdna.panel) push(`KDNA mode does not show the existing KdnaPanel (${RAIL.kdnaPanel} missing)`);
    if (!kdna.conversationHidden) push("the conversation column is still painted behind the KDNA panel");
    // Owner 2026-09-24: KDNA owns asset navigation; Work rows hide, global utilities stay.
    if (kdna.newTask) push("KDNA mode still offers 新任务 (a WORK-only row)");
    if (kdna.recent) push("KDNA mode still renders 「最近」 (a WORK-only row)");
    if (kdna.goals) push("KDNA mode still renders the WORK-only 目标 row");
    if (kdna.moreTools) push("KDNA mode still renders the WORK-only 更多工具 disclosure");
    if (kdna.automations) push("KDNA mode still renders the WORK-only 自动化 row");
    if (kdna.connectors) push("KDNA mode still renders the WORK-only 连接器 row");
    for (const key of ["phone", "notify", "account", "create", "assistant"]) if (!kdna[key]) push(`KDNA mode lost its ${key} doorway`);
    if (!kdna.switchStillThere) push("KDNA mode removed the switch — the mode would be inescapable");
    await page.screenshot({ path: path.join(OUT, `${theme}-10b-mode-kdna.png`) });

    // ── ④ WORK returns to the SAME conversation ─────────────────────────────────────────
    await page.locator(RAIL.modeWork).click();
    await page.waitForTimeout(1200);
    const after = await page.evaluate(
      ([kdnaSel, workSel, root]) => ({
        session: document.querySelector(root)?.getAttribute("data-session") ?? null,
        surface: document.querySelector(root)?.getAttribute("data-surface") ?? null,
        messages: document.querySelectorAll(".transcript .msg, .transcript [data-role]").length,
        a: document.querySelector(kdnaSel)?.getAttribute("aria-checked"),
        b: document.querySelector(workSel)?.getAttribute("aria-checked"),
      }),
      [RAIL.modeKdna, RAIL.modeWork, '[data-testid="app-root"]'],
    );
    if (after.surface !== "session") push(`WORK did not return to the app (data-surface=${after.surface})`);
    if (before.session !== after.session) push(`the session id changed across the mode round trip (${before.session} → ${after.session})`);
    if (before.messages !== after.messages) push(`the transcript changed across the mode round trip (${before.messages} → ${after.messages})`);
    if (after.b !== "true" || after.a !== "false") push(`the switch did not come back to WORK (kdna=${after.a}, work=${after.b})`);
    const draftNow = await page.locator("textarea").first().inputValue().catch(() => null);
    if (draftNow !== DRAFT) push(`the unsent draft was lost across the mode round trip (${JSON.stringify(draftNow)})`);
    await page.screenshot({ path: path.join(OUT, `${theme}-10c-mode-back.png`) });
  } finally {
    await ctx.close();
  }

  // ── ① A long 「最近」 list must not move the switch ────────────────────────────────────
  const long = await overlayContext(browser, theme, { sessions: RAIL_LONG_LIST });
  try {
    const mounted = await long.page
      .waitForSelector(RAIL.modeSwitch, { state: "visible", timeout: 20000 })
      .then(() => true)
      .catch(() => false);
    if (!mounted) return problems;
    await long.page.waitForTimeout(800);
    // The flat 最近 list shows RECENT_PEEK (4) rows and offers "显示 N 条更多"; the scroll area
    // only overflows once that is expanded, so the immovability claim is measured against the
    // FULL list, not against a capped one that happens to fit.
    const more = long.page.locator('.sidebar button:has-text("条更多")').first();
    if (await more.isVisible().catch(() => false)) {
      await more.click().catch(() => {});
      await long.page.waitForTimeout(500);
    }
    const yOf = () =>
      long.page.evaluate(
        ([sw, brand, recent]) => {
          const y = (q) => {
            const el = document.querySelector(q);
            return el ? Math.round(el.getBoundingClientRect().y) : null;
          };
          return { sw: y(sw), brand: y(brand), recent: y(recent) };
        },
        [RAIL.modeSwitch, RAIL.tools, '[data-testid="recent-header"]'],
      );
    const before = await yOf();
    if (before.recent === null) {
      push("the long-list fixture did not render a 最近 header, so the scroll test proves nothing");
    } else {
      // Scroll the rail's own scroll area to the bottom — the region 「最近」 lives in.
      await long.page.evaluate(() => {
        const side = document.querySelector(".sidebar");
        const scroller = side && side.querySelector(".overflow-y-auto");
        if (scroller) scroller.scrollTop = scroller.scrollHeight;
      });
      await long.page.waitForTimeout(500);
      const after = await yOf();
      if (before.sw !== after.sw) push(`scrolling 「最近」 moved the mode switch (y ${before.sw} → ${after.sw})`);
      if (before.brand !== after.brand) push(`scrolling conversations moved the global tools (y ${before.brand} → ${after.brand})`);
      if (after.recent === null || after.recent >= before.recent) {
        push(`the 「最近」 list did not actually scroll, so the immovability claim is unproven (recent y ${before.recent} → ${after.recent})`);
      }
      // …and it is still whole: not clipped by the rail, not pushed off the top.
      const whole = await long.page.evaluate(
        (sw) => {
          const el = document.querySelector(sw);
          if (!el) return null;
          const r = el.getBoundingClientRect();
          const track = el.querySelector(".rail-mode-track") || el;
          const tr = track.getBoundingClientRect();
          return { y: Math.round(r.y), bottom: Math.round(r.bottom), trackW: Math.round(tr.width), trackRight: Math.round(tr.right), vh: window.innerHeight };
        },
        RAIL.modeSwitch,
      );
      if (!whole) push("the mode switch disappeared after scrolling");
      else {
        if (whole.y < 0 || whole.bottom > whole.vh) push(`the mode switch scrolled out of view (${whole.y}–${whole.bottom} of ${whole.vh})`);
        if (whole.trackW < 120) push(`the mode switch collapsed to ${whole.trackW}px after scrolling`);
      }
      await long.page.screenshot({ path: path.join(OUT, `${theme}-10d-mode-long-list.png`) });
    }
  } finally {
    await long.ctx.close();
  }

  return problems;
}

// 阶段 1 ②: the employee roster (GUI read surface). The contract is "read the two endpoints and
// invent nothing", so this section pins three states against pinned fixtures (zh, like every
// section here):
//   (a) a two-employee roster — the WORK-only rail row, the row's name/role/PINNED model, the
//       shared LiveDot + AttnBadge, and a detail whose routine failure, pending item and declared
//       channel all come from the payload. No write-looking control may exist on the surface.
//   (b) an EMPTY roster — its introduction leads to an explicit create form with CLI help;
//       it must not fabricate employees, report an endpoint error or create one on navigation.
//   (c) an UNREACHABLE roster endpoint — it must say so, never render as an empty roster.
// The fixtures are shipped HERE rather than read from the machine: the section grades the
// rendering, not whether this checkout happens to have an employees.json.
const ROSTER_ROW_PINNED = {
  id: "ops-desk",
  name: "运维台",
  persona: "ops",
  role: "运维与排查",
  role_title: "运维与排查",
  icon: "wrench",
  source: "explicit",
  enabled: true,
  archived: false,
  workspace: "/tmp/kdna-ci-roster/ops",
  extra_roots: [],
  model: {
    model: "anthropic:claude-opus-4-8",
    source: "pinned",
    ok: true,
    pinned: "anthropic:claude-opus-4-8",
    fallback_policy: "strict",
    problems: [],
    warnings: [],
  },
  recommended_models: ["openai:gpt-5.5"],
  mode: { value: "plan", source: "employee" },
  tools: { value: ["files", "shell"], source: "persona" },
  channels: [{ channel: "slack", target: "C0EXAMPLE", inbox: "default" }],
  memory_namespace: "employee:ops-desk",
  skills: { value: [], source: "none" },
  routines: ["task-1"],
  work_hours: { enabled: false, timezone: "local", paused: false, windows: [] },
  budget: { max_tokens: null, max_calls: null, window: "day", on_exceed: "warn" },
  owner: "ling",
  problems: [],
  attention: 1,
  liveness: "working",
  sessions: 1,
};
const ROSTER_ROW_UNPINNED = {
  ...ROSTER_ROW_PINNED,
  id: "cowork-desk",
  name: "协作台",
  persona: "cowork",
  role: "产出交付物",
  role_title: "产出交付物",
  icon: "cowork",
  model: {
    model: "anthropic:claude-opus-4-8",
    source: "global_default",
    ok: true,
    pinned: "",
    fallback_policy: "strict",
    problems: [],
    warnings: [],
  },
  channels: [],
  memory_namespace: "employee:cowork-desk",
  routines: [],
  attention: 0,
  liveness: "idle",
  sessions: 0,
};
const ROSTER_FIXTURE = [ROSTER_ROW_PINNED, ROSTER_ROW_UNPINNED];
const ROSTER_ROUTINE = {
  id: "task-1",
  title: "每日 AI 简报",
  employee: "ops-desk",
  agent: "ops",
  enabled: true,
  schedule: "每天 17:40",
  schedule_kind: "cron",
  triggers: ["schedule"],
  next_run_iso: "2026-09-19 17:40:00 CST",
  last_run_iso: "2026-09-18 17:40:00 CST",
  last_status: "error",
  run_count: 4,
  state: "failing",
  consecutive_failures: 2,
  last_failure_kind: "auth",
  last_failure_label: "Authentication failed",
  last_failure_advice: "Reconnect the provider",
  last_failure: {
    run_id: "r-fail",
    status: "error",
    trigger: "schedule",
    started: "2026-09-18 17:40:00 CST",
    error: "401 unauthorized",
    failure_kind: "auth",
    failure_label: "Authentication failed",
    failure_advice: "Reconnect the provider",
    delivered_to: [],
    undelivered: [],
  },
  last_success: null,
  newest_run: {
    run_id: "r-fail",
    status: "error",
    trigger: "schedule",
    started: "2026-09-18 17:40:00 CST",
    error: "401 unauthorized",
    failure_kind: "auth",
    failure_label: "Authentication failed",
    failure_advice: "Reconnect the provider",
    delivered_to: [],
    undelivered: [],
  },
  awaiting_confirmation: false,
  degraded_reason: "",
  delivery_inbox: "default",
  notify_target: "slack:C0EXAMPLE",
};
const ROSTER_DETAIL_FIXTURE = {
  ok: true,
  readonly: true,
  employee: ROSTER_ROW_PINNED,
  routines: [ROSTER_ROUTINE],
  attention_items: [
    {
      id: "inb-approval-1",
      kind: "approval",
      title: "批准：运行 send_message",
      state: "pending",
      inbox: "default",
      visibility: "inbox",
      created_at: "2026-09-18T01:00:00Z",
      session_id: "roster-session",
      session_title: "运维会话",
    },
  ],
};

async function checkEmployeeRoster(browser, theme) {
  const problems = [];
  const push = (m) => problems.push(`${theme} [roster]: ${m}`);
  // A LATER route wins (playwright resolves last-registered-first), so each context installs the
  // roster state it needs AFTER `overlayContext` has stubbed the session list.
  // `**/v1/employees**` (not `…employees*`): the glob's `*` does not cross `/`, so the first
  // version silently missed `/v1/employees/<id>` and the detail request fell through to the real
  // backend — which answered "not found" and made this section report a defect that was the
  // harness's own.
  const installRoster = (page, listBody) =>
    page.route("**/v1/employees**", (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (request.method() !== "GET") {
        push(`reading an employee roster attempted ${request.method()} ${path}`);
        return route.abort();
      }
      const payload =
        listBody !== undefined
          ? listBody
          : /\/v1\/employees\/[^/]+$/.test(path)
            ? ROSTER_DETAIL_FIXTURE
            : { ok: true, readonly: true, count: ROSTER_FIXTURE.length, employees: ROSTER_FIXTURE };
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(payload),
      });
    });

  // ── (a) a real roster ────────────────────────────────────────────────────────────────
  const { ctx, page } = await overlayContext(browser, theme, { sessions: [] });
  try {
    await installRoster(page);
    await reopen(page, { label: `${theme} employee roster (a) real roster` });

    const row = page.locator(RAIL.employeesRow).first();
    if (!(await waitVisible(page, RAIL.employeesRow))) {
      push("the rail has no 员工 row");
    } else {
      const label = (await row.innerText().catch(() => "")).trim();
      if (!label.includes(RAIL.labelEmployees)) {
        push(`the rail's employee row reads ${JSON.stringify(label)}, expected ${RAIL.labelEmployees}`);
      }
      // WORK-only door: KDNA mode hides it with 新任务/最近, and WORK brings it back.
      await page.locator('[data-testid="rail-mode-kdna"]').first().click().catch(() => {});
      await page.waitForTimeout(400);
      if (await page.locator(RAIL.employeesRow).count()) {
        push("the 员工 row is still in the rail in KDNA mode (it is a WORK row)");
      }
      if (await page.locator('[data-testid="nav-connectors"]').count()) {
        push("KDNA mode still renders the WORK-only connectors row");
      }
      for (const sel of [RAIL.phone, RAIL.notify, RAIL.accountRow]) if (!(await page.locator(sel).first().isVisible().catch(() => false))) push(`KDNA mode lost the global utility ${sel}`);
      await page.locator('[data-testid="rail-mode-work"]').first().click().catch(() => {});
      await page.waitForTimeout(400);
      await page.locator(RAIL.employeesRow).first().click();
    }

    const surface = page.locator('[data-testid="employee-roster"]').first();
    if (!(await waitVisible(page, '[data-testid="employee-roster"]'))) {
      push("clicking 员工 did not open the roster surface");
    } else {
      const ops = page.locator('[data-testid="employee-row-ops-desk"]').first();
      if (!(await waitVisible(page, '[data-testid="employee-row-ops-desk"]'))) {
        console.log(
          `  · ${theme} [roster] the surface's own state while the ops-desk row was missing: ` +
            await surfaceState(page, [
              "employee-roster-list",
              "employee-roster-empty",
              "employee-roster-error",
            ]),
        );
        push("the roster has no ops-desk row");
      } else {
        const rowText = (await ops.innerText().catch(() => "")) || "";
        for (const [need, what] of [
          [ROSTER_ROW_PINNED.name, "its name"],
          [ROSTER_ROW_PINNED.role_title, "its authoritative role title"],
          [ROSTER_ROW_PINNED.model.pinned, "its pinned model"],
        ]) {
          if (!rowText.includes(need)) push(`the ops-desk row is missing ${what} (${need})`);
        }
        if (!rowText.includes("钉住")) {
          push("the row does not say 钉住 — a generic model line would hide the pin");
        }
        if (!(await page.locator('[data-testid="employee-row-ops-desk"] .animate-pulse').count())) {
          push("the working employee has no liveness dot (the rail's own LiveDot)");
        }
        if (!(await page.locator('[data-testid="employee-row-ops-desk"] span[title*="待处理"]').count())) {
          push("the employee's pending item produced no attention badge (the rail's own AttnBadge)");
        }
        const unpinnedText =
          (await page.locator('[data-testid="employee-row-cowork-desk"]').first().innerText().catch(() => "")) || "";
        if (unpinnedText.includes("钉住")) push("an unpinned employee is drawn as pinned");
        if (!unpinnedText.includes("跟随默认")) push("an unpinned employee does not say it follows the default");

        await ops.click();
        const opened = await page
          .locator('[data-testid="employee-detail"]')
          .first()
          .waitFor({ state: "visible", timeout: 6000 })
          .then(() => true)
          .catch(() => false);
        if (!opened) {
          push("the row did not open its detail panel");
        } else {
          const detailText = (await page.locator('[data-testid="employee-detail"]').first().innerText().catch(() => "")) || "";
          if (!detailText.includes(ROSTER_ROUTINE.title)) push("the detail does not list the employee's routine");
          const failureText =
            (await page.locator('[data-testid="employee-routine-failure-task-1"]').first().innerText().catch(() => "")) || "";
          if (!failureText.includes("Authentication failed")) {
            push(`the routine's newest failure is not shown from the run row (${JSON.stringify(failureText.slice(0, 60))})`);
          }
          if (!(await page.locator('[data-testid="employee-attention-inb-approval-1"]').first().isVisible().catch(() => false))) {
            push("the pending decision is not listed (the roster must link to it, not hide it)");
          }
          const channelText =
            (await page.locator('[data-testid="employee-channel-0"]').first().innerText().catch(() => "")) || "";
          if (!channelText.includes("slack:C0EXAMPLE")) push("the declared channel is not shown");
          // No half-built write face: the roster is read-only (creating one is the CLI's job).
          for (const word of ["新建", "编辑", "保存", "删除", "归档"]) {
            if (await surface.locator(`button:has-text("${word}")`).count()) {
              push(`the roster offers a write-looking control (${word})`);
            }
          }
        }
        await page.screenshot({ path: path.join(OUT, `${theme}-10e-employee-roster.png`) });
      }
    }
  } finally {
    await ctx.close();
  }

  // ── (b) an empty roster ──────────────────────────────────────────────────────────────
  const empty = await overlayContext(browser, theme, { sessions: [] });
  try {
    await installRoster(empty.page, { ok: true, readonly: true, count: 0, employees: [] });
    await reopen(empty.page, { label: `${theme} employee roster (b) empty roster` });
    // A build without the row (the red-on-old run) must report that, not crash the section: the
    // empty-state claim is only checkable once the surface is reachable.
    if (!(await empty.page.locator(RAIL.employeesRow).count())) {
      push("an empty roster is not reachable — the rail has no 员工 row");
    } else {
      await empty.page.locator(RAIL.employeesRow).first().click();
      const emptyBox = empty.page.locator('[data-testid="employee-roster-empty"]');
      const introSelector = '[data-testid="work-home-intro-employees"]';
      const intro = empty.page.locator(introSelector);
      const createSelector = '[data-testid="employee-create-open"]';
      const create = empty.page.locator(createSelector);
      if (!(await waitVisible(empty.page, introSelector)) || await emptyBox.count() !== 1) {
        console.log(
          `  · ${theme} [roster] the surface's own state while the empty introduction was missing: ` +
            await surfaceState(empty.page, [
              "employee-roster-list",
              "employee-roster-empty",
              "employee-roster-error",
            ]),
        );
        push("an empty roster does not render its honest introduction and empty state");
      } else {
        // The accepted empty introduction precedes an explicit Add employee action. The empty
        // state marker wraps a hidden form, so its zero-height box is not the welcome surface.
        const heading = intro.getByRole("heading", { level: 2, name: "让专业员工各司其职，持续推进工作", exact: true });
        if (await heading.count() !== 1 || !(await heading.isVisible())) push("the empty roster introduction lost its exact employee heading");
        const description = (await intro.locator(".kdna-page-intro-description").innerText().catch(() => "")).trim();
        if (description !== "为不同职责配置员工，在这里查看工作进展、日常安排和需要你处理的事项。") push(`the empty roster introduction reads ${JSON.stringify(description)}`);
        if (await empty.page.locator('[data-testid="employee-roster-list"]').count()) push("an empty roster still renders a list");
        if (await empty.page.locator('[data-testid="employee-roster-error"]').count()) push("an empty roster also renders an endpoint error");
        const form = empty.page.locator('[data-testid="employee-create"]');
        if (await form.count() !== 1) push("the empty roster does not retain exactly one inline create form");
        else if (await form.isVisible() || await form.getAttribute("hidden") === null) push("the empty roster opened its create form without the explicit action");
        await empty.page.screenshot({ path: path.join(OUT, `${theme}-10f-employee-roster-introduction-successor.png`) });
        if (await create.count() !== 1 || !(await create.isVisible()) || (await create.innerText()).trim() !== "添加员工") {
          push("the empty roster has no unique visible Add employee action");
        } else {
          await create.scrollIntoViewIfNeeded();
          const hit = await hitsItself(empty.page, createSelector);
          if (!hit.ok) push(`the empty roster Add employee action is not clickable (elementFromPoint → ${hit.why})`);
          await create.click();
          if (!(await waitVisible(empty.page, '[data-testid="employee-create"]')) || await form.count() !== 1) {
            push("the explicit empty-roster action did not reveal exactly one inline create form");
          } else {
            for (const [id, name] of [["employee-create-name", "员工姓名"], ["employee-create-persona", "专业方向"], ["employee-create-submit", "新建员工"]]) {
              const control = form.locator(`[data-testid="${id}"]`);
              if (await control.count() !== 1 || !(await control.isVisible())) push(`the empty roster create form is missing ${id}`);
              else {
                const label = id === "employee-create-submit" ? (await control.innerText()).trim() : await control.getAttribute("aria-label");
                if (label !== name) push(`the empty roster ${id} is not named ${JSON.stringify(name)}`);
              }
            }
            if (!(await form.locator('[data-testid="employee-create-submit"]').isDisabled().catch(() => false))) push("the empty-name create form is not disabled");
            const setup = emptyBox.locator("details > summary").first();
            if (!(await setup.isVisible().catch(() => false))) push("the empty roster has no setup disclosure");
            else {
              await setup.scrollIntoViewIfNeeded();
              const hit = await hitsItself(empty.page, '[data-testid="employee-create"] details > summary');
              if (!hit.ok) push(`the empty roster setup disclosure is not clickable (elementFromPoint → ${hit.why})`);
              await setup.click();
            }
            const text = (await emptyBox.innerText().catch(() => "")) || "";
            if (!text.includes("python -m coworker.employees create")) push("the empty roster does not name the CLI command that creates one");
            if (text.includes("界面这一版只读")) push("the empty roster still claims creation is unavailable in the GUI");
            await empty.page.screenshot({ path: path.join(OUT, `${theme}-10f-employee-roster-empty.png`) });
          }
        }
      }
    }
  } finally {
    await empty.ctx.close();
  }

  // ── (c) the endpoint is unreachable ──────────────────────────────────────────────────
  const broken = await overlayContext(browser, theme, { sessions: [] });
  try {
    await broken.page.route("**/v1/employees**", (route) =>
      route.fulfill({ status: 500, contentType: "application/json", body: '{"ok":false,"error":"boom"}' }),
    );
    await reopen(broken.page, { label: `${theme} employee roster (c) unreachable endpoint` });
    if (!(await broken.page.locator(RAIL.employeesRow).count())) {
      push("the unreachable-endpoint state is not reachable — the rail has no 员工 row");
    } else {
      await broken.page.locator(RAIL.employeesRow).first().click();
      const err = broken.page.locator('[data-testid="employee-roster-error"]').first();
      if (!(await waitVisible(broken.page, '[data-testid="employee-roster-error"]'))) {
        console.log(
          `  · ${theme} [roster] the surface's own state while the error state was missing: ` +
            await surfaceState(broken.page, [
              "employee-roster-list",
              "employee-roster-empty",
              "employee-roster-error",
            ]),
        );
        push("an unreachable roster endpoint does not report an error");
      }
      if (await broken.page.locator('[data-testid="employee-roster-empty"]').count()) {
        push("an unreachable roster endpoint is rendered as an empty roster");
      }
    }
  } finally {
    await broken.ctx.close();
  }

  return problems;
}

// 阶段 10 (D36): 派活 — the desktop's surface for the tasks a phone dispatched. The contract is
// "read /v1/tasks and say what it says, then offer the three things a person needs with one":
//   (a) a list with 来源 / 时间 / 状态 on every row, and a phone's task naming its device;
//   (b) the two ending actions present on a LIVE task and absent on a finished one;
//   (c) the compose box with the protocol's own one-sentence ceiling (120), so "one sentence" is
//       a shape the desktop shares with the phone rather than a habit;
//   (d) an UNREACHABLE endpoint reading as an error, never as "nothing dispatched".
// Everything is pinned through a route stub, so the section never depends on what this machine
// happens to have dispatched — and it never touches the owner's real task list.
const TASKS_FIXTURE = [
  {
    task_id: "t0123456789ab",
    item_id: "task:t0123456789ab",
    session_id: "__task__t0123456789ab",
    text: "把今天的待办整理成三条",
    state: "running",
    source: "mobile",
    source_label: "单位里的手机",
    device_id: "dev-phone-1",
    device_name: "单位里的手机",
    created_at: "2026-09-19T06:00:00+00:00",
    started_at: "2026-09-19T06:00:01+00:00",
    finished_at: "",
    result: "",
    error: "",
    failure_kind: "",
    attempts: 1,
    handled_by: "",
    handled_at: "",
    answered_by: "",
    answered_via: "",
    session_workspace: "/w",
    session_agent: "cowork",
  },
  {
    task_id: "tfeedface0001",
    item_id: "task:tfeedface0001",
    session_id: "__task__tfeedface0001",
    text: "把周报的骨架列出来",
    state: "taken_over",
    source: "mobile",
    source_label: "单位里的手机",
    device_id: "dev-phone-1",
    device_name: "单位里的手机",
    created_at: "2026-09-19T05:00:00+00:00",
    started_at: "2026-09-19T05:00:01+00:00",
    finished_at: "2026-09-19T05:00:20+00:00",
    result: "",
    error: "",
    failure_kind: "",
    attempts: 1,
    handled_by: "desktop",
    handled_at: "2026-09-19T05:00:20+00:00",
    answered_by: "",
    answered_via: "",
    session_workspace: "/w",
    session_agent: "cowork",
  },
];

async function checkDispatchedTasks(browser, theme) {
  const problems = [];
  const push = (m) => problems.push(`${theme} [tasks]: ${m}`);
  // A LATER route wins (playwright resolves last-registered-first), so the task state the section
  // needs is installed AFTER `overlayContext` has stubbed the session list.
  const installTasks = (page, body) =>
    page.route("**/v1/tasks**", (route) =>
      route.fulfill({
        status: body === "error" ? 500 : 200,
        contentType: "application/json",
        body: JSON.stringify(
          body === "error"
            ? { ok: false, error: "boom" }
            : body === "empty"
              ? { ok: true, tasks: [], counts: {}, pending: [], running: [] }
              : {
                  ok: true,
                  tasks: TASKS_FIXTURE,
                  counts: { running: 1, taken_over: 1 },
                  pending: ["t0123456789ab"],
                  running: ["t0123456789ab"],
                },
        ),
      }),
    );

  // ── (a) a real list, with the source / time / state and the two actions ──────────────
  const { ctx, page } = await overlayContext(browser, theme, { sessions: [] });
  try {
    await installTasks(page);
    await reopen(page, { label: `${theme} dispatched tasks (a) real list` });

    const row = page.locator(RAIL.phone).first();
    if (!(await row.isVisible().catch(() => false))) {
      push("the rail has no 手机与渠道 utility");
    } else {
      for (const attr of ["aria-label", "title"]) {
        const label = await row.getAttribute(attr);
        if (label !== RAIL.labelPhone) {
          push(`the rail's phone ${attr} reads ${JSON.stringify(label)}, expected ${RAIL.labelPhone}`);
        }
      }
      if (await page.locator(RAIL.retiredTasksRow).count()) push("the retired desktop dispatch row is still rendered");
      // Owner 2026-09-24: the phone utility is global, including while KDNA is selected.
      await page.locator('[data-testid="rail-mode-kdna"]').first().click().catch(() => {});
      await page.waitForTimeout(400);
      if (!(await row.isVisible().catch(() => false))) {
        push("the phone utility disappeared in KDNA mode");
      } else {
        await row.click();
        if (!(await waitVisible(page, '[data-testid="tasks-surface"]')) ||
            (await page.locator('[data-testid="app-root"]').getAttribute("data-surface")) !== "tasks") {
          push("the phone utility in KDNA mode did not select the tasks surface");
        }
      }
      await page.locator('[data-testid="rail-mode-work"]').first().click().catch(() => {});
      await page.waitForTimeout(400);
      await row.click();
    }

    const surface = page.locator('[data-testid="tasks-surface"]').first();
    if (!(await waitVisible(page, '[data-testid="tasks-surface"]'))) {
      push("clicking 手机与渠道 did not open the task surface");
    } else {
      if ((await page.locator('[data-testid="app-root"]').getAttribute("data-surface")) !== "tasks") {
        push("the phone utility opened content without selecting the tasks surface");
      }
      for (const id of ["phone-connections", "remote-channels"]) {
        if (!(await page.locator(`[data-testid="${id}"]`).first().isVisible().catch(() => false))) {
          push(`the phone/channels hub has no ${id}`);
        }
      }
      const list = page.locator('[data-testid="tasks-list"]').first();
      if (!(await waitVisible(page, '[data-testid="tasks-list"]'))) {
        console.log(
          `  · ${theme} [tasks] the surface's own state while the list was missing: ` +
            await surfaceState(page, ["tasks-list", "tasks-loading", "tasks-empty", "tasks-error"]),
        );
        push("the task surface drew no list");
      }
      const liveRow = page.locator('[data-testid="task-row-t0123456789ab"]').first();
      if (!(await waitVisible(page, '[data-testid="task-row-t0123456789ab"]'))) {
        console.log(
          `  · ${theme} [tasks] the surface's own state while the live task was missing: ` +
            await surfaceState(page, ["tasks-list", "tasks-loading", "tasks-empty", "tasks-error"]),
        );
        push("the live task is not on the surface");
      } else {
        if ((await liveRow.getAttribute("data-task-source")) !== "mobile") {
          push("the live task does not report its source (来源)");
        }
        const source = (await page.locator('[data-testid="task-source-t0123456789ab"]').first().innerText().catch(() => "")) || "";
        if (!source.includes("单位里的手机")) {
          push(`the source chip reads ${JSON.stringify(source)} — a phone's task must name its device`);
        }
        const state = (await page.locator('[data-testid="task-state-t0123456789ab"]').first().innerText().catch(() => "")) || "";
        if (state !== "进行中") push(`the live task's state reads ${JSON.stringify(state)}, expected 进行中`);
        const time = (await page.locator('[data-testid="task-time-t0123456789ab"]').first().innerText().catch(() => "")) || "";
        if (!time.trim()) push("the row carries no 时间");
        // 可继续 / 可接管 / 可取消 — all three on a live task.
        for (const [what, testid] of [
          ["继续", "task-open-t0123456789ab"],
          ["接管", "task-takeover-t0123456789ab"],
          ["取消", "task-cancel-t0123456789ab"],
        ]) {
          const btn = page.locator(`[data-testid="${testid}"]`).first();
          if (!(await btn.isVisible().catch(() => false))) push(`the live task has no ${what} control`);
        }
      }
      // A finished task keeps its outcome and offers no way to re-end it.
      const ended = await page.locator('[data-testid="task-state-tfeedface0001"]').first().innerText().catch(() => "");
      if (ended !== "已被接管") push(`the ended task's state reads ${JSON.stringify(ended)}, expected 已被接管`);
      for (const testid of ["task-takeover-tfeedface0001", "task-cancel-tfeedface0001"]) {
        if (await page.locator(`[data-testid="${testid}"]`).count()) {
          push(`an ended task still offers ${testid}`);
        }
      }
      // This desktop page connects remote senders and reads their history. A desktop dispatch
      // composer is explicitly retired (tasks-surface.spec.ts and project-navigation.spec.ts).
      for (const id of ["tasks-compose", "tasks-input", "tasks-send"]) {
        if (await page.locator(`[data-testid="${id}"]`).count()) push(`the hub still renders retired ${id}`);
      }
      const channels = page.locator('[data-testid="remote-channels"]').first();
      if (await channels.isVisible().catch(() => false)) {
        await channels.click();
        if (!(await waitVisible(page, '[data-testid="channels-section"]')) ||
            (await page.locator('[data-testid="app-root"]').getAttribute("data-surface")) !== "settings") {
          push("the hub's channel control did not open the channels settings");
        }
        const back = page.locator('.page-back[aria-label="手机与渠道"]').first();
        if (!(await back.isVisible().catch(() => false))) {
          push("the channel settings have no named return icon to the hub");
        } else {
          await back.click();
          if (!(await waitVisible(page, '[data-testid="tasks-surface"]')) ||
              (await page.locator('[data-testid="app-root"]').getAttribute("data-surface")) !== "tasks" ||
              !(await page.locator('[data-testid="phone-connections"]').first().isVisible().catch(() => false))) {
            push("the channels return icon did not restore the phone/channels hub");
          }
          if (await page.locator('[data-testid="channels-section"]').count()) {
            push("the channel settings remained mounted after returning to the hub");
          }
        }
      }
    }
  } finally {
    await ctx.close();
  }

  // ── (b) nothing dispatched says so; (c) an unreachable endpoint is an error ────────────
  for (const [state, expected, forbidden] of [
    ["empty", "tasks-empty", "tasks-error"],
    ["error", "tasks-error", "tasks-empty"],
  ]) {
    const { ctx: c2, page: p2 } = await overlayContext(browser, theme, { sessions: [] });
    try {
      await installTasks(p2, state);
      await reopen(p2, { label: `${theme} dispatched tasks (${state})` });
      // `click` on a row that does not exist throws instead of reporting, and a gate that aborts
      // names no defect -- so the door is probed first and a missing one is a finding, not a crash.
      const door = p2.locator(RAIL.phone).first();
      if (!(await door.isVisible().catch(() => false))) {
        push(`the ${state} task list has no phone utility to open`);
      } else {
        await door.click().catch(() => {});
        if (!(await waitVisible(p2, '[data-testid="tasks-surface"]')) ||
            (await p2.locator('[data-testid="app-root"]').getAttribute("data-surface")) !== "tasks") {
          push(`the ${state} phone utility did not select the tasks surface`);
        }
        if (!(await waitVisible(p2, `[data-testid="${expected}"]`))) {
          console.log(
            `  · ${theme} [tasks] the surface's own state for the ${state} list: ` +
              await surfaceState(p2, ["tasks-list", "tasks-loading", "tasks-empty", "tasks-error"]),
          );
          push(`the ${state} task list did not show ${expected}`);
        }
        if (await p2.locator(`[data-testid="${forbidden}"]`).count()) {
          push(`the ${state} task list also showed ${forbidden}`);
        }
      }
    } finally {
      await c2.close();
    }
  }

  return problems;
}

// Step 9: the first screen at the SMALL sizes the desktop shell ships on. This is a
// anti-regression gate, not a red-on-old gate — the old frontend already satisfied these three
// (measured on 5a9155a), because the bottom inset is capped by `min()`; they exist so a future
// hero change cannot quietly push the block into the rail or off the bottom of a short window.
async function checkNarrowWindows(browser, theme) {
  const problems = [];
  const push = (m) => problems.push(`${theme} [narrow]: ${m}`);
  for (const vp of NARROW_VIEWPORTS) {
    const { ctx, page } = await overlayContext(browser, theme, { sessions: [], viewport: vp });
    problems.push(...(await targetProblems(page, `${theme} [narrow] ${vp.label}`)));
    try {
      const m = await page.evaluate((sel) => {
        const box = (q) => {
          const el = document.querySelector(q);
          if (!el) return null;
          const r = el.getBoundingClientRect();
          return { y: Math.round(r.y), bottom: Math.round(r.bottom), x: Math.round(r.x), right: Math.round(r.right), h: Math.round(r.height) };
        };
        const side = document.querySelector(sel.sidebar);
        const chat = document.querySelector(".main-chat");
        const cr = chat && chat.getBoundingClientRect();
        const doc = document.documentElement;
        return {
          intro: box(sel.intro),
          chips: box(sel.chips),
          card: box(sel.card),
          wrap: box(".composer-wrap"),
          sidebarRight: side ? Math.round(side.getBoundingClientRect().right) : null,
          column: cr && { top: Math.round(cr.top), h: Math.round(cr.height) },
          docScrollW: doc.scrollWidth,
          docClientW: doc.clientWidth,
          vh: window.innerHeight,
          vw: window.innerWidth,
        };
      }, OVERLAY);
      if (!m.intro || !m.chips || !m.card || !m.column) {
        push(`${vp.label}: the first screen has no measurable hero`);
        continue;
      }
      if (m.docScrollW > m.docClientW + 1) {
        push(`${vp.label}: the page overflows horizontally (scrollWidth ${m.docScrollW} > clientWidth ${m.docClientW})`);
      }
      if (m.sidebarRight !== null && m.intro.x < m.sidebarRight) {
        push(`${vp.label}: the hero starts at x=${m.intro.x}, left of the rail divider at x=${m.sidebarRight}`);
      }
      if (m.card.right > m.vw) {
        push(`${vp.label}: the input box runs past the window's right edge (right ${m.card.right} > ${m.vw})`);
      }
      if (m.card.bottom > m.vh) {
        push(`${vp.label}: the input box bottom (${m.card.bottom}) is below the fold (viewport height ${m.vh})`);
      }
      if (m.intro.y < 0) {
        push(`${vp.label}: the hero title is above the top of the window (y=${m.intro.y})`);
      }
      const centre = ((m.intro.y + m.chips.bottom) / 2 - m.column.top) / m.column.h;
      if (Math.abs(centre - 0.5) > HERO_METRIC.centreTolerance) {
        push(
          `${vp.label}: the hero is no longer a centred group (centre ${(centre * 100).toFixed(1)}% of the column)`,
        );
      }
      await page.screenshot({ path: path.join(OUT, `${theme}-narrow-${vp.width}x${vp.height}.png`) });
    } finally {
      await ctx.close();
    }
  }
  return problems;
}

async function checkOverlayForm(browser, theme) {
  const problems = [];
  const push = (m) => problems.push(`${theme} [overlay]: ${m}`);

  // ── The empty first screen ────────────────────────────────────────────────────────────
  const { ctx, page } = await overlayContext(browser, theme, { sessions: [] });
  problems.push(...(await targetProblems(page, `${theme} [overlay]`)));
  try {
    // ① + ② the rail header fits inside the rail and both tools are whole.
    const rail = await page.evaluate((sel) => {
      const side = document.querySelector(sel.sidebar);
      const brand = document.querySelector(sel.brand);
      if (!side || !brand) return null;
      const s = side.getBoundingClientRect();
      const box = (q) => {
        const el = document.querySelector(q);
        if (!el) return null;
        const r = el.getBoundingClientRect();
        return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height), right: Math.round(r.right) };
      };
      // every visible descendant of the rail that pokes past the rail's own right edge
      const spill = [];
      side.querySelectorAll("*").forEach((el) => {
        const r = el.getBoundingClientRect();
        if (r.width === 0 && r.height === 0) return;
        if (r.right > s.right + 0.5) spill.push(String(el.className || el.tagName).slice(0, 48) + ` @${Math.round(r.right)}`);
      });
      return {
        sidebarRight: Math.round(s.right),
        brandClientW: brand.clientWidth,
        brandScrollW: brand.scrollWidth,
        phone: box(sel.phone),
        notify: box(sel.notify),
        pin: box(sel.pin),
        spill,
      };
    }, OVERLAY);
    if (!rail) {
      push("could not measure the rail header");
    } else {
      if (rail.brandScrollW > rail.brandClientW + 1) {
        push(`the rail header overflows horizontally (scrollWidth ${rail.brandScrollW} > clientWidth ${rail.brandClientW})`);
      }
      if (rail.spill.length) {
        push(`rail element(s) cross the rail's own right edge (${rail.sidebarRight}): ${rail.spill.join(", ")}`);
      }
      for (const [name, b] of [["phone", rail.phone], ["notifications", rail.notify]]) {
        if (!b) { push(`the rail-top ${name} button is missing under tauri-overlay`); continue; }
        if (b.w <= 0 || b.h <= 0) push(`the rail-top ${name} button has no box (${b.w}×${b.h})`);
        if (b.right > rail.sidebarRight) {
          push(`the rail-top ${name} button is cut by the rail edge (right ${b.right} > ${rail.sidebarRight})`);
        }
      }
      if (rail.pin && rail.pin.x < 80) {
        push(`the rail pin did not clear the traffic lights under tauri-overlay (x=${rail.pin.x}, expected ≥80)`);
      }
    }
    const toolsNamed = await page.evaluate((sel) => {
      const out = [];
      for (const q of [sel.phone, sel.notify]) {
        const el = document.querySelector(q);
        out.push({
          label: (el && el.getAttribute("aria-label")) || "",
          title: (el && el.getAttribute("title")) || "",
        });
      }
      return out;
    }, OVERLAY);
    toolsNamed.forEach((t, i) => {
      const name = i === 0 ? "phone" : "notifications";
      if (!t.label) push(`the rail-top ${name} button has no aria-label`);
      if (!t.title) push(`the rail-top ${name} button has no title`);
    });

    // ③ D21 (2026-09-17): the top-left controls must sit on the TRAFFIC LIGHTS' line. The Owner
    //    reported exactly this ("三个小圆点 和 展开折叠 搜索 消息等按钮 没有在同一条线上"): row 1 was
    //    centred 8px BELOW the lights the real window draws, and all seven gates stayed green,
    //    because they ran in a browser that never saw the real header bar. The reference below is
    //    the preview's fake lights — a recording of the real window (TRAFFIC_LIGHT_RECORD), NOT the
    //    UI's own axis token — so this fails if the UI drifts off the recorded line.
    //    HONEST LIMIT (stated here because it is the whole point of the step): this proves the UI
    //    agrees with the RECORDING. No browser check can prove the recording still matches macOS;
    //    only re-measuring a live window can, and that is what the evidence file records.
    const axis = await page.evaluate((sel) => {
      const centre = (el) => {
        if (!el) return null;
        const r = el.getBoundingClientRect();
        return r.height > 0 ? r.top + r.height / 2 : null;
      };
      const out = { lights: centre(document.querySelector(".sim-traffic-lights span")), items: {} };
      for (const [name, q] of Object.entries({ pin: sel.pin, phone: sel.phone, notify: sel.notify })) {
        out.items[name] = centre(document.querySelector(q));
      }
      return out;
    }, OVERLAY);
    if (axis.lights === null) {
      push("the preview draws no traffic lights, so the top-left could not be checked against them");
    } else {
      for (const [name, c] of Object.entries(axis.items)) {
        if (c === null) {
          push(`the rail-top ${name} button is missing (top-axis check, D21)`);
          continue;
        }
        // Two readings, because they fail for different reasons: the drawn lights catch the UI
        // drifting away from the preview, and the RECORD catches the whole preview (UI + lights)
        // drifting away from what the real window does — the failure mode that hid for seven steps.
        for (const [against, target] of [
          ["the lights drawn in the preview", axis.lights],
          ["the real window's recorded light line", TRAFFIC_LIGHT_RECORD.centreY],
        ]) {
          if (Math.abs(c - target) > TRAFFIC_LIGHT_RECORD.tolerance) {
            push(
              `the rail-top ${name} button is ${(c - target).toFixed(1)}px off ${against} ` +
                `(centre ${c.toFixed(1)} vs ${target.toFixed(1)}, allowed ±${TRAFFIC_LIGHT_RECORD.tolerance}) — D21`,
            );
          }
        }
      }
    }
    // …and the recording itself: the preview must place the fake lights where the real window does.
    const lightsGeom = await page.evaluate(() => {
      const els = Array.from(document.querySelectorAll(".sim-traffic-lights span"));
      if (els.length !== 3) return null;
      const r = els.map((el) => el.getBoundingClientRect());
      return { size: r[0].width, gap: r[1].left - r[0].right, centreY: r[0].top + r[0].height / 2 };
    });
    if (!lightsGeom) {
      push("the preview does not draw exactly three fake traffic lights");
    } else {
      if (Math.abs(lightsGeom.size - TRAFFIC_LIGHT_RECORD.size) > 0.5) {
        push(
          `the preview's traffic lights are ${lightsGeom.size}px wide, recorded ${TRAFFIC_LIGHT_RECORD.size}px ` +
            `(real window, 2026-09-17) — re-measure before changing this`,
        );
      }
      if (Math.abs(lightsGeom.gap - TRAFFIC_LIGHT_RECORD.gap) > 0.5) {
        push(
          `the preview's traffic lights sit ${lightsGeom.gap}px apart, recorded ${TRAFFIC_LIGHT_RECORD.gap}px ` +
            `(real window, 2026-09-17) — re-measure before changing this`,
        );
      }
      if (Math.abs(lightsGeom.centreY - TRAFFIC_LIGHT_RECORD.centreY) > 0.5) {
        push(
          `the preview draws the traffic lights ${lightsGeom.centreY.toFixed(1)}px down, but the real window ` +
            `measured ${TRAFFIC_LIGHT_RECORD.centreY}px (2026-09-17) — re-measure before changing this`,
        );
      }
    }

    // Step 9: the empty-conversation hint is ONE line inside the 264px rail. It used to be a
    // 26-character sentence wrapping onto three tight lines, which read as a block of noise
    // rather than one instruction. The rail is the narrowest place this string ever renders, so
    // measuring it here is the strictest reading.
    const hint = await page.evaluate((sel) => {
      const el = document.querySelector(sel.emptyHint);
      if (!el) return null;
      const r = el.getBoundingClientRect();
      // A text node's Range reports ONE rect per line box, so this counts wrapped lines exactly —
      // dividing the element's height by its line-height does not (the element carries padding).
      const range = document.createRange();
      range.selectNodeContents(el);
      const lineBoxes = range.getClientRects().length;
      const text = el.textContent.trim();
      const textW = range.getClientRects().length
        ? Math.round(Math.max(...Array.from(range.getClientRects()).map((x) => x.width)))
        : 0;
      return { text, lineBoxes, textW, contentW: Math.round(r.width - 16), h: Math.round(r.height) };
    }, OVERLAY);
    if (!hint) {
      push("the empty conversation list shows no hint telling the user what to do");
    } else if (hint.lineBoxes > 1) {
      push(
        `the empty-conversation hint wraps onto ${hint.lineBoxes} lines in the rail ` +
          `(text ${hint.textW}px in ${hint.contentW}px of content) — expected one line: "${hint.text}"`,
      );
    }

    // ③ the first-screen hero is one centred group, in the right order, with the right rhythm.
    const preBoxRows = await waitForNoPreBoxRows(page);
    if (preBoxRows.length) {
      push(
        `the first screen never finished its entry — ${preBoxRows.join("; ")} stayed above the ` +
          `input box for ${SURFACE_VISIBLE_MS}ms (the hero rhythm below was measured with it up)`,
      );
    }
    await settleWaits(page, [OVERLAY.titleBlock, OVERLAY.chips, OVERLAY.card, OVERLAY.strip]);
    const hero = await page.evaluate((sel) => {
      const box = (q) => {
        const el = document.querySelector(q);
        if (!el) return null;
        const r = el.getBoundingClientRect();
        return { y: Math.round(r.y), bottom: Math.round(r.bottom), x: Math.round(r.x), h: Math.round(r.height) };
      };
      const chat = document.querySelector(".main-chat");
      const cr = chat && chat.getBoundingClientRect();
      return {
        column: cr && { top: Math.round(cr.top), h: Math.round(cr.height) },
        centred: !!(chat && chat.classList.contains("first-screen")),
        head: !!document.querySelector(sel.sessionHead),
        intro: box(sel.intro),
        title: box(sel.titleBlock),
        chips: box(sel.chips),
        card: box(sel.card),
        strip: box(sel.strip),
        wrap: box(".composer-wrap"),
      };
    }, OVERLAY);
    if (!hero.column) {
      push("could not measure the content column");
    } else {
      const H = hero.column.h;
      const cTop = hero.column.top;
      const at = (v) => (v - cTop) / H;
      if (!hero.centred) push("the first screen did not switch the column into its centred layout");
      if (!hero.intro || !hero.title || !hero.chips || !hero.card) {
        push("the first screen is missing its hero or its input box");
      } else {
        // The centered group includes the decorative introduction, the complete
        // input card with context settings, and the suggestions after it.
        const group = [hero.intro.y, hero.chips.bottom];
        const centre = at((group[0] + group[1]) / 2);
        if (Math.abs(centre - 0.5) > HERO_METRIC.centreTolerance) {
          push(
            `the first screen is not a centred group: hero centre ${(centre * 100).toFixed(1)}% of the column, ` +
              `expected within ±${HERO_METRIC.centreTolerance * 100}% of 50%`,
          );
        }
        const introTop = at(hero.intro.y);
        if (introTop > HERO_METRIC.introTopMax) {
          push(
            `the first-screen introduction starts ${(introTop * 100).toFixed(1)}% down the column, ` +
              `expected ≤${HERO_METRIC.introTopMax * 100}% (it was parked at the bottom before D18)`,
          );
        }
        const boxBottom = at(hero.card.bottom);
        if (boxBottom < HERO_METRIC.boxBottom[0] || boxBottom > HERO_METRIC.boxBottom[1]) {
          push(
            `the input box bottom sits ${(boxBottom * 100).toFixed(1)}% down the column, ` +
              `expected ${HERO_METRIC.boxBottom[0] * 100}–${HERO_METRIC.boxBottom[1] * 100}%`,
          );
        }
      }
    }
    // B2 (Owner R15): the BAND itself now exists on the first screen — the standing head has to live
    // somewhere. What D18 objected to is asserted directly instead: no title, and no second search.
    if (hero.head && (await page.locator(SESSION_HEAD.title).count()) > 0) {
      push("an EMPTY conversation still renders the session head's title — D18 removes it");
    }
    if (hero.head && (await page.locator(SESSION_HEAD.actionSearch).count()) > 0) {
      push("an EMPTY conversation renders a second search button in the head — D18 removes it");
    }
    if (hero.title && hero.chips && hero.card) {
      const order = [["title", hero.title], ["input box", hero.card], ["chips", hero.chips]];
      for (let i = 1; i < order.length; i++) {
        if (order[i][1].y < order[i - 1][1].bottom - 1) {
          push(`the first screen is out of order: ${order[i][0]} sits above ${order[i - 1][0]}`);
        }
      }
      const gap = (a, b) => b.y - a.bottom;
      const g1 = gap(hero.title, hero.card);
      const g3 = gap(hero.card, hero.chips);
      const inBand = (v, band) => v >= band[0] && v <= band[1];
      diagNote(`${theme} [overlay] hero rhythm raw`, {
        title: [hero.title.y, hero.title.bottom],
        chips: [hero.chips.y, hero.chips.bottom, hero.chips.x],
        card: [hero.card.y, hero.card.bottom, hero.card.x],
        gapTitleToBox: g1,
        gapBoxToChips: g3,
      });
      if (!inBand(g1, HERO_METRIC.gapTitleToBox)) {
        push(`title → input box gap is ${g1}px, expected ${HERO_METRIC.gapTitleToBox.join("–")}px`);
      }
      if (!inBand(g3, HERO_METRIC.gapBoxToChips)) {
        push(`input box → chips gap is ${g3}px, expected ${HERO_METRIC.gapBoxToChips.join("–")}px`);
      }
      // The chip row and the box share ONE left edge (D18) — the drift was 20px before.
      if (Math.abs(hero.chips.x - hero.card.x) > 1) {
        push(`the chip row is ${hero.chips.x - hero.card.x}px off the input box's left edge`);
      }
    }
    // The retired mode capsule must not come back to this screen: it lives in the rail now, and a
    // second copy would be two controls writing one state (D20).
    if (await page.locator(OVERLAY.retiredSegments).count()) {
      push("the retired 任务 | KDNA capsule is still on the first screen (D20 moved it to the rail)");
    }
    await page.screenshot({ path: path.join(OUT, `${theme}-overlay-01-first.png`) });

    // The collapsed-nav counterexample. On the session surface the reveal affordance is NOT the
    // floating `.nav-reveal-btn` (that one exists on every surface EXCEPT this one, §22) — it is
    // the topbar's own [sidebar][+][search] cluster, and on the desktop THAT cluster is what has
    // to clear the traffic lights. Collapse the nav for real (the pin's own handler), then measure.
    await page.locator(OVERLAY.pin).first().click().catch(() => {});
    await page.waitForTimeout(600);
    const collapsed = await page.evaluate(() => {
      const cluster = document.querySelector('[data-testid="topbar-cluster"]');
      const app = document.querySelector(".app");
      const side = document.querySelector(".sidebar");
      if (!cluster || !app) return null;
      const first = cluster.querySelector("button");
      const r = first ? first.getBoundingClientRect() : null;
      const cr = cluster.getBoundingClientRect();
      const sr = side ? side.getBoundingClientRect() : null;
      // D21: the cluster is the OTHER thing that lands beside the traffic lights, so it is measured
      // against the same recorded line, not against a loose 8…46px window (which is what let an
      // 8px offset sit here undetected: 28 was comfortably inside it).
      const light = document.querySelector(".sim-traffic-lights span");
      const lr = light ? light.getBoundingClientRect() : null;
      return {
        collapsed: app.classList.contains("nav-collapsed"),
        firstLeft: r ? Math.round(r.left) : null,
        firstTop: r ? Math.round(r.top) : null,
        firstCentre: r ? r.top + r.height / 2 : null,
        lightCentre: lr ? lr.top + lr.height / 2 : null,
        clusterRight: Math.round(cr.right),
        railOffscreen: sr ? sr.right <= 1 : null,
      };
    });
    if (!collapsed) {
      push("the collapsed-nav counterexample could not be set up (no topbar cluster)");
    } else {
      if (!collapsed.collapsed) push("clicking the rail pin did not collapse the nav");
      if (collapsed.firstLeft === null || collapsed.firstLeft < 80) {
        push(
          `the collapsed cluster does not clear the traffic lights under tauri-overlay (first control at x=${collapsed.firstLeft}, expected ≥80)`,
        );
      }
      if (collapsed.firstCentre === null || collapsed.lightCentre === null) {
        push("the collapsed cluster's top-axis could not be measured (missing control or fake lights)");
      } else if (Math.abs(collapsed.firstCentre - collapsed.lightCentre) > TRAFFIC_LIGHT_RECORD.tolerance) {
        push(
          `the collapsed cluster is ${(collapsed.firstCentre - collapsed.lightCentre).toFixed(1)}px off the ` +
            `traffic lights' line (centre ${collapsed.firstCentre.toFixed(1)} vs ${collapsed.lightCentre.toFixed(1)}, ` +
            `top=${collapsed.firstTop}) — D21`,
        );
      }
      if (!collapsed.railOffscreen) push("the rail is still on screen after collapsing");
    }
    await page.screenshot({ path: path.join(OUT, `${theme}-overlay-02-collapsed.png`) });
  } finally {
    await ctx.close();
  }

  // ── A conversation (the other half of ④) ──────────────────────────────────────────────
  const conv = await overlayContext(browser, theme, { sessions: [OVERLAY.SESSION] });
  try {
    const head = await conv.page.evaluate((sel) => {
      const el = document.querySelector(sel.sessionHead);
      if (!el) return null;
      const title = el.querySelector('[data-testid="session-title"]');
      return { text: (title && title.textContent) || "" };
    }, OVERLAY);
    if (!head) push("a conversation with history lost its session head (D15 regression)");
    else if (!head.text.includes("培训筹备说明")) push(`the conversation head shows ${JSON.stringify(head.text)}`);
    await conv.page.screenshot({ path: path.join(OUT, `${theme}-overlay-03-session.png`) });
  } finally {
    await conv.ctx.close();
  }

  return problems;
}

// ── Step 12 (D22 + D23, 2026-09-17) ─────────────────────────────────────────────────────────
// Owner direction, in three sentences:
//   · "在没有会话…右上角不显示，有了对话之后，右上角的按钮才显示";
//   · "右上角的按钮，分别为 搜索、历史、展开折叠，借鉴 workbuudy，但暂时不需要分享按钮";
//   · "侧边栏用户可以自由横向拉拽…右上角的按钮我们之前的是增宽完全错误…改为最大化…我更喜欢 codex
//     的设计" (the panel takes everything right of the sidebar; the left rail stays).
//
// Every clause below is measured rather than described, because each one is a promise the user
// can see: an empty corner, three named buttons, a list that really jumps, a width that really
// drags and is really remembered, and a maximize that really gets out of the way.
async function checkRightTopAndRailWidth(browser, theme) {
  const problems = [];
  const push = (m) => problems.push(`${theme} [D22/D23]: ${m}`);
  const seen = async (p, sel) => p.locator(sel).first().isVisible().catch(() => false);
  // A MISSING control is a finding, not a crash: this harness also has to RUN against the
  // pre-step-12 frontend (the red side of the red→green control), and "the harness threw" is a
  // worse report than "the header has no such button".
  const tap = async (p, sel) => {
    const loc = p.locator(sel).first();
    if (!(await loc.isVisible().catch(() => false))) return false;
    await loc.click({ timeout: 5000 }).catch(() => {});
    await p.waitForTimeout(400);
    return true;
  };
  const width = (p) =>
    p.locator(PANEL.rail).first().evaluate((el) => Math.round(el.getBoundingClientRect().width));

  // ── ① An empty conversation has NOTHING in the TOP STRIP's own right cluster ───────────────
  // (17m put the overview door in the conversation HEADER's action group, so an empty conversation
  //  had no door on screen at all. B2 (R15) fixed that by rendering the band's standing head in
  //  every state — it sits in `.session-head`, NOT in this `.main-topbar-actions` cluster, because
  //  a control placed here is covered by the band (z-index 6 under 7) and fails a hit test, which
  //  is exactly the "visible but dead" bug 17m measured. So this cluster stays empty, and the
  //  standing head is asserted by the 17m/B2 HUD section.)
  {
    const { ctx, page } = await pinnedContext(browser, theme, {
      sessions: [],
      viewport: { width: 1440, height: 900 },
    });
    try {
      const empty = await page.evaluate(() => {
        const side = document.querySelector(".main-topbar-actions");
        const visible = (el) => {
          const r = el.getBoundingClientRect();
          const st = getComputedStyle(el);
          return r.width > 0 && r.height > 0 && st.visibility !== "hidden" && st.display !== "none";
        };
        const controls = side
          ? Array.from(side.querySelectorAll("button, a, input, select, [role=button]")).filter(visible)
          : [];
        return {
          side: Boolean(side),
          n: controls.length,
          labels: controls.map((c) => c.getAttribute("aria-label") || c.textContent || "").slice(0, 4),
          head: Boolean(document.querySelector('[data-testid="session-head"]')),
          topbar: Boolean(document.querySelector(".main-topbar")),
        };
      });
      if (!empty.topbar) push("the conversation top strip is missing from the session screen");
      if (!empty.side) push("the top strip has no right-hand cluster");
      if (empty.n !== 0) {
        push(
          `an empty conversation still shows ${empty.n} control(s) at the top right: ${JSON.stringify(empty.labels)}`,
        );
      }
      // B2 (R15): the band is deliberately back on the empty screen (the standing head lives in
      // it), so the regression to catch is the conversation's OWN header content — a title, or its
      // search / history buttons. The shared viewing toggle remains available; the top-strip check requires this
      // corner itself to stay empty.
      if (await page.locator(SESSION_HEAD.title).count()) {
        push("an empty conversation rendered a conversation title (D18 regression)");
      }
      await checkEmptyConversationActions(page, `${theme} [D22/D23]`, problems);
      await page.screenshot({ path: path.join(OUT, `${theme}-12a-first-screen-right-top.png`) });
    } finally {
      await ctx.close();
    }
  }

  // ── ②③④⑤ A conversation: the three buttons, the real turn index, drag, maximize ───────────
  const { ctx, page } = await pinnedContext(browser, theme, {
    sessions: [OVERLAY.SESSION],
    viewport: { width: 1440, height: 900 },
    messages: LONG_TRANSCRIPT,
  });
  try {
    await page.waitForSelector(SESSION_HEAD.head, { state: "visible", timeout: 15000 }).catch(() => {});
    await page.waitForTimeout(600);

    // ② The action group is the owner's three (search / history / panel) PLUS 阶段 17m's overview
    //    door — the fourth standing control, added 2026-09-21 by owner direction ("概览性的信息不
    //    应该放在折叠的窗口里"). Named explicitly so a fifth control still fails.
    const group = await page.evaluate((sel) => {
      const box = document.querySelector(sel.actions);
      if (!box) return null;
      const btns = Array.from(box.querySelectorAll("button")).filter(
        (b) => b.getBoundingClientRect().width > 0,
      );
      return {
        n: btns.length,
        ids: btns.map((b) => b.getAttribute("data-testid")),
        labels: btns.map((b) => b.getAttribute("aria-label") || ""),
        titles: btns.map((b) => b.getAttribute("title") || ""),
      };
    }, SESSION_HEAD);
    if (!group) {
      push("the conversation has no action group (D15 regression)");
    } else {
      for (const [sel, name] of [
        [SESSION_HEAD.actionSearch, "搜索"],
        [SESSION_HEAD.actionHistory, "历史"],
        [SESSION_HEAD.actionPanel, "展开折叠"],
      ]) {
        const id = sel.slice(sel.indexOf('"') + 1, sel.lastIndexOf('"'));
        if (!group.ids.includes(id)) push(`the action group has no ${name} button`);
      }
      if (group.ids.includes("hud-toggle")) {
        push("the overview door is back inside the conversation's action group (B2 moved it to the standing head)");
      }
      if (group.n !== 3) {
        push(`the action group has ${group.n} buttons, expected 3 (搜索 / 历史 / 展开折叠 — the door is the standing head's)`);
      }
      // Every one of them is nameable — a bare icon is a decoration (the owner's older complaint).
      if (group.labels.some((l) => !l) || group.titles.some((l) => !l)) {
        push(`a header button is unnamed: labels=${JSON.stringify(group.labels)}`);
      }
      const joined = group.labels.join(" ");
      for (const word of ["搜索", "历史", "查看区"]) {
        if (!joined.includes(word)) push(`the header buttons are not named in Chinese (no ${word}): ${joined}`);
      }
    }
    // The band retains one reachable overview door; the accepted 9/24 head removes duplicate
    // fact text. The same three facts remain non-empty inside the overview it opens.
    if (!(await seen(page, SESSION_HEAD.residentHead))) {
      push("the top strip has no standing head (R15: it must exist in every state)");
    } else {
      if ((await page.locator(`${SESSION_HEAD.residentHead} ${SESSION_HEAD.hudToggle}`).count()) !== 1) {
        push("the standing head does not carry exactly one overview door");
      }
      if ((await page.locator(SESSION_HEAD.residentHead).first().innerText()).trim()) {
        push("the overview head contains duplicate status text");
      }
      if (await page.locator(`${SESSION_HEAD.residentHead} [data-testid^="resident-fact-"]`).count()) {
        push("the overview head still renders retired standing facts");
      }
      await page.locator(SESSION_HEAD.hudToggle).first().click();
      if (!(await waitVisible(page, HUD.panel))) push("the conversation overview door opened no fact card");
      for (const id of ["pending", "background", "changes"]) {
        if (!(await seen(page, HUD.fact(id)))) push(`the conversation overview is missing the ${id} fact`);
        else if (!(await page.locator(HUD.fact(id)).first().innerText()).trim()) push(`the conversation overview's ${id} fact states nothing`);
      }
      await page.keyboard.press("Escape");
      if (await seen(page, HUD.panel)) push("Escape did not close the conversation overview");
    }
    if ((await page.locator(SESSION_HEAD.retiredShare).count()) > 0) {
      push("a share button appeared in the header — the owner deferred it (D22)");
    }
    // …and the panel toggle is no longer ALSO in the top strip (one function, one place).
    if ((await page.locator(PANEL.retiredTopbarToggle).count()) > 0) {
      push("the retired topbar panel toggle is still rendered (D22)");
    }
    const topbarControls = await page.evaluate(() => {
      const side = document.querySelector(".main-topbar-actions");
      if (!side) return -1;
      return Array.from(side.querySelectorAll("button")).filter(
        (b) => b.getBoundingClientRect().width > 0,
      ).length;
    });
    if (topbarControls > 1) {
      push(`the top strip still carries ${topbarControls} controls (D24: it carries none)`);
    }
    // D24 (step 13): the 判断 chip is gone from the top strip — not moved, not smaller, gone. The
    // standing fact lives in the panel's 判断 view and per-turn attribution on the message row.
    if ((await page.locator(SESSION_HEAD.retiredJudgmentChip).count()) > 0) {
      push("the retired 判断 chip is back in the top strip (D24)");
    }
    await page.screenshot({ path: path.join(OUT, `${theme}-12b-conversation-head.png`) });

    // ③ 历史 — a real turn index over the transcript's own items.
    const turnCount = await page.locator(HISTORY.anchor).count();
    if (!(await seen(page, SESSION_HEAD.actionHistory))) {
      push("a conversation with turns has no 历史 button");
    } else {
      await page.locator(SESSION_HEAD.actionHistory).click();
      await page.waitForSelector(HISTORY.menu, { state: "visible", timeout: 4000 }).catch(() => {});
      if (!(await seen(page, HISTORY.menu))) {
        push("clicking 历史 opened nothing");
      } else {
        const rows = await page.locator(HISTORY.row).count();
        if (rows !== turnCount) {
          push(`历史 lists ${rows} rows, but the transcript has ${turnCount} turns`);
        }
        const firstText = ((await page.locator(HISTORY.row).first().innerText().catch(() => "")) || "").trim();
        if (!firstText.includes("第 1 轮")) {
          push(`the first history row is not labelled 第 1 轮: ${JSON.stringify(firstText.slice(0, 40))}`);
        }
        await page.screenshot({ path: path.join(OUT, `${theme}-12c-history.png`) });

        // The jump is REAL: park the transcript at the top, click the LAST row, and require both
        // a moved scroll position and the highlight landing on that row's own anchor.
        const scrollTop = () => page.locator(".main-scroll").first().evaluate((el) => Math.round(el.scrollTop));
        await page.locator(".main-scroll").first().evaluate((el) => { el.scrollTop = 0; });
        await page.waitForTimeout(150);
        const before = await scrollTop();
        const lastRow = page.locator(HISTORY.row).last();
        const lastAnchor = (await lastRow.getAttribute("data-testid")).replace("turn-history-row-", "");
        await lastRow.click();
        await page.waitForTimeout(120);
        const flashed = await page
          .locator(HISTORY.flashed)
          .first()
          .getAttribute("data-item-index")
          .catch(() => null);
        if (flashed !== lastAnchor) {
          push(`the jump highlighted item ${flashed}, expected the row's own anchor ${lastAnchor}`);
        }
        await page.waitForTimeout(900);
        const after = await scrollTop();
        if (!(after > before + 40)) {
          push(`clicking the last history row did not move the transcript (${before} → ${after})`);
        }
        // The list is a shortcut, not a trap: it closes itself once the jump is made.
        if (await seen(page, HISTORY.menu)) push("the history list stayed open after a jump");
      }
    }

    // ④ The width is the user's: drag the panel's left edge, and the whole chrome follows.
    if (!(await tap(page, SESSION_HEAD.actionPanel))) {
      push("the conversation header has no 展开折叠 button to open the panel with (D22)");
    }
    await page.waitForSelector(PANEL.rail, { state: "visible", timeout: 5000 }).catch(() => {});
    await page.waitForTimeout(500);
    if (!(await seen(page, PANEL.rail))) {
      push("the header's 展开折叠 button did not open the panel (or there was none)");
    } else {
      const chatMargin = () =>
        page
          .locator(".main-chat")
          .first()
          .evaluate((el) => Math.round(parseFloat(getComputedStyle(el).marginRight) || 0));
      const w0 = await width(page);
      const box = await page.locator(PANEL.resizeHandle).boundingBox();
      if (!box) {
        push("the panel's drag handle has no box to grab");
      } else {
        const gripX = box.x + box.width / 2;
        const gripY = box.y + Math.min(200, box.height / 2);
        await page.mouse.move(gripX, gripY);
        await page.mouse.down();
        await page.mouse.move(gripX - 140, gripY, { steps: 10 });
        await page.mouse.up();
        await page.waitForTimeout(300);
        const w1 = await width(page);
        if (Math.abs(w1 - w0 - 140) > 12) {
          push(`dragging the handle 140px left changed the panel by ${w1 - w0}px (${w0} → ${w1})`);
        }
        const m1 = await chatMargin();
        if (Math.abs(m1 - w1) > 2) {
          push(`the conversation column's right margin (${m1}px) does not match the panel's width (${w1}px) — the chrome would slide under the panel`);
        }
        const stored = await page.evaluate(() => localStorage.getItem("coworker:rail-width:v1"));
        if (stored !== String(w1)) {
          push(`the dragged width was not persisted per device (stored ${JSON.stringify(stored)}, panel ${w1}px)`);
        }
        await page.screenshot({ path: path.join(OUT, `${theme}-12d-rail-dragged.png`) });

        // …and it is bounded: past the floor it stops at the floor instead of eating the column.
        await page.mouse.move(gripX - 140, gripY);
        await page.mouse.down();
        await page.mouse.move(gripX + 400, gripY, { steps: 10 });
        await page.mouse.up();
        await page.waitForTimeout(300);
        const wMin = await width(page);
        if (wMin !== RAIL_RESIZE.min) {
          push(`dragging past the floor left the panel at ${wMin}px, expected the ${RAIL_RESIZE.min}px floor`);
        }
        // The keyboard has the same control (a pointer-only resize is unreachable without a mouse).
        await page.locator(PANEL.resizeHandle).focus();
        await page.keyboard.press("ArrowLeft");
        await page.waitForTimeout(200);
        const wKey = await width(page);
        if (wKey !== wMin + 16) {
          push(`ArrowLeft moved the panel to ${wKey}px, expected ${wMin + 16}px (16px per key)`);
        }
        const m2 = await chatMargin();
        if (Math.abs(m2 - wKey) > 2) {
          push(`after a keyboard resize the column's margin (${m2}px) still disagrees with the panel (${wKey}px)`);
        }
      }

      // ⑤ Maximize — Codex's shape: the panel takes the area right of the sidebar, the
      // conversation steps aside, the LEFT RAIL STAYS (the half WorkBuddy's window-zoom loses).
      const preMax = await width(page);
      if (!(await tap(page, PANEL.maximizeToggle))) {
        push("the panel strip has no maximize button (D23)");
      }
      await page.waitForTimeout(400);
      const railW = await width(page);
      const room = await page
        .locator(".main-workspace")
        .first()
        .evaluate((el) => Math.round(el.getBoundingClientRect().width));
      if (await page.locator(".main-chat").first().isVisible().catch(() => false)) {
        push("maximize left the conversation column on screen (D23)");
      }
      if (!(await page.locator(".sidebar").first().isVisible().catch(() => false))) {
        push("maximize hid the LEFT rail too — the owner chose Codex's shape, which keeps it");
      }
      if (Math.abs(railW - room) > 2) {
        push(`the maximized panel is ${railW}px, but the area right of the sidebar is ${room}px`);
      }
      await page.screenshot({ path: path.join(OUT, `${theme}-12e-rail-maximized.png`) });

      await tap(page, PANEL.maximizeToggle);
      await page.waitForTimeout(400);
      if (!(await page.locator(".main-chat").first().isVisible().catch(() => false))) {
        push("restore did not bring the conversation column back");
      }
      const back = await width(page);
      if (Math.abs(back - preMax) > 2) {
        push(`restore did not return to the pre-maximize width (${back}px, expected ${preMax}px)`);
      }
    }
  } finally {
    await ctx.close();
  }

  return problems;
}

// ── D25 + D26 (step 14, 2026-09-17): icon parity, and the composer at every drag width ─────────
// The owner's two findings, and what each one turns into here:
//
//  · "左侧 红绿灯右侧的图标太小了，大小应该和右侧我们刚才确定的图标大小一致" — measured as a RELATION
//    between the rail's row 1 and the conversation header's action group, on one screen, because a
//    constant compared to itself proves nothing about "the same size" (D25).
//  · "当用户拉拽侧边栏后，底部的输入框文字被挤压" — the panel is walked from its default width out
//    to its ceiling (End on the handle) and back in three stops, and at every stop the box's row
//    must have no overlapping controls, no vertically stacked text, every control hit-testable,
//    and the conversation column at or above its floor. The owner also said they prefer Codex's
//    longer drag, so the CEILING is asserted too — a fix that shrank the drag would pass the
//    "nothing overlaps" half and fail this half (D26).
async function checkIconParityAndNarrowComposer(browser, theme) {
  const problems = [];
  const push = (m) => problems.push(`${theme} [D25/D26]: ${m}`);
  const { ctx, page } = await pinnedContext(browser, theme, {
    sessions: [OVERLAY.SESSION],
    viewport: { width: 1375, height: 924 },
    messages: LONG_TRANSCRIPT,
  });
  try {
    await page.waitForSelector(SESSION_HEAD.head, { state: "visible", timeout: 15000 }).catch(() => {});
    await page.waitForTimeout(600);

    // ── ① D25: the rail's row 1 and the header's three, measured together ───────────────────
    const parity = await page.evaluate(
      ({ head, pin, railPhone, railNotify }) => {
        const ink = (el) => {
          const svg = el && el.querySelector("svg");
          if (!svg) return null;
          const r = svg.getBoundingClientRect();
          return r.width > 0 ? Math.round(r.width) : null;
        };
        const boxOf = (el) => {
          if (!el) return null;
          const r = el.getBoundingClientRect();
          return { w: Math.round(r.width), h: Math.round(r.height) };
        };
        const actions = document.querySelector(head);
        const hdr = actions
          ? Array.from(actions.querySelectorAll("button")).filter(
              (b) => b.getBoundingClientRect().width > 0,
            )
          : [];
        const railEls = {
          pin: document.querySelector(pin),
          phone: document.querySelector(railPhone),
          notify: document.querySelector(railNotify),
        };
        return {
          rail: Object.fromEntries(
            Object.entries(railEls).map(([k, el]) => [k, { ink: ink(el), box: boxOf(el) }]),
          ),
          header: hdr.map((b) => ({ ink: ink(b), box: boxOf(b) })),
        };
      },
      {
        head: SESSION_HEAD.actions,
        pin: ".nav-pin-btn",
        railPhone: OVERLAY.phone,
        railNotify: OVERLAY.notify,
      },
    );
    const headerInks = parity.header.map((h) => h.ink).filter((n) => n !== null);
    if (!headerInks.length) {
      push("could not measure the conversation header's icons, so icon parity could not be checked");
    }
    for (const [name, m] of Object.entries(parity.rail)) {
      if (!m || m.ink === null) {
        push(`the rail-top ${name} icon is missing (D25 icon-parity check)`);
        continue;
      }
      if (Math.abs(m.ink - ICON_PARITY.px) > ICON_PARITY.tolerance) {
        push(
          `the rail-top ${name} icon is ${m.ink}px, expected ${ICON_PARITY.px}px ` +
            `(D25 — the owner read it as "太小了" next to the header's)`,
        );
      }
      if (headerInks.length && !headerInks.every((h) => Math.abs(h - m.ink) <= ICON_PARITY.tolerance)) {
        push(
          `the rail-top ${name} icon (${m.ink}px) is not the same size as the conversation ` +
            `header's (${headerInks.join("/")}px) — the owner asked for one size (D25)`,
        );
      }
      if (!m.box || m.box.w < ICON_PARITY.minHit || m.box.h < ICON_PARITY.minHit) {
        push(
          `the rail-top ${name} hit area is ${m.box ? `${m.box.w}x${m.box.h}` : "missing"}px — ` +
            `growing the glyph must not shrink the target (D25, floor ${ICON_PARITY.minHit})`,
        );
      }
    }
    await page.screenshot({ path: path.join(OUT, `${theme}-14a-icon-parity.png`) });

    // ── ② D26: open the panel and walk the drag from the default out to its ceiling ──────────
    const opened = page.locator(SESSION_HEAD.actionPanel).first();
    if (!(await opened.isVisible().catch(() => false))) {
      push("the conversation header has no panel button, so the drag could not be exercised (D22)");
    } else {
      await opened.click().catch(() => {});
      await page.waitForSelector(PANEL.rail, { state: "visible", timeout: 6000 }).catch(() => {});
      await page.waitForTimeout(500);
      const handle = page.locator(PANEL.resizeHandle).first();
      if (!(await handle.isVisible().catch(() => false))) {
        push("the panel has no drag handle, so the composer could not be checked at narrow widths (D23)");
      } else {
        await handle.focus().catch(() => {});
        // The row's health, measured with real rects. Read from the DOM rather than from styling:
        // what matters is where the boxes END UP, not which rule put them there.
        const readRow = () =>
          page.evaluate(
            ({ factor }) => {
              const rect = (el) => {
                const b = el.getBoundingClientRect();
                return { x: b.x, y: b.y, w: b.width, h: b.height, right: b.right, bottom: b.bottom };
              };
              const wrap = document.querySelector(".composer-wrap");
              const card = document.querySelector(".composer");
              const row = document.querySelector(".composer-row");
              const chat = document.querySelector(".main-chat");
              const rail = document.querySelector(".right-rail");
              if (!wrap || !card || !row || !chat) return null;
              const controls = Array.from(row.querySelectorAll("button, .dd")).filter((el) => {
                const b = el.getBoundingClientRect();
                return b.width > 0 && b.height > 0;
              });
              const isAncestor = (a, b) => a !== b && (a.contains(b) || b.contains(a));
              const overlaps = [];
              for (let i = 0; i < controls.length; i++) {
                for (let j = i + 1; j < controls.length; j++) {
                  if (isAncestor(controls[i], controls[j])) continue;
                  const a = rect(controls[i]);
                  const b = rect(controls[j]);
                  const ox = Math.min(a.right, b.right) - Math.max(a.x, b.x);
                  const oy = Math.min(a.bottom, b.bottom) - Math.max(a.y, b.y);
                  if (ox > 1 && oy > 1) {
                    overlaps.push(
                      `${controls[i].getAttribute("data-testid") || controls[i].className.slice(0, 18)}` +
                        ` over ${controls[j].getAttribute("data-testid") || controls[j].className.slice(0, 18)}`,
                    );
                  }
                }
              }
              // A text box taller than its own line box is text that has been stacked — the exact
              // shape the owner's screenshot showed ("权 / 限： / 每步先问我" down the row).
              const vertical = [];
              row.querySelectorAll("*").forEach((el) => {
                const own = Array.from(el.childNodes).some(
                  (n) => n.nodeType === 3 && n.textContent.trim(),
                );
                if (!own) return;
                const s = getComputedStyle(el);
                const lh = parseFloat(s.lineHeight) || parseFloat(s.fontSize) * 1.4;
                const b = el.getBoundingClientRect();
                if (b.height > lh * factor) {
                  vertical.push(
                    `${el.getAttribute("data-testid") || el.className.slice(0, 18)} ` +
                      `(${Math.round(b.height)}px tall vs ${Math.round(lh)}px line)`,
                  );
                }
              });
              const cardBox = rect(card);
              const outside = controls.filter((el) => {
                const b = rect(el);
                return (
                  b.x < cardBox.x - 1 || b.right > cardBox.right + 1 ||
                  b.y < cardBox.y - 1 || b.bottom > cardBox.bottom + 1
                );
              }).length;
              // Hit-testability: the centre of every control must be the control (or inside it).
              const notHittable = controls.filter((el) => {
                const b = rect(el);
                const top = document.elementFromPoint(b.x + b.w / 2, b.y + b.h / 2);
                return !top || !(el === top || el.contains(top) || top.contains(el));
              }).length;
              const space = row.querySelector('[data-testid="space-menu"]');
              const mode = row.querySelector('[data-testid="permission-menu"]');
              return {
                step: wrap.getAttribute("data-cw"),
                chat: Math.round(chat.getBoundingClientRect().width),
                rail: rail ? Math.round(rail.getBoundingClientRect().width) : null,
                cardW: Math.round(cardBox.w),
                rowH: Math.round(rect(row).h),
                controls: controls.length,
                overlaps,
                vertical,
                outside,
                notHittable,
                spaceText: space ? (space.innerText || "").trim() : null,
                modeText: mode ? (mode.innerText || "").trim() : null,
                hOverflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
              };
            },
            { factor: COMPOSER_ROW.verticalLineFactor },
          );

        // The stops: the default the user starts at, then out to the ceiling and back in. "End"
        // is the handle's own key for "all the way"; the arrow keys step 16px, so the three
        // inward stops land on the three degradation steps.
        const stops = [
          ["default", null],
          ["ceiling", "End"],
          ["ceiling-160", 10],
          ["ceiling-320", 10],
        ];
        const seen = [];
        let ceiling = null;
        for (const [label, key] of stops) {
          if (key === "End") await page.keyboard.press("End");
          else if (typeof key === "number") {
            for (let i = 0; i < key; i++) {
              await page.keyboard.press("ArrowRight");
              await page.waitForTimeout(60);
            }
          }
          await page.waitForTimeout(400);
          const m = await readRow();
          if (!m) {
            push(`${label}: the composer row could not be measured`);
            continue;
          }
          seen.push(m.step);
          if (m.rail !== null && (ceiling === null || m.rail > ceiling)) ceiling = m.rail;
          if (m.overlaps.length) {
            push(`${label}: controls in the input box's row overlap (${m.overlaps.join(", ")})`);
          }
          if (m.vertical.length) {
            push(
              `${label}: text in the input box's row is stacked instead of on one line ` +
                `(${m.vertical.join(", ")})`,
            );
          }
          if (m.outside) {
            push(`${label}: ${m.outside} control(s) in the row paint outside the input box`);
          }
          if (m.notHittable) {
            push(`${label}: ${m.notHittable} control(s) in the row are covered and cannot be clicked`);
          }
          if (m.hOverflow) push(`${label}: the page overflows horizontally at this panel width`);
          if (m.chat < COMPOSER_ROW.minChat - 2) {
            push(
              `${label}: the conversation column is ${m.chat}px, under the ${COMPOSER_ROW.minChat}px ` +
                `floor the row needs — the panel is allowed to take the rest (D26)`,
            );
          }
          if (!COMPOSER_ROW.steps.includes(m.step)) {
            push(
              `${label}: the composer row does not publish a known degradation step ` +
                `(.composer-wrap[data-cw] = ${JSON.stringify(m.step)}) — on a frontend without the ` +
                `ladder the row has no narrow-width behaviour to measure (D26)`,
            );
          }
          await page.screenshot({
            path: path.join(OUT, `${theme}-14b-composer-${label}.png`),
          });
        }

        // The ladder has to be real: the ceiling is the glyph step and the default is not, or the
        // "degradation" is a word in a comment rather than something the user ever sees.
        if (seen.length === 4) {
          if (seen[0] === "icon") {
            push(
              `a conversation at the panel's default width is already at the glyph step ` +
                `(${seen[0]}) — the row is degrading long before it has to (D26)`,
            );
          }
          if (seen[1] !== "icon") {
            push(
              `at the panel's ceiling the composer row is still at ${JSON.stringify(seen[1])}, ` +
                `expected the glyph step — the degradation never fires (D26)`,
            );
          }
        }
        // …and the drag still goes FAR (the owner's Codex comparison). A fix that kept the row
        // tidy by capping the panel at a small width would pass everything above and fail here.
        if (ceiling !== null && ceiling < RAIL_RESIZE.default + 200) {
          push(
            `the panel only reaches ${ceiling}px (default ${RAIL_RESIZE.default}) — the owner ` +
              `asked for Codex's longer drag, not a shorter one (D26)`,
          );
        }
      }
    }

    // ── ③ D26, the BOOT path: a width stored above the current ceiling must be re-clamped ────
    // The panel's width is per-device, and the ceiling moves with the room (the boot splash renders
    // NO app tree, and the left rail can be collapsed when the value was stored). So the clamp has
    // to run again once `.main-workspace` actually exists — a mount-time measurement sees only
    // `window.innerWidth`, which is the whole window rather than the room, and a stored 900px
    // would then reach the first paint intact and leave the column at ~210px. That is the SAME
    // failure the owner reported, just arriving by a different door, so it is asserted here.
    {
      const bootCtx = await browser.newContext({ viewport: { width: 1375, height: 924 } });
      const bootPage = await bootCtx.newPage();
      try {
        await bootPage.addInitScript(() => {
          try {
            localStorage.clear();
            localStorage.setItem("openwork-theme", "dark");
            localStorage.setItem("openwork-language", "zh");
            // Above the ceiling for a 1375px window with the left rail EXPANDED (671px).
            localStorage.setItem("coworker:rail-width:v1", "900");
            localStorage.setItem("coworker:rail-open:v1", "1");
            localStorage.setItem("coworker:nav-collapsed:v1", "0");
          } catch {}
        });
        await bootPage.route("**/v1/sessions*", (route) =>
          route.fulfill({
            status: 200,
            contentType: "application/json",
            body: JSON.stringify({ sessions: [OVERLAY.SESSION] }),
          }),
        );
        await bootPage.route("**/v1/sessions/*/messages", (route) =>
          route.fulfill({
            status: 200,
            contentType: "application/json",
            body: JSON.stringify({ messages: LONG_TRANSCRIPT }),
          }),
        );
        const bootSnapshotConnections = await pinOrderedSessionSnapshots(bootPage, [OVERLAY.SESSION], LONG_TRANSCRIPT);
        await bootPage.route("**/v1/workspaces/recent", (route) =>
          route.fulfill({ status: 200, contentType: "application/json", body: '{"workspaces":[]}' }),
        );
        await openPage(bootPage, BASE, { label: `${theme} icon parity / narrow composer boot (D25/D26)` });
        await waitForPinnedHistory(bootPage, [OVERLAY.SESSION], LONG_TRANSCRIPT, bootSnapshotConnections, `${theme} stored-width boot`);
        await bootPage.waitForSelector(".composer-row", { state: "visible", timeout: 20000 }).catch(() => {});
        await bootPage.waitForTimeout(1200);
        const boot = await bootPage.evaluate(() => {
          const chat = document.querySelector(".main-chat");
          const rail = document.querySelector(".right-rail");
          return {
            chat: chat ? Math.round(chat.getBoundingClientRect().width) : null,
            rail: rail ? Math.round(rail.getBoundingClientRect().width) : null,
            stored: localStorage.getItem("coworker:rail-width:v1"),
          };
        });
        if (boot.chat === null) {
          push("the conversation column is missing on a boot with a stored panel width (D26)");
        } else if (boot.chat < COMPOSER_ROW.minChat - 2) {
          push(
            `a stored panel width of 900px survived the boot: the column opened at ${boot.chat}px, ` +
              `under the ${COMPOSER_ROW.minChat}px floor — the ceiling has to be re-measured once ` +
              `the app tree exists, not at mount time (D26)`,
          );
        }
        await bootPage.screenshot({ path: path.join(OUT, `${theme}-14c-boot-stored-width.png`) });
      } finally {
        await bootCtx.close();
      }
    }
  } finally {
    await ctx.close();
  }
  return problems;
}

// Step 15 (D27/D28, 2026-09-17): the collapsed nav's top-left corner, and the composer's body.
//
// WHY THIS IS A NEW SECTION rather than two more lines in the existing ones: the owner's report
// came from a state NO earlier gate ever entered. Every previous section measured the header with
// the nav EXPANDED (where the content column starts 264px in and the lights sit over the sidebar)
// or the first screen (which has no header at all). Collapsing the nav is the one state where the
// content column and the window's top-left corner are the same place — and it was the state the
// owner was looking at. Both halves below therefore measure RECTANGLES and hit tests, not strings.
async function checkCollapsedHeadAndComposerBody(browser, theme) {
  const problems = [];
  const push = (m) => problems.push(`${theme} [D27/D28]: ${m}`);

  const overlap = (a, b) =>
    a && b
      ? Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left)) *
        Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top))
      : 0;

  // ── ① D27 · the collapsed corner ────────────────────────────────────────────────────────────
  const SIZES = [
    { width: 1100, height: 700, label: "1100x700" },
    { width: 1280, height: 800, label: "1280x800" },
    { width: 1375, height: 924, label: "1375x924" },
    { width: 1440, height: 900, label: "1440x900" },
  ];
  for (const size of SIZES) {
    const { ctx, page } = await overlayContext(browser, theme, {
      sessions: [OVERLAY.SESSION],
      viewport: { width: size.width, height: size.height },
    });
    problems.push(...(await targetProblems(page, `${theme} [D27/D28] ${size.label}`)));
    try {
      // Reach the state the way the user does: press the rail's pin.
      const pin = await page.$(OVERLAY.pin);
      if (!pin) {
        push(`no nav pin at ${size.label}, so the collapsed corner could not be reached at all`);
        continue;
      }
      await pin.click();
      // Not a fixed 300ms any more: read only once the collapsed layout has stopped moving.
      await settleWaits(page, [
        '[data-testid="app-root"]',
        '[data-testid="topbar-cluster"]',
        '[data-testid="session-head"]',
        '[data-testid="session-title"]',
        '[data-testid="session-actions"]',
        '.brand-tools-row',
      ]);
      const m = await page.evaluate((sel) => {
        const box = (q) => {
          const el = document.querySelector(q);
          if (!el) return null;
          const r = el.getBoundingClientRect();
          return { left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height };
        };
        const titleEl = document.querySelector(sel.title);
        const headRect = document.querySelector(sel.head)?.getBoundingClientRect();
        const buttons = Array.from(document.querySelectorAll(sel.clusterButtons));
        return {
          collapsed: document.querySelector(sel.app)?.classList.contains("nav-collapsed"),
          lights: box(sel.lights),
          cluster: box(sel.cluster),
          head: box(sel.head),
          title: box(sel.title),
          actions: box(sel.actions),
          headPaddingLeft: headRect ? parseFloat(getComputedStyle(document.querySelector(sel.head)).paddingLeft) : null,
          // "Is the control reachable" is a question only a hit test can answer, and it is the half
          // the owner could not see: the header's inner box spans the band with `pointer-events:auto`,
          // so before this step all three cluster buttons were covered by it.
          hits: buttons.map((b) => {
            const r = b.getBoundingClientRect();
            const el = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
            return el ? (el.closest("button") === b ? "self" : String(el.className || el.tagName).slice(0, 44)) : "none";
          }),
          buttonCount: buttons.length,
          titleClip: titleEl ? { scroll: titleEl.scrollWidth, client: titleEl.clientWidth } : null,
          pageOverflow: document.documentElement.scrollWidth > window.innerWidth,
        };
      }, {
        app: '[data-testid="app-root"]',
        lights: ".sim-traffic-lights",
        cluster: '[data-testid="topbar-cluster"]',
        clusterButtons: '[data-testid="topbar-cluster"] button',
        head: '[data-testid="session-head"]',
        title: '[data-testid="session-title"]',
        actions: '[data-testid="session-actions"]',
      });

      if (!m.collapsed) { push(`the nav did not collapse at ${size.label} — the pin press did nothing`); continue; }
      diagNote(`${theme} [D27/D28] ${size.label} raw geometry`, {
        collapsed: m.collapsed,
        cluster: m.cluster && [Math.round(m.cluster.left), Math.round(m.cluster.top), Math.round(m.cluster.right), Math.round(m.cluster.bottom)],
        head: m.head && [Math.round(m.head.left), Math.round(m.head.top), Math.round(m.head.right), Math.round(m.head.bottom)],
        title: m.title && [Math.round(m.title.left), Math.round(m.title.right)],
        lights: m.lights && [Math.round(m.lights.left), Math.round(m.lights.right)],
        headPaddingLeft: m.headPaddingLeft,
        buttonCount: m.buttonCount,
        hits: m.hits,
        pageOverflow: m.pageOverflow,
      });
      if (!m.lights) push(`the preview draws no traffic lights at ${size.label}, so the corner cannot be judged`);
      if (!m.cluster) push(`the collapsed tool cluster is missing at ${size.label}`);
      if (!m.title) { push(`a conversation at ${size.label} renders no title — there is nothing to place`); continue; }

      const lightsOverlap = overlap(m.title, m.lights);
      if (lightsOverlap > 0) {
        push(
          `the conversation title overlaps the macOS traffic lights at ${size.label} ` +
            `(title ${Math.round(m.title.left)}–${Math.round(m.title.right)}, lights ` +
            `${Math.round(m.lights.left)}–${Math.round(m.lights.right)}, ${Math.round(lightsOverlap)}px² shared) — D27`,
        );
      }
      const clusterOverlap = overlap(m.title, m.cluster);
      if (clusterOverlap > 0) {
        push(
          `the conversation title overlaps the collapsed tool cluster at ${size.label} ` +
            `(title ${Math.round(m.title.left)}–${Math.round(m.title.right)}, cluster ` +
            `${Math.round(m.cluster.left)}–${Math.round(m.cluster.right)}, ${Math.round(clusterOverlap)}px² shared) — D27`,
        );
      }
      if (m.title.left < COLLAPSED_HEAD.lightsRight) {
        push(
          `the title starts at ${m.title.left}px at ${size.label}, inside the traffic lights' ` +
            `recorded right edge (${COLLAPSED_HEAD.lightsRight}px) — D27`,
        );
      }
      if (m.headPaddingLeft === null) {
        push(`the collapsed header has no measurable left padding at ${size.label}`);
      } else if (m.headPaddingLeft < m.cluster.right + COLLAPSED_HEAD.gutter - 0.5) {
        push(
          `the collapsed header's left padding is ${m.headPaddingLeft}px at ${size.label}, but the ` +
            `cluster ends at ${Math.round(m.cluster.right)}px — the clearance must be the cluster's ` +
            `own right edge + the ${COLLAPSED_HEAD.gutter}px gutter (D27)`,
        );
      }
      if (m.buttonCount !== 3) {
        push(`the collapsed cluster has ${m.buttonCount} buttons at ${size.label}, expected 3 — D27`);
      }
      m.hits.forEach((hit, i) => {
        if (hit !== "self") {
          push(
            `the collapsed cluster's button ${i + 1} is not clickable at ${size.label}: a hit test at ` +
              `its centre lands on ${hit} — D27 (the header band covers the cluster)`,
          );
        }
      });
      if (!m.actions) {
        push(`the conversation's action group is missing at ${size.label} — D27`);
      } else {
        if (m.actions.right > m.head.right + 0.5) {
          push(`the action group runs past the header's right edge at ${size.label} (D27)`);
        }
        if (m.title.right > m.actions.left + 0.5) {
          push(
            `the title runs under the action group at ${size.label} (title right ` +
              `${Math.round(m.title.right)} > actions left ${Math.round(m.actions.left)}) — it has to ` +
              `ellipsise instead of overrunning (D27)`,
          );
        }
      }
      if (m.pageOverflow) push(`the page overflows horizontally while collapsed at ${size.label} — D27`);
      await page.screenshot({ path: path.join(OUT, `${theme}-15-${size.label}-collapsed.png`) });
    } finally {
      await ctx.close();
    }
  }

  // ── ①b D27 · the narrow case with a LONG title and the side panel open ─────────────────────
  // The owner's caveat ("窗口很窄时标题该截断就截断，不许溢出") is only testable with a title that
  // does not fit, on a column that has given the panel its share.
  {
    const longSession = {
      ...OVERLAY.SESSION,
      session_id: "pinned-long-title",
      title: "把这三份材料整理成一份可继续编辑的培训筹备说明并附上每一条结论的出处与证据链",
    };
    const { ctx, page } = await overlayContext(browser, theme, {
      sessions: [longSession],
      viewport: { width: 1100, height: 700 },
    });
    try {
      await page.click(OVERLAY.pin);
      const panelBtn = await page.$('[data-testid="session-action-panel"]');
      if (panelBtn) await panelBtn.click();
      await page.waitForTimeout(300);
      const m = await page.evaluate(() => {
        // Measured, not assumed (2026-09-30, 930 gate repair): this block used to dereference
        // whatever `querySelector` returned, so a page whose conversation column did not paint its
        // title threw `TypeError: … reading 'getBoundingClientRect'` and took the WHOLE harness down
        // with exit 2 — the failures below never got printed and the run said nothing about the
        // state it could not measure. A missing anchor is now a NAMED problem (and the missing
        // selectors are part of it), which keeps the gate red without hiding why.
        const box = (q) => {
          const node = document.querySelector(q);
          return node ? node.getBoundingClientRect() : null;
        };
        const el = document.querySelector('[data-testid="session-title"]');
        const r = el ? el.getBoundingClientRect() : null;
        const actions = box('[data-testid="session-actions"]');
        const col = box(".main-chat");
        const missing = [
          !el && '[data-testid="session-title"]',
          !actions && '[data-testid="session-actions"]',
          !col && ".main-chat",
        ].filter(Boolean);
        if (missing.length) return { missing };
        return {
          titleRight: r.right, actionsLeft: actions.left, colRight: col.right, colLeft: col.left,
          clipped: el.scrollWidth > el.clientWidth,
          leftInColumn: r.left - col.left,
          pageOverflow: document.documentElement.scrollWidth > window.innerWidth,
        };
      });
      if (m.missing) {
        push(
          "a long conversation title at 1100x700 with the panel open could not be measured — the " +
            `conversation band is not on screen (missing ${m.missing.join(", ")}) — D27`,
        );
      } else if (!m.clipped) {
        push(
          "a long conversation title at 1100x700 with the panel open is NOT ellipsised — either the " +
            "column got wider than the panel allows or the title refuses to shrink (D27)",
        );
      }
      if (!m.missing && m.titleRight > m.actionsLeft + 0.5) {
        push(`the long title overruns the action group at 1100x700 (${Math.round(m.titleRight)} > ${Math.round(m.actionsLeft)}) — D27`);
      }
      if (!m.missing && m.leftInColumn < COLLAPSED_HEAD.lightsRight) {
        push(`the long title still starts inside the traffic lights' zone (${Math.round(m.leftInColumn)}px) — D27`);
      }
      if (!m.missing && m.pageOverflow) push("the long-title narrow case overflows the page horizontally — D27");
      await page.screenshot({ path: path.join(OUT, `${theme}-15-longtitle-collapsed-panel.png`) });
    } finally {
      await ctx.close();
    }
  }

  // ── ② D28 · the composer's body, in a conversation and on the first screen ────────────────
  // ONE SET FOR BOTH (owner: "首屏与会话态用同一套"), so the two heights are compared to each other
  // as well as each being compared to the reference.
  const measureComposer = async (sessions) => {
    const { ctx, page } = await overlayContext(browser, theme, { sessions, d28ModelReady: true });
    try {
      return await page.evaluate(() => {
        const box = (q) => {
          const el = document.querySelector(q);
          if (!el) return null;
          const r = el.getBoundingClientRect();
          return { top: r.top, bottom: r.bottom, left: r.left, right: r.right, width: r.width, height: r.height };
        };
        const card = document.querySelector(".composer");
        const ta = document.querySelector(".composer textarea");
        const cs = getComputedStyle(ta);
        const lineHeight = parseFloat(cs.lineHeight);
        const padTop = parseFloat(cs.paddingTop), padBottom = parseFloat(cs.paddingBottom);
        const padLeft = parseFloat(cs.paddingLeft);
        return {
          card: box(".composer"),
          textarea: box(".composer textarea"),
          row: box('[data-testid="composer-row"]'),
          // Subtract only the new, directly hosted first-screen settings layer.
          // Actual card padding, gaps and borders remain part of this measurement.
          inputBodyHeight: card.getBoundingClientRect().height - (card.querySelector(':scope > [data-testid="composer-strip"]')?.getBoundingClientRect().height || 0),
          radius: parseFloat(getComputedStyle(card).borderTopLeftRadius),
          writingArea: ta.getBoundingClientRect().height - padTop - padBottom,
          lineHeight,
          placeholderInset: padLeft,
        };
      });
    } finally {
      await ctx.close();
    }
  };

  // Retain an explicit missing-model state alongside the configured-body geometry: the
  // guidance is visible, an unsent draft remains editable, and the pinned SID is unchanged.
  const missingModel = await overlayContext(browser, theme, { sessions: [OVERLAY.SESSION], d28ModelReady: false });
  try {
    const hint = missingModel.page.locator('[data-testid="composer-model-hint"]');
    if (!(await hint.isVisible()) || !(await hint.innerText()).includes("未连接模型")) push("the missing-model guidance is not readable (D28 prerequisite control)");
    const textarea = missingModel.page.locator(".composer textarea");
    const draft = "D28 缺模型时保留的未发送草稿";
    if (!(await textarea.isEditable())) push("the missing-model composer cannot keep an editable draft (D28 prerequisite control)");
    await textarea.fill(draft);
    if (await textarea.inputValue() !== draft) push("the missing-model composer lost its unsent draft (D28 prerequisite control)");
    if (await missingModel.page.locator('[data-testid="app-root"]').getAttribute("data-session") !== OVERLAY.SESSION.session_id) push("the missing-model control changed the pinned conversation (D28 prerequisite control)");
    await missingModel.page.screenshot({ path: path.join(OUT, `${theme}-15-d28-missing-model.png`) });
    // No send or configuration action: the existing pinned WebSocket rejects outbound traffic.
  } finally {
    await missingModel.ctx.close();
  }

  const conv = await measureComposer([OVERLAY.SESSION]);
  const first = await measureComposer([]);
  if (!conv.card || !conv.textarea || !conv.row) {
    push("the conversation composer could not be measured (card / textarea / row missing)");
  } else {
    const parity = COMPOSER_BODY.ratio * conv.card.width;
    if (conv.card.height < parity - COMPOSER_BODY.slackLow) {
      push(
        `the conversation composer is ${conv.card.height.toFixed(1)}px tall for a ${Math.round(conv.card.width)}px ` +
          `card — the reference's 134/800 ratio needs ${parity.toFixed(1)}px; this is the "窄而长" the owner ` +
          `reported (D28)`,
      );
    }
    if (conv.card.height > parity + COMPOSER_BODY.slackHigh) {
      push(
        `the conversation composer is ${conv.card.height.toFixed(1)}px tall, more than ${COMPOSER_BODY.slackHigh}px ` +
          `over the reference's ${parity.toFixed(1)}px body (D28)`,
      );
    }
    if (conv.writingArea < conv.lineHeight * 3 - 0.5) {
      push(
        `the composer's writing area is ${conv.writingArea.toFixed(1)}px = ` +
          `${(conv.writingArea / conv.lineHeight).toFixed(2)} lines, under the 3 the owner asked for (D28)`,
      );
    }
    if (conv.card.bottom - conv.row.bottom > COMPOSER_BODY.maxRowGap) {
      push(
        `the composer's toolbar row floats ${(conv.card.bottom - conv.row.bottom).toFixed(1)}px above the card's ` +
          `bottom — it has to sit AT the bottom (D28)`,
      );
    }
    if (Math.abs(conv.row.top - conv.textarea.bottom) > 1) {
      push(
        `the composer's toolbar row and its writing area are not adjacent ` +
          `(${(conv.row.top - conv.textarea.bottom).toFixed(1)}px apart) — D28`,
      );
    }
    if (conv.radius < COMPOSER_BODY.minRadius || conv.radius > COMPOSER_BODY.maxRadius) {
      push(
        `the composer's corner radius is ${conv.radius}px, outside the reference's ` +
          `${COMPOSER_BODY.minRadius}–${COMPOSER_BODY.maxRadius}px band (D28)`,
      );
    }
    if (conv.placeholderInset < COMPOSER_BODY.minPlaceholderInset) {
      push(
        `the composer's placeholder starts ${conv.placeholderInset}px in from the card's edge, under the ` +
          `reference's ${COMPOSER_BODY.minPlaceholderInset}px floor (D28)`,
      );
    }
  }
  if (!first.card) {
    push("the first screen's composer could not be measured");
  } else if (conv.card) {
    if (Math.abs(first.inputBodyHeight - conv.inputBodyHeight) > 1) {
      push(
        `the first screen's shared writing/action body is ${first.inputBodyHeight.toFixed(1)}px and a conversation's is ` +
          `${conv.inputBodyHeight.toFixed(1)}px — the owner asked for ONE set (D28)`,
      );
    }
    if (first.inputBodyHeight < conv.inputBodyHeight - 1) {
      push(`the first screen's composer went backwards (${first.inputBodyHeight.toFixed(1)}px, D28)`);
    }
  }

  return problems;
}

// D6 rev: the side panel is a tab workspace, not a permanent stack of sections.
async function checkPanelStructure(page, theme, problems) {
  const seen = async (sel) => page.locator(sel).first().isVisible().catch(() => false);

  // The panel is asserted CLOSED on the first paint by checkFirstScreen, so opening it here is
  // just "get it open": click the toggle only while it is actually shut (a click on an open panel
  // would close it and the run would report a misleading "did not open").
  const alreadyOpen = await seen(PANEL.rail);
  // Step 12 (D22): the toggle is no longer in the top strip (it moved into the conversation
  // header, which this empty-session page does not render), so the panel is reached with the
  // keyboard here. That is also an assertion: the panel must stay reachable with no conversation.
  if (!alreadyOpen) await toggleRailByKeyboard(page);
  await page.waitForTimeout(600);
  if (!(await seen(PANEL.rail))) {
    problems.push(`${theme}: the side panel could not be opened from an empty conversation (⌘⇧B, D22)`);
    return;
  }
  if (!(await seen(PANEL.tabbar))) problems.push(`${theme}: the side panel has no tab strip (D6 rev)`);
  // D14: an opened panel HAS content. The default is the section stack (概览 over 成果); the old
  // "还没有打开任何视图，用 + 选择…" panel is a finding, not a neutral state.
  if (await seen(PANEL.retiredNoTabs)) {
    problems.push(`${theme}: the panel still opens on "no views open" (D14)`);
  }
  // Empty tasks open the shared viewer on its tool doors. Results are an explicit face.
  if (!(await seen(PANEL.doors))) problems.push(`${theme}: the empty task viewer does not open on its tool doors`);
  if (!(await clickIfPresent(page, '[data-testid="rail-door-artifacts"]')) || !(await waitVisible(page, PANEL.viewArtifacts))) {
    problems.push(`${theme}: the task-files door does not open its actual results list`);
  }
  const faceRows = await page.locator(PANEL.artifactRow).count();
  if (faceRows !== PANEL.pinnedArtifacts) {
    problems.push(`${theme}: the 成果 face lists ${faceRows} rows, expected ${PANEL.pinnedArtifacts} (D14)`);
  }
  {
    // 17n: and the panel states NO status of its own. This is the keep-alive for the retired docked
    // head: 待审 / 运行中 / 产物 are the HUD's (checkHud asserts them there), and the element query
    // means a re-added row fails here however it is named.
    const retired = await page.locator(PANEL.retiredDock).count();
    if (retired) {
      problems.push(`${theme}: the panel still carries ${retired} docked status element(s) — state is the HUD's, not the rail's (17n)`);
    }
    // …and the face it opened on is not a fold stack. (The strip's ☰ / `+` are popup buttons and
    // carry [aria-expanded] by ARIA's rules; folds inside LONG content — a file tree, a log — are
    // legitimate and are not what this counts, so the tab strip is excluded explicitly.)
    const disclosureState = await page
      .locator(`${PANEL.rail} [aria-expanded]`)
      .evaluateAll((els) => {
        const fileMenu = (el) => el.matches('button[aria-haspopup="menu"][data-testid^="artifact-menu-"]') && !!el.closest(".artifact-item");
        const menus = els.filter(fileMenu);
        return {
          fileMenus: menus.length,
          invalidMenus: menus.filter(el => el.getAttribute("aria-expanded") !== "false" || !(el.getAttribute("aria-label") || "").trim() || !(el.getAttribute("title") || "").trim()).length,
          folds: els.filter(el => !el.closest(".rail-tabbar") && !fileMenu(el)).length,
        };
      });
    if (disclosureState.fileMenus !== PANEL.pinnedArtifacts || disclosureState.invalidMenus) {
      problems.push(`${theme}: task-file rows do not retain exactly ${PANEL.pinnedArtifacts} named, initially closed file menus`);
    }
    const folds = disclosureState.folds;
    if (folds) {
      problems.push(`${theme}: the panel's default view carries ${folds} disclosure control(s) — it opens on a face, not on a fold stack (17n)`);
    }
  }
  // Every control in the strip must be nameable — the owner's complaint was a bare, unlabelled
  // icon; a name in the aria-label AND a Chinese title is the fix.
  for (const [sel, label] of [
    [PANEL.viewList, "视图列表"],
    [PANEL.tabAddView, "新建视图"],
    [PANEL.maximizeToggle, "最大化查看区"],
    [PANEL.closePanel, "收起查看区"],
  ]) {
    const button = page.locator(sel).first();
    if (!(await button.isVisible().catch(() => false))) {
      problems.push(`${theme}: the panel strip is missing its ${label} button (D14)`);
      continue;
    }
    if (!(await button.getAttribute("aria-label").catch(() => null))) problems.push(`${theme}: the ${label} button has no aria-label`);
    if (!(await button.getAttribute("title").catch(() => null))) problems.push(`${theme}: the ${label} button has no title`);
  }
  // Step 12 (D23): the two-stop width switch is RETIRED. Its absence is a finding in its own
  // right — it is the control the owner called out as the wrong idea — and the drag / maximize
  // that replaced it get their own section (`checkRailWidthAndMaximize`), where the panel is
  // reached the way a user reaches it.
  if (await seen(PANEL.retiredWidthToggle)) {
    problems.push(`${theme}: the two-stop width switch is still in the strip (D23 — the width belongs to the user)`);
  }
  if (!(await seen(PANEL.resizeHandle))) {
    problems.push(`${theme}: the panel has no drag handle at its left edge (D23)`);
  }
  // D13: the 成果 tab wears the produced-file count the topbar used to carry, and that number is
  // the SAME list the view renders — checked against the pinned artifacts response (3 rows).
  // The label and its number are two inline nodes (the gap between them is a CSS margin), so the
  // comparison drops whitespace instead of pinning one rendering of it.
  const tabText = ((await page.locator(PANEL.tabArtifacts).first().innerText().catch(() => "")) || "").replace(/\s+/g, "");
  const countText = (await page.locator(PANEL.tabArtifactsCount).first().innerText().catch(() => "")) || "";
  const rows = await page.locator(PANEL.artifactRow).count();
  if (countText !== "") problems.push(`${theme}: the shared viewer tab repeats a result count (${JSON.stringify(countText)})`);
  if (tabText !== "任务文件") {
    problems.push(`${theme}: the task-files tab reads ${JSON.stringify(tabText)}, expected its current conversation scope`);
  }
  if (rows !== PANEL.pinnedArtifacts) {
    problems.push(`${theme}: 成果 lists ${rows} rows, expected ${PANEL.pinnedArtifacts} — the count must match the list`);
  }
  // The retired rail was a permanent Space section: it must not be standing in the default view.
  if (await seen(PANEL.spaceSection)) {
    problems.push(`${theme}: 空间 is still a permanent rail section (D6 rev)`);
  }
  await page.screenshot({ path: path.join(OUT, `${theme}-01c-panel-artifacts.png`) });

  // 17n: close the last face and the panel must offer DOORS — a visible, clickable entrance per
  // face. This is the half of the 17m audit's "0 visible entrances" finding that belongs to the
  // panel (the tray half is the owner's open question), so it is asserted as behaviour: the doors
  // exist, one of them is clickable, and clicking it opens the face it names.
  if (await clickIfPresent(page, '[data-testid="rail-tab-close-artifacts"]')) {
    await page.waitForTimeout(400);
    if (!(await seen(PANEL.doors))) {
      problems.push(`${theme}: closing the last face left no doors — the panel became a blank room (17n)`);
    } else {
      const doorCount = await page.locator(`${PANEL.doors} button`).count();
      if (doorCount < 2) {
        problems.push(`${theme}: the empty panel offers ${doorCount} door(s) — every face needs one (17n)`);
      }
      await page.screenshot({ path: path.join(OUT, `${theme}-01c2-panel-doors.png`) });
      if (!(await clickIfPresent(page, PANEL.doorFiles))) {
        problems.push(`${theme}: the 文件 door is not clickable (17n)`);
      } else {
        await page.waitForTimeout(600);
        if (!(await seen(PANEL.viewFiles))) problems.push(`${theme}: the 文件 door did not open the 文件 face (17n)`);
        if (!(await seen(PANEL.tabFiles))) problems.push(`${theme}: the 文件 door did not give the face a tab (17n)`);
        await page.screenshot({ path: path.join(OUT, `${theme}-01c3-door-files.png`) });
      }
    }
  } else {
    problems.push(`${theme}: the 成果 face has no close button — the panel cannot reach its empty state (17n)`);
  }
  // …and the panel STILL states nothing, with a face open or with none (17n).
  if (await seen(PANEL.retiredDock)) {
    problems.push(`${theme}: a status row came back into the panel (17n)`);
  }

  // The `+` menu lists every view the panel can open.
  if (await clickIfPresent(page, '[data-testid="rail-add-view"]')) {
    const menu = page.locator('[data-testid="rail-add-menu"]');
    if (!(await menu.first().isVisible().catch(() => false))) {
      problems.push(`${theme}: the + menu did not open`);
    } else {
      const menuText = (await menu.innerText().catch(() => "")) || "";
      for (const label of ["任务文件", "文件", "判断", "计划", "终端", "浏览器", "审查"]) {
        if (!menuText.includes(label)) problems.push(`${theme}: the + menu is missing ${label}`);
      }
      await page.screenshot({ path: path.join(OUT, `${theme}-01d-add-view.png`) });
    }
  } else {
    problems.push(`${theme}: the panel has no + menu`);
  }

  // 文件 is the second real view: the space scope plus the space's own tree.
  if (await clickIfPresent(page, '[data-testid="rail-add-files"]')) {
    if (!(await seen(PANEL.viewFiles))) problems.push(`${theme}: 文件 renders nothing`);
    if (!(await seen(PANEL.tree))) problems.push(`${theme}: 文件 has no file tree`);
    if (!(await seen(PANEL.spaceSection))) problems.push(`${theme}: 文件 does not show the space scope`);
    await page.screenshot({ path: path.join(OUT, `${theme}-01e-panel-files.png`) });
  } else {
    problems.push(`${theme}: could not open the 文件 view from +`);
  }

  // 终端 (step 18, D32) is measured by its OWN section (`checkTerminalTab`), which runs the tab in
  // both of its real states: this browser window (no pty → the honest admission) and a window with
  // the harness seam (the real emulator against an injected shell). It is not left out of the `+`
  // menu coverage above, where all seven labels are asserted.

  // 浏览器 (step 17, D31) is NO LONGER a placeholder: it shows the live state of the browser this
  // product really runs (`/v1/browser/state`, driven by the agent's browser_open_url). The state is
  // pinned to an OPEN session so the assertions are about rendering, not about whether this machine
  // happened to browse: the real endpoint is exercised by the journey gate and by the API itself.
  // The screenshot is a 1×1 PNG data URL — enough to prove the frame renders what the state carries.
  await page.route("**/v1/browser/state", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(BROWSER_OPEN_FIXTURE) }),
  );
  await clickIfPresent(page, '[data-testid="rail-add-view"]');
  if (await clickIfPresent(page, '[data-testid="rail-add-browser"]')) {
    if (!(await seen('[data-testid="browser-view"]'))) {
      problems.push(`${theme}: 浏览器 renders no view`);
    }
    if (await seen('[data-testid="rail-view-placeholder-browser"]')) {
      problems.push(`${theme}: 浏览器 is still the "待接入" placeholder (D31 wired it)`);
    }
    const status = (await page.locator('[data-testid="browser-status"]').first().innerText().catch(() => "")) || "";
    if (!status.includes("浏览中")) problems.push(`${theme}: 浏览器 does not report the open state (status=${JSON.stringify(status)})`);
    const url = (await page.locator('[data-testid="browser-url"]').first().innerText().catch(() => "")) || "";
    if (!url.includes("example.com/pricing")) {
      problems.push(`${theme}: 浏览器 does not show the live URL (got ${JSON.stringify(url)})`);
    }
    if ((await page.locator('[data-testid="browser-shot"]').count()) !== 1) {
      problems.push(`${theme}: 浏览器 does not render the live screenshot`);
    }
    // The system-browser row must state which channel this window really has. In this harness that
    // is the plain-browser one (window.open), and the copy must say so rather than promise an app
    // launch the desktop shell cannot perform (it ships no opener plugin).
    const channel = (await page.locator('[data-testid="browser-channel"]').first().innerText().catch(() => "")) || "";
    if (!channel.includes("标签页")) {
      problems.push(`${theme}: 浏览器 does not name its real system-open channel (got ${JSON.stringify(channel)})`);
    }
    // A bad address must be REFUSED in the UI, not handed to the OS.
    // Guarded, because on a frontend without this view the field does not exist: an unguarded fill
    // waits 30s and turns the whole run into HARNESS FAIL, which reports nothing. A missing field is
    // a finding; a crash is not evidence.
    const address = page.locator('[data-testid="browser-address"]').first();
    if (!(await address.isVisible().catch(() => false))) {
      problems.push(`${theme}: 浏览器 has no address field for the system-browser hand-off`);
    } else {
      await address.fill("javascript:alert(1)");
      await clickIfPresent(page, '[data-testid="browser-open-external"]');
      await page.waitForTimeout(150);
      if (!(await seen('[data-testid="browser-address-error"]'))) {
        problems.push(`${theme}: 浏览器 accepted a non-http(s) address`);
      }
    }
  } else {
    problems.push(`${theme}: 浏览器 is missing from the + menu`);
  }
  await page.unroute("**/v1/browser/state");
  // Leave the panel closed again so the KDNA-panel steps below see the plain session screen.
  if (await seen(PANEL.rail)) {
    await toggleRailByKeyboard(page);
    await page.waitForTimeout(300);
  }
}

// ── Step 16 (D29/D30) + step 17's entry door: ⌘N, the notification menu, the update centre ───
//
// WHY ONE SECTION: the three things land on each other. The notification menu's second row is the
// only door to the update centre; ⌘N is REQUIRED to work while that menu is open (the owner asked
// for it explicitly, and App.tsx announces NEW_TASK for exactly that case); and the update centre's
// whole reason to exist is that it keeps four update outcomes apart instead of printing 已是最新 for
// a check that never ran. Measured separately, none of the three would show the interaction.
//
// Nothing below is a stub of the product. The browser-shell half drives the REAL page (a vite
// window genuinely has no updater); the three injected outcomes drive the documented
// `__KDNAWORK_UPDATER__` seam in src/updates.ts — the same narrow bridge the unit tests use, so the
// gate proves the RENDERING of each verdict without pretending to be the Tauri shell.
const UPDATER_FIXTURE = {
  version: "0.1.2",
  date: null,
  body: null,
  channel: "stable",
  feed_url: "https://example.invalid/kdna-work/latest.json",
};

// ── 阶段 17m（Owner 2026-09-21）：右上角概览浮层 ─────────────────────────────────────────────
// Owner 的原话是"概览性的信息不应该放在折叠的窗口里"，参照的是 Codex 右上角那块。这一节验的是
// 那个判断换来的东西，四条，全是可测的：
//   ① 关着的时候桌面**逐项不变**：浮层是 absolute，开关它不改任何布局（拿 .main-chat 的
//      boundingBox 与停靠栏宽度前后对比，差一像素就是问题）；
//   ② 打开后六个事实**不用点任何折叠、不用开任何 tab**就能读到（设计 §5.1 的原列表）；
//   ③ 卡里没有折叠（`[aria-expanded]` 计数为 0）、没有编辑控件（input/textarea/select 为 0）——
//      它是事实层，不是第二个设置面板；
//   ④ 两个控件独立：开着浮层照样能开关停靠栏、切 tab，浮层不因为停靠栏变化而消失。
// 两个主题都跑，两态各截一张图。
// 17q — 本地档 (the local tier): the offer is made *about this machine*, so the scan covers
// both states a user can land in, in both themes:
//   (a) it fits — the readings are on screen with the command each came from, and the
//       sentence above the button says how much disk the download takes;
//   (b) it does not fit — the screen says so and there is NO download affordance at all.
// State (b) is forged *in the page* from the real payload (the backend for the scan runs on
// this machine, whose disk does fit): the response is intercepted, not the judgment, and the
// assertion is about what the screen does with a "cannot fit" verdict.
async function checkLocalTier(browser, theme) {
  const problems = [];
  const push = (m) => problems.push(`${theme} [local-tier]: ${m}`);
  const { ctx, page } = await overlayContext(browser, theme, { sessions: [] });
  const statusWitnesses = [];
  const fixtureIssues = [];
  let refusedLocalWrites = 0;
  // The owned keyless scope deliberately does not discover or run Ollama. ModelPane's visual
  // offer requires detection readiness; pin only these two booleans on each real GET status.
  // This route survives both UI entries (fit and no-fit); it neither installs nor uses a model.
  await page.route("**/v1/local-setup/**", async (route) => {
    if (route.request().method() !== "GET") {
      refusedLocalWrites++;
      await route.abort("blockedbyclient");
      return;
    }
    if (new URL(route.request().url()).pathname !== "/v1/local-setup/status") {
      await route.continue();
      return;
    }
    try {
      const response = await route.fetch();
      if (response.status() !== 200) throw new Error("status HTTP failure");
      const body = await response.json();
      if (body.ok !== true || typeof body.binary !== "boolean" || typeof body.server_alive !== "boolean") throw new Error("status detection shape failure");
      const payload = { ...body, binary: true, server_alive: true };
      const same = (key) => JSON.stringify(payload[key]) === JSON.stringify(body[key]);
      const unchanged = Object.keys(body).filter((key) => key !== "binary" && key !== "server_alive").every(same);
      const witness = { ok: body.ok === true, binary_present: body.binary === true, server_alive: body.server_alive === true,
        hardware_unchanged: same("hardware"), tiers_unchanged: same("tiers"), other_fields_unchanged: unchanged };
      statusWitnesses.push(witness);
      if (!unchanged) throw new Error("status non-detection fields changed");
      await route.fulfill({ response, json: payload });
    } catch {
      fixtureIssues.push("the read-only detection fixture could not preserve a successful real status payload");
      await route.abort("failed");
    }
  });
  try {
    // 判据改动登记（B3，2026-09-21）: 输入固定，等价形态。
    //
    // 这张卡给的是一句**关于这台机器**的判决（空闲磁盘 vs 模型 1.9 GB + 4 GB 余量）。第一版
    // 让它直接继承本机的判决，于是同一棵树在本机磁盘掉到 99% 时会红——红的不是屏幕，是
    // "这台机器今天装得下"。所以这里只把**判决**钉住（fits=true），读数仍然来自真实载荷
    // （`data-gb` 与产生它的命令照旧断言）。代价：不再顺带证明"本机今天确实会判 fits"——
    // 那是 17q 自己的证据与本机读数的职责。补偿：第二个状态（no-fit）依旧从真实载荷伪造，
    // 两个状态都还是必扫步骤。
    await page.evaluate(() => {
      const original = window.fetch.bind(window);
      window.fetch = async (input, init) => {
        const url = typeof input === "string" ? input : (input && input.url) || "";
        const response = await original(input, init);
        if (!url.includes("/v1/local-setup/status")) return response;
        const body = await response.json();
        const rec = body.recommendation || {};
        const json = (payload) =>
          new Response(JSON.stringify(payload), {
            status: 200,
            headers: { "content-type": "application/json" },
          });
        if (rec.fits) return json(body);
        const smallest = (body.tiers || []).find((t) => t && t.quant) || {};
        const size = Number(smallest.size_gb || 1.9);
        return json({
          ...body,
          recommendation: {
            ...rec,
            fits: true,
            code: "fits",
            model: smallest.model || rec.model || "llama3.2:3b",
            quant: smallest.quant || rec.quant || "q4_K_M",
            expected_gb: String(size),
            disk_needed_gb: String(size + 4),
            honest_path: null,
            next_step: null,
            reason:
              rec.reason ||
              "pinned fit verdict for this gate; the readings still come from this machine",
          },
        });
      };
    });
    const openLocal = async () => {
      await page.evaluate(() => window.dispatchEvent(new Event("coworker:open-onboarding")));
      await page.locator('[data-testid="ob-local-run"]').first().click({ timeout: 10000 });
      await page.waitForSelector('[data-testid="local-model-pane"]', { state: "visible", timeout: 20000 });
    };

    // ── (a) this machine, and what the download takes ──────────────────────────────────
    await openLocal();
    const ram = await page.locator('[data-testid="local-hw-ram"]').first().getAttribute("data-gb");
    if (!ram || ram === "?" || Number.isNaN(Number(ram))) {
      push(`the offer does not name this machine's RAM (data-gb=${JSON.stringify(ram)})`);
    }
    const disk = await page.locator('[data-testid="local-hw-disk"]').first().getAttribute("data-gb");
    if (!disk || disk === "?" || Number.isNaN(Number(disk))) {
      push(`the offer does not name the free disk (data-gb=${JSON.stringify(disk)})`);
    }
    const cmd = ((await page.locator('[data-testid="local-hw-ram-cmd"]').first().innerText().catch(() => "")) || "").trim();
    if (!/sysctl|meminfo|sysconf/i.test(cmd)) {
      push(`the RAM reading shows no command to re-run it (saw ${JSON.stringify(cmd)})`);
    }
    const estimate = page.locator('[data-testid="local-estimate"]').first();
    if (!(await waitVisible(page, '[data-testid="local-estimate"]'))) {
      push("a machine that fits shows no 'will use X GB' line before the download button");
    } else {
      const size = await estimate.getAttribute("data-size-gb");
      const head = await estimate.getAttribute("data-headroom-gb");
      if (!size || Number.isNaN(Number(size))) push(`the estimate names no size (data-size-gb=${JSON.stringify(size)})`);
      if (!head || Number.isNaN(Number(head))) push(`the estimate names no headroom (data-headroom-gb=${JSON.stringify(head)})`);
      if (!(await page.locator('[data-testid="local-pull"]').first().isVisible().catch(() => false))) {
        push("a machine that fits has no download button");
      }
    }
    // the license/source line is read from the registry — present, and honest when it is not
    const prov = page.locator('[data-testid="local-provenance"]').first();
    if (!(await waitVisible(page, '[data-testid="local-provenance"]'))) {
      push("the offer shows no license/source line");
    } else {
      const license = await prov.getAttribute("data-license");
      const verified = await prov.getAttribute("data-verified");
      if (!license) push("the license line is empty");
      if (verified !== "true" && verified !== "false") push(`the license line has no honest verified flag (${verified})`);
    }
    await page.screenshot({ path: path.join(OUT, `${theme}-17q-local-tier-fits.png`) });

    // ── (b) a machine that cannot take it: say so, and offer no install ────────────────
    await page.evaluate(() => {
      const original = window.fetch.bind(window);
      window.fetch = async (input, init) => {
        const url = typeof input === "string" ? input : (input && input.url) || "";
        const response = await original(input, init);
        if (!url.includes("/v1/local-setup/status")) return response;
        const body = await response.json();
        body.hardware = { ...body.hardware, disk_free_gb: 0.9 };
        body.recommendation = {
          fits: false,
          code: "disk_below_headroom",
          model: null,
          ram_gb: body.hardware.mem_total_gb,
          free_gb: 0.9,
          detail: "installing llama3.2:3b needs 1.9 GB + 4.0 GB headroom; only 0.9 GB is free",
          next_step: "这台机器建议直接连接你选择的模型服务商：本地档跑不动就不装。",
          honest_path: "cloud_provider",
        };
        return new Response(JSON.stringify(body), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      };
    });
    await page.locator('[data-testid="local-back"]').first().click();
    await page.locator('[data-testid="ob-local-run"]').first().click({ timeout: 10000 });
    if (!(await waitVisible(page, '[data-testid="local-no-fit"]'))) {
      push("a machine whose free disk is below the headroom is not told it cannot take the model");
    } else {
      const detail = ((await page.locator('[data-testid="local-no-fit-detail"]').first().innerText().catch(() => "")) || "").trim();
      if (!/headroom|余量/i.test(detail)) push(`the refusal does not name the reason (saw ${JSON.stringify(detail)})`);
      // The sentence a user reads must be ours and in their language, with the numbers coming
      // from the verdict — not English backend prose (the harness pins zh; this caught exactly
      // that on the first run).
      const sentence = ((await page.locator('[data-testid="local-no-fit-sentence"]').first().innerText().catch(() => "")) || "").trim();
      if (!/[\u4e00-\u9fff]/.test(sentence)) {
        push(`the refusal reason is not in the interface language (saw ${JSON.stringify(sentence)})`);
      }
      if (!/\d/.test(sentence)) push(`the refusal sentence carries no numbers (saw ${JSON.stringify(sentence)})`);
      const pullCount = await page.locator('[data-testid="local-pull"]').count();
      if (pullCount !== 0) push(`the honest path still renders ${pullCount} download button(s)`);
      if (!(await page.locator('[data-testid="local-honest-path"]').first().isVisible().catch(() => false))) {
        push("the honest path offers no way over to configure a cloud model provider");
      }
    }
    await page.screenshot({ path: path.join(OUT, `${theme}-17q-local-tier-no-fit.png`) });
  } catch (e) {
    push(`the local-tier scan did not run: ${String(e).slice(0, 200)}`);
  } finally {
    if (statusWitnesses.length < 2) push("both fit and no-fit UI entries must read the real status through the named detection fixture");
    if (refusedLocalWrites) push(`the read-only local-tier scan attempted ${refusedLocalWrites} forbidden write(s)`);
    for (const issue of fixtureIssues) push(issue);
    diagNote(`${theme} local-tier detection fixture`, { actual_status: statusWitnesses, refused_writes: refusedLocalWrites, model_execution: "NOT_RUN", installation: "NOT_RUN" });
    await ctx.close();
  }
  return problems;
}

// Project/person navigation, project home and cross-project team disclosure.
// The eight original intentions are inventoried in the external mapping.json. Sep24 moved team
// aggregation to Employees; Sep26–29 made the rail a person navigator and the project home a
// shared viewer. Retired inline tenure text and completion d/t are not current UI promises.
// Current role, assignment status, personal task scope and registered artifact count are each
// checked at their real doorway; task state is never substituted for assignment status.
// All three original employees, both project identities and the 2-person script bucket remain.
const PROJECTS_FIXTURE = {
  ok: true,
  readonly: true,
  include_archived: true,
  team_key: "domain",
  needs_you_total: 2,
  projects: [
    {
      id: "pf17a9fa0df44",
      title: "课程体系：六讲",
      goal: "设计课程体系并做 PPT",
      status: "active",
      scope: "project",
      workspace: "/tmp/kdna-ci-ws",
      coordinator_agent_id: "j-coord",
      coordinator_may_add_members: true,
      created_at: 1,
      updated_at: 2,
      archived_at: null,
      members: [
        { id: "j-coord", name: "课程负责人", tenure: "project", role: "coordinator",
          role_title: "项目负责人", domain: "编排", resident_ref: "", kind: "coordinator",
          icon: "", archived: false, status: "active", reports_to: "",
          progress: { done: 0, total: 0 }, artifacts: 0, conversation_writable: false },
        { id: "j-script", name: "讲稿员", tenure: "project", role: "script", role_title: "讲稿",
          domain: "课程讲稿", resident_ref: "", kind: "specialist", icon: "", archived: false,
          status: "active", reports_to: "", progress: { done: 1, total: 2 }, artifacts: 2,
          conversation_writable: false },
        { id: "j-script-b", name: "讲稿员B", tenure: "project", role: "script", role_title: "讲稿",
          domain: "课程讲稿", resident_ref: "", kind: "specialist", icon: "", archived: false,
          status: "active", reports_to: "", progress: { done: 0, total: 0 }, artifacts: 0,
          conversation_writable: false },
        { id: "j-design", name: "设计", tenure: "project", role: "design", role_title: "平面设计",
          domain: "平面设计", resident_ref: "r-design-lead", kind: "specialist", icon: "",
          archived: false, status: "queued", reports_to: "", progress: { done: 1, total: 1 },
          artifacts: 1, conversation_writable: false },
      ],
      archived_members: [],
      tasks: { queued: 1, running: 0, reported: 1, accepted: 1, rejected: 0 },
      artifacts: 3,
      needs_you: [
        { kind: "promotion-proposal", id: "pr-1", text: "平面设计在 3 个项目里出现过" },
        { kind: "promotion-proposal", id: "pr-2", text: "课程讲稿在 3 个项目里出现过" },
      ],
    },
    {
      id: "pf17a9fa0df45",
      title: "去年那期课程",
      goal: "",
      status: "archived",
      scope: "project",
      workspace: "/tmp/kdna-ci-ws-2025",
      coordinator_agent_id: "j-coord-old",
      coordinator_may_add_members: true,
      created_at: 1,
      updated_at: 1,
      archived_at: 9,
      members: [],
      archived_members: [
        { id: "j-coord-old", name: "去年课程负责人", tenure: "project", role: "coordinator",
          role_title: "项目负责人", domain: "编排", resident_ref: "", kind: "coordinator",
          icon: "", archived: true, status: "ended", reports_to: "",
          progress: { done: 0, total: 0 }, artifacts: 0, conversation_writable: false },
        { id: "j-design-old", name: "去年设计员", tenure: "project", role: "design",
          role_title: "平面设计", domain: "平面设计", resident_ref: "", kind: "specialist",
          icon: "", archived: true, status: "ended", reports_to: "",
          progress: { done: 0, total: 0 }, artifacts: 0, conversation_writable: false },
      ],
      tasks: {},
      artifacts: 0,
      needs_you: [],
    },
  ],
  residents: [
    { id: "r-design-lead", name: "设计负责人", role: "design", domain: "平面设计",
      archived: false, instances: 1, projects: ["pf17a9fa0df44"] },
  ],
  team: [
    // True overview semantics: the coordinator is counted; resident instances are excluded.
    // The original design bucket is represented by the archived independent designer instead.
    { key: "project:编排", tenure: "project", label: "编排", count: 2, archived: 1,
      domains: ["编排"], projects: ["pf17a9fa0df44", "pf17a9fa0df45"] },
    { key: "project:课程讲稿", tenure: "project", label: "课程讲稿", count: 2, archived: 0,
      domains: ["课程讲稿"], projects: ["pf17a9fa0df44"] },
    { key: "project:平面设计", tenure: "project", label: "平面设计", count: 1, archived: 1,
      domains: ["平面设计"], projects: ["pf17a9fa0df45"] },
  ],
};

const PROJECT_TASKS_FIXTURE = [
  { id: "t-script-accepted", title: "第一讲讲稿", status: "accepted", assignee: "j-script", role_id: "script", criteria: [], instructions: "沿原需求制作", runs: [] },
  { id: "t-script-queued", title: "第二讲讲稿", status: "queued", assignee: "j-script", role_id: "script", criteria: [], instructions: "沿原需求制作", runs: [] },
  { id: "t-design-reported", title: "课程封面", status: "reported", assignee: "j-design", role_id: "design", criteria: [], instructions: "沿原需求制作", runs: [] },
];

// Fixtures expose read-only member eligibility; opening a person must not create a conversation.
// A write request is rejected and recorded below, rather than fulfilled with an overview body.
function projectDetailFixture(row) {
  const active = row.id === "pf17a9fa0df44";
  return {
    ok: true, assistant_managed: false,
    project: {
      ...row, tasks: active ? PROJECT_TASKS_FIXTURE : [],
      roles: [
        { id: "coordinator", title: "项目负责人" },
        { id: "script", title: "讲稿" },
        { id: "design", title: "平面设计" },
      ],
      artifacts: active ? [
        { id: "pa-script-1", task_id: "t-script-accepted", path: "第一讲.md", kind: "text/markdown", produced_by: "j-script", sha256: "1".repeat(64) },
        { id: "pa-script-2", task_id: "t-script-accepted", path: "第一讲-提纲.md", kind: "text/markdown", produced_by: "j-script", sha256: "2".repeat(64) },
        { id: "pa-design-1", task_id: "t-design-reported", path: "封面说明.md", kind: "text/markdown", produced_by: "j-design", sha256: "3".repeat(64) },
      ] : [],
    },
    members: row.members, archived_members: row.archived_members,
    needs_you: row.needs_you, tasks: row.tasks, artifacts: row.artifacts,
  };
}

const PROJECTS = {
  navigation: '[data-testid="project-navigation"]',
  projectGroup: '[data-testid="project-navigation"] .project-nav-group',
  projectToggle: '[data-testid="project-navigation"] .project-nav-folder',
  owner: '[data-testid="project-owner-line"]',
  employee: '[data-testid="project-employee-line"]',
  script: '[data-testid="project-employee-line"][data-member-id="j-script"]',
  create: '[data-testid="project-navigation"] [data-testid="project-new"]',
  teamDisclosure: '[data-testid="employee-roster"] [data-testid="project-teams-summary"]',
  teams: '[data-testid="employee-roster"] [data-testid="project-teams-disclosure"]',
  history: '[data-testid="employee-roster"] [data-testid="project-history-disclosure"]',
  historyDisclosure: '[data-testid="employee-roster"] [data-testid="project-history-summary"]',
  historyList: '[data-testid="employee-roster"] [data-testid="project-history-list"]',
  historyProject: '[data-testid="employee-roster"] [data-testid="project-history-open"][data-project-id="pf17a9fa0df45"]',
  historicalDetail: '.project-home-root[data-project-id="pf17a9fa0df45"][data-read-only="true"]',
  historicalBack: '.project-home-root[data-project-id="pf17a9fa0df45"][data-read-only="true"] [data-testid="project-detail-back"]',
  band: '[data-testid="projects-band"]',
  needsYou: '[data-testid="projects-needs-you"]',
  includeArchived: '[data-testid="projects-include-archived"]',
  teamRow: '[data-testid="team-row"]',
  residentRow: '[data-testid="team-resident-row"]',
};

/** 「看得见」还要「点得到」：控件的中心点必须命中它自己（或它的后代）。 */
async function hitsItself(page, selector) {
  return page.evaluate((sel) => {
    const el = document.querySelector(sel);
    if (!el) return { ok: false, why: "not in the DOM" };
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) return { ok: false, why: `size ${Math.round(r.width)}x${Math.round(r.height)}` };
    const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
    if (!hit) return { ok: false, why: "nothing at that point" };
    return { ok: hit === el || el.contains(hit), why: `${hit.tagName}.${hit.className}` };
  }, selector);
}

async function checkProjectsBand(browser, theme) {
  const problems = [];
  const push = (m) => problems.push(`${theme} [projects]: ${m}`);
  const detailReads = new Set();
  const { ctx, page } = await overlayContext(browser, theme, { sessions: [OVERLAY.SESSION] });
  try {
    // Match both the overview and each detail to their real response shapes. Unknown paths and
    // writes fail the check; no test click may reach project/member mutation or execution.
    await page.route("**/v1/projects**", async (route) => {
      const request = route.request();
      const pathname = new URL(request.url()).pathname;
      if (request.method() !== "GET") {
        push(`read-only project navigation attempted ${request.method()} ${pathname}`);
        return route.abort();
      }
      const row = PROJECTS_FIXTURE.projects.find(p => pathname === `/v1/projects/${p.id}`);
      const body = pathname === "/v1/projects" ? PROJECTS_FIXTURE : row ? projectDetailFixture(row) : null;
      if (!body) {
        push(`project navigation requested an unpinned read ${pathname}`);
        return route.abort();
      }
      if (row) detailReads.add(row.id);
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
    });
    await page.route("**/v1/employees**", async (route) => {
      const request = route.request();
      const pathname = new URL(request.url()).pathname;
      if (request.method() !== "GET" || pathname !== "/v1/employees") {
        push(`team disclosure attempted an unpinned employee request ${request.method()} ${pathname}`);
        return route.abort();
      }
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({
        ok: true, readonly: true, count: 1,
        employees: [{ ...ROSTER_ROW_UNPINNED, id: "r-design-lead", name: "设计负责人",
          role: "design", role_title: "平面设计", domain: "平面设计",
          workspace: "/tmp/kdna-ci-ws", memory_namespace: "employee:r-design-lead" }],
      }) });
    });
    await reopen(page, { label: `${theme} projects and people` });
    const seen = async (selector) => page.locator(selector).first().isVisible().catch(() => false);
    const requireHit = async (selector, label) => {
      const hit = await hitsItself(page, selector);
      if (!hit.ok) push(`${label} is not clickable (elementFromPoint → ${hit.why})`);
    };

    if (!(await waitVisible(page, PROJECTS.navigation))) {
      push("the rail has no project/person navigation");
      await page.screenshot({ path: path.join(OUT, `${theme}-22a-projects-missing.png`) });
      return problems;
    }

    // ① Projects precede 会话 within the same scrolling rail. Pin a real session so the order
    // assertion cannot become vacuous merely because the recent/session section is missing.
    const order = await page.evaluate(([navigation, recent]) => {
      const a = document.querySelector(navigation), b = document.querySelector(recent);
      const scrollParent = (el) => {
        for (let parent = el?.parentElement; parent; parent = parent.parentElement) {
          if (/auto|scroll/.test(getComputedStyle(parent).overflowY)) return parent;
        }
        return null;
      };
      return { project: a ? Math.round(a.getBoundingClientRect().y) : null,
        session: b ? Math.round(b.getBoundingClientRect().y) : null,
        sameScroll: !!a && !!b && !!scrollParent(a) && scrollParent(a) === scrollParent(b) };
    }, [PROJECTS.navigation, '[data-testid="recent-header"]']);
    if (order.project === null || order.session === null) push("project/session order is not measurable");
    else if (order.project > order.session) push(`projects sit BELOW 会话 (${order.project} > ${order.session})`);
    if (!order.sameScroll) push("projects and sessions do not share the rail's scroll area");

    // ② Default filtering and person hierarchy: one current project, one lead, THREE employees.
    const activeRows = await page.locator(PROJECTS.projectGroup).count();
    if (activeRows !== 1) push(`expected 1 active project by default, saw ${activeRows}`);
    const activeTitles = (await page.locator(PROJECTS.projectToggle).allTextContents()).map(t => t.trim());
    if (JSON.stringify(activeTitles) !== JSON.stringify(["课程体系：六讲"])) push(`default project identities are ${JSON.stringify(activeTitles)}`);
    // DESIGN-JUDGMENTS §1 keeps only creation beside the sidebar's project heading.
    // Historical projects are read through the separate low-frequency Employees surface.
    if (await page.locator(PROJECTS.create).count() !== 1 ||
        await page.locator(PROJECTS.create).evaluate(el => el.parentElement?.querySelectorAll("button").length) !== 1) push("the project heading does not contain exactly its one creation button");
    if (await page.locator(PROJECTS.owner).count() !== 1) push("the expanded current project does not show exactly one coordinator");
    if (await page.locator(PROJECTS.owner).first().getAttribute("data-owner-id") !== "j-coord") push("the coordinator row belongs to another person");
    if ((await page.locator(PROJECTS.owner).first().innerText()).trim() !== "课程负责人") push("the coordinator row repeats an identity or loses the name");
    const memberCount = await page.locator(PROJECTS.employee).count();
    if (memberCount !== 3) push(`the expanded project lists ${memberCount} employees, expected 3 plus its coordinator`);
    const memberRows = await page.locator(PROJECTS.employee).evaluateAll(rows => rows.map(row => ({
      id: row.getAttribute("data-member-id"), text: row.textContent?.trim() || "",
      role: row.querySelector('[data-testid="project-employee-role"]')?.textContent ?? "",
      instance: row.getAttribute("data-resident-instance"),
    })));
    const expectedMembers = [
      ["j-script", "讲稿员 · 讲稿", " · 讲稿", "0"],
      ["j-script-b", "讲稿员B · 讲稿", " · 讲稿", "0"],
      ["j-design", "设计 · 平面设计", " · 平面设计", "1"],
    ];
    for (const [id, text, role, instance] of expectedMembers) {
      const row = memberRows.find(r => r.id === id);
      if (!row || row.text !== text || row.role !== role || row.instance !== instance) push(`person ${id} has incorrect name/role/resident-reference metadata: ${JSON.stringify(row)}`);
    }
    if (await page.locator(`${PROJECTS.navigation} [data-testid="project-member-row"]`).count()) push("the retired inline member-card layout returned to project navigation");
    if (await page.locator(`${PROJECTS.navigation} [data-testid="project-employee-tenure"]`).count()) push("the navigation restored retired tenure text");

    // ④ Every real doorway must hit itself. Folding changes presentation, never the work object.
    for (const [selector, label] of [
      [PROJECTS.projectToggle, "project folder"], [PROJECTS.create, "create project"],
      [PROJECTS.owner, "coordinator"], [PROJECTS.script, "script employee"],
    ]) await requireHit(selector, label);
    const rootBeforeFold = await page.locator('[data-testid="app-root"]').evaluate(el => ({ surface: el.dataset.surface, session: el.dataset.session }));
    if (await page.locator(PROJECTS.projectToggle).first().getAttribute("aria-expanded") !== "true") push("project folders are not expanded by default");
    await page.locator(PROJECTS.projectToggle).first().click();
    if (await page.locator(PROJECTS.owner).count() !== 0 || await page.locator(PROJECTS.employee).count() !== 0) push("collapsing the project leaves person rows visible");
    await page.locator(PROJECTS.projectToggle).first().click();
    if (await page.locator(PROJECTS.owner).count() !== 1 || await page.locator(PROJECTS.employee).count() !== 3) push("expanding the project did not restore its coordinator and all 3 employees");
    const rootAfterFold = await page.locator('[data-testid="app-root"]').evaluate(el => ({ surface: el.dataset.surface, session: el.dataset.session }));
    if (JSON.stringify(rootBeforeFold) !== JSON.stringify(rootAfterFold)) push("folding the project changed the active work object");
    await page.screenshot({ path: path.join(OUT, `${theme}-22a-projects-current.png`) });

    // ⑤ Role and artifact intent follow the exact employee. Current personal task counts are
    // checked as their OWN contract, not relabelled as the retired 1/2 completion ratio.
    const scriptsListed = memberRows.filter(row => row.role === " · 讲稿").length;
    if (scriptsListed !== 2) push(`navigation lists ${scriptsListed} script employees, expected 2`);
    await page.locator(PROJECTS.script).click();
    if (!(await waitVisible(page, '[data-testid="employee-surface"][data-member-id="j-script"]'))) push("the script doorway did not open that exact employee stream");
    if (await page.locator('[data-testid="app-root"]').getAttribute("data-surface") !== "session") push("employee navigation did not reuse the session surface");
    if (await page.locator(`${PROJECTS.navigation} [aria-current="page"]`).count() !== 1 || await page.locator(PROJECTS.script).getAttribute("aria-current") !== "page") push("navigation selection does not identify the visible employee exclusively");
    if (!(await seen('[data-testid="employee-panel"]'))) {
      await requireHit('[data-testid="hud-toggle"]', "employee overview");
      await page.locator('[data-testid="hud-toggle"]').click();
    }
    if (!(await waitVisible(page, '[data-testid="employee-panel"]'))) push("the employee overview is unreachable");
    const ownTasks = page.locator('[data-testid="rail-own-tasks"] button');
    if (await ownTasks.count() !== 2) push(`the script employee has ${await ownTasks.count()} visible task rows, expected 2`);
    for (const [id, title, state] of [["t-script-accepted", "第一讲讲稿", "已完成"], ["t-script-queued", "第二讲讲稿", "待开始"]]) {
      const taskText = (await page.locator(`[data-testid="own-task-${id}"]`).innerText().catch(() => "")).replace(/\s+/g, " ").trim();
      if (taskText !== `${title} ${state}`) push(`personal task ${id} reads ${JSON.stringify(taskText)}`);
    }
    if (await page.locator('[data-testid="own-task-t-design-reported"]').count()) push("another employee's task leaked into the script employee's overview");
    const currentProgress = (await page.locator('[data-testid="employee-panel-project-progress"]').innerText().catch(() => "")).trim();
    if (currentProgress !== "共 2 件 · 0 在做 · 0 待你验收 · 1 未开始") push(`personal current-task summary reads ${JSON.stringify(currentProgress)}`);
    const artifactCard = page.locator('[data-testid="employee-panel-card-artifacts"]');
    if (await artifactCard.getAttribute("data-artifacts") !== "2" || (await page.locator('[data-testid="rail-door-artifacts-count"]').innerText().catch(() => "")).trim() !== "2") push("the script employee's registered-artifact count is not visibly 2");
    await requireHit('[data-testid="rail-door-artifacts"]', "personal artifacts");
    await page.screenshot({ path: path.join(OUT, `${theme}-22b-project-employee.png`) });

    // ③ + ⑤ Assignment status and per-project needs live on the real project home. Open its
    // coordinator first, then the existing project-home door; no API or synthetic navigation.
    await page.locator(PROJECTS.owner).click();
    if (!(await waitVisible(page, '[data-testid="employee-surface"][data-member-id="j-coord"]'))) push("the coordinator doorway did not open that exact employee");
    if (await page.locator(`${PROJECTS.navigation} [aria-current="page"]`).count() !== 1 || await page.locator(PROJECTS.owner).getAttribute("aria-current") !== "page") push("coordinator navigation selection is incorrect");
    await requireHit('[data-testid="project-home-open"]', "project home");
    await page.locator('[data-testid="project-home-open"]').click();
    if (!(await waitVisible(page, '[data-testid="project-home-overview"]'))) push("the coordinator's project home did not open");
    // PageShell portals the title and needs-you trail beside the scrolling body.
    // Read only the one visible project's own header, never another retained page.
    const projectHomes = page.locator('.project-home-root:visible');
    const projectHomeCount = await projectHomes.count();
    if (projectHomeCount !== 1) push(`the project home has ${projectHomeCount} visible roots, expected 1`);
    else {
      if (await projectHomes.first().getAttribute("data-project-id") !== "pf17a9fa0df44") push("the current project home belongs to another project");
      const projectChrome = projectHomes.first().locator(':scope > .project-home-shell > .page-drag-strip:visible');
      const projectChromeCount = await projectChrome.count();
      if (projectChromeCount !== 1) push(`the project home has ${projectChromeCount} visible headers, expected 1`);
      else {
        const projectTitles = projectChrome.locator('.page-title:visible');
        const projectTitleCount = await projectTitles.count();
        if (projectTitleCount !== 1) push(`the project home header has ${projectTitleCount} visible titles, expected 1`);
        else {
          const projectTitle = (await projectTitles.innerText()).trim();
          if (projectTitle !== "课程体系：六讲") push(`the project home title is ${JSON.stringify(projectTitle)}`);
          const namedTitle = projectChrome.getByRole("heading", { level: 1, name: "课程体系：六讲", exact: true });
          if (await namedTitle.count() !== 1 || !(await namedTitle.isVisible())) push("the project home title has no unique visible heading named exactly 课程体系：六讲");
        }
        const projectNeeds = projectChrome.locator('.project-needs-you:visible');
        if (await projectNeeds.count() !== 1 || (await projectNeeds.innerText()).trim() !== "需要你 2 件") push("the project home lost its exact 2-item needs-you count");
      }
    }
    if (await page.locator('[data-testid="project-home-overview"] .project-home-needs > li').count() !== 2) push("the project home does not list both original needs-you items");
    await page.screenshot({ path: path.join(OUT, `${theme}-22bb-project-home.png`) });
    await page.locator('[data-testid="project-detail"]').getByRole("button", { name: "团队分工", exact: true }).click();
    if (!(await waitVisible(page, '[data-testid="project-home-team"]'))) push("the project-home team section is unreachable");
    const assignmentRows = await page.locator('[data-testid="project-home-team"] .project-home-member').evaluateAll(rows => rows.map(row => ({
      name: row.querySelector("strong")?.textContent?.trim() || "",
      status: row.querySelector(":scope > .project-detail-muted")?.textContent?.trim() || "",
    })));
    if (assignmentRows.length !== 4) push(`the project-home team lists ${assignmentRows.length} people, expected 1 coordinator + 3 employees`);
    for (const [name, status] of [["课程负责人", "在岗"], ["讲稿员", "在岗"], ["讲稿员B", "在岗"], ["设计", "排队"]]) {
      if (!assignmentRows.some(row => row.name === name && row.status === status)) push(`the project-home assignment status for ${name} is not ${status}`);
    }

    // ⑥ Aggregation is now under Employees > 项目团队. The read-only disclosure supplies the
    // same overview payload, and its script bucket is compared to the two live navigation rows.
    await page.locator(RAIL.employeesRow).scrollIntoViewIfNeeded().catch(() => {});
    await requireHit(RAIL.employeesRow, "Employees/team entry");
    await page.locator(RAIL.employeesRow).click();
    if (!(await waitVisible(page, '[data-testid="employee-roster"]')) || await page.locator('[data-testid="app-root"]').getAttribute("data-surface") !== "employees") push("the team entry did not land on Employees");
    const teamDisclosure = page.locator(PROJECTS.teamDisclosure).filter({ hasText: /^项目团队$/ });
    if (await teamDisclosure.count() !== 1) push("Employees does not have exactly one 项目团队 disclosure");
    if (await page.locator(PROJECTS.teams).getAttribute("open") !== null || await page.locator(PROJECTS.history).getAttribute("open") !== null) push("project teams or historical projects opened without an explicit disclosure click");
    await teamDisclosure.scrollIntoViewIfNeeded();
    await requireHit(PROJECTS.teamDisclosure, "project-team disclosure");
    await teamDisclosure.click();
    if (!(await waitVisible(page, PROJECTS.band))) push("opening 项目团队 did not reveal the cross-project team");
    if (await page.locator(`${PROJECTS.band} [role="radiogroup"]`).count() || await page.locator(`${PROJECTS.band} [data-testid="projects-tab-projects"], ${PROJECTS.band} [data-testid="projects-tab-team"]`).count()) push("the relocated team disclosure restored the retired rail-view tabs");
    const needs = (await page.locator(PROJECTS.needsYou).innerText().catch(() => "")).trim();
    if (needs !== "2") push(`the cross-project needs-you badge reads ${JSON.stringify(needs)}, expected 2`);
    const residents = await page.locator(PROJECTS.residentRow).count();
    if (residents !== 1) push(`the team lists ${residents} resident rows, expected 1`);
    if (await page.locator(PROJECTS.residentRow).getAttribute("data-resident-id") !== "r-design-lead" || (await page.locator('[data-testid="team-resident-instances"]').innerText()).trim() !== "1 个项目里") push("the resident identity or one-project instance count is incorrect");
    const teamRows = await page.locator(PROJECTS.teamRow).count();
    if (teamRows !== 3) push(`the team lists ${teamRows} aggregate rows, expected the original 2 buckets plus the real coordinator bucket`);
    for (const [key, count, archived] of [["project:课程讲稿", "2", "0"], ["project:平面设计", "1", "1"], ["project:编排", "2", "1"]]) {
      const row = page.locator(`${PROJECTS.teamRow}[data-team-key="${key}"]`);
      if (await row.count() !== 1 || await row.getAttribute("data-count") !== count || await row.getAttribute("data-archived") !== archived || (await row.locator('[data-testid="team-row-count"]').innerText()).trim() !== `×${count}`) push(`aggregate ${key} has incorrect uniqueness/count/archive facts`);
    }
    const scriptAggregate = page.locator(`${PROJECTS.teamRow}[data-team-key="project:课程讲稿"]`);
    if (await scriptAggregate.getAttribute("data-count") !== String(scriptsListed)) push("the script aggregate disagrees with the live project/person list");
    await requireHit(PROJECTS.includeArchived, "team history filter");
    if (!(await page.locator(PROJECTS.includeArchived).isChecked())) push("the team disclosure did not initially include its historical people");
    await page.locator(PROJECTS.includeArchived).uncheck();
    if (await page.locator(PROJECTS.teamRow).count() !== 2 || await page.locator(`${PROJECTS.teamRow}[data-team-key="project:平面设计"]`).count() !== 0) push("excluding archived employees did not retain the two live buckets and hide only archived design");
    if ((await scriptAggregate.locator('[data-testid="team-row-count"]').innerText()).trim() !== "×2") push("the two live script employees disappeared when history was hidden");
    await page.locator(PROJECTS.includeArchived).check();
    if (await page.locator(PROJECTS.teamRow).count() !== 3) push("restoring team history did not restore all three aggregate buckets");
    await page.screenshot({ path: path.join(OUT, `${theme}-22c-project-team.png`) });

    // ⑦ A new low-frequency historical reader lives under Employees > 项目团队. It does not
    // restore the Owner-retired sidebar archive switch. Keep the original archive-only identity
    // contract, and prove both exact detail GETs through real clicks before returning to people.
    if (await page.locator(PROJECTS.history).getAttribute("open") !== null || await page.locator(PROJECTS.historyProject).isVisible()) push("historical projects were disclosed before the history click");
    await page.locator(PROJECTS.historyDisclosure).scrollIntoViewIfNeeded();
    await requireHit(PROJECTS.historyDisclosure, "historical-project disclosure");
    await page.locator(PROJECTS.historyDisclosure).click();
    if (!(await waitVisible(page, PROJECTS.historyList)) || await page.locator(PROJECTS.history).getAttribute("open") === null) push("the historical-project disclosure did not reveal its list");
    const archivedProjects = await page.locator(`${PROJECTS.historyList} [data-testid="project-history-open"]`).evaluateAll(rows => rows.map(row => ({ id: row.getAttribute("data-project-id"), title: row.textContent?.trim() || "" })));
    if (JSON.stringify(archivedProjects) !== JSON.stringify([{ id: "pf17a9fa0df45", title: "去年那期课程" }])) push(`archived-only project identities are ${JSON.stringify(archivedProjects)}`);
    const archivedTitles = archivedProjects.map(row => row.title);
    if (new Set([...activeTitles, ...archivedTitles]).size !== 2) push("the two original project identities are not independently reachable");
    await page.locator(PROJECTS.historyProject).scrollIntoViewIfNeeded();
    await page.screenshot({ path: path.join(OUT, `${theme}-22d-project-history-list-successor.png`) });
    const rootBeforeHistory = await page.locator('[data-testid="app-root"]').evaluate(el => ({ surface: el.dataset.surface, session: el.dataset.session }));
    await requireHit(PROJECTS.historyProject, "exact historical project");
    await page.locator(PROJECTS.historyProject).click();
    if (!(await waitVisible(page, PROJECTS.historicalDetail))) push("the historical project did not open its exact read-only detail");
    const historicalDetail = page.locator(PROJECTS.historicalDetail);
    const historicalTitle = historicalDetail.getByRole("heading", { level: 1, name: "去年那期课程", exact: true });
    if (await historicalTitle.count() !== 1 || !(await historicalTitle.isVisible())) push("the historical detail lost its unique exact project title");
    if ((await historicalDetail.locator('[data-testid="project-state-chip"]').innerText()).trim() !== "已归档") push("the historical detail does not retain the archived lifecycle");
    if (!detailReads.has("pf17a9fa0df44") || !detailReads.has("pf17a9fa0df45") || detailReads.size !== 2) push(`the two exact project details were not independently read: ${JSON.stringify([...detailReads])}`);
    await page.screenshot({ path: path.join(OUT, `${theme}-22d-project-history-detail-successor.png`) });
    await historicalDetail.getByRole("button", { name: "设置", exact: true }).click();
    if (!(await waitVisible(page, `${PROJECTS.historicalDetail} [data-testid="project-home-settings"]`))) push("historical project settings could not be read");
    if (await historicalDetail.locator('[data-testid="project-authority"], [data-testid="project-bounded-work"], .project-followup-control, [data-testid="project-feedback-modal"]').count()) push("the historical reader mounted a project write control");
    await page.screenshot({ path: path.join(OUT, `${theme}-22d-project-history-settings-successor.png`) });
    await requireHit(PROJECTS.historicalBack, "return from historical project");
    await page.locator(PROJECTS.historicalBack).click();
    if (!(await waitVisible(page, '[data-testid="employee-roster"]'))) push("returning from the historical detail did not restore Employees");
    if (await page.locator(PROJECTS.teams).getAttribute("open") === null || await page.locator(PROJECTS.history).getAttribute("open") === null) push("returning from history lost the expanded team/history disclosures");
    if (!(await page.locator(PROJECTS.historyProject).evaluate(el => el === document.activeElement))) push("returning from history did not restore focus to its exact project entry");
    const rootAfterHistory = await page.locator('[data-testid="app-root"]').evaluate(el => ({ surface: el.dataset.surface, session: el.dataset.session }));
    if (JSON.stringify(rootBeforeHistory) !== JSON.stringify(rootAfterHistory)) push("reading project history changed the active work object");
    const returnedTitles = (await page.locator(PROJECTS.projectToggle).allTextContents()).map(t => t.trim());
    if (await page.locator(PROJECTS.projectGroup).count() !== 1 || JSON.stringify(returnedTitles) !== JSON.stringify(["课程体系：六讲"]) || await page.locator(PROJECTS.owner).count() !== 1 || await page.locator(PROJECTS.employee).count() !== 3) push("returning from history lost the original current project/coordinator/3 employees");
    await page.screenshot({ path: path.join(OUT, `${theme}-22d-project-archive-return.png`) });

    // ⑧ The full original vocabulary stop-list covers both current placements.
    const railText = (await page.locator(".sidebar").innerText().catch(() => "")) || "";
    const teamText = (await page.locator(PROJECTS.band).innerText().catch(() => "")) || "";
    for (const bad of ["雇佣", "解雇", "临时工", "外包", "花名册", "子员工"]) {
      if (`${railText}\n${teamText}`.includes(bad)) push(`project navigation/team shows the forbidden word ${bad} (R24)`);
    }
    if (!railText.includes("项目")) push("project navigation never says 项目");
    if (!teamText.includes("常驻员工") || !teamText.includes("项目员工")) push("the cross-project team lost its two employee-scope headings");
  } finally {
    await ctx.close();
  }
  return problems;
}

async function checkHud(browser, theme) {
  const problems = [];
  const push = (m) => problems.push(`${theme} [hud]: ${m}`);
  const { ctx, page } = await overlayContext(browser, theme, { sessions: [OVERLAY.SESSION] });
  try {
    const seen = async (sel) => page.locator(sel).first().isVisible().catch(() => false);
    const text = async (sel) =>
      (await page.locator(sel).first().innerText().catch(() => "")) || "";

    // Deterministic facts. Every one of these is a READ-ONLY projection of state that already
    // exists (subagents / background shell tasks / automations / the workspace's git state), so
    // pinning them does not invent a source — it fixes what the source answers.
    await page.route("**/v1/kdna/subagents", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          subagents: [
            { subagent_id: "s1", kind: "explore", state: "RUNNING", goal_id: null, verdict: null },
            { subagent_id: "s2", kind: "explore", state: "RUNNING", goal_id: null, verdict: null },
          ],
        }),
      }),
    );
    // 17m 对抗审计 R5-d: 这次读带 `?session_id=…`（按会话过滤），所以 pattern 必须带 `*`。
    await page.route("**/v1/background-tasks*", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          tasks: [
            { task_id: "bg-1", command: "npm run dev -- --port 5199", cwd: "/tmp/kdna-ci-ws",
              session_id: OVERLAY.SESSION.session_id, started_at: 1, status: "running", exit_code: null },
            { task_id: "bg-2", command: "pytest -q", cwd: "/tmp/kdna-ci-ws",
              session_id: OVERLAY.SESSION.session_id, started_at: 2, status: "exited", exit_code: 0 },
          ],
        }),
      }),
    );
    // Registered AFTER the context's `sessions*` catch-all, which therefore loses (playwright
    // resolves the last matching handler first) — the same mechanism the messages stub relies on.
    await page.route(/\/v1\/sessions\/[^/]+\/environment/, (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          available: true, path: "/tmp/kdna-ci-ws", is_repo: true, branch: "main",
          detached: false, changed: 2, insertions: 12, deletions: 3, untracked: 0,
          upstream: "origin/main", ahead: 1, behind: 0,
        }),
      }),
    );
    await page.route("**/v1/automations", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          tasks: [
            { id: "au1", title: "每日总结", instructions: "", schedule: "每天", workspace: "/tmp/kdna-ci-ws",
              agent: "cowork", enabled: true, next_run: Math.floor(Date.now() / 1000) + 3600,
              last_run: null, last_status: null, run_count: 0, notify_on_completion: false,
              always_allowed: [] },
          ],
        }),
      }),
    );
    // The 待审 number: pinned to a real (empty) answer rather than "whatever this machine has".
    await page.route("**/v1/inbox**", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: '{"items":[]}' }),
    );

    // The context helper navigates inside itself, so the card's mount-time read raced these stubs.
    // Nudge the same announcement the surfaces fire when the objects behind the facts move — the
    // card re-reads its sources through its real refresh path (this is not a test-only hook).
    await page.evaluate(() => window.dispatchEvent(new Event("coworker:tasks-changed")));
    await page.waitForTimeout(800);

    if (await seen(HUD.panel)) {
      push("the overview HUD is open before anyone opened it — it must start closed (17m)");
    }
    if (!(await seen(HUD.toggle))) {
      push("there is no door to the overview (no hud-toggle in the top strip) (17m)");
      return problems;
    }
    await page.screenshot({ path: path.join(OUT, `${theme}-19a-hud-closed.png`) });

    // §8.4: the wide overview occupies a column inside the unchanged conversation shell.
    // Keep an unsent draft and exact current object through auxiliary/viewer transitions.
    const draft = "概览检查未发送草稿";
    await page.locator(".composer textarea").fill(draft);
    const measureOverview = () => page.evaluate(() => {
      const box = (sel) => {
        const el = document.querySelector(sel);
        if (!el) return null;
        const r = el.getBoundingClientRect();
        return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) };
      };
      const column = document.querySelector(".main-column")?.getBoundingClientRect();
      const composer = document.querySelector(".composer")?.getBoundingClientRect();
      const hud = document.querySelector('[data-testid="hud-panel"]')?.getBoundingClientRect();
      const root = document.querySelector('[data-testid="app-root"]');
      return {
        chat: box(".main-chat"), column: box(".main-column"), composer: box(".composer"), hud: box('[data-testid="hud-panel"]'),
        hudNarrow: !!document.querySelector('[data-testid="hud-panel"].is-narrow'),
        separate: !!(column && hud && (column.right <= hud.left || hud.right <= column.left)),
        composerInColumn: !!(column && composer && composer.left >= column.left && composer.right <= column.right && composer.top >= column.top && composer.bottom <= column.bottom),
        identity: { surface: root?.getAttribute("data-surface"), session: root?.getAttribute("data-session") },
        draft: document.querySelector(".composer textarea")?.value,
      };
    });
    const before = await measureOverview();
    if (!before.chat || !before.column || !before.composer || before.identity.session !== OVERLAY.SESSION.session_id || before.draft !== draft) {
      push("the overview check did not begin in its exact pinned conversation with a retained unsent draft");
    }
    const sameContext = async (label) => {
      const state = await measureOverview();
      if (JSON.stringify(state.identity) !== JSON.stringify(before.identity) || state.draft !== draft) {
        push(`${label} changed the current conversation or its unsent draft`);
      }
      return state;
    };

    await page.locator(HUD.toggle).first().click();
    await page.waitForTimeout(400);
    if (!(await seen(HUD.panel))) {
      push("clicking the overview door opened nothing");
      return problems;
    }

    // ② The five retained facts, read with NO fold opened and NO tab opened.
    for (const id of HUD.factIds) {
      const value = (await text(HUD.fact(id))).trim();
      if (!value) push(`fact ${id} is empty — a fact row must state its value (17m)`);
    }
    const values = {
      background: await text(HUD.fact("background")),
      automation: await text(HUD.fact("automation")),
      workspace: await text(HUD.fact("workspace")),
      changes: await text(HUD.fact("changes")),
      pending: await text(HUD.fact("pending")),
    };
    if (await page.locator(HUD.retiredSubagents).count()) push("healthy delegated activity is duplicated in the overview (C2)");
    if (!values.background.includes("1")) push(`后台进程 reads ${JSON.stringify(values.background)}, expected 1 running`);
    if (!/\d{2}:\d{2}/.test(values.automation)) push(`自动化 reads ${JSON.stringify(values.automation)}, expected a clock time`);
    if (!values.workspace.includes("main")) push(`工作区·分支 reads ${JSON.stringify(values.workspace)}, expected the branch (main)`);
    if (!values.changes.includes("+12")) push(`变更 reads ${JSON.stringify(values.changes)}, expected +12 −3`);
    if (!(await seen(HUD.proc))) push("the running background commands are not listed (17m)");

    // ③ A fact layer, not a fold and not a settings panel.
    const folds = await page.locator(`${HUD.panel} [aria-expanded]`).count();
    if (folds) push(`the HUD carries ${folds} collapse control(s) — facts must not be folded away (17m)`);
    const editors = await page.locator(`${HUD.panel} input, ${HUD.panel} textarea, ${HUD.panel} select`).count();
    if (editors) push(`the HUD carries ${editors} editing control(s) — editing belongs where the object lives (17m)`);

    // The outer shell retains its exact old geometry check. Only the inner content column
    // reflows beside the wide overview; the overview cannot overlap or take the input out of it.
    const after = await sameContext("opening the overview");
    if (JSON.stringify(before.chat) !== JSON.stringify(after.chat)) {
      push(`opening the HUD moved .main-chat (${JSON.stringify(before.chat)} → ${JSON.stringify(after.chat)})`);
    }
    if (!after.hud || after.hudNarrow || !after.separate || !after.composerInColumn) {
      push("the wide overview overlaps its content column or moves the composer outside that column");
    }
    await page.screenshot({ path: path.join(OUT, `${theme}-19b-hud-open.png`) });

    // §8.4: opening the shared viewer automatically yields the auxiliary column. It does not
    // change the conversation/draft, and closing the viewer does not silently reopen that column.
    await toggleRailByKeyboard(page);
    await page.waitForTimeout(500);
    if (!(await seen(PANEL.rail))) {
      push("the side panel could not be opened while the HUD is up");
    } else {
      if (await seen(HUD.panel)) push("opening the shared viewer did not automatically close the overview");
      if (!(await seen(PANEL.viewArtifacts))) push("the selected conversation's viewer opened without its task-files face");
      if (await seen(PANEL.retiredDock)) push("the panel opened carrying docked status rows (17n)");
      await sameContext("opening the shared viewer");
      await toggleRailByKeyboard(page);
      await page.waitForTimeout(400);
      if (await seen(PANEL.rail)) push("the side panel could not be closed again (17m)");
      if (await seen(HUD.panel)) push("closing the shared viewer reopened the overview without its explicit action");
      await sameContext("closing the shared viewer");
    }

    // Reopen through the same visible real entrance before checking Escape and return focus.
    if (!(await seen(HUD.panel))) {
      const hit = await hitsItself(page, HUD.toggle);
      if (!hit.ok) push(`the overview cannot be explicitly reopened (elementFromPoint → ${hit.why})`);
      await page.locator(HUD.toggle).first().click();
      await page.waitForTimeout(400);
      if (!(await seen(HUD.panel))) push("the same overview entrance did not reopen its column");
    }
    await sameContext("explicitly reopening the overview");
    await page.keyboard.press("Escape");
    await page.waitForTimeout(300);
    if (await seen(HUD.panel)) push("Esc did not close the overview (17m)");
    if (await seen(PANEL.rail)) push("Esc opened the previously closed shared viewer");
    if (!(await page.locator(HUD.toggle).first().evaluate(el => el === document.activeElement))) push("Esc did not return focus to the current conversation's overview entrance");
    await sameContext("closing the overview with Escape");

    // ⑤ B2 (R15, 2026-09-21) — the EMPTY FIRST SCREEN, at 1440. This is the state the decision
    // exists for: no conversation, so no conversation header, so before B2 there was no door on the
    // screen at all and six facts nobody could read. Two states (card closed / card open) plus a
    // HIT TEST on every one of them — 17m's own regression was a door that was visible but dead
    // (`.session-actions` sat on top of it), and B2 inherits that failure mode if the standing head
    // is ever placed behind the band's pointer-events:none layer by accident.
    const first = await overlayContext(browser, theme, {
      sessions: [],
      viewport: { width: 1440, height: 900 },
    });
    try {
      const fp = first.page;
      const fseen = async (sel) => fp.locator(sel).first().isVisible().catch(() => false);
      await fp.route("**/v1/inbox**", (route) =>
        route.fulfill({ status: 200, contentType: "application/json", body: '{"items":[]}' }),
      );
      await fp.route("**/v1/background-tasks*", (route) =>
        route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            tasks: [
              { task_id: "fs-1", command: "npm run dev", cwd: "/tmp/kdna-ci-ws", session_id: "",
                started_at: 1, status: "running", exit_code: null },
            ],
          }),
        }),
      );
      await fp.route(/\/v1\/sessions\/[^/]+\/environment/, (route) =>
        route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            available: true, path: "/tmp/kdna-ci-ws", is_repo: true, branch: "main",
            detached: false, changed: 2, insertions: 12, deletions: 3, untracked: 0,
            upstream: "origin/main", ahead: 1, behind: 0,
          }),
        }),
      );
      await fp.evaluate(() => window.dispatchEvent(new Event("coworker:tasks-changed")));
      await fp.waitForTimeout(800);

      const hitTest = async (sel) =>
        fp.evaluate((s) => {
          const el = document.querySelector(s);
          if (!el) return "missing";
          const r = el.getBoundingClientRect();
          if (r.width === 0 || r.height === 0) return "zero-size";
          const hit = document.elementFromPoint(
            Math.round(r.x + r.width / 2),
            Math.round(r.y + r.height / 2),
          );
          if (!hit) return "nothing-at-point";
          if (hit === el || el.contains(hit) || hit.contains(el)) return "ok";
          return `blocked-by:${hit.tagName}.${String(hit.className).slice(0, 40)}`;
        }, sel);

      if (!(await fseen(SESSION_HEAD.head))) {
        push("first screen: there is no band, so the standing head has nowhere to live (R15)");
      }
      if (await fseen(SESSION_HEAD.title)) {
        push("first screen: an empty conversation printed a session title (D18 regression)");
      }
      const doorSel = SESSION_HEAD.hudToggle;
      if (!(await fseen(doorSel))) push("first screen: no overview door (R15 — this is the state it exists for)");
      else {
        const hit = await hitTest(doorSel);
        if (hit !== "ok") push(`first screen: the overview door is not reachable (${hit})`);
      }
      const firstHead = fp.locator(SESSION_HEAD.residentHead).first();
      if ((await firstHead.innerText().catch(() => "")).trim()) push("first screen: the overview head contains duplicate status text");
      if ((await fp.locator(`${SESSION_HEAD.residentHead} ${doorSel}`).count()) !== 1) push("first screen: the head does not carry exactly one overview door");
      if (await fp.locator(`${SESSION_HEAD.residentHead} [data-testid^="resident-fact-"]`).count()) {
        push("first screen: retired standing facts are still rendered");
      }
      await fp.screenshot({ path: path.join(OUT, `${theme}-19c-first-screen-head-closed.png`) });

      // …and the door still opens the card here (the second of the two states).
      await fp.locator(doorSel).first().click();
      await fp.waitForTimeout(400);
      if (!(await fseen(HUD.panel))) push("first screen: clicking the door opened nothing (R15)");
      for (const id of ["pending", "background", "changes"]) {
        const sel = HUD.fact(id);
        if (!(await fseen(sel))) push(`first screen: the overview ${id} fact is not visible`);
        else {
          const stated = (await fp.locator(sel).first().innerText()).trim();
          if (!stated) push(`first screen: the overview ${id} fact states nothing`);
          const hit = await hitTest(sel);
          if (hit !== "ok") push(`first screen: the overview ${id} fact is not reachable (${hit})`);
        }
      }
      await fp.screenshot({ path: path.join(OUT, `${theme}-19d-first-screen-head-open.png`) });
      await fp.keyboard.press("Escape");
      await fp.waitForTimeout(300);
      if (await fseen(HUD.panel)) push("first screen: Esc did not close the card (R15)");
    } finally {
      await first.ctx.close();
    }
  } finally {
    await ctx.close();
  }
  return problems;
}

async function checkNewTaskNotifyAndUpdateCentre(page, browser, theme) {
  const problems = [];
  const P = (m) => problems.push(`${theme} [D29-D31]: ${m}`);
  const mod = process.platform === "darwin" ? "Meta" : "Control";
  const seen = (sel) => page.locator(sel).first().isVisible().catch(() => false);
  const seenOn = (p, sel) => p.locator(sel).first().isVisible().catch(() => false);
  const sessionId = () => page.locator('[data-testid="app-root"]').getAttribute("data-session");
  const surfaceOf = (p) => p.locator('[data-testid="app-root"]').getAttribute("data-surface");
  const poll = async (fn, timeout = 5000, step = 120) => {
    const deadline = Date.now() + timeout;
    for (;;) {
      if (await fn()) return true;
      if (Date.now() > deadline) return false;
      await page.waitForTimeout(step);
    }
  };
  const shown = (p, sel) =>
    p.locator(sel).first().waitFor({ state: "visible", timeout: 8000 }).then(() => true).catch(() => false);
  // Every click in this section is a FINDING, never a crash: on the pre-step-16 frontend the door
  // this whole section walks through does not exist yet, and a harness that dies there reports
  // "HARNESS FAIL" instead of the dozen specific things that are missing. A control that cannot be
  // clicked is reported and the walk stops at that point.
  //
  // C6 补七 (run 35602199724): this is where that promise was not kept. `tap()` reported
  // `the 更新中心 row could not be clicked` with NOTHING else — Playwright's own complaint (covered
  // by which element, detached, unstable, or simply late) was thrown away by the bare `.catch()`,
  // and the single 5s attempt was the whole budget. The click now goes through the shared bounded
  // loop `clickBounded` (`scripts/gui_bounded.cjs`): SAME 5s per-attempt budget, bounded attempts,
  // and on giving up the line carries Playwright's reason plus what the pointer really would have
  // hit. What the section asserts is unchanged — and a row that is genuinely unclickable still
  // fails, now with a name (the probe drives both halves).
  const tap = async (p, sel, label) => {
    const loc = p.locator(sel).first();
    if (!(await loc.isVisible().catch(() => false))) {
      P(`${label} is not on screen`);
      return false;
    }
    try {
      const { attempts: used } = await clickBounded(p, sel, label);
      if (used > 1) console.log(`  · ${label}: the click settled on attempt ${used}`);
      return true;
    } catch (e) {
      P(`${label} could not be clicked (${e.attempts} bounded attempt(s), ${e.elapsedMs}ms) — ${(e.tried && e.tried[0]) || e.message}`);
      return false;
    }
  };

  // ① The 新任务 row may only advertise a key that exists. Step 16 finally added ⌘N (the
  // window-level handler in App.tsx), so the chip is now REQUIRED — before this step the row
  // deliberately carried none, because a key that does nothing is worse than no key.
  const chip = page.locator('[data-testid="rail-new-task-shortcut"]');
  if (!(await chip.first().isVisible().catch(() => false))) {
    P("the 新任务 row shows no ⌘N chip (rail-new-task-shortcut)");
  } else {
    const label = ((await chip.first().innerText().catch(() => "")) || "").trim();
    if (!label.includes("⌘N")) {
      P(`the 新任务 row's chip reads ${JSON.stringify(label)} instead of ⌘N`);
    }
  }

  // ② ⌘N from INSIDE the composer. The owner asked for exactly this: the key has to work while the
  // cursor sits in the input box, which is where a "skip when the focus is in a field" guard would
  // have killed it. Proof is the app's own identity change (data-session) plus the composer's own
  // rule that an unsent draft does not follow you into a new task.
  const DRAFT = "第十四步的草稿：这句话不能跟到新任务里";
  const box = page.locator(".composer textarea").first();
  if (!(await box.isVisible().catch(() => false))) {
    P("no composer textarea on screen to press ⌘N from");
  } else {
    const before = await sessionId();
    await box.click();
    await box.fill(DRAFT);
    await page.keyboard.press(`${mod}+n`);
    if (!(await poll(async () => (await sessionId()) !== before))) {
      P(`⌘N inside the composer did not start a new task (data-session stayed ${before})`);
    } else {
      const left = await box.inputValue().catch(() => "<gone>");
      if (left !== "") {
        P(`the new task opened holding the previous draft (${JSON.stringify(left.slice(0, 40))})`);
      }
      if ((await surfaceOf(page)) !== "session") {
        P(`⌘N left the app on surface ${await surfaceOf(page)}, not the conversation`);
      }
    }
    await page.screenshot({ path: path.join(OUT, `${theme}-16-new-task-shortcut.png`) });
  }

  // ④ ⌘⇧N and ⌘⌥N are NOT the accelerator (they stay free for later use). Checked before the menu
  // case below, because "shift/alt was ignored" is only provable on a quiet screen.
  const quiet = await sessionId();
  await page.keyboard.press(`${mod}+Shift+n`);
  await page.waitForTimeout(700);
  if ((await sessionId()) !== quiet) {
    P("⌘⇧N started a new task — the accelerator must ignore shift (data-session changed)");
  }
  await page.keyboard.press(`${mod}+Alt+n`);
  await page.waitForTimeout(700);
  if ((await sessionId()) !== quiet) {
    P("⌘⌥N started a new task — the accelerator must ignore alt (data-session changed)");
  }

  // ⑤ The bell is a MENU of the two things it can mean, and exactly two: the step-9 axe rule makes
  // a `role="menu"` own nothing but menu items, so the count is part of the contract, not a detail.
  const bell = page.locator('[data-testid="rail-top-notify"]');
  const opened = await tap(page, '[data-testid="rail-top-notify"]', "the notification bell");
  const menuShown = opened && (await shown(page, '[data-testid="notify-menu"]'));
  if (opened && !menuShown) {
    P("the bell did not open a notification menu (before D30 it jumped straight to the Inbox)");
  }
  if (menuShown) {
    const menu = page.locator('[data-testid="notify-menu"]');
    const role = await menu.getAttribute("role");
    if (role !== "menu") P(`the notification popover has role=${JSON.stringify(role)}, not menu`);
    const items = await menu.locator('[role="menuitem"]').count();
    if (items !== 2) P(`the notification menu offers ${items} menu items, expected exactly 2`);
    const menuText = (await menu.innerText().catch(() => "")) || "";
    for (const row of ["收件箱", "更新中心"]) {
      if (!menuText.includes(row)) P(`the notification menu does not offer ${row}`);
    }
    if ((await bell.getAttribute("aria-haspopup")) !== "menu") {
      P("the bell does not say it opens a menu (aria-haspopup)");
    }
    await page.screenshot({ path: path.join(OUT, `${theme}-16-notify-menu.png`) });

    // ③ ⌘N while the menu is OPEN: both halves have to happen — the new task starts AND the menu
    // gets out of the way. A menu left hanging over the fresh screen is the "the key did nothing"
    // read the owner would have hit first.
    const withMenu = await sessionId();
    await page.keyboard.press(`${mod}+n`);
    if (!(await poll(async () => (await sessionId()) !== withMenu))) {
      P("⌘N inside the open notification menu did not start a new task");
    }
    if (!(await poll(async () => !(await seen('[data-testid="notify-menu"]')), 3000))) {
      P("the notification menu stayed open over the new task");
    }
  }

  // ⑥ The update centre, reached the way the user reaches it. In a vite window there is genuinely
  // no updater, and the ONE thing this page must never do is answer a question it could not ask:
  // 已是最新 is reserved for a channel that really answered "nothing newer".
  if ((await tap(page, '[data-testid="rail-top-notify"]', "the notification bell (update-centre door)"))
    && (await tap(page, '[data-testid="notify-menu-updates"]', "the 更新中心 row"))) {
    if (!(await shown(page, '[data-testid="update-center"]'))) {
      P("the 更新中心 row did not open the update centre");
    } else if ((await surfaceOf(page)) !== "updates") {
      P(`the 更新中心 row left the app on surface ${await surfaceOf(page)}`);
    } else if (!(await tap(page, '[data-testid="update-check"]', "the update centre's check button"))) {
      /* reported by tap */
    } else {
      if (!(await seen('[data-testid="update-center-unsupported"]'))) {
        P("the browser shell does not say it has no update channel");
      }
      if (!(await poll(async () => await seen('[data-testid="update-unsupported"]')))) {
        P("the browser shell's check did not report that there is no channel to check");
      }
      if (await seen('[data-testid="update-latest"]')) {
        P("a window with no updater claimed 已是最新版本 — the exact lie this page replaced");
      }
      const body = (await page.locator('[data-testid="update-center"]').innerText().catch(() => "")) || "";
      if (body.includes("已是最新")) {
        P("the update centre printed 已是最新 without a channel ever answering");
      }
      await page.screenshot({ path: path.join(OUT, `${theme}-16-update-centre.png`) });
    }
  }

  // ⑦ The three answerable outcomes, driven through the updater seam. `channel` is injected too, so
  // the page names the source it is reading instead of the browser shell's "no channel" — a gate
  // whose screenshot contradicts itself is not evidence.
  const injected = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const ipage = await injected.newPage();
  try {
    await ipage.addInitScript((channel) => {
      // The seam is read at CALL time (src/updates.ts), so one script serves all three outcomes —
      // the harness only flips which answer the check gives. Nothing here invents a verdict: each
      // answer below is one the real Rust updater really produces.
      window.__KDNAWORK_UPDATE_MODE__ = "error";
      window.__KDNAWORK_UPDATER__ = {
        channel: async () => channel,
        check: async () => {
          const mode = window.__KDNAWORK_UPDATE_MODE__;
          if (mode === "error") throw new Error("update check failed: 404 Not Found");
          if (mode === "latest") return null;
          return { ...channel, version: "9.9.9", body: "测试版本说明" };
        },
      };
    }, UPDATER_FIXTURE);
    await ipage.addInitScript((t) => {
      try {
        localStorage.clear();
        localStorage.setItem("openwork-theme", t);
        localStorage.setItem("openwork-language", "zh");
      } catch {}
    }, theme);
    await openPage(ipage, BASE, { label: `${theme} update centre (D29/D30/D31)` });
    // The door may be missing (the pre-step-16 checkout). That is REPORTED by `tap`, and the walk
    // simply stops HERE — it must not return from the section, because the main page below still
    // has to be walked back to the conversation surface, and skipping that turns this one missing
    // door into unrelated "could not be opened" findings in every section that follows.
    const reached =
      (await tap(ipage, '[data-testid="rail-top-notify"]', "the notification bell in a window with a channel")) &&
      (await tap(ipage, '[data-testid="notify-menu-updates"]', "the 更新中心 row in a window with a channel")) &&
      (await shown(ipage, '[data-testid="update-center"]'));
    if (!reached) {
      P("the update centre's three outcomes could not be measured in this window — the door is missing");
    }
    if (reached) {
    // The channel card now names a real source — the page is not guessing what it is talking to.
    if (!(await seenOn(ipage, '[data-testid="update-feed-url"]'))) {
      P("the update centre does not name the feed it reads when a channel is present");
    }

    const textOf = (sel) => ipage.locator(sel).innerText().catch(() => "");
    const clickCheck = () => tap(ipage, '[data-testid="update-check"]', "the update centre's check button");

    // (a) a FAILED check: a real reason on screen, and 已是最新 nowhere near it.
    await clickCheck();
    if (!(await shown(ipage, '[data-testid="update-error"]'))) {
      P("a failed update check reported no failure");
    } else {
      const text = (await textOf('[data-testid="update-error"]')) || "";
      if (!text.includes("404")) {
        P(`the failed check did not show the real reason (${JSON.stringify(text.slice(0, 60))})`);
      }
      if (await seenOn(ipage, '[data-testid="update-latest"]')) {
        P("a failed check rendered 已是最新版本 alongside the failure");
      }
      if (((await textOf('[data-testid="update-center"]')) || "").includes("已是最新")) {
        P("a failed check still printed 已是最新 — the defect D30 removed");
      }
      await ipage.screenshot({ path: path.join(OUT, `${theme}-17-update-error.png`) });
    }

    // (b) an answered feed with nothing newer — the ONLY outcome allowed to say 已是最新版本.
    await ipage.evaluate(() => { window.__KDNAWORK_UPDATE_MODE__ = "latest"; });
    await clickCheck();
    if (!(await shown(ipage, '[data-testid="update-latest"]'))) {
      P("an answered 'nothing newer' did not render as 已是最新版本");
    } else {
      const text = (await textOf('[data-testid="update-latest"]')) || "";
      if (!text.includes("已是最新版本")) P(`the up-to-date line reads ${JSON.stringify(text)}`);
      if (!(await poll(async () => !(await seenOn(ipage, '[data-testid="update-error"]')), 3000))) {
        P("the previous failed-check verdict stayed on screen after a successful check");
      }
      await ipage.screenshot({ path: path.join(OUT, `${theme}-17-update-latest.png`) });
    }

    // (c) a newer build: its version and the one install path, and no 已是最新 anywhere.
    await ipage.evaluate(() => { window.__KDNAWORK_UPDATE_MODE__ = "available"; });
    await clickCheck();
    if (!(await shown(ipage, '[data-testid="update-available"]'))) {
      P("a newer build did not render as an available update");
    } else {
      const text = (await textOf('[data-testid="update-available"]')) || "";
      if (!text.includes("9.9.9")) P(`the available version line omits the version (${JSON.stringify(text)})`);
      if (!(await seenOn(ipage, '[data-testid="update-install"]'))) {
        P("an available update offers no install action");
      }
      if (await seenOn(ipage, '[data-testid="update-latest"]')) {
        P("an available update also claimed 已是最新版本");
      }
      await ipage.screenshot({ path: path.join(OUT, `${theme}-17-update-available.png`) });
    }
    }
  } finally {
    await injected.close();
  }

  // ⑧ Back to the work surface — the sections after this one assume it, and a surface you cannot
  // leave is its own defect. Left the way a user leaves it: the 新任务 row.
  await clickIfPresent(page, '[data-testid="rail-new-task"]');
  if (!(await poll(async () => await seen('[data-testid="composer-row"]'), 6000))) {
    P("could not get back to the conversation surface from the update centre");
  } else if ((await surfaceOf(page)) !== "session") {
    P(`the 新任务 row left the app on surface ${await surfaceOf(page)}`);
  }
  return problems;
}

// ── 终端 (step 18, D32) ─────────────────────────────────────────────────────────────────────────
//
// The tab has exactly two states and a browser can only ever be in one of them, so both are
// measured here:
//
//   (a) NO pty — which is what this whole harness runs in, and what every browser window gets.
//       The tab must SAY so ("这个窗口没有终端"), must point at where a terminal does exist (the
//       desktop app), must not be the retired 待接入 placeholder, and above all must not draw a
//       console: a console here could not run a single command (§5 forbids exactly that).
//   (b) WITH the harness seam (`__KDNAWORK_TERMINAL__`) — the production `TerminalView` mounts the
//       production xterm emulator against an injected shell. This is where the tab's rendering and
//       wiring are really measured: the shell/cwd it states, the output it prints, the keystrokes
//       it forwards, and the kill it sends.
//
// The injected shell is a FAKE pty, and nothing here pretends otherwise: a browser has no local
// shell. The real one is proven by `src-tauri/tests/terminal_pty.rs` (a real shell really runs,
// really echoes, and really dies), because that is the only place a pty can be honest.
const TERMINAL_FIXTURE = {
  // Deliberately not a shell name the UI could have hard-coded: if the status line ever printed
  // its own idea of a shell, these assertions would fail.
  shell: "/opt/kdna-gate/fake-shell",
  cwd: "/opt/kdna-gate/space",
  session: "GATE-TERMINAL-1",
};

async function checkTerminalTab(page, browser, theme) {
  const problems = [];
  const P = (m) => problems.push(`${theme} [D32]: ${m}`);
  const seen = (sel) => page.locator(sel).first().isVisible().catch(() => false);
  const seenOn = (p, sel) => p.locator(sel).first().isVisible().catch(() => false);
  const textOn = (p, sel) => p.locator(sel).first().innerText().catch(() => "");
  const openedPanel = !(await seen(".right-rail"));

  // (a) the honest half, in this window.
  if (openedPanel) await toggleRailByKeyboard(page);
  if (!(await seen(".right-rail"))) {
    P("the side panel did not open, so the terminal tab could not be measured");
    return problems;
  }
  await clickIfPresent(page, '[data-testid="rail-add-view"]');
  if (!(await clickIfPresent(page, '[data-testid="rail-add-terminal"]'))) {
    P("终端 is not in the + menu");
  } else {
    const text = (await textOn(page, '[data-testid="terminal-unavailable"]')) || "";
    if (!text.includes("这个窗口没有终端")) {
      P(`终端 does not say this window has no terminal (got ${JSON.stringify(text.slice(0, 40))})`);
    }
    if (!text.includes("桌面应用")) {
      P("终端 does not say where a terminal DOES exist (the desktop app)");
    }
    if (await seen('[data-testid="terminal-host"]')) {
      P("终端 drew a console in a window that has no pty — the fake control §5 forbids");
    }
    if (await seen('[data-testid="rail-view-placeholder-terminal"]')) {
      P("终端 is still the 待接入 placeholder (D32 wired it)");
    }
  }
  await page.screenshot({ path: path.join(OUT, `${theme}-18-terminal-no-pty.png`) });

  // (b) the wired half, driven through the seam. A dedicated context, exactly like the updater
  // seam in the D29/D30 section, so the main page keeps the state the sections after it expect.
  const injected = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const ipage = await injected.newPage();
  try {
    await ipage.addInitScript((fixture) => {
      const state = { written: "", spawned: null, killed: [], handlers: [] };
      window.__KDNAWORK_TERMINAL_STATE__ = state;
      window.__KDNAWORK_TERMINAL__ = {
        spawn: async (opts) => {
          state.spawned = opts;
          return { session_id: fixture.session, shell: fixture.shell, cwd: fixture.cwd, pid: 4242 };
        },
        write: async (_id, data) => {
          state.written += data;
        },
        resize: async () => {},
        kill: async (id) => {
          state.killed.push(id);
          // A real shell reports its exit through the event stream; the fake one does the same, so
          // the panel's "已结束" state is reached the same way it is in production.
          state.handlers.forEach((h) => h.onExit && h.onExit({ session_id: id, exit_code: 0 }));
        },
        subscribe: (h) => {
          state.handlers.push(h);
        },
      };
    }, TERMINAL_FIXTURE);
    await ipage.addInitScript((t) => {
      try {
        localStorage.clear();
        localStorage.setItem("openwork-theme", t);
        localStorage.setItem("openwork-language", "zh");
      } catch {}
    }, theme);
    await openPage(ipage, BASE, { label: `${theme} terminal tab (D32)` });
    await toggleRailByKeyboard(ipage);
    await clickIfPresent(ipage, '[data-testid="rail-add-view"]');
    const openedTab = await clickIfPresent(ipage, '[data-testid="rail-add-terminal"]');
    if (!openedTab || !(await seenOn(ipage, '[data-testid="terminal-view"]'))) {
      P("the terminal view did not render in a window with a terminal");
    } else {
      const poll = async (fn, timeout = 8000, step = 150) => {
        const deadline = Date.now() + timeout;
        for (;;) {
          if (await fn()) return true;
          if (Date.now() > deadline) return false;
          await ipage.waitForTimeout(step);
        }
      };
      // The session is real: a shell was spawned, in the space the panel was given, at the size
      // the emulator really is.
      if (!(await poll(async () => !!(await ipage.evaluate(() => window.__KDNAWORK_TERMINAL_STATE__.spawned))))) {
        P("the terminal never started a shell session");
      } else {
        const spawnArgs = await ipage.evaluate(() => window.__KDNAWORK_TERMINAL_STATE__.spawned);
        if (!(spawnArgs.cols > 0 && spawnArgs.rows > 0)) {
          P(`the shell was started with no real window size (${JSON.stringify(spawnArgs)})`);
        }
        // The space root is what the shell must start in (Rust falls back to $HOME only when the
        // directory is absent). A path that is not absolute could never be that.
        if (spawnArgs.cwd && !String(spawnArgs.cwd).startsWith("/")) {
          P(`the shell was started in something that is not an absolute directory (cwd=${JSON.stringify(spawnArgs.cwd)})`);
        } else if (!spawnArgs.cwd) {
          console.log("  · [D32] the session had no space yet, so the shell starts in $HOME (the documented fallback)");
        } else {
          console.log(`  · [D32] the shell was started in the session's space (${spawnArgs.cwd})`);
        }
      }
      // The two facts on screen are the SESSION's, not the UI's.
      const shellLine = (await textOn(ipage, '[data-testid="terminal-shell"]')).trim();
      if (shellLine !== TERMINAL_FIXTURE.shell) {
        P(`the status line reads shell ${JSON.stringify(shellLine)}, expected the session's ${JSON.stringify(TERMINAL_FIXTURE.shell)}`);
      }
      const cwdLine = (await textOn(ipage, '[data-testid="terminal-cwd"]')).trim();
      if (cwdLine !== TERMINAL_FIXTURE.cwd) {
        P(`the status line reads cwd ${JSON.stringify(cwdLine)}, expected the session's ${JSON.stringify(TERMINAL_FIXTURE.cwd)}`);
      }
      const stateLine = (await textOn(ipage, '[data-testid="terminal-state"]')).trim();
      if (!stateLine.includes("运行中")) {
        P(`the status line does not report the running state (got ${JSON.stringify(stateLine)})`);
      }
      // The authority and the boundaries are on screen — this panel must not look tamer than it is.
      const notice = (await textOn(ipage, '[data-testid="terminal-notice"]')) || "";
      for (const phrase of ["没有沙箱", "命令白名单", "模型审批", "不继承启动应用时的密钥类变量"]) {
        if (!notice.includes(phrase)) P(`the terminal notice omits ${phrase}`);
      }
      const boundary = (await textOn(ipage, '[data-testid="terminal-boundary"]')) || "";
      for (const phrase of ["不写进仓库", "不进对话记录", "系统终端口径"]) {
        if (!boundary.includes(phrase)) P(`the terminal boundary line omits ${phrase}`);
      }
      // OUTPUT: the chunk travels the real path (base64 → bytes → xterm) and reaches the screen.
      const marker = `kdna-terminal-marker-${Date.now()}`;
      await ipage.evaluate((text) => {
        const bytes = new TextEncoder().encode(text);
        let binary = "";
        bytes.forEach((b) => {
          binary += String.fromCharCode(b);
        });
        const data = btoa(binary);
        window.__KDNAWORK_TERMINAL_STATE__.handlers.forEach(
          (h) => h.onData && h.onData({ session_id: "GATE-TERMINAL-1", data }),
        );
      }, `${marker}\r\n`);
      const rendered = await poll(async () =>
        (await ipage.evaluate(() => {
          const host = document.querySelector('[data-testid="terminal-host"]');
          return host ? host.textContent || "" : "";
        })).includes(marker),
      );
      if (!rendered) {
        P("output pushed by the session never reached the emulator on screen");
      }
      await ipage.screenshot({ path: path.join(OUT, `${theme}-18-terminal-live.png`) });
      // INPUT: what the user types is forwarded to the session, verbatim.
      const typed = "echo from-the-gate";
      await ipage.locator('[data-testid="terminal-host"]').click();
      await ipage.keyboard.type(typed);
      const forwarded = await poll(async () => {
        const written = await ipage.evaluate(() => window.__KDNAWORK_TERMINAL_STATE__.written);
        return written.includes(typed);
      }, 4000);
      if (!forwarded) {
        P("keystrokes typed into the terminal were not forwarded to the session");
      }
      // KILL: the panel's own button ends that session and the state says so.
      if (!(await seenOn(ipage, '[data-testid="terminal-kill"]'))) {
        P("the terminal offers no way to end the session");
      } else {
        await ipage.locator('[data-testid="terminal-kill"]').click();
        const killed = await poll(async () =>
          (await ipage.evaluate(() => window.__KDNAWORK_TERMINAL_STATE__.killed)).includes("GATE-TERMINAL-1"),
        );
        if (!killed) P("ending the terminal did not reach the session");
        if (!(await poll(async () => ((await textOn(ipage, '[data-testid="terminal-state"]')) || "").includes("已结束")))) {
          P("the terminal still does not report that the session ended");
        }
        if (!(await seenOn(ipage, '[data-testid="terminal-restart"]'))) {
          P("an ended terminal offers no way to open another one");
        }
        await ipage.screenshot({ path: path.join(OUT, `${theme}-18-terminal-ended.png`) });
      }
    }
  } finally {
    await injected.close();
  }

  // Leave the panel as this section found it: the sections after it open their own contexts, but
  // the main page is walked by the tail layout check.
  if (openedPanel) await toggleRailByKeyboard(page);
  return problems;
}

(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  const browser = await chromium.launch();
  const summary = {};

  // D9 first: the product's own default appearance, before any explicit theme is pinned.
  const { problems: defaultProblems, state: defaultState } = await checkDefaultTheme(browser);
  for (const problem of defaultProblems) console.log(`  ✖ ${problem}`);
  console.log(`DEFAULT THEME: ${defaultProblems.length ? "FAIL" : "OK"} (${defaultState.theme}, bg ${defaultState.bg})`);
  if (defaultProblems.length) failures++;
  summary.default = defaultState;

  for (const theme of ["light", "dark"]) {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const page = await ctx.newPage();
    const errors = [];
    const firstScreenProblems = [];
    page.on("pageerror", (e) => errors.push(String(e).slice(0, 200)));
    await page.addInitScript((t) => {
      try {
        localStorage.clear();
        localStorage.setItem("openwork-theme", t);
        localStorage.setItem("openwork-language", "zh");
      } catch {}
    }, theme);
    // Pin the first screen's inputs: a clean install has no conversations and no recent
    // folders, and that is the state D1–D4 are about. Without this the run would silently
    // depend on whatever sessions the machine running the harness happens to have.
    await page.route("**/v1/sessions*", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: '{"sessions":[]}' }),
    );
    await page.route("**/v1/workspaces/recent", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: '{"workspaces":[]}' }),
    );
    await page.route("**/v1/personas", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(PERSONAS_FIXTURE) }),
    );
    // A pinned artifacts list, so the 成果 tab's count (D13) is a real number to check against
    // instead of whatever an empty conversation happens to have produced.
    await page.route("**/v1/sessions/*/artifacts", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ artifacts: PINNED_ARTIFACTS }),
      }),
    );

  await openPage(page, BASE, { label: `${theme} main surface` });
  await injectFaults(page);
  firstScreenProblems.push(...(await targetProblems(page, `${theme} first screen`)));
  await page.screenshot({ path: path.join(OUT, `${theme}-01-home.png`) });
  await checkFirstScreen(page, theme, firstScreenProblems);
    for (const problem of firstScreenProblems) console.log(`  ✖ ${problem}`);
    console.log(`THEME ${theme} first screen: ${firstScreenProblems.length ? "FAIL" : "OK"}`);
    if (firstScreenProblems.length) failures++;

    // The rail TOP (step 3): identity row + global tools, 新任务 as a nav row, KDNA 资产, the
    // connectors entry, and an actionable empty state. Also runs against the pinned empty state.
    const railProblems = [];
    await checkRailTop(page, theme, railProblems);
    for (const problem of railProblems) console.log(`  ✖ ${problem}`);
    console.log(`THEME ${theme} rail top: ${railProblems.length ? "FAIL" : "OK"}`);
    if (railProblems.length) failures++;

    // Step 10 (D20): the rail's KDNA | WORK mode switch — placement, the WORK default, what each
    // mode shows, and what WORK comes back to (same session id, same transcript, same draft).
    const modeProblems = await checkRailModeSwitch(browser, theme);
    for (const problem of modeProblems) console.log(`  ✖ ${problem}`);
    console.log(`THEME ${theme} rail mode switch (D20): ${modeProblems.length ? "FAIL" : "OK"}`);
    if (modeProblems.length) failures++;

    // 阶段 1 ②: the employee roster (GUI read surface) — the rail row, a real roster's rows and
    // detail, the empty-state copy, and the honest error when the endpoint does not answer.
    const rosterProblems = await checkEmployeeRoster(browser, theme);
    for (const problem of rosterProblems) console.log(`  ✖ ${problem}`);
    console.log(`THEME ${theme} employee roster: ${rosterProblems.length ? "FAIL" : "OK"}`);
    if (rosterProblems.length) failures++;

    // B3 / P2 (R19): 左栏的**一级是项目**——项目 / 我的团队带、成员行的四件事、同类聚合、
    // 归档不删、以及每个控件真的点得到。两套主题都跑（新增必扫步骤）。
    const projectsProblems = await checkProjectsBand(browser, theme);
    for (const problem of projectsProblems) console.log(`  ✖ ${problem}`);
    console.log(`THEME ${theme} projects band (B3): ${projectsProblems.length ? "FAIL" : "OK"}`);
    if (projectsProblems.length) failures++;

    // 阶段 10 (D36): 派活 — a phone's task as a first-class object on the desktop: its source,
    // its time, its state, and the three things a person does with one (继续 / 接管 / 取消).
    const tasksProblems = await checkDispatchedTasks(browser, theme);
    for (const problem of tasksProblems) console.log(`  ✖ ${problem}`);
    console.log(`THEME ${theme} dispatched tasks (D36): ${tasksProblems.length ? "FAIL" : "OK"}`);
    if (tasksProblems.length) failures++;

    // 首屏降噪 (D13, step 4): three layers, three chips, no cards/lede/hint line, and a tight
    // title → input box rhythm. Runs on the same pinned empty state.
    const dedensifyProblems = [];
    await checkFirstScreenDedensify(page, theme, dedensifyProblems);
    for (const problem of dedensifyProblems) console.log(`  ✖ ${problem}`);
    console.log(`THEME ${theme} first screen (D13): ${dedensifyProblems.length ? "FAIL" : "OK"}`);
    if (dedensifyProblems.length) failures++;

    // 会话头部 (D15, step 5): the title owns the content column's top-left, the top strip keeps
    // only the judgment chip + panel toggle, and the head's one action is honest about itself.
    // Step 8 (D18) removed the head from an EMPTY conversation, so this section now runs against
    // a pinned conversation that has history — the state the head was designed for.
    const headProblems = [];
    const headCtx = await pinnedContext(browser, theme, {
      sessions: [OVERLAY.SESSION],
      viewport: { width: 1440, height: 900 },
    });
    try {
      await checkSessionHead(headCtx.page, theme, headProblems);
      await headCtx.page.screenshot({ path: path.join(OUT, `${theme}-01d-session-head.png`) });
    } finally {
      await headCtx.ctx.close();
    }
    for (const problem of headProblems) console.log(`  ✖ ${problem}`);
    console.log(`THEME ${theme} session head (D15): ${headProblems.length ? "FAIL" : "OK"}`);
    if (headProblems.length) failures++;

    // 右上角 + 面板宽度 (step 12, D22/D23): an empty conversation shows NOTHING at the top
    // right, a conversation shows the three buttons WorkBuddy keeps there (search / history /
    // panel, no share), 历史 really jumps, the panel's width is dragged and remembered, and the
    // maximize takes the area right of the sidebar while keeping the left rail (Codex's shape).
    const rightTopProblems = await checkRightTopAndRailWidth(browser, theme);
    for (const problem of rightTopProblems) console.log(`  ✖ ${problem}`);
    console.log(`THEME ${theme} right-top + rail width (D22/D23): ${rightTopProblems.length ? "FAIL" : "OK"}`);
    if (rightTopProblems.length) failures++;

    // Step 14 (D25/D26): the rail's row-1 icons wear the header's size, and the composer's own row
    // survives every width the panel can be dragged to.
    const parityProblems = await checkIconParityAndNarrowComposer(browser, theme);
    for (const problem of parityProblems) console.log(`  ✖ ${problem}`);
    console.log(`THEME ${theme} icon parity + narrow composer (D25/D26): ${parityProblems.length ? "FAIL" : "OK"}`);
    if (parityProblems.length) failures++;

    // Step 15 (D27/D28): the collapsed nav's top-left corner (lights + title + cluster) at four
    // window sizes, and the composer's body in both states. See the section header for why this
    // is its own check rather than two more lines elsewhere.
    const collapsedProblems = await checkCollapsedHeadAndComposerBody(browser, theme);
    for (const problem of collapsedProblems) console.log(`  ✖ ${problem}`);
    console.log(`THEME ${theme} collapsed corner + composer body (D27/D28): ${collapsedProblems.length ? "FAIL" : "OK"}`);
    if (collapsedProblems.length) failures++;

    // Step 16 (D29/D30) + the door step 17 hangs on: ⌘N from the composer AND from an open menu,
    // the notification menu (two rows, role=menu), the update centre's honest verdict in a window
    // with no updater, and the three answerable outcomes through the updater seam.
    const notifyProblems = await checkNewTaskNotifyAndUpdateCentre(page, browser, theme);
    for (const problem of notifyProblems) console.log(`  ✖ ${problem}`);
    console.log(
      `THEME ${theme} new task + notify menu + update centre (D29/D30/D31): ${notifyProblems.length ? "FAIL" : "OK"}`,
    );
    if (notifyProblems.length) failures++;

    // D6 rev: the side panel — closed by default, a tab workspace when opened, and honest about
    // the views it does not have. Runs against the pinned empty state, like the first screen.
    const panelProblems = [];
    await checkPanelStructure(page, theme, panelProblems);
    for (const problem of panelProblems) console.log(`  ✖ ${problem}`);
    console.log(`THEME ${theme} side panel: ${panelProblems.length ? "FAIL" : "OK"}`);
    if (panelProblems.length) failures++;

    // Step 18 (D32): the 终端 tab in both of its real states — the honest admission in this
    // window (no pty) and the wired-up tab (shell/cwd facts, output, keystrokes, kill) driven
    // through the terminal seam. See the section header for why the fake pty is a fake.
    const terminalProblems = await checkTerminalTab(page, browser, theme);
    for (const problem of terminalProblems) console.log(`  ✖ ${problem}`);
    console.log(`THEME ${theme} terminal tab (D32): ${terminalProblems.length ? "FAIL" : "OK"}`);
    if (terminalProblems.length) failures++;

    // 阶段 17m (Owner 2026-09-21): the top-right overview HUD + the panel's permanent 概览 head —
    // six standing facts readable without opening anything, on a card that floats instead of
    // taking layout. Both themes, both states screenshotted.
    const hudProblems = await checkHud(browser, theme);
    for (const problem of hudProblems) console.log(`  ✖ ${problem}`);
    console.log(`THEME ${theme} overview HUD (17m): ${hudProblems.length ? "FAIL" : "OK"}`);
    if (hudProblems.length) failures++;

    // 本地档 (17q): the offer made about this machine — readings with their commands, the
    // pre-download estimate, and the honest "this machine cannot take it" state (twice over).
    const localTierProblems = await checkLocalTier(browser, theme);
    for (const problem of localTierProblems) console.log(`  ✖ ${problem}`);
    console.log(`THEME ${theme} local tier (17q): ${localTierProblems.length ? "FAIL" : "OK"}`);
    if (localTierProblems.length) failures++;

    // 真机形态 (step 8 / D18–D19): the tauri-overlay layout the owner's screenshot came from —
    // the rail header has to fit inside the rail, the first screen has to be one centred group,
    // and an empty conversation has to render no head. This is the ONE section every earlier
    // green run could not see, so it gets its own line in the report.
    const overlayProblems = await checkOverlayForm(browser, theme);
    for (const problem of overlayProblems) console.log(`  ✖ ${problem}`);
    console.log(`THEME ${theme} real-app form (overlay): ${overlayProblems.length ? "FAIL" : "OK"}`);
    if (overlayProblems.length) failures++;

    // Step 9: the same overlay layout at the small sizes — the hero must not slide into the rail
    // or off the bottom of a short window (see NARROW_VIEWPORTS for why this is a防退化 gate).
    const narrowProblems = await checkNarrowWindows(browser, theme);
    for (const problem of narrowProblems) console.log(`  ✖ ${problem}`);
    console.log(`THEME ${theme} first screen at small sizes: ${narrowProblems.length ? "FAIL" : "OK"}`);
    if (narrowProblems.length) failures++;

    // The rest of the run uses the live backend (a stubbed "no sessions" world would hide
    // whether the panel is genuinely reachable).
    await page.unroute("**/v1/sessions*");
    await page.unroute("**/v1/workspaces/recent");
    await page.unroute("**/v1/personas");
    await page.unroute("**/v1/sessions/*/artifacts");

    // The 连接器 row must land on the EXISTING connectors panel (the surface that already carries
    // the 连接器 and MCP 服务器 tabs) — not on a new page built for this step. Checked BEFORE the
    // KDNA workspace, while the conversation surface is still selected.
    if (await clickIfVisible(page, '[data-testid="nav-connectors"]', "connectors nav")) {
      await page.screenshot({ path: path.join(OUT, `${theme}-04-connectors.png`) });
      const connectorsBody = (await page.locator("body").innerText().catch(() => "")) || "";
      for (const expected of ["连接器", "MCP 服务器"]) {
        if (!connectorsBody.includes(expected)) {
          console.log(`  ✖ ${theme}: the 连接器 entry is not the connectors panel (missing ${expected})`);
          failures++;
        }
      }
    } else {
      console.log(`  ✖ ${theme}: the 连接器 row is not clickable`);
      failures++;
    }

    // The panel is reached the way a user reaches it: the rail's mode switch (D20 — it replaced
    // the 「KDNA 资产」 nav row). (This used to look for the panel's own "KDNA Assets" title, which
    // only exists AFTER the panel is open — so the step silently skipped and the screenshots never
    // showed the panel.)
    // The KDNA create form is a first-class surface of this gate (step 4 in the header). Both the
    // panel door and the create control are therefore HARD requirements: `clickIfVisible` returns
    // false on a miss and its result used to be dropped on the floor, so a build where the door
    // never opened — or the form silently stopped rendering — still produced a screenshot of
    // whatever screen happened to be underneath and reported the theme OK. Audit fix 2026-09-19
    // (P1.4). The pattern is the same one this file already uses for the 连接器 entry above.
    if (!(await clickIfVisible(page, '[data-testid="rail-mode-kdna"]', "KDNA panel"))) {
      console.log(`  ✖ ${theme}: the KDNA panel door is not clickable — the create form cannot be reached`);
      failures++;
    }
    await page.screenshot({ path: path.join(OUT, `${theme}-02-kdna-panel.png`) });
    if (await clickIfVisible(page, '[data-testid="nav-kdna-create"]', "create form")) {
      if (!(await waitVisible(page, '[data-testid="kdna-creation"]')) ||
          (await page.locator('[data-testid="app-root"]').getAttribute("data-surface")) !== "kdna") {
        console.log(`  ✖ ${theme}: the create entry did not select the KDNA creation surface`);
        failures++;
      }
      for (const id of ["materials", "personal", "interview", "research"]) {
        if (!(await page.locator(`[data-testid="kdna-start-${id}"]`).isVisible().catch(() => false))) {
          console.log(`  ✖ ${theme}: the KDNA creation surface is missing its ${id} entry`);
          failures++;
        }
      }
      if (!(await clickIfVisible(page, '[data-testid="kdna-start-personal"]', "personal judgment input")) ||
          !(await waitVisible(page, '[data-testid="kdna-intent-composer"] textarea')) ||
          !(await clickIfVisible(page, '[data-testid="kdna-back-creation-home"]', "creation input return")) ||
          !(await waitVisible(page, '[data-testid="kdna-creation"]'))) {
        console.log(`  ✖ ${theme}: the KDNA creation input does not open and return through its real controls`);
        failures++;
      }
      await page.screenshot({ path: path.join(OUT, `${theme}-03-kdna-create.png`) });
      if (!(await clickIfVisible(page, '.kdna-workspace-host .page-back[aria-label="返回 KDNA 首页"]', "creation return icon")) ||
          !(await waitVisible(page, '.kdna-workspace-host [data-testid="kdna-empty"]')) ||
          (await page.locator('[data-testid="app-root"]').getAttribute("data-surface")) !== "kdna" ||
          await page.locator('[data-testid="kdna-creation"]').count()) {
        console.log(`  ✖ ${theme}: the creation return icon did not restore the KDNA home surface`);
        failures++;
      }
    } else {
      console.log(`  ✖ ${theme}: the KDNA create form did not open — nothing to render was verified`);
      failures++;
    }

    // Layout + i18n assertions on whatever screen we ended on.
    const checks = await page.evaluate(({ keyReSrc, darwin }) => {
      const keyRe = new RegExp(keyReSrc);
      const vw = window.innerWidth;
      const out = {
        horizontalOverflow: document.documentElement.scrollWidth > vw,
        buttonsClipped: 0,
        buttonsTiny: 0,
        zeroSizeVisibleText: 0,
        rawI18nKeys: [],
        mojibake: /[�]|Ã|â€/.test(document.body.innerText),
        hasChinese: /[一-鿿]/.test(document.body.innerText),
        bgColor: getComputedStyle(document.body).backgroundColor,
      };
      document.querySelectorAll("button").forEach((b) => {
        const r = b.getBoundingClientRect();
        if (r.width === 0 && r.height === 0) return;
        if (r.right > vw + 1) out.buttonsClipped++;
        const text = (b.textContent || "").trim();
        const fs = parseFloat(getComputedStyle(b).fontSize) || 0;
        // macOS fonts render tighter than the ubuntu base image, so a fixed
        // 20px floor flags every compact caption/toggle button (12-13px fonts,
        // ~18-19.5px hit boxes) as "tiny" even though the text is whole and
        // the control is tappable. On darwin judge semantics instead:
        //   - a text button is tiny only when its height is below its font
        //     size (the glyphs are being squeezed/clipped);
        //   - an icon-only button is tiny only below 10px (untappable).
        // Non-darwin keeps the original absolute 20px floor, unchanged.
        if (r.height > 0) {
          const tiny = darwin
            ? (text.length > 0 ? r.height < fs : r.height < 10)
            : r.height < 20;
          if (tiny) out.buttonsTiny++;
        }
      });
      document.querySelectorAll("*").forEach((el) => {
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        // `display !== "none"` only looks at the element ITSELF: every descendant of a
        // `display:none` subtree still reports its own display value (block/inline/…) while
        // measuring 0×0, so a hidden column used to be counted as a pile of zero-size visible
        // text. `checkVisibility()` asks the question the check actually means ("is this box
        // rendered at all?"), which is what step 10's KDNA mode needs now that the conversation
        // column is kept mounted-but-hidden behind the panel.
        const rendered = typeof el.checkVisibility === "function"
          ? el.checkVisibility()
          : el.getClientRects().length > 0;
        if (rendered && s.display !== "none" && el.children.length === 0 && el.textContent.trim().length > 2 && (r.width < 4 || r.height < 4)) {
          out.zeroSizeVisibleText++;
        }
      });
      document.body.innerText.split("\n").forEach((l) => {
        if (keyRe.test(l)) out.rawI18nKeys.push(l.trim().slice(0, 80));
      });
      return out;
    }, { keyReSrc: KEY_RE.source, darwin: process.platform === "darwin" });

    summary[theme] = { ...checks, pageErrors: errors };
    const bad =
      checks.horizontalOverflow || checks.buttonsClipped || checks.buttonsTiny ||
      checks.zeroSizeVisibleText || checks.rawI18nKeys.length || checks.mojibake ||
      !checks.hasChinese || errors.length;
    if (bad) failures++;
    console.log(`THEME ${theme}: ${bad ? "FAIL" : "OK"}`);
    await ctx.close();
  }

  await browser.close();
  console.log(JSON.stringify(summary, null, 2));
  console.log(`Screenshots → ${OUT}`);
  if (failures) await printDiag(OUT);
  process.exit(failures ? 1 : 0);
})().catch(async (e) => {
  console.error("HARNESS FAIL", e);
  // Name it in the evidence block too: a run that dies before/between sections must not read as
  // "0 failing assertion(s)" with the only real cause sitting on an unrelated line.
  DIAG.harness.push(
    `${(e && e.name) || "Error"}: ${String((e && e.message) || e).split("\n")[0].slice(0, 300)}`,
  );
  try { await printDiag(OUT); } catch { /* the run may have died before OUT existed */ }
  process.exit(2);
});
