import { expect } from "@playwright/test";
import { test } from "./fixtures";
import path from "node:path";

test("the judgment panel opens on demand and preserves the Work draft at two widths", async ({ page }) => {
  await page.setViewportSize({ width: 1200, height: 800 });
  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1, name: "What would you like to do today?" })).toBeVisible();
  const toggle = page.getByTestId("work-judgment-panel-toggle");
  const panel = page.locator("#session-judgment-panel");
  const card = page.locator(".work-composer");
  const box = card.getByRole("textbox");
  const send = card.getByRole("button", { name: "Send", exact: true });
  const draft = "Keep this draft when opening an inspection panel.\nIt has a second line.";
  await box.fill(draft);
  const before = (await card.boundingBox())!;
  await expect(panel).toBeHidden();
  await toggle.click();
  await expect(panel).toBeVisible();
  const narrow = (await card.boundingBox())!;
  const beside = (await panel.boundingBox())!;
  expect(narrow.width).toBeLessThan(before.width);
  expect(narrow.x + narrow.width).toBeLessThanOrEqual(beside.x);
  await expect(box).toHaveValue(draft);
  await page.keyboard.press("Escape");
  await expect(toggle).toBeFocused();
  expect((await card.boundingBox())!.width).toBeCloseTo(before.width, 0);

  await page.setViewportSize({ width: 640, height: 640 });
  await toggle.click();
  await expect(send).toBeInViewport();
  const compact = (await card.boundingBox())!;
  const compactPanel = (await panel.boundingBox())!;
  expect(compact.x + compact.width <= compactPanel.x ||
    compact.y >= compactPanel.y + compactPanel.height - 1).toBe(true);
  await page.keyboard.press("Escape");
  await expect(panel).toBeHidden();
  await expect(box).toHaveValue(draft);
});

test("the @ and / hints ride in the placeholder; the pickers share one toolbar without a standing AI footer", async ({
  page,
}) => {
  await page.goto("/");
  // The placeholder invites a task and shows the two prefixes the box already understands.
  const placeholder = await page.locator("textarea").first().getAttribute("placeholder");
  expect(placeholder).toContain("Describe what you want to get done");
  expect(placeholder).toContain("@ to reference material");
  expect(placeholder).toContain("/ to call a tool");

  // The old hint line is gone for good.
  await expect(page.locator('[data-testid="first-screen-hints"]')).toHaveCount(0);
  const row = page.getByTestId("composer-row");
  await expect(row.getByTestId("space-menu")).toBeVisible();
  await expect(row.getByTestId("permission-menu")).toBeVisible();
  await expect(page.getByTestId("space-menu")).toHaveCount(1);
  await expect(page.getByTestId("permission-menu")).toHaveCount(1);
  await expect(page.getByTestId("composer-strip")).toHaveCount(0);
  await expect(page.getByTestId("first-screen-footer")).toHaveCount(0);
  await expect(page.getByTestId("space-footer")).toHaveCount(0);
  await expect(page.getByTestId("composer-ai-notice")).toHaveCount(0);
});

