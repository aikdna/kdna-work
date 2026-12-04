// i18n completeness ratchet: user-visible literal English must not live in
// component sources. Scans for the two leak classes that survived the manual
// sweeps — literal `title=` / `aria-label=` / `placeholder=` attributes and
// title-case English JSX text nodes — and fails on anything not allowlisted.
// The list only shrinks: to fix a violation, move the string into locales and
// render it via t(). Brand/technical strings that are intentionally unlocalized
// live in ALLOW (keep it tight; it is reviewed, not a dump yard).
import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { zh } from "./locales/zh";

function locateSrc(): string {
  let dir = process.cwd();
  for (let i = 0; i < 8; i++) {
    const p = resolve(dir, "src/styles.css");
    if (existsSync(p)) return resolve(dir, "src");
    const up = resolve(dir, "kdna-work/surfaces/gui/src/styles.css");
    if (existsSync(up)) return dirname(up);
    const next = dirname(dir);
    if (next === dir) break;
    dir = next;
  }
  throw new Error("could not locate src/ from " + process.cwd());
}

const SRC = locateSrc();

function tsxFiles(dir: string): string[] {
  const out: string[] = [];
  for (const e of readdirSync(dir)) {
    const p = resolve(dir, e);
    const st = statSync(p);
    if (st.isDirectory()) out.push(...tsxFiles(p));
    else if (/\.(tsx|ts)$/.test(e) && !/\.(test|d)\.ts/.test(e)) out.push(p);
  }
  return out;
}

// Every `.ts`/`.tsx` under `src/` (tests included — a key a test pins is still "in use").
// The caller filters `locales/` out: a key must not be referenced *by the dictionary itself*.
function allSrcFiles(dir: string): string[] {
  const out: string[] = [];
  for (const e of readdirSync(dir)) {
    const p = resolve(dir, e);
    const st = statSync(p);
    if (st.isDirectory()) out.push(...allSrcFiles(p));
    else if (/\.(ts|tsx)$/.test(e)) out.push(p);
  }
  return out;
}

/** Dotted leaf paths of a locale dictionary (objects nest, values are strings). */
function leafKeys(obj: unknown, prefix = ""): string[] {
  const out: string[] = [];
  if (obj && typeof obj === "object" && !Array.isArray(obj)) {
    for (const [k, v] of Object.entries(obj as Record<string, unknown>)) {
      const path = prefix ? `${prefix}.${k}` : k;
      if (v && typeof v === "object" && !Array.isArray(v)) out.push(...leafKeys(v, path));
      else out.push(path);
    }
  }
  return out;
}

// i18next resolves `<key>_one` / `_other` (…) from `<key>` when the caller passes `count`,
// so a plural leaf counts as referenced when its base key is.
const PLURAL_SUFFIXES = ["_zero", "_one", "_two", "_few", "_many", "_other"];

