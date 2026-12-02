// Ordinary-task welcome: illustration → title → complete composer → three generic starters.
// Starters fill a draft; sending, attachments and permissions stay with the shared composer.
import { expect } from "@playwright/test";
import { test } from "./fixtures";
import path from "node:path";

test("first screen offers three generic starters below the complete composer", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1, name: "What would you like to do today?" })).toBeVisible();

  // The lede sentence under the title is gone (zh + en: neither string renders anywhere).
  await expect(page.getByText(/Pick a task to start/)).toHaveCount(0);
  await expect(page.getByText(/选一个任务开始/)).toHaveCount(0);
  await expect(page.locator(".intro-lede")).toHaveCount(0);

  // ONE row, exactly three chips, plain text: no sub-line, no trailing action, no card.
  await expect(page.locator('[data-testid="intro-chips"]')).toHaveCount(1);
  await expect(page.locator('[data-testid="intro-chips"] button.intro-chip')).toHaveCount(3);
  await expect(page.locator(".task-card")).toHaveCount(0);
  await expect(page.locator(".task-card-sub")).toHaveCount(0);

  // Judgment and connector-specific recipes are absent from this entry point.
  await expect(page.getByTestId("intro-task-judgment-working")).toHaveCount(0);
  await expect(page.getByTestId("intro-task-kdna")).toHaveCount(0);
  await expect(page.getByTestId("intro-task-hubspot")).toHaveCount(0);
  await expect(page.getByTestId("intro-task-github-slack")).toHaveCount(0);
  await expect(page.getByText(/Configure ›|去配置 ›/)).toHaveCount(0);

  // The three ordinary task starters share a row at the default window width.
  for (const id of ["intro-task-folder", "intro-task-draft", "intro-task-plan"]) {
    await expect(page.getByTestId(id)).toBeVisible();
  }
  const tops = await page
    .locator('[data-testid="intro-chips"] button.intro-chip')
    .evaluateAll((els) => els.map((e) => Math.round(e.getBoundingClientRect().top)));
  expect(new Set(tops).size).toBe(1);
});

test("a starter fills the draft without sending or leaving the task", async ({ page }) => {
  const submitted: string[] = [];
  page.on("websocket", socket => socket.on("framesent", frame => {
    try {
      const message = JSON.parse(String(frame.payload));
      if (message.type === "user_message") submitted.push(message.text || message.content || "sent");
    } catch { /* Non-JSON frames are unrelated to submitting a task. */ }
  }));
  await page.goto("/");
  const composer = page.getByTestId("composer-wrap").getByRole("textbox");
  const taskUrl = page.url();
  for (const [id, prompt] of [
    ["folder", "Help me organize these materials, extract the key points, and summarize them clearly."],
    ["draft", "Help me draft a document. First clarify the topic, audience, and purpose with me, then prepare an outline and a first draft."],
    ["plan", "Help me make an actionable plan. First clarify the goal, timing, and available resources, then break it into steps."],
  ]) {
    await composer.fill("");
    await page.getByTestId(`intro-task-${id}`).click();
    await expect(composer).toHaveValue(prompt);
    await expect(page.getByTestId("session-intro")).toBeVisible();
    await expect(page.getByTestId("intro-chips")).toBeVisible();
    await expect(page.getByPlaceholder("Choose or paste a folder path…")).toHaveCount(0);
    await expect(page.getByRole("region", { name: "Session access" })).toHaveCount(0);
    expect(page.url()).toBe(taskUrl);
    expect(submitted).toEqual([]);
  }
});

