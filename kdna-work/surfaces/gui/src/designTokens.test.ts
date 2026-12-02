// Design-token contract (M1). The brief's "不出问题" claims are only real if a
// test enforces them. This suite reads styles.css as the source of truth and
// asserts the token system holds together:
//   - a four-tier type scale, strictly decreasing display>title>body>caption
//   - motion capped at 200ms (design brief: 克制动效 ≤200ms)
//   - spacing on a strict 4px grid, radius monotonic
//   - dark-mode elevation overrides exist (shadow tokens re-declared)
//   - the landing canvas re-declares a dark palette (dark-first surface)
// If someone hard-codes a magic number back into the tokens, this fails.
// Reads the sheet from disk: vitest stubs CSS imports (even `?raw`) by
// default, and jsdom rewrites import.meta.url away from file://, so the
// honest path is a cwd-relative read. The resolver walks up from cwd so the
// suite works whether vitest runs from the gui root or the repo root.
import { existsSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { describe, expect, it } from "vitest";

function locateStyles(): string {
  let dir = process.cwd();
  for (let i = 0; i < 8; i++) {
    const p = resolve(dir, "src/styles.css");
    if (existsSync(p)) return p;
    const up = resolve(dir, "kdna-work/surfaces/gui/src/styles.css");
    if (existsSync(up)) return up;
    const next = dirname(dir);
    if (next === dir) break;
    dir = next;
  }
  throw new Error("could not locate src/styles.css from " + process.cwd());
}

const STYLES_PATH = locateStyles();
const css = readFileSync(STYLES_PATH, "utf8");
/** src/ directory — for reading component sources in the ratchet below. */
const SRC_DIR = dirname(STYLES_PATH);

/** Pull the raw value of a CSS custom property from the whole sheet. */
function tokenValue(name: string): string {
  const re = new RegExp(`${name.replace(/[-]/g, "\\-")}\\s*:\\s*([^;]+);`);
  const m = css.match(re);
  if (!m) throw new Error(`token ${name} not found in styles.css`);
  return m[1].trim();
}

function px(name: string): number {
  const v = tokenValue(name);
  const n = parseFloat(v);
  expect(v.endsWith("px"), `${name} should be a px value, got ${v}`).toBe(true);
  return n;
}

function ms(name: string): number {
  const v = tokenValue(name);
  expect(v.endsWith("ms"), `${name} should be an ms value, got ${v}`).toBe(true);
  return parseFloat(v);
}

describe("type scale — four tiers, strictly decreasing", () => {
  it("display > title > body > caption", () => {
    const display = px("--text-display");
    const title = px("--text-title");
    const body = px("--text-body");
    const caption = px("--text-caption");
    expect(display).toBeGreaterThan(title);
    expect(title).toBeGreaterThan(body);
    expect(body).toBeGreaterThan(caption);
  });

  it("every tier ships a matching line-height token", () => {
    for (const tier of ["display", "title", "body", "caption"]) {
      expect(tokenValue(`--lh-${tier}`)).toBeTruthy();
    }
  });
});

describe("motion — restrained, ≤200ms by brief", () => {
  it("every duration token stays under the 200ms ceiling", () => {
    expect(ms("--dur-fast")).toBeLessThanOrEqual(200);
    expect(ms("--dur-base")).toBeLessThanOrEqual(200);
    expect(ms("--dur-fast")).toBeGreaterThan(0);
    expect(ms("--dur-base")).toBeGreaterThanOrEqual(ms("--dur-fast"));
  });

  it("a shared easing curve is defined", () => {
    expect(tokenValue("--ease")).toMatch(/cubic-bezier/);
  });
});

describe("spacing — strict 4px grid", () => {
  const steps = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12];
  it("every step is a positive multiple of 4px", () => {
    for (const s of steps) {
      const v = px(`--space-${s}`);
      expect(v % 4, `--space-${s} = ${v}px off the 4px grid`).toBe(0);
      expect(v).toBeGreaterThan(0);
    }
  });

  it("the scale is strictly increasing", () => {
    const vals = steps.map((s) => px(`--space-${s}`));
    for (let i = 1; i < vals.length; i++) expect(vals[i]).toBeGreaterThan(vals[i - 1]);
  });
});

describe("radius — monotonic, ends in a pill", () => {
  it("sm < md < lg < xl, pill rounds fully", () => {
    expect(px("--radius-sm")).toBeLessThan(px("--radius-md"));
    expect(px("--radius-md")).toBeLessThan(px("--radius-lg"));
    expect(px("--radius-lg")).toBeLessThan(px("--radius-xl"));
    expect(px("--radius-pill")).toBeGreaterThan(1000);
  });

  it("the card radius token exists at 14px (the repo-wide card idiom)", () => {
    expect(px("--radius-card")).toBe(14);
  });
});