// 指挥 2026-09-26 裁：本 ratchet 还要覆盖「**零引用 key**」这一类（退役词汇的尸体）。
// 规则：把 `locales/zh.ts` 的每个叶子键拿出来，凡在 `src/**`（**不含 `locales/`**）里
//   ① 没有字面引用（`"k"` ／ `'k'` ／ `` `k` ``），也
//   ② 匹配不到四种动态尾巴（`` `parent.${ `` ／ `` `parent_${ `` ／ `` `parent.$ `` ／ `` `parent_$ ``），也
//   ③ 不是 i18next 复数后缀（见 `PLURAL_SUFFIXES`，其 base 被引用即算被引用）
// 的，记为一条**零引用 key**。
// ⚠️ 这份基线是**实测冻结**的，**大多数不是"确认的尸体"，而是扫描器的盲区**（模板串拼 key、
//    映射表算 key、只在运行时拼出来的族）。所以本测试的用途是**防新增**，不是**判死刑**：
//    · 新增一条零引用 key ⇒ 红（要么用上它，要么把它加进这份基线并写清为什么）；
//    · 基线里某条后来被用上 ⇒ 也红（**只许变短**——逼你剪掉它，别让基线长成垃圾场）。
const ZERO_REF_BASELINE: string[] = [
  "channels.lede", "common.backArrow", "composer.attachPdfTooLarge", "composer.attachReason_count_limit", "composer.attachReason_oversize", "composer.attachReason_pdf_failed",
  "composer.attachReason_pdf_pages", "composer.attachReason_pdf_size", "composer.attachReason_pdf_unchecked", "composer.attachReason_readerror", "composer.attachReason_text_limit", "composer.attachReason_unsupported",
  "composer.modeSegments", "composer.personaDaily", "composer.personaDev", "composer.personaKdna", "composer.personaTask", "conn.mcpSub",
  "create.extractKindAxiom", "create.extractKindBoundary", "create.extractKindRole", "create.extractKindValue", "hud.background", "hud.changesUnknown",
  "hud.dockArtifacts", "hud.dockIdentity", "hud.dockPending", "hud.dockRunning", "hud.noWorkspace", "hud.pending",
  "inbox.disconnected", "inbox.resumedTurn", "mcpSrv.status_authorizing", "mcpSrv.status_configured", "mcpSrv.status_connected", "mcpSrv.status_disabled",
  "mcpSrv.status_needs_auth", "mcpSrv.trust_blocked", "mcpSrv.trust_gated", "mcpSrv.trust_trusted", "packs.facetDomain", "packs.facetFrequency",
  "packs.facetOlder", "packs.facetSoul", "packs.facetSource", "packs.facetThisMonth", "packs.facetThisWeek", "packs.facetTime",
  "packs.facetToday", "packs.facetsSub", "packs.facetsTitle", "packs.title",
  "rail.artifactsSection", "rail.collapseSection", "rail.copyFullPath", "rail.expandSection",
  "rail.narrowPanel", "rail.noViews", "rail.openArtifacts", "rail.openInApp", "rail.openInFiles", "rail.overview",
  "rail.overviewArtifacts", "rail.overviewArtifactsCount", "rail.overviewArtifactsNone", "rail.overviewProgress", "rail.overviewProgressIdle", "rail.overviewProgressRunning",
  /* 剪掉 `rail.tab_artifacts`（2026-09-26）：员工面板里那扇"成果"门现在**字面**用它了
     ——本基线只许变短，用上了就得剪。 */
  "rail.overviewSpace", "rail.reloadPreview", "rail.showFolder", "rail.switchView", "rail.tab_browser",
  /* `rail.tab_project`（2026-09-26 新增）：**在用的**——`RightRail.viewLabel` 用 `rail.tab_${id}`
     拼出来（显示区那扇「项目」门）；扫描器按 `split(".")` 只切出 `["rail","tab_project"]`，
     拼不出 `rail.tab_${` 这个前缀，所以是**盲区**而不是尸体。与上面那几条 `rail.tab_*` 同因。 */
  "rail.tab_project",
  "rail.tab_files", "rail.tab_kdna", "rail.tab_plan", "rail.tab_review", "rail.tab_terminal", "rail.widenPanel",
  "shell.kdnaAssets", "shell.localHwGpuNone", "shell.noConversations", "shell.theme_auto", "shell.theme_dark", "shell.theme_light",
  "tasks.composeNote", "tasks.composePlaceholder", "tasks.deviceNote", "tasks.refused", "tasks.send",
  "tasks.sending", "tasks.sent", "updates.checkFailed", "welcome.createFirst", "welcome.eyebrow", "welcome.intro",
  "welcome.loadSample", "welcome.nextStep", "welcome.openLibrary", "welcome.sampleAsset", "welcome.sovereignty", "welcome.statChangelog",
  "welcome.statStages", "welcome.taskFirst", "welcome.title", "workbench.recent",
];

// Intentionally unlocalized: brand names, technical identifiers, shortcut
// glyphs, code-ish fragments. Lowercase-normalized substring match.
const ALLOW = [
  "kdna", "openworker", "oauth", "mcp", "stdio", "http", "slack", "github",
  "gmail", "gemini", "openai", "anthropic", "ollama", "whisper", "hubspot",
  "granola", "kimi", "obsidian", "feishu", "notion", "cron", "pdf", "csv",
  "google",
  "markdown", "json", "url", "api", "key", "token", "sha", "beta", "⌘",
  "cmd", "ctrl", "alt", "esc", "dm", "ws", "ro", "rw", "vs", "ok",
  // fictional demo proper nouns in the SlackHowItWorks animation (the
  // surrounding UI furniture is localized; names are content, not chrome)
  "priya", "emma", "lumina", "jira", "linear", "#launch-room",
];

