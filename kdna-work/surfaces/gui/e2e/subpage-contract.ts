import {expect, type Page} from "@playwright/test";

/** Observable invariants for actual subpage routes. Aesthetics and state truth still need review. */
export async function inspectSubpageChrome(page: Page, expectedBack: "required" | "absent" = "absent", titlePlacement: "header" | "library" = "header"): Promise<string[]> {
  return page.evaluate(({expectedBack,titlePlacement}) => {
    const issues: string[] = [];
    const visible = (e: Element) => {
      const r = e.getBoundingClientRect(), s = getComputedStyle(e);
      return r.width > 0 && r.height > 0 && s.visibility !== "hidden" && s.display !== "none";
    };
    const all = (selector: string, root: ParentNode = document) => [...root.querySelectorAll(selector)].filter(visible);
    const shells = all(".page-shell");
    if (shells.length !== 1) return [`UI_SHELL_COUNT:${shells.length}`];
    const shell = shells[0], headers = all(".page-drag-strip", shell);
    if (headers.length !== 1) return [`UI_HEADER_COUNT:${headers.length}`];
    const header = headers[0], h = header.getBoundingClientRect(), s = shell.getBoundingClientRect();
    if (Math.abs(h.top - s.top) > 1 || Math.abs(h.height - 48) > 1) issues.push("UI_HEADER_AXIS");
    const titles = all(".page-title", shell);
    const expectedTitleCount = titlePlacement === "header" ? 1 : 0;
    if (titles.length !== expectedTitleCount) issues.push(`UI_TITLE_COUNT:${titles.length}`);
    if (titlePlacement === "library" && all(".kdna-real-header h1", shell).length !== 1) issues.push("UI_LIBRARY_TITLE");
    for (const title of titles) {
      const r = title.getBoundingClientRect();
      if (!header.contains(title) || r.top < h.top || r.bottom > h.bottom) issues.push("UI_TITLE_LOCATION");
    }
    // Markdown reports and viewed documents own their content headings. Application
    // page titles still belong in the strip (and are checked above even inside Markdown).
    if (all(".page-scroll h1", shell).some(title => !title.closest(".md") && !(titlePlacement === "library" && title.closest(".kdna-real-header")))) issues.push("UI_BODY_PAGE_TITLE");
    if (all(".page-scroll .kdna-space-home, .page-scroll .kdna-detail-back", shell).length) issues.push("UI_LEGACY_BODY_BACK");
    const backs = all(".page-back", shell);
    if (backs.length !== (expectedBack === "required" ? 1 : 0)) issues.push(`UI_BACK_COUNT:${backs.length}`);
    for (const back of backs) if (!header.contains(back)) issues.push("UI_BACK_LOCATION");
    const actions = all(".page-actions", shell);
    for (const action of actions) if (!header.contains(action)) issues.push("UI_ACTION_LOCATION");
    for (const control of all("button, a[href], [role=button]", header)) {
      const r = control.getBoundingClientRect();
      const labelled = (control.getAttribute("aria-labelledby") || "").split(/\s+/).map(id => document.getElementById(id)?.textContent || "").join(" ");
      const name = control.getAttribute("aria-label") || labelled.trim() || control.textContent?.trim() || control.getAttribute("title");
      if (!name?.trim()) issues.push("UI_CONTROL_NAME");
      if (r.width < 24 || r.height < 24) issues.push("UI_CONTROL_TARGET");
      if (r.top < h.top - 1 || r.bottom > h.bottom + 1 || r.left < h.left - 1 || r.right > h.right + 1) issues.push("UI_CONTROL_LOCATION");
      // Disabled controls are intentionally inert; enabled controls must be hit-testable.
      if (!(control instanceof HTMLButtonElement && control.disabled)) {
        const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
        if (!hit || !control.contains(hit)) issues.push("UI_CONTROL_OCCLUDED");
      }
    }
    for (const region of all(".page-scroll", shell)) {
      if (region.scrollWidth > region.clientWidth + 1) issues.push("UI_CONTENT_OVERFLOW");
    }
    if (document.documentElement.scrollWidth > innerWidth + 1) issues.push("UI_DOCUMENT_OVERFLOW");
    return [...new Set(issues)];
  }, {expectedBack,titlePlacement});
}

export async function assertSubpageChrome(page: Page, context: string, expectedBack: "required" | "absent" = "absent", titlePlacement: "header" | "library" = "header") {
  await expect.poll(() => inspectSubpageChrome(page, expectedBack, titlePlacement), {message: context, timeout: 5000}).toEqual([]);
}