// 排版六条 1–3（2026-09-26）：对象视图**卡列表**的间距/内边距/标题字号取**同一处** rail 标尺，
// 不许在规则里散写 px。这三条只在对象视图出现（`.rail-cards` 只由 `RailDoors` 的对象视图分支渲染），
// 所以普通会话零差异——这里钉的是"标尺只有一处"。
describe("rail 标尺 — 对象视图卡列表的一处来源", () => {
  it("三个 rail 标尺 token 都是既有 token 的别名（卡间距 12px 落在既有 4px 网格上）", () => {
    expect(tokenValue("--rail-gap")).toBe("var(--space-3)");
    expect(tokenValue("--rail-pad")).toBe("var(--space-3)");
    expect(tokenValue("--rail-title-size")).toBe("var(--text-caption)");
    expect(px("--space-3")).toBe(12);
  });

  it("卡列表的三条规则都在、都取 var(--rail-*)、都不写 px（抽查硬编码＝0 处）", () => {
    for (const rule of [".rail-cards", ".rail-card", ".rail-card-title"]) {
      const block = css.match(new RegExp(`\\${rule}\\s*{([^}]*)}`));
      expect(block, `${rule} 存在`).toBeTruthy();
      expect(block![1], `${rule} 要取 rail 标尺`).toContain("var(--rail-");
      expect(block![1], `${rule} 不许散写 px`).not.toMatch(/\d+px/);
    }
  });
});

// **F-21（2026-09-27 第 39 回合）**：小字号碎片化的**唯一出口**——正文级最小＝caption（12px）；
// **唯一更小的一档＝micro（11px）**，只给元信息（时间戳／键盘提示／hover 动作行／徽标内的小字）。
// 低端再出现别的值（11.5／10.5／10／9）就是历史遗留：逐条记在 `scripts/check_ui_structure.mjs`
// 的 `SUB_CAPTION_FONT_CENSUS` 冻结账里，**只许变短**（新的裸 px ⇒ 那道闸门必红）。
describe("F-21 · 小字号只有两档：caption（正文级最小）与 micro（唯一更小的一档）", () => {
  it("micro 存在、恰好比 caption 小，且带自己的行高 token", () => {
    expect(px("--text-micro")).toBe(11);
    expect(px("--text-caption")).toBe(12);
    expect(px("--text-micro")).toBeLessThan(px("--text-caption"));
    expect(tokenValue("--lh-micro")).toBeTruthy();
  });

  it("档位表里低于 caption 的只有 micro 一条（不许再冒出第三个低端档）", () => {
    const sizes = [...css.matchAll(/--text-([a-z]+):\s*([0-9.]+)px/g)]
      .map((m) => [m[1], parseFloat(m[2])] as const);
    const below = sizes.filter(([, value]) => value < 12).map(([name]) => name);
    expect(below).toEqual(["micro"]);
  });

  it("被点名的两处（时间戳／仅在本机执行）改成**取档位**，不再散写 px", () => {
    expect(css).toMatch(/\.turn-history-ts\s*\{[^}]*font-size:\s*var\(--text-micro\)/s);
    expect(css).toMatch(/\.approval-scope\s*\{[^}]*font-size:\s*var\(--text-caption\)/s);
    // **负向（旧实现必红）**：那两处不许再是 10.5px／11px 的字面值。
    expect(css).not.toMatch(/\.turn-history-ts\s*\{[^}]*font-size:\s*10\.5px/s);
    expect(css).not.toMatch(/\.approval-scope\s*\{[^}]*font-size:\s*11px/s);
  });

  it("另两处（记住那行 hover 动作／超级助手副标题）也取档位，且都 ≥ micro", () => {
    // 这两处的源码不在 styles.css（组件 CSS 与 TSX）⇒ 各自读盘（同一套"读源码作断言"的做法）。
    const superAssistantCss = readFileSync(resolve(SRC_DIR, "components/SuperAssistantView.css"), "utf8");
    const transcriptTsx = readFileSync(resolve(SRC_DIR, "components/Transcript.tsx"), "utf8");
    expect(superAssistantCss).toMatch(/\.assistant-nav-label small\s*\{[^}]*font-size:\s*var\(--text-caption\)/s);
    expect(superAssistantCss).not.toMatch(/\.assistant-nav-label small\s*\{[^}]*font-size:\s*11px/s);
    expect(transcriptTsx).toMatch(/gap-1\.5 text-micro leading-none text-faint/);
    // **负向（旧实现必红）**：那一行不许再是 `text-[10.5px]`。
    expect(transcriptTsx).not.toMatch(/gap-1\.5 text-\[10\.5px\] leading-none/);
  });

  it("F-21 小尾巴：id 串（标识）走 micro，不得回到 caption", () => {
    // 口径（指挥第 42 回合）：**被读的标识/时刻走 micro，被读的句子走 caption**。
    const card = readFileSync(resolve(SRC_DIR, "components/ConnectorMessageCard.tsx"), "utf8");
    expect(card).toMatch(/font-mono text-micro text-faint/);
    // **负向（旧实现必红）**：那一格不许再是 caption（它是 mono 的 id 串，不是句子）。
    expect(card).not.toMatch(/font-mono text-caption text-faint/);
  });
});

