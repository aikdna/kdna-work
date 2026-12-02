/** Tailwind config — mirrors platform/ui-mocks/redesign.html so the app can use the mock's
 *  exact utility classes. Colors map to the CSS custom properties already defined in styles.css
 *  (so light/dark theming flows through one source of truth). */
import path from "node:path";
import { fileURLToPath } from "node:url";

// `content` globs are resolved by Tailwind against the **process cwd**, not against this file, so
// the relative form (`./src/**/*.{ts,tsx}`) silently generated ZERO utilities whenever the tooling
// ran from another directory — e.g. the acceptance harness starts children with cwd = repo root,
// which produced a dev server that served no Tailwind layer at all: cards, badges, flex and gap
// classes all missing, so the app looked "broken" while the built bundle (same config, cwd = this
// directory) was fine. That misdiagnosis is recorded in the WG-10 correction note. Anchoring the
// globs to this file's own directory makes the toolchain cwd-independent, which is the one shared
// cause here — no page needs a local width/offset patch for it.
const HERE = path.dirname(fileURLToPath(import.meta.url));
const abs = (relative) => path.join(HERE, relative).split(path.sep).join("/");

// Tokens are hex CSS vars (shared with styles.css), which Tailwind can't alpha-multiply for
// `/NN` opacity utilities. Wrap each in color-mix so `bg-panel/70` etc. work, while bare
// `var(--x)` usage in styles.css stays intact. (color-mix is supported in the Chromium webview.)
const tok = (name) => ({ opacityValue }) =>
  opacityValue === undefined
    ? `var(${name})`
    : `color-mix(in srgb, var(${name}) calc(${opacityValue} * 100%), transparent)`;

/** @type {import('tailwindcss').Config} */
export default {
  darkMode: ["selector", '[data-theme="dark"]'],
  content: [abs("index.html"), abs("src/**/*.{ts,tsx}")],
  theme: {
    extend: {
      colors: {
        paper: tok("--paper"),
        panel: tok("--panel"),
        ink: tok("--ink"),
        muted: tok("--muted"),
        faint: tok("--faint"),
        line: tok("--line"),
        lineStrong: tok("--line-strong"),
        accent: tok("--accent"),
        accentSoft: tok("--accent-soft"),
        ok: tok("--ok"),
        okSoft: tok("--ok-soft"),
        okLine: tok("--ok-line"),
        okDot: tok("--ok-dot"),
        warnInk: tok("--warn-ink"),
        warnSoft: tok("--warn-soft"),
        danger: tok("--danger"),
        dangerSoft: tok("--danger-soft"),
        tealInk: tok("--teal-ink"),
        tealSoft: tok("--teal-soft"),
        tealLine: tok("--teal-line"),
        solid: tok("--solid"),
        onSolid: tok("--on-solid"),
      },
      fontFamily: {
        sans: ["-apple-system", "BlinkMacSystemFont", "Segoe UI", "Inter", "system-ui", "sans-serif"],
        brand: ["Manrope", "-apple-system", "system-ui", "sans-serif"],
        mono: ["SF Mono", "JetBrains Mono", "Menlo", "monospace"],
      },
      borderRadius: {
        /* design tokens (M1) — mirrors the :root block in styles.css.
           New keys only; Tailwind's defaults stay untouched so existing
           class usage is unaffected. New surfaces reach for these.
           tokcard = card/base radius (14px) — the repo-wide card idiom,
           formerly the non-semantic xl2 literal (xl2 sweep). */
        tok: "var(--radius-sm)",
        tokmd: "var(--radius-md)",
        toklg: "var(--radius-lg)",
        tokxl: "var(--radius-xl)",
        tokcard: "var(--radius-card)",
        pill: "var(--radius-pill)",
      },
      /* ---- design tokens (M1), continued ---- */
      fontSize: {
        display: ["var(--text-display)", { lineHeight: "var(--lh-display)", letterSpacing: "var(--tracking-tight)" }],
        title: ["var(--text-title)", { lineHeight: "var(--lh-title)", letterSpacing: "var(--tracking-tight)" }],
        body: ["var(--text-body)", { lineHeight: "var(--lh-body)" }],
        caption: ["var(--text-caption)", { lineHeight: "var(--lh-caption)" }],
        // **F-21（第 39 回合）**：唯一更小的一档，只给元信息（时间戳／键盘提示／hover 动作行／
        // 徽标内的小字）。`text-[10.5px]` 这类裸 px 从此只许**减少**（见 ui:check:structure 的冻结账）。
        micro: ["var(--text-micro)", { lineHeight: "var(--lh-micro)" }],
      },
      spacing: {
        t1: "var(--space-1)",
        t2: "var(--space-2)",
        t3: "var(--space-3)",
        t4: "var(--space-4)",
        t5: "var(--space-5)",
        t6: "var(--space-6)",
        t7: "var(--space-7)",
        t8: "var(--space-8)",
        t9: "var(--space-9)",
        t10: "var(--space-10)",
        t11: "var(--space-11)",
        t12: "var(--space-12)",
      },
      boxShadow: {
        e1: "var(--shadow-1)",
        e2: "var(--shadow-2)",
        e3: "var(--shadow-3)",
      },
      transitionDuration: {
        fast: "var(--dur-fast)",
        base: "var(--dur-base)",
      },
      transitionTimingFunction: {
        /* the one shared curve (design tokens M1) — ease-tok */
        tok: "var(--ease)",
      },
      maxWidth: { content: "var(--content-max)" },
    },
  },
  plugins: [
    /**
     * **`no-hover` 变体**（第 82 回合）：`@media (hover: none)` ＝ **触屏/无 hover 的设备**。
     *
     * 为什么需要它：行菜单那颗 `⋮` 的既有规范是"**hover 才出现**"（第 26 件立的行规范）。
     * 可**触屏设备上根本没有 hover** ⇒ 那个档位**不可实现**，菜单在那类设备上**永远出不来**。
     * `no-hover:flex` 让调用点能写"**没有 hover 的设备上就显示它**"——**这不是新增常显按钮**，
     * 而是把"不可实现的 hover 档"换成**可达**（鼠标设备上的 hover 语义一个字节没改）。
     */
    ({ addVariant }) => addVariant("no-hover", "@media (hover: none)"),
  ],
};