const allowed = (s: string) => {
  const low = s.toLowerCase();
  if (/[一-鿿]/.test(s)) return true; // CJK present → localized
  if (s.includes("{{")) return true; // interpolation
  return ALLOW.some((a) => low.includes(a));
};

// A title-case English phrase of ≥2 words ("Choose location", "Grant access").
const ENG_PHRASE = /^[A-Z][a-zA-Z'’-]*(?:\s+[a-zA-Z'’-]+)+[ .…!?]*$/;
// Attribute literal with plain English words ≥3 chars.
const ENG_WORD = /[A-Za-z]{3,}/;

describe("i18n ratchet — no literal English UI strings in components", () => {
  const files = tsxFiles(resolve(SRC, "components")).concat([resolve(SRC, "App.tsx")]);

  it("title/aria-label/placeholder attributes ride t()", () => {
    const offenders: string[] = [];
    for (const f of files) {
      const src = readFileSync(f, "utf8");
      const re = /(?:title|aria-label|placeholder)=("([^"]*)"|\{t\()/g;
      let m: RegExpExecArray | null;
      while ((m = re.exec(src))) {
        if (m[2] === undefined) continue; // {t( form is fine
        const lit = m[2];
        if (!ENG_WORD.test(lit) || allowed(lit)) continue;
        offenders.push(`${f.split("src/")[1]}: ${m[0].slice(0, 60)}`);
      }
    }
    expect(offenders, offenders.join("\n")).toEqual([]);
  });

  it("JSX text nodes are not title-case English phrases", () => {
    const offenders: string[] = [];
    for (const f of files) {
      const src = readFileSync(f, "utf8");
      const re = />([^<>{}\n]+)</g;
      let m: RegExpExecArray | null;
      while ((m = re.exec(src))) {
        const text = m[1].trim();
        if (!ENG_PHRASE.test(text) || allowed(text)) continue;
        offenders.push(`${f.split("src/")[1]}: “${text}”`);
      }
    }
    expect(offenders, offenders.join("\n")).toEqual([]);
  });

  // 指挥 2026-09-26 裁「准开，但只扩**用户可见标签**的扫描面，不把开发者日志／CLI 诊断纳入」。
  // `api.ts` 不渲染 JSX，所以它漏在两条既有规则之外，而它的 **错误文案** 恰恰会被人读到
  // （`SessionGrants.tsx:37`／`InboxView.tsx:205`／`ProviderSetup.tsx:421`／`RightRail.tsx:459`…）。
  // 规则：出现在「抛出/返回错误」位置上的**英文句子**必须走 `i18n.t("api.*")`；以下两类**不算**违规——
  //   ① 机读 token（`account_context_changed`、`assistant_unavailable`…：无空格的小写标识），
  //   ② 传输/诊断形（含 `HTTP ${res.status}` 的手段串，如 `channels: HTTP ${res.status}`）。
  it("api.ts 的错误文案走 i18n（机读 token 与 HTTP 诊断形不算）", () => {
    const src = readFileSync(resolve(SRC, "api.ts"), "utf8");
    const offenders: string[] = [];
    // 例外（已逐条复核，**不是扫描口的放松**）：这四句错误消息的调用方一律 `.catch(() => …)` 丢弃，
    // 界面显示的是调用方自己的产品句 ⇒ 按 2026-09-26 的「只改用户可见面」判定**不是用户可见面**，不翻。
    // 新增任何一条英文句子都会失败，除非它也被证明"到不了用户眼前"。
    const NOT_RENDERED = new Set([
      "the employee roster endpoint did not answer", // EmployeeRosterView.tsx:327 只置 state="error"
      "the employee endpoint did not answer",        // 同上 :348
      "the projects endpoint did not answer",        // projectView.ts:228 只置 state="error"
      "Invalid asset list",                          // KdnaWorkspace.tsx:55 allSettled，只 push 一个 tag
    ]);
    src.split("\n").forEach((line, i) => {
      if (!/new Error\(|error:\s|Error\(/.test(line)) return; // 只查"能被界面读到的错误位"
      if (line.includes("i18n.t(")) return;                   // 已本地化
      // 只认这三种真实形状，避免把代码片段当成字符串（引号会互相配对）。
      const shapes = [
        /new Error\(\s*"([^"\n]{12,})"/g,            // throw new Error("…")
        /new Error\([^"\n]*\|\|\s*"([^"\n]{12,})"/g, // throw new Error(x || "…")
        /error:\s*"([^"\n]{12,})"/g,                 // { ok: false, error: "…" }
      ];
      for (const shape of shapes)
        for (const m of line.matchAll(shape)) {
          const lit = m[1];
          if (!/\s/.test(lit)) continue;                        // 无空格 ⇒ 机读 token
          if (/HTTP/.test(lit)) continue;                       // 传输/诊断形
          if (!/[A-Za-z]{3,}\s+[A-Za-z]{3,}/.test(lit)) continue; // 不足两个英文词 ⇒ 不是句子
          if (NOT_RENDERED.has(lit)) continue;                  // 已核：传播不到界面
          offenders.push(`api.ts:${i + 1}: “${lit}”`);
        }
    });
    expect(offenders, offenders.join("\n")).toEqual([]);
  });

  // 指挥 2026-09-26 裁：本 ratchet 再多一类口子 —— **零引用 key**（退役词汇的尸体不留在词条里）。
  // 规则与基线说明见文件上半的 `ZERO_REF_BASELINE`。这一条**不放宽上面三条**：它只加，不改。
  it("零引用 key 只减不增（退役词汇不留尸体）", () => {
    // 排除 `locales/`（词条不能自己引用自己）与**本文件本身**（这份基线就把这些 key 写在明面上，
    // 否则它会把基线里每一条都当成"已被引用"，`stale` 立刻全红）。
    const files = allSrcFiles(SRC).filter(
      (f) => !f.includes("/locales/") && !f.endsWith("i18nRatchet.test.ts"),
    );
    const blob = files.map((f) => readFileSync(f, "utf8")).join("\n");
    const identifier = /^[\w.-]+$/;
    const literals = new Set(Array.from(blob.matchAll(/(?=(["'`])([\w.-]+)\1)/g), (match) => match[2]));
    const dynamic = Array.from(blob.matchAll(/([\w.-]+)[._]\$/g), (match) => match[1]);
    const hasLiteral = (key: string): boolean => identifier.test(key)
      ? literals.has(key)
      : [`"${key}"`, `'${key}'`, "`" + key + "`"].some((value) => blob.includes(value));

    const referenced = (k: string): boolean => {
      if (hasLiteral(k)) return true;
      const parts = k.split(".");
      for (let i = 1; i <= parts.length; i++) {
        const p = parts.slice(0, i).join(".");
        // 模板串拼 key：`ns.prefix_${…}` 让整族 key 都算被引用。
        if (identifier.test(p) ? dynamic.some((value) => value.endsWith(p))
          : [p + ".$", p + "_$"].some((value) => blob.includes(value))) return true;
      }
      const suffix = PLURAL_SUFFIXES.find((s) => k.endsWith(s));
      return suffix !== undefined && hasLiteral(k.slice(0, -suffix.length));
    };

    const dead = leafKeys(zh).filter((k) => !referenced(k)).sort();
    const novel = dead.filter((k) => !ZERO_REF_BASELINE.includes(k));
    const stale = ZERO_REF_BASELINE.filter((k) => !dead.includes(k));
    expect(
      novel,
      "新增的零引用 key（要么用上它，要么加进 ZERO_REF_BASELINE 并写清为什么）:\n" + novel.join("\n"),
    ).toEqual([]);
    expect(
      stale,
      "基线里这些已不再零引用——请从 ZERO_REF_BASELINE 剪掉（这份基线只许变短）:\n" + stale.join("\n"),
    ).toEqual([]);
  });
});