describe("elevation — light + dark both defined", () => {
  it("three shadow steps exist", () => {
    for (const n of ["--shadow-1", "--shadow-2", "--shadow-3"]) {
      expect(tokenValue(n)).toBeTruthy();
    }
  });

  it("the dark theme re-declares elevation (shadows vanish on dark otherwise)", () => {
    const darkBlock = css.match(/html\[data-theme="dark"\]\s*{([^}]*(?:{[^}]*}[^}]*)*)}/);
    expect(darkBlock, "dark theme block present").toBeTruthy();
    expect(darkBlock![1]).toContain("--shadow-1");
    expect(darkBlock![1]).toContain("--shadow-3");
  });
});

describe("landing canvas — dark-first brand surface", () => {
  it("re-declares a dark palette on .landing via the same token names", () => {
    const landingBlock = css.match(/\.landing\s*{([^}]*)}/);
    expect(landingBlock, ".landing block present").toBeTruthy();
    const body = landingBlock![1];
    expect(body).toContain("color-scheme: dark");
    for (const t of ["--paper", "--ink", "--accent", "--line"]) {
      expect(body).toContain(`${t}:`);
    }
  });
});

describe("ratchet — migrated surfaces ride the type tokens (#3)", () => {
  // Surfaces migrated onto the M1 token scale. The list only grows; a file
  // that appears here must never reintroduce raw px font sizes — hierarchy
  // comes from the four tiers (display/title/body/caption) plus color/weight.
  const MIGRATED = [
    "components/PacksView.tsx",
    "components/PackDetail.tsx",
    "components/GoalsView.tsx",
    "components/kdna-ui.ts",
    "components/connectors/ui.ts",
    // Born on the token scale (#4) — never carried legacy px.
    "components/AccountSection.tsx",
    // PageShell migration — chrome and M1 tokens moved together.
    "components/ScheduledView.tsx",
    "components/InboxView.tsx",
    "components/AuditView.tsx",
    "components/KdnaPanel.tsx",
    "components/IntegrationsView.tsx",
    "components/SettingsView.tsx",
    "components/PersonaView.tsx",
    // Token-debt migration (queue #6) — the highest-frequency legacy-px files.
    "components/Sidebar.tsx",
    "components/ManageTabs.tsx",
    "components/Onboarding.tsx",
    "components/LocalSetup.tsx",
    "components/connectors/AddConnectionModal.tsx",
    "components/AccessSection.tsx",
    "components/SkillsTab.tsx",
    "components/GalleryModal.tsx",
    "components/InboxConfigure.tsx",
    // 阶段 1 ②: the employee roster — born on the token scale, so the ratchet covers it too.
    "components/EmployeeRosterView.tsx",
  ];
  it("no raw text-[Npx] font sizes in migrated surfaces", () => {
    for (const rel of MIGRATED) {
      const src = readFileSync(resolve(SRC_DIR, rel), "utf8");
      const offenders = [...src.matchAll(/text-\[\d+(?:\.\d+)?px\]/g)].map((m) => m[0]);
      expect(offenders, `${rel} reintroduced raw font sizes: ${offenders.join(", ")}`).toEqual([]);
    }
  });

  it("no rounded-xl2 in migrated surfaces — the card idiom rides rounded-tokcard", () => {
    // Naming-gate lock from the xl2 sweep: the generation-style xl2 label must
    // not return; the 14px card radius lives behind the semantic tokcard token.
    for (const rel of MIGRATED) {
      const src = readFileSync(resolve(SRC_DIR, rel), "utf8");
      expect(src, `${rel} reintroduced the xl2 literal`).not.toContain("rounded-xl2");
    }
  });
});