test("the welcome centers the brand mark, title and composer", async ({
  page,
}) => {
  await page.goto("/");
  await expect(page.getByTestId("session-intro")).toBeVisible();
  await expect(page.getByTestId("session-title")).toHaveCount(0);
  await expect(page.locator(".app")).not.toHaveClass(/boot-splash/, { timeout: 15_000 });

  const geom = await page.evaluate(() => {
    const box = (selector: string) => {
      const r = document.querySelector(selector)!.getBoundingClientRect();
      return { top: Math.round(r.top), bottom: Math.round(r.bottom), left: Math.round(r.left), right: Math.round(r.right) };
    };
    const chat = document.querySelector(".main-chat")!.getBoundingClientRect();
    return {
      column: { top: Math.round(chat.top), height: Math.round(chat.height) },
      mark: box(".intro-brand-mark"),
      title: box(".intro-lead"),
      composer: box('[data-testid="composer-dock-full"]'),
      toolbar: box('[data-testid="composer-row"]'),
    };
  });

  expect(geom.column.height).toBeGreaterThan(0);
  const heroTop = Math.min(geom.mark.top, geom.title.top);
  expect(heroTop).toBeGreaterThanOrEqual(geom.column.top + 48);
  expect(geom.mark.right).toBeLessThanOrEqual(geom.title.left);
  expect(Math.max(geom.mark.bottom, geom.title.bottom)).toBeLessThanOrEqual(geom.composer.top);
  expect(geom.toolbar.bottom).toBeLessThanOrEqual(geom.composer.bottom);
  await expect(page.getByTestId("first-screen-segments")).toHaveCount(0);
  const centre = ((heroTop + geom.composer.bottom) / 2 - geom.column.top) / geom.column.height;
  expect(Math.abs(centre - 0.5)).toBeLessThanOrEqual(0.12);
});

test("empty welcome keeps its actual direct body and composer together at normal and short heights",async({page})=>{
  for(const size of [{width:1280,height:800},{width:1024,height:600},{width:760,height:420}]){
    await page.setViewportSize(size);await page.goto("/");
    await expect(page.getByTestId("session-intro")).toBeVisible();
    await expect(page.locator(".app")).not.toHaveClass(/boot-splash/,{timeout:15000});
    const geometry=await page.evaluate(()=>{
      const chat=document.querySelector<HTMLElement>(".main-chat.first-screen")!;
      const rect=(element:Element)=>{const r=element.getBoundingClientRect();return {top:r.top,bottom:r.bottom,height:r.height};};
      return {chat:rect(chat),intro:rect(document.querySelector('[data-testid="session-intro"]')!),mark:rect(document.querySelector(".intro-brand-mark")!),composer:rect(document.querySelector('[data-testid="composer-dock-full"]')!),bodyFlex:getComputedStyle(chat.querySelector(":scope > .main-chat-body")!).flexGrow};
    });
    if(process.env.KDNA_WELCOME_CAPTURE)await page.screenshot({animations:"disabled",path:path.join(process.env.KDNA_WELCOME_CAPTURE,`welcome-${size.width}x${size.height}-empty.png`)});
    expect(geometry.intro.top).toBeGreaterThanOrEqual(geometry.chat.top+48);
    expect(geometry.composer.top).toBeGreaterThanOrEqual(geometry.intro.bottom);
    expect(geometry.composer.top-geometry.intro.bottom).toBeLessThanOrEqual(48);
    if(size.height<500)expect(geometry.mark.height).toBeLessThanOrEqual(72);
    expect(geometry.bodyFlex).toBe("0");
    await page.getByRole("textbox").fill("A draft that must remain visible when the window gets shorter.\nSecond line.\nThird line.");
    await page.getByRole("textbox").scrollIntoViewIfNeeded();
    await expect(page.getByRole("textbox")).toBeInViewport();
    await expect(page.getByRole("button",{name:"Send",exact:true})).toBeInViewport();
    if(process.env.KDNA_WELCOME_CAPTURE)await page.screenshot({animations:"disabled",path:path.join(process.env.KDNA_WELCOME_CAPTURE,`welcome-${size.width}x${size.height}-draft.png`)});
    await page.getByTestId("composer-row").scrollIntoViewIfNeeded();
    await expect(page.getByTestId("composer-row")).toBeInViewport();
    await expect(page.getByTestId("permission-menu")).toBeInViewport();
    if(process.env.KDNA_WELCOME_CAPTURE&&size.height<500)await page.screenshot({animations:"disabled",path:path.join(process.env.KDNA_WELCOME_CAPTURE,`welcome-${size.width}x${size.height}-scrolled.png`)});
  }
});

