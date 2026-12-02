// Regenerates the Tauri packaging icons in kdna-work/surfaces/gui/src-tauri/icons/
// from the brand SVG source (icon-render.html), via Playwright screenshots.
// Sizes that exist in app-icons/ are copied verbatim; the rest are rendered fresh.
// Run: node brand/gen-app-icons.mjs   (needs the gui's node_modules for playwright)

import { createRequire } from "node:module";
import { copyFileSync, mkdirSync, readFileSync, writeFileSync, rmSync, existsSync } from "node:fs";
import { execSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const brandDir = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.dirname(brandDir);
const guiDir = path.join(repoRoot, "kdna-work", "surfaces", "gui");
const iconsDir = path.join(guiDir, "src-tauri", "icons");
const appIcons = path.join(brandDir, "app-icons");
const tmpDir = path.join(brandDir, ".icon-tmp");

const requireGui = createRequire(path.join(guiDir, "package.json"));
const { chromium } = requireGui("@playwright/test");

const RENDER_SIZES = [24, 30, 44, 50, 71, 89, 107, 142, 150, 284, 310];

mkdirSync(tmpDir, { recursive: true });

const browser = await chromium.launch();
const page = await browser.newPage();
for (const s of RENDER_SIZES) {
  await page.setViewportSize({ width: s, height: s });
  await page.goto("file://" + path.join(brandDir, "icon-render.html") + "?v=full&s=" + s);
  await page.waitForTimeout(50);
  await page.screenshot({ path: path.join(tmpDir, s + ".png"), omitBackground: true });
}
await browser.close();

const copyApp = (size, dest) =>
  copyFileSync(path.join(appIcons, "kdnawork-icon-" + size + ".png"), path.join(iconsDir, dest));
const copyRendered = (size, dest) =>
  copyFileSync(path.join(tmpDir, size + ".png"), path.join(iconsDir, dest));

copyApp(32, "32x32.png");
copyApp(64, "64x64.png");
copyApp(128, "128x128.png");
copyApp(256, "128x128@2x.png");
copyApp(512, "icon.png");
copyRendered(30, "Square30x30Logo.png");
copyRendered(44, "Square44x44Logo.png");
copyRendered(71, "Square71x71Logo.png");
copyRendered(89, "Square89x89Logo.png");
copyRendered(107, "Square107x107Logo.png");
copyRendered(142, "Square142x142Logo.png");
copyRendered(150, "Square150x150Logo.png");
copyRendered(284, "Square284x284Logo.png");
copyRendered(310, "Square310x310Logo.png");
copyRendered(50, "StoreLogo.png");

// icon.icns via iconutil (macOS)
const iconset = path.join(tmpDir, "icon.iconset");
mkdirSync(iconset, { recursive: true });
const icnsMap = [
  [16, "icon_16x16.png"],
  [32, "icon_16x16@2x.png"],
  [32, "icon_32x32.png"],
  [64, "icon_32x32@2x.png"],
  [128, "icon_128x128.png"],
  [256, "icon_128x128@2x.png"],
  [256, "icon_256x256.png"],
  [512, "icon_256x256@2x.png"],
  [512, "icon_512x512.png"],
  [1024, "icon_512x512@2x.png"],
];
for (const [size, name] of icnsMap) {
  copyFileSync(path.join(appIcons, "kdnawork-icon-" + size + ".png"), path.join(iconset, name));
}
execSync(`iconutil -c icns "${iconset}" -o "${path.join(iconsDir, "icon.icns")}"`);

// icon.ico: PNG-in-ICO container (valid on Windows Vista+)
const icoSizes = [16, 24, 32, 48, 64, 256];
const pngs = icoSizes.map((s) => {
  const src =
    s === 24
      ? path.join(tmpDir, "24.png")
      : path.join(appIcons, "kdnawork-icon-" + s + ".png");
  return readFileSync(src);
});
const header = Buffer.alloc(6);
header.writeUInt16LE(0, 0);
header.writeUInt16LE(1, 2);
header.writeUInt16LE(icoSizes.length, 4);
const dir = Buffer.alloc(16 * icoSizes.length);
let offset = header.length + dir.length;
icoSizes.forEach((s, i) => {
  const o = i * 16;
  dir.writeUInt8(s >= 256 ? 0 : s, o);
  dir.writeUInt8(s >= 256 ? 0 : s, o + 1);
  dir.writeUInt8(0, o + 2);
  dir.writeUInt8(0, o + 3);
  dir.writeUInt16LE(1, o + 4);
  dir.writeUInt16LE(32, o + 6);
  dir.writeUInt32LE(pngs[i].length, o + 8);
  dir.writeUInt32LE(offset, o + 12);
  offset += pngs[i].length;
});
writeFileSync(path.join(iconsDir, "icon.ico"), Buffer.concat([header, dir, ...pngs]));

// tray: menubar black template (black + alpha, macOS tints) → raw RGBA for lib.rs
const trayPng = path.join(brandDir, "menubar-icons", "kdnawork-menubar-44.png");
copyFileSync(trayPng, path.join(iconsDir, "tray.png"));
execSync(
  `ffmpeg -y -loglevel error -i "${path.join(iconsDir, "tray.png")}" -f rawvideo -pix_fmt rgba "${path.join(iconsDir, "tray.rgba")}"`,
);

rmSync(tmpDir, { recursive: true, force: true });
console.log("icons generated:", existsSync(path.join(iconsDir, "icon.icns")), existsSync(path.join(iconsDir, "icon.ico")));