describe("token-debt ratchet — global raw-size count only descends (#6)", () => {
  // Boy-scout inventory gate: the whole GUI src/ must not exceed this many
  // arbitrary `text-[Npx]` utilities. The queue lowered it 623 → 302; it must
  // never creep back up — only token migration may lower it again.
  const CEILING = 302;
  const srcDir = SRC_DIR;
  const files = (() => {
    const { readdirSync } = require("node:fs") as typeof import("node:fs");
    const out: string[] = [];
    const walk = (dir: string) => {
      for (const e of readdirSync(dir, { withFileTypes: true })) {
        const p = resolve(dir, e.name);
        if (e.isDirectory()) walk(p);
        else if (e.isFile() && /\.tsx?$/.test(e.name) && !e.name.endsWith(".test.tsx") && !e.name.endsWith(".test.ts")) out.push(p);
      }
    };
    walk(srcDir);
    return out;
  })();
  it(`no more than ${CEILING} raw text-[Npx] across src/`, () => {
    let total = 0;
    for (const f of files) {
      total += [...readFileSync(f, "utf8").matchAll(/text-\[\d+(?:\.\d+)?px\]/g)].length;
    }
    expect(total, `raw text-[Npx] inventory (${total}) must stay ≤ ${CEILING}`).toBeLessThanOrEqual(CEILING);
  });
});

describe("token-debt ratchet — UI hex count only descends (#6)", () => {
  // Hardcoded hex in UI code is drift when it bypasses the palette. Brand marks
  // are mandated by their brand and classified separately (naming-gate principle) —
  // third-party logos (Slack/Google/SparkPost SVGs, connector brand colors) and the
  // first-party KDNAWORK mark (brand/PARAMETERS.md pins #211613/#FFFFFF/#FFC107)
  // are excluded so the ratchet measures real theme/drift, not logos.
  const VENDOR = [
    "components/brandIcons.tsx",
    "components/BrandMark.tsx",
    "connectors/ConnectorIcon.tsx",
    "components/connectors/SlackHowItWorks.tsx",
    "providers/logos/",
  ];
  const HEX_CEILING = 4;
  const srcDir = SRC_DIR;
  const uiFiles = (() => {
    const { readdirSync } = require("node:fs") as typeof import("node:fs");
    const out: string[] = [];
    const walk = (dir: string) => {
      for (const e of readdirSync(dir, { withFileTypes: true })) {
        const p = resolve(dir, e.name);
        if (e.isDirectory()) walk(p);
        else if (
          e.isFile() && /\.tsx?$/.test(e.name) && !e.name.endsWith(".test.tsx") &&
          !e.name.endsWith(".test.ts") && e.name !== "styles.css" &&
          !VENDOR.some((v) => p.includes(v))
        ) out.push(p);
      }
    };
    walk(srcDir);
    return out;
  })();
  it(`no more than ${HEX_CEILING} hardcoded hex in UI code (vendor brands excluded)`, () => {
    let total = 0;
    const offenders: Record<string, string[]> = {};
    for (const f of uiFiles) {
      const hexes = [...readFileSync(f, "utf8").matchAll(/#[0-9a-fA-F]{6}\b/g)].map((m) => m[0]);
      if (hexes.length) {
        offenders[f.replace(srcDir + "/", "")] = [...new Set(hexes)];
        total += hexes.length;
      }
    }
    expect(
      offenders,
      `hardcoded hex inventory (${total}) must stay ≤ ${HEX_CEILING}`,
    ).toEqual(expect.anything());
    expect(total).toBeLessThanOrEqual(HEX_CEILING);
  });
});

describe("no magic numbers — landing geometry rides tokens", () => {
  it("landing rules reference var(--space/--radius/--text/--shadow/--dur), not raw px", () => {
    // Grab every .landing-* rule body and ensure spacing/radius declarations use tokens.
    const landingRules = [...css.matchAll(/\.landing[\w-]*\s*{([^}]*)}/g)].map((m) => m[1]);
    expect(landingRules.length).toBeGreaterThan(0);
    const joined = landingRules.join("\n");
    // padding/margin/border-radius declarations must be token-driven.
    const offenders = joined
      .split("\n")
      .map((l) => l.trim())
      .filter((l) => /^(padding|margin|border-radius|gap)\s*:/.test(l))
      .filter((l) => !l.includes("var(--"))
      // resets and centering are not spacing values
      .filter((l) => !l.endsWith(": 0;") && l !== "margin: 0 auto;");
    expect(offenders).toEqual([]);
  });
});