test("the @ and / hints ride in the placeholder; the pickers live in the strip without a standing AI footer", async ({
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
  // First-screen pickers share the input card's settings strip. There is still exactly one
  // of each; Owner 2026-10-03 removed the standing AI notice below the card.
  const strip = page.getByTestId("composer-strip");
  const row = page.getByTestId("composer-row");
  await expect(strip.getByTestId("space-menu")).toHaveCount(1);
  await expect(strip.getByTestId("permission-menu")).toHaveCount(1);
  await expect(row.getByTestId("space-menu")).toHaveCount(0);
  await expect(row.getByTestId("permission-menu")).toHaveCount(0);
  await expect(page.getByTestId("space-menu")).toHaveCount(1);
  await expect(page.getByTestId("permission-menu")).toHaveCount(1);
  await expect(page.getByTestId("first-screen-footer")).toHaveCount(0);
  await expect(page.getByTestId("space-footer")).toHaveCount(0);
  await expect(page.getByTestId("composer-ai-notice")).toHaveCount(0);
});

test("the welcome reads illustration → title → full composer → starters as one centered group", async ({
  page,
}) => {
  await page.goto("/");
  await expect(page.getByTestId("session-intro")).toBeVisible();
  await expect(page.getByTestId("session-title")).toHaveCount(0);
  await expect(page.locator(".app")).not.toHaveClass(/boot-splash/, { timeout: 15_000 });

  const geom = await page.evaluate(() => {
    const box = (selector: string) => {
      const r = document.querySelector(selector)!.getBoundingClientRect();
      return { top: Math.round(r.top), bottom: Math.round(r.bottom), left: Math.round(r.left) };
    };
    const chat = document.querySelector(".main-chat")!.getBoundingClientRect();
    return {
      column: { top: Math.round(chat.top), height: Math.round(chat.height) },
      illustration: box(".intro-task-illustration"),
      title: box(".intro-lead"),
      composer: box('[data-testid="composer-dock-full"]'),
      strip: box('[data-testid="composer-strip"]'),
      card: box(".composer"),
      chips: box('[data-testid="intro-chips"]'),
    };
  });

  expect(geom.column.height).toBeGreaterThan(0);
  expect(geom.illustration.top).toBeGreaterThanOrEqual(geom.column.top + 48);
  expect(geom.illustration.bottom).toBeLessThanOrEqual(geom.title.top);
  expect(geom.title.bottom).toBeLessThanOrEqual(geom.composer.top);
  expect(geom.strip.bottom).toBeLessThanOrEqual(geom.composer.bottom);
  expect(geom.composer.bottom).toBeLessThanOrEqual(geom.chips.top);
  expect(Math.abs(geom.chips.left - geom.card.left)).toBeLessThanOrEqual(1);
  await expect(page.getByTestId("first-screen-segments")).toHaveCount(0);
  // The illustration is part of the centered group; title position alone no longer defines it.
  const centre = ((geom.illustration.top + geom.chips.bottom) / 2 - geom.column.top) / geom.column.height;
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
      return {chat:rect(chat),intro:rect(document.querySelector('[data-testid="session-intro"]')!),illustration:rect(document.querySelector(".intro-task-illustration")!),chips:rect(document.querySelector('[data-testid="intro-chips"]')!),composer:rect(document.querySelector('[data-testid="composer-dock-full"]')!),bodyFlex:getComputedStyle(chat.querySelector(":scope > .main-chat-body")!).flexGrow,scrollHeight:chat.scrollHeight,clientHeight:chat.clientHeight};
    });
    if(process.env.KDNA_WELCOME_CAPTURE)await page.screenshot({animations:"disabled",path:path.join(process.env.KDNA_WELCOME_CAPTURE,`welcome-${size.width}x${size.height}-empty.png`)});
    expect(geometry.intro.top).toBeGreaterThanOrEqual(geometry.chat.top+48);
    expect(geometry.composer.top).toBeGreaterThanOrEqual(geometry.intro.bottom);
    expect(geometry.composer.top-geometry.intro.bottom).toBeLessThanOrEqual(48);
    expect(geometry.chips.top).toBeGreaterThanOrEqual(geometry.composer.bottom);
    if(size.height<500)expect(geometry.illustration.height).toBeLessThanOrEqual(72);
    expect(geometry.bodyFlex).toBe("0");
    await page.getByRole("textbox").fill("A draft that must remain visible when the window gets shorter.\nSecond line.\nThird line.");
    await page.getByRole("textbox").scrollIntoViewIfNeeded();
    await expect(page.getByRole("textbox")).toBeInViewport();
    await expect(page.getByRole("button",{name:"Send",exact:true})).toBeInViewport();
    if(process.env.KDNA_WELCOME_CAPTURE)await page.screenshot({animations:"disabled",path:path.join(process.env.KDNA_WELCOME_CAPTURE,`welcome-${size.width}x${size.height}-draft.png`)});
    await page.getByTestId("composer-strip").scrollIntoViewIfNeeded();
    await expect(page.getByTestId("composer-strip")).toBeInViewport();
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
 const more=page.getByTestId("composer-more");await more.click();await expect(page.getByTestId("composer-more-menu")).toBeVisible();
 await page.keyboard.press("Escape");await expect(page.getByTestId("composer-more-menu")).toHaveCount(0);await expect(more).toBeFocused();
 await page.getByRole("button",{name:"Attach",exact:true}).click();
 const menu=page.getByRole("menu");await expect(menu).toBeVisible();
 const rect=await menu.boundingBox();expect(rect!.y).toBeGreaterThanOrEqual(48);expect(rect!.y+rect!.height).toBeLessThanOrEqual(420);
 await page.keyboard.press("Escape");await expect(menu).toHaveCount(0);
 await page.getByTestId("composer-strip").scrollIntoViewIfNeeded();
 await expect(page.getByTestId("composer-strip")).toBeInViewport();
 await page.getByTestId("space-menu").click();await expect(page.getByTestId("space-popover")).toBeInViewport();
 await page.keyboard.press("Escape");await expect(page.getByTestId("space-popover")).toHaveCount(0);await expect(page.getByTestId("space-menu")).toBeFocused();
 await expect(page.getByRole("textbox")).toHaveValue(draft);await expect(page.getByRole("button",{name:"Remove attachment meeting-source.txt"})).toHaveCount(1);
 if(process.env.KDNA_WELCOME_CAPTURE)await page.screenshot({animations:"disabled",path:path.join(process.env.KDNA_WELCOME_CAPTURE,"welcome-short-long-draft-attachment.png")});
});

