/** **F-21 · 字号档位与"低于标尺"的冻结账**（2026-09-27 第 39 回合）。
 *
 * 口径（一句可复核的话）：**正文级最小 ＝ caption（12px）**；**唯一更小的一档 ＝ micro（11px）**，
 * 只给**元信息**（时间戳／键盘提示／hover 动作行／徽标内的小字）。所以：
 *
 *   · `>= 12px` 是正文区，不属于本闸门；
 *   · **`11px` 是合法档位**（取 `var(--text-micro)` 或 Tailwind 的 `text-micro`）；
 *   · **`11 < v < 12`（碎片档，今天全是 11.5）与 `v < 11` 的字面值 ⇒ 必须逐条在冻结账里**；
 *   · 冻结账**只许变短**：多一条（新增了档位外的裸 px 字号）⇒ 红；少一条（修好了却忘了剪账）⇒ 也红。
 *
 * 两类**放行**（方案里点名"不动"，写在 `ALLOW` 里并给出理由）：
 *   1. **演示 mock**：`.hiw-*` 那一族是"把 Slack 窗口按 1:1 缩小画进演示框"的画面（35 处 <12px），
 *      它的字号是**画面的一部分**，不是我们的排版；
 *   2. **图标字形**：用 font-size 设一个**字形**（`▼`／`●`／`✓`）而不是文字的地方。
 *
 * 本模块是**纯函数 + 冻结数据**：不读盘、不依赖 cwd，喂一组 `{path, text}` 就能判（自测就是这么注入的）。
 *
 * ⚠️ **这份闸门只管"档位合法"，不管"该用哪一档"**（2026-09-27 第 43 回合补写）：`11px`（micro）与
 * `12px`（caption）**都合法**，所以"**该 12 的地方写了 11**"它**拦不住**——V run98 复量到的
 * `InboxItemCard.tsx:374`（同一句「仅在本机执行」在审批卡走 12、在收件箱卡走 11）就是这么漏过去的。
 * **"该用哪一档"由两样东西核**：① **同句同档**（本文件下面的 `SHARED_TEXT_TIERS`：同一句话在所有
 * 渲染点必须同一档）；② **逐处归属表**（`docs/experience-evolution/f21-font-size-inventory-20260927.md`
 * §四／§五：每一处写清目标档位与理由）。**闸门 + 归属表 + 同句同档**三件一起才叫"字号有规范"。
 */

/** 小字号的两档。`micro` 是唯一的更小档。 */
export const FONT_TIERS = { micro: 11, caption: 12 };

/** 选择器命中这些 ⇒ 当作"演示 mock"，整块放行（字号是画面的一部分）。 */
export const CSS_MOCK_ALLOW = [/(^|[\s,>+~])\.hiw-/];

/** TSX 里的**字形**放行（键＝`文件 :: text-[Npx]`，值＝一句话理由）。 */
export const TSX_GLYPH_ALLOW = {
  "src/components/connectors/SlackHowItWorks.tsx :: text-[9px]": "▼ 展开箭头（字形，不是文字）",
  "src/components/Transcript.tsx :: text-[10px]": "● 状态点（字形，不是文字）",
  "src/components/KdnaMcpPanel.tsx :: text-[10px]": "✓/! 徽标字形（aria-hidden）",
};

/** 冻结账：键＝`文件 :: 选择器 :: 值`（CSS）或 `文件 :: text-[Npx]`（TSX），值＝出现次数。**只许变短。** */
export const SUB_CAPTION_FONT_CENSUS = {
  // **空**（2026-09-27 第 41 回合 · 批 3 落完）：低于 caption 的**文字**已经全部归到 micro（11）或
  // caption（12）。现码里还低于 12px 的只剩两类，都走上面的**放行名单**：
  //   · **图标字形**（`▼`／`●`／`✓`，设的是字形不是文字）；
  //   · **演示 mock**（`.hiw-*` 那 35 处：Slack 窗口的 1:1 缩小画）。
  // 这份账**只许变短**——留空就是它的终点；再往里加条目＝把碎片档放回来（闸门会红）。
};

