// Design audit: extract every computed color/font-size/radius actually rendered,
// and flag anything OFF the design-token palette. Objective measure of style drift.
const path = require("path");
const fs = require("fs");
const GUI = path.join(__dirname, "..", "kdna-work", "surfaces", "gui");
const { chromium } = require(path.join(GUI, "node_modules", "playwright-core"));

const BASE = process.env.GUI_URL || "http://localhost:1420";
const OUT = process.argv[2] || path.join(__dirname, "..", ".design-audit");

// The canonical token palette (light theme hex from styles.css).
const PALETTE = new Set([
  "#f5f6f7","#ffffff","#17191c","#5b616b","#9aa1aa","#e8eaed","#d8dce1",
  "#2563eb","#e9f0fd","#2f7d57","#eef6f0","#cfe6d6","#3f9c5a",
  "#b45309","#fef3c7","#b91c1c","#f9e7e5","#0f766e","#cfebea","#edfafa","#e9ebf0",
  "#1f2227","#1d1b18",
]);
// Known "acceptable" non-token neutrals (transparent, black/white at alpha).
const isTransparent = (c) => /rgba\(\s*\d+,\s*\d+,\s*\d+,\s*0\s*\)/.test(c);

function norm(c) {
  // rgb/rgba -> hex for palette compare (ignore alpha<1, note separately)
  const m = c.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)/);
  if (!m) return { hex: c, alpha: 1 };
  const [r, g, b] = [m[1], m[2], m[3]].map(Number);
  const hex = "#" + [r, g, b].map((x) => x.toString(16).padStart(2, "0")).join("");
  return { hex, alpha: m[4] !== undefined ? parseFloat(m[4]) : 1 };
}

async function auditScreen(page, name) {
  return await page.evaluate(({ palette }) => {
    const PALETTE = new Set(palette);
    const isTransparentSrc = (c) => /rgba\(\s*\d+,\s*\d+,\s*\d+,\s*0\s*\)/.test(c);
    const norm = (c) => {
      let m = c.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)/);
      if (m) {
        const [r, g, b] = [m[1], m[2], m[3]].map(Number);
        const hex = "#" + [r, g, b].map((x) => x.toString(16).padStart(2, "0")).join("");
        return { hex, alpha: m[4] !== undefined ? parseFloat(m[4]) : 1 };
      }
      // color-mix output: color(srgb 0.603922 0.631373 0.666667) or ... / alpha
      m = c.match(/color\(srgb\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)(?:\s*\/\s*([\d.]+))?\)/);
      if (m) {
        const [r, g, b] = [m[1], m[2], m[3]].map((x) => Math.round(parseFloat(x) * 255));
        const hex = "#" + [r, g, b].map((x) => x.toString(16).padStart(2, "0")).join("");
        return { hex, alpha: m[4] !== undefined ? parseFloat(m[4]) : 1 };
      }
      return { hex: c, alpha: 1 };
    };
    const colors = {};       // hex -> count
    const offPalette = {};   // hex -> {count, samples}
    const fontSizes = {};
    const radii = {};
    const families = new Set();
    const vw = window.innerWidth;

    const addOff = (hex, alpha, prop, el) => {
      const key = hex + (alpha < 1 ? `@${alpha}` : "");
      if (!offPalette[key]) offPalette[key] = { count: 0, samples: [] };
      offPalette[key].count++;
      if (offPalette[key].samples.length < 3) {
        offPalette[key].samples.push({
          prop,
          tag: el.tagName.toLowerCase(),
          cls: (el.className && typeof el.className === "string") ? el.className.slice(0, 70) : "",
          text: (el.textContent || "").trim().slice(0, 30),
        });
      }
    };

    document.querySelectorAll("*").forEach((el) => {
      if (el.tagName === "HTML" || el.tagName === "BODY") return;
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0 || r.right < 0 || r.left > vw) return;
      const s = getComputedStyle(el);
      if (s.display === "none" || s.visibility === "hidden") return;

      for (const prop of ["backgroundColor", "color", "borderTopColor"]) {
        const c = s[prop];
        if (!c || isTransparentSrc(c)) continue;
        const { hex, alpha } = norm(c);
        colors[hex] = (colors[hex] || 0) + 1;
        if (!PALETTE.has(hex)) addOff(hex, alpha, prop, el);
      }
      if (el.textContent.trim() || ["INPUT","TEXTAREA","BUTTON"].includes(el.tagName)) {
        fontSizes[s.fontSize] = (fontSizes[s.fontSize] || 0) + 1;
        families.add(s.fontFamily.split(",")[0].trim().replace(/"/g, ""));
      }
      if (s.borderRadius !== "0px") radii[s.borderRadius] = (radii[s.borderRadius] || 0) + 1;
    });

    return { colors, offPalette, fontSizes, radii, families: [...families] };
  }, { palette: [...PALETTE] });
}