test("short welcome keeps a long draft, attachment and local menus reachable",async({page})=>{
 await page.setViewportSize({width:760,height:420});await page.goto("/");
 await expect(page.getByTestId("session-intro")).toBeVisible();await expect(page.locator(".app")).not.toHaveClass(/boot-splash/);
 const draft=Array.from({length:16},(_,i)=>`Line ${i+1}: retain this complete draft through menu dismissal.`).join("\n");
 await page.getByRole("textbox").fill(draft);
 await page.locator('input[type="file"]').setInputFiles({name:"meeting-source.txt",mimeType:"text/plain",buffer:Buffer.from("Source remains attached")});
 await expect(page.getByText("meeting-source.txt",{exact:true})).toBeVisible();
 const permission=page.getByTestId("permission-menu");await permission.click();await expect(page.getByTestId("mode-menu")).toBeVisible();
 await page.keyboard.press("Escape");await expect(page.getByTestId("mode-menu")).toHaveCount(0);await expect(permission).toBeFocused();
 await page.getByRole("button",{name:"Attach",exact:true}).click();
 const menu=page.getByRole("menu");await expect(menu).toBeVisible();
 const rect=await menu.boundingBox();expect(rect!.y).toBeGreaterThanOrEqual(48);expect(rect!.y+rect!.height).toBeLessThanOrEqual(420);
 await page.keyboard.press("Escape");await expect(menu).toHaveCount(0);
 await page.getByTestId("composer-row").scrollIntoViewIfNeeded();
 await expect(page.getByTestId("composer-row")).toBeInViewport();
 await page.getByTestId("space-menu").click();await expect(page.getByTestId("space-popover")).toBeInViewport();
 await page.keyboard.press("Escape");await expect(page.getByTestId("space-popover")).toHaveCount(0);await expect(page.getByTestId("space-menu")).toBeFocused();
 await expect(page.getByRole("textbox")).toHaveValue(draft);await expect(page.getByRole("button",{name:"Remove attachment meeting-source.txt"})).toHaveCount(1);
 if(process.env.KDNA_WELCOME_CAPTURE)await page.screenshot({animations:"disabled",path:path.join(process.env.KDNA_WELCOME_CAPTURE,"welcome-short-long-draft-attachment.png")});
});

test("short established conversation closes usage and preserves its next draft",async({page})=>{
 await page.setViewportSize({width:760,height:420});await page.goto("/");await expect(page.getByTestId("session-intro")).toBeVisible();
 await page.getByRole("textbox").fill("hello");await page.getByRole("button",{name:"Send",exact:true}).click();
 await expect(page.getByTestId("session-intro")).toHaveCount(0);await expect(page.getByTestId("intro-chips")).toHaveCount(0);await expect(page.getByRole("button",{name:"Send",exact:true})).toBeVisible();
 const draft="Next draft\n".repeat(12);await page.getByRole("textbox").fill(draft);
 await page.locator('input[type="file"]').setInputFiles({name:"retained-source.txt",mimeType:"text/plain",buffer:Buffer.from("Retain")});
 const usage=page.getByTestId("usage-chip");await usage.click();await expect(page.getByTestId("usage-popover")).toBeVisible();
 const rect=await page.getByTestId("usage-popover").boundingBox();expect(rect!.y).toBeGreaterThanOrEqual(48);expect(rect!.y+rect!.height).toBeLessThanOrEqual(420);
 const column=await page.locator(".main-chat").boundingBox();expect(rect!.x).toBeGreaterThanOrEqual(column!.x+8);expect(rect!.x+rect!.width).toBeLessThanOrEqual(column!.x+column!.width-8);
 if(process.env.KDNA_WELCOME_CAPTURE)await page.screenshot({animations:"disabled",path:path.join(process.env.KDNA_WELCOME_CAPTURE,"conversation-short-usage-menu.png")});
 await page.keyboard.press("Escape");await expect(page.getByTestId("usage-popover")).toHaveCount(0);await expect(usage).toBeFocused();
 await expect(page.getByRole("textbox")).toHaveValue(draft);await expect(page.getByRole("button",{name:"Remove attachment retained-source.txt"})).toHaveCount(1);
});