/** 去掉 CSS 注释（注释里的 px 不是声明）。 */
const stripCssComments = (text) => text.replace(/\/\*[\s\S]*?\*\//g, (m) => m.replace(/[^\n]/g, " "));

/** 选一个"最近的非 at-rule 选择器"——本闸门只用到它的**前缀**（`.hiw-`／`.turn-history-ts` 这类）。 */
function cssFontSizes(text) {
  const clean = stripCssComments(text);
  const out = [];
  const stack = [];
  let buf = "";
  let line = 1;
  let declLine = 1;
  for (let i = 0; i < clean.length; i++) {
    const ch = clean[i];
    if (ch === "\n") line++;
    if (ch === "{") {
      stack.push((buf || "").trim().replace(/\s+/g, " "));
      buf = "";
      declLine = line;
      continue;
    }
    if (ch === "}") {
      const owner = stack.filter((s) => !s.startsWith("@")).slice(-1)[0] || "";
      for (const [k, raw] of buf.split("\n").entries()) {
        const m = raw.match(/font-size:\s*([0-9.]+)px/);
        if (m) out.push({ value: parseFloat(m[1]), selector: owner, line: declLine + k });
      }
      stack.pop();
      buf = "";
      continue;
    }
    buf += ch;
  }
  return out;
}

/** 纯判据：喂一组 `{path, text}` ⇒ 返回问题清单（空 = 绿）。 */
export function checkFontTiers(files) {
  const problems = [];
  const actual = new Map();
  const bump = (key) => actual.set(key, (actual.get(key) || 0) + 1);

  for (const { path, text } of files) {
    if (path.endsWith(".css")) {
      for (const { value, selector } of cssFontSizes(text)) {
        if (value >= FONT_TIERS.caption) continue;
        if (CSS_MOCK_ALLOW.some((re) => re.test(selector))) continue;   // 演示 mock：整块放行
        if (value === FONT_TIERS.micro) continue;                       // micro 是合法档位（元信息）
        bump(`${path} :: ${selector} :: ${value}`);
      }
      continue;
    }
    // TS/TSX：Tailwind 的任意值字号
    for (const m of text.matchAll(/text-\[([0-9.]+)px\]/g)) {
      const raw = m[1];
      const value = parseFloat(raw);
      if (value >= FONT_TIERS.caption || value === FONT_TIERS.micro) continue;
      const key = `${path} :: text-[${raw}px]`;
      if (TSX_GLYPH_ALLOW[key]) continue;                                // 图标字形：放行
      bump(key);
    }
  }

  for (const [key, count] of actual) {
    const frozen = SUB_CAPTION_FONT_CENSUS[key];
    if (frozen === undefined) {
      problems.push(
        `UI_FONT_OFF_TIER: ${key} —— 档位外的裸 px 字号（低于 caption＝12px，且不是 micro＝11px）。` +
        `请取 var(--text-micro)／var(--text-caption)（或 Tailwind 的 text-micro／text-caption）；` +
        `确实要留（图标字形／演示 mock）就写进 scripts/font_scale_census.mjs 的放行名单并说明理由。`,
      );
    } else if (count > frozen) {
      problems.push(`UI_FONT_OFF_TIER: ${key} —— 冻结账里是 ${frozen} 处，现在 ${count} 处（只许变短）。`);
    } else if (count < frozen) {
      problems.push(
        `UI_FONT_CENSUS_STALE: ${key} —— 冻结账里是 ${frozen} 处，现在只剩 ${count} 处：` +
        `修好了就把它从 scripts/font_scale_census.mjs 里剪掉（这份账只许变短）。`,
      );
    }
  }
  for (const key of Object.keys(SUB_CAPTION_FONT_CENSUS)) {
    if (!actual.has(key)) {
      problems.push(
        `UI_FONT_CENSUS_STALE: ${key} —— 这一条已经不在码里了（修好或删掉了）：` +
        `请从 scripts/font_scale_census.mjs 的冻结账里剪掉。`,
      );
    }
  }
  return problems;
}

/** **同一句话必须同一档**（F-21 · 2026-09-27 第 43 回合）。
 *
 * 为什么单列一条：`checkFontTiers` 只管"档位**合法**"——`11px` 与 `12px` 都合法，所以
 * "**同一句话在两处各写了一遍、一档 11 一档 12**"它**拦不住**（V run98 复量到的
 * `InboxItemCard.tsx:374` 正是这么漏的：同一句「仅在本机执行」在审批卡走 caption、在收件箱卡走 micro）。
 *
 * 判据：每组＝**一句（或一类）同源的短句** ＋ 它的**全部渲染点**；每个渲染点只声明"**去哪儿读它的档位**"
 * （一个捕获出档位来源的正则），检查器把它**解析成 px 数**再与这一组声明的档位比对 ⇒
 * 任一处不一致（或结构改了读不到）都报红。
 *
 * **每组还声明"这一句该用哪一档"**（来源＝逐处归属表 §四／§五）⇒ 这条闸门同时挡住两种改坏：
 * ① **一处偷偷换档**（与声明不符 ⇒ 红）；② **整句一起换档却不改声明**（同样与声明不符 ⇒ 红）。
 * 真要改一句的档位 ⇒ **连声明一起改**（＝一次有意的、可复核的决定），不要在某一处顺手改。
 */
export const SHARED_TEXT_TIERS = [
  {
    sentence: "范围说明（「仅在本机执行」／「将离开本机 → …」／「saves to Settings ▸ Skills」——都来自 scopeNote().text）",
    tier: 12,
    sites: [
      {
        at: "src/styles.css :: .approval-scope（审批卡那一处）",
        file: "src/styles.css",
        pattern: /\.approval-scope\s*\{[^}]*font-size:\s*([^;]+);/s,
      },
      {
        at: "src/components/InboxItemCard.tsx（收件箱卡那一处）",
        file: "src/components/InboxItemCard.tsx",
        pattern: /className=\{"(text-[A-Za-z0-9.[\]-]+) whitespace-nowrap pt-0\.5 /,
      },
    ],
  },
  {
    sentence: "时间戳（同一种元信息，三处渲染点）",
    tier: 11,
    sites: [
      {
        at: "src/styles.css :: .msg-when（消息时间）",
        file: "src/styles.css",
        pattern: /\.msg-when\s*\{[^}]*font-size:\s*([^;]+);/s,
      },
      {
        at: "src/styles.css :: .turn-history-ts（历史里的时间）",
        file: "src/styles.css",
        pattern: /\.turn-history-ts\s*\{[^}]*font-size:\s*([^;]+);/s,
      },
      {
        at: "src/components/ConnectorMessageCard.tsx :: <time>（连接器卡片的时间）",
        file: "src/components/ConnectorMessageCard.tsx",
        pattern: /<time className="ml-auto (text-\[[0-9.]+px\]) /,
      },
    ],
  },
];

/** 档位名 → px。名字来自 `styles.css` 的 `--text-*` 与 Tailwind 的 `text-*`。 */
const TIER_PX = { micro: 11, caption: 12, body: 14, title: 24, display: 40 };

/** 把"档位来源"解析成 px 数：`var(--text-caption)`／`text-caption`／`text-[11px]` 都认。 */
export function resolveTierPx(raw) {
  const s = String(raw).trim();
  const varMatch = s.match(/^var\(--text-([a-z]+)\)$/);
  if (varMatch) return TIER_PX[varMatch[1]] ?? NaN;
  const cls = s.match(/^text-([a-z]+)$/);
  if (cls) return TIER_PX[cls[1]] ?? NaN;
  const arb = s.match(/^text-\[([0-9.]+)px\]$/);
  if (arb) return parseFloat(arb[1]);
  const px = s.match(/^([0-9.]+)px$/);
  if (px) return parseFloat(px[1]);
  return NaN;
}

/** 纯判据：同一句话的所有渲染点必须同一档。喂 `{path,text}[]` ⇒ 问题清单（空 = 绿）。 */
export function checkSharedTextTiers(files) {
  const byPath = new Map(files.map((f) => [f.path, f.text]));
  const problems = [];
  for (const group of SHARED_TEXT_TIERS) {
    for (const site of group.sites) {
      const text = byPath.get(site.file);
      if (text === undefined) {
        problems.push(`UI_SHARED_TEXT_MISSING: ${site.at} —— 读不到 ${site.file}（同一句话：${group.sentence}）`);
        continue;
      }
      const hit = text.match(site.pattern);
      if (!hit) {
        problems.push(
          `UI_SHARED_TEXT_DRIFT: ${site.at} —— 读不出这一处的档位（结构/文案改了？同一句话：${group.sentence}）`,
        );
        continue;
      }
      const tier = resolveTierPx(hit[1]);
      if (!Number.isFinite(tier)) {
        problems.push(`UI_SHARED_TEXT_DRIFT: ${site.at} —— 档位写法不认识：${hit[1]}`);
        continue;
      }
      if (tier !== group.tier) {
        problems.push(
          `UI_SHARED_TEXT_TIER: ${site.at} —— 这一处是 ${tier}px，而同一句话的其它渲染点是 ` +
          `${group.tier}px（**同一句话必须同一档**；改档要连这一组一起改）`,
        );
      }
    }
  }
  return problems;
}