async function clickIfVisible(page, selector, name) {
  const loc = page.locator(selector).first();
  try { await loc.waitFor({ state: "visible", timeout: 3000 }); await loc.click(); await page.waitForTimeout(900); return true; }
  catch { return false; }
}

(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();
  await page.addInitScript(() => {
    try { localStorage.clear(); localStorage.setItem("openwork-theme", "light"); localStorage.setItem("openwork-language", "zh"); } catch {}
  });
  await page.goto(BASE, { waitUntil: "networkidle" });
  await page.waitForTimeout(1500);

  const report = {};

  // 1. Home (chat)
  report["01-home"] = await auditScreen(page, "home");
  await page.screenshot({ path: path.join(OUT, "01-home.png") });

  // 2. KDNA panel
  if (await clickIfVisible(page, 'text="KDNA Assets"', "kdna")) {
    report["02-kdna-panel"] = await auditScreen(page, "kdna");
    await page.screenshot({ path: path.join(OUT, "02-kdna-panel.png") });

    // 3. Create form
    if (await clickIfVisible(page, 'button:has-text("创建资产"), button:has-text("+ 创建")', "create")) {
      report["03-kdna-create"] = await auditScreen(page, "create");
      await page.screenshot({ path: path.join(OUT, "03-kdna-create.png") });
      await clickIfVisible(page, 'button:has-text("返回"), button:has-text("取消")', "back");
    }
    // 4. MCP
    if (await clickIfVisible(page, 'button:has-text("MCP 桥接"), button:has-text("MCP")', "mcp")) {
      report["04-kdna-mcp"] = await auditScreen(page, "mcp");
      await page.screenshot({ path: path.join(OUT, "04-kdna-mcp.png") });
      await clickIfVisible(page, 'button:has-text("返回"), button:has-text("Back")', "back");
    }
  }

  await browser.close();

  // Summarize off-palette
  const summary = {};
  for (const [screen, r] of Object.entries(report)) {
    const off = Object.entries(r.offPalette)
      .filter(([hex]) => !["#000000", "#ffffff"].includes(hex.split("@")[0]))
      .sort((a, b) => b[1].count - a[1].count);
    summary[screen] = {
      totalColors: Object.keys(r.colors).length,
      offPaletteCount: off.length,
      topOffPalette: off.slice(0, 15).map(([hex, v]) => ({ hex, count: v.count, sample: v.samples[0] })),
      fontSizes: Object.entries(r.fontSizes).sort((a, b) => b[1] - a[1]).map(([s, c]) => `${s}(${c})`).join(" "),
      radii: Object.entries(r.radii).sort((a, b) => b[1] - a[1]).map(([s, c]) => `${s}(${c})`).join(" "),
      families: r.families,
    };
  }
  fs.writeFileSync(path.join(OUT, "audit.json"), JSON.stringify(summary, null, 2));
  console.log(JSON.stringify(summary, null, 2));
})().catch((e) => { console.error("FAIL", e); process.exit(1); });
