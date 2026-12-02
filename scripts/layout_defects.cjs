// Layout defect detector: find concrete layout bugs (truncation, overflow,
// cramped text, misaligned rows, low-contrast text) across KDNA screens.
const path = require("path");
const fs = require("fs");
const GUI = path.join(__dirname, "..", "kdna-work", "surfaces", "gui");
const { chromium } = require(path.join(GUI, "node_modules", "playwright-core"));

const BASE = process.env.GUI_URL || "http://localhost:1420";
const OUT = process.argv[2] || path.join(__dirname, "..", ".layout-defects");

async function clickIfVisible(page, selector) {
  const loc = page.locator(selector).first();
  try { await loc.waitFor({ state: "visible", timeout: 3000 }); await loc.click(); await page.waitForTimeout(900); return true; }
  catch { return false; }
}

function luminance(r, g, b) {
  const a = [r, g, b].map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); });
  return 0.2126 * a[0] + 0.7152 * a[1] + 0.0722 * a[2];
}
function contrast(fg, bg) {
  const l1 = luminance(...fg), l2 = luminance(...bg);
  const [hi, lo] = l1 > l2 ? [l1, l2] : [l2, l1];
  return (hi + 0.05) / (lo + 0.05);
}
function parseRgb(c) {
  let m = c.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
  if (m) return [+m[1], +m[2], +m[3]];
  m = c.match(/color\(srgb\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)/);
  if (m) return [m[1], m[2], m[3]].map((x) => Math.round(parseFloat(x) * 255));
  return null;
}

async function detect(page) {
  return await page.evaluate(() => {
    const defects = [];
    const vw = window.innerWidth;

    function luminance(r, g, b) {
      const a = [r, g, b].map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); });
      return 0.2126 * a[0] + 0.7152 * a[1] + 0.0722 * a[2];
    }
    function contrast(fg, bg) {
      const l1 = luminance(...fg), l2 = luminance(...bg);
      const [hi, lo] = l1 > l2 ? [l1, l2] : [l2, l1];
      return (hi + 0.05) / (lo + 0.05);
    }
    function parseRgb(c) {
      let m = c.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
      if (m) return [+m[1], +m[2], +m[3]];
      m = c.match(/color\(srgb\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)/);
      if (m) return [m[1], m[2], m[3]].map((x) => Math.round(parseFloat(x) * 255));
      return null;
    }

    // Effective bg for contrast: walk up until an opaque bg is found.
    function effectiveBg(el) {
      let cur = el;
      while (cur && cur !== document.documentElement) {
        const bg = getComputedStyle(cur).backgroundColor;
        const m = bg.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)/);
        if (m && (m[4] === undefined || parseFloat(m[4]) > 0.9)) return [+m[1], +m[2], +m[3]];
        const sm = bg.match(/color\(srgb\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)(?:\s*\/\s*([\d.]+))?\)/);
        if (sm && (sm[4] === undefined || parseFloat(sm[4]) > 0.9)) return [sm[1], sm[2], sm[3]].map((x) => Math.round(parseFloat(x) * 255));
        cur = cur.parentElement;
      }
      return [255, 255, 255];
    }

    document.querySelectorAll("*").forEach((el) => {
      if (el.tagName === "HTML" || el.tagName === "BODY") return;
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0 || r.bottom < 0 || r.top > 5000) return;
      const s = getComputedStyle(el);
      if (s.display === "none") return;

      // 1. Horizontal overflow beyond viewport
      if (r.right > vw + 2 && s.position !== "fixed") {
        defects.push({ type: "overflow-x", el: el.tagName, cls: (el.className || "").toString().slice(0, 50), right: Math.round(r.right), vw });
      }

      // 2. Text truncation (ellipsis active + content wider than box)
      if (s.textOverflow === "ellipsis" && el.scrollWidth > el.clientWidth + 1) {
        defects.push({ type: "truncated", text: (el.textContent || "").trim().slice(0, 40), cls: (el.className || "").toString().slice(0, 50) });
      }

      // 3. Low-contrast text (< 3:1 for small text)
      if (el.children.length === 0 && el.textContent.trim()) {
        const fg = parseRgb(s.color);
        const bg = effectiveBg(el);
        if (fg) {
          const c = contrast(fg, bg);
          const size = parseFloat(s.fontSize);
          const threshold = size < 14 ? 4.5 : 3.0;
          if (c < threshold && c > 1.05) {
            defects.push({ type: "low-contrast", ratio: +c.toFixed(2), text: (el.textContent || "").trim().slice(0, 30), size });
          }
        }
      }

      // 4. Button too small to tap (< 28px tall visible button)
      if (el.tagName === "BUTTON" && r.height > 0 && r.height < 28 && !el.disabled) {
        defects.push({ type: "small-button", h: Math.round(r.height), text: (el.textContent || "").trim().slice(0, 30) });
      }
    });

    // Dedupe by type+key
    const seen = new Set();
    return defects.filter((d) => {
      const k = d.type + "|" + (d.text || d.cls || d.el);
      if (seen.has(k)) return false; seen.add(k); return true;
    });
  });
}

(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  const browser = await chromium.launch();
  const report = {};

  for (const theme of ["light", "dark"]) {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const page = await ctx.newPage();
    await page.addInitScript((t) => {
      try { localStorage.clear(); localStorage.setItem("openwork-theme", t); localStorage.setItem("openwork-language", "zh"); } catch {}
    }, theme);
    await page.goto(BASE, { waitUntil: "networkidle" });
    await page.waitForTimeout(1500);

    report[theme + "-home"] = await detect(page);
    if (await clickIfVisible(page, 'text="KDNA Assets"')) {
      report[theme + "-kdna"] = await detect(page);
      if (await clickIfVisible(page, 'button:has-text("创建资产"), button:has-text("+ 创建")')) {
        report[theme + "-create"] = await detect(page);
        await clickIfVisible(page, 'button:has-text("返回"), button:has-text("取消")');
      }
      if (await clickIfVisible(page, 'button:has-text("MCP")')) {
        report[theme + "-mcp"] = await detect(page);
        await clickIfVisible(page, 'button:has-text("返回"), button:has-text("Back")');
      }
    }
    await ctx.close();
  }
  await browser.close();

  fs.writeFileSync(path.join(OUT, "defects.json"), JSON.stringify(report, null, 2));
  for (const [screen, defs] of Object.entries(report)) {
    console.log(`\n=== ${screen} (${defs.length} defects) ===`);
    defs.slice(0, 20).forEach((d) => console.log("  " + JSON.stringify(d)));
  }
})().catch((e) => { console.error("FAIL", e); process.exit(1); });
