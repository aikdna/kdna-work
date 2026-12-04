import {test, expect, openWorkTool } from "./fixtures";
import {assertSubpageChrome, inspectSubpageChrome} from "./subpage-contract";

test.beforeEach(async ({page}) => {
  await page.setViewportSize({width: 1200, height: 810});
  await page.goto("/");
  await openWorkTool(page, "nav-employees");
  await assertSubpageChrome(page, "Unmodified employee page is the passing control");
});

// Controlled DOM faults exercise the checker on the real app, without writing source or data.
test("detects a dropped header", async ({page}) => {
  await page.locator(".page-drag-strip").evaluate(e => (e as HTMLElement).style.top = "80px");
  expect(await inspectSubpageChrome(page)).toContain("UI_HEADER_AXIS");
});
test("detects a title moved back into the body", async ({page}) => {
  await page.locator(".page-title").evaluate(e => document.querySelector(".page-content")!.prepend(e));
  expect(await inspectSubpageChrome(page)).toContain("UI_TITLE_LOCATION");
});
test("detects a repeated title", async ({page}) => {
  await page.locator(".page-title").evaluate(e => e.parentElement!.append(e.cloneNode(true)));
  expect(await inspectSubpageChrome(page)).toContain("UI_TITLE_COUNT:2");
});
test("document headings remain content while an extra application body title is rejected", async ({page}) => {
  await page.locator(".page-content").evaluate(e => {
    const documentBody = document.createElement("div"); documentBody.className = "md";
    const heading = document.createElement("h1"); heading.textContent = "The document's own title";
    documentBody.append(heading); e.append(documentBody);
  });
  await assertSubpageChrome(page, "A viewed document may have its own heading");
  await page.locator(".page-content").evaluate(e => {
    const duplicate = document.createElement("h1"); duplicate.textContent = "Duplicate page title"; e.prepend(duplicate);
  });
  expect(await inspectSubpageChrome(page)).toContain("UI_BODY_PAGE_TITLE");
});
test("detects a body return row", async ({page}) => {
  await page.locator(".page-content").evaluate(e => {
    const button = document.createElement("button"); button.className = "page-back";
    button.textContent = "Return"; e.prepend(button);
  });
  expect(await inspectSubpageChrome(page)).toContain("UI_BACK_LOCATION");
});
test("detects an unnamed refresh icon", async ({page}) => {
  await page.locator(".page-action").evaluate(e => { e.removeAttribute("aria-label"); e.removeAttribute("title"); });
  expect(await inspectSubpageChrome(page)).toContain("UI_CONTROL_NAME");
});
test("detects an obscured toolbar control", async ({page}) => {
  await page.locator(".page-action").evaluate(e => {
    const r = e.getBoundingClientRect(), overlay = document.createElement("div");
    Object.assign(overlay.style, {position:"fixed",left:`${r.x}px`,top:`${r.y}px`,width:`${r.width}px`,height:`${r.height}px`,zIndex:"9999"});
    document.body.append(overlay);
  });
  expect(await inspectSubpageChrome(page)).toContain("UI_CONTROL_OCCLUDED");
});
test("detects body overflow even when the app clips it", async ({page}) => {
  await page.locator(".page-content").evaluate(e => {
    const wide = document.createElement("div"); wide.style.width = "3000px"; wide.style.height = "1px"; e.append(wide);
  });
  expect(await inspectSubpageChrome(page)).toContain("UI_CONTENT_OVERFLOW");
});
test("header stays fixed while content scrolls", async ({page}) => {
  const header = page.locator(".page-drag-strip");
  const before = await header.boundingBox();
  await page.locator(".page-content").evaluate(e => {
    const tall = document.createElement("div"); tall.style.height = "2000px"; e.append(tall);
  });
  await page.locator(".page-scroll").evaluate(e => e.scrollTop = 700);
  expect(await page.locator(".page-scroll").evaluate(e => e.scrollTop)).toBeGreaterThan(0);
  expect(await header.boundingBox()).toEqual(before);
  await assertSubpageChrome(page, "Scrolling the body preserves the header and actions");
});

// Route expectations must not be inferred from the already-broken DOM.
test("requires the detail return control and rejects the old unclassified body return", async ({page}) => {
  await openWorkTool(page, "nav-automations");
  await page.getByTestId("scheduled-task-1").click();
  await assertSubpageChrome(page, "Detail passing control", "required");
  await page.locator(".page-content").evaluate(e => {
    const duplicate = document.createElement("button"); duplicate.className = "kdna-space-home";
    duplicate.textContent = "返回首页"; e.prepend(duplicate);
  });
  expect(await inspectSubpageChrome(page, "required")).toContain("UI_LEGACY_BODY_BACK");
  await page.locator(".kdna-space-home").evaluate(e => e.className = "kdna-detail-back");
  expect(await inspectSubpageChrome(page, "required")).toContain("UI_LEGACY_BODY_BACK");
  await page.locator(".kdna-detail-back").evaluate(e => e.remove());
  await page.locator(".page-back").evaluate(e => e.remove());
  expect(await inspectSubpageChrome(page, "required")).toContain("UI_BACK_COUNT:0");
  await page.locator(".page-content").evaluate(e => {
    const oldReturn = document.createElement("button"); oldReturn.className = "kdna-space-home";
    oldReturn.textContent = "返回首页"; e.prepend(oldReturn);
  });
  expect(await inspectSubpageChrome(page, "required")).toContain("UI_BACK_COUNT:0");
});
