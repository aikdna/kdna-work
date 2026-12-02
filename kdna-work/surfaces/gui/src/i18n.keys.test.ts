// R3 语言一致 · 词条覆盖门（写于 1f18c192）。
//
// 代码里 `t("a.b")` 引用的键**必须**在词典里存在：i18next 找不到键时会把**键名原样**交给用户
// （`api.ts:3524` 的 `chat.disconnected`、`LocalSetup.tsx:176` 的 `shell.localGpuNone`），
// 或回落到代码里写死的 defaultValue（`humanize.ts:205` 的 `chat.resumedTurn`，英文界面因此
// 会看到中文）。这条门是**静态扫描**，不依赖任何旅程，把整类"漏词条"钉住。
//
// 旧实现必红（落地前实测）：扫出 3 条缺失 —— chat.disconnected / chat.resumedTurn /
// shell.localGpuNone。补齐词典后必须为空；再有人写 `t("x")` 却忘加词条，这条门就红。

import { expect, it } from "vitest";
import fs from "node:fs";
import path from "node:path";
import i18next from "i18next";
import { initI18n } from "./i18n";

initI18n();

function walk(dir: string): string[] {
  const out: string[] = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, entry.name);
    if (entry.isDirectory()) out.push(...walk(p));
    else if (/\.(ts|tsx)$/.test(entry.name)) out.push(p);
  }
  return out;
}

it("every t() key used in the UI resolves to a dictionary entry", () => {
  const src = path.resolve(process.cwd(), "src");
  const missing: string[] = [];
  for (const file of walk(src)) {
    const rel = path.relative(src, file);
    if (/\.(test|spec)\./.test(rel)) continue; // the test's own literals are not UI keys
    const text = fs.readFileSync(file, "utf8");
    for (const m of text.matchAll(/\bt\(\s*"([A-Za-z0-9_.]+)"/g)) {
      if (!i18next.exists(m[1])) missing.push(`${rel}: ${m[1]}`);
    }
  }
  expect(missing).toEqual([]);
});

it("the connection sentence is the product's own words, never the key", () => {
  const text = i18next.t("chat.disconnected");
  expect(text).not.toBe("chat.disconnected");
  expect(text.length).toBeGreaterThan(4);
});