test("short established conversation closes usage before more and preserves its next draft",async({page})=>{
 await page.setViewportSize({width:760,height:420});await page.goto("/");await expect(page.getByTestId("session-intro")).toBeVisible();
 await page.getByRole("textbox").fill("hello");await page.getByRole("button",{name:"Send",exact:true}).click();
 await expect(page.getByTestId("session-intro")).toHaveCount(0);await expect(page.getByTestId("intro-chips")).toHaveCount(0);await expect(page.getByRole("button",{name:"Send",exact:true})).toBeVisible();
 const draft="Next draft\n".repeat(12);await page.getByRole("textbox").fill(draft);
 await page.locator('input[type="file"]').setInputFiles({name:"retained-source.txt",mimeType:"text/plain",buffer:Buffer.from("Retain")});
 await page.getByTestId("composer-more").click();await page.getByTestId("usage-chip").click();await expect(page.getByTestId("usage-popover")).toBeVisible();
 const rect=await page.getByTestId("composer-more-menu").boundingBox();expect(rect!.y).toBeGreaterThanOrEqual(48);expect(rect!.y+rect!.height).toBeLessThanOrEqual(420);
 const column=await page.locator(".main-chat").boundingBox();expect(rect!.x).toBeGreaterThanOrEqual(column!.x+8);expect(rect!.x+rect!.width).toBeLessThanOrEqual(column!.x+column!.width-8);
 if(process.env.KDNA_WELCOME_CAPTURE)await page.screenshot({animations:"disabled",path:path.join(process.env.KDNA_WELCOME_CAPTURE,"conversation-short-usage-menu.png")});
 await page.keyboard.press("Escape");await expect(page.getByTestId("usage-popover")).toHaveCount(0);await expect(page.getByTestId("composer-more-menu")).toBeVisible();
 await page.keyboard.press("Escape");await expect(page.getByTestId("composer-more-menu")).toHaveCount(0);await expect(page.getByTestId("composer-more")).toBeFocused();
 await expect(page.getByRole("textbox")).toHaveValue(draft);await expect(page.getByRole("button",{name:"Remove attachment retained-source.txt"})).toHaveCount(1);
});
